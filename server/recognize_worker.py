import logging
import os
import sqlite3
import time
from pathlib import Path

from .recognition import infer
from .storage import workspace


def main():
    root = Path(os.environ["FY_DATA"])
    db = sqlite3.connect(root / "fy.sqlite3", timeout=15, isolation_level=None)
    # The API and preview worker own schema upgrades. They may start concurrently.
    while db.execute("PRAGMA user_version").fetchone()[0] < 4:
        time.sleep(2)
    while True:
        row = db.execute("""SELECT i.id,i.kind,i.file_key,i.duration,i.size,o.location FROM items i
             LEFT JOIN oss_media o ON o.file_key=i.file_key
             JOIN users u ON u.id=i.user_id WHERE i.ai_status='pending' AND i.preview_status!='pending'
             AND u.active=1 ORDER BY i.id LIMIT 1""").fetchone()
        if row is None:
            time.sleep(2)
            continue
        iid, kind, key, duration, size, location = row
        try:
            with workspace(root, key, location, size, image_only=kind == "image") as (
                src,
                poster,
                _,
            ):
                text = infer(src, poster, kind, duration)
            status = "ready"
        except Exception:
            logging.exception("Recognition failed for %d", iid)
            text, status = "", "failed"
        db.execute(
            "UPDATE items SET ai_text=?,ai_status=? WHERE id=? AND ai_status='pending'",
            (text, status, iid),
        )


if __name__ == "__main__":
    main()
