"""One-way notes and finished works using the same ID map as media previews."""

import json
import re
from contextlib import closing
from datetime import datetime

NOTE_VARIANT = "note-v1"
NOTE_FIELDS = {
    "id",
    "owner",
    "name",
    "department",
    "active",
    "kind",
    "title",
    "body",
    "tags",
    "url",
    "created_at",
    "revision",
    "variant",
}
WORK_FIELDS = {"url", "views", "external_views", "external_at", "sources"}


def rows(source, cutoff, iid=None):
    """Yield the same snapshot for discovery and for the pre-send revision check."""
    sql = """
        SELECT i.id,i.user_id AS owner,u.name,u.department,u.active,i.kind,
               i.title,i.body,i.tags,i.url,i.created_at,i.file_key AS key,
               i.filename,i.consent,i.size,i.width,i.height,i.duration,i.mime,
               i.views,i.external_views,i.external_at
        FROM items i JOIN users u ON u.id=i.user_id
        WHERE i.id>? AND u.role IN ('admin','employee') AND u.username NOT LIKE 'cn:%'
          AND i.kind IN ('idea','douyin','work')
          AND (CASE WHEN json_valid(i.media_info)
                    THEN json_extract(i.media_info,'$.sync_preview_source') END) IS NULL
    """
    args = (cutoff,)
    if iid is not None:
        sql += " AND i.id=?"
        args += (iid,)
    for row in source.execute(sql + " ORDER BY i.id", args):
        if row["kind"] == "work":
            obj = dict(row)
            obj["sources"] = [
                dict(link)
                for link in source.execute(
                    "SELECT source_id AS id,usage FROM sources WHERE work_id=? ORDER BY rowid",
                    (row["id"],),
                )
            ]
        else:
            obj = {k: row[k] for k in row.keys() if k in NOTE_FIELDS}
            # jobs.file_key must be unique, but notes have no media or transfer path.
            obj["key"] = f"note:{row['id']}"
        yield obj


def send_note(client, meta, revision):
    obj = {k: v for k, v in meta.items() if k in NOTE_FIELDS}
    obj.update(variant=NOTE_VARIANT, revision=revision, active=bool(meta["active"]))
    reply = client.post("/note", obj)
    target = reply.get("item_id")
    if reply.get("done") is not True or not (
        (type(target) is int and 0 < target < 2**63)
        or (target is None and not obj["active"])
    ):
        raise ValueError("Missing note confirmation")
    return target


def _text(value, limit):
    return (
        isinstance(value, str)
        and len(value) <= limit
        and not re.search(r"[\x00\ud800-\udfff]", value)
    )


def _date(value):
    if not _text(value, 48):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _url(value, douyin=False):
    from .common import Problem
    from .items import parse_url

    try:
        return _text(value, 2048) and parse_url(value, douyin) == value
    except Problem:
        return False


def validate_work(obj):
    from .items import USAGES
    from .sync_receive import check, number

    check(_url(obj["url"]))
    check(type(obj["views"]) is int and 0 <= obj["views"] < 2**63)
    count = obj["external_views"]
    if count is None:
        check(obj["external_at"] is None)
    else:
        check(type(count) is int and 0 <= count <= 10**14 and _date(obj["external_at"]))
    sources = obj["sources"]
    check(isinstance(sources, list) and 1 <= len(sources) <= 200)
    allowed = set().union(*USAGES.values())
    seen = set()
    for link in sources:
        check(isinstance(link, dict) and set(link) == {"id", "usage"})
        sid, usage = link["id"], link["usage"]
        check(number(sid) and sid != obj["id"])
        check(isinstance(usage, str) and usage in allowed and (sid, usage) not in seen)
        seen.add((sid, usage))


