"""Offline profile, queue, and upgrade checks for the two independent sites."""

import json
from contextlib import closing

import pytest

from server import sync_receive, sync_send
from server.db import connect, init_db

PREFIX = "/fy-sync/v1"
TOKEN = "ab" * 32


class Transport:
    def __init__(self, root):
        self.client = sync_receive.create_receiver(root, TOKEN).test_client()
        self.client.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + TOKEN
        self.posts = []
        self.drop = None

    def post(self, path, body):
        self.posts.append((path, dict(body)))
        reply = self.client.post(PREFIX + path, json=body)
        assert reply.status_code == 200, (path, reply.status_code)
        if path == self.drop:
            self.drop = None
            raise TimeoutError("Simulated lost response")
        return reply.get_json()


def user(db, login, *, role="employee", active=True):
    return db.execute(
        """INSERT INTO users(username,name,department,role,active,password_hash,recovery_hash,created_at)
           VALUES(?,'同名人员','总部',?,?,'not-exportable','not-exportable','2026-01-01')""",
        (login, role, active),
    ).lastrowid


@pytest.fixture
def sites(tmp_path, monkeypatch):
    source, target = tmp_path / "source", tmp_path / "target"
    monkeypatch.setenv("FY_SYNC_BUSINESS", "1")
    monkeypatch.delenv("FY_SYNC_BACKFILL", raising=False)
    init_db(source)
    init_db(target)
    with closing(connect(source)) as src, closing(connect(target)) as dst:
        user(dst, "same-login", role="admin")
        yield source, src, dst, Transport(target)


def drain(worker, at=1000):
    for _ in range(30):
        if not worker.tick(now=at):
            return
    pytest.fail("sync did not become idle")


def profile(db, uid):
    return dict(
        db.execute(
            "SELECT id,username,role,name,department,active FROM users WHERE username=?",
            (f"cn:{uid}",),
        ).fetchone()
    )


def test_profiles_before_first_upload_and_after_restart(sites, monkeypatch):
    root, src, dst, transport = sites
    admin = user(src, "same-login", role="admin")
    staff = user(src, "person-private", active=False)
    user(src, "cn:53")  # An imported profile must never echo back.
    sync_send.initialize(root)
    with monkeypatch.context() as old:
        old.delenv("FY_SYNC_BUSINESS")
        old.setenv("FY_SYNC_BACKFILL", "1")
        with closing(sync_send.Worker(root, transport)) as worker:
            assert not worker.tick()
        assert transport.posts == []

    with closing(sync_send.Worker(root, transport)) as worker:
        drain(worker)
        assert worker.status()["owners"]["delivered"] == 2
        assert len(transport.posts) == 2
        for path, body in transport.posts:
            assert path == "/owner"
            assert set(body) == {"owner", "name", "department", "active", "revision"}
        assert dst.execute("SELECT count(*) FROM users").fetchone()[0] == 3
        assert profile(dst, admin)["role"] == "employee"
        assert profile(dst, admin)["id"] != 1
        assert dst.execute("SELECT role FROM users WHERE id=1").fetchone()[0] == "admin"
        initial = profile(dst, staff)
        assert initial["active"] == 0
        src.execute(
            "UPDATE users SET active=1,name='新姓名',department='研发' WHERE id=?",
            (staff,),
        )
        drain(worker)
        assert profile(dst, staff) == {
            **initial,
            "active": 1,
            "name": "新姓名",
            "department": "研发",
        }
        # Password or login changes should not generate a new job.
        src.execute(
            "UPDATE users SET password_hash='changed',username='changed-login' WHERE id=?",
            (staff,),
        )
        assert not worker.tick()
        newcomer = user(src, "fresh")
        drain(worker)
        assert profile(dst, newcomer)["active"] == 1
        assert worker.status()["items"]["total"] == 0
    with closing(sync_send.Worker(root, transport)) as worker:
        assert not worker.tick(now=2000)
        assert worker.status()["owners"]["total"] == 3


def test_owner_revision_guards_and_local_disable(sites):
    _, _, dst, transport = sites
    snapshot = dict(owner=7, name="投稿人", department="", active=True, revision=10)
    reply = transport.post("/owner", snapshot)
    uid = reply["user_id"]
    assert transport.post("/owner", snapshot) == reply
    assert (
        transport.post(
            "/owner", {**snapshot, "name": "旧名", "active": False, "revision": 9}
        )
        == reply
    )
    assert profile(dst, 7)["name"] == "投稿人"
    assert profile(dst, 7)["active"] == 1
    dst.execute("UPDATE users SET active=0 WHERE id=?", (uid,))
    transport.post("/owner", {**snapshot, "active": False, "revision": 11})
    transport.post("/owner", {**snapshot, "revision": 12})
    assert profile(dst, 7)["active"] == 0
    assert dst.execute("SELECT count(*) FROM users").fetchone()[0] == 2


