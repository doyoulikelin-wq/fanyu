"""Exercise a private sync receiver and a separate management app on a temporary site."""

import hashlib
import json
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from server.app import bootstrap, create_app
from server.db import connect
from server.sync_receive import create_receiver

API = "/fy/api"
SYNC = "/fy-sync/v1"
TOKEN = "ac" * 32
PASS = "test-only-4682"


def ok(response):
    assert 200 <= response.status_code < 300, response.get_data(as_text=True)
    return response.get_json()


def receiver(root, archive=True):
    client = create_receiver(root, TOKEN, archive).test_client()
    client.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + TOKEN
    return client


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("FY_STORAGE", "local")
    monkeypatch.delenv("FY_OSS_DIR", raising=False)
    app = create_app(tmp_path, testing=True)
    bootstrap(app, "manager", PASS, "test-invite")
    manager, other = app.test_client(), app.test_client()
    ok(manager.post(API + "/auth/login", json=dict(username="manager", password=PASS)))
    account = ok(
        other.post(
            API + "/auth/register",
            json=dict(
                username="local",
                name="本地员工",
                invite="test-invite",
                password=PASS,
            ),
        )
    )["user"]
    local = ok(other.post(API + "/notes", json=dict(kind="idea", body="原有记录")))
    buf = BytesIO()
    Image.new("RGB", (128, 96), "blue").save(buf, "JPEG")
    data = buf.getvalue()
    original = BytesIO()
    Image.new("RGB", (1920, 1440), "blue").save(original, "PNG")
    source = original.getvalue()
    # Two sites originating from the same snapshot can allocate the same numeric IDs.
    meta = dict(
        id=local["id"],
        owner=account["id"],
        key="ab" * 20,
        name="国内员工",
        department="体验店",
        active=True,
        kind="image",
        title="蓝色样片",
        body="测试用图片",
        tags="样品",
        filename="蓝图.png",
        consent="production",
        created_at="2026-12-01T08:00:00+00:00",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        variant="preview-v1",
        original_size=len(source),
        original_sha256=hashlib.sha256(source).hexdigest(),
        width=1920,
        height=1440,
        duration=0,
        mime="image/png",
        revision=1,
    )
    db = connect(tmp_path)
    try:
        yield SimpleNamespace(
            root=tmp_path,
            app=app,
            manager=manager,
            other=other,
            db=db,
            sync=receiver(tmp_path),
            meta=meta,
            data=data,
        )
    finally:
        db.close()


def offer(site, **changes):
    return ok(site.sync.post(SYNC + "/offer", json={**site.meta, **changes}))


def part(site, offset, data):
    return site.sync.post(
        f"{SYNC}/part/{site.meta['key']}/{offset}",
        data=data,
        content_type="application/octet-stream",
    )


def commit(site):
    return site.sync.post(
        f"{SYNC}/commit/{site.meta['key']}", json={"revision": site.meta["revision"]}
    )


def transfer(site):
    assert offer(site)["offset"] == 0
    assert ok(part(site, 0, site.data))["offset"] == len(site.data)
    result = ok(commit(site))
    assert result["done"] is True
    return result["item_id"]


def test_receiver_requires_dedicated_token_on_every_route(site):
    health = ok(site.sync.get(SYNC + "/health"))
    assert health["ok"] is True and health["variant"] == "preview-v1"
    token = ok(site.manager.post(API + "/manage/tokens", json={"name": "local-test"}))[
        "token"
    ]
    unauthenticated = create_receiver(site.root, TOKEN, True).test_client()
    key = site.meta["key"]
    for headers in (
        {},
        {"Authorization": "Bearer " + "bd" * 32},
        {"Authorization": "Bearer " + token},
    ):
        for method, path in (
            ("GET", "/health"),
            ("POST", "/offer"),
            ("POST", f"/part/{key}/0"),
            ("POST", f"/commit/{key}"),
        ):
            response = unauthenticated.open(SYNC + path, method=method, headers=headers)
            assert response.status_code in (401, 403)
            assert TOKEN.encode() not in response.data
    cookie = site.manager.get_cookie("fy_session", path="/fy")
    unauthenticated.set_cookie("fy_session", cookie.value, path="/")
    assert unauthenticated.post(SYNC + "/offer", json=site.meta).status_code in (
        401,
        403,
    )
    response = site.app.test_client().get(
        API + "/items", headers={"Authorization": "Bearer " + TOKEN}
    )
    assert response.status_code == 401


