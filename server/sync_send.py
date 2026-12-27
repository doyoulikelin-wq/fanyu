"""Publish source profiles and media previews without writing to the source database."""

import argparse
import fcntl
import hashlib
import http.client
import json
import logging
import os
import re
import shutil
import sqlite3
import ssl
import time
from contextlib import closing, contextmanager
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.parse import urlsplit

VARIANT = "preview-v1"
CHUNK = 4 * 1024**2
PREFIX = "/fy-sync/v1"
LOG = logging.getLogger("fy.sync")
QUEUES = {"owners": "owner_jobs", "withdraw": "withdraw_jobs", "items": "jobs"}
CHECK_BATCH = 48
OWNER_QUERY = """
SELECT u.id AS owner,u.name,u.department,u.active
FROM users u WHERE u.role IN ('employee','admin') AND u.username NOT LIKE 'cn:%'
"""
QUERY = """
SELECT i.id,i.file_key AS key,i.user_id AS owner,u.name,u.department,u.active,
       i.kind,i.title,i.body,i.tags,i.filename,i.consent,i.created_at,i.size,
       i.width,i.height,i.duration,i.mime
FROM items i JOIN users u ON u.id=i.user_id
WHERE i.id>? AND u.role IN ('employee','admin')
      AND u.username NOT LIKE 'cn:%'
      AND i.kind IN ('video','voice','audio','image')
      AND i.file_key IS NOT NULL
      AND (CASE WHEN json_valid(i.media_info)
                THEN json_extract(i.media_info,'$.sync_preview_source') END) IS NULL
"""
# This file lives outside fy.sqlite3, so upgrades and application write transactions
# are independent of delivery. Jobs contain no passwords, tokens or form contents.
SCHEMA = """
CREATE TABLE config (id INTEGER PRIMARY KEY CHECK(id=1), cutoff INTEGER NOT NULL,
                     revision INTEGER NOT NULL) STRICT;
CREATE TABLE jobs (
    id INTEGER PRIMARY KEY, file_key TEXT NOT NULL UNIQUE, fingerprint TEXT NOT NULL,
    revision INTEGER NOT NULL, sha256 TEXT, delivered INTEGER NOT NULL DEFAULT 0,
    target INTEGER, attempts INTEGER NOT NULL DEFAULT 0,
    retry_at INTEGER NOT NULL DEFAULT 0, error TEXT
) STRICT;
"""


class RemoteError(Exception):
    def __init__(self, status):
        self.status = status


class Client:
    def __init__(self):
        url = urlsplit(os.environ["FY_SYNC_ORIGIN"])
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
            or url.path not in ("", "/")
        ):
            raise ValueError("FY_SYNC_ORIGIN must be an HTTPS origin")
        self.host, self.port = url.hostname, url.port or 443
        self.token = Path(os.environ["FY_SYNC_TOKEN_FILE"]).read_text("ascii").strip()
        if not re.fullmatch("[0-9a-f]{64}", self.token):
            raise ValueError("Invalid sync token")
        self.ctx = ssl.create_default_context()
        self.conn = None

    def call(self, method, path, body=None):
        mime = "application/octet-stream"
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
            mime = "application/json"
        if self.conn is None:
            self.conn = http.client.HTTPSConnection(
                self.host, self.port, timeout=120, context=self.ctx
            )
        try:
            self.conn.request(
                method,
                PREFIX + path,
                body,
                {
                    "Authorization": "Bearer " + self.token,
                    "Content-Type": mime,
                },
            )
            response = self.conn.getresponse()
            if response.status != 200:
                raise RemoteError(response.status)
            result = json.loads(response.read(4097))
            if not isinstance(result, dict):
                raise ValueError("Invalid response")
            return result
        except Exception:
            self.conn.close()
            self.conn = None
            raise

    def post(self, path, body):
        return self.call("POST", path, body)


def site(root):
    db = sqlite3.connect(
        (root / "fy.sqlite3").as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
        isolation_level=None,
    )
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    if db.execute("PRAGMA user_version").fetchone()[0] not in (3, 4):
        db.close()
        raise RuntimeError("Unsupported FY database")
    return db


