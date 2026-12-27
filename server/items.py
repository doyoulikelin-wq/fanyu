import re
import time
from urllib.parse import urlsplit

from flask import Blueprint, current_app, g, request

from .common import Problem, admin, data, field, page_args, require, web_only
from .db import audit, now, one, query, run, transaction

bp = Blueprint("items", __name__)
MEDIA = ("image", "voice", "audio", "video")
NOTES = ("idea", "douyin")
USAGES = {
    "image": {"形象合成", "画面"},
    "voice": {"声音复刻", "原声"},
    "video": {"形象合成", "声音复刻", "原声", "画面"},
    "audio": {"配乐", "声音复刻", "原声"},
    "idea": {"灵感"},
    "douyin": {"灵感"},
}
SYNTH = {"形象合成", "声音复刻"}
TERMS = {
    "reference": "仅供团队内部查看和选材参考，不用于成片",
    "production": "允许方育团队下载、剪辑原素材用于营销视频，不含形象合成或声音复刻",
    "synthesis": "允许方育团队下载、剪辑并使用本人形象或声音合成营销视频",
}
# Re-evaluate each link against the owner's current permission, including disabled accounts.
BLOCKED = """EXISTS(SELECT 1 FROM sources s JOIN items m ON m.id=s.source_id
   JOIN users owner ON owner.id=m.user_id WHERE s.work_id=i.id AND (
   owner.active=0 OR EXISTS(SELECT 1 FROM fy_visibility v WHERE v.item_id=m.id AND v.withdrawn)
   OR (s.usage!='灵感' AND m.consent='reference') OR
   (s.usage IN ('形象合成','声音复刻') AND m.consent!='synthesis')))"""
PARTICIPANT = """(i.user_id=? OR i.id IN (SELECT s.work_id FROM items a JOIN sources s
    ON s.source_id=a.id WHERE a.user_id=?))"""
SYNC_SOURCE = "CASE WHEN json_valid(i.media_info) THEN json_extract(i.media_info,'$.sync_preview_source') END"
WITHDRAWN = "EXISTS(SELECT 1 FROM fy_visibility v WHERE v.item_id=i.id AND v.withdrawn)"
COLUMNS = f"""i.id,i.code,i.user_id,u.name owner_name,u.department,i.kind,i.title,i.body,i.tags,i.url,
    i.ai_text,i.ai_status,i.consent,i.filename,i.mime,i.size,i.duration,i.width,i.height,i.preview_status,i.created_at,
    {SYNC_SOURCE} sync_preview_source,
    i.views,i.external_views,i.external_at,
    (SELECT count(*) FROM sources WHERE work_id=i.id) source_count,
    (SELECT count(DISTINCT work_id) FROM sources WHERE source_id=i.id) work_count,
    {WITHDRAWN} withdrawn,(NOT u.active OR {WITHDRAWN} OR {BLOCKED}) restricted"""
JOIN = " FROM items i JOIN users u ON u.id=i.user_id "


def format_row(row):
    item = dict(row)
    source = item.pop("sync_preview_source", None)
    if source:
        item["preview_only"] = True
        item["source_code"] = f"{item['code'][0]}{source:06d}"
    item["withdrawn"] = bool(item["withdrawn"])
    item["restricted"] = bool(item["restricted"])
    item["poster"] = (
        item["kind"] in ("image", "video", "work")
        and item["preview_status"] == "ready"
        and not item["restricted"]
    )
    if item["restricted"] and item["kind"] == "work":
        item["url"] = ""
    return item


def get_item(iid):
    require(0 < iid < 2**63, "未找到这条内容", 404)
    record = one("SELECT " + COLUMNS + JOIN + "WHERE i.id=?", (iid,))
    require(record, "未找到这条内容", 404)
    if record["sync_preview_source"] and not g.get("federated"):
        admin()
    uid = g.user["id"]
    source_admin = record["sync_preview_source"] and g.get("source_admin")
    if g.user["role"] != "admin" and not source_admin and uid != record["user_id"]:
        require(
            record["kind"] == "work"
            and one(
                "SELECT 1 FROM sources s JOIN items a ON a.id=s.source_id WHERE s.work_id=? AND a.user_id=?",
                (iid, uid),
            ),
            "未找到这条内容",
            404,
        )
    return format_row(record)


