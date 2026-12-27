import fcntl
import json
import os
import secrets
import shutil
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import quote

from flask import Blueprint, Response, current_app, g, request, send_file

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
from .oss_storage import UploadNotFound
from .storage import direct_uploads, object_key, paths, storage

bp = Blueprint("uploads", __name__)
CHUNK = 4 * 1024 * 1024
MAX_SIZE = 2 * 1024**3


def job(jid):
    record = one(
        """SELECT u.*,o.file_key,o.location,o.upload_id,o.confirmed,o.completed
           FROM uploads u LEFT JOIN oss_uploads o ON o.job_id=u.id
           WHERE u.id=? AND u.user_id=?""",
        (jid, g.user["id"]),
    )
    require(record, "未找到此次上传，请重新选择文件", 404)
    if not record["item_id"] and not record["location"] and direct_uploads():
        # Returning 404 lets the browser start a fresh direct upload after cutover.
        raise Problem("存储已切换，请重新选择文件", 404)
    return record


def pending_path(jid):
    return current_app.config["DATA"] / "uploads" / jid


def job_status(record):
    if record["item_id"] or record["completed"]:
        size = record["size"]
    elif record["location"]:
        size = record["confirmed"]
    else:
        path = pending_path(record["id"])
        size = path.stat().st_size if path.is_file() else 0
    return dict(
        id=record["id"],
        item_id=record["item_id"],
        offset=size,
        chunk_size=CHUNK,
        storage="oss" if record["location"] else "local",
    )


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
    client = storage() if direct_uploads() else None
    if client:
        key = secrets.token_hex(20)
        upload_id = client.initiate(object_key(key))
    try:
        with transaction():
            run(
                "INSERT INTO uploads(id,user_id,meta,size,updated) VALUES(?,?,?,?,?)",
                (jid, g.user["id"], json.dumps(meta, ensure_ascii=False), size, int(time.time())),
            )
            if client:
                run(
                    "INSERT INTO oss_uploads(job_id,file_key,location,upload_id) VALUES(?,?,?,?)",
                    (jid, key, client.location, upload_id),
                )
    except Exception:
        if client:
            client.abort(object_key(key), upload_id)
        raise
    return job_status(job(jid))


@bp.get("/uploads/<jid>")
def status(jid):
    record = job(jid)
    if record["location"] and not record["item_id"]:
        with file_lock(jid) as (record, _):
            if not record["item_id"]:
                sync_parts(record)
            return job_status(job(jid))
    return job_status(record)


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


def part_size(record, offset):
    return min(CHUNK, record["size"] - offset)