def initialize(root):
    """Explicit one-time cutover. Never infer a new boundary on a worker restart."""
    root = Path(root).resolve(strict=True)
    folder = root / "sync-outgoing"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.is_symlink():
        raise ValueError("Invalid state directory")
    path = folder / "state.sqlite3"
    with closing(site(root)) as source:
        source.execute(QUERY + " LIMIT 0", (0,))
        cutoff = source.execute(
            "SELECT max(ifnull((SELECT seq FROM sqlite_sequence WHERE name='items'),0),"
            "ifnull(max(id),0)) FROM items"
        ).fetchone()[0]
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as state:
        state.executescript(SCHEMA)
        with state:
            state.execute("INSERT INTO config VALUES(1,?,0)", (cutoff,))
    return cutoff


class Worker:
    def __init__(self, root, client):
        self.root = Path(root).resolve(strict=True)
        self.client = client
        path = self.root / "sync-outgoing" / "state.sqlite3"
        self.guard = path.with_suffix(".lock").open("a")
        fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
        self.db.row_factory = sqlite3.Row
        self.cutoff = self.db.execute(
            "SELECT cutoff FROM config WHERE id=1"
        ).fetchone()[0]
        self.spool = path.parent / "previews"
        self.spool.mkdir(mode=0o700, exist_ok=True)
        if self.spool.is_symlink():
            raise ValueError("Invalid cache directory")
        self.db.execute("""CREATE TABLE IF NOT EXISTS previews(
            file_key TEXT PRIMARY KEY REFERENCES jobs(file_key),
            original_sha256 TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL
        ) STRICT""")
        self.business = os.environ.get("FY_SYNC_BUSINESS") == "1"
        self.db.execute("""CREATE TABLE IF NOT EXISTS sender_options(
            id INTEGER PRIMARY KEY CHECK(id=1), history_floor INTEGER NOT NULL,
            last_success INTEGER NOT NULL DEFAULT 0
        ) STRICT""")
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO sender_options(id,history_floor) VALUES(1,?)",
                (self.cutoff,),
            )
            # Never rewrite the initial cutoff. Once imported, history needs later edits too.
            if self.business and os.environ.get("FY_SYNC_BACKFILL") == "1":
                self.db.execute("UPDATE sender_options SET history_floor=0 WHERE id=1")
        self.history_floor = self.db.execute(
            "SELECT history_floor FROM sender_options WHERE id=1"
        ).fetchone()[0]
        # Queued work and text items must stay paused if the expanded mode is turned off.
        self.business_column = any(
            r["name"] == "business" for r in self.db.execute("PRAGMA table_info(jobs)")
        )
        if self.business:
            if not self.business_column:
                self.db.execute(
                    "ALTER TABLE jobs ADD COLUMN business INTEGER NOT NULL DEFAULT 0"
                )
                self.business_column = True
            # Upgrade in place. Profiles have no media cutoff, even on an existing site.
            self.db.execute("""CREATE TABLE IF NOT EXISTS owner_jobs(
                id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL, revision INTEGER NOT NULL,
                delivered INTEGER NOT NULL DEFAULT 0, target INTEGER,
                attempts INTEGER NOT NULL DEFAULT 0, retry_at INTEGER NOT NULL DEFAULT 0,
                error TEXT
            ) STRICT""")
        self.source = site(self.root)
        self.oss = self.source.execute(
            "SELECT 1 FROM sqlite_master WHERE name='oss_media' AND type='table'"
        ).fetchone()
        self.last_version = None
        self.offer_ack = None
        self.report_after = 0
        self.report_busy = False
        self.report_retry = 0
        if self.business:
            from . import sync_visibility

            sync_visibility.install(self.db)
            self.db.execute("""CREATE TABLE IF NOT EXISTS sync_checks(
                id INTEGER PRIMARY KEY CHECK(id=1), retry_request TEXT NOT NULL DEFAULT '',
                checked_at INTEGER NOT NULL DEFAULT 0
            ) STRICT""")
            with self.db:
                self.db.execute("INSERT OR IGNORE INTO sync_checks(id) VALUES(1)")
            checked = self.db.execute("SELECT checked_at FROM sync_checks").fetchone()[
                0
            ]
            self.check_after = checked + 86400 if checked else 0
            self.check_cursors = {}
        self.visibility_installed = self.business or bool(
            self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='withdraw_jobs'"
            ).fetchone()
        )

    def close(self):
        self.db.close()
        self.source.close()
        self.guard.close()

    @staticmethod
    def fingerprint(meta):
        return hashlib.sha256(json.dumps(meta, sort_keys=True).encode()).hexdigest()

    def scan_owners(self):
        for row in self.source.execute(OWNER_QUERY + " ORDER BY u.id"):
            fingerprint = self.fingerprint(dict(row))
            old = self.db.execute(
                "SELECT fingerprint FROM owner_jobs WHERE id=?", (row["owner"],)
            ).fetchone()
            if old and old["fingerprint"] == fingerprint:
                continue
            self.db.execute("UPDATE config SET revision=revision+1")
            self.db.execute(
                """INSERT INTO owner_jobs(id,fingerprint,revision)
                   VALUES(?,?,(SELECT revision FROM config))
                   ON CONFLICT(id) DO UPDATE SET fingerprint=excluded.fingerprint,
                   revision=excluded.revision,delivered=0,attempts=0,retry_at=0,error=NULL""",
                (row["owner"], fingerprint),
            )

    def rows(self, item_id=None):
        if item_id is None:
            yield from self.source.execute(
                QUERY + " ORDER BY i.id", (self.history_floor,)
            )
        else:
            yield from self.source.execute(
                QUERY + " AND i.id=?", (self.history_floor, item_id)
            )
        if self.business:
            from . import sync_business

            yield from sync_business.rows(self.source, self.history_floor, item_id)

    def scan(self):
        version = self.source.execute("PRAGMA data_version").fetchone()[0]
        if version == self.last_version:
            return
        # Profiles and offers share a source snapshot and one monotonic revision clock.
        with self.source, self.db:
            self.source.execute("BEGIN")
            if self.business:
                self.scan_owners()
            for row in self.rows():
                fingerprint = self.fingerprint(dict(row))
                old = self.db.execute(
                    "SELECT file_key,fingerprint FROM jobs WHERE id=?", (row["id"],)
                ).fetchone()
                if old and old["file_key"] != row["key"]:
                    LOG.error("Source identity changed for item %d", row["id"])
                    continue
                if old and old["fingerprint"] == fingerprint:
                    continue
                self.db.execute("UPDATE config SET revision=revision+1")
                self.db.execute(
                    """INSERT INTO jobs(id,file_key,fingerprint,revision)
                       VALUES(?,?,?,(SELECT revision FROM config))
                       ON CONFLICT(id) DO UPDATE SET fingerprint=excluded.fingerprint,
                       revision=excluded.revision,delivered=0,attempts=0,retry_at=0,error=NULL""",
                    (row["id"], row["key"], fingerprint),
                )
                if row["kind"] in ("idea", "douyin", "work"):
                    self.db.execute(
                        "UPDATE jobs SET business=1 WHERE id=?", (row["id"],)
                    )
        self.last_version = version

    def metadata(self, job):
        row = next(self.rows(job["id"]), None)
        if not row or self.fingerprint(dict(row)) != job["fingerprint"]:
            raise RuntimeError("Source changed")
        return dict(row)

    @contextmanager
    def original(self, meta):
        key = meta["key"]
        location = (
            self.oss
            and self.source.execute(
                "SELECT location FROM oss_media WHERE file_key=?", (key,)
            ).fetchone()
        )
        if location:
            from .storage import object_key, storage

            with TemporaryDirectory(dir=self.spool) as work:
                src = Path(work) / key
                storage(location["location"]).download(object_key(key), src)
                yield src
        else:
            src = self.root / "media" / key
            if src.is_symlink():
                mount = os.environ.get("FY_OSS_DIR")
                if not mount or src.readlink() != Path(mount) / "originals" / key:
                    raise ValueError("Unexpected archive link")
                src = Path(mount) / "originals" / key
            yield src

    @staticmethod
    def checksum(path):
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    def prepare(self, meta, output):
        from .sync_preview import build_preview

        with self.original(meta) as src:
            if (
                src.is_symlink()
                or not src.is_file()
                or src.stat().st_size != meta["size"]
            ):
                raise ValueError("Invalid original")
            original_hash = self.checksum(src)
            if shutil.disk_usage(self.spool).free < 1024**3:
                raise OSError("Insufficient preview space")
            with TemporaryDirectory(dir=self.spool) as scratch:
                rendered = Path(scratch) / "rendered"
                kind = "video" if meta["kind"] == "work" else meta["kind"]
                build_preview(src, kind, rendered)
                size = rendered.stat().st_size
                digest = self.checksum(rendered)
                if digest == original_hash or not 0 < size <= 2 * 1024**3:
                    raise ValueError("Unsafe preview")
                rendered.replace(output)
        return original_hash, digest, size

    def deliver(self, job):
        meta = self.metadata(job)
        key, rev = meta["key"], job["revision"]
        if meta["kind"] in ("idea", "douyin"):
            from . import sync_business

            return sync_business.send_note(self.client, meta, rev)
        if not re.fullmatch("[0-9a-f]{40}", key):
            raise ValueError("Invalid media key")
        preview = self.spool / (key + ".preview")
        saved = self.db.execute(
            "SELECT original_sha256,sha256,size FROM previews WHERE file_key=?", (key,)
        ).fetchone()
        if not saved:
            if not meta["active"]:
                return None
            saved = self.prepare(meta, preview)
            with self.db:
                self.db.execute(
                    "INSERT INTO previews(file_key,original_sha256,sha256,size) VALUES(?,?,?,?)",
                    (key, *saved),
                )
            self.metadata(job)
        original_digest, digest, size = saved
        if self.offer_ack and self.offer_ack[:2] == (key, rev):
            offset = self.offer_ack[2]
        else:
            meta.update(
                variant=VARIANT,
                original_size=meta["size"],
                original_sha256=original_digest,
                size=size,
                active=bool(meta["active"]),
                revision=rev,
                sha256=digest,
            )
            result = self.client.post("/offer", meta)
            if result.get("done") is True:
                if not meta["active"] and "item_id" not in result:
                    return None
                return self.confirm(result)
            offset = result["offset"]
            if not meta["active"] or type(offset) is not int or not 0 <= offset <= size:
                raise ValueError("Invalid offset")
            if offset < size and (
                not preview.is_file() or self.checksum(preview) != digest
            ):
                # Cache loss must never turn into a request to upload the original.
                if self.prepare(self.metadata(job), preview) != tuple(saved):
                    raise ValueError("Preview changed, refusing resume")
        if offset < size:
            with os.fdopen(
                os.open(preview, os.O_RDONLY | os.O_NOFOLLOW), "rb"
            ) as stream:
                if os.fstat(stream.fileno()).st_size != size:
                    raise ValueError("Invalid cached preview")
                stream.seek(offset)
                block = stream.read(min(CHUNK, size - offset))
            if not block:
                raise ValueError("Short preview read")
            response = self.client.post(f"/part/{key}/{offset}", block)
            offset += len(block)
            if response.get("offset") != offset:
                raise ValueError("Chunk not acknowledged")
            if offset < size:
                self.offer_ack = (key, rev, offset)
                return False
        self.metadata(job)
        return self.confirm(self.client.post("/commit/" + key, {"revision": rev}))

    @staticmethod
    def confirm(response):
        if response.get("done") is not True or type(response.get("item_id")) is not int:
            raise ValueError("Missing confirmation")
        return response["item_id"]

    def defer(self, table, job, stamp, exc):
        if table not in QUEUES.values():
            raise ValueError("Unknown delivery queue")
        delay = min(300, 5 * 2 ** min(6, job["attempts"]))
        reason = (
            f"HTTP {exc.status}" if isinstance(exc, RemoteError) else type(exc).__name__
        )
        LOG.warning("%s %d deferred %ds (%s)", table, job["id"], delay, reason)
        with self.db:
            self.db.execute(
                f"UPDATE {table} SET attempts=attempts+1,retry_at=?,error=? WHERE id=?",
                (stamp + delay, reason, job["id"]),
            )

    def acknowledge(self, stamp):
        self.db.execute("UPDATE sender_options SET last_success=? WHERE id=1", (stamp,))

    def status(self):
        """Only counts, timestamps and exception classes, never job or profile data."""
        state = dict(
            self.db.execute(
                """SELECT c.cutoff,c.revision,o.history_floor,o.last_success
               FROM config c JOIN sender_options o ON o.id=c.id WHERE c.id=1"""
            ).fetchone()
        )
        errors = {}
        for group, table in QUEUES.items():
            counts = dict(total=0, delivered=0, pending=0, retrying=0)
            state[group] = counts
            if not self.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                continue
            for delivered, error, n in self.db.execute(
                f"SELECT delivered,error,count(*) FROM {table} GROUP BY delivered,error"
            ):
                counts["total"] += n
                counts["delivered" if delivered else "pending"] += n
                if not delivered and error:
                    counts["retrying"] += n
                    if not re.fullmatch(
                        r"HTTP [1-5][0-9]{2}|[A-Za-z]{1,48}(?:Error|Exception)|RemoteDisconnected",
                        error,
                    ):
                        error = "Other"
                    errors[error] = errors.get(error, 0) + n
        state["errors"] = errors
        return state

    def report_status(self, busy, now=None):
        if not self.business:
            return
        stamp = time.monotonic() if now is None else now
        drained = self.report_busy and not busy
        self.report_busy = busy
        if stamp < self.report_retry or (stamp < self.report_after and not drained):
            return
        self.report_after = stamp + 60
        try:
            reply = self.client.post("/status", self.status())
            if reply.get("ok") is not True:
                raise ValueError("Status not acknowledged")
            marker = reply.get("retry_request")
            if marker is not None:
                self.retry_failed(marker)
        except Exception as exc:
            self.report_retry = stamp + 60
            LOG.warning("Queue status deferred (%s)", type(exc).__name__)

    def retry_failed(self, marker):
        if not isinstance(marker, str) or not re.fullmatch("[0-9a-f]{32}", marker):
            raise ValueError("Invalid retry request")
        # Record the marker in the same transaction. A restart must not repeat it.
        with self.db:
            accepted = self.db.execute(
                "UPDATE sync_checks SET retry_request=? WHERE id=1 AND retry_request<>?",
                (marker, marker),
            ).rowcount
            if accepted:
                for table in QUEUES.values():
                    self.db.execute(
                        f"""UPDATE {table} SET retry_at=0
                            WHERE delivered=0 AND attempts>0 AND error IS NOT NULL"""
                    )

    def reconcile(self, now=None):
        """Audit one page per pass so bulk checks never block delivery for a full day."""
        stamp = int(time.time() if now is None else now)
        if not self.business or stamp < self.check_after:
            return
        try:
            page = {}
            for group, table in QUEUES.items():
                floor = 0 if group == "owners" else self.history_floor
                after = self.check_cursors.get(group, floor)
                # An inactive first submission can be acknowledged without an import.
                matched = "" if group == "withdraw" else "AND target IS NOT NULL"
                page[group] = [
                    [row["id"], row["revision"]]
                    for row in self.db.execute(
                        f"""SELECT id,revision FROM {table} WHERE delivered=1
                            AND id>? {matched} ORDER BY id LIMIT ?""",
                        (after, CHECK_BATCH),
                    )
                ]
            missing = (
                self.client.post("/reconcile", page) if any(page.values()) else page
            )
            if not isinstance(missing, dict) or set(missing) != set(QUEUES):
                raise ValueError("Invalid reconciliation")
            complete = all(len(batch) < CHECK_BATCH for batch in page.values())
            with self.db:
                for group, table in QUEUES.items():
                    revisions = dict(page[group])
                    ids = missing[group]
                    if not isinstance(ids, list) or not all(
                        type(i) is int and i in revisions for i in ids
                    ):
                        raise ValueError("Unrequested reconciliation entry")
                    self.db.executemany(
                        f"""UPDATE {table} SET delivered=0,retry_at=0
                            WHERE delivered=1 AND id=? AND revision=?""",
                        ((i, revisions[i]) for i in ids),
                    )
                if complete:
                    self.db.execute(
                        "UPDATE sync_checks SET checked_at=? WHERE id=1", (stamp,)
                    )
            if complete:
                self.check_cursors.clear()
            else:
                for group, batch in page.items():
                    if batch:
                        self.check_cursors[group] = batch[-1][0]
            self.check_after = stamp + (86400 if complete else 1)
        except Exception as exc:
            self.check_after = stamp + 300
            LOG.warning("Reconciliation deferred (%s)", type(exc).__name__)

    def tick_owner(self, stamp):
        job = self.db.execute(
            """SELECT * FROM owner_jobs WHERE delivered=0 AND retry_at<=?
               ORDER BY revision LIMIT 1""",
            (stamp,),
        ).fetchone()
        if not job:
            return False
        try:
            row = self.source.execute(
                OWNER_QUERY + " AND u.id=?", (job["id"],)
            ).fetchone()
            if not row or self.fingerprint(dict(row)) != job["fingerprint"]:
                raise RuntimeError("Profile changed")
            body = dict(row)
            body.update(active=bool(row["active"]), revision=job["revision"])
            reply = self.client.post("/owner", body)
            target = reply.get("user_id")
            if (
                reply.get("done") is not True
                or type(target) is not int
                or not 0 < target < 2**63
            ):
                raise ValueError("Missing profile confirmation")
        except Exception as exc:
            self.defer("owner_jobs", job, stamp, exc)
        else:
            with self.db:
                self.db.execute(
                    """UPDATE owner_jobs SET delivered=1,target=?,error=NULL,
                       attempts=0,retry_at=0 WHERE id=?""",
                    (target, job["id"]),
                )
                self.acknowledge(stamp)
        return True

    def tick(self, now=None):
        stamp = int(time.time() if now is None else now)
        self.scan()
        if self.business:
            from . import sync_visibility

            if sync_visibility.tick(self, stamp):
                return True
        # Never starve preview transfers behind the profile backlog, or vice versa.
        progress = self.business and self.tick_owner(stamp)
        paused = self.business_column and not self.business
        scope = "AND business=0" if paused else ""
        if self.visibility_installed:
            # If the withdrawal request timed out, wait for its confirmation before
            # publishing this item. Other transfers can still make progress.
            scope += """ AND NOT EXISTS(
                SELECT 1 FROM withdraw_jobs w
                WHERE w.id=jobs.id AND w.withdrawn=1 AND w.delivered=0)"""
        job = self.db.execute(
            f"""SELECT * FROM jobs WHERE delivered=0 AND retry_at<=? {scope}
               ORDER BY target IS NULL,revision LIMIT 1""",
            (stamp,),
        ).fetchone()
        if not job:
            return progress
        try:
            target = self.deliver(job)
        except Exception as exc:
            self.offer_ack = None
            self.defer("jobs", job, stamp, exc)
        else:
            if target is not False:
                self.offer_ack = None
                with self.db:
                    self.db.execute(
                        "UPDATE jobs SET delivered=1,target=?,error=NULL,attempts=0,retry_at=0 WHERE id=?",
                        (target, job["id"]),
                    )
                    if target is not None:
                        self.acknowledge(stamp)
                if re.fullmatch("[0-9a-f]{40}", job["file_key"]):
                    (self.spool / (job["file_key"] + ".preview")).unlink(
                        missing_ok=True
                    )
                LOG.info("Source %d acknowledged, target %s", job["id"], target)
        return True


