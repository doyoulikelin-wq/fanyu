"""Run two isolated sites and the real sender/receiver without using the network."""

import hashlib
from contextlib import closing
from io import BytesIO
from types import SimpleNamespace

import av
import pytest
from PIL import Image

from server import sync_send
from server.app import bootstrap, create_app
from server.sync_receive import create_receiver

API = "/fy/api"
TOKEN = "17" * 32
PASSWORD = "temporary-test-password"


def ok(response):
    assert response.status_code == 200, response.get_data(as_text=True)
    return response.get_json()


class LocalTransport:
    def __init__(self, root):
        self.client = create_receiver(root, TOKEN, True).test_client()
        self.client.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + TOKEN
        self.offsets = []
        self.payload = bytearray()
        self.offers = []
        self.fail_at = None
        self.lose_commit = False

    def post(self, path, body):
        url = "/fy-sync/v1" + path
        if path == "/offer":
            self.offers.append(dict(body))
        if path.startswith("/part/"):
            offset = int(path.rsplit("/", 1)[1])
            self.offsets.append(offset)
            if self.fail_at == offset:
                self.fail_at = None
                raise OSError("test interruption")
            self.payload.extend(body)
            return ok(
                self.client.post(
                    url, data=body, content_type="application/octet-stream"
                )
            )
        result = ok(self.client.post(url, json=body))
        if path.startswith("/commit/") and self.lose_commit:
            self.lose_commit = False
            raise OSError("test response lost after delivery")
        return result


def new_site(root, employee):
    app = create_app(root, testing=True)
    bootstrap(app, "manager", PASSWORD, "test-invite")
    manager, user = app.test_client(), app.test_client()
    ok(
        manager.post(
            API + "/auth/login", json=dict(username="manager", password=PASSWORD)
        )
    )
    ok(
        user.post(
            API + "/auth/register",
            json=dict(
                username="local",
                password=PASSWORD,
                name=employee,
                department="体验店",
                invite="test-invite",
            ),
        )
    )
    return SimpleNamespace(root=root, manager=manager, user=user)


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setenv("FY_STORAGE", "local")
    monkeypatch.delenv("FY_OSS_DIR", raising=False)
    source = new_site(tmp_path / "cn", "国内同事")
    target = new_site(tmp_path / "sg", "新加坡同事")
    return source, target, LocalTransport(target.root)


@pytest.fixture
def photo():
    buf = BytesIO()
    Image.new("RGB", (128, 96), "red").save(buf, "JPEG")
    return buf.getvalue()


def upload(user, data, title, kind="image", filename="样片.jpg"):
    job = ok(
        user.post(
            API + "/uploads",
            json=dict(
                kind=kind,
                title=title,
                tags="体验",
                consent="production",
                filename=filename,
                size=len(data),
            ),
        )
    )
    url = f"{API}/uploads/{job['id']}"
    chunk = user.patch(
        url,
        data=data,
        content_type="application/octet-stream",
        headers={"Upload-Offset": "0"},
    )
    assert ok(chunk)["offset"] == len(data)
    return ok(user.post(url + "/finish", json={}))


def drain(worker, now=1000):
    for _ in range(20):
        if not worker.tick(now=now):
            return
    pytest.fail("sender did not reach idle state")


def media(client):
    return ok(client.get(API + "/items?kind=media"))["items"]


def check_preview_transfer(transport, original):
    assert transport.offers
    preview = bytes(transport.payload)
    assert preview and preview != original
    for offer in transport.offers:
        assert offer["variant"] == "preview-v1"
        assert offer["sha256"] == hashlib.sha256(preview).hexdigest()
        assert offer["size"] == len(preview)
        assert offer["original_sha256"] == hashlib.sha256(original).hexdigest()
        assert offer["original_size"] == len(original)
    return preview