def sync_parts(record, finish=False):
    """Only OSS can confirm the bytes and ETags. Never take an object key from the caller."""
    if record["completed"]:
        return record["size"]
    client = storage(record["location"])
    key = object_key(record["file_key"])
    upload_id = record["upload_id"]
    try:
        parts = client.list_parts(key, upload_id)
    except UploadNotFound:
        # A successful merge may have outlived the API request or process.
        info = client.head(key)
        require(info is not None, "上传任务已过期，请重新选择文件", 404)
        require(info.size == record["size"], "对象长度与上传任务不符", 409)
        offset, merged = info.size, True
    else:
        offset = 0
        for number, part in enumerate(parts, start=1):
            if (
                part.number != number
                or not part.etag
                or offset >= record["size"]
                or part.size != part_size(record, offset)
            ):
                break
            offset += part.size
        merged = False
        if finish and offset == record["size"]:
            require(len(parts) == (offset + CHUNK - 1) // CHUNK, "分片数量不符", 409)
            client.complete(key, upload_id, parts)
            merged = True
    if merged or offset != record["confirmed"]:
        with transaction():
            run(
                "UPDATE oss_uploads SET confirmed=?,completed=? WHERE job_id=?",
                (offset, int(merged), record["id"]),
            )
            run("UPDATE uploads SET updated=? WHERE id=?", (int(time.time()), record["id"]))
    return offset


def part_request(record):
    require(
        record["location"] and not record["item_id"] and not record["completed"],
        "不是进行中的直传任务",
        409,
    )
    obj = data()
    offset, size = obj.get("offset"), obj.get("size")
    require(
        type(offset) is int
        and type(size) is int
        and 0 <= offset < record["size"]
        and offset % CHUNK == 0
        and size == part_size(record, offset),
        "分片参数不符",
    )
    require(offset == record["confirmed"], "进度已变化，请重新获取", 409)
    return offset, size


@bp.post("/uploads/<jid>/part")
def sign_part(jid):
    with file_lock(jid) as (record, _):
        offset, size = part_request(record)
        return storage(record["location"]).sign_part(
            object_key(record["file_key"]), record["upload_id"], offset // CHUNK + 1, size
        )


@bp.post("/uploads/<jid>/confirm")
def confirm_part(jid):
    with file_lock(jid) as (record, _):
        offset, size = part_request(record)
        confirmed = sync_parts(record)
        require(confirmed == offset + size, "OSS 尚未确认分片，请重新获取进度", 409)
        return {"offset": confirmed}


@bp.patch("/uploads/<jid>")
def write_chunk(jid):
    require(not job(jid)["location"], "请刷新网页或更新工作室后使用 OSS 直传", 409)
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
        if record["location"]:
            require(sync_parts(record, finish=True) == record["size"], "上传尚未完成", 409)
            source = storage(record["location"]).open_for_inspection(
                object_key(record["file_key"]), record["size"]
            )
        else:
            require(os.fstat(file.fileno()).st_size == record["size"], "上传尚未完成", 409)
            source = nullcontext(pending_path(jid))
        with source as path:
            result = register_media(root, record, path)
        pending_path(jid).unlink(missing_ok=True)
        return result


def register_media(root, record, path):
    jid = record["id"]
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
    key = record["file_key"] or secrets.token_hex(20)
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
            "INSERT INTO items(" + ",".join(meta) + ") VALUES(" + ",".join(["?"] * len(meta)) + ")",
            tuple(meta.values()),
        ).lastrowid
        if sources:
            set_sources(iid, sources)
        else:
            record_consent(iid, meta["consent"])
        run("UPDATE uploads SET item_id=?,updated=? WHERE id=?", (iid, int(time.time()), jid))
        audit("upload", iid)
        if record["location"]:
            run("INSERT INTO oss_media(file_key,location) VALUES(?,?)", (key, record["location"]))
        else:
            if os.environ.get("FY_OSS_DIR"):
                run("INSERT INTO media_archive(item_id) VALUES(?)", (iid,))
            os.link(path, dest)
    return detail(iid)


def remote_media(entry, record, action):
    """Serve private objects through the authorized URL, including byte-range video seeks."""
    suffix, size, mime = "", entry["size"], entry["mime"]
    if action == "download":
        audit("download", entry["id"])
    elif action == "poster" or (entry["kind"] == "image" and record["poster_size"]):
        suffix, size, mime = ".jpg", record["poster_size"], "image/jpeg"
    elif record["play_size"]:
        suffix, size = ".play", record["play_size"]
        mime = "audio/mp4" if entry["kind"] in ("voice", "audio") else "video/mp4"
    require(size, "文件尚未就绪", 404)
    client = storage(record["location"])
    start, stop = 0, size
    partial = "Range" in request.headers and "If-Range" not in request.headers
    if partial:
        interval = request.range.range_for_length(size) if request.range else None
        if not interval:
            return Response(status=416, headers={"Content-Range": f"bytes */{size}"})
        start, stop = interval
    resp = Response(status=206 if partial else 200, mimetype=mime)
    resp.headers["Accept-Ranges"] = "bytes"
    resp.content_length = stop - start
    if partial:
        resp.headers["Content-Range"] = f"bytes {start}-{stop - 1}/{size}"
    if action == "download":
        name = quote(entry["filename"], safe="")
        resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{name}"
    if request.method != "HEAD":
        key = object_key(record["file_key"], suffix)
        stream = client.open_stream(key, start, stop - 1) if partial else client.open_stream(key)
        resp.response = iter(lambda: stream.read(128 * 1024), b"")
        resp.call_on_close(stream.close)
    return resp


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
    remote = one("SELECT * FROM oss_media WHERE file_key=?", (key,))
    if remote:
        return remote_media(entry, remote, action)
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
