"""Run .venv/bin/python codex/check_api.py from fy. For read-only live checks:
FY_API_URL and FY_TOKEN set via environment, codex/.venv/bin/python codex/check_api.py --online [--item 123]
"""
import argparse
import asyncio
import os
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread

HERE = Path(__file__).resolve().parent


async def check(args, root):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {"FY_TOKEN": os.environ["FY_TOKEN"], "FY_DIR": str(root)}
    env["FY_API_URL"] = os.environ["FY_API_URL"]
    cfg = StdioServerParameters(command=sys.executable, args=[str(HERE / "fy_mcp.py")], env=env)
    async with stdio_client(cfg) as io, ClientSession(*io) as session:
        await session.initialize()

        async def call(tool, denied=False, **fields):
            result = await session.call_tool(tool, fields)
            if result.isError != denied:
                raise RuntimeError(f"{tool} failed or returned unexpected access")
            return result.structuredContent

        assert "views" in await call("get_stats")
        assert "items" in await call("list_people", limit=1)
        assert "items" in await call("search_items", limit=1)
        if args.item:
            entry = await call("get_item", item_id=args.item)
            found = await call("search_items", q=entry["code"], kind=entry["kind"])
            assert any(x["id"] == entry["id"] for x in found["items"])
            if entry["filename"]:
                saved = await call("download_item", item_id=args.item)
                assert Path(saved["file"]).stat().st_size == entry["size"]
            for key, reverse in [("sources", "works"), ("works", "sources")]:
                for link in entry[key]:
                    other = await call("get_item", item_id=link["id"])
                    assert any(x["id"] == entry["id"] and x["usage"] == link["usage"] for x in other[reverse])
        if args.online:
            print("MCP read-only OK", "+ item" if args.item else "")
            return

        img = await call("upload_material", kind="image", file="测试.jpg", consent="production")
        await call("update_item", item_id=img["id"], tags="效果检查")
        assert (await call("search_items", q="效果检查"))["total"] == 1
        note = await call("save_notes", kind="idea", body="夏季节能")
        share = await call("save_notes", kind="douyin", body="节能", url="分享 https://v.douyin.com/QA12/ 链接")
        assert share["url"] == "https://v.douyin.com/QA12/"
        employee = (await call("list_people", q="小方"))["items"][0]
        reference = (await call("search_items", user_id=employee["id"], kind="idea"))["items"][0]
        media = dict(file="测试.mp4", title="测试成片")
        await call("upload_work", denied=True, sources=[dict(id=img["id"], usage="形象合成")], **media)
        sources = [dict(id=img["id"], usage="画面"), dict(id=note["id"], usage="灵感")]
        sources.append(dict(id=reference["id"], usage="灵感"))
        work = await call("upload_work", **media, sources=sources)
        assert len(work["sources"]) == 3
        assert (await call("search_items", user_id=employee["id"], kind="work"))["total"] == 1
        changed = await call("update_item", item_id=work["id"], external_views=50, sources=sources[:1])
        assert changed["external_views"] == 50 and changed["views"] == 0
        assert (await call("search_items", user_id=employee["id"], kind="work"))["total"] == 0
        assert not (await call("get_item", item_id=note["id"]))["works"]
        assert (await call("get_item", item_id=img["id"]))["works"][0]["id"] == work["id"]
        saved = await call("download_item", item_id=work["id"])
        assert Path(saved["file"]).read_bytes() == (root / "测试.mp4").read_bytes()
        print("Local Flask + SQLite + Codex MCP: 9 tools OK")


def local(root):
    from PIL import Image
    from imageio_ffmpeg import get_ffmpeg_exe
    from werkzeug.serving import make_server
    sys.path.insert(0, str(HERE.parent))
    from server.app import bootstrap, create_app
    app = create_app(root / "db", testing=True)
    password = secrets.token_urlsafe(24)
    invite = secrets.token_urlsafe()
    bootstrap(app, "localtest", password, invite)
    employee = app.test_client()
    assert employee.post("/fy/api/auth/register", json={"name":"小方","username":"fang","password":password,"invite":invite}).is_json
    assert employee.post("/fy/api/notes", json={"kind":"idea", "body":"展示节能方案"}).status_code == 200
    web = app.test_client()
    web.post("/fy/api/auth/login", json={"username": "localtest", "password": password})
    secret = web.post("/fy/api/manage/tokens", json={"name": "MCP"}).get_json()
    Image.new("RGB", (100, 100), "blue").save(root / "测试.jpg")
    subprocess.run([get_ffmpeg_exe(), "-loglevel", "error", "-f", "lavfi", "-i", "color=blue:s=128x128:d=1",
                    str(root / "测试.mp4")], check=True)
    with make_server("127.0.0.1", 0, app) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            env = dict(os.environ, FY_TOKEN=secret["token"], FY_API_URL=f"http://127.0.0.1:{server.server_port}/fy/api")
            subprocess.run([HERE / ".venv/bin/python", __file__, "--local-client", root], check=True, env=env)
        finally:
            server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--online", action="store_true")
    parser.add_argument("--item", type=int)
    parser.add_argument("--local-client", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.local_client:
        assert os.environ["FY_API_URL"].startswith("http://127.0.0.1:") and not args.online
        asyncio.run(check(args, args.local_client))
    else:
        with TemporaryDirectory() as folder:
            if args.online:
                if not os.environ.get("FY_TOKEN") or not os.environ.get("FY_API_URL"):
                    raise SystemExit("FY_API_URL and FY_TOKEN required")
                asyncio.run(check(args, Path(folder)))
            else:
                local(Path(folder))
