"""Exercise the real authorization code flow with two independent SQLite stores."""

from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key

from server import sso
from server.app import bootstrap, create_app
from server.common import Problem

CN, SG = "https://source.example.org", "https://management.example.org"
API = "/fy/api"
PASS = "local-test-only"


@pytest.fixture
def sites(tmp_path, monkeypatch):
    key = generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path / "test.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv("FY_SIGNING_KEY_FILE", str(path))
    monkeypatch.setenv("FY_SOURCE_ORIGIN", CN)
    monkeypatch.setenv("FY_MANAGEMENT_ORIGIN", SG)
    apps = []
    for site in ("source", "management"):
        monkeypatch.setenv("FY_SITE", site)
        app = create_app(tmp_path / site, testing=True)
        bootstrap(app, "manager", PASS, "invite")
        apps.append(app)
    source, management = apps
    backend = source.test_client(use_cookies=False)

    def backchannel(route, form=None, bearer=None):
        headers = {"Authorization": "Bearer " + bearer} if bearer else {}
        response = backend.open(
            API + "/sso" + route,
            base_url=CN,
            method="POST" if form else "GET",
            data=form,
            headers=headers,
        )
        if response.status_code != 200:
            raise Problem("authentication failed", response.status_code)
        return response.get_json()

    monkeypatch.setattr(sso, "backchannel", backchannel)
    return SimpleNamespace(
        cn=source.test_client(),
        sg=management.test_client(),
        app=management,
        source=source,
        backend=backchannel,
    )


def go(client, url):
    u = urlsplit(url)
    return client.get(
        u.path + ("?" + u.query if u.query else ""), base_url=f"{u.scheme}://{u.netloc}"
    )


def login(sites):
    start = sites.sg.get(API + "/sso/start", base_url=SG)
    assert start.status_code == 303
    return go(sites.cn, start.location)


def create(client, base=CN):
    return client.post(
        API + "/auth/register",
        base_url=base,
        json=dict(
            username="member",
            name="同名",
            password=PASS,
            department="测试",
            invite="invite",
        ),
    )


def test_password_and_disable_revoke_source_session(sites):
    cn, sg = sites.cn, sites.sg
    assert (
        sg.get(API + "/auth/config", base_url=SG).json["login_url"]
        == API + "/sso/start"
    )
    assert create(sg, SG).status_code == 403
    assert login(sites).location == "/fy/"
    assert create(cn).status_code == 200
    path = cn.get(API + "/auth/config", base_url=CN).json["continue_url"]
    callback = cn.get(path, base_url=CN).location
    assert go(sg, callback).location == "/fy/"
    assert go(sg, callback).location == "/fy/?sso=error"
    user = sg.get(API + "/me", base_url=SG).json["user"]
    assert user["role"] == "employee" and user["username"] == "cn:2"
    assert (
        sg.post(
            API + "/notes", base_url=SG, json={"kind": "idea", "body": "x"}
        ).status_code
        == 403
    )
    assert sg.get(API + "/users", base_url=SG).status_code == 403
    assert (
        cn.post(
            API + "/auth/password",
            base_url=CN,
            json={"current_password": PASS, "password": "new-password-test"},
        ).status_code
        == 200
    )
    assert sg.get(API + "/me", base_url=SG).status_code == 401
    assert go(sg, login(sites).location).location == "/fy/"
    boss = sites.source.test_client()
    assert (
        boss.post(
            API + "/auth/login",
            base_url=CN,
            json=dict(username="manager", password=PASS),
        ).status_code
        == 200
    )
    assert (
        boss.patch(API + "/users/2", base_url=CN, json={"active": False}).status_code
        == 200
    )
    assert sg.get(API + "/me", base_url=SG).status_code == 401


def test_state_and_key_checks(sites, monkeypatch):
    assert create(sites.cn).status_code == 200
    callback = login(sites).location
    assert go(sites.app.test_client(), callback).location == "/fy/?sso=error"
    assert go(sites.sg, callback + "x").location == "/fy/?sso=error"
    callback = login(sites).location

    def tamper(route, form=None, bearer=None):
        obj = sites.backend(route, form, bearer)
        if route == "/token":
            obj["id_token"] = "not-a-token"
        return obj

    monkeypatch.setattr(sso, "backchannel", tamper)
    assert go(sites.sg, callback).location == "/fy/?sso=error"
    assert sites.sg.get(API + "/me", base_url=SG).status_code == 401
    assert (
        sites.cn.get(
            API + "/sso/authorize?redirect_uri=https://example.invalid/", base_url=CN
        ).status_code
        == 400
    )
    assert (
        sites.sg.get(
            API + "/sso/start", base_url="https://another.example.org"
        ).status_code
        == 400
    )