def main():
    parser = argparse.ArgumentParser(
        description="FY one-way profile and media delivery"
    )
    parser.add_argument("action", choices=("init", "run", "status", "check"))
    action = parser.parse_args().action
    root = Path(os.environ["FY_DATA"]).resolve(strict=True)
    if action == "status":
        path = root / "sync-outgoing" / "state.sqlite3"
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            print(dict(db.execute("SELECT cutoff,revision FROM config").fetchone()))
            for r in db.execute(
                "SELECT delivered,error,count(*) AS jobs FROM jobs GROUP BY delivered,error"
            ):
                print(dict(r))
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_jobs'"
            ).fetchone():
                for r in db.execute(
                    "SELECT delivered,error,count(*) AS owner_jobs FROM owner_jobs GROUP BY delivered,error"
                ):
                    print(dict(r))
        return
    logging.basicConfig(level=logging.INFO)
    if action in ("check", "init"):
        if Client().call("GET", "/health") != {"ok": True, "variant": VARIANT}:
            raise SystemExit("Receiver not healthy")
        if action == "init":
            print("Start after ID", initialize(root))
        else:
            print("Receiver ready")
        return
    client = Client()
    if client.call("GET", "/health") != {"ok": True, "variant": VARIANT}:
        raise SystemExit("Preview receiver not ready")
    with closing(Worker(root, client)) as worker:
        while True:
            busy = worker.tick()
            worker.report_status(busy)
            worker.reconcile()
            if not busy:
                time.sleep(4)


if __name__ == "__main__":
    main()
