"""Self-updater for the packaged (PyInstaller) Windows build.

The app checks the latest GitHub release when it starts. If a newer version
exists, the start page offers to install it: the release zip is downloaded,
its SHA-256 is checked against the digest GitHub publishes, and a small
PowerShell script swaps the files in once the app has exited, then starts the
new version.

Running from source (python main.py) never updates itself; use git instead.
Set SQM_PARSER_NO_UPDATE_CHECK=1 to turn the check off.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass

try:
    from _version import __version__
except ImportError:
    __version__ = "dev"

REPO = "Esmeray6/Player-Inventory-Parser"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET_NAME = "SQM_Parser.zip"
EXE_NAME = "Inventory Viewer.exe"
USER_AGENT = f"Player-Inventory-Parser/{__version__}"
TIMEOUT = 15

_VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?$")


class UpdateError(Exception):
    pass


@dataclass
class Release:
    version: str
    url: str  # release page
    asset_url: str
    sha256: str | None
    size: int


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = _VERSION_RE.match(text.strip())
    if match is None:
        return None
    return tuple(int(part or 0) for part in match.groups())  # type: ignore


def is_newer(latest: str, current: str) -> bool:
    latest_v, current_v = parse_version(latest), parse_version(current)
    return latest_v is not None and current_v is not None and latest_v > current_v


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def install_dir() -> str:
    return os.path.dirname(os.path.abspath(sys.executable))


def updates_enabled() -> bool:
    return (
        is_frozen()
        and os.name == "nt"
        and parse_version(__version__) is not None
        and not os.environ.get("SQM_PARSER_NO_UPDATE_CHECK")
    )


def _get(url: str, accept: str):
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": accept}
    )
    return urllib.request.urlopen(request, timeout=TIMEOUT)


def parse_release(data: dict) -> Release | None:
    """The release's zip asset, or None if the release has no usable one."""
    if data.get("draft") or data.get("prerelease"):
        return None
    version = str(data.get("tag_name", ""))
    for asset in data.get("assets", []):
        if asset.get("name") == ASSET_NAME:
            digest = asset.get("digest") or ""
            return Release(
                version=version,
                url=str(data.get("html_url", "")),
                asset_url=str(asset["browser_download_url"]),
                sha256=digest[7:].lower() if digest.startswith("sha256:") else None,
                size=int(asset.get("size") or 0),
            )
    return None


def fetch_latest_release(api_url: str = API_URL) -> Release | None:
    with _get(api_url, "application/vnd.github+json") as response:
        return parse_release(json.load(response))


def download(release: Release, destination: str) -> str:
    """Download the release zip and check it against GitHub's SHA-256 digest."""
    path = os.path.join(destination, ASSET_NAME)
    digest = hashlib.sha256()
    with _get(release.asset_url, "application/octet-stream") as response, open(path, "wb") as file:
        while chunk := response.read(1 << 16):
            digest.update(chunk)
            file.write(chunk)
    if release.size and os.path.getsize(path) != release.size:
        raise UpdateError("The download is incomplete.")
    if release.sha256 is None:
        raise UpdateError("The release has no checksum, so the download can't be verified.")
    if digest.hexdigest() != release.sha256:
        raise UpdateError("The download doesn't match the release checksum.")
    return path


def extract(zip_path: str, destination: str) -> str:
    """Extract the release zip, refusing paths that escape the folder."""
    root = os.path.realpath(destination)
    with zipfile.ZipFile(zip_path) as archive:
        for name in archive.namelist():
            target = os.path.realpath(os.path.join(root, name))
            if os.path.commonpath([root, target]) != root:
                raise UpdateError(f"Unsafe path in the update: {name}")
        archive.extractall(root)
    if not os.path.isfile(os.path.join(root, EXE_NAME)):
        raise UpdateError(f"The update doesn't contain {EXE_NAME}.")
    return root


