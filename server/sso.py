"""Single registered OpenID Connect client. The source is the only password authority."""

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from flask import Blueprint, current_app, g, redirect, request

from . import auth
from .common import Problem, admin, require, web_only
from .db import audit, connect, one, run, transaction
from .sync_visibility import SCHEMA

bp = Blueprint("sso", __name__)
CLIENT = "fy-management"
PREFIX = "/fy/api/sso"
FLOW_COOKIE = "__Host-fy-flow"
FLOW_TTL = 300
LIFETIME = 8 * 3600
RANDOM = re.compile(r"[A-Za-z0-9_-]{43}")
SESSION_SCHEMA = """
CREATE TABLE IF NOT EXISTS fy_sso_flow (
    digest TEXT PRIMARY KEY, expires INTEGER NOT NULL, payload TEXT NOT NULL
) STRICT;
CREATE TABLE IF NOT EXISTS fy_sso_access (
    digest TEXT PRIMARY KEY, expires INTEGER NOT NULL,
    session TEXT NOT NULL REFERENCES sessions(digest) ON DELETE CASCADE
) STRICT;
CREATE TABLE IF NOT EXISTS fy_sso_session (
    session TEXT PRIMARY KEY REFERENCES sessions(digest) ON DELETE CASCADE,
    issuer TEXT NOT NULL, subject TEXT NOT NULL, access TEXT NOT NULL, expires INTEGER NOT NULL
) STRICT;
"""


def origin(key):
    raw = os.environ.get(key, "").rstrip("/")
    parsed = urlsplit(raw)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or raw != "https://" + parsed.netloc
        or "\\" in raw
        or not raw.isascii()
    ):
        raise RuntimeError(f"{key} must be an HTTPS origin")
    return raw


def configure(app):
    mode = os.environ.get("FY_SITE", "standalone")
    if mode not in {"standalone", "source", "management"}:
        raise RuntimeError("Invalid FY_SITE")
    app.config["FY_SITE"] = mode
    with closing(connect(app.config["DATA"])) as db:
        db.executescript(SCHEMA)
        if mode != "standalone":
            import jwt  # noqa: F401

            source = origin("FY_SOURCE_ORIGIN")
            target = origin("FY_MANAGEMENT_ORIGIN")
            if source == target:
                raise RuntimeError("Two distinct HTTPS hosts are required")
            app.config.update(
                FY_SOURCE=source,
                FY_TARGET=target,
                FY_ISSUER=source + PREFIX,
                FY_CALLBACK=target + PREFIX + "/callback",
            )
            db.executescript(SESSION_SCHEMA)
            if mode == "source":
                from cryptography.hazmat.primitives import serialization
                from cryptography.hazmat.primitives.asymmetric import rsa

                pem = Path(os.environ["FY_SIGNING_KEY_FILE"]).read_bytes()
                key = serialization.load_pem_private_key(pem, password=None)
                if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < 2048:
                    raise RuntimeError("RSA signing key required")
                app.config["FY_SIGNER"] = key
            else:
                from .sync_receive import SCHEMA as receiver_schema

                db.executescript(receiver_schema)
                with db:
                    db.execute(
                        "INSERT OR IGNORE INTO settings(name,value) VALUES('sso_issuer',?)",
                        (source + PREFIX,),
                    )
                    pinned = db.execute(
                        "SELECT value FROM settings WHERE name='sso_issuer'"
                    ).fetchone()[0]
                    if pinned != source + PREFIX:
                        raise RuntimeError(
                            "Existing source identities require an explicit migration"
                        )
    app.register_blueprint(bp, url_prefix="/fy/api")
    app.add_url_rule("/fy/api/manage/sync", "sync_status", sync_status)
    app.add_url_rule(
        "/fy/api/manage/sync/retry", "sync_retry", sync_retry, methods=["POST"]
    )


def sync_retry():
    admin()
    web_only()
    require(current_app.config["FY_SITE"] == "management", "仅管理站提供重试", 404)
    with transaction():
        run(
            """INSERT INTO settings(name,value) VALUES('sync_retry_request',?)
               ON CONFLICT(name) DO UPDATE SET value=excluded.value""",
            (secrets.token_hex(16),),
        )
        audit("sync_retry", "failed")
    return {"ok": True}