def test_old_pending_owner_and_unrelated_id_conflict(sites):
    _, _, dst, transport = sites
    dst.execute(
        """INSERT INTO sync_owners(owner,name,department,active,revision)
           VALUES(9,'最新姓名','总部',0,19)"""
    )
    old = dict(owner=9, name="旧快照", department="", active=True, revision=10)
    transport.post("/owner", old)
    assert profile(dst, 9)["active"] == 0
    assert profile(dst, 9)["name"] == "最新姓名"
    transport.post("/owner", {**old, "revision": 20})
    assert profile(dst, 9)["active"] == 1
    dst.execute("UPDATE sync_owners SET user_id=1 WHERE owner=9")
    reply = transport.client.post(
        PREFIX + "/owner", json={**old, "revision": 21, "active": False}
    )
    assert reply.status_code == 409
    assert dst.execute("SELECT active FROM users WHERE id=1").fetchone()[0] == 1


def test_owner_retry_persists_and_does_not_send_credentials(sites):
    root, src, dst, transport = sites
    user(src, "private-login")
    sync_send.initialize(root)
    transport.drop = "/owner"
    with closing(sync_send.Worker(root, transport)) as worker:
        drain(worker)
        assert worker.status()["errors"] == {"TimeoutError": 1}
        assert worker.status()["owners"]["retrying"] == 1
        assert worker.status()["last_success"] == 0
        assert not worker.tick(now=1004)
    with closing(sync_send.Worker(root, transport)) as worker:
        drain(worker, at=1005)
        assert worker.status()["last_success"] == 1005
        assert worker.status()["errors"] == {}
    assert transport.posts[0] == transport.posts[1]
    assert "private-login" not in json.dumps(transport.posts)
    assert "not-exportable" not in json.dumps(transport.posts)
    assert dst.execute("SELECT count(*) FROM users").fetchone()[0] == 2


def test_backfill_keeps_cutoff_and_tracks_later_edits(sites, monkeypatch):
    root, src, dst, transport = sites
    uid = user(src, "owner")
    iid = src.execute(
        """INSERT INTO items(kind,user_id,title,body,created_at)
           VALUES('idea',?,'早期投稿','内容','2026-01-01')""",
        (uid,),
    ).lastrowid
    assert sync_send.initialize(root) == iid
    with closing(sync_send.Worker(root, transport)) as worker:
        drain(worker)
        assert worker.status()["items"]["total"] == 0
    with monkeypatch.context() as first:
        first.setenv("FY_SYNC_BACKFILL", "1")
        with closing(sync_send.Worker(root, transport)) as worker:
            drain(worker)
            assert worker.cutoff == iid and worker.history_floor == 0
            assert worker.status()["items"]["delivered"] == 1
    src.execute("UPDATE items SET title='已修改' WHERE id=?", (iid,))
    with closing(sync_send.Worker(root, transport)) as worker:
        assert worker.cutoff == iid and worker.history_floor == 0
        drain(worker)
    assert [r[0] for r in dst.execute("SELECT title FROM items")] == ["已修改"]
    assert (
        dst.execute("SELECT user_id FROM items").fetchone()[0]
        == profile(dst, uid)["id"]
    )


def test_status_is_aggregate_authenticated_and_rate_limited(sites):
    root, src, dst, transport = sites
    user(src, "never-send-login")
    sync_send.initialize(root)
    with closing(sync_send.Worker(root, transport)) as worker:
        drain(worker)
        summary = worker.status()
        worker.report_status(False, now=100)
        worker.report_status(False, now=101)
        worker.report_status(False, now=160)
        assert len([p for p, _ in transport.posts if p == "/status"]) == 2
    assert "never-send-login" not in json.dumps(summary)
    assert "同名人员" not in json.dumps(summary, ensure_ascii=False)
    assert (
        json.loads(dst.execute("SELECT payload FROM sync_sender_status").fetchone()[0])
        == summary
    )
    assert (
        transport.client.post(
            PREFIX + "/status", json={**summary, "token": "x"}
        ).status_code
        == 400
    )
    assert (
        transport.client.post(PREFIX + "/owner", json={"username": "no"}).status_code
        == 400
    )
    transport.client.environ_base.pop("HTTP_AUTHORIZATION")
    for path in ("/status", "/owner", "/reconcile"):
        assert transport.client.post(PREFIX + path, json={}).status_code == 401


