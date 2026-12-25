BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS media_archive (
    item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
    retry_at INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT, verified_at TEXT
) STRICT;
CREATE INDEX IF NOT EXISTS archive_pending ON media_archive(retry_at,item_id)
    WHERE verified_at IS NULL;
PRAGMA user_version = 3;
COMMIT;