def sync_status():
    admin()
    web_only()
    require(current_app.config["FY_SITE"] == "management", "仅管理站提供同步状态", 404)
    row = one("SELECT received_at,payload FROM sync_sender_status WHERE id=1")
    report = json.loads(row["payload"]) if row else {}
    groups = [report.get(k, {}) for k in ("owners", "items", "withdraw")]
    return {
        "people": one("SELECT count(user_id) FROM sync_owners")[0],
        "items": one("SELECT count(item_id) FROM sync_imports")[0],
        "pending": sum(q.get("pending", 0) for q in groups) if row else None,
        "failed": sum(q.get("retrying", 0) for q in groups) if row else None,
        "last_seen": datetime.fromtimestamp(
            row["received_at"], timezone.utc
        ).isoformat()
        if row
        else None,
        "errors": [f"{k} × {v}" for k, v in report.get("errors", {}).items()],
    }


def check_site(site):
    cfg = current_app.config
    require(cfg["FY_SITE"] == site, "本站没有此登录入口", 404)
    wanted = cfg["FY_SOURCE" if site == "source" else "FY_TARGET"]
    require(request.host_url.rstrip("/") == wanted, "请使用配置的 HTTPS 域名", 400)


def backchannel(path, form=None, bearer=None):
    """Use only the fixed HTTPS issuer. No redirects or client-provided hosts."""
    conn = http.client.HTTPSConnection(
        urlsplit(current_app.config["FY_SOURCE"]).netloc, timeout=5
    )
    try:
        headers = {"Accept": "application/json"}
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        conn.request(
            "POST" if form else "GET",
            PREFIX + path,
            urlencode(form) if form else None,
            headers,
        )
        reply = conn.getresponse()
        require(reply.status != 401, "小捷登录已过期，请重新登录", 401)
        require(reply.status == 200, "暂时无法验证小捷账号", 503)
        obj = json.loads(reply.read(32768))
        require(isinstance(obj, dict), "登录服务响应异常", 502)
        return obj
    except (OSError, ValueError, http.client.HTTPException):
        raise Problem("暂时无法连接小捷登录服务", 503) from None
    finally:
        conn.close()


def source_ready():
    cfg = current_app.config
    until, ready = cfg.get("FY_READY", (0, False))
    if time.monotonic() >= until:
        try:
            ready = (
                backchannel("/.well-known/openid-configuration").get("issuer")
                == cfg["FY_ISSUER"]
            )
        except Problem:
            ready = False
        cfg["FY_READY"] = (time.monotonic() + (60 if ready else 10), ready)
    return ready


def flow(payload, ttl=FLOW_TTL):
    ticket = secrets.token_urlsafe(32)
    now = int(time.time())
    run("DELETE FROM fy_sso_flow WHERE expires<=?", (now,))
    run("DELETE FROM fy_sso_access WHERE expires<=?", (now,))
    run(
        "INSERT INTO fy_sso_flow VALUES(?,?,?)",
        (auth.digest(ticket), now + ttl, json.dumps(payload)),
    )
    return ticket


def read_flow(ticket, consume=False):
    if not RANDOM.fullmatch(ticket):
        return None
    args = (auth.digest(ticket), int(time.time()))
    sql = "fy_sso_flow WHERE digest=? AND expires>?"
    if consume:
        with transaction():
            row = one("DELETE FROM " + sql + " RETURNING payload", args)
    else:
        row = one("SELECT payload FROM " + sql, args)
    return json.loads(row[0]) if row else None


def handoff(url, ticket=None):
    response = redirect(url, 303)
    response.headers["Referrer-Policy"] = "no-referrer"
    response.set_cookie(
        FLOW_COOKIE,
        ticket or "",
        secure=True,
        httponly=True,
        samesite="Lax",
        path="/",
        max_age=FLOW_TTL if ticket else 0,
    )
    return response


def challenge(verifier):
    return (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode()
    )


@bp.get("/auth/config")
def config():
    cfg = current_app.config
    site = cfg["FY_SITE"]
    result = {"site": site, "source_url": None, "login_url": None, "continue_url": None}
    if site == "management":
        result["source_url"] = cfg["FY_SOURCE"] + "/fy/"
        if request.host_url.rstrip("/") == cfg["FY_TARGET"] and source_ready():
            result["login_url"] = PREFIX + "/start"
    if site == "source" and read_flow(request.cookies.get(FLOW_COOKIE, "")):
        result["continue_url"] = PREFIX + "/continue"
    return result


