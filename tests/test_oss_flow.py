"""Drive the regular API with a private in-memory OSS transport, including retry boundaries."""

import wave
from io import BytesIO
from types import SimpleNamespace

import av
import pytest
from PIL import Image

from server import preview, storage, uploads
from server.app import bootstrap, create_app
from server.db import connect, init_db
from server.oss_storage import Part, StorageError, UploadNotFound

API = "/fy/api"


class Bucket:
    location = "mock/fangyu"

    def __init__(self):
        self.objects = {}
        self.jobs = {}
        self.aborted = []

    def initiate(self, key):
        assert key.startswith("media/") and key not in self.objects
        self.jobs[key] = {}
        return "job-" + key

    def sign_part(self, key, upload_id, number, size):
        assert upload_id == "job-" + key and key in self.jobs
        return {
            "url": f"https://oss.example/{key}?partNumber={number}",
            "headers": {"Content-Type": "application/octet-stream"},
        }

    def list_parts(self, key, upload_id):
        if key not in self.jobs:
            raise UploadNotFound()
        return [Part(n, len(b), f"tag{n}") for n, b in sorted(self.jobs[key].items())]

    def complete(self, key, upload_id, parts):
        assert self.list_parts(key, upload_id) == parts
        self.objects[key] = b"".join(self.jobs[key][p.number] for p in parts)
        del self.jobs[key]

    def abort(self, key, upload_id):
        if key not in self.jobs:
            raise UploadNotFound()
        self.aborted.append(key)
        del self.jobs[key]

    def head(self, key):
        return SimpleNamespace(size=len(self.objects[key])) if key in self.objects else None

    def upload(self, key, path, mime):
        assert key not in self.objects
        self.objects[key] = path.read_bytes()

    def download(self, key, path):
        path.write_bytes(self.objects[key])

    def open_for_inspection(self, key, size):
        assert len(self.objects[key]) == size
        return BytesIO(self.objects[key])

    def open_stream(self, key, start=None, end=None):
        return BytesIO(self.objects[key][start : end + 1 if end is not None else None])


@pytest.fixture
def world(tmp_path, monkeypatch):
    bucket = Bucket()
    monkeypatch.setattr(storage, "_client", lambda: bucket)
    monkeypatch.setenv("FY_STORAGE", "oss")
    app = create_app(tmp_path, testing=True)
    password = "sample-test-1"
    bootstrap(app, "manager", password, "invite")
    manager, author, other = [app.test_client() for _ in range(3)]
    assert (
        manager.post(
            API + "/auth/login", json=dict(username="manager", password=password)
        ).status_code
        == 200
    )
    for c, name in ((author, "usera"), (other, "userb")):
        assert (
            c.post(
                API + "/auth/register",
                json=dict(username=name, password=password, name=name, invite="invite"),
            ).status_code
            == 200
        )
    db = connect(tmp_path)
    yield SimpleNamespace(
        store=bucket, root=tmp_path, manager=manager, author=author, other=other, db=db
    )
    db.close()


def photo():
    buf = BytesIO()
    Image.new("RGB", (80, 50), "yellow").save(buf, "PNG")
    return buf.getvalue()


def start(world, content, **meta):
    client = world.manager if meta.get("kind") == "work" else world.author
    payload = {
        "filename": "演示.dat",
        "kind": "image",
        "size": len(content),
        "consent": "production",
        **meta,
    }
    r = client.post(API + "/uploads", json=payload)
    assert r.status_code == 200 and r.json["storage"] == "oss"
    assert not {"key", "upload_id", "location", "file_key"} & r.json.keys()
    return client, API + "/uploads/" + r.json["id"], next(reversed(world.store.jobs))


def transfer(w, content, **meta):
    c, path, key = start(w, content, **meta)
    args = dict(offset=0, size=len(content))
    assert c.post(path + "/part", json=args).status_code == 200
    w.store.jobs[key][1] = content
    assert c.post(path + "/confirm", json=args).json["offset"] == len(content)
    r = c.post(path + "/finish", json={})
    assert r.status_code == 200, r.json
    return key, r.json