def test_new_employee_uploads_reach_admin_without_merging_ids(pair, photo):
    cn, sg, transport = pair
    historical = upload(cn.user, photo, "历史资料")
    assert sync_send.initialize(cn.root) == historical["id"]
    for text in ("已有记录", "保留原始内容"):
        local = ok(sg.user.post(API + "/notes", json=dict(kind="idea", body=text)))
    submitted = upload(cn.user, photo, "当日新素材")
    assert (local["id"], local["user_id"]) == (submitted["id"], submitted["user_id"])
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker)
    [entry] = media(sg.manager)
    assert entry["title"] == submitted["title"] and entry["owner_name"] == "国内同事"
    assert entry["id"] != local["id"] and entry["user_id"] != local["user_id"]
    assert ok(sg.user.get(f"{API}/items/{local['id']}"))["body"] == local["body"]
    assert not media(sg.user)
    url = f"{API}/items/{entry['id']}"
    detail = ok(sg.manager.get(url))
    assert detail["source_code"] == submitted["code"] and detail["preview_only"]
    preview = check_preview_transfer(transport, photo)
    assert sg.manager.get(url + "/file").data == preview
    assert sg.manager.get(url + "/download").status_code == 403
    assert sg.user.get(url + "/file").status_code in (403, 404)
    assert cn.user.get(f"{API}/items/{submitted['id']}/download").data == photo
    assert not (sg.root / "media" / transport.offers[0]["key"]).exists()
    assert transport.offsets == [0]
    with closing(sync_send.Worker(cn.root, transport)) as restarted:
        assert not restarted.tick(now=2000)
    assert transport.offsets == [0] and len(media(sg.manager)) == 1


def test_upgrade_backfills_admin_previews_without_resending_employee(
    pair, photo, monkeypatch
):
    cn, sg, transport = pair
    historical = upload(cn.manager, photo, "启用前的管理员图片")
    assert sync_send.initialize(cn.root) == historical["id"]
    admin = upload(cn.manager, photo, "管理员图片")
    employee = upload(cn.user, photo, "员工图片")

    # The employee-only sender has already delivered a higher ID before upgrade.
    with monkeypatch.context() as old:
        old.setattr(sync_send, "QUERY", sync_send.QUERY + " AND u.role='employee'")
        with closing(sync_send.Worker(cn.root, transport)) as worker:
            drain(worker)
    [existing] = media(sg.manager)
    assert existing["source_code"] == employee["code"]
    transport.offers.clear()
    transport.payload.clear()
    with closing(sync_send.Worker(cn.root, transport)) as upgraded:
        assert upgraded.cutoff == historical["id"]
        drain(upgraded)
    [offer] = transport.offers
    assert offer["id"] == admin["id"]
    preview = check_preview_transfer(transport, photo)
    entries = media(sg.manager)
    assert len(entries) == 2
    by_source = {entry["source_code"]: entry for entry in entries}
    assert by_source[employee["code"]]["id"] == existing["id"]
    entry = by_source[admin["code"]]
    assert entry["preview_only"] and entry["user_id"] != existing["user_id"]
    local = ok(sg.manager.get(API + "/me"))["user"]
    owner = ok(sg.manager.get(f"{API}/users/{entry['user_id']}"))
    assert owner["name"] == local["name"] and owner["id"] != local["id"]
    assert owner["role"] == "employee"
    assert owner["username"] == f"cn:{admin['user_id']}"
    assert local["role"] == "admin"
    url = f"{API}/items/{entry['id']}"
    assert sg.manager.get(url + "/file").data == preview
    assert sg.manager.get(url + "/download").status_code == 403
    assert not media(sg.user)
    assert sg.user.get(url + "/file").status_code in (403, 404)
    assert not (sg.root / "media" / offer["key"]).exists()
    with closing(sync_send.Worker(cn.root, transport)) as restarted:
        assert not restarted.tick(now=2000)
    assert transport.offsets == [0, 0]


def test_sync_consent_then_account_deactivation_without_sending_file_again(pair, photo):
    cn, sg, transport = pair
    assert sync_send.initialize(cn.root) == 0
    item = upload(cn.user, photo, "样品拍摄")
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker)
        [imported] = media(sg.manager)
        url = f"{API}/items/{imported['id']}"
        assert ok(sg.manager.get(url))["consent"] == "production"
        ok(
            cn.user.patch(
                f"{API}/items/{item['id']}",
                json={"consent": "reference", "title": "仅作参考"},
            )
        )
        drain(worker)
        changed = ok(sg.manager.get(url))
        assert changed["consent"] == "reference" and changed["title"] == "仅作参考"
        ok(cn.manager.patch(f"{API}/users/{item['user_id']}", json={"active": False}))
        drain(worker)
        assert ok(sg.manager.get(url))["restricted"] is True
        assert sg.manager.get(url + "/file").status_code == 403
        assert sg.manager.get(url + "/download").status_code == 403
        assert ok(sg.user.get(API + "/me"))["user"]["active"] is True
    assert transport.offsets == [0] and len(media(sg.manager)) == 1


