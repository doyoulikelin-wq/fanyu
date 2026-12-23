PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  name TEXT NOT NULL,
  department TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL CHECK(role IN ('admin','employee')),
  active INTEGER NOT NULL DEFAULT 1 CHECK(active IN (0,1)),
  password_hash TEXT NOT NULL,
  recovery_hash TEXT NOT NULL,
  reset_hash TEXT, reset_until INTEGER,
  created_at TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS users_name ON users(name);
CREATE INDEX IF NOT EXISTS users_department ON users(department,active,id);
CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT;
CREATE TABLE IF NOT EXISTS sessions (
  digest TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id),
  expires INTEGER NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires);
CREATE TABLE IF NOT EXISTS tokens (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  digest TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  created_at TEXT NOT NULL, last_used TEXT
) STRICT;
CREATE INDEX IF NOT EXISTS tokens_owner ON tokens(user_id);
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id),
  kind TEXT NOT NULL CHECK(kind IN ('image','voice','video','audio','idea','douyin','work')),
  code TEXT GENERATED ALWAYS AS (
     (CASE kind WHEN 'idea' THEN 'I' WHEN 'douyin' THEN 'D' WHEN 'work' THEN 'W' ELSE 'M' END) || printf('%06d',id)
  ) STORED UNIQUE,
  title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
  consent TEXT NOT NULL DEFAULT 'reference' CHECK(consent IN ('reference','production','synthesis')),
  filename TEXT NOT NULL DEFAULT '', file_key TEXT UNIQUE, mime TEXT NOT NULL DEFAULT '',
  size INTEGER NOT NULL DEFAULT 0, duration REAL NOT NULL DEFAULT 0, width INTEGER NOT NULL DEFAULT 0, height INTEGER NOT NULL DEFAULT 0,
  preview_status TEXT NOT NULL DEFAULT 'ready' CHECK(preview_status IN ('ready','pending','failed')),
  media_info TEXT, created_at TEXT NOT NULL,
  views INTEGER NOT NULL DEFAULT 0, external_views INTEGER CHECK(external_views>=0), external_at TEXT,
  CHECK((kind IN ('idea','douyin')) = (file_key IS NULL)),
  CHECK(kind='work' OR external_views IS NULL)
) STRICT;
CREATE INDEX IF NOT EXISTS items_user_kind ON items(user_id,kind,id DESC);
CREATE INDEX IF NOT EXISTS items_user_recent ON items(user_id,id DESC);
CREATE INDEX IF NOT EXISTS items_kind_recent ON items(kind,id DESC);
CREATE INDEX IF NOT EXISTS items_preview ON items(id) WHERE preview_status='pending';
CREATE TABLE IF NOT EXISTS sources (
  work_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  source_id INTEGER NOT NULL REFERENCES items(id),
  usage TEXT NOT NULL CHECK(usage IN ('形象合成','声音复刻','画面','原声','配乐','灵感')),
  PRIMARY KEY(work_id,source_id,usage),
  CHECK(work_id<>source_id)
) STRICT;
CREATE INDEX IF NOT EXISTS sources_reverse ON sources(source_id,work_id);
CREATE TABLE IF NOT EXISTS rights_history (
  id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  user_id INTEGER NOT NULL REFERENCES users(id),
  consent TEXT NOT NULL, terms TEXT NOT NULL, created_at TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS rights_lookup ON rights_history(item_id,id DESC);
CREATE TABLE IF NOT EXISTS plays (
  id INTEGER PRIMARY KEY,
  work_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  viewer_id INTEGER NOT NULL REFERENCES users(id),
  played_at INTEGER NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS plays_by_viewer ON plays(work_id,viewer_id,played_at DESC);
CREATE INDEX IF NOT EXISTS plays_recent ON plays(played_at,work_id);
CREATE TABLE IF NOT EXISTS uploads (
  id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
  meta TEXT NOT NULL, size INTEGER NOT NULL, updated INTEGER NOT NULL,
  item_id INTEGER REFERENCES items(id) ON DELETE CASCADE
) STRICT;
CREATE INDEX IF NOT EXISTS uploads_user ON uploads(user_id,updated);
CREATE INDEX IF NOT EXISTS uploads_expiry ON uploads(updated);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, user_id INTEGER REFERENCES users(id), token_id INTEGER,
  action TEXT NOT NULL, target TEXT NOT NULL, created_at TEXT NOT NULL
) STRICT;
CREATE INDEX IF NOT EXISTS events_user ON events(user_id,id DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(code,title,body,tags,url,filename,tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS item_insert AFTER INSERT ON items BEGIN
  INSERT INTO search(rowid,code,title,body,tags,url,filename) VALUES(new.id,new.code,new.title,new.body,new.tags,new.url,new.filename);
END;
CREATE TRIGGER IF NOT EXISTS item_edit AFTER UPDATE OF title,body,tags,url ON items BEGIN
  UPDATE search SET title=new.title,body=new.body,tags=new.tags,url=new.url WHERE rowid=new.id;
END;
CREATE TRIGGER IF NOT EXISTS item_delete AFTER DELETE ON items BEGIN
  DELETE FROM search WHERE rowid=old.id;
END;
PRAGMA user_version = 1;
COMMIT;
