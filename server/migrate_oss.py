"""Preview local media with python -m server.migrate_oss. Add --apply to copy and switch."""

import argparse
import hashlib
import logging
import os
import re
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path

from .oss_storage import OSSStorage, StorageConflict
from .storage import object_key, paths


class MigrationError(Exception):
    """Only literal, non-sensitive diagnostics may be printed."""


def _snapshot(files, size):
    # Track absent derivatives too. A preview appearing during an upload
    # would otherwise become inaccessible as soon as its mapping is inserted.
    result = []
    for path in files:
        try:
            info = path.lstat()
        except FileNotFoundError:
            result.append(None)
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
            raise MigrationError("文件类型或长度异常")
        result.append((info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns))
    if result[0] is None:
        raise MigrationError("本地原件缺失")
    if result[0][0] != size:
        raise MigrationError("原件长度与数据库不符")
    return result


def _digest(stream, expected):
    sha = hashlib.sha256()
    size = 0
    while chunk := stream.read(1024 * 1024):
        size += len(chunk)
        if size > expected:
            break
        sha.update(chunk)
    if size != expected:
        raise MigrationError("文件长度校验失败")
    return sha.digest()


def _copy(client, key, path, mime, size):
    with path.open("rb") as local:
        digest = _digest(local, size)
    existing = client.head(key)
    if existing is None:
        try:
            client.upload(key, path, mime)
        except StorageConflict:
            # A concurrent upload won the create-only PUT. Verify its content below.
            pass
    elif existing.size != size:
        raise MigrationError("已有对象长度不符")
    with client.open_stream(key) as remote:
        if _digest(remote, size) != digest:
            raise MigrationError("文件 SHA256 校验失败")


_ITEMS = "SELECT id,file_key,size,kind,mime,preview_status FROM items"


def _migrate(db, client, item, files, snapshot):
    iid, key, size, kind, mime, _ = item
    play_type = "audio/mp4" if kind in ("voice", "audio") else "video/mp4"
    sizes = [entry[0] if entry else 0 for entry in snapshot]
    for path, length, content_type in zip(files, sizes, (mime, "image/jpeg", play_type)):
        if length:
            _copy(client, object_key(key, path.suffix), path, content_type, length)

    # Keep network and hashing outside the writer transaction.
    db.execute("BEGIN IMMEDIATE")
    with db:
        current = db.execute(_ITEMS + " WHERE id=?", (iid,)).fetchone()
        if current != item or _snapshot(files, size) != snapshot:
            raise MigrationError("迁移期间素材或预览发生变化")
        db.execute(
            "INSERT INTO oss_media(file_key,location,poster_size,play_size) VALUES(?,?,?,?)",
            (key, client.location, sizes[1], sizes[2]),
        )


def _run(db, root, apply):
    db.execute("PRAGMA foreign_keys=ON")
    query = _ITEMS + " WHERE id>? AND file_key IS NOT NULL"
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='oss_media'").fetchone():
        query += " AND NOT EXISTS (SELECT 1 FROM oss_media o WHERE o.file_key=items.file_key)"
    elif apply:
        raise MigrationError("数据库尚未完成 OSS 结构升级")
    # Mounted originals may be waiting for verification or already linked to OSS.
    # Keep both kinds under the archive worker's control, even during a mode switch.
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='media_archive'"
    ).fetchone():
        query += " AND NOT EXISTS (SELECT 1 FROM media_archive a WHERE a.item_id=items.id)"
    if (root / "media").is_symlink():
        raise MigrationError("媒体目录不能是符号链接")

    client = OSSStorage.from_env() if apply else None
    if (
        apply
        and db.execute(
            "SELECT 1 FROM oss_media WHERE location<>? LIMIT 1", (client.location,)
        ).fetchone()
    ):
        raise MigrationError("目标存储位置与已有记录不符")

    # Keyset pagination releases the read snapshot before each long transfer.
    last_id = count = pending = failed = total = 0
    while item := db.execute(query + " ORDER BY id LIMIT 1", (last_id,)).fetchone():
        last_id, key, size, _, _, status = item
        if status == "pending":
            pending += 1
            continue
        try:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", key):
                raise MigrationError("素材标识无效")
            files = paths(root, key)
            snapshot = _snapshot(files, size)
            if apply:
                _migrate(db, client, item, files, snapshot)
        except Exception as exc:
            failed += 1
            reason = str(exc) if isinstance(exc, MigrationError) else "存储或数据库操作失败"
            print(f"第 {count + failed} 条候选素材失败，{reason}", file=sys.stderr)
            continue
        count += 1
        total += sum(entry[0] for entry in snapshot if entry)
    action = "已迁移" if apply else "只读预览，可迁移"
    print(f"{action} {count} 条，共 {total} 字节，跳过待处理预览 {pending} 条，失败 {failed} 条")
    return int(bool(failed))


def main(argv=None):
    parser = argparse.ArgumentParser(description="预览历史本地素材的 OSS 迁移", allow_abbrev=False)
    parser.add_argument(
        "--apply", action="store_true", help="上传并校验文件，成功后切换读取位置，保留本地文件"
    )
    args = parser.parse_args(argv)
    try:
        if not os.environ.get("FY_DATA"):
            raise MigrationError("请先指定 FY_DATA")
        root = Path(os.environ["FY_DATA"]).resolve()
        mode = "rw" if args.apply else "ro"
        uri = (root / "fy.sqlite3").as_uri() + "?mode=" + mode
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=12)) as db:
            return _run(db, root, args.apply)
    except MigrationError as exc:
        print(exc, file=sys.stderr)
    except Exception:
        print("无法启动迁移，请检查数据库、存储配置和访问权限", file=sys.stderr)
    return 1


if __name__ == "__main__":
    # Transport diagnostics may contain signed URLs. Use only the CLI's safe summaries.
    logging.disable(logging.CRITICAL)
    sys.exit(main())
