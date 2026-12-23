"""本地契约测试。真实 MCP 客户端、模拟 HTTP 接口和临时素材，不读取现有令牌。"""
import asyncio
import io
import json
import os
import sys
import threading
import tomllib
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_configuration():
    import fy_mcp as connector

    with TemporaryDirectory() as folder, patch.dict(os.environ, {"FY_TOKEN": ""}):
        root = Path(folder).resolve()
        first = "https://alpha.example.org/fy/api"
        with (patch.multiple(connector, ROOT=root, TOKEN_DIR=root / "credentials", API=""),
              patch.object(sys.stdin, "isatty", return_value=True),
              patch("builtins.input", return_value="https://alpha.example.org/fy/#account"),
              patch("getpass.getpass", return_value="dummy-for-first-site"),
              redirect_stdout(io.StringIO()) as output):
            connector.configure()
            config = output.getvalue()
            assert "dummy-for-first-site" not in config
            toml = tomllib.loads(config[config.index("[mcp_servers."):])
            env = toml["mcp_servers"]["fangyu"]["env"]
            assert env["FY_API_URL"] == first
            connector.API = first
            with connector.client() as client:
                assert client.headers["Authorization"] == "Bearer dummy-for-first-site"
            connector.API = "https://beta.example.org/fy/api"
            try:
                connector.client()
                raise AssertionError("A saved credential was used for a different site")
            except ValueError as exc:
                assert "FY_TOKEN" in str(exc)
            try:
                connector.local_path(str(connector.token_file(first).relative_to(root)))
                raise AssertionError("The credentials directory cannot be used as media")
            except ValueError:
                pass
        for address in ("", "http://alpha.example.org", "https://user@alpha.example.org", "https://alpha.example.org/wrong"):
            try:
                connector.api_url(address)
                raise AssertionError("Expected invalid portal address")
            except ValueError:
                pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, data, status=200):
        binary = isinstance(data, bytes)
        body = data if binary else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream" if binary else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def run_request(self):
        if self.headers.get("Authorization") != "Bearer test-only-fake":
            return self.send({"error": "invalid"}, 401)
        url = urlsplit(self.path)
        path = url.path.removeprefix("/fy/api/")
        data = self.rfile.read(int(self.headers.get("Content-length", 0)))
        if self.command == "GET":
            if path in {"users", "items"}:
                return self.send({"query": parse_qs(url.query)})
            if path == "items/7":
                return self.send({"id": 7, "kind": "video", "code": "M7", "size": 9, "filename": "../file.mp4", "consent": "production"})
            if path == "items/7/download":
                return self.send(b"somevideo")
            if path == "uploads/chat":
                return self.send({"offset": len(self.server.video)})
            if path == "stats":
                return self.send({"views": 13})
            if path == "items/101":
                return self.send({"error": "无权限"}, 403)
            if path == "items/103":
                return self.send({"error": "伪造错误提示"}, 401)
        if path == "uploads":
            self.server.meta = json.loads(data)
            self.server.video = b""
            return self.send({"id": "chat", "offset": 0, "chunk_size": 3})
        if path == "uploads/chat":
            if int(self.headers["Upload-Offset"]) != len(self.server.video) or len(data) > 3:
                return self.send({"error": "偏移或大小有误"}, 409)
            self.server.video += data
            if len(self.server.video) == 3:
                self.close_connection = True  # 模拟上传成功后确认响应丢失
                return
            return self.send({"offset": len(self.server.video)})
        if path == "uploads/chat/finish":
            return self.send({"video": self.server.video.decode(), **self.server.meta})
        if path == "items/7" and self.command == "PATCH" or path == "notes" and self.command == "POST":
            return self.send(json.loads(data))
        return self.send({"error": path}, 404)

    do_GET = do_PATCH = do_POST = run_request


async def exercise(url, root):
    config = StdioServerParameters(
        command=sys.executable, args=[str(Path(__file__).with_name("fy_mcp.py"))],
        env={"FY_TOKEN": "test-only-fake", "FY_DIR": str(root), "FY_API_URL": url})
    async with stdio_client(config) as io, ClientSession(*io) as session:
        await session.initialize()
        tools = (await session.list_tools()).tools
        assert len(tools) == 9
        assert {t.name for t in tools if t.annotations.readOnlyHint} == {"list_people", "search_items", "get_stats", "get_item"}

        async def call(name, fail=False, **kw):
            result = await session.call_tool(name, kw)
            assert result.isError == fail, (name, result)
            if fail:
                assert "test-only-fake" not in result.content[0].text
                return result.content[0].text
            return result.structuredContent

        assert (await call("list_people", q="方育"))["query"]["q"] == ["方育"]
        assert (await call("search_items", kind="idea", user_id=4, page=2))["query"]["page"] == ["2"]
        assert (await call("get_item", item_id=7))["kind"] == "video"
        assert (await call("get_stats"))["views"] == 13
        assert "无权限" in await call("get_item", fail=True, item_id=101)
        assert "令牌" in await call("get_item", fail=True, item_id=103)
        await call("search_items", fail=True, limit=101)
        await call("download_item", item_id=7, destination="../escape.mp4", fail=True)
        (root / "out").symlink_to(root.parent, target_is_directory=True)
        await call("download_item", item_id=7, destination="out/escape.mp4", fail=True)
        dest = (await call("download_item", item_id=7))["file"]
        assert Path(dest) == root / "M7.mp4" and Path(dest).read_bytes() == b"somevideo"
        await call("download_item", item_id=7, fail=True)
        assert Path(dest).read_bytes() == b"somevideo"
        note = await call("save_notes", body="推荐", kind="douyin", url="https://v.douyin.com/T/")
        assert note["url"] == "https://v.douyin.com/T/"
        sources = [{"id": 7, "usage": "画面"}]
        await call("upload_work", title="片", file="M7.mp4", sources=[], fail=True)
        await call("upload_work", title="片", file="../unsafe", sources=sources, fail=True)
        movie = await call("upload_work", title="片", file="M7.mp4", sources=sources, external_views=0)
        assert movie["video"] == "somevideo" and movie["sources"] == sources and movie["external_views"] == 0
        media = await call("upload_material", kind="video", file="M7.mp4", consent="reference")
        assert media["consent"] == "reference"
        assert (await call("update_item", item_id=7, tags="家电")) == {"tags": "家电"}
        assert await call("update_item", item_id=7, sources=sources, external_views=0) == {"sources": sources, "external_views": 0}
        await call("update_item", item_id=7, external_views=-1, fail=True)


def test_mcp():
    with TemporaryDirectory() as folder, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            asyncio.run(exercise(f"http://127.0.0.1:{server.server_port}/fy/api", Path(folder).resolve()))
        finally:
            server.shutdown()


if __name__ == "__main__":
    test_configuration()
    test_mcp()
    print("MCP stdio · configuration and 9 tools OK")
