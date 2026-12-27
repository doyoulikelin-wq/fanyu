"""Object locations are fixed per upload. Only private, disposable work files live on disk."""

import os
import shutil
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from .oss_storage import OSSStorage, StorageError


def direct_uploads():
    mode = os.environ.get("FY_STORAGE", "local")
    if mode not in ("local", "oss"):
        raise StorageError("存储方式配置错误")
    return mode == "oss"


@lru_cache(maxsize=1)
def _client():
    return OSSStorage.from_env()


def storage(location=None):
    client = _client()
    if location is not None and client.location != location:
        raise StorageError("存储位置与素材记录不一致")
    return client


def paths(root, key):
    base = root / "media" / key
    return base, base.with_suffix(".jpg"), base.with_suffix(".play")


def object_key(key, suffix=""):
    return "media/" + key + suffix


@contextmanager
def workspace(root, key, location, size, *, image_only=False):
    """Existing files stay readable without an OSS configuration, including during migration."""
    if not location:
        yield paths(root, key)
        return
    client = storage(location)
    required = 0 if image_only else size
    if shutil.disk_usage(root).free < required + 1024**3:
        raise StorageError("媒体处理临时空间不足")
    with TemporaryDirectory(prefix="process-", dir=root / "uploads") as stage:
        src = Path(stage) / key
        poster, playable = src.with_suffix(".jpg"), src.with_suffix(".play")
        if image_only:
            client.download(object_key(key, ".jpg"), poster)
        else:
            client.download(object_key(key), src)
            if src.stat().st_size != size:
                raise StorageError("文件长度校验未通过")
        yield src, poster, playable
