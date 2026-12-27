"""Summarize pre-cutoff records locally without transferring data or opening originals."""

import argparse
import csv
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def inventory(root, destination):
    root = root.resolve(strict=True)
    state = root / "sync-outgoing" / "state.sqlite3"
    with closing(sqlite3.connect(state.as_uri() + "?mode=ro", uri=True)) as db:
        cutoff = db.execute("SELECT cutoff FROM config WHERE id=1").fetchone()[0]
    count = 0
    with closing(
        sqlite3.connect((root / "fy.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as source:
        source.execute("PRAGMA query_only=ON")
        with destination.open("x", newline="", encoding="utf-8-sig") as out:
            writer = csv.writer(out)
            writer.writerow(
                ["source_code", "kind", "size_bytes", "created_utc", "owner_active"]
            )
            for row in source.execute(
                """
                SELECT i.code,i.kind,i.size,datetime(i.created_at),u.active
                FROM items i JOIN users u ON i.user_id=u.id
                WHERE i.id<=? AND u.username NOT LIKE 'cn:%' ORDER BY i.id""",
                (cutoff,),
            ):
                writer.writerow(row)
                count += 1
    return cutoff, count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    cutoff, count = inventory(Path(os.environ["FY_DATA"]), args.destination)
    print(f"cutoff={cutoff}, historical items={count}. No uploads requested.")


if __name__ == "__main__":
    main()
