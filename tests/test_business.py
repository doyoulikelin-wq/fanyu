"""Exercise the public HTTP contract against an empty, isolated FY instance."""

from io import BytesIO

import av
import pytest
from PIL import Image

from server.app import bootstrap, create_app

API = "/fy/api"
PASS = "test-only!8456"
INVITE = "TestInvite9846"


def ok(response):
    assert 200 <= response.status_code < 300, response.get_data(as_text=True)
    return response.get_json()


def denied(response):
    assert response.status_code in (403, 404), response.status_code


@pytest.fixture
def team(tmp_path):
    app = create_app(data_dir=tmp_path, testing=True)
    bootstrap(app, "boss", PASS, INVITE)
    boss, mei, wang = (app.test_client() for _ in range(3))
    ok(boss.post(API + "/auth/login", json=dict(username="boss", password=PASS)))
    for client, username, name in ((mei, "mei", "小梅"), (wang, "wang", "小王")):
        data = dict(username=username, name=name, department="体验店", invite=INVITE, password=PASS)
        account = ok(client.post(API + "/auth/register", json=data))
        assert account["user"]["role"] == "employee"
    return boss, mei, wang


@pytest.fixture(scope="module")
def photo():
    f = BytesIO()
    Image.new("RGB", (128, 128), "blue").save(f, "JPEG")
    return f.getvalue()


