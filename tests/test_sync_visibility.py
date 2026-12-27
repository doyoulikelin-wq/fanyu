"""Exercise the source visibility route, queue, and destination mapping offline."""

from contextlib import closing
from io import BytesIO

import pytest
from PIL import Image

from server import sync_send
from server.db import connect
from test_sync_send import API, LocalTransport, drain, media, new_site, ok, upload


@pytest.fixture
def sites(tmp_path, monkeypatch):
    monkeypatch.setenv("FY_STORAGE", "local")
    monkeypatch.delenv("FY_OSS_DIR", raising=False)
    monkeypatch.setenv("FY_SYNC_BUSINESS", "1")
    monkeypatch.delenv("FY_SYNC_BACKFILL", raising=False)
    monkeypatch.setenv("FY_SITE", "standalone")
    cn = new_site(tmp_path / "source", "投稿人")
    sg = new_site(tmp_path / "management", "本地人员")
    # Use the regular web sessions above. No external identity service is required.
    cn.manager.application.config["FY_SITE"] = "source"
    sg.manager.application.config["FY_SITE"] = "management"
    data = BytesIO()
    Image.new("RGB", (96, 64), "green").save(data, "PNG")
    sync_send.initialize(cn.root)
    yield cn, sg, LocalTransport(sg.root), data.getvalue()


def test_withdraw_and_restore_existing_preview_without_resending(sites):
    cn, sg, transport, photo = sites
    item = upload(cn.user, photo, "来源图片", filename="素材.png")
    original = f"{API}/items/{item['id']}"
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker)
        [copy] = media(sg.manager)
        target = f"{API}/items/{copy['id']}"
        preview = sg.manager.get(target + "/file").data
        assert preview and preview != photo
        assert (
            sg.manager.post(
                target + "/visibility", json={"withdrawn": True}
            ).status_code
            == 403
        )
        assert (
            cn.user.post(original + "/visibility", json={"withdrawn": 1}).status_code
            == 400
        )
        for _ in range(2):
            changed = ok(
                cn.user.post(original + "/visibility", json={"withdrawn": True})
            )
            assert changed["withdrawn"] and changed["restricted"]
            drain(worker)
        assert worker.status()["withdraw"]["delivered"] == 1
        assert cn.user.get(original + "/download").status_code == 403
        assert ok(sg.manager.get(target))["withdrawn"]
        assert sg.manager.get(target + "/file").status_code == 403
        assert sg.manager.get(target + "/poster").status_code == 403
        ok(cn.manager.post(original + "/visibility", json={"withdrawn": False}))
        drain(worker)
        # Replaying the initial withdrawal after a later restore cannot reinstate it.
        transport.post("/visibility", dict(id=item["id"], revision=1, withdrawn=True))
        assert not ok(sg.manager.get(target))["withdrawn"]
        assert sg.manager.get(target + "/file").data == preview
        assert sg.manager.get(target + "/download").status_code == 403
        assert cn.user.get(original + "/download").data == photo
        assert transport.offsets == [0]


def test_withdrawal_arrives_before_upload_and_never_matches_local_id(
    sites, monkeypatch
):
    cn, sg, transport, photo = sites
    item = upload(cn.manager, photo, "预先下架", filename="预览.png")
    local = upload(sg.user, photo, "本站图片", filename="当地.png")
    assert item["id"] == local["id"]
    route = f"{API}/items/{item['id']}/visibility"
    assert cn.user.post(route, json={"withdrawn": True}).status_code in (403, 404)
    ok(cn.manager.post(route, json={"withdrawn": True}))
    send = transport.post

    def unavailable(path, body):
        if path == "/visibility":
            raise sync_send.RemoteError(503)
        return send(path, body)

    with monkeypatch.context() as outage:
        outage.setattr(transport, "post", unavailable)
        with closing(sync_send.Worker(cn.root, transport)) as worker:
            drain(worker, now=1000)
            assert worker.status()["withdraw"]["retrying"] == 1
            assert worker.status()["items"]["pending"] == 1
            assert worker.status()["errors"] == {"HTTP 503": 1}
            assert not transport.offers
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker, now=1005)
        assert worker.status()["errors"] == {}
        assert worker.status()["withdraw"]["pending"] == 0
        copies = media(sg.manager)
        [entry] = [e for e in copies if e.get("preview_only")]
        assert entry["id"] != local["id"] and entry["withdrawn"] and entry["restricted"]
        assert sg.manager.get(f"{API}/items/{entry['id']}/file").status_code == 403
        assert sg.user.get(f"{API}/items/{local['id']}/download").data == photo
        with closing(connect(sg.root)) as db:
            assert (
                db.execute("SELECT item_id FROM fy_visibility").fetchone()[0]
                == entry["id"]
            )
        ok(cn.manager.post(route, json={"withdrawn": False}))
        drain(worker, now=1006)
        assert sg.manager.get(f"{API}/items/{entry['id']}/file").status_code == 200


def test_visibility_requires_sync_token_and_valid_revision(sites):
    _, _, transport, _ = sites
    route = "/fy-sync/v1/visibility"
    body = {"id": 9, "revision": 1, "withdrawn": True}
    for change in ({"revision": 0}, {"id": True}, {"withdrawn": 0}, {"malformed": "x"}):
        assert transport.client.post(route, json={**body, **change}).status_code == 400
    transport.client.environ_base.pop("HTTP_AUTHORIZATION")
    assert transport.client.post(route, json=body).status_code == 401