@bp.get("/sso/.well-known/openid-configuration")
def discovery():
    check_site("source")
    issuer = current_app.config["FY_ISSUER"]
    return dict(
        issuer=issuer,
        authorization_endpoint=issuer + "/authorize",
        token_endpoint=issuer + "/token",
        userinfo_endpoint=issuer + "/userinfo",
        jwks_uri=issuer + "/jwks",
        response_types_supported=["code"],
        grant_types_supported=["authorization_code"],
        subject_types_supported=["public"],
        scopes_supported=["openid"],
        id_token_signing_alg_values_supported=["RS256"],
        token_endpoint_auth_methods_supported=["none"],
        code_challenge_methods_supported=["S256"],
    )


@bp.get("/sso/jwks")
def jwks():
    check_site("source")
    import jwt

    key = jwt.algorithms.RSAAlgorithm.to_jwk(
        current_app.config["FY_SIGNER"].public_key(), as_dict=True
    )
    return {"keys": [{**key, "kid": "fy-source", "alg": "RS256", "use": "sig"}]}


@bp.get("/sso/start")
def start():
    check_site("management")
    args = {k: secrets.token_urlsafe(32) for k in ("state", "nonce", "verifier")}
    params = dict(
        client_id=CLIENT,
        response_type="code",
        scope="openid",
        state=args["state"],
        nonce=args["nonce"],
        redirect_uri=current_app.config["FY_CALLBACK"],
        code_challenge=challenge(args["verifier"]),
        code_challenge_method="S256",
    )
    return handoff(
        current_app.config["FY_ISSUER"] + "/authorize?" + urlencode(params), flow(args)
    )


def source_user(session):
    return one(
        """SELECT u.id,u.name,u.department,u.role FROM sessions s
                  JOIN users u ON u.id=s.user_id WHERE s.digest=? AND s.expires>?
                  AND u.active AND u.username NOT LIKE 'cn:%'""",
        (session, int(time.time())),
    )


def issue_code(params):
    session = auth.digest(request.cookies.get(auth.COOKIE, ""))
    if not source_user(session):
        return handoff("/fy/", flow(params))
    ticket = flow(
        dict(
            session=session, challenge=params["code_challenge"], nonce=params["nonce"]
        ),
        60,
    )
    return handoff(
        current_app.config["FY_CALLBACK"]
        + "?"
        + urlencode(dict(code=ticket, state=params["state"]))
    )


@bp.get("/sso/authorize")
def authorize():
    check_site("source")
    args = request.args
    fixed = dict(
        client_id=CLIENT,
        redirect_uri=current_app.config["FY_CALLBACK"],
        response_type="code",
        scope="openid",
        code_challenge_method="S256",
    )
    require(all(args.get(k) == v for k, v in fixed.items()), "无效的登录请求")
    params = {k: args.get(k, "") for k in ("state", "nonce", "code_challenge")}
    require(all(RANDOM.fullmatch(v) for v in params.values()), "登录参数无效")
    return issue_code(params)


@bp.get("/sso/continue")
def resume():
    check_site("source")
    params = read_flow(request.cookies.get(FLOW_COOKIE, ""), consume=True)
    if not params or "state" not in params:
        return handoff("/fy/?sso=error")
    return issue_code(params)


@bp.post("/sso/token")
def exchange():
    check_site("source")
    import jwt

    fields = request.form
    if (
        fields.get("client_id") != CLIENT
        or fields.get("redirect_uri") != current_app.config["FY_CALLBACK"]
        or fields.get("grant_type") != "authorization_code"
    ):
        return {"error": "invalid_request"}, 400
    code = read_flow(fields.get("code", ""), consume=True)
    verifier = fields.get("code_verifier", "")
    if (
        not code
        or "session" not in code
        or not RANDOM.fullmatch(verifier)
        or not hmac.compare_digest(code["challenge"], challenge(verifier))
    ):
        return {"error": "invalid_grant"}, 400
    now = int(time.time())
    access = secrets.token_urlsafe(32)
    with transaction():
        user = source_user(code["session"])
        if not user:
            return {"error": "invalid_grant"}, 400
        run(
            "INSERT INTO fy_sso_access VALUES(?,?,?)",
            (auth.digest(access), now + LIFETIME, code["session"]),
        )
    claims = dict(
        iss=current_app.config["FY_ISSUER"],
        sub=str(user["id"]),
        aud=CLIENT,
        iat=now,
        exp=now + 90,
        nonce=code["nonce"],
    )
    signed = jwt.encode(
        claims,
        current_app.config["FY_SIGNER"],
        algorithm="RS256",
        headers={"kid": "fy-source"},
    )
    return dict(
        access_token=access, token_type="Bearer", expires_in=LIFETIME, id_token=signed
    )


