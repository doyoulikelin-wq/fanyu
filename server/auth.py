import hashlib
import re
import secrets
import time

from flask import Blueprint, current_app, g, request
from werkzeug.security import check_password_hash, generate_password_hash

from .common import admin, data, field, page_args, require, web_only
from .db import audit, now, one, query, run, transaction

bp = Blueprint("auth", __name__)
DAYS = 365 * 86400
COOKIE = "fy_session"
PUBLIC = {"auth.login", "auth.register", "auth.recover"}
USER_FIELDS = "u.id,u.username,u.name,u.department,u.role,u.active,u.created_at"


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def new_code():
    return secrets.token_hex(12).upper()


def username(obj):
    name = field(obj, "username", 32, True)
    require(re.fullmatch(r"[a-zA-Z0-9._-]{3,32}", name), "账号需为 3 至 32 位字母、数字或 . - _")
    return name


def password(obj, key="password", *, existing=False):
    p = obj.get(key)
    minimum = 6 if existing else 8
    require(
        isinstance(p, str) and minimum <= len(p) <= 128 and p.strip(),
        f"密码需为 {minimum} 到 128 位",
    )
    return p


def add_user(login, pwd, name, department, role, recovery):
    return run(
        "INSERT INTO users(username,name,department,role,password_hash,recovery_hash,created_at) VALUES(?,?,?,?,?,?,?)",
        (login, name, department, role, pwd, digest(recovery), now()),
    ).lastrowid


def bootstrap(app, login, pwd, invite):
    with app.app_context(), transaction():
        require(not one("SELECT 1 FROM users LIMIT 1"), "已有用户，禁止重复初始化")
        recovery = new_code()
        add_user(
            username({"username": login}),
            generate_password_hash(password({"password": pwd})),
            "方育运营",
            "总部",
            "admin",
            recovery,
        )
        run("INSERT INTO settings(name,value) VALUES('invite',?)", (invite,))
        return {"recovery_code": recovery}


def public_user(row):
    return {**dict(row), "active": bool(row["active"])}


def start_session(uid):
    key = secrets.token_urlsafe(36)
    run(
        "DELETE FROM sessions WHERE digest=? OR expires<=?",
        (digest(request.cookies.get(COOKIE, "")), int(time.time())),
    )
    run("INSERT INTO sessions VALUES(?,?,?)", (digest(key), uid, int(time.time()) + DAYS))
    g.cookie = key
    g.user = public_user(one(f"SELECT {USER_FIELDS} FROM users u WHERE u.id=?", (uid,)))
    return g.user


def authorize():
    g.user = None
    if request.blueprint == "sso":
        return  # These routes have their own protocol and session checks.
    header = request.headers.get("Authorization")
    if request.method not in ("GET", "HEAD", "OPTIONS") and not header:
        origin = request.headers.get("Origin")
        if origin:
            require(origin.rstrip("/") == request.host_url.rstrip("/"), "请从本站提交", 403)
        require(
            request.headers.get("Sec-Fetch-Site") not in ("cross-site", "same-site"),
            "请从本站提交",
            403,
        )
    if request.endpoint in PUBLIC:
        require(not header, "请通过网页登录", 403)
        return
    if header:
        scheme, _, key = header.partition(" ")
        require(scheme.lower() == "bearer" and key, "访问令牌无效", 401)
        row = one(
            f"""SELECT {USER_FIELDS},t.id tid,t.last_used FROM tokens t JOIN users u ON u.id=t.user_id
                    WHERE t.digest=? AND u.active AND u.role='admin'""",
            (digest(key),),
        )
        require(row, "访问令牌无效或已撤销", 401)
        g.user = public_user(row)
        g.token_id = g.user.pop("tid")
        last = g.user.pop("last_used")
        stamp = now()
        if not last or last[:16] != stamp[:16]:
            run("UPDATE tokens SET last_used=? WHERE id=?", (stamp, g.token_id))
    else:
        raw = request.cookies.get(COOKIE, "")
        require(raw, "请先登录", 401)
        epoch = int(time.time())
        row = one(
            f"""SELECT {USER_FIELDS},s.expires FROM sessions s JOIN users u ON u.id=s.user_id
                    WHERE s.digest=? AND s.expires>? AND u.active""",
            (digest(raw), epoch),
        )
        require(row, "登录已失效，请重新登录", 401)
        g.user = public_user(row)
        if g.user["username"].startswith("cn:"):
            from .sso import verify_session

            verify_session(digest(raw))
            g.user["source_admin"] = bool(g.get("source_admin"))
            if request.method not in ("GET", "HEAD", "OPTIONS"):
                require(request.endpoint in {"auth.logout", "items.play"}, "请到小捷站操作", 403)
            return
        if g.user.pop("expires") < epoch + DAYS - 86400:
            run("UPDATE sessions SET expires=? WHERE digest=?", (epoch + DAYS, digest(raw)))
            g.cookie = raw


