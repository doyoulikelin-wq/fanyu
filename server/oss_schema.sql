-- Old upload and item rows stay local until an OSS mapping is recorded.
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS oss_uploads (
  job_id TEXT PRIMARY KEY REFERENCES uploads(id) ON DELETE CASCADE,
  file_key TEXT NOT NULL UNIQUE,
  location TEXT NOT NULL,
  upload_id TEXT NOT NULL,
  confirmed INTEGER NOT NULL DEFAULT 0,
  completed INTEGER NOT NULL DEFAULT 0 CHECK(completed IN (0,1))
) STRICT;
CREATE TABLE IF NOT EXISTS oss_media (
  file_key TEXT PRIMARY KEY REFERENCES items(file_key),
  location TEXT NOT NULL,
  poster_size INTEGER NOT NULL DEFAULT 0,
  play_size INTEGER NOT NULL DEFAULT 0
) STRICT;
PRAGMA user_version = 4;
COMMIT;
