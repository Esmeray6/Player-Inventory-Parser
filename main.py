import os
import sys
import tempfile

from flask import Flask, jsonify, render_template, request
from flask_compress import Compress

from parse import parse_mission
from rap import RapError
from updater import UpdateError, __version__, updater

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


def error_page(message: str, status: int = 400):
    return render_template("error.html", error_string=message), status


@app.context_processor
def inject_version():
    return {"app_version": __version__}


@app.route("/update/status")
def update_status():
    return jsonify(updater.status())


@app.route("/update/install", methods=["POST"])
def update_install():
    # Browsers can't send this header cross-site without a CORS preflight,
    # which this app never allows, so other websites can't trigger updates.
    if request.headers.get("X-Requested-With") != "fetch":
        return jsonify({"error": "Missing X-Requested-With header"}), 400
    try:
        updater.install(exit_app=lambda: os._exit(0))
    except UpdateError as error:
        return jsonify({"error": str(error)}), 409
    except Exception as error:
        return jsonify({"error": str(error)}), 500
    return jsonify({"installing": updater.status()["latest"]})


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

        # Binarized and text missions are both read directly in Python.
        try:
            mission_name, inventories = parse_mission(mission_path, equipment_path)
        except RapError:
            return error_page("This binarized mission.sqm is corrupt or incomplete.")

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
    print(f"Inventory Viewer {__version__}")
    updater.check_in_background()
    if MODE == 0:
        app.run(debug=True, host=host, port=port)
    else:
        from gevent.pywsgi import WSGIServer

        print(f"Running on: http://{host}:{port}")
        http_server = WSGIServer((host, port), app)
        http_server.serve_forever()
