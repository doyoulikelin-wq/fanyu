import json
import logging
import os
import time
from pathlib import Path

from .db import connect, init_db
from .media import make_preview
from .uploads import paths


def next_preview(db, root):
    row = db.execute(
        "SELECT * FROM items WHERE preview_status='pending' ORDER BY id LIMIT 1"
    ).fetchone()
    if not row:
        return False
    src, poster, playable = paths(root, row["file_key"])
    try:
        make_preview(src, row["kind"], json.loads(row["media_info"]), poster, playable)
        status = "ready"
    except Exception:
        logging.exception("Preview failed for %s", row["id"])
        status = "failed"
    db.execute("UPDATE items SET preview_status=? WHERE id=?", (status, row["id"]))
    return True


def cleanup(db, root):
    epoch = int(time.time())
    db.execute("DELETE FROM sessions WHERE expires<=?", (epoch,))
    for (jid,) in db.execute(
        "SELECT id FROM uploads WHERE updated<?", (epoch - 7 * 86400,)
    ).fetchall():
        (root / "uploads" / jid).unlink(missing_ok=True)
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
