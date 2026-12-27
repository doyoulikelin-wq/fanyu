"""Receive bounded previews only, independently of the management site's login API."""

import errno
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shutil
import sqlite3
import stat
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

from flask import Flask, request

from .db import connect, now
from .items import TERMS
from .media import inspect_media, make_preview

VARIANT = "preview-v1"
OWNER_FIELDS = {"owner", "name", "department", "active", "revision"}
CHUNK = 4 * 1024**2
MAX_SIZE = 2 * 1024**3
KEY = re.compile(r"[a-f0-9]{40}")
DIGEST = re.compile(r"[a-f0-9]{64}")
MUTABLE = ("title", "body", "tags", "consent")
IMMUTABLE = (
    "id",
    "key",
    "owner",
    "kind",
    "filename",
    "created_at",
    "size",
    "sha256",
    "variant",
    "original_size",
    "original_sha256",
    "width",
    "height",
    "duration",
    "mime",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS sync_owners (
    owner INTEGER PRIMARY KEY,
    user_id INTEGER UNIQUE REFERENCES users(id),
    name TEXT NOT NULL, department TEXT NOT NULL, active INTEGER NOT NULL,
    revision INTEGER NOT NULL, disabled_by_source INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE TABLE IF NOT EXISTS sync_imports (
    source_id INTEGER PRIMARY KEY, file_key TEXT NOT NULL UNIQUE,
    owner INTEGER NOT NULL REFERENCES sync_owners(owner),
    revision INTEGER NOT NULL, metadata TEXT NOT NULL,
    item_id INTEGER UNIQUE REFERENCES items(id)
) STRICT;
CREATE TABLE IF NOT EXISTS sync_sender_status (
    id INTEGER PRIMARY KEY CHECK(id=1), received_at INTEGER NOT NULL, payload TEXT NOT NULL
) STRICT;
"""


class Rejected(Exception):
    def __init__(self, status):
        self.status = status


def check(ok, status=400):
    if not ok:
        raise Rejected(status)


def number(value, maximum=2**63 - 1):
    return type(value) is int and 0 < value <= maximum


def validate_status(obj):
    def count(value):
        return type(value) is int and 0 <= value < 2**63

    queues = ("items", "owners", "withdraw")
    values = ("cutoff", "revision", "history_floor", "last_success")
    check(isinstance(obj, dict) and set(obj) == {*queues, *values, "errors"})
    check(all(count(obj[k]) for k in values))
    check(obj["history_floor"] <= obj["cutoff"])
    retries = 0
    for queue in queues:
        group = obj[queue]
        check(
            isinstance(group, dict)
            and set(group) == {"total", "delivered", "pending", "retrying"}
        )
        check(all(count(v) for v in group.values()))
        check(group["total"] == group["delivered"] + group["pending"])
        check(group["retrying"] <= group["pending"])
        retries += group["retrying"]
    errors = obj["errors"]
    check(isinstance(errors, dict) and len(errors) <= 100)
    for reason, n in errors.items():
        check(
            re.fullmatch(
                r"HTTP [1-5][0-9]{2}|[A-Za-z]{1,48}(?:Error|Exception)|RemoteDisconnected|Other",
                reason,
            )
        )
        check(number(n))
    check(sum(errors.values()) == retries)


def reconcile_page(db, obj):
    """Compare only source identifiers and revisions, never local numeric IDs."""
    collections = {
        "owners": ("sync_owners", "owner", "user_id"),
        "items": ("sync_imports", "source_id", "item_id"),
        "withdraw": ("sync_visibility", "source_id", "source_id"),
    }
    check(isinstance(obj, dict) and set(obj) == set(collections))
    result = {}
    for group, (table, key, mapped) in collections.items():
        rows = obj[group]
        check(isinstance(rows, list) and len(rows) <= 48)
        revisions = {}
        for row in rows:
            check(
                isinstance(row, list) and len(row) == 2 and all(number(n) for n in row)
            )
            check(row[0] not in revisions)
            revisions[row[0]] = row[1]
        if revisions:
            placeholders = ",".join("?" for _ in revisions)
            seen = db.execute(
                f"SELECT {key},revision,{mapped} FROM {table} WHERE {key} IN ({placeholders})",
                tuple(revisions),
            )
            for source_id, revision, target in seen:
                if revision > revisions[source_id] or (
                    revision == revisions[source_id] and target is not None
                ):
                    del revisions[source_id]
        result[group] = list(revisions)
    return result


def validate_owner(obj):
    check(number(obj["owner"]) and number(obj["revision"]))
    check(type(obj["active"]) is bool)
    for field, limit in (("name", 40), ("department", 60)):
        value = obj[field]
        check(isinstance(value, str) and len(value) <= limit and "\x00" not in value)
        check(not re.search(r"[\ud800-\udfff]", value))
    check(obj["name"].strip())


def metadata():
    obj = request.get_json(silent=True)
    check(isinstance(obj, dict))
    fields = {*MUTABLE, *IMMUTABLE, *OWNER_FIELDS}
    if obj.get("kind") == "work":
        from . import sync_business

        fields.update(sync_business.WORK_FIELDS)
    check(set(obj) == fields)
    validate_owner(obj)
    check(number(obj["id"]))
    check(obj["variant"] == VARIANT)
    check(all(number(obj[k], MAX_SIZE) for k in ("size", "original_size")), 413)
    for field in ("width", "height"):
        check(type(obj[field]) is int and 0 <= obj[field] < 2**63)
    duration = obj["duration"]
    check(
        type(duration) in (float, int)
        and 0 <= duration < 2**63
        and math.isfinite(duration)
    )
    check(obj["kind"] in ("image", "voice", "audio", "video", "work"))
    check(isinstance(obj["consent"], str) and obj["consent"] in TERMS)
    for field, limit in (
        ("title", 120),
        ("body", 5000),
        ("tags", 300),
        ("filename", 255),
        ("created_at", 48),
        ("key", 40),
        ("sha256", 64),
        ("original_sha256", 64),
        ("mime", 100),
    ):
        value = obj[field]
        check(isinstance(value, str) and len(value) <= limit and "\x00" not in value)
        check(not re.search(r"[\ud800-\udfff]", value))
    check(KEY.fullmatch(obj["key"]) and DIGEST.fullmatch(obj["sha256"]))
    check(
        DIGEST.fullmatch(obj["original_sha256"])
        and obj["original_sha256"] != obj["sha256"]
    )
    check(
        re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9.+_-]*/[A-Za-z0-9][A-Za-z0-9.+_-]*", obj["mime"]
        )
    )
    check(obj["title"].strip())
    name = obj["filename"]
    check(name.strip() not in ("", ".", "..") and "/" not in name and "\\" not in name)
    check(all(ord(c) >= 32 for c in name))
    try:
        datetime.fromisoformat(obj["created_at"])
    except ValueError:
        raise Rejected(400) from None
    if obj["kind"] == "work":
        sync_business.validate_work(obj)
    return obj


def mapped_account(db, owner):
    row = db.execute(
        "SELECT active FROM users WHERE id=? AND role='employee' AND username=? COLLATE BINARY",
        (owner["user_id"], f"cn:{owner['owner']}"),
    ).fetchone()
    check(row, 409)
    return row


def sync_owner(db, obj):
    """Only a newer owner snapshot may change account state across submissions."""
    oid = obj["owner"]
    current = db.execute("SELECT * FROM sync_owners WHERE owner=?", (oid,)).fetchone()
    values = (obj["name"], obj["department"], int(obj["active"]), obj["revision"])
    if current is None:
        db.execute(
            "INSERT INTO sync_owners(owner,name,department,active,revision) VALUES(?,?,?,?,?)",
            (oid, *values),
        )
    elif current["revision"] < obj["revision"]:
        disabled = current["disabled_by_source"]
        uid = current["user_id"]
        if uid is not None:
            account = mapped_account(db, current)
            if current["active"] != obj["active"]:
                # Remember whether this receiver, rather than a local admin, disabled it.
                if not obj["active"]:
                    disabled = account["active"]
                    db.execute(
                        "UPDATE users SET active=0,reset_hash=NULL,reset_until=NULL WHERE id=?",
                        (uid,),
                    )
                    db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
                elif disabled:
                    db.execute("UPDATE users SET active=1 WHERE id=?", (uid,))
                    disabled = 0
            for key in ("name", "department"):
                if current[key] != obj[key]:
                    db.execute(f"UPDATE users SET {key}=? WHERE id=?", (obj[key], uid))
        db.execute(
            "UPDATE sync_owners SET name=?,department=?,active=?,revision=?,disabled_by_source=? "
            "WHERE owner=?",
            (*values, disabled, oid),
        )
    return db.execute("SELECT * FROM sync_owners WHERE owner=?", (oid,)).fetchone()


def ensure_user(db, owner):
    if owner["user_id"] is not None:
        mapped_account(db, owner)
        return owner["user_id"]
    # ':' is outside the login, registration and recovery username alphabet.
    uid = db.execute(
        "INSERT INTO users(username,name,department,role,active,password_hash,recovery_hash,created_at) "
        "VALUES(?,?,?,'employee',?,?,?,?)",
        (
            f"cn:{owner['owner']}",
            owner["name"],
            owner["department"],
            owner["active"],
            secrets.token_hex(32),
            secrets.token_hex(32),
            now(),
        ),
    ).lastrowid
    db.execute(
        "UPDATE sync_owners SET user_id=?,disabled_by_source=1-active WHERE owner=?",
        (uid, owner["owner"]),
    )
    return uid


def consent_entry(db, iid, uid, mode, timestamp):
    db.execute(
        "INSERT INTO rights_history(item_id,user_id,consent,terms,created_at) VALUES(?,?,?,?,?)",
        (iid, uid, mode, TERMS[mode], timestamp),
    )


def offer(db, obj):
    prior = db.execute(
        "SELECT * FROM sync_imports WHERE source_id=? OR file_key=?",
        (obj["id"], obj["key"]),
    ).fetchall()
    check(len(prior) <= 1, 409)
    if prior:
        row = prior[0]
        previous = json.loads(row["metadata"])
        check(previous.get("variant") == VARIANT, 409)
        check(all(obj[k] == previous[k] for k in IMMUTABLE), 409)
        if row["revision"] >= obj["revision"]:
            return row
    else:
        check(
            not db.execute(
                "SELECT 1 FROM items WHERE file_key=?", (obj["key"],)
            ).fetchone(),
            409,
        )
    owner = sync_owner(db, obj)
    if prior and row["item_id"] is not None:
        iid, uid = row["item_id"], owner["user_id"]
        # A transfer of a source edit must not undo independent target-side edits.
        changes = {k: obj[k] for k in MUTABLE if obj[k] != previous[k]}
        if changes:
            assignments = ",".join(f"{k}=?" for k in changes)
            updated = db.execute(
                f"UPDATE items SET {assignments} WHERE id=? AND user_id=? AND file_key=?",
                (*changes.values(), iid, uid, obj["key"]),
            )
            check(updated.rowcount == 1, 409)
            if "consent" in changes and obj["kind"] != "work":
                consent_entry(db, iid, uid, obj["consent"], now())
        if obj["kind"] == "work":
            from . import sync_business

            sync_business.update_work(db, obj, iid)
    db.execute(
        """INSERT INTO sync_imports(source_id,file_key,owner,revision,metadata)
           VALUES(?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET
           revision=excluded.revision,metadata=excluded.metadata""",
        (
            obj["id"],
            obj["key"],
            obj["owner"],
            obj["revision"],
            json.dumps(obj, ensure_ascii=False),
        ),
    )
    return lookup(db, obj["key"])


def lookup(db, key):
    check(KEY.fullmatch(key))
    row = db.execute("SELECT * FROM sync_imports WHERE file_key=?", (key,)).fetchone()
    # A part/commit must never reuse a pending offer from the original-file protocol.
    check(row and json.loads(row["metadata"]).get("variant") == VARIANT, 409)
    return row


def author(db, row):
    return db.execute(
        "SELECT * FROM sync_owners WHERE owner=?", (row["owner"],)
    ).fetchone()


def length(path, destination=None):
    """A crash after link() but before SQLite commit leaves two names for one file."""
    try:
        attrs = path.lstat()
    except FileNotFoundError:
        return 0
    check(stat.S_ISREG(attrs.st_mode), 409)
    if attrs.st_nlink != 1:
        check(attrs.st_nlink == 2 and destination is not None, 409)
        check(
            os.path.lexists(destination)
            and os.path.samestat(attrs, destination.lstat()),
            409,
        )
    return attrs.st_size


def space(root, need):
    check(shutil.disk_usage(root).free > need + 1024**3, 507)


def files_for(stage, media, obj):
    """Keep old transfers isolated. There is never a media/<key> publication target."""
    key = obj["key"]
    suffix = ".jpg" if obj["kind"] == "image" else ".play"
    files = [(stage / (key + ".preview"), media / (key + suffix))]
    if obj["kind"] in ("video", "work"):
        files.append((stage / (key + ".poster"), media / (key + ".jpg")))
    return files


def validate_preview(path, obj):
    with path.open("rb") as file:
        head = file.read(12)
        file.seek(0)
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    if digest != obj["sha256"]:
        raise ValueError
    info = inspect_media(path, obj["kind"])
    if obj["kind"] == "image":
        valid = info["ext"] == "jpg" and max(info["width"], info["height"]) <= 1280
    else:
        # Reject alternate containers and formats requiring another transcoding pass.
        valid = head[4:8] == b"ftyp" and head[8:12] != b"qt  " and not info["transcode"]
        if obj["kind"] in ("video", "work"):
            valid = (
                valid
                and info["ext"] == "mp4"
                and max(info["width"], info["height"]) <= 720
            )
        else:
            valid = valid and info["ext"] == "m4a"
    if not valid:
        raise ValueError
    return info


def publish(db, obj, owner, files, info):
    """Publish only complete previews. Hard links also identify interrupted commits."""
    linked = []
    db.execute("BEGIN IMMEDIATE")
    try:
        with db:
            uid = ensure_user(db, owner)
            iid = add_item(db, obj, uid, info)
            for pending, destination in files:
                if os.path.lexists(destination):
                    check(os.path.samestat(pending.lstat(), destination.lstat()), 409)
                    continue
                os.link(pending, destination, follow_symlinks=False)
                linked.append((pending, destination))
    except Exception:
        for pending, destination in linked:
            if os.path.lexists(destination) and os.path.samestat(
                pending.lstat(), destination.lstat()
            ):
                destination.unlink()
        raise
    for pending, _ in files:
        pending.unlink(missing_ok=True)
    return iid


def add_item(db, obj, uid, info):
    # Called under BEGIN IMMEDIATE. All submission types share the same ID space.
    taken = db.execute("SELECT 1 FROM items WHERE id=?", (obj["id"],)).fetchone()
    iid = db.execute(
        """INSERT INTO items(id,user_id,kind,title,body,tags,consent,filename,file_key,
           mime,size,duration,width,height,media_info,created_at,preview_status,ai_status)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'ready','none')""",
        (
            None if taken else obj["id"],
            uid,
            obj["kind"],
            obj["title"],
            obj["body"],
            obj["tags"],
            obj["consent"],
            obj["filename"],
            obj["key"],
            obj["mime"],
            obj["original_size"],
            obj["duration"],
            obj["width"],
            obj["height"],
            json.dumps(dict(info, sync_preview_source=obj["id"])),
            obj["created_at"],
        ),
    ).lastrowid
    db.execute("UPDATE sync_imports SET item_id=? WHERE file_key=?", (iid, obj["key"]))
    if obj["kind"] == "work":
        from . import sync_business

        sync_business.update_work(db, obj, iid)
    else:
        consent_entry(db, iid, uid, obj["consent"], obj["created_at"])
    return iid


def create_receiver(root=None, token=None, archive=None):
    # Keep the existing factory signature, but no imported preview is an archive source.
    del archive
    root = Path(root if root is not None else os.environ["FY_DATA"]).resolve(
        strict=True
    )
    if token is None:
        token = Path(os.environ["FY_SYNC_TOKEN_FILE"]).read_text("ascii").rstrip("\r\n")
    if not isinstance(token, str) or not DIGEST.fullmatch(token):
        raise ValueError("Invalid receiver token")
    media, stage = root / "media", root / "sync-incoming"
    database = root / "fy.sqlite3"
    if (
        not database.is_file()
        or database.is_symlink()
        or not media.is_dir()
        or media.is_symlink()
    ):
        raise ValueError("An initialized site is required")
    stage.mkdir(mode=0o700, exist_ok=True)
    if stage.is_symlink() or not stage.is_dir():
        raise ValueError("Invalid incoming directory")
    stage.chmod(0o700)
    with closing(connect(root)) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] not in (3, 4):
            raise ValueError("Unsupported site database")
        db.executescript(SCHEMA)
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = CHUNK
    lock = threading.Lock()

    @app.before_request
    def authorize():
        header = request.headers.get("Authorization", "")
        check(hmac.compare_digest(header.encode(), f"Bearer {token}".encode()), 401)
        if request.endpoint != "part":
            check((request.content_length or 0) <= 65536, 413)

    @app.after_request
    def private(response):
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.errorhandler(Exception)
    def error(exc):
        code = getattr(exc, "code", 500)
        if isinstance(exc, Rejected):
            code = exc.status
        elif isinstance(exc, (FileExistsError, sqlite3.IntegrityError)):
            code = 409
        elif getattr(exc, "errno", None) in (
            errno.ENOSPC,
            getattr(errno, "EDQUOT", -1),
        ) or (getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL):
            code = 507
        return {"error": "sync request failed"}, code

    @app.get("/fy-sync/v1/health")
    def health():
        return {"ok": True, "variant": VARIANT}

    @app.post("/fy-sync/v1/status")
    def status():
        obj = request.get_json(silent=True)
        validate_status(obj)
        with lock, closing(connect(root)) as db:
            db.execute(
                """INSERT INTO sync_sender_status(id,received_at,payload) VALUES(1,?,?)
                   ON CONFLICT(id) DO UPDATE SET received_at=excluded.received_at,
                   payload=excluded.payload WHERE
                   json_extract(excluded.payload,'$.revision')>=json_extract(payload,'$.revision')""",
                (int(time.time()), json.dumps(obj)),
            )
            retry = db.execute(
                "SELECT value FROM settings WHERE name='sync_retry_request'"
            ).fetchone()
            if retry and re.fullmatch("[0-9a-f]{32}", retry[0]):
                return {"ok": True, "retry_request": retry[0]}
        return {"ok": True}

    @app.post("/fy-sync/v1/reconcile")
    def reconcile():
        obj = request.get_json(silent=True)
        with lock, closing(connect(root)) as db, db:
            db.execute("BEGIN")
            return reconcile_page(db, obj)

    @app.post("/fy-sync/v1/owner")
    def profile():
        obj = request.get_json(silent=True)
        check(isinstance(obj, dict) and set(obj) == OWNER_FIELDS)
        validate_owner(obj)
        with lock, closing(connect(root)) as db:
            db.execute("BEGIN IMMEDIATE")
            with db:
                current = sync_owner(db, obj)
                uid = ensure_user(db, current)
            return {"done": True, "user_id": uid}

    @app.post("/fy-sync/v1/offer")
    def begin():
        obj = metadata()
        with lock, closing(connect(root)) as db:
            db.execute("BEGIN IMMEDIATE")
            with db:
                row = offer(db, obj)
                active = author(db, row)["active"]
            if row["item_id"] is not None:
                return {"done": True, "offset": obj["size"], "item_id": row["item_id"]}
            if not active:
                return {"done": True, "offset": 0}
            offset = length(*files_for(stage, media, obj)[0])
            check(offset <= obj["size"], 409)
            space(root, obj["size"] - offset)
            return {"done": False, "offset": offset}

    @app.post("/fy-sync/v1/part/<key>/<int:offset>")
    def part(key, offset):
        content = request.get_data(cache=False)
        check(content)
        with lock, closing(connect(root)) as db:
            row = lookup(db, key)
            check(row["item_id"] is None and author(db, row)["active"], 409)
            obj = json.loads(row["metadata"])
            path, _ = files_for(stage, media, obj)[0]
            check(offset == length(path), 409)
            check(offset + len(content) <= obj["size"], 409)
            space(root, len(content))
            flags = (
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            )
            with os.fdopen(os.open(path, flags, 0o600), "ab") as file:
                attrs = os.fstat(file.fileno())
                check(attrs.st_size == offset and attrs.st_nlink == 1, 409)
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            return {"offset": offset + len(content)}

    @app.post("/fy-sync/v1/commit/<key>")
    def commit(key):
        msg = request.get_json(silent=True)
        check(
            isinstance(msg, dict)
            and set(msg) == {"revision"}
            and number(msg["revision"])
        )
        with lock, closing(connect(root)) as db:
            row = lookup(db, key)
            if row["item_id"] is not None:
                return {"done": True, "item_id": row["item_id"]}
            owner = author(db, row)
            check(row["revision"] == msg["revision"] and owner["active"], 409)
            obj = json.loads(row["metadata"])
            files = files_for(stage, media, obj)
            path, dst = files[0]
            check(length(path, dst) == obj["size"], 409)
            check(not os.path.lexists(media / key), 409)
            for pending, destination in files:
                length(pending, destination)
                if os.path.lexists(destination):
                    check(
                        pending.exists()
                        and os.path.samestat(pending.lstat(), destination.lstat()),
                        409,
                    )
            if len(files) == 1:
                other = ".play" if obj["kind"] == "image" else ".jpg"
                check(not os.path.lexists(media / (key + other)), 409)
            try:
                info = validate_preview(path, obj)
            except ValueError:
                # Never unlink a pre-existing file in the site's media directory.
                if path.stat().st_nlink == 1:
                    path.unlink()
                raise Rejected(422) from None
            if obj["kind"] in ("video", "work"):
                poster, destination = files[1]
                if not os.path.lexists(destination):
                    make_preview(
                        path, "video", dict(info, transcode=False), poster, path
                    )
                check(length(poster, destination) > 0, 422)
            iid = publish(db, obj, owner, files, info)
            return {"done": True, "item_id": iid}

    from . import sync_business, sync_visibility

    sync_business.register(app, root, lock)
    sync_visibility.register(app, root, lock)
    return app