# Runs after the app has exited: move the old files aside, copy the new ones
# in, put the old ones back if anything fails, then start the app again.
SWAP_SCRIPT = r"""
param(
    [int]$AppPid,
    [string]$InstallDir,
    [string]$StagingDir,
    [string]$ExeName,
    [string]$LogFile
)
$ErrorActionPreference = 'Stop'
try { Start-Transcript -Path $LogFile -Force | Out-Null } catch { }
try {
    try { Wait-Process -Id $AppPid -Timeout 60 } catch { }
    Start-Sleep -Milliseconds 500

    $backup = Join-Path $InstallDir '_update_backup'
    if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Recurse -Force }
    New-Item -ItemType Directory -Path $backup | Out-Null

    $items = Get-ChildItem -LiteralPath $StagingDir -Force
    $moved = @()
    $copied = @()
    try {
        foreach ($item in $items) {
            $old = Join-Path $InstallDir $item.Name
            if (Test-Path -LiteralPath $old) {
                # Windows can hold files for a moment after the app exits.
                for ($try = 1; ; $try++) {
                    try { Move-Item -LiteralPath $old -Destination $backup -Force; break }
                    catch { if ($try -ge 20) { throw }; Start-Sleep -Milliseconds 500 }
                }
                $moved += $item.Name
            }
        }
        foreach ($item in $items) {
            $copied += $item.Name
            Copy-Item -LiteralPath $item.FullName -Destination $InstallDir -Recurse -Force
        }
    } catch {
        Write-Output "Update failed, restoring the previous version: $_"
        # Only remove what this script put there; anything not moved aside
        # yet is still the old version.
        foreach ($name in $copied) {
            $new = Join-Path $InstallDir $name
            if (Test-Path -LiteralPath $new) { Remove-Item -LiteralPath $new -Recurse -Force }
        }
        foreach ($name in $moved) {
            Move-Item -LiteralPath (Join-Path $backup $name) -Destination $InstallDir -Force
        }
        Remove-Item -LiteralPath $backup -Recurse -Force
        throw
    }
    Remove-Item -LiteralPath $backup -Recurse -Force
    Write-Output 'Update installed.'
} finally {
    # Start whichever version is in place now, even if the update failed.
    Start-Process -FilePath (Join-Path $InstallDir $ExeName) -WorkingDirectory $InstallDir
    # The staging folder's parent is the temp folder holding this script too.
    Remove-Item -LiteralPath (Split-Path -Parent $StagingDir) -Recurse -Force -ErrorAction SilentlyContinue
    try { Stop-Transcript | Out-Null } catch { }
}
"""


def start_swap(staging_dir: str, target_dir: str, exe_name: str = EXE_NAME,
               powershell: str = "powershell") -> subprocess.Popen:
    """Start the swap script in the background; it waits for this process to exit."""
    work_dir = os.path.dirname(staging_dir)
    script = os.path.join(work_dir, "swap.ps1")
    with open(script, "w", encoding="utf-8-sig") as file:
        file.write(SWAP_SCRIPT)
    args = [
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
        "-AppPid", str(os.getpid()),
        "-InstallDir", target_dir,
        "-StagingDir", staging_dir,
        "-ExeName", exe_name,
        "-LogFile", os.path.join(target_dir, "update.log"),
    ]
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(args, creationflags=flags, close_fds=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)


def check_writable(directory: str) -> None:
    try:
        with tempfile.TemporaryFile(dir=directory):
            pass
    except OSError as error:
        raise UpdateError(
            f"Can't write to {directory}. Move the app to a folder you own "
            "(not Program Files) or update it manually."
        ) from error


class Updater:
    """Holds the update state shown on the start page."""

    def __init__(self):
        self.lock = threading.Lock()
        self.latest: Release | None = None
        self.state = "idle"  # idle, checking, current, available, installing, error
        self.message = ""

    def status(self) -> dict:
        with self.lock:
            return {
                "enabled": updates_enabled(),
                "current": __version__,
                "latest": self.latest.version if self.latest else None,
                "url": self.latest.url if self.latest else None,
                "state": self.state,
                "message": self.message,
            }

    def check(self) -> None:
        if not updates_enabled():
            return
        with self.lock:
            if self.state in ("checking", "installing"):
                return
            self.state = "checking"
        try:
            latest = fetch_latest_release()
        except Exception as error:  # offline, rate limited, ...
            with self.lock:
                self.state, self.message = "error", f"Couldn't check for updates: {error}"
            return
        with self.lock:
            self.latest = latest
            if latest is not None and is_newer(latest.version, __version__):
                self.state, self.message = "available", ""
                print(f"Update available: {__version__} -> {latest.version}")
            else:
                self.state, self.message = "current", ""

    def check_in_background(self) -> None:
        threading.Thread(target=self.check, daemon=True).start()

    def install(self, exit_app) -> None:
        """Download and stage the update, start the swap script, then exit."""
        with self.lock:
            if self.state != "available" or self.latest is None:
                raise UpdateError("No update is available.")
            self.state, self.message = "installing", ""
            release = self.latest
        try:
            target = install_dir()
            check_writable(target)
            work_dir = tempfile.mkdtemp(prefix="sqm_parser_update_")
            zip_path = download(release, work_dir)
            staging = extract(zip_path, os.path.join(work_dir, "staging"))
            os.remove(zip_path)
            start_swap(staging, target)
        except Exception as error:
            with self.lock:
                self.state, self.message = "available", str(error)
            if "work_dir" in locals():
                shutil.rmtree(work_dir, ignore_errors=True)
            raise
        print(f"Installing {release.version}; the app will restart.")
        # Give the browser time to receive the response before exiting.
        threading.Thread(target=lambda: (time.sleep(1), exit_app()), daemon=True).start()


updater = Updater()
