import fcntl
import json
import logging
import os
import time
from pathlib import Path

from .db import connect, init_db
from .media import make_preview
from .oss_storage import StorageConflict, StorageError, UploadNotFound
from .storage import object_key, storage, workspace


def publish_preview(client, key, path, mime):
    if not path.exists():
        return 0
    target = object_key(key, path.suffix)
    try:
        client.upload(target, path, mime)
    except StorageConflict:
        # The previous process may have uploaded the output before recording its size.
        with client.open_stream(target) as remote, path.open("rb") as local:
            while chunk := local.read(128 * 1024):
                if remote.read(len(chunk)) != chunk:
                    raise StorageError("已有预览与新文件内容不一致") from None
            if remote.read(1):
                raise StorageError("已有预览与新文件长度不一致") from None
    return path.stat().st_size


def next_preview(db, root):
    row = db.execute(
        """SELECT i.*,o.location FROM items i LEFT JOIN oss_media o USING(file_key)
           WHERE preview_status='pending' ORDER BY i.id LIMIT 1"""
    ).fetchone()
    if not row:
        return False
    key = row["file_key"]
    try:
        with workspace(root, key, row["location"], row["size"]) as (src, poster, playable):
            make_preview(src, row["kind"], json.loads(row["media_info"]), poster, playable)
            if row["location"]:
                client = storage(row["location"])
                jpg = publish_preview(client, key, poster, "image/jpeg")
                mime = "audio/mp4" if row["kind"] in ("voice", "audio") else "video/mp4"
                play = publish_preview(client, key, playable, mime)
                db.execute(
                    "UPDATE oss_media SET poster_size=?,play_size=? WHERE file_key=?",
                    (jpg, play, key),
                )
        status = "ready"
    except Exception:
        logging.exception("Preview failed for %s", row["id"])
        status = "failed"
    db.execute("UPDATE items SET preview_status=? WHERE id=?", (status, row["id"]))
    return True


def cleanup(db, root):
    epoch = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires<=?", (epoch,))
    cutoff = epoch - 7 * 86400
    candidates = db.execute(
        """SELECT u.id FROM uploads u LEFT JOIN oss_uploads o ON o.job_id=u.id
           WHERE u.updated<? AND (u.item_id IS NOT NULL OR COALESCE(o.completed,0)=0)""",
        (cutoff,),
    ).fetchall()
    for (jid,) in candidates:
        pending = root / "uploads" / jid
        with pending.open("ab") as guard:
            try:
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                continue
            row = db.execute(
                """SELECT u.item_id,o.location,o.file_key,o.upload_id,o.completed FROM uploads u
                   LEFT JOIN oss_uploads o ON o.job_id=u.id WHERE u.id=? AND u.updated<?""",
                (jid, cutoff),
            ).fetchone()
            if row is None:
                continue
            item, location, key, upload_id, completed = row
            if location and not item:
                if completed:
                    # Keep the mapping of a merged but unaccepted object for manual review.
                    continue
                try:
                    client = storage(location)
                    try:
                        client.abort(object_key(key), upload_id)
                    except UploadNotFound:
                        # A crash can leave an already merged object without a DB update.
                        info = client.head(object_key(key))
                        if info is not None:
                            db.execute(
                                """UPDATE oss_uploads SET completed=1,confirmed=?
                                   WHERE job_id=? AND EXISTS (
                                     SELECT 1 FROM uploads WHERE id=? AND size=?)""",
                                (info.size, jid, jid, info.size),
                            )
                            continue
                except StorageError:
                    logging.warning("OSS multipart cleanup deferred")
                    continue
            pending.unlink(missing_ok=True)
            db.execute("DELETE FROM uploads WHERE id=?", (jid,))


def main():
    root = Path(os.environ["FY_DATA"])
    init_db(root)
    db = connect(root)
    cleaned = 0
    while True:
        if time.time() - cleaned > 3600:
            cleanup(db, root)
            cleaned = time.time()
        if not next_preview(db, root):
            time.sleep(1.5)


if __name__ == "__main__":
    main()