@bp.get("/sso/userinfo")
def userinfo():
    check_site("source")
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    require(
        scheme.lower() == "bearer" and RANDOM.fullmatch(token), "无效的登录授权", 401
    )
    row = one(
        "SELECT session FROM fy_sso_access WHERE digest=? AND expires>?",
        (auth.digest(token), int(time.time())),
    )
    user = source_user(row[0]) if row else None
    require(user, "登录已失效", 401)
    return dict(
        sub=str(user["id"]),
        name=user["name"],
        department=user["department"],
        role=user["role"],
    )


def identity(tokens, nonce):
    import jwt

    keys = backchannel("/jwks")["keys"]
    require(
        isinstance(keys, list) and len(keys) == 1 and keys[0]["kty"] == "RSA",
        "签名密钥无效",
    )
    public = jwt.algorithms.RSAAlgorithm.from_jwk(keys[0])
    claims = jwt.decode(
        tokens["id_token"],
        public,
        algorithms=["RS256"],
        issuer=current_app.config["FY_ISSUER"],
        audience=CLIENT,
        options={
            "require": ["sub", "iat", "exp", "nonce", "iss", "aud"],
            "strict_aud": True,
        },
    )
    access = tokens["access_token"]
    require(claims["nonce"] == nonce and RANDOM.fullmatch(access), "登录验证失败")
    user = backchannel("/userinfo", bearer=access)
    require(
        user["sub"] == claims["sub"] and re.fullmatch("[1-9][0-9]{0,17}", user["sub"]),
        "账号不匹配",
    )
    require(
        0 < len(user["name"].strip()) <= 40 and len(user["department"]) <= 60,
        "资料无效",
    )
    return user, access


@bp.get("/sso/callback")
def callback():
    check_site("management")
    import jwt
    from .sync_receive import ensure_user, sync_owner

    cfg = current_app.config
    try:
        params = read_flow(request.cookies.get(FLOW_COOKIE, ""), consume=True)
        require(
            params and params["state"] == request.args.get("state"), "登录链接已失效"
        )
        tokens = backchannel(
            "/token",
            dict(
                grant_type="authorization_code",
                client_id=CLIENT,
                redirect_uri=cfg["FY_CALLBACK"],
                code=request.args.get("code", ""),
                code_verifier=params["verifier"],
            ),
        )
        user, access = identity(tokens, params["nonce"])
        with transaction() as db:
            owner = sync_owner(
                db,
                dict(
                    owner=int(user["sub"]),
                    name=user["name"],
                    department=user["department"],
                    active=True,
                    revision=0,
                ),
            )
            require(owner["active"], "账号已停用", 403)
            uid = ensure_user(db, owner)
            require(
                one(
                    "SELECT 1 FROM users WHERE id=? AND active AND role='employee' AND username=?",
                    (uid, "cn:" + user["sub"]),
                ),
                "本站访问已暂停",
                403,
            )
            auth.start_session(uid)
            expire = int(time.time()) + LIFETIME
            local = auth.digest(g.cookie)
            run("UPDATE sessions SET expires=? WHERE digest=?", (expire, local))
            run(
                "INSERT INTO fy_sso_session VALUES(?,?,?,?,?)",
                (local, cfg["FY_ISSUER"], user["sub"], access, expire),
            )
            audit("sso_login", uid)
    except (
        Problem,
        KeyError,
        TypeError,
        ValueError,
        jwt.PyJWTError,
        sqlite3.IntegrityError,
    ):
        g.pop("cookie", None)
        return handoff("/fy/?sso=error")
    return handoff("/fy/")


def verify_session(local):
    require(current_app.config["FY_SITE"] == "management", "请重新登录", 401)
    row = one(
        "SELECT * FROM fy_sso_session WHERE session=? AND expires>? AND issuer=?",
        (local, int(time.time()), current_app.config["FY_ISSUER"]),
    )
    require(row and g.user["username"] == "cn:" + row["subject"], "请重新登录", 401)
    if request.endpoint != "auth.logout":
        try:
            info = backchannel("/userinfo", bearer=row["access"])
            require(info.get("sub") == row["subject"], "登录已失效", 401)
            g.source_admin = info.get("role") == "admin"
        except Problem as exc:
            if exc.status == 401:
                run("DELETE FROM sessions WHERE digest=?", (local,))
            raise
    g.federated = True