def test_receiver_resumes_after_restart_and_lost_commit_response(site):
    assert offer(site)["done"] is False
    split = len(site.data) // 2
    assert ok(part(site, 0, site.data[:split]))["offset"] == split
    assert 400 <= commit(site).status_code < 500
    assert ok(site.manager.get(API + "/items?kind=media"))["total"] == 0
    site.sync = receiver(site.root)
    resumed = offer(site)
    assert resumed["done"] is False and resumed["offset"] == split
    assert ok(part(site, split, site.data[split:]))["offset"] == len(site.data)
    iid = ok(commit(site))["item_id"]
    site.sync = receiver(site.root)
    retry = offer(site)
    assert retry["done"] is True and retry["item_id"] == iid
    assert ok(site.manager.get(API + "/items?kind=media"))["total"] == 1
    assert not site.db.execute("SELECT 1 FROM media_archive").fetchone()
    assert site.manager.get(f"{API}/items/{iid}/download").status_code == 403
    assert site.manager.get(f"{API}/items/{iid}/file").data == site.data
    assert not (site.root / "media" / site.meta["key"]).exists()
    assert not (site.root / "sync-incoming" / site.meta["key"]).exists()


def test_conflict_preserves_old_item_and_searches_by_domestic_code(site):
    site.sync = receiver(site.root, archive=False)
    iid = transfer(site)
    assert iid != site.meta["id"]
    old = ok(site.other.get(f"{API}/items/{site.meta['id']}"))
    assert old["body"] == "原有记录" and old["owner_name"] == "本地员工"
    assert not site.db.execute(
        "SELECT 1 FROM media_archive WHERE item_id=?", (iid,)
    ).fetchone()
    url = f"{API}/items/{iid}"
    detail = ok(site.manager.get(url))
    assert detail["user_id"] != site.meta["owner"]
    assert detail["owner_name"] == site.meta["name"]
    for field in (
        "title",
        "body",
        "tags",
        "filename",
        "department",
        "kind",
        "consent",
    ):
        assert detail[field] == site.meta[field]
    assert detail["preview_only"] is True
    assert detail["source_code"] == f"M{site.meta['id']:06d}"
    assert detail["code"] != detail["source_code"]
    assert detail["size"] == site.meta["original_size"]
    for field in ("mime", "width", "height"):
        assert detail[field] == site.meta[field]
    for code in (detail["source_code"], detail["code"]):
        results = ok(site.manager.get(API + "/items", query_string={"q": code}))
        assert iid in {entry["id"] for entry in results["items"]}
        results = ok(site.other.get(API + "/items", query_string={"q": code}))
        assert iid not in {entry["id"] for entry in results["items"]}
    owner = site.db.execute(
        "SELECT username,role FROM users WHERE id=?", (detail["user_id"],)
    ).fetchone()
    assert (
        owner["username"] == f"cn:{site.meta['owner']}" and owner["role"] == "employee"
    )
    login = site.app.test_client().post(
        API + "/auth/login", json=dict(username=owner["username"], password=PASS)
    )
    assert login.status_code in (400, 401, 403)
    query = {"q": "蓝色样片"}
    assert (
        ok(site.manager.get(API + "/items", query_string=query))["items"][0]["id"]
        == iid
    )
    assert ok(site.other.get(API + "/items", query_string=query))["total"] == 0
    assert detail["poster"] is True and detail["preview_status"] == "ready"
    assert detail["ai_status"] == "none"
    with Image.open(BytesIO(site.manager.get(url + "/poster").data)) as poster:
        poster.verify()
    for suffix in ("", "/download", "/file", "/poster"):
        assert site.other.get(url + suffix).status_code in (403, 404)
    assert site.manager.get(url + "/download").status_code == 403