def test_resume_permissions_range_and_preview(world, monkeypatch):
    w = world
    body = photo()
    monkeypatch.setattr(uploads, "CHUNK", 90)
    assert 90 < len(body) < 180
    c, route, key = start(w, body)
    first = dict(offset=0, size=90)
    assert w.other.post(route + "/part", json=first).status_code == 404
    assert w.other.get(route).status_code == 404
    assert c.patch(route, data=body, content_type="application/octet-stream").status_code == 409
    for bad in (dict(offset=0, size=89), dict(offset=1, size=90), dict(offset=False, size=90)):
        assert c.post(route + "/part", json=bad).status_code == 400
    assert c.post(route + "/part", json=first).json["url"].endswith("partNumber=1")
    assert c.post(route + "/confirm", json=first).status_code == 409
    w.store.jobs[key][1] = b"x"
    assert c.post(route + "/confirm", json=first).status_code == 409
    assert c.post(route + "/finish", json={}).status_code == 409
    w.store.jobs[key][1] = body[:90]
    # Direct PUT succeeded, but the browser lost the response before confirming.
    assert c.get(route).json["offset"] == 90
    last = dict(offset=90, size=len(body) - 90)
    assert c.post(route + "/part", json=last).json["url"].endswith("partNumber=2")
    w.store.jobs[key][2] = body[90:]
    assert c.post(route + "/confirm", json=last).json == {"offset": len(body)}
    assert w.other.post(route + "/finish", json={}).status_code == 404
    r = c.post(route + "/finish", json={})
    assert r.status_code == 200 and r.json["filename"] == "演示.png"
    assert c.post(route + "/finish", json={}).json["id"] == r.json["id"]
    assert c.get(route).json["item_id"] == r.json["id"]
    assert c.post(route + "/part", json=last).status_code == 409
    assert w.store.objects[key] == body
    item = API + "/items/" + str(r.json["id"])
    for path in ("/file", "/poster", "/download"):
        assert w.other.get(item + path).status_code == 404
    assert preview.next_preview(w.db, w.root)
    assert w.store.objects[key + ".jpg"].startswith(b"\xff\xd8")
    assert (
        c.get(item + "/poster").data == c.get(item + "/file").data == w.store.objects[key + ".jpg"]
    )
    dl = w.manager.get(item + "/download")
    assert dl.data == body and dl.headers["Content-Disposition"].startswith("attachment")
    for header, expected in [
        ("bytes=2-20", body[2:21]),
        ("bytes=7-", body[7:]),
        ("bytes=-6", body[-6:]),
    ]:
        r = c.get(item + "/download", headers={"Range": header})
        assert r.status_code == 206 and r.data == expected
        assert r.headers["Content-Range"].endswith("/" + str(len(body)))
    assert c.get(item + "/download", headers={"Range": "bytes=99999-"}).status_code == 416
    assert c.head(item + "/download").content_length == len(body)
    assert not list((w.root / "media").iterdir()) and not list((w.root / "uploads").iterdir())
    with storage.workspace(w.root, key[6:], w.store.location, len(body), image_only=True) as (
        src,
        poster,
        _,
    ):
        assert not src.exists() and poster.read_bytes() == w.store.objects[key + ".jpg"]
    assert not poster.exists()


def test_confirmed_object_recovery_and_config_guard(world, monkeypatch):
    w = world
    body = photo()
    c, route, key = start(w, body)
    w.store.jobs[key][1] = body
    w.store.complete(key, "", w.store.list_parts(key, ""))
    assert c.get(route).json["offset"] == len(body)
    iid = c.post(route + "/finish", json={}).json["id"]
    w.store.location = "other/fangyu"
    assert c.get(f"{API}/items/{iid}/download").status_code == 503

    def broken():
        raise StorageError("must never leak sensitive details")

    monkeypatch.setattr(storage, "_client", broken)
    r = c.post(
        API + "/uploads", json=dict(kind="image", size=5, filename="safe.png", consent="production")
    )
    assert r.status_code == 503 and b"sensitive" not in r.data
    assert not list((w.root / "media").iterdir())


def test_rejected_media_and_expired_job(world):
    w = world
    c, route, key = start(w, b"bad")
    w.store.jobs[key][1] = b"bad"
    assert c.post(route + "/finish", json={}).status_code == 400
    assert c.get(API + "/items").json["total"] == 0
    _, pending, orphan = start(w, b"pending")
    w.db.execute("UPDATE uploads SET updated=1")
    preview.cleanup(w.db, w.root)
    assert w.store.aborted == [orphan] and c.get(pending).status_code == 404
    assert key in w.store.objects and not list((w.root / "media").iterdir())


