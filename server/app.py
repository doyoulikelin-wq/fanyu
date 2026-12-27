import os
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from flask import Flask, send_file
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from . import auth, insights, items, uploads
from .auth import bootstrap as bootstrap
from .common import Problem, admin, web_only
from .db import close_db, init_db
from .oss_storage import StorageError
from .storage import direct_uploads, storage
from .studio_package import STUDIO_NAME, studio_zip

BASE = Path(__file__).resolve().parents[1]


def create_app(data_dir=None, testing=False):
    app = Flask(__name__, static_folder=None)
    app.config.update(
        DATA=Path(data_dir or os.environ.get("FY_DATA", BASE / "data")).resolve(),
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
        TESTING=testing,
    )
    if direct_uploads():
        storage()
    init_db(app.config["DATA"])
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)
    app.teardown_appcontext(close_db)
    app.before_request(auth.authorize)
    app.after_request(auth.response_headers)
    for bp in (auth.bp, items.bp, uploads.bp, insights.bp):
        app.register_blueprint(bp, url_prefix="/fy/api")

    @app.errorhandler(Problem)
    def invalid(exc):
        return {"error": exc.message}, exc.status

    @app.errorhandler(StorageError)
    def storage_failure(exc):
        app.logger.warning("OSS request failed (%s)", type(exc).__name__)
        return {"error": "素材存储服务暂不可用，请稍后重试"}, 503

    @app.errorhandler(HTTPException)
    def http_error(exc):
        return {
            "error": {404: "内容不存在", 413: "文件分片过大", 405: "不支持的操作"}.get(
                exc.code, "暂时无法处理请求"
            )
        }, exc.code

    @app.get("/fy/api/manage/studio")
    def studio():
        admin()
        web_only()
        return send_file(
            studio_zip(),
            as_attachment=True,
            download_name=f"{STUDIO_NAME}.zip",
            mimetype="application/zip",
        )

    @app.get("/fy/api/manage/connector")
    def connector():
        admin()
        web_only()
        buf = BytesIO()
        with ZipFile(buf, "w", compression=ZIP_DEFLATED) as zipfile:
            for name in ("fy_mcp.py", "README.md", "requirements.txt"):
                zipfile.write(BASE / "codex" / name, "fy-codex/" + name)
        buf.seek(0)
        return send_file(
            buf, as_attachment=True, download_name="fy-codex.zip", mimetype="application/zip"
        )

    return app