def detail(iid):
    obj = get_item(iid)
    obj["sources"] = []
    obj["works"] = []
    if obj["kind"] == "work":
        sql = (
            "SELECT "
            + COLUMNS
            + ",link.usage"
            + JOIN
            + "JOIN sources link ON link.source_id=i.id WHERE link.work_id=?"
        )
        args = [iid]
        if g.user["role"] != "admin" and not (obj.get("preview_only") and g.get("source_admin")):
            sql += " AND i.user_id=?"
            args.append(g.user["id"])
        obj["sources"] = [format_row(r) for r in query(sql + " ORDER BY link.rowid", args)]
    else:
        obj["works"] = [
            format_row(r)
            for r in query(
                "SELECT "
                + COLUMNS
                + ",link.usage"
                + JOIN
                + "JOIN sources link ON link.work_id=i.id WHERE link.source_id=? ORDER BY i.id DESC",
                (iid,),
            )
        ]
    return obj


def parse_url(text, douyin=False):
    if not text and not douyin:
        return ""
    # Share messages often contain text, punctuation and a shortened URL.
    for url in re.findall(r"https?://[a-zA-Z0-9._~%:/?#@!$&'()*+,;=\-]+", text, flags=re.I):
        url = url.rstrip(".,!;)'")
        try:
            parts = urlsplit(url)
            host = parts.hostname
            port = parts.port
        except ValueError:
            continue
        if not host or parts.username is not None or len(url) > 2048:
            continue
        if douyin and (
            not (host.endswith(".douyin.com") or host == "douyin.com")
            or not parts.path.strip("/")
            or port not in (None, 80, 443)
        ):
            continue
        return url
    raise Problem(
        "请粘贴有效的抖音视频分享链接" if douyin else "请填写完整的 http 或 https 发布链接"
    )


def common_fields(obj):
    return {
        "title": field(obj, "title", 120),
        "body": field(obj, "body", 5000),
        "tags": field(obj, "tags", 300),
    }


def external(obj):
    count = obj.get("external_views")
    require(count is None or (type(count) is int and 0 <= count <= 10**14), "播放量请填写非负整数")
    return {"external_views": count, "external_at": now() if count is not None else None}


def validate_sources(sources):
    require(isinstance(sources, list) and 1 <= len(sources) <= 200, "请选择 1 至 200 个来源")
    seen = set()
    for s in sources:
        require(
            isinstance(s, dict) and type(s.get("id")) is int and 0 < s["id"] < 2**63, "来源编号有误"
        )
        usage = field(s, "usage", 10, True)
        sid = s["id"]
        require((sid, usage) not in seen, "请勿重复添加同一素材的同一种用途")
        seen.add((sid, usage))
        entry = one(
            f"SELECT i.kind,i.consent,i.code,u.active,{SYNC_SOURCE} AS preview_source,{WITHDRAWN} withdrawn"
            + JOIN + "WHERE i.id=?", (sid,)
        )
        require(entry and entry["active"], "此来源不存在或所属账号已停用")
        require(not entry["preview_source"], "国内站预览仅供查看", 403)
        require(not entry["withdrawn"], "已下架素材不能用作来源", 403)
        require(
            usage in USAGES.get(entry["kind"], ()), "素材类型与用途不匹配，请检查 " + entry["code"]
        )
        if usage != "灵感":
            require(
                entry["consent"] != "reference",
                "仅允许内部参考，无法用于成片 · " + entry["code"],
                403,
            )
        if usage in SYNTH:
            require(entry["consent"] == "synthesis", "尚未获得合成授权 · " + entry["code"], 403)
    return [{"id": s["id"], "usage": s["usage"].strip()} for s in sources]


def set_sources(iid, sources):
    run("DELETE FROM sources WHERE work_id=?", (iid,))
    for source in sources:
        run(
            "INSERT INTO sources(work_id,source_id,usage) VALUES(?,?,?)",
            (iid, source["id"], source["usage"]),
        )


def record_consent(iid, consent):
    run(
        "INSERT INTO rights_history(item_id,user_id,consent,terms,created_at) VALUES(?,?,?,?,?)",
        (iid, g.user["id"], consent, TERMS[consent], now()),
    )