def response_headers(resp):
    if "cookie" in g:
        resp.set_cookie(
            COOKIE,
            g.cookie,
            httponly=True,
            samesite="Lax",
            secure=not current_app.testing,
            path="/fy",
            max_age=DAYS if g.cookie else 0,
        )
    resp.headers["Cache-Control"] = "private, no-store"
    return resp


@bp.get("/me")
def me():
    return {"user": g.user}


@bp.post("/auth/login")
def login():
    obj = data()
    row = one("SELECT id,password_hash,active FROM users WHERE username=?", (username(obj),))
    pwd = password(obj, existing=True)
    require(
        row and row["active"] and check_password_hash(row["password_hash"], pwd),
        "账号或密码有误，请重新输入",
        401,
    )
    with transaction():
        require(
            one(
                "SELECT 1 FROM users WHERE id=? AND password_hash=? AND active",
                (row["id"], row["password_hash"]),
            ),
            "请重新登录",
            401,
        )
        user = start_session(row["id"])
        audit("login", row["id"])
    return {"user": user}


@bp.post("/auth/logout")
def logout():
    web_only()
    run("DELETE FROM sessions WHERE digest=?", (digest(request.cookies[COOKIE]),))
    g.cookie = ""
    return {"ok": True}


@bp.post("/auth/register")
def register():
    require(current_app.config.get("FY_SITE") != "management", "请到小捷站注册", 403)
    obj = data()
    login = username(obj)
    name = field(obj, "name", 40, True)
    dep = field(obj, "department", 60)
    invite = field(obj, "invite", 64, True)
    require(
        one("SELECT 1 FROM settings WHERE name='invite' AND value=?", (invite,)),
        "邀请码无效，请向负责人获取",
    )
    pwd = generate_password_hash(password(obj))
    recovery = new_code()
    with transaction():
        require(
            one("SELECT 1 FROM settings WHERE name='invite' AND value=?", (invite,)), "邀请码已失效"
        )
        require(
            not one("SELECT 1 FROM users WHERE username=?", (login,)),
            "该账号已注册，请直接登录或找回密码",
            409,
        )
        uid = add_user(login, pwd, name, dep, "employee", recovery)
        user = start_session(uid)
        audit("register", uid)
    return {"user": user, "recovery_code": recovery}


def rotate_password(uid, hashed):
    code = new_code()
    run(
        "UPDATE users SET password_hash=?,recovery_hash=?,reset_hash=NULL,reset_until=NULL WHERE id=?",
        (hashed, digest(code), uid),
    )
    run("DELETE FROM sessions WHERE user_id=?", (uid,))
    run("DELETE FROM tokens WHERE user_id=?", (uid,))
    user = start_session(uid)
    audit("password", uid)
    return {"user": user, "recovery_code": code}


@bp.post("/auth/recover")
def recover():
    obj = data()
    login = username(obj)
    code = field(obj, "code", 100, True).replace("-", "").replace(" ", "").upper()
    hashed = generate_password_hash(password(obj))
    with transaction():
        row = one(
            """SELECT id FROM users WHERE username=? AND active AND
                  (recovery_hash=? OR (reset_hash=? AND reset_until>?))""",
            (login, digest(code), digest(code), int(time.time())),
        )
        require(row, "账号或恢复码有误，或临时码已失效")
        return rotate_password(row["id"], hashed)


def verify_password(raw):
    uid = g.user["id"]
    row = one("SELECT password_hash FROM users WHERE id=?", (uid,))
    require(check_password_hash(row["password_hash"], raw), "当前密码不正确")
    return row["password_hash"]


@bp.post("/auth/password")
def change_password():
    web_only()
    obj = data()
    previous = verify_password(password(obj, "current_password", existing=True))
    hashed = generate_password_hash(password(obj))
    with transaction():
        require(
            one("SELECT 1 FROM users WHERE id=? AND password_hash=?", (g.user["id"], previous)),
            "请重新登录",
            401,
        )
        return rotate_password(g.user["id"], hashed)


@bp.post("/auth/recovery-code")
def recovery_code():
    web_only()
    previous = verify_password(password(data(), existing=True))
    code = new_code()
    result = run(
        "UPDATE users SET recovery_hash=?, reset_hash=NULL,reset_until=NULL WHERE id=? AND password_hash=?",
        (digest(code), g.user["id"], previous),
    )
    require(result.rowcount == 1, "请重新登录", 401)
    return {"recovery_code": code}


