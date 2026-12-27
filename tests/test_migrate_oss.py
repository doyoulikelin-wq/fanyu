"""Run only against disposable SQLite databases and an in-memory object store."""

from io import BytesIO
from types import SimpleNamespace

import pytest

from server import migrate_oss
from server.db import connect, init_db
from server.oss_storage import StorageConflict


class MemoryStore:
    location = "test-bucket/private"

    def __init__(self):
        self.objects = {}
        self.writes = []

    def head(self, key):
        if key in self.objects:
            return SimpleNamespace(size=len(self.objects[key]))

    def upload(self, key, path, mime):
        assert key not in self.objects
        self.writes.append((key, mime))
        self.objects[key] = path.read_bytes()

    def open_stream(self, key):
        return BytesIO(self.objects[key])


@pytest.fixture
def site(tmp_path, monkeypatch):
    init_db(tmp_path)
    db = connect(tmp_path)
    db.execute(
        """INSERT INTO users(username,name,role,password_hash,recovery_hash,created_at)
           VALUES('test','test','admin','test','test','now')"""
    )
    db.execute(
        """INSERT INTO items(user_id,kind,title,file_key,mime,size,created_at)
           VALUES(1,'video','test','sample','video/mp4',4,'now')"""
    )
    media = tmp_path / "media"
    (media / "sample").write_bytes(b"data")
    store = MemoryStore()
    monkeypatch.setenv("FY_DATA", str(tmp_path))
    monkeypatch.setattr(migrate_oss.OSSStorage, "from_env", lambda: store)
    try:
        yield db, media, store
    finally:
        db.close()


def mappings(db):
    return [tuple(row) for row in db.execute("SELECT * FROM oss_media ORDER BY file_key")]


@pytest.mark.parametrize("verified", [None, "verified"])
def test_upgrade_preserves_mounted_archive_and_skips_it_during_migration(site, verified):
    db, media, store = site
    db.executescript("DROP TABLE oss_uploads; DROP TABLE oss_media; PRAGMA user_version=3;")
    db.execute("INSERT INTO media_archive(item_id,verified_at) VALUES(1,?)", (verified,))
    assert migrate_oss.main([]) == 0
    init_db(media.parent)
    init_db(media.parent)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 4
    assert db.execute("SELECT verified_at FROM media_archive WHERE item_id=1").fetchone()[0] == verified
    assert migrate_oss.main(["--apply"]) == 0
    assert not mappings(db) and not store.writes


def test_upgrade_preserves_early_direct_upload_mapping(site):
    db, media, store = site
    db.executescript("DROP TABLE media_archive; PRAGMA user_version=3;")
    db.execute("INSERT INTO oss_media(file_key,location) VALUES('sample',?)", (store.location,))
    init_db(media.parent)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 4
    assert db.execute("SELECT count(*) FROM media_archive").fetchone()[0] == 0
    assert mappings(db) == [("sample", store.location, 0, 0)]


