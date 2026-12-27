import fcntl
import json
import os
import secrets
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

from flask import Blueprint, current_app, g, request, send_file

from .common import Problem, admin, data, field, require
from .db import audit, now, one, run, transaction
from .items import (
    MEDIA,
    TERMS,
    common_fields,
    detail,
    external,
    get_item,
    parse_url,
    record_consent,
    set_sources,
    validate_sources,
)
from .media import inspect_media

bp = Blueprint("uploads", __name__)
CHUNK = 4 * 1024 * 1024
MAX_SIZE = 2 * 1024**3


def paths(root, key):
    base = root / "media" / key
    return base, base.with_suffix(".jpg"), base.with_suffix(".play")


def job(jid):
    record = one("SELECT * FROM uploads WHERE id=? AND user_id=?", (jid, g.user["id"]))
    require(record, "未找到此次上传，请重新选择文件", 404)
    return record


def pending_path(jid):
    return current_app.config["DATA"] / "uploads" / jid


def job_status(record):
    path = pending_path(record["id"])
    size = record["size"] if record["item_id"] else (path.stat().st_size if path.is_file() else 0)
    return {"id": record["id"], "item_id": record["item_id"], "offset": size, "chunk_size": CHUNK}


@bp.post("/uploads")
def start():
    obj = data()
    kind = field(obj, "kind", 10, True)
    require(kind in (*MEDIA, "work"), "请先选择上传类型")
    if kind == "work":
        admin()
    filename = field(obj, "filename", 255, True)
    filename = Path(filename.replace(chr(92), "/")).name
    require(
        filename and filename not in (".", "..") and all(ord(c) >= 32 for c in filename),
        "请使用有效文件名",
    )
    size = obj.get("size")
    require(type(size) is int and 0 < size <= MAX_SIZE, "请选择非空且不超过 2 GB 的文件", 413)
    require(
        shutil.disk_usage(current_app.config["DATA"]).free > size + 1024**3,
        "存储空间不足，请联系负责人",
        507,
    )
    meta = common_fields(obj)
    meta.update(kind=kind, filename=filename)
    if kind == "work":
        require(meta["title"], "请填写成片标题")
        meta["sources"] = validate_sources(obj.get("sources"))
        meta["url"] = parse_url(field(obj, "url", 2048))
        meta.update(external(obj))
    else:
        mode = field(obj, "consent", 20, True)
        require(mode in TERMS, "请先选择使用范围")
        meta["consent"] = mode
    meta["title"] = meta["title"] or Path(filename).stem[:120]
    jid = secrets.token_hex(20)
    run(
        "INSERT INTO uploads(id,user_id,meta,size,updated) VALUES(?,?,?,?,?)",
        (jid, g.user["id"], json.dumps(meta, ensure_ascii=False), size, int(time.time())),
    )
    return job_status(job(jid))


@bp.get("/uploads/<jid>")
def status(jid):
    return job_status(job(jid))


@contextmanager
def file_lock(jid):
    record = job(jid)
    if record["item_id"]:
        yield record, None
        return
    with pending_path(jid).open("ab") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        record = job(jid)
        if record["item_id"]:
            pending_path(jid).unlink(missing_ok=True)
            yield record, None
        else:
            yield record, file


@bp.patch("/uploads/<jid>")
def write_chunk(jid):
    require(request.mimetype == "application/octet-stream", "请上传文件分片")
    part = request.get_data(cache=False)
    offset = request.headers.get("Upload-Offset", type=int)
    require(offset is not None and 0 < len(part) <= CHUNK, "文件块大小有误")
    with file_lock(jid) as (record, file):
        require(file, "文件已上传", 409)
        require(offset == os.fstat(file.fileno()).st_size, "传输进度已变化，请刷新进度", 409)
        require(offset + len(part) <= record["size"], "上传超出文件长度")
        require(
            shutil.disk_usage(current_app.config["DATA"]).free > 1024**3,
            "空间不足，请联系负责人",
            507,
        )
        file.write(part)
        file.flush()
        run("UPDATE uploads SET updated=? WHERE id=?", (int(time.time()), jid))
    return {"offset": offset + len(part)}


