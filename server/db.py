import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, g


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(root):
    db = sqlite3.connect(Path(root) / "fy.sqlite3", timeout=12, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=NORMAL")
    return db


def init_db(root):
    root = Path(root)
    for subdir in ("media", "uploads"):
        (root / subdir).mkdir(mode=0o700, exist_ok=True, parents=True)
    db = connect(root)
    try:
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            db.executescript(Path(__file__).with_name("schema.sql").read_text())
        # Reporting does not advance the media and storage migration version.
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='forecast_history'"
        ).fetchone():
            db.executescript(Path(__file__).with_name("insights.sql").read_text())
        if db.execute("PRAGMA user_version").fetchone()[0] == 1:
            db.executescript(Path(__file__).with_name("index_media.sql").read_text())
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version in (2, 3):
            # Early direct-upload builds also used v3, without the mounted archive queue.
            if version == 2 or not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='media_archive'"
            ).fetchone():
                db.executescript(Path(__file__).with_name("archive.sql").read_text())
            db.executescript(Path(__file__).with_name("oss_schema.sql").read_text())
    finally:
        db.close()


def conn():
    if "db" not in g:
        g.db = connect(current_app.config["DATA"])
    return g.db


def close_db(_=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def one(sql, args=()):
    return conn().execute(sql, args).fetchone()


def query(sql, args=()):
    return conn().execute(sql, args).fetchall()


def run(sql, args=()):
    return conn().execute(sql, args)


@contextmanager
def transaction():
    db = conn()
    db.execute("BEGIN IMMEDIATE")
    with db:
        yield db


def audit(action, target):
    run(
        "INSERT INTO events(user_id,token_id,action,target,created_at) VALUES(?,?,?,?,?)",
        (g.user["id"] if g.get("user") else None, g.get("token_id"), action, str(target), now()),
    )
