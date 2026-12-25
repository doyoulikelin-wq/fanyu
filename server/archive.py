"""Move new FY originals to the dedicated, private OSS filesystem view."""

import hashlib
import logging
import os
import re
import time
from pathlib import Path

from .db import connect, init_db, now

logger = logging.getLogger(__name__)


def _digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _store(row, root, oss):
    key = row["file_key"]
    if not re.fullmatch("[a-f0-9]{40}", key):
        raise ValueError("invalid media key")
    local = root / "media" / key
    remote = oss / ("works" if row["kind"] == "work" else "originals") / key
    if local.is_symlink():
        # Interrupted between the atomic switch and the database acknowledgement.
        if local.readlink() != remote or remote.stat().st_size != row["size"]:
            raise ValueError("unexpected archive target")
        return _digest(remote)

    if local.stat().st_size != row["size"]:
        raise ValueError("local size does not match the upload")
    if remote.exists():
        # A previous attempt may have closed the object before losing connectivity.
        expected = _digest(local)
    else:
        digest = hashlib.sha256()
        with local.open("rb") as source, remote.open("xb") as destination:
            while chunk := source.read(1024 * 1024):
                destination.write(chunk)
                digest.update(chunk)
        expected = digest.hexdigest()

    if remote.stat().st_size != row["size"] or _digest(remote) != expected:
        raise ValueError("archive verification failed, local file retained")

    # Local replacement is atomic. Never rename or hardlink across filesystems.
    # The poster, transcoded preview and database remain on the local volume.
    link = local.with_suffix(".switch")
    link.unlink(missing_ok=True)
    link.symlink_to(remote)
    link.replace(local)
    return expected


def archive_next(db, root, oss):
    row = db.execute(
        """SELECT i.id,i.kind,i.file_key,i.size,a.attempts
           FROM media_archive a JOIN items i ON i.id=a.item_id
           WHERE a.verified_at IS NULL AND a.retry_at<=?
           ORDER BY a.retry_at,a.item_id LIMIT 1""",
        (int(time.time()),),
    ).fetchone()
    if row is None:
        return False
    try:
        digest = _store(row, root, oss)
    except (OSError, ValueError) as exc:
        delay = min(900, 15 * 2 ** min(row["attempts"], 6))
        logger.warning("Archive %d will retry in %ds: %s", row["id"], delay, exc)
        db.execute(
            "UPDATE media_archive SET attempts=attempts+1, retry_at=? WHERE item_id=?",
            (int(time.time()) + delay, row["id"]),
        )
    else:
        db.execute(
            "UPDATE media_archive SET verified_at=?,sha256=? WHERE item_id=?",
            (now(), digest, row["id"]),
        )
    return True


def main():
    root = Path(os.environ["FY_DATA"])
    oss = Path(os.environ["FY_OSS_DIR"])
    if not oss.is_absolute():
        raise SystemExit("FY_OSS_DIR must be an absolute mount point")
    init_db(root)
    db = connect(root)
    while True:
        # ReadWritePaths can also bind an ordinary directory. Require FUSE itself.
        mounts = Path("/proc/self/mountinfo").read_text().splitlines()
        if not any(
            line.split()[4] == str(oss)
            and line.split(" - ", 1)[1].split()[0] in {"fuse", "fuse.bindfs", "fuse.ossfs2"}
            for line in mounts
        ):
            raise SystemExit("OSS view not mounted, queued files remain local")
        if not archive_next(db, root, oss):
            time.sleep(3)


if __name__ == "__main__":
    main()