def test_preview_is_offline_and_never_writes(site, monkeypatch, capsys):
    db, media, store = site
    (media / "sample.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(migrate_oss.OSSStorage, "from_env", lambda: pytest.fail("network"))
    version = db.execute("PRAGMA data_version").fetchone()[0]
    assert migrate_oss.main([]) == 0
    assert db.execute("PRAGMA data_version").fetchone()[0] == version
    assert not mappings(db) and not store.writes
    assert "7 字节" in capsys.readouterr().out
    db.execute("DROP TABLE oss_media")
    assert migrate_oss.main([]) == 0
    assert migrate_oss.main(["--apply"]) == 1
    assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='oss_media'").fetchone()


def test_missing_db_never_created(tmp_path, monkeypatch):
    monkeypatch.setenv("FY_DATA", str(tmp_path))
    assert migrate_oss.main([]) == migrate_oss.main(["--apply"]) == 1
    assert not list(tmp_path.iterdir())


def test_apply_only_copies_indexed_files_and_is_resumable(site):
    db, media, store = site
    db.execute(
        """INSERT INTO items(user_id,kind,title,file_key,size,created_at,preview_status)
           VALUES(1,'audio','test','later',4,'now','pending'),
                 (1,'audio','test','remote',4,'now','ready'),
                 (1,'idea','test',NULL,0,'now','ready')"""
    )
    db.execute("INSERT INTO oss_media(file_key,location) VALUES('remote',?)", (store.location,))
    for name in ("later", "orphan", "sample.jpg", "sample.play", "sample.other"):
        (media / name).write_bytes(name.encode())
    before = {p: p.read_bytes() for p in media.iterdir()}
    rows = db.execute("SELECT * FROM items").fetchall()
    assert migrate_oss.main(["--apply"]) == 0
    assert store.writes == [
        ("media/sample", "video/mp4"),
        ("media/sample.jpg", "image/jpeg"),
        ("media/sample.play", "video/mp4"),
    ]
    assert mappings(db) == [("remote", store.location, 0, 0), ("sample", store.location, 10, 11)]
    assert db.execute("SELECT * FROM items").fetchall() == rows
    assert {p: p.read_bytes() for p in media.iterdir()} == before
    store.objects.clear()
    assert migrate_oss.main(["--apply"]) == 0
    assert len(store.writes) == 3


@pytest.mark.parametrize("data", [b"same", b"short"])
def test_never_replaces_mismatching_remote_object(site, data):
    db, _, store = site
    store.objects["media/sample"] = data
    assert migrate_oss.main(["--apply"]) == 1
    assert not mappings(db) and not store.writes
    assert store.objects["media/sample"] == data


@pytest.mark.parametrize("bad", [b"same", b"cut", b"extra"])
def test_corrupt_upload_stays_local_and_next_item_can_be_migrated(site, bad, monkeypatch):
    db, media, store = site
    db.execute(
        """INSERT INTO items(user_id,kind,title,file_key,size,created_at)
           VALUES(1,'image','test','another',4,'now')"""
    )
    (media / "another").write_bytes(b"next")
    original = store.open_stream
    monkeypatch.setattr(
        store, "open_stream", lambda key: BytesIO(bad) if key == "media/sample" else original(key)
    )
    assert migrate_oss.main(["--apply"]) == 1
    assert mappings(db) == [("another", store.location, 0, 0)]
    assert (media / "sample").read_bytes() == b"data"


def test_partial_upload_retry_verifies_all_objects_and_redacts_errors(site, monkeypatch, capsys):
    db, media, store = site
    (media / "sample.play").write_bytes(b"play")
    db.execute("UPDATE items SET kind='voice',mime='audio/wav'")
    original = store.open_stream

    def fail(key):
        if key.endswith(".play"):
            raise RuntimeError("sdk-secret")
        return original(key)

    monkeypatch.setattr(store, "open_stream", fail)
    assert migrate_oss.main(["--apply"]) == 1
    assert not mappings(db)
    error = capsys.readouterr().err
    assert "sdk-secret" not in error and "sample" not in error and str(media) not in error
    monkeypatch.setattr(store, "open_stream", original)
    assert migrate_oss.main(["--apply"]) == 0
    assert store.writes == [("media/sample", "audio/wav"), ("media/sample.play", "audio/mp4")]
    assert mappings(db) == [("sample", store.location, 0, 4)]


@pytest.mark.parametrize("mutation", ["row", "poster", "original"])
def test_detects_changes_before_mapping(site, monkeypatch, mutation):
    db, media, store = site

    def mutate(key):
        if mutation == "row":
            db.execute("UPDATE items SET preview_status='pending'")
        elif mutation == "poster":
            (media / "sample.jpg").write_bytes(b"new")
        else:
            (media / "sample").write_bytes(b"changed")
        return BytesIO(store.objects[key])

    monkeypatch.setattr(store, "open_stream", mutate)
    assert migrate_oss.main(["--apply"]) == 1
    assert not mappings(db)


def test_concurrent_create_requires_matching_content(site, monkeypatch):
    db, _, store = site

    def concurrent(key, path, mime):
        store.objects[key] = b"data"
        raise StorageConflict()

    monkeypatch.setattr(store, "upload", concurrent)
    assert migrate_oss.main(["--apply"]) == 0
    assert mappings(db) == [("sample", store.location, 0, 0)]


@pytest.mark.parametrize("key", ["missing", "../sample", "symlink"])
def test_refuses_missing_or_unsafe_sources(site, key):
    db, media, store = site
    if key == "symlink":
        (media / key).symlink_to(media / "sample")
    db.execute("UPDATE items SET file_key=?", (key,))
    assert migrate_oss.main([]) == 1
    assert migrate_oss.main(["--apply"]) == 1
    assert not mappings(db) and not store.writes