@bp.get("/manage")
def manage():
    admin()
    web_only()
    return {
        "invite": one("SELECT value FROM settings WHERE name='invite'")[0],
        "tokens": [
            dict(r)
            for r in query(
                "SELECT id,name,created_at,last_used FROM tokens WHERE user_id=? ORDER BY id DESC",
                (g.user["id"],),
            )
        ],
    }


@bp.post("/manage/invite")
def reset_invite():
    admin()
    web_only()
    invite = secrets.token_hex(5).upper()
    run("UPDATE settings SET value=? WHERE name='invite'", (invite,))
    audit("invite", g.user["id"])
    return {"invite": invite}


@bp.post("/manage/tokens")
def make_token():
    admin()
    web_only()
    name = field(data(), "name", 50, True)
    key = "fy_" + secrets.token_urlsafe(36)
    tid = run(
        "INSERT INTO tokens(user_id,digest,name,created_at) VALUES(?,?,?,?)",
        (g.user["id"], digest(key), name, now()),
    ).lastrowid
    audit("token_create", tid)
    return {"token": key, "id": tid}


@bp.delete("/manage/tokens/<int:tid>")
def revoke(tid):
    admin()
    web_only()
    run("DELETE FROM tokens WHERE id=? AND user_id=?", (tid, g.user["id"]))
    audit("token_revoke", tid)
    return {"ok": True}


@bp.post("/users/<int:uid>/reset")
def reset_user(uid):
    admin()
    web_only()
    code = secrets.token_hex(5).upper()
    result = run(
        "UPDATE users SET reset_hash=?,reset_until=? WHERE id=? AND role='employee' AND active "
        "AND username NOT LIKE 'cn:%'",
        (digest(code), int(time.time()) + 1800, uid),
    )
    require(result.rowcount == 1, "未找到有效员工", 404)
    audit("employee_reset", uid)
    return {"code": code}


@bp.patch("/users/<int:uid>")
def change_user(uid):
    admin()
    web_only()
    active = data().get("active")
    require(isinstance(active, bool), "状态格式错误")
    with transaction():
        if one("SELECT 1 FROM users WHERE id=? AND username LIKE 'cn:%'", (uid,)):
            owner = one("SELECT active FROM sync_owners WHERE user_id=?", (uid,))
            require(owner and (not active or owner["active"]), "请先在小捷站启用账号", 409)
            run("UPDATE sync_owners SET disabled_by_source=0 WHERE user_id=?", (uid,))
        result = run(
            "UPDATE users SET active=?,reset_hash=NULL,reset_until=NULL WHERE id=? AND role='employee'",
            (int(active), uid),
        )
        require(result.rowcount == 1, "未找到员工", 404)
        if not active:
            run("DELETE FROM sessions WHERE user_id=?", (uid,))
        audit("activate" if active else "disable", uid)
    return {"ok": True}


@bp.get("/users")
def list_users():
    admin()
    page, limit = page_args()
    term = field(request.args, "q", 120).lower()
    clause = "WHERE instr(lower(name||' '||department||' '||username),?)"
    params = (term,) if term else ()
    if not term:
        clause = ""
    count = one("SELECT count(*) FROM users " + clause, params)[0]
    users = []
    for row in query(
        f"SELECT {USER_FIELDS} FROM users u {clause} ORDER BY role DESC,id DESC LIMIT ? OFFSET ?",
        (*params, limit, (page - 1) * limit),
    ):
        uid = row["id"]
        counts = {"media": 0, "idea": 0, "douyin": 0}
        for kind, n in query(
            "SELECT kind,count(*) FROM items WHERE user_id=? AND kind!='work' GROUP BY kind", (uid,)
        ):
            counts[kind if kind in counts else "media"] += n
        counts["work"] = one(
            """SELECT count(*) FROM (SELECT id FROM items WHERE kind='work' AND user_id=?
                              UNION SELECT s.work_id FROM items m JOIN sources s ON s.source_id=m.id WHERE m.user_id=?)""",
            (uid, uid),
        )[0]
        users.append({**public_user(row), "counts": counts})
    return {"items": users, "page": page, "limit": limit, "total": count}


@bp.get("/users/<int:uid>")
def get_user(uid):
    admin()
    require(uid < 2**63, "成员不存在", 404)
    row = one(f"SELECT {USER_FIELDS} FROM users u WHERE u.id=?", (uid,))
    require(row, "成员不存在", 404)
    return public_user(row)