@bp.get("/items/<int:iid>")
def read_item(iid):
    return detail(iid)


@bp.get("/items")
def listing():
    page, limit = page_args()
    kind = request.args.get("kind", "all")
    uid = request.args.get("user_id", type=int)
    term = field(request.args, "q", 120)
    filters = []
    params = []
    if g.get("source_admin"):
        filters.append(f"({SYNC_SOURCE}) IS NOT NULL")
    elif g.user["role"] != "admin":
        require(uid is None or uid == g.user["id"], "无权查看他人资料", 403)
        uid = g.user["id"]
        if not g.get("federated"):
            filters.append(f"({SYNC_SOURCE}) IS NULL")
    if uid is not None:
        require(0 < uid < 2**63, "员工编号有误")
        filters.append(PARTICIPANT)
        params.extend([uid, uid])
    if kind == "submissions":
        filters.append("i.kind!='work'")
    elif kind == "media":
        filters.append("i.kind IN ('image','voice','video','audio')")
    elif kind == "inspiration":
        filters.append("i.kind IN ('idea','douyin')")
    elif kind != "all":
        require(kind in (*MEDIA, *NOTES, "work"), "分类不存在")
        filters.append("i.kind=?")
        params.append(kind)
    for word in term.split()[:8]:
        if len(word) >= 3:
            match = "i.id IN (SELECT rowid FROM search WHERE search MATCH ?)"
            params.append('"' + word.replace('"', '""') + '"')
        else:
            match = "instr(lower(i.code||' '||i.title||' '||i.tags||' '||i.body||' '||i.url||' '||i.filename||' '||i.ai_text),?)"
            params.append(word.lower())
        if (g.user["role"] == "admin" or g.get("federated")) and re.fullmatch(r"[MIDWmidw][0-9]{1,18}", word):
            match = f"({match} OR (substr(i.code,1,1)=? AND ({SYNC_SOURCE})=?))"
            params.extend([word[0].upper(), int(word[1:])])
        owner = "instr(lower(u.name||' '||u.department),?)"
        params.append(word.lower())
        if g.user["role"] == "admin":
            owner += " OR i.id IN (SELECT l.work_id FROM sources l JOIN items a ON a.id=l.source_id JOIN users z ON a.user_id=z.id WHERE instr(lower(z.name||' '||a.code),?))"
            params.append(word.lower())
        filters.append(f"({match} OR {owner})")
    where = ("WHERE " + " AND ".join(filters)) if filters else ""
    total = one("SELECT COUNT(*)" + JOIN + where, params)[0]
    records = query(
        "SELECT " + COLUMNS + JOIN + where + " ORDER BY i.id DESC LIMIT ? OFFSET ?",
        (*params, limit, (page - 1) * limit),
    )
    return {"items": [format_row(r) for r in records], "total": total, "page": page, "limit": limit}


@bp.post("/notes")
def add_note():
    obj = data()
    kind = field(obj, "kind", 15, True)
    require(kind in NOTES, "请选择创意或抖音推荐")
    values = common_fields(obj)
    url = ""
    if kind == "douyin":
        share = field(obj, "url", 5000, True)
        url = parse_url(share, True)
        if not values["title"] and share != url:
            caption = share.partition(url)[0].strip()
            if "复制打开抖音" in caption:
                caption = caption.split("复制打开抖音", 1)[1].lstrip(" ，,。")
            if caption and not caption.startswith(("看看", "打开抖音")):
                values["title"] = caption[:48]
    else:
        require(values["body"], "写下你的想法后再提交")
    title = values["title"] or values["body"].split("\n")[0][:42] or "抖音推荐"
    with transaction():
        iid = run(
            "INSERT INTO items(user_id,kind,title,body,tags,url,created_at) VALUES(?,?,?,?,?,?,?)",
            (g.user["id"], kind, title, values["body"], values["tags"], url, now()),
        ).lastrowid
        audit("submit", iid)
    return detail(iid)