@pytest.fixture(scope="module")
def movie():
    f = BytesIO()
    with av.open(f, "w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=6)
        stream.cctx.width = stream.cctx.height = 64
        stream.cctx.pix_fmt = "yuv420p"
        for color in ("red", "orange", "yellow", "green", "blue", "purple"):
            frame = av.VideoFrame.from_image(Image.new("RGB", (64, 64), color))
            container.mux(stream.encode(frame))
        container.mux(stream.encode())
    return f.getvalue()


def start(client, content, **meta):
    path = API + "/uploads"
    if meta.get("kind") != "work":
        meta.update(kind="image", filename="展示图.jpg")
    result = ok(client.post(path, json=dict(size=len(content), **meta)))
    assert result["offset"] == 0
    return path + "/" + result["id"]


def chunk(client, path, content, offset=0):
    return client.patch(
        path,
        data=content,
        headers={"Upload-Offset": str(offset)},
        content_type="application/octet-stream",
    )


def upload(client, content, **meta):
    path = start(client, content, **meta)
    assert ok(chunk(client, path, content))["offset"] == len(content)
    return ok(client.post(path + "/finish", json={}))


def item(data):
    return f"{API}/items/{data['id']}"


def source(data, usage):
    return {"id": data["id"], "usage": usage}


def test_resume_once_and_private_download(team, photo):
    boss, mei, wang = team
    path = start(mei, photo, consent="production")
    assert ok(chunk(mei, path, photo[:180]))["offset"] == 180
    denied(wang.get(path))
    denied(chunk(wang, path, photo[180:], 180))
    assert mei.post(path + "/finish", json={}).status_code in (400, 409)
    assert chunk(mei, path, photo[:180]).status_code in (400, 409)
    offset = ok(mei.get(path))["offset"]
    assert offset == 180
    ok(chunk(mei, path, photo[offset:], offset))
    data = ok(mei.post(path + "/finish", json={}))
    assert ok(mei.post(path + "/finish", json={}))["id"] == data["id"]
    assert ok(mei.get(path))["item_id"] == data["id"]
    assert ok(boss.get(API + "/items?kind=media"))["total"] == 1
    assert ok(wang.get(API + "/items", query_string={"q": data["code"]}))["total"] == 0
    for suffix in ("", "/file", "/poster", "/download"):
        denied(wang.get(item(data) + suffix))
    denied(wang.patch(item(data), json={"title": "越权修改"}))
    assert boss.get(item(data) + "/download").data == photo
    ok(boss.patch(item(data), json={"tags": "绿色家电,空调"}))
    found = ok(boss.get(API + "/items", query_string={"q": "绿色家电"}))
    assert [row["id"] for row in found["items"]] == [data["id"]]


def test_douyin_share(team):
    boss, mei, wang = team
    url = "https://v.douyin.com/aB09Jdxy/"
    data = {
        "kind": "douyin",
        "body": "转场很干净",
        "url": f"3.56 复制打开抖音，看看这条视频 {url} 12/14",
    }
    link = ok(mei.post(API + "/notes", json=data))
    assert ok(boss.get(item(link)))["url"] == url
    denied(wang.get(item(link)))
    for bad in (
        "https://v.douyin.com.example.org/a",
        "https://douyin.com@evil.example/a",
        "https://fakedouyin.com/abc",
        "只有文字",
    ):
        assert mei.post(API + "/notes", json={**data, "url": bad}).status_code == 400
    assert ok(boss.get(API + "/items?kind=douyin"))["total"] == 1


def test_work_origins_reindex_views_and_withdrawal(team, photo, movie):
    boss, mei, wang = team
    image = upload(mei, photo, consent="production")
    idea = ok(wang.post(API + "/notes", json={"kind": "idea", "body": "展示门店节能样板间"}))
    src = [source(image, "画面"), source(idea, "灵感")]
    meta = dict(kind="work", title="节能家电", filename="成片.mp4", sources=src)
    denied(mei.post(API + "/uploads", json=dict(size=len(movie), **meta)))
    work = upload(boss, movie, **meta)
    path = item(work)
    assert {s["owner_name"] for s in ok(boss.get(path))["sources"]} == {"小梅", "小王"}
    for author, own in ((mei, image), (wang, idea)):
        personal = ok(author.get(API + "/items?kind=submissions"))
        assert [it["id"] for it in personal["items"]] == [own["id"]]
        assert ok(author.get(API + "/items?kind=work"))["total"] == 1
        assert [s["id"] for s in ok(author.get(path))["sources"]] == [own["id"]]
        assert [w["id"] for w in ok(boss.get(item(own)))["works"]] == [work["id"]]
        assert ok(boss.get(f"{API}/items?kind=work&user_id={own['user_id']}"))["total"] == 1

    for _ in range(2):
        assert ok(mei.post(path + "/play", json={}))["views"] == 1
    assert ok(wang.post(path + "/play", json={}))["views"] == 2
    denied(mei.patch(path, json={"external_views": 900}))
    edit = ok(
        boss.patch(
            path, json={"external_views": 600, "url": "https://www.douyin.com/video/123456789"}
        )
    )
    assert (edit["external_views"], edit["views"]) == (600, 2)
    for sources in ([], [source(image, "形象合成")], [source(image, "灵感")]):
        assert boss.patch(path, json={"sources": sources}).status_code in (400, 403, 409)
    assert len(ok(boss.get(path))["sources"]) == 2
    ok(boss.patch(path, json={"sources": src[:1]}))
    assert not ok(boss.get(item(idea)))["works"]
    denied(wang.get(path))
    assert boss.get(path + "/download").data == movie
    ok(mei.patch(item(image), json={"consent": "reference"}))
    assert ok(boss.get(path))["restricted"]
    for suffix in ("/file", "/download"):
        denied(boss.get(path + suffix))


def test_token_scopes_and_revocation(team, photo):
    boss, mei, wang = team
    denied(wang.get(API + "/users"))
    denied(wang.get(API + "/manage"))
    image = upload(mei, photo, consent="production")
    secret = ok(boss.post(API + "/manage/tokens", json={"name": "集成测试"}))
    bot = boss.application.test_client(use_cookies=False)
    bot.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + secret["token"]
    assert bot.get(item(image) + "/download").data == photo
    denied(bot.get(API + "/manage"))
    denied(bot.patch(item(image), json={"consent": "synthesis"}))
    denied(bot.post(f"{API}/users/{image['user_id']}/reset", json={}))
    assert boss.delete(f"{API}/manage/tokens/{secret['id']}").status_code in (200, 204)
    assert bot.get(item(image) + "/download").status_code == 401
    ok(boss.patch(f"{API}/users/{image['user_id']}", json={"active": False}))
    assert mei.get(item(image)).status_code in (401, 403)


def test_archive_preserves_downloads_permissions_and_local_history(team, photo, movie, monkeypatch):
    from contextlib import closing
    from hashlib import sha256

    from server.archive import archive_next
    from server.db import connect

    boss, mei, wang = team
    root = boss.application.config["DATA"]
    oss = root / "simulated-oss"
    for folder in ("originals", "works"):
        (oss / folder).mkdir(parents=True)
    monkeypatch.delenv("FY_OSS_DIR", raising=False)
    history = upload(mei, photo, consent="production")
    monkeypatch.setenv("FY_OSS_DIR", str(oss))
    image = upload(mei, photo, consent="production")
    work = upload(
        boss, movie, kind="work", title="展示", filename="展示.mp4", sources=[source(image, "画面")]
    )
    files = [(image, "originals", photo), (work, "works", movie)]
    for record, _, content in files:
        assert boss.get(item(record) + "/download").data == content

    with closing(connect(root)) as db:
        assert archive_next(db, root, oss)
        assert archive_next(db, root, oss)
        assert not archive_next(db, root, oss)
        for record, folder, content in files:
            key, digest, verified = db.execute(
                "SELECT file_key,sha256,verified_at FROM items JOIN media_archive ON item_id=id "
                "WHERE id=?",
                (record["id"],),
            ).fetchone()
            assert verified and digest == sha256(content).hexdigest()
            local = root / "media" / key
            assert local.is_symlink() and local.samefile(oss / folder / key)
            assert local.read_bytes() == content

    secret = ok(boss.post(API + "/manage/tokens", json={"name": "工作室"}))
    bot = boss.application.test_client(use_cookies=False)
    bot.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + secret["token"]
    for record, _, content in files:
        path = item(record) + "/download"
        denied(wang.get(path))
        for client in (boss, bot):
            partial = client.get(path, headers={"Range": "bytes=10-34"})
            assert partial.status_code == 206 and "Location" not in partial.headers
            assert partial.headers["Content-Range"] == f"bytes 10-34/{len(content)}"
            assert partial.data == content[10:35]

    oss.rename(root / "offline")
    for record, _, _ in files:
        unavailable = boss.get(item(record) + "/download")
        assert unavailable.status_code == 503 and "Location" not in unavailable.headers
    assert boss.get(item(history) + "/download").data == photo
    (root / "offline").rename(oss)
    assert bot.get(item(work) + "/download").data == movie
    ok(mei.patch(item(image), json={"consent": "reference"}))
    for client in (boss, bot):
        for action in ("/file", "/download"):
            assert client.get(item(work) + action).status_code == 403


def test_archive_retries_without_discarding_local_original(team, photo, monkeypatch):
    from contextlib import closing

    from server import archive
    from server.db import connect

    boss, mei, _ = team
    root = boss.application.config["DATA"]
    oss = root / "test-store"
    (oss / "originals").mkdir(parents=True)
    monkeypatch.setenv("FY_OSS_DIR", str(oss))
    image = upload(mei, photo, consent="production")
    with closing(connect(root)) as db:
        key = db.execute("SELECT file_key FROM items WHERE id=?", (image["id"],)).fetchone()[0]
        src = root / "media" / key
        with monkeypatch.context() as patch:
            patch.setattr(archive, "_digest", lambda _: "mismatch")
            assert archive.archive_next(db, root, oss)
        assert not src.is_symlink() and src.read_bytes() == photo
        assert boss.get(item(image) + "/download").data == photo
        assert not archive.archive_next(db, root, oss)
        db.execute("UPDATE media_archive SET retry_at=0")
        assert archive.archive_next(db, root, oss)
        assert src.is_symlink() and src.read_bytes() == photo
