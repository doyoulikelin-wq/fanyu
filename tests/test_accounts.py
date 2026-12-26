"""Account lifecycle with Flask clients representing different devices."""

from io import BytesIO
from secrets import token_hex
from time import time
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from server import auth
from server.app import bootstrap, create_app
from server.studio_package import FILES

ROOT = "/fy/api"
LOGIN = ROOT + "/auth/login"
REGISTER = ROOT + "/auth/register"
RECOVER = ROOT + "/auth/recover"
PASSWORD = ROOT + "/auth/password"
ME = ROOT + "/me"
MANAGE = ROOT + "/manage"
PASS = "Local-Only-Test-12"
NEW = "Local-Only-Test-34"
EMPLOYEE = dict(
    username="staff_75", password=PASS, name="小李", department="体验店", invite="invite-1"
)
DAY = 86400


def ok(response):
    assert 200 <= response.status_code < 300, response.get_json()
    return response.get_json()


@pytest.fixture
def boss(tmp_path):
    instance = create_app(tmp_path, testing=True)
    bootstrap(instance, "boss", PASS, EMPLOYEE["invite"])
    client = instance.test_client()
    assert (
        ok(client.post(LOGIN, json=dict(username="boss", password=PASS)))["user"]["role"] == "admin"
    )
    return client


def test_invites_and_account_roles(boss):
    employee = boss.application.test_client()
    invite = ok(boss.post(MANAGE + "/invite", json={}))["invite"]
    assert employee.post(REGISTER, json=EMPLOYEE).status_code == 400
    valid = dict(EMPLOYEE, invite=invite)
    assert employee.post(REGISTER, json=dict(valid, password="short")).status_code == 400
    result = ok(employee.post(REGISTER, json=dict(valid, role="admin")))
    assert result["user"]["role"] == "employee"
    assert employee.post(REGISTER, json=valid).status_code == 409
    assert ok(employee.get(ME)) == {"user": result["user"]}
    assert employee.post(MANAGE + "/invite", json={}).status_code == 403
    uid = ok(boss.get(ME))["user"]["id"]
    assert boss.patch(f"{ROOT}/users/{uid}", json={"active": False}).status_code == 404


def test_persistent_cookie_survives_restart_and_slides_then_expires(boss, tmp_path, monkeypatch):
    # Non-testing mode exercises the production cookie options, still in tmp_path.
    mobile = create_app(tmp_path).test_client()
    begin = time()
    reply = mobile.post(REGISTER, json=EMPLOYEE, base_url="https://localhost")
    uid = ok(reply)["user"]["id"]
    cookie = mobile.get_cookie("fy_session", path="/fy")
    assert cookie.http_only and cookie.secure and cookie.same_site == "Lax"
    assert cookie.max_age == 365 * DAY
    reopened = create_app(tmp_path).test_client()
    reopened.set_cookie(cookie.key, cookie.value, path=cookie.path)
    for elapsed in (180, 400):
        monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: begin + elapsed * DAY))
        renewed = reopened.get(ME, base_url="https://localhost")
        assert ok(renewed)["user"]["id"] == uid
        assert "Max-Age=31536000" in renewed.headers["Set-Cookie"]
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: begin + 766 * DAY))
    assert reopened.get(ME, base_url="https://localhost").status_code == 401


def test_short_existing_password_can_be_used_but_not_set(boss):
    current = token_hex(3)
    with boss.application.app_context():
        auth.run(
            "UPDATE users SET password_hash=? WHERE username='boss'",
            (auth.generate_password_hash(current),),
        )
    client = boss.application.test_client()
    credentials = {"username": "boss", "password": current}
    assert ok(client.post(LOGIN, json=credentials))["user"]["role"] == "admin"
    recovery = ok(client.post(ROOT + "/auth/recovery-code", json={"password": current}))
    assert client.post(REGISTER, json=dict(EMPLOYEE, password=current)).status_code == 400
    reset = dict(credentials, code=recovery["recovery_code"])
    assert client.post(RECOVER, json=reset).status_code == 400
    change = {"current_password": current, "password": current}
    assert client.post(PASSWORD, json=change).status_code == 400
    ok(client.post(PASSWORD, json=dict(change, password=NEW)))
    assert client.post(LOGIN, json=credentials).status_code == 401


def test_change_password_and_one_time_recovery(boss):
    mobile = boss.application.test_client()
    desktop = boss.application.test_client()
    old_code = ok(mobile.post(REGISTER, json=EMPLOYEE))["recovery_code"]
    username = EMPLOYEE["username"]
    ok(desktop.post(LOGIN, json=dict(username=username, password=PASS)))
    assert mobile.post(PASSWORD, json=dict(current_password=NEW, password=NEW)).status_code == 400
    code = ok(mobile.post(PASSWORD, json=dict(current_password=PASS, password=NEW)))[
        "recovery_code"
    ]
    assert desktop.get(ME).status_code == 401
    assert desktop.post(LOGIN, json=dict(username=username, password=PASS)).status_code == 401
    assert (
        desktop.post(
            RECOVER, json=dict(username=username, code=old_code, password=PASS)
        ).status_code
        == 400
    )
    assert ok(mobile.get(ME))["user"]["username"] == username
    restore = dict(username=username, code=code, password=PASS)
    assert ok(desktop.post(RECOVER, json=restore))["recovery_code"] != code
    assert mobile.post(RECOVER, json=restore).status_code == 400
    assert mobile.get(ME).status_code == 401
    assert ok(desktop.get(ME))["user"]["username"] == username