@bp.patch("/items/<int:iid>")
def update(iid):
    obj = data()
    with transaction():
        entry = get_item(iid)
        require(not entry.get("preview_only"), "请在国内站修改素材", 403)
        kind = entry["kind"]
        if kind == "work":
            admin()
        require(g.user["role"] == "admin" or entry["user_id"] == g.user["id"], "无权修改", 403)
        allowed = {"title", "body", "tags"}
        fields = {k: v for k, v in common_fields(obj).items() if k in obj}
        require("title" not in fields or fields["title"], "标题不能为空")
        require(kind != "idea" or "body" not in fields or fields["body"], "创意内容不能为空")
        if kind in MEDIA:
            allowed.update(("consent", "ai_text"))
            if "ai_text" in obj:
                fields["ai_text"] = field(obj, "ai_text", 4000)
                fields["ai_status"] = "ready"
            if "consent" in obj:
                web_only()
                require(entry["user_id"] == g.user["id"], "仅上传者可变更授权", 403)
                mode = field(obj, "consent", 20)
                require(mode in TERMS, "授权方式无效")
                fields["consent"] = mode
                if mode != entry["consent"]:
                    record_consent(iid, mode)
        if kind == "work":
            allowed.update(("url", "external_views", "sources"))
            if "sources" in obj:
                set_sources(iid, validate_sources(obj["sources"]))
            if "external_views" in obj:
                fields.update(external(obj))
        if kind == "douyin":
            allowed.add("url")
        if "url" in obj and kind in ("work", "douyin"):
            fields["url"] = parse_url(field(obj, "url", 5000), kind == "douyin")
        require(obj and set(obj) <= allowed, "不支持修改此字段")
        if fields:
            run(
                "UPDATE items SET " + ",".join(f"{k}=?" for k in fields) + " WHERE id=?",
                (*fields.values(), iid),
            )
        audit("update:" + ",".join(sorted(obj)), iid)
    return detail(iid)


@bp.post("/items/<int:iid>/visibility")
def visibility(iid):
    web_only()
    require(current_app.config.get("FY_SITE") == "source", "请到小捷站操作", 403)
    value = data().get("withdrawn")
    require(type(value) is bool, "请指定是否下架")
    with transaction():
        entry = get_item(iid)
        require(not entry.get("preview_only"), "不能下架镜像", 403)
        require(g.user["role"] == "admin" or entry["user_id"] == g.user["id"], "无权操作", 403)
        if entry["withdrawn"] != value:
            run("""INSERT INTO fy_visibility(item_id,withdrawn,revision) VALUES(?,?,1)
                   ON CONFLICT(item_id) DO UPDATE SET withdrawn=excluded.withdrawn,revision=revision+1""",
                (iid, int(value)))
            audit("withdraw" if value else "restore", iid)
    return detail(iid)


@bp.post("/items/<int:iid>/play")
def play(iid):
    web_only()
    uid = g.user["id"]
    with transaction():
        work = get_item(iid)
        require(work["kind"] == "work" and not work["restricted"], "当前不可播放", 403)
        if work.get("preview_only"):
            return {"views": work["views"]}
        second = int(time.time())
        previous = one(
            "SELECT 1 FROM plays WHERE work_id=? AND viewer_id=? AND played_at>? LIMIT 1",
            (iid, uid, second - 1800),
        )
        if not previous:
            run("INSERT INTO plays(work_id,viewer_id,played_at) VALUES(?,?,?)", (iid, uid, second))
            run("UPDATE items SET views=views+1 WHERE id=?", (iid,))
        return {"views": work["views"] + int(not previous)}


@bp.get("/stats")
def stats():
    admin()
    result = {"media": 0, "idea": 0, "douyin": 0, "work": 0}
    for kind, count in query("SELECT kind,count(*) FROM items GROUP BY kind"):
        result["media" if kind in MEDIA else kind] += count
    result.update(
        dict(
            one("""SELECT coalesce(sum(views),0) views, coalesce(sum(external_views),0) external_views,
                  count(external_views) external_count FROM items WHERE kind='work'""")
        )
    )
    result["employees"] = one("SELECT count(*) FROM users WHERE role='employee' AND active")[0]
    return result


@bp.post("/items/<int:iid>/recognize")
def recognize(iid):
    item = get_item(iid)
    require(not item.get("preview_only"), "国内站预览仅供查看", 403)
    require(item["kind"] in MEDIA and not item["restricted"], "当前不可识别", 403)
    run("UPDATE items SET ai_status='pending' WHERE id=? AND ai_status='failed'", (iid,))
    return detail(iid)