@bp.post("/uploads/<jid>/finish")
def finish(jid):
    root = current_app.config["DATA"]
    with file_lock(jid) as (record, file):
        if record["item_id"]:
            return detail(record["item_id"])
        require(os.fstat(file.fileno()).st_size == record["size"], "上传尚未完成", 409)
        path = pending_path(jid)
        meta = json.loads(record["meta"])
        kind = meta["kind"]
        try:
            info = inspect_media(path, kind)
        except ValueError as exc:
            raise Problem(str(exc)) from exc
        # Always present the detected media extension, including Codex downloads.
        if Path(meta["filename"]).suffix.lower().lstrip(".") not in {
            info["ext"],
            "jpeg" if info["ext"] == "jpg" else info["ext"],
        }:
            meta["filename"] = Path(meta["filename"]).stem[:235] + "." + info["ext"]
        key = secrets.token_hex(20)
        dest = paths(root, key)[0]
        meta.update({k: info[k] for k in ("width", "height", "duration", "mime")})
        meta.update(
            file_key=key,
            size=record["size"],
            media_info=json.dumps(info),
            user_id=g.user["id"],
            preview_status="pending",
            ai_status="pending" if kind != "work" else "none",
            created_at=now(),
        )
        sources = meta.pop("sources", None)
        with transaction():
            if kind == "work":
                admin()
                sources = validate_sources(sources)
            iid = run(
                "INSERT INTO items("
                + ",".join(meta)
                + ") VALUES("
                + ",".join(["?"] * len(meta))
                + ")",
                tuple(meta.values()),
            ).lastrowid
            if sources:
                set_sources(iid, sources)
            else:
                record_consent(iid, meta["consent"])
            run("UPDATE uploads SET item_id=?,updated=? WHERE id=?", (iid, int(time.time()), jid))
            audit("upload", iid)
            if os.environ.get("FY_OSS_DIR"):
                run("INSERT INTO media_archive(item_id) VALUES(?)", (iid,))
            os.link(path, dest)
        path.unlink(missing_ok=True)
        return detail(iid)


@bp.get("/items/<int:iid>/<action>")
def media(iid, action):
    require(action in ("file", "download", "poster"), "文件不存在", 404)
    entry = get_item(iid)
    require(not entry["restricted"], "该内容已暂停使用", 403)
    require(entry["filename"], "此条目没有文件", 404)
    uid = g.user["id"]
    if entry["kind"] == "work" and action == "download" and g.user["role"] != "admin":
        require(entry["user_id"] == uid, "仅负责人可下载成片", 403)
    key = one("SELECT file_key FROM items WHERE id=?", (iid,))[0]
    if entry.get("preview_only"):
        require(action != "download", "原件仅保存在国内站", 403)
        _, poster, playable = paths(current_app.config["DATA"], key)
        if action == "poster" or entry["kind"] == "image":
            preview, mime = poster, "image/jpeg"
        else:
            preview = playable
            mime = "video/mp4" if entry["kind"] in ("video", "work") else "audio/mp4"
        require(not preview.is_symlink() and preview.is_file(), "预览尚未就绪", 404)
        return send_file(preview, mimetype=mime, conditional=True)
    src, poster, playable = paths(current_app.config["DATA"], key)
    original = action == "download"
    mime = entry["mime"]
    if original:
        audit("download", iid)
    elif action == "poster" or (entry["kind"] == "image" and poster.exists()):
        src = poster
        mime = "image/jpeg"
    elif playable.is_file():
        src = playable
        mime = "audio/mp4" if entry["kind"] in ("voice", "audio") else "video/mp4"
    try:
        return send_file(
            src,
            mimetype=mime,
            conditional=True,
            as_attachment=original,
            download_name=entry["filename"] if original else None,
        )
    except OSError as exc:
        if src.is_symlink():
            raise Problem("存储服务暂时不可用，请稍后重试", 503) from exc
        if isinstance(exc, FileNotFoundError):
            raise Problem("文件尚未就绪", 404) from exc
        raise