def test_manual_retry_is_once_per_marker_and_only_for_failures(sites):
    root, src, dst, transport = sites
    failed = user(src, "pending")
    done = user(src, "successful")
    sync_send.initialize(root)
    with closing(sync_send.Worker(root, transport)) as worker:
        transport.drop = "/owner"
        drain(worker)
        assert worker.status()["owners"]["retrying"] == 1
        dst.execute("INSERT INTO settings VALUES('sync_retry_request',?)", ("a" * 32,))
        worker.report_status(False, now=100)
        transport.drop = "/owner"
        assert worker.tick(now=1001)
        assert not worker.tick(now=1002)
    with closing(sync_send.Worker(root, transport)) as worker:
        worker.report_status(False, now=200)
        assert not worker.tick(now=1003)  # Old marker after restart.
        dst.execute(
            "UPDATE settings SET value=? WHERE name='sync_retry_request'", ("b" * 32,)
        )
        worker.report_status(False, now=260)
        assert worker.tick(now=1004)
        assert worker.status()["owners"]["delivered"] == 2
    assert [p["owner"] for path, p in transport.posts if path == "/owner"] == [
        failed,
        done,
        failed,
        failed,
    ]


def test_reconcile_restored_site_preserves_newer_profiles_and_cutoff(sites, tmp_path):
    root, src, _, transport = sites
    uid = user(src, "user-private")
    older = src.execute(
        """INSERT INTO items(kind,user_id,title,body,created_at)
           VALUES('idea',?,'不补传','内容','2026-01-01')""",
        (uid,),
    ).lastrowid
    assert sync_send.initialize(root) == older
    recent = src.execute(
        """INSERT INTO items(kind,user_id,title,body,created_at)
           VALUES('idea',?,'需要恢复','内容','2026-01-02')""",
        (uid,),
    ).lastrowid
    with closing(sync_send.Worker(root, transport)) as worker:
        drain(worker)
    restored = tmp_path / "restored"
    init_db(restored)
    fresh = Transport(restored)
    fresh.post(
        "/owner",
        dict(owner=uid, name="新快照", active=True, department="", revision=99),
    )
    with closing(sync_send.Worker(root, fresh)) as worker:
        worker.reconcile(now=2000)
        request = fresh.posts[-1]
        assert request == (
            "/reconcile",
            {"owners": [[uid, 1]], "items": [[recent, 2]], "withdraw": []},
        )
        assert worker.status()["items"]["pending"] == 1
        assert worker.status()["owners"]["pending"] == 0
        drain(worker, at=2001)
        with closing(connect(restored)) as db:
            assert profile(db, uid)["name"] == "新快照"
            assert [r[0] for r in db.execute("SELECT source_id FROM sync_imports")] == [
                recent
            ]
    with closing(sync_send.Worker(root, fresh)) as worker:
        before = len(fresh.posts)
        worker.reconcile(now=2002)
        assert len(fresh.posts) == before
        worker.reconcile(now=2000 + 86400)
        assert len(fresh.posts) == before + 1
        assert not worker.tick(now=2000 + 86400)


def test_reconcile_batches_and_validates_responses(sites, monkeypatch):
    root, src, _, transport = sites
    for i in range(3):
        user(src, f"employee-{i}")
    sync_send.initialize(root)
    monkeypatch.setattr(sync_send, "CHECK_BATCH", 2)
    with closing(sync_send.Worker(root, transport)) as worker:
        drain(worker)
        worker.reconcile(now=100)
        worker.reconcile(now=101)
        pages = [body for path, body in transport.posts if path == "/reconcile"]
        assert [len(p["owners"]) for p in pages] == [2, 1]
        assert worker.status()["owners"]["pending"] == 0
        monkeypatch.setattr(
            transport,
            "post",
            lambda *a: {"owners": [1, 10000], "items": [], "withdraw": []},
        )
        worker.reconcile(now=90000)
        assert worker.status()["owners"]["pending"] == 0
    for invalid in ([[True, 1]], [[1, 1], [1, 2]], [[1, 2, "text"]], [[1, 1]] * 49):
        assert (
            transport.client.post(
                PREFIX + "/reconcile",
                json={"owners": invalid, "items": [], "withdraw": []},
            ).status_code
            == 400
        )
