"""Two offline sites, authenticated in-process transport and real encoded previews."""

from contextlib import closing
from io import BytesIO

import av
import pytest
from PIL import Image

from server import sync_business, sync_send
from server.db import connect
from test_sync_send import API, LocalTransport, drain, new_site, ok, upload

SYNC = "/fy-sync/v1"


@pytest.fixture
def sites(tmp_path, monkeypatch):
    monkeypatch.setenv("FY_STORAGE", "local")
    monkeypatch.delenv("FY_OSS_DIR", raising=False)
    monkeypatch.setenv("FY_SYNC_BUSINESS", "1")
    cn = new_site(tmp_path / "cn", "同名员工")
    cn.manager.application.config["FY_SITE"] = "source"
    monkeypatch.setenv("FY_SITE", "standalone")
    sg = new_site(tmp_path / "sg", "同名员工")
    return cn, sg, LocalTransport(sg.root)


def note(client, text, url=""):
    kind = "douyin" if url else "idea"
    return ok(client.post(API + "/notes", json=dict(kind=kind, body=text, url=url)))


def mirrored(client):
    rows = ok(client.get(API + "/items"))["items"]
    return {r["source_code"]: r for r in rows if r.get("preview_only")}


def work(client, sources):
    buf = BytesIO()
    with av.open(buf, "w", format="mp4") as movie:
        stream = movie.add_stream("mpeg4", rate=4)
        stream.width, stream.height = 320, 180
        stream.pix_fmt = "yuv420p"
        for color in ("blue", "red", "green", "yellow"):
            frame = av.VideoFrame.from_image(Image.new("RGB", (320, 180), color))
            movie.mux(stream.encode(frame))
        movie.mux(stream.encode())
    data = buf.getvalue()
    meta = dict(
        kind="work",
        title="演示作品",
        filename="成片.mp4",
        size=len(data),
        url="https://example.org/video",
        external_views=5,
        sources=sources,
    )
    jid = ok(client.post(API + "/uploads", json=meta))["id"]
    url = f"{API}/uploads/{jid}"
    ok(
        client.patch(
            url,
            data=data,
            content_type="application/octet-stream",
            headers={"Upload-Offset": "0"},
        )
    )
    return ok(client.post(url + "/finish", json={})), data


def test_notes_cutoff_opt_in_collisions_edits_and_replay(sites, monkeypatch):
    cn, sg, transport = sites
    old = note(cn.user, "边界之前")
    assert sync_send.initialize(cn.root) == old["id"]
    domestic = note(cn.user, "创意内容")
    recommended = note(cn.manager, "推荐", "https://v.douyin.com/abc/")
    for text in ("第一条", "已有内容", "第三条"):
        note(sg.user, text)
    monkeypatch.delenv("FY_SYNC_BUSINESS")
    with closing(sync_send.Worker(cn.root, transport)) as legacy:
        drain(legacy)
    assert not mirrored(sg.manager)
    monkeypatch.setenv("FY_SYNC_BUSINESS", "1")
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker)
        copies = mirrored(sg.manager)
        assert set(copies) == {domestic["code"], recommended["code"]}
        entry = copies[domestic["code"]]
        assert entry["id"] != domestic["id"] and entry["user_id"] != domestic["user_id"]
        assert copies[recommended["code"]]["url"] == recommended["url"]
        assert not mirrored(sg.user)
        target = f"{API}/items/{entry['id']}"
        assert sg.manager.patch(target, json={"body": "篡改"}).status_code == 403
        assert sg.user.get(target).status_code in (403, 404)
        assert sg.manager.get(target + "/file").status_code in (400, 403, 404)
        first = dict(
            worker.db.execute(
                "SELECT * FROM jobs WHERE id=?", (domestic["id"],)
            ).fetchone()
        )
        stale = worker.metadata(first)
        ok(cn.user.patch(f"{API}/items/{domestic['id']}", json={"body": "新的创意"}))
        drain(worker)
        assert (
            sync_business.send_note(transport, stale, first["revision"]) == entry["id"]
        )
        assert ok(sg.manager.get(target))["body"] == "新的创意"
        assert not transport.offsets
        assert len(mirrored(sg.manager)) == 2
    with closing(connect(sg.root)) as db:
        assert not list(sync_business.rows(db, 3))
        assert db.execute("SELECT count(*) FROM sync_imports").fetchone()[0] == 2