def update_work(db, obj, iid):
    """Update the whole graph inside the caller's offer or publication transaction."""
    from .items import USAGES
    from .sync_receive import check

    links = []
    for link in obj["sources"]:
        # Never fall back to a local numeric ID: a different item can have that ID.
        row = db.execute(
            """SELECT i.id,i.kind FROM sync_imports m JOIN items i ON i.id=m.item_id
               WHERE m.source_id=? AND json_extract(i.media_info,'$.sync_preview_source')=m.source_id""",
            (link["id"],),
        ).fetchone()
        check(row is not None, 409)  # A dependency may still be in the retry queue.
        check(link["usage"] in USAGES.get(row["kind"], ()))
        links.append((iid, row["id"], link["usage"]))
    result = db.execute(
        """UPDATE items SET url=?,external_views=?,external_at=?,views=?
           WHERE id=? AND kind='work' AND file_key=?""",
        (
            obj["url"],
            obj["external_views"],
            obj["external_at"],
            obj["views"],
            iid,
            obj["key"],
        ),
    )
    check(result.rowcount == 1, 409)
    existing = db.execute(
        "SELECT work_id,source_id,usage FROM sources WHERE work_id=? ORDER BY rowid",
        (iid,),
    )
    if links != [tuple(row) for row in existing]:
        db.execute("DELETE FROM sources WHERE work_id=?", (iid,))
        db.executemany(
            "INSERT INTO sources(work_id,source_id,usage) VALUES(?,?,?)", links
        )


def _validate_note(obj):
    from .sync_receive import check, number, validate_owner

    check(
        isinstance(obj, dict)
        and set(obj) == NOTE_FIELDS
        and obj["variant"] == NOTE_VARIANT
    )
    validate_owner(obj)
    check(number(obj["id"]) and _date(obj["created_at"]))
    for field, limit in (("title", 120), ("body", 5000), ("tags", 300)):
        check(_text(obj[field], limit))
    check(obj["title"].strip())
    check(
        (obj["kind"] == "idea" and obj["body"].strip() and obj["url"] == "")
        or (obj["kind"] == "douyin" and _url(obj["url"], True))
    )


def _store_note(db, obj):
    from .sync_receive import check, ensure_user, sync_owner

    key = f"note:{obj['id']}"
    prior = db.execute(
        "SELECT * FROM sync_imports WHERE source_id=?", (obj["id"],)
    ).fetchone()
    iid = None
    if prior:
        check(prior["file_key"] == key and prior["owner"] == obj["owner"], 409)
        previous = json.loads(prior["metadata"])
        check(
            all(previous[k] == obj[k] for k in ("kind", "created_at", "variant")), 409
        )
        iid = prior["item_id"]
        if prior["revision"] >= obj["revision"]:
            return iid
    owner = sync_owner(db, obj)
    fields = (obj["title"], obj["body"], obj["tags"], obj["url"])
    if iid is not None:
        uid = ensure_user(db, owner)
        updated = db.execute(
            """UPDATE items SET title=?,body=?,tags=?,url=?
               WHERE id=? AND user_id=? AND kind=? AND file_key IS NULL
               AND json_extract(media_info,'$.sync_preview_source')=?""",
            (*fields, iid, uid, obj["kind"], obj["id"]),
        )
        check(updated.rowcount == 1, 409)
    elif owner["active"]:
        uid = ensure_user(db, owner)
        taken = db.execute("SELECT 1 FROM items WHERE id=?", (obj["id"],)).fetchone()
        iid = db.execute(
            """INSERT INTO items(id,user_id,kind,title,body,tags,url,media_info,created_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (
                None if taken else obj["id"],
                uid,
                obj["kind"],
                *fields,
                json.dumps({"sync_preview_source": obj["id"]}),
                obj["created_at"],
            ),
        ).lastrowid
    db.execute(
        """INSERT INTO sync_imports(source_id,file_key,owner,revision,metadata,item_id)
           VALUES(?,?,?,?,?,?) ON CONFLICT(source_id) DO UPDATE SET
           revision=excluded.revision,metadata=excluded.metadata,item_id=excluded.item_id""",
        (
            obj["id"],
            key,
            obj["owner"],
            obj["revision"],
            json.dumps(obj, ensure_ascii=False),
            iid,
        ),
    )
    return iid


def register(app, root, lock):
    from flask import request

    from .db import connect

    @app.post("/fy-sync/v1/note")
    def note():
        obj = request.get_json(silent=True)
        _validate_note(obj)
        with lock, closing(connect(root)) as db:
            db.execute("BEGIN IMMEDIATE")
            with db:
                iid = _store_note(db, obj)
        return {"done": True, "item_id": iid}