def test_admin_reset_expires_and_is_single_use(boss, monkeypatch):
    employee = boss.application.test_client()
    uid = ok(employee.post(REGISTER, json=EMPLOYEE))["user"]["id"]
    path = f"{ROOT}/users/{uid}/reset"
    assert employee.post(path, json={}).status_code == 403
    code = ok(boss.post(path, json={}))["code"]
    begin = time()
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: begin + 1801))
    other = boss.application.test_client()
    restore = dict(username=EMPLOYEE["username"], code=code, password=NEW)
    assert other.post(RECOVER, json=restore).status_code == 400
    restore["code"] = ok(boss.post(path, json={}))["code"]
    assert ok(other.post(RECOVER, json=restore))["user"]["id"] == uid
    assert employee.post(RECOVER, json=restore).status_code == 400
    assert employee.get(ME).status_code == 401


def test_reactivation_does_not_revive_existing_sessions_or_temporary_codes(boss):
    staff = boss.application.test_client()
    uid = ok(staff.post(REGISTER, json=EMPLOYEE))["user"]["id"]
    path = f"{ROOT}/users/{uid}"
    code = ok(boss.post(path + "/reset", json={}))["code"]
    credentials = dict(username=EMPLOYEE["username"], password=PASS)
    ok(boss.patch(path, json={"active": False}))
    assert staff.post(LOGIN, json=credentials).status_code == 401
    ok(boss.patch(path, json={"active": True}))
    assert staff.get(ME).status_code == 401
    assert staff.post(RECOVER, json=dict(credentials, code=code)).status_code == 400
    assert ok(staff.post(LOGIN, json=credentials))["user"]["id"] == uid


def test_cross_site_submission_denied_and_same_origin_proxy_allowed(boss):
    for headers in (
        {"Origin": "https://example.org"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ):
        assert boss.post(MANAGE + "/invite", headers=headers, json={}).status_code == 403
    assert ok(boss.get(MANAGE))["invite"] == EMPLOYEE["invite"]
    headers = {
        "Origin": "https://localhost",
        "X-Forwarded-Proto": "https",
        "Sec-Fetch-Site": "same-origin",
    }
    assert (
        ok(boss.post(MANAGE + "/invite", headers=headers, json={}))["invite"] != EMPLOYEE["invite"]
    )


def test_codex_token_not_revealed_and_invalidated_after_password_change(boss):
    token = ok(boss.post(MANAGE + "/tokens", json={"name": "测试机"}))["token"]
    assert token not in boss.get(MANAGE).get_data(as_text=True)
    cli = boss.application.test_client(use_cookies=False)
    cli.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + token
    assert ok(cli.get(ME))["user"]["role"] == "admin"
    change = dict(current_password=PASS, password=NEW)
    assert cli.post(PASSWORD, json=change).status_code == 403
    ok(boss.post(PASSWORD, json=change))
    assert cli.get(ME).status_code == 401
    assert ok(boss.get(MANAGE))["tokens"] == []


def test_studio_download_requires_admin_browser_and_packages_portable_project(boss):
    url = MANAGE + "/studio"
    employee = boss.application.test_client()
    assert employee.get(url).status_code == 401
    ok(employee.post(REGISTER, json=EMPLOYEE))
    assert employee.get(url).status_code == 403
    token = ok(boss.post(MANAGE + "/tokens", json={"name": "测试机"}))["token"]
    cli = boss.application.test_client(use_cookies=False)
    assert cli.get(url, headers={"Authorization": "Bearer " + token}).status_code == 403

    response = boss.get(url)
    assert response.status_code == 200
    assert response.mimetype == "application/zip"
    assert "attachment; filename=FangyuStudio.zip" in response.headers["Content-Disposition"]
    assert token.encode() not in response.data
    with ZipFile(BytesIO(response.data)) as archive:
        assert archive.namelist() == ["FangyuStudio/" + name for name in FILES]
        skill = ".agents/skills/fangyu-studio/SKILL.md"
        assert "name: fangyu-studio" in archive.read("FangyuStudio/" + skill).decode()
        assert skill in archive.read("FangyuStudio/AGENTS.md").decode()
        assert "FangyuStudio.zip" in archive.read("FangyuStudio/先读我.txt").decode()
        assert archive.read("FangyuStudio/演示/参考音.wav").startswith(b"RIFF")
        for action in ("首次安装", "更换绑定"):
            launcher = archive.getinfo(f"FangyuStudio/{action}-Mac.command")
            assert (launcher.external_attr >> 16) & 0o111 == 0o111
            cmd = archive.read(f"FangyuStudio/{action}-Windows.cmd")
            assert b"\r\n" in cmd and b"\n" not in cmd.replace(b"\r\n", b"")
