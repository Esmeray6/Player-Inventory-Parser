import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile

import pytest

import updater

EXE = updater.EXE_NAME


def make_zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


@pytest.fixture
def server():
    """A local stand-in for the GitHub API and release downloads."""
    routes: dict[str, bytes] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = routes.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.end_headers()
            if body is not None:
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield base, routes
    httpd.shutdown()


def release_json(base: str, zip_bytes: bytes, tag="v0.13.0", digest=None, **extra):
    digest = digest or "sha256:" + hashlib.sha256(zip_bytes).hexdigest()
    return json.dumps({
        "tag_name": tag,
        "html_url": f"{base}/release",
        "assets": [
            {"name": "other.txt", "browser_download_url": f"{base}/other"},
            {"name": updater.ASSET_NAME, "browser_download_url": f"{base}/zip",
             "digest": digest, "size": len(zip_bytes)},
        ],
        **extra,
    }).encode()


@pytest.mark.parametrize("latest, current, newer", [
    ("v0.13.0", "v0.12.0", True),
    ("v0.12.1", "v0.12.0", True),
    ("v1.0", "v0.99.9", True),
    ("v0.12.0", "v0.12.0", False),
    ("v0.11.5", "v0.12.0", False),
    ("v0.10.0", "v0.9.0", True),  # numeric, not alphabetical
    ("v0.13.0", "dev", False),
    ("nightly", "v0.12.0", False),
])
def test_is_newer(latest, current, newer):
    assert updater.is_newer(latest, current) is newer


def test_parse_release_picks_the_zip(server):
    base, _ = server
    release = updater.parse_release(json.loads(release_json(base, b"zip")))
    assert release.version == "v0.13.0"
    assert release.asset_url == f"{base}/zip"
    assert release.sha256 == hashlib.sha256(b"zip").hexdigest()
    assert updater.parse_release(json.loads(release_json(base, b"z", prerelease=True))) is None
    assert updater.parse_release({"tag_name": "v1.0.0", "assets": []}) is None


def test_download_and_extract(server, tmp_path):
    base, routes = server
    zip_bytes = make_zip({EXE: b"new exe", "_internal/data.json": b"{}"})
    routes["/api"] = release_json(base, zip_bytes)
    routes["/zip"] = zip_bytes
    release = updater.fetch_latest_release(f"{base}/api")
    path = updater.download(release, str(tmp_path))
    staging = updater.extract(path, str(tmp_path / "staging"))
    assert open(os.path.join(staging, EXE), "rb").read() == b"new exe"
    assert os.path.isfile(os.path.join(staging, "_internal", "data.json"))


def test_download_rejects_wrong_checksum(server, tmp_path):
    base, routes = server
    routes["/zip"] = b"tampered"
    release = updater.parse_release(json.loads(release_json(base, b"tampered", digest="sha256:" + "0" * 64)))
    with pytest.raises(updater.UpdateError, match="checksum"):
        updater.download(release, str(tmp_path))


def test_download_requires_a_checksum(server, tmp_path):
    base, routes = server
    routes["/zip"] = b"zip"
    data = json.loads(release_json(base, b"zip"))
    del data["assets"][1]["digest"]
    with pytest.raises(updater.UpdateError, match="no checksum"):
        updater.download(updater.parse_release(data), str(tmp_path))


@pytest.mark.parametrize("files, error", [
    ({EXE: b"x", "../evil.txt": b"x"}, "Unsafe path"),
    ({"_internal/data.json": b"{}"}, "doesn't contain"),
])
def test_extract_rejects_bad_zips(tmp_path, files, error):
    zip_path = tmp_path / "update.zip"
    zip_path.write_bytes(make_zip(files))
    with pytest.raises(updater.UpdateError, match=error):
        updater.extract(str(zip_path), str(tmp_path / "staging"))
    assert not (tmp_path / "evil.txt").exists()


def test_disabled_when_running_from_source():
    assert updater.is_frozen() is False
    assert updater.updates_enabled() is False
    fresh = updater.Updater()
    fresh.check()
    assert fresh.status()["state"] == "idle"