def test_cleanup_recovers_interrupted_merge(world):
    body = photo()
    c, path, key = start(world, body)
    world.store.jobs[key][1] = body
    world.store.complete(key, "", world.store.list_parts(key, ""))
    world.db.execute("UPDATE uploads SET updated=1")
    preview.cleanup(world.db, world.root)
    preview.cleanup(world.db, world.root)
    assert c.get(path).json["offset"] == len(body)
    assert c.post(path + "/finish", json={}).status_code == 200


def test_cutover_keeps_completed_items_and_restarts_incomplete_local_jobs(world, monkeypatch):
    w, body = world, photo()
    c = w.author
    monkeypatch.setenv("FY_STORAGE", "local")
    paths = []
    for _ in range(2):
        job = c.post(
            API + "/uploads",
            json=dict(kind="image", filename="test.png", size=len(body), consent="reference"),
        ).json
        assert job["storage"] == "local"
        path = API + "/uploads/" + job["id"]
        assert (
            c.patch(
                path,
                headers={"Upload-Offset": "0"},
                content_type="application/octet-stream",
                data=body,
            ).status_code
            == 200
        )
        paths.append(path)
    iid = c.post(paths[0] + "/finish", json={}).json["id"]
    # Reproduce the v2 schema with existing local items and one unfinished upload.
    w.db.executescript(
        "DROP TABLE oss_uploads; DROP TABLE oss_media; DROP TABLE media_archive; PRAGMA user_version=2;"
    )
    init_db(w.root)
    init_db(w.root)
    assert w.db.execute("PRAGMA user_version").fetchone()[0] == 4
    assert w.db.execute("SELECT count(*) FROM media_archive").fetchone()[0] == 0
    monkeypatch.setenv("FY_STORAGE", "oss")
    assert c.get(paths[0]).json["item_id"] == iid
    assert c.get(f"{API}/items/{iid}/download").data == body
    assert c.get(paths[1]).status_code == 404
    assert c.post(paths[1] + "/finish", json={}).status_code == 404
    monkeypatch.setenv("FY_OSS_DIR", str(w.root / "mounted"))
    _, second = transfer(w, body)
    assert second["id"] != iid
    assert w.db.execute("SELECT count(*) FROM oss_media").fetchone()[0] == 1
    assert w.db.execute("SELECT count(*) FROM media_archive").fetchone()[0] == 0


@pytest.mark.parametrize("kind", ["voice", "audio"])
def test_audio_and_recordings_use_private_storage(world, kind):
    buf = BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(32000))
    audio = buf.getvalue()
    key, item = transfer(world, audio, kind=kind)
    assert preview.next_preview(world.db, world.root)
    url = f"{API}/items/{item['id']}"
    assert world.author.get(url + "/file").data == world.store.objects[key] == audio
    assert world.author.get(url + "/poster").status_code == 404
    assert world.other.get(url + "/download").status_code == 404
    assert not list((world.root / "media").iterdir())


def test_work_video_preview_and_consent_revocation(world):
    w = world
    _, image = transfer(w, photo())
    buf = BytesIO()
    with av.open(buf, "w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=6)
        stream.cctx.width = stream.cctx.height = 64
        stream.cctx.pix_fmt = "yuv420p"
        for color in ("blue", "purple", "pink"):
            container.mux(
                stream.encode(av.VideoFrame.from_image(Image.new("RGB", (64, 64), color)))
            )
        container.mux(stream.encode())
    movie = buf.getvalue()
    key, work = transfer(
        w, movie, kind="work", sources=[dict(id=image["id"], usage="画面")], title="成片"
    )
    assert preview.next_preview(w.db, w.root) and preview.next_preview(w.db, w.root)
    path = API + "/items/" + str(work["id"])
    assert w.manager.get(path + "/download").data == movie
    assert w.author.get(path + "/download").status_code == 403
    assert w.author.get(path + "/file").data == w.store.objects[key + ".play"]
    assert w.manager.get(path + "/poster").data == w.store.objects[key + ".jpg"]
    assert (
        w.author.patch(f"{API}/items/{image['id']}", json=dict(consent="reference")).status_code
        == 200
    )
    for action in ("/file", "/poster", "/download"):
        assert w.manager.get(path + action).status_code == 403
    assert not list((w.root / "media").iterdir())