def test_work_sources_and_view_updates_without_resending_video(sites):
    cn, sg, transport = sites
    sync_send.initialize(cn.root)
    idea = note(cn.user, "展示方法")
    raw = BytesIO()
    Image.new("RGB", (128, 96), "red").save(raw, "JPEG")
    image = upload(cn.user, raw.getvalue(), "素材")
    links = [{"id": idea["id"], "usage": "灵感"}, {"id": image["id"], "usage": "画面"}]
    item, movie = work(cn.manager, links)
    for text in ("冲突一", "冲突二", "冲突三"):
        note(sg.user, text)
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker)
        copies = mirrored(sg.manager)
        target = f"{API}/items/{copies[item['code']]['id']}"
        detail = ok(sg.manager.get(target))
        assert [s["id"] for s in detail["sources"]] == [
            copies[idea["code"]]["id"],
            copies[image["code"]]["id"],
        ]
        assert (
            detail["external_views"] == 5
            and detail["external_at"] == item["external_at"]
        )
        assert detail["url"] == item["url"] and detail["views"] == 0
        assert ok(sg.manager.post(target + "/play"))["views"] == 0
        preview = sg.manager.get(target + "/file")
        assert preview.status_code == 200 and preview.mimetype == "video/mp4"
        assert preview.data and preview.data != movie
        assert sg.manager.get(target + "/poster").status_code == 200
        assert sg.manager.get(target + "/download").status_code == 403
        assert sg.user.get(target).status_code in (403, 404)
        assert not (sg.root / "media" / transport.offers[-1]["key"]).exists()
        sent = list(transport.offsets)
        visibility = f"{API}/items/{idea['id']}/visibility"
        ok(cn.user.post(visibility, json={"withdrawn": True}))
        drain(worker)
        assert ok(sg.manager.get(target))["restricted"]
        assert sg.manager.get(target + "/file").status_code == 403
        ok(cn.user.post(visibility, json={"withdrawn": False}))
        drain(worker)
        assert not ok(sg.manager.get(target))["restricted"]
        src = f"{API}/items/{item['id']}"
        ok(cn.manager.post(src + "/play"))
        ok(
            cn.manager.patch(
                src, json={"url": "", "external_views": 0, "sources": links[1:]}
            )
        )
        drain(worker)
        updated = ok(sg.manager.get(target))
        assert updated["views"] == 1 and updated["external_views"] == 0
        assert updated["source_count"] == 1 and updated["url"] == ""
        assert updated["sources"][0]["source_code"] == image["code"]
        ok(cn.manager.patch(src, json={"external_views": None}))
        drain(worker)
        cleared = ok(sg.manager.get(target))
        assert cleared["external_views"] is None and cleared["external_at"] is None
        assert transport.offsets == sent
        assert len(mirrored(sg.manager)) == 3


def test_early_withdrawal_applies_only_to_remapped_note(sites):
    cn, sg, transport = sites
    sync_send.initialize(cn.root)
    source = note(cn.user, "已下架创意")
    local = note(sg.user, "保留本地创意")
    assert source["id"] == local["id"]
    url = f"{API}/items/{source['id']}/visibility"
    ok(cn.user.post(url, json={"withdrawn": True}))
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker)
        imported = mirrored(sg.manager)[source["code"]]
        assert imported["withdrawn"] and imported["restricted"]
        assert not ok(sg.manager.get(f"{API}/items/{local['id']}"))["withdrawn"]
        hits = ok(sg.manager.get(API + "/items", query_string={"q": source["code"]}))
        assert {row["id"] for row in hits["items"]} == {local["id"], imported["id"]}
        ok(cn.user.post(url, json={"withdrawn": False}))
        drain(worker)
        assert not mirrored(sg.manager)[source["code"]]["withdrawn"]


def test_note_auth_schema_and_missing_source_never_links_local_id(sites):
    cn, sg, transport = sites
    old = note(cn.user, "不在同步范围")
    sync_send.initialize(cn.root)
    note(sg.user, "相同编号的本地创意")
    data = dict(
        id=3,
        owner=2,
        name="员工",
        department="",
        active=True,
        kind="douyin",
        title="推荐",
        body="",
        tags="",
        url="https://v.douyin.com/abc/",
        created_at="2026-01-01T12:00:00+08:00",
        revision=3,
        variant="note-v1",
    )
    url = SYNC + "/note"
    assert (
        transport.client.post(url, json=data, headers={"Authorization": ""}).status_code
        == 401
    )
    for invalid in (
        {"url": "https://example.org/"},
        {"kind": "work"},
        {"password": "bad"},
        {"id": True},
    ):
        assert transport.client.post(url, json={**data, **invalid}).status_code == 400
    item, _ = work(cn.manager, [{"id": old["id"], "usage": "灵感"}])
    with closing(sync_send.Worker(cn.root, transport)) as worker:
        drain(worker)
        assert worker.db.execute("SELECT delivered FROM jobs").fetchone()[0] == 0
        assert not mirrored(sg.manager)
        offer = transport.offers[-1]
        for changes in (
            {"external_views": -1},
            {"sources": []},
            {"sources": offer["sources"] * 2},
        ):
            assert (
                transport.client.post(
                    SYNC + "/offer", json={**offer, **changes}
                ).status_code
                == 400
            )
    with closing(connect(sg.root)) as db:
        assert not db.execute("SELECT 1 FROM sources").fetchone()

    # An explicit backfill supplies the missing source. The committed bytes
    # survive the failed publication and the retry must not send them again.
    offsets = list(transport.offsets)
    with closing(sync_send.Worker(cn.root, transport)) as restarted:
        historical = next(sync_business.rows(restarted.source, 0, old["id"]))
        imported = sync_business.send_note(transport, historical, revision=1)
        assert imported != old["id"]
        drain(restarted, now=2000)
    target = mirrored(sg.manager)[item["code"]]
    detail = ok(sg.manager.get(f"{API}/items/{target['id']}"))
    assert [source["id"] for source in detail["sources"]] == [imported]
    assert offsets and transport.offsets == offsets