def test_check_and_install_flow(server, tmp_path, monkeypatch):
    base, routes = server
    zip_bytes = make_zip({EXE: b"new exe", "_internal/data.json": b"{}"})
    routes["/api"] = release_json(base, zip_bytes)
    routes["/zip"] = zip_bytes
    install = tmp_path / "install"
    install.mkdir()
    monkeypatch.setattr(updater, "updates_enabled", lambda: True)
    monkeypatch.setattr(updater, "__version__", "v0.12.0")
    monkeypatch.setattr(updater, "API_URL", f"{base}/api")
    monkeypatch.setattr(updater, "fetch_latest_release",
                        lambda: updater.parse_release(json.loads(routes["/api"])))
    monkeypatch.setattr(updater, "install_dir", lambda: str(install))
    swaps, exits = [], []
    monkeypatch.setattr(updater, "start_swap", lambda staging, target: swaps.append((staging, target)))

    fresh = updater.Updater()
    fresh.check()
    status = fresh.status()
    assert (status["state"], status["latest"], status["current"]) == ("available", "v0.13.0", "v0.12.0")

    fresh.install(exit_app=lambda: exits.append(True))
    staging, target = swaps[0]
    assert target == str(install)
    assert sorted(os.listdir(staging)) == sorted([EXE, "_internal"])
    for _ in range(30):
        if exits:
            break
        time.sleep(0.1)
    assert exits == [True]
    with pytest.raises(updater.UpdateError):
        fresh.install(exit_app=lambda: None)  # already installing
    shutil.rmtree(os.path.dirname(staging))


def test_check_reports_network_errors(monkeypatch):
    monkeypatch.setattr(updater, "updates_enabled", lambda: True)

    def fail():
        raise OSError("offline")

    monkeypatch.setattr(updater, "fetch_latest_release", fail)
    fresh = updater.Updater()
    fresh.check()
    assert fresh.status()["state"] == "error"
    assert "offline" in fresh.status()["message"]


def test_install_endpoint_requires_header():
    os.environ["SQM_PARSER_MODE"] = "0"
    import main

    client = main.app.test_client()
    assert client.post("/update/install").status_code == 400
    response = client.post("/update/install", headers={"X-Requested-With": "fetch"})
    assert response.status_code == 409  # nothing to install from source
    assert client.get("/update/status").get_json()["enabled"] is False
    assert b"Inventory Viewer dev" in client.get("/").data


# Windows PowerShell 5.1 is what users have; pwsh is for running this elsewhere.
PWSH = shutil.which("powershell") or shutil.which("pwsh")


@pytest.mark.skipif(PWSH is None, reason="PowerShell not installed")
@pytest.mark.parametrize("locked", [False, True])
def test_swap_script(tmp_path, locked):
    """Run the real swap script against a fake install folder."""
    install = tmp_path / "install"
    (install / "_internal").mkdir(parents=True)
    (install / "_internal" / "old.txt").write_text("old")
    (install / "keep.txt").write_text("user file")
    work = tmp_path / "work"
    staging = work / "staging"
    (staging / "_internal").mkdir(parents=True)
    (staging / "_internal" / "new.txt").write_text("new")
    # The "exe" is a script that records that it was started.
    marker = tmp_path / "started.txt"
    exe_name = "app.py"
    (staging / exe_name).write_text(f"open({str(marker)!r}, 'w').write('new')\n")
    (install / exe_name).write_text(f"open({str(marker)!r}, 'w').write('old')\n")
    held = None
    if locked and os.name == "nt":
        # A file still in use can't be moved: the real-world failure.
        held = open(install / "_internal" / "old.txt")
    elif locked:
        # An unreadable file makes copying the new version fail half-way.
        (staging / "_internal" / "unreadable.txt").write_text("x")
        os.chmod(staging / "_internal" / "unreadable.txt", 0)

    # Stand in for the app process that the script waits on.
    app = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    # Reap it as soon as it exits; a zombie process would still count as running.
    threading.Thread(target=app.wait, daemon=True).start()
    assert updater.SWAP_SCRIPT.count("Start-Process -FilePath") == 1
    script = updater.SWAP_SCRIPT.replace(
        "Start-Process -FilePath (Join-Path $InstallDir $ExeName) -WorkingDirectory $InstallDir",
        f"& '{sys.executable}' (Join-Path $InstallDir $ExeName)",
    )
    work.mkdir(exist_ok=True)
    (work / "swap.ps1").write_text(script, encoding="utf-8-sig")
    log = tmp_path / "update.log"
    result = subprocess.run(
        [PWSH, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(work / "swap.ps1"), "-AppPid", str(app.pid),
         "-InstallDir", str(install), "-StagingDir", str(staging), "-ExeName", exe_name,
         "-LogFile", str(log)],
        capture_output=True, text=True, timeout=120,
    )
    app.wait()
    if held:
        held.close()
    if locked:
        assert result.returncode != 0
        assert "restoring the previous version" in log.read_text()
        assert (install / "_internal" / "old.txt").exists()  # old version restored
        assert not (install / "_internal" / "new.txt").exists()
        assert marker.read_text() == "old"  # and started again
        assert not (install / "_update_backup").exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert (install / "_internal" / "new.txt").read_text() == "new"
        assert not (install / "_internal" / "old.txt").exists()
        assert not (install / "_update_backup").exists()
        assert marker.read_text() == "new"
        assert "Update installed." in log.read_text()
    assert (install / "keep.txt").read_text() == "user file"  # untouched
    assert not work.exists()  # temp folder, script included, cleaned up
