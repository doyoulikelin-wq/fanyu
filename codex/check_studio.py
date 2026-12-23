"""An isolated two-employee acceptance test. Run via ../.venv/bin/python.

--models uses the installed voice and avatar weights. Otherwise the two inference
workers are replaced with fixtures, while downloads, rendering and uploads are real.
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
import threading
from argparse import Namespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
API = "/fy/api"


def website(tmp, real):
    from werkzeug.serving import WSGIRequestHandler, make_server

    sys.path.insert(0, str(HERE.parent))
    from server.app import bootstrap, create_app

    app = create_app(tmp / "db", testing=True)
    password = secrets.token_urlsafe(19)
    invite = secrets.token_hex(11)
    bootstrap(app, "lead", password, invite)
    boss, first, second = (app.test_client() for _ in range(3))

    def call(client, endpoint, **kw):
        res = client.post(API + endpoint, json=kw)
        assert res.status_code == 200, res.get_json()
        return res.get_json()

    for i, client in enumerate([first, second]):
        call(
            client,
            "/auth/register",
            username=f"qa{i}",
            name=["小甲", "小乙"][i],
            password=password,
            invite=invite,
        )
    call(boss, "/auth/login", username="lead", password=password)
    cred = call(boss, "/manage/tokens", name="check")
    for actor, filename, kind, consent in [
        (first, "参考音.wav", "voice", "synthesis"),
        (first, "导购.png", "image", "synthesis"),
        (second, "开门.png", "image", "production"),
        (second, "抽屉.png", "image", "reference"),
        (second, "导购.png", "image", "synthesis"),
    ]:
        buf = (HERE / "演示" / filename).read_bytes()
        job = call(
            actor,
            "/uploads",
            filename=filename,
            kind=kind,
            consent=consent,
            size=len(buf),
        )
        route = "/uploads/" + job["id"]
        for offset in range(0, len(buf), job["chunk_size"]):
            res = actor.patch(
                API + route,
                data=buf[offset : offset + job["chunk_size"]],
                headers={
                    "Upload-Offset": str(offset),
                    "Content-Type": "application/octet-stream",
                },
            )
            assert res.status_code == 200
        call(actor, route + "/finish")
    idea = call(second, "/notes", kind="idea", body="先问用户摆放位置")
    assert idea["id"] == 6
    call(first, "/notes", kind="douyin", url="分享 https://v.douyin.com/example/ 链接")

    class Quiet(WSGIRequestHandler):
        def log(self, *args, **kwargs):
            pass

    with make_server("127.0.0.1", 0, app, request_handler=Quiet) as srv:
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        py = HERE / (
            ".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python"
        )
        env = dict(
            os.environ,
            FY_API_URL=f"http://127.0.0.1:{srv.server_port}/fy/api",
            FY_TOKEN=cred["token"],
        )
        try:

            def run(step):
                subprocess.run(
                    [py, __file__, "--test-client", str(tmp), step], check=True, env=env
                )

            run("actual" if real else "fixtures")
            assert boss.get(API + "/stats").get_json()["work"] == 1
            result = first.patch(API + "/items/1", json={"consent": "production"})
            assert result.status_code == 200
            assert boss.get(API + "/items/8").get_json()["restricted"]
            run("revoked")
            assert boss.get(API + "/items/8/download").status_code == 403
        finally:
            srv.shutdown()
            thread.join()


def client(tmp, step):
    from PIL import Image

    import fy_studio as s
    import studio

    # Exercise the exact binding and search interface with an isolated credential store.
    studio.CONFIG = tmp / ".studio.local"
    s.site.TOKEN_DIR = tmp / "keys"
    token = os.environ.pop("FY_TOKEN")
    with (
        patch("builtins.input", return_value=s.site.API),
        patch("getpass.getpass", return_value=token),
        patch("sys.stdin.isatty", return_value=True),
    ):
        studio.bind()
    assert token not in studio.CONFIG.read_text()
    assert (
        studio.command(
            Namespace(
                command="find", keyword="", person=None, kind="inspiration", page=1
            )
        )["total"]
        == 2
    )
    data = json.loads((HERE / "演示/示例.json").read_text())
    data["voice"]["id"] = "M000001"
    data["shots"] = data["shots"][:2]
    data["shots"][0]["visual"] = 2
    data["shots"][1]["visual"] = 3
    data["ideas"] = ["I000006", "D000007"]
    s.WORK = tmp
    s.FOLDER = tmp / "作品"

    def error(fn, reason):
        try:
            fn()
        except ValueError as exc:
            assert reason in str(exc), str(exc)
        else:
            raise AssertionError("Expected denial: " + reason)

    if step == "revoked":
        for op in ("voice", "render", "save"):
            error(lambda op=op: s.produce("实测", op), "未获声音复刻授权")
        print("Revocation blocks preview, render, save and linked downloads.")
        return
    data["shots"][0]["visual"] = 5
    error(lambda: s.collect(data), "同一位员工")
    data["shots"][0]["visual"] = 2
    data["shots"][1]["visual"] = 4
    error(lambda: s.collect(data), "仅供参考")
    data["shots"][1]["visual"] = 3
    s.write(tmp / "实测.json", data)
    calls = []

    def fake(folder, script, *args):
        calls.append(script)
        if script == "fy_voice.py":
            for row in s.read(Path(args[0]))["lines"]:
                shutil.copy(HERE / "演示/参考音.wav", row["output"])
        else:
            # A PNG as a still is enough to test the assembly path without a GPU.
            with Image.open(args[1]) as img:
                img.save(args[5], format="PNG")

    with patch.object(s, "run_ai", fake if step == "fixtures" else s.run_ai):
        error(lambda: s.produce("实测", "save"), "尚未生成")
        voice = s.produce("实测", "voice")
        out = s.produce("实测", "render")
        assert voice["试听"] == out["试听"]
        assert s.produce("实测", "render")["审片"] == out["审片"]
        if step == "fixtures":
            assert calls == ["fy_voice.py", "fy_avatar.py"]
        assert s.produce("实测", "save")["已回存"] == "W000008"
        assert s.produce("实测", "save")["说明"] == "未重复上传"
        views = studio.command(
            Namespace(command="views", id="W000008", count=1280, url=None)
        )
        assert views["external_views"] == 1280 and views["views"] == 0
        assert len(out["来源"]) == 5
        for key in [1, 2, 3, 6, 7]:
            assert s.site.get_item(key)["works"][0]["code"] == "W000008"
        assert s.site.get_item(4)["works"] == []
        data["shots"][1]["speed"] = 0.93
        s.write(tmp / "实测.json", data)
        slower = s.produce("实测", "voice")
        assert Path(slower["试听"]).stat().st_size > Path(voice["试听"]).stat().st_size
        if step == "fixtures":
            assert calls == ["fy_voice.py", "fy_avatar.py"]
        data["shots"][1]["text"] = "换一句介绍"
        s.write(tmp / "实测.json", data)
        error(lambda: s.produce("实测", "save"), "尚未生成")
        if step == "fixtures":
            s.produce("实测", "voice")
            assert calls == ["fy_voice.py", "fy_avatar.py", "fy_voice.py"]
    print(
        "Studio QA OK:",
        step,
        "two users, five sources, one linked result, repeat-safe save.",
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--test-client"]:
        client(Path(sys.argv[2]), sys.argv[3])
    else:
        with TemporaryDirectory() as td:
            website(Path(td).resolve(), "--models" in sys.argv)
