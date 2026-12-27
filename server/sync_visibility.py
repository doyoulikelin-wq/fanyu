"""Reversible withdrawal, ordered independently from binary transfers."""

from contextlib import closing

from flask import request

from .db import connect

SCHEMA = """
CREATE TABLE IF NOT EXISTS fy_visibility (
    item_id INTEGER PRIMARY KEY REFERENCES items(id), withdrawn INTEGER NOT NULL,
    revision INTEGER NOT NULL
) STRICT;
"""


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS withdraw_jobs (
        id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, withdrawn INTEGER NOT NULL,
        delivered INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
        retry_at INTEGER NOT NULL DEFAULT 0, error TEXT
    ) STRICT""")


def tick(worker, stamp):
    db = worker.db
    if not worker.source.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fy_visibility'"
    ).fetchone():
        return False
    version = worker.source.execute("PRAGMA data_version").fetchone()[0]
    if version != getattr(worker, "visibility_version", None):
        with db:
            db.executemany(
                """INSERT INTO withdraw_jobs(id,revision,withdrawn) VALUES(?,?,?)
                   ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,
                   withdrawn=excluded.withdrawn,delivered=0,retry_at=0,attempts=0,error=NULL
                   WHERE withdraw_jobs.revision < excluded.revision""",
                worker.source.execute(
                    """SELECT v.item_id,v.revision,v.withdrawn FROM fy_visibility v
                       JOIN items i ON i.id=v.item_id JOIN users u ON u.id=i.user_id
                       WHERE v.item_id>? AND u.username NOT LIKE 'cn:%'
                       AND (CASE WHEN json_valid(i.media_info)
                                 THEN json_extract(i.media_info,'$.sync_preview_source') END) IS NULL""",
                    (worker.history_floor,),
                ),
            )
        worker.visibility_version = version
    job = db.execute(
        "SELECT * FROM withdraw_jobs WHERE delivered=0 AND retry_at<=? ORDER BY retry_at,id LIMIT 1",
        (stamp,),
    ).fetchone()
    if job is None:
        return False
    try:
        result = worker.client.post(
            "/visibility",
            {
                "id": job["id"],
                "revision": job["revision"],
                "withdrawn": bool(job["withdrawn"]),
            },
        )
        if result.get("done") is not True:
            raise ValueError("Missing visibility confirmation")
    except Exception as exc:
        worker.defer("withdraw_jobs", job, stamp, exc)
    else:
        with db:
            db.execute(
                "UPDATE withdraw_jobs SET delivered=1,error=NULL,attempts=0,retry_at=0 WHERE id=?",
                (job["id"],),
            )
            worker.acknowledge(stamp)
    return True


def register(app, root, lock):
    from .sync_receive import check, number

    # A withdrawal can arrive before the item. Never match against a local numeric ID.
    with closing(connect(root)) as db:
        db.executescript(
            SCHEMA
            + """
        CREATE TABLE IF NOT EXISTS sync_visibility (
            source_id INTEGER PRIMARY KEY, withdrawn INTEGER NOT NULL, revision INTEGER NOT NULL
        ) STRICT;
        """
        )
        for event in ("INSERT", "UPDATE"):
            db.executescript(f"""
            CREATE TRIGGER IF NOT EXISTS apply_visibility_{event} AFTER {event} ON sync_imports
            WHEN NEW.item_id IS NOT NULL BEGIN
                INSERT INTO fy_visibility(item_id,withdrawn,revision)
                SELECT NEW.item_id,withdrawn,revision FROM sync_visibility WHERE source_id=NEW.source_id
                ON CONFLICT(item_id) DO UPDATE SET withdrawn=excluded.withdrawn,revision=excluded.revision
                WHERE fy_visibility.revision<excluded.revision;
            END;
            """)

    @app.post("/fy-sync/v1/visibility")
    def visibility():
        obj = request.get_json(silent=True)
        check(type(obj) is dict and set(obj) == {"id", "revision", "withdrawn"})
        check(
            number(obj["id"])
            and number(obj["revision"])
            and type(obj["withdrawn"]) is bool
        )
        with lock, closing(connect(root)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                """INSERT INTO sync_visibility VALUES(?,?,?)
                   ON CONFLICT(source_id) DO UPDATE SET withdrawn=excluded.withdrawn,
                   revision=excluded.revision WHERE sync_visibility.revision<excluded.revision""",
                (obj["id"], int(obj["withdrawn"]), obj["revision"]),
            )
            db.execute(
                """INSERT INTO fy_visibility(item_id,withdrawn,revision)
                SELECT s.item_id,v.withdrawn,v.revision FROM sync_imports s
                JOIN sync_visibility v ON v.source_id=s.source_id
                WHERE s.source_id=? AND s.item_id IS NOT NULL
                ON CONFLICT(item_id) DO UPDATE SET withdrawn=excluded.withdrawn,revision=excluded.revision
                WHERE fy_visibility.revision<excluded.revision""",
                (obj["id"],),
            )
        return {"done": True}