def test_dashboard_and_no_admin_merge(sites):
    login_data = dict(username="manager", password=PASS)
    assert (
        sites.cn.post(API + "/auth/login", base_url=CN, json=login_data).status_code
        == 200
    )
    assert go(sites.sg, login(sites).location).location == "/fy/"
    remote = sites.sg.get(API + "/me", base_url=SG).json["user"]
    assert remote["username"] == "cn:1" and remote["role"] == "employee"
    local = sites.app.test_client()
    assert (
        local.post(API + "/auth/login", base_url=SG, json=login_data).json["user"][
            "role"
        ]
        == "admin"
    )
    status = local.get(API + "/manage/sync", base_url=SG).json
    assert local.post(API + "/manage/sync/retry", base_url=SG, json={}).json == {
        "ok": True
    }
    assert (
        sites.sg.post(API + "/manage/sync/retry", base_url=SG, json={}).status_code
        == 403
    )
    assert status["people"] == 1 and status["last_seen"] is None
    url = API + "/users/" + str(remote["id"])
    assert local.post(url + "/reset", base_url=SG, json={}).status_code == 404
    assert local.patch(url, base_url=SG, json={"active": False}).status_code == 200
    assert sites.sg.get(API + "/me", base_url=SG).status_code == 401
    assert go(sites.sg, login(sites).location).location == "/fy/?sso=error"
    assert local.patch(url, base_url=SG, json={"active": True}).status_code == 200
    assert go(sites.sg, login(sites).location).location == "/fy/"


def test_identity_and_real_sender_have_one_owner(sites, monkeypatch, tmp_path):
    from contextlib import closing
    from server import sync_send
    from server.db import connect
    from server.sync_inventory import inventory
    from test_sync_send import LocalTransport, drain

    monkeypatch.setenv("FY_SYNC_BUSINESS", "1")
    monkeypatch.delenv("FY_SYNC_BACKFILL", raising=False)
    root = sites.source.config["DATA"]
    dest = sites.app.config["DATA"]
    assert create(sites.cn).status_code == 200

    def post_note(client, text):
        return client.post(
            API + "/notes", base_url=CN, json={"kind": "idea", "body": text}
        ).json

    old = post_note(sites.cn, "历史")
    assert sync_send.initialize(root) == old["id"]
    assert go(sites.sg, login(sites).location).location == "/fy/"
    inbound = LocalTransport(dest)
    admin = sites.source.test_client()
    assert (
        admin.post(
            API + "/auth/login",
            base_url=CN,
            json=dict(username="manager", password=PASS),
        ).status_code
        == 200
    )
    with closing(sync_send.Worker(root, inbound)) as worker:
        drain(worker)
        with closing(connect(dest)) as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM sync_owners WHERE user_id IS NOT NULL"
                ).fetchone()[0]
                == 2
            )
        post_note(sites.cn, "我的新投稿")
        post_note(admin, "管理员的新投稿")
        drain(worker)
    items = sites.sg.get(API + "/items", base_url=SG).json["items"]
    assert [i["title"] for i in items] == ["我的新投稿"]
    assert (
        sites.sg.get(API + "/items/" + str(items[0]["id"]), base_url=SG).status_code
        == 200
    )
    path = tmp_path / "history.csv"
    assert inventory(root, path) == (old["id"], 1)
    assert old["code"] in path.read_text("utf-8-sig") and "历史" not in path.read_text(
        "utf-8-sig"
    )
    redirect_to = sites.sg.get(API + "/sso/start", base_url=SG)
    assert go(sites.sg, go(admin, redirect_to.location).location).location == "/fy/"
    assert sites.sg.get(API + "/items", base_url=SG).json["total"] == 2
    assert sites.sg.get(API + "/manage", base_url=SG).status_code == 403