def test_interrupted_chunk_resumes_and_lost_confirmation_is_idempotent(
    pair, photo, monkeypatch
):
    cn, sg, transport = pair
    sync_send.initialize(cn.root)
    # Interrupt the preview stream after one successful block.
    split = 200
    monkeypatch.setattr(sync_send, "CHUNK", split)
    transport.fail_at = split
    upload(cn.user, photo, "断点续传")
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker, now=1000)
        assert transport.offsets == [0, split]
        assert not media(sg.manager)
    transport.lose_commit = True
    with closing(sync_send.Worker(cn.root, transport)) as restarted:
        assert not restarted.tick(now=1000)
        drain(restarted, now=2000)
        assert transport.offsets == [
            0,
            split,
            *range(split, len(transport.payload), split),
        ]
        [first] = media(sg.manager)
        assert not transport.lose_commit
    with closing(sync_send.Worker(cn.root, transport)) as restarted:
        assert restarted.tick(now=3000)
        assert not restarted.tick(now=4000)
    [entry] = media(sg.manager)
    assert entry["id"] == first["id"]
    assert transport.offsets == [0, split, *range(split, len(transport.payload), split)]
    preview = check_preview_transfer(transport, photo)
    assert sg.manager.get(f"{API}/items/{entry['id']}/file").data == preview
    assert sg.manager.get(f"{API}/items/{entry['id']}/download").status_code == 403


@pytest.mark.parametrize("uploader", ["user", "manager"])
def test_video_only_sends_a_reencoded_playback_copy_and_keeps_source_code(pair, uploader):
    cn, sg, transport = pair
    sender = getattr(cn, uploader)
    prior = ok(cn.user.post(API + "/notes", json=dict(kind="idea", body="过往记录")))
    assert sync_send.initialize(cn.root) == prior["id"]
    buf = BytesIO()
    with av.open(buf, "w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=6)
        stream.width, stream.height = 960, 540
        stream.pix_fmt = "yuv420p"
        for color in ("red", "green", "yellow", "blue", "purple", "orange"):
            frame = av.VideoFrame.from_image(Image.new("RGB", (960, 540), color))
            container.mux(stream.encode(frame))
        container.mux(stream.encode())
    movie = buf.getvalue()
    item = upload(sender, movie, "国内视频", "video", "样片.mp4")
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker)
    [target] = media(sg.manager)
    assert target["id"] == item["id"] and target["code"] == item["code"]
    assert target["preview_status"] == "ready" and target["ai_status"] == "none"
    preview = check_preview_transfer(transport, movie)
    with av.open(BytesIO(preview)) as container:
        video = container.streams.video[0]
        assert (
            video.codec_context.name == "h264" and max(video.width, video.height) <= 720
        )
        assert next(container.decode(video)).width > 0
    key = sg.root / "media" / transport.offers[0]["key"]
    assert not key.exists() and not key.is_symlink()
    assert key.with_suffix(".play").read_bytes() == preview
    url = f"{API}/items/{target['id']}"
    poster = sg.manager.get(url + "/poster")
    assert (
        poster.status_code == 200
        and poster.data == key.with_suffix(".jpg").read_bytes()
    )
    with Image.open(BytesIO(poster.data)) as image:
        image.verify()
    assert sg.manager.get(url + "/file").data == preview
    seek = sg.manager.get(url + "/file", headers={"Range": "bytes=5-24"})
    assert seek.status_code == 206 and seek.data == preview[5:25]
    assert sg.manager.get(url + "/download").status_code == 403
    assert sender.get(url + "/download").data == movie
    for suffix in ("/file", "/poster", "/download"):
        assert sg.user.get(url + suffix).status_code in (403, 404)