def test_free_domestic_id_is_preserved_without_original_or_archive(site):
    site.meta["id"] = 39
    assert transfer(site) == 39
    detail = ok(site.manager.get(f"{API}/items/39"))
    assert detail["code"] == detail["source_code"] == "M000039"
    row = site.db.execute(
        "SELECT media_info,preview_status,ai_status FROM items WHERE id=39"
    ).fetchone()
    assert json.loads(row["media_info"])["sync_preview_source"] == 39
    assert row["preview_status"] == "ready" and row["ai_status"] == "none"
    assert not site.db.execute("SELECT 1 FROM media_archive").fetchone()
    key = site.root / "media" / site.meta["key"]
    assert not key.exists() and not key.is_symlink()
    assert key.with_suffix(".jpg").read_bytes() == site.data
    assert site.manager.get(f"{API}/items/39/file").data == site.data
    assert site.manager.head(f"{API}/items/39/download").status_code == 403
    # The next locally allocated code must not collide with an explicit source id.
    later = ok(site.other.post(API + "/notes", json=dict(kind="idea", body="新记录")))
    assert later["id"] > 39


def test_metadata_revision_does_not_reupload_or_reverse_a_revocation(site):
    iid = transfer(site)
    url = f"{API}/items/{iid}"
    assert offer(site, revision=2, consent="reference", title="已更新")["done"] is True
    assert offer(site)["done"] is True
    detail = ok(site.manager.get(url))
    assert detail["consent"] == "reference" and detail["title"] == "已更新"
    assert offer(site, revision=3, active=False, consent="reference")["done"] is True
    assert offer(site)["done"] is True
    assert ok(site.manager.get(url))["restricted"] is True
    for suffix in ("/file", "/poster", "/download"):
        assert site.manager.get(url + suffix).status_code == 403
    assert ok(site.other.get(API + "/me"))["user"]["active"] is True


def test_disabled_source_not_imported(site):
    assert offer(site, active=False)["done"] is True
    assert ok(site.manager.get(API + "/items?kind=media"))["total"] == 0


def test_hash_mismatch_does_not_publish_even_if_image_decodes(site):
    assert not offer(site, sha256="0" * 64)["done"]
    ok(part(site, 0, site.data))
    assert 400 <= commit(site).status_code < 500
    assert ok(site.manager.get(API + "/items?kind=media"))["total"] == 0
    assert not site.db.execute("SELECT 1 FROM media_archive").fetchone()


def test_original_transfer_and_legacy_protocol_fail_closed(site):
    legacy = {
        k: v
        for k, v in site.meta.items()
        if k
        not in {
            "variant",
            "original_size",
            "original_sha256",
            "width",
            "height",
            "duration",
            "mime",
        }
    }
    for body in (legacy, {**site.meta, "original_sha256": site.meta["sha256"]}):
        response = site.sync.post(SYNC + "/offer", json=body)
        assert 400 <= response.status_code < 500
    assert 400 <= part(site, 0, site.data).status_code < 500
    assert 400 <= commit(site).status_code < 500
    assert not site.db.execute("SELECT 1 FROM sync_imports").fetchone()
    assert not (site.root / "sync-incoming" / site.meta["key"]).exists()


def test_oversized_jpeg_cannot_be_registered_as_preview(site):
    buf = BytesIO()
    Image.new("RGB", (1281, 128), "blue").save(buf, "JPEG")
    data = buf.getvalue()
    assert not offer(site, sha256=hashlib.sha256(data).hexdigest(), size=len(data))[
        "done"
    ]
    ok(part(site, 0, data))
    assert 400 <= commit(site).status_code < 500
    assert not list((site.root / "media").iterdir())


@pytest.mark.parametrize(
    "invalid",
    [
        {"key": "invalid"},
        {"kind": "work"},
        {"size": -1},
        {"sha256": "short"},
        {"variant": "original"},
        {"original_size": 0},
        {"original_size": 2 * 1024**3 + 1},
        {"original_sha256": "bad"},
        {"width": -1},
        {"height": -1},
        {"duration": -1},
        {"duration": float("inf")},
        {"mime": "bad\r\nheader"},
    ],
)
def test_invalid_offer_rejected(site, invalid):
    response = site.sync.post(SYNC + "/offer", json={**site.meta, **invalid})
    assert 400 <= response.status_code < 500
    assert ok(site.manager.get(API + "/items?kind=media"))["total"] == 0
