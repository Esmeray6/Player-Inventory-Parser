import os
import subprocess
import sys
import tempfile

from flask import Flask, render_template, request
from flask_compress import Compress

from parse import parse_mission

try:
    import winreg
except ImportError:  # not on Windows (development/tests)
    winreg = None

# 0 for DEBUG, 1 for PRODUCTION; override with the SQM_PARSER_MODE env var.
MODE = int(os.environ.get("SQM_PARSER_MODE", "1"))
host = "127.0.0.1"
port = 8080

if MODE == 1:
    from gevent import monkey

    monkey.patch_all()

if getattr(sys, "frozen", False):
    template_folder = os.path.join(sys._MEIPASS, "templates")  # type: ignore
    static_folder = os.path.join(sys._MEIPASS, "static")  # type: ignore
    app = Flask(__name__, template_folder=template_folder, static_folder=static_folder)
else:
    app = Flask(__name__)

compress = Compress()
compress.init_app(app)


def get_arma3_tools_installation(*tools_paths: str) -> tuple[bool, str]:
    """Find a file in the Arma 3 Tools install via the Windows registry."""
    if winreg is None:
        return (False, "")
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, "Software\\Bohemia Interactive\\Arma 3 Tools"
        ) as arma3_tools:
            tools_path = winreg.QueryValueEx(arma3_tools, "path")[0]
    except OSError:
        return (False, "")
    tool_file_path = os.path.join(tools_path, *tools_paths)
    if not os.path.exists(tool_file_path):
        return (False, "")
    return (True, tool_file_path)


def is_binarized(path: str) -> bool:
    with open(path, "rb") as file:
        return file.read(4) == b"\0raP"


def error_page(message: str, status: int = 400):
    return render_template("error.html", error_string=message), status


init_tools_status, init_tools_path = get_arma3_tools_installation()
print("Arma 3 Tools path:", init_tools_path if init_tools_status else "not available")


@app.route("/")
def hello_world():
    return render_template("index.html")


@app.route("/fileUpload", methods=["POST"])
def file_upload():
    source_file = request.files.get("missionFile")
    if source_file is None or not source_file.filename:
        return error_page("Mission file not found")

    # A fresh directory per upload, so simultaneous uploads don't overwrite
    # each other and nothing is left behind afterwards.
    with tempfile.TemporaryDirectory(prefix="sqm_parser_") as work_dir:
        mission_path = os.path.join(work_dir, "mission.sqm")
        source_file.save(mission_path)

        equipment_path = None
        equipment_file = request.files.get("equipmentFile")
        if equipment_file is not None and equipment_file.filename:
            equipment_path = os.path.join(work_dir, "AET_equipment.sqf")
            equipment_file.save(equipment_path)

        # Only binarized missions need Arma 3 Tools; text missions parse as-is.
        if is_binarized(mission_path):
            tools_status, tools_path = get_arma3_tools_installation(
                "CfgConvert", "MissionDerap.bat"
            )
            if not tools_status:
                return error_page(
                    "This mission.sqm is binarized and Arma 3 Tools could not be found. "
                    "Install Arma 3 Tools (and launch it once), or save the mission "
                    "unbinarized in Eden."
                )
            subprocess.run([tools_path, mission_path], shell=True, check=False)
            if is_binarized(mission_path):
                return error_page("Arma 3 Tools could not debinarize this mission.sqm.")

        mission_name, inventories = parse_mission(mission_path, equipment_path)

    return render_template(
        "file_upload.html", mission_name=mission_name, response=inventories
    )


@app.errorhandler(404)
def page_not_found(error: Exception):
    return error_page("Not Found", 404)


@app.errorhandler(500)
def internal_server_error(error: Exception):
    return error_page("Internal Server Error. Perhaps wrong file format?", 500)


if __name__ == "__main__":
    if MODE == 0:
        app.run(debug=True, host=host, port=port)
    else:
        from gevent.pywsgi import WSGIServer

        print(f"Running on: http://{host}:{port}")
        http_server = WSGIServer((host, port), app)
        http_server.serve_forever()
