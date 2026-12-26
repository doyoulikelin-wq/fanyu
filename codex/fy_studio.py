"""Website-backed scripts, voice previews, local review cuts and provenance."""

import hashlib
import json
import math
import os
import platform
import re
import subprocess
import sys
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

import imageio_ffmpeg
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

import fy_mcp as site
from fy_render import render

register_heif_opener()
BASE = Path(__file__).resolve().parent
MODELS = (
    BASE / "模型"
    if (BASE / "模型").is_dir()
    else Path.home() / ".cache/fangyu-studio/models"
)
ENGINE = (
    "mlx" if sys.platform == "darwin" and platform.machine() == "arm64" else "torch"
)
FOLDER = BASE / "作品"
WORK = BASE / "稿件"
DEMO = BASE / "演示"
VOICE = BASE / ".venv-voice"
AVATAR = BASE / ".venv-avatar"


def python_in(folder):
    return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def stamp(value):
    return hashlib.sha256(compact(value).encode()).hexdigest()[:16]


def file_digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def name_ok(name):
    require(
        isinstance(name, str) and re.fullmatch(r"[\w\-]{1,60}", name),
        "项目名请使用中文、英文、数字、下划线或短横线",
    )


def read(path):
    require(path.is_file(), "找不到文件 " + str(path))
    return json.loads(path.read_text(encoding="utf-8-sig"))


def extract_audio(src, dest, start, seconds):
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    with TemporaryDirectory(dir=dest.parent) as t:
        tmp = Path(t) / "reference.wav"
        args = [
            exe,
            "-nostdin",
            "-loglevel",
            "error",
            "-protocol_whitelist",
            "file",
            "-ss",
            str(start),
            "-i",
            str(src),
            "-map",
            "0:a:0",
            "-t",
            str(seconds),
            "-ac",
            "1",
            "-ar",
            "24000",
            "-c:a",
            "pcm_s16le",
            str(tmp),
        ]
        if subprocess.run(args, capture_output=True, check=False).returncode:
            raise ValueError("参考素材没有可用音轨，请换一段清晰的人声录音")
        with wave.open(str(tmp), "rb") as w:
            require(
                w.getnframes() >= 3 * w.getframerate(),
                "截取到的样音短于 3 秒，请调整区间",
            )
        tmp.replace(dest)


def run_ai(folder, script, *args):
    python = python_in(folder)
    require(python.is_file(), "请先双击首次安装，补齐对应模型环境")
    result = subprocess.run(
        [str(python), str(BASE / script), *map(str, args)],
        env=dict(os.environ, PYTHONUTF8="1", HF_HUB_OFFLINE="1"),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode:
        if "No Metal device available" in result.stderr:
            raise ValueError(
                "当前会话无法使用 Mac 图形处理器（Metal）。请在本机项目中允许本次制作命令使用图形处理器后重试。"
            )
        text = (result.stderr or result.stdout).strip().splitlines()
        raise ValueError(
            "本地生成失败，请检查安装或输入素材。" + (text[-1][:350] if text else "")
        )


def item_id(value):
    if isinstance(value, str) and re.fullmatch(r"[MIDW]?\d+", value):
        return int(value.lstrip("MIDW"))
    require(type(value) is int and value > 0, "素材编号应为数字或站内编号")
    return value


def useful(item, usage):
    require(not item.get("restricted"), f"{item['code']} 已暂停使用")
    if usage == "灵感":
        require(item["kind"] in ("idea", "douyin"), "灵感只能选择创意或抖音推荐")
        return
    kinds = ("voice", "audio", "video") if usage == "声音复刻" else ("image", "video")
    require(item["kind"] in kinds, f"{item['code']} 类型不匹配{usage}")
    require(item["consent"] in {"production", "synthesis"}, f"{item['code']} 仅供参考")
    if usage in {"声音复刻", "形象合成"}:
        require(item["consent"] == "synthesis", f"{item['code']} 未获{usage}授权")


def collect(plan, voice_only=False):
    """Refresh each current record before downloading, generating, or saving."""
    items, sources = {}, []

    def add(value, usage):
        uid = item_id(value)
        if uid not in items:
            items[uid] = site.get_item(uid)
        item = items[uid]
        if isinstance(value, str) and not value.isdigit():
            require(value == item["code"], "编号前缀或序号与网站记录不符")
        useful(item, usage)
        link = {"id": uid, "usage": usage}
        if link not in sources:
            sources.append(link)
        return item

    actor = add(plan["voice"]["id"], "声音复刻")
    if not voice_only:
        for shot in plan["shots"]:
            avatar = shot.get("avatar", False)
            visual = add(shot["visual"], "形象合成" if avatar else "画面")
            if avatar:
                require(
                    visual["user_id"] == actor["user_id"],
                    "数字人形象和声音需来自同一位员工",
                )
        for key in plan.get("ideas", []):
            add(key, "灵感")
    return items, sources


def ensure_file(item, cache):
    ext = Path(item["filename"]).suffix.lower()
    require(re.fullmatch(r"\.[a-z0-9]{1,8}", ext), "请核对站内素材扩展名")
    target = cache / (item["code"] + ext)
    if not target.is_file():
        site.download_item(item["id"], str(target.relative_to(site.ROOT)))
    require(
        target.stat().st_size == item["size"], "本地素材长度异常，请更换项目名重新下载"
    )
    if item["kind"] == "image" and ext in {".heic", ".heif", ".avif"}:
        jpg = target.with_suffix(".jpg")
        if not jpg.exists():
            with Image.open(target) as original:
                ImageOps.exif_transpose(original).convert("RGB").save(jpg, quality=96)
        return jpg
    return target


def validate(plan, voice_only):
    require(isinstance(plan, dict), "请检查稿件格式")
    voice = plan["voice"]
    require(
        isinstance(voice["transcript"], str)
        and 2 <= len(voice["transcript"].strip()) <= 300,
        "请提供参考录音所选片段的准确逐字稿",
    )
    start = float(voice.get("start", 0))
    seconds = float(voice.get("seconds", 12))
    require(
        math.isfinite(start) and start >= 0 and 3 <= seconds <= 20,
        "样音区间应为连续 3 至 20 秒",
    )
    require(
        isinstance(plan["shots"], list) and 1 <= len(plan["shots"]) <= 30,
        "一条片支持 1 至 30 个镜头",
    )
    require(
        isinstance(plan["title"], str) and 1 <= len(plan["title"].strip()) <= 90,
        "请填成片标题",
    )
    for shot in plan["shots"]:
        require(
            isinstance(shot["text"], str) and 1 <= len(shot["text"].strip()) <= 52,
            "每个镜头请写一句话，超过 52 字请拆分",
        )
        require(
            isinstance(shot.get("speech", ""), str)
            and 1 <= len(shot.get("speech", shot["text"]).strip()) <= 80,
            "请检查本句的读音稿",
        )
        require(
            type(shot.get("take", 1)) is int and 1 <= shot.get("take", 1) <= 100,
            "重录序号应为 1 到 100",
        )
        speed = shot.get("speed", 1)
        require(
            type(speed) in (int, float) and 0.85 <= speed <= 1.2,
            "语速应在 0.85 到 1.2 之间",
        )
        require(type(shot.get("avatar", False)) is bool, "avatar 只能填 true 或 false")
        if not voice_only:
            require("visual" in shot, "需要为每句指定画面编号")
    return start, seconds


def speech(plan, sample, directory, start, seconds):
    voice = plan["voice"]
    key = stamp([file_digest(sample), voice, ENGINE])
    ref = directory / ("样音-" + key + ".wav")
    if not ref.exists():
        extract_audio(sample, ref, start, seconds)
    pending, audio = {}, []
    for shot in plan["shots"]:
        text = shot.get("speech", shot["text"]).strip()
        seed = shot.get("take", 1) + 113
        path = directory / ("配音-" + stamp([key, text, seed]) + ".wav")
        audio.append(path)
        if not path.exists():
            pending[str(path)] = {"text": text, "seed": seed, "output": str(path)}
    if pending:
        with TemporaryDirectory(dir=directory) as t:
            job = Path(t) / "voice.json"
            write(
                job,
                {
                    "models": str(MODELS),
                    "engine": ENGINE,
                    "reference": str(ref),
                    "reference_text": voice["transcript"].strip(),
                    "lines": list(pending.values()),
                },
            )
            run_ai(VOICE, "fy_voice.py", job)
    for i, shot in enumerate(plan["shots"]):
        speed = shot.get("speed", 1)
        if speed == 1:
            continue
        dest = directory / ("语速-" + stamp([audio[i].name, speed]) + ".wav")
        if not dest.exists():
            with TemporaryDirectory(dir=directory) as t:
                out = Path(t) / "audio.wav"
                result = subprocess.run(
                    [
                        imageio_ffmpeg.get_ffmpeg_exe(),
                        "-nostdin",
                        "-loglevel",
                        "error",
                        "-i",
                        str(audio[i]),
                        "-af",
                        f"atempo={speed}",
                        str(out),
                    ],
                    check=False,
                )
                require(result.returncode == 0, "语速调整失败，请检查本句配音")
                out.replace(dest)
        audio[i] = dest
    return audio


def join_audio(wavs, dest):
    with wave.open(str(dest), "wb") as output:
        output.setparams((1, 2, 24000, 0, "NONE", "uncompressed"))
        for file in wavs:
            with wave.open(str(file), "rb") as source:
                require(source.getparams()[:3] == (1, 2, 24000), "配音采样率不一致")
                output.writeframes(source.readframes(source.getnframes()))


def describe(items, sources):
    return [
        {
            "code": items[s["id"]]["code"],
            "person": items[s["id"]]["owner_name"],
            "usage": s["usage"],
        }
        for s in sources
    ]


def produce(name, action, demo=False, mix=False):
    name_ok(name)
    voice_only = action == "voice"
    plan = read(DEMO / "示例.json" if demo else WORK / (name + ".json"))
    if demo and mix:
        plan["shots"][0].update(avatar=False, visual="抽屉.png")
    start, seconds = validate(plan, voice_only)
    if demo:
        require(action != "save", "演示稿不允许回传")
        items, sources = {}, []
        owner = "虚构导购"
        key = "本机演示"
    else:
        items, sources = collect(plan, voice_only)
        owner = items[item_id(plan["voice"]["id"])]["owner_name"]
        key = "站点-" + stamp([site.api_url(site.API), site.get("me")["user"]["id"]])
    root = FOLDER / key / name
    cache = root / "素材"
    cache.mkdir(parents=True, exist_ok=True)
    site.ROOT = FOLDER.resolve()
    version = stamp(
        [
            plan,
            sources,
            [(i["code"], i["created_at"], i["size"]) for i in items.values()],
        ]
    )
    movie = root / ("审片-" + version + ".mp4")
    manifest = movie.with_suffix(".json")
    if action == "save":
        require(
            manifest.is_file() and movie.is_file(),
            "当前稿尚未生成，或稿件已改动，请先制作审片",
        )
        note = read(manifest)
        require(
            note["sources"] == sources and note["digest"] == file_digest(movie),
            "作品已被改动，请重新核对",
        )
        tag = "FY-" + stamp([version, note["digest"]])
        if "work" in note:
            match = {"id": item_id(note["work"])}
        else:
            matches = site.search_items(kind="work", q=tag)["items"]
            match = next((x for x in matches if x["tags"] == tag), None)
        repeated = bool(match)
        if not match:
            match = site.upload_work(
                str(movie.relative_to(site.ROOT)),
                "【待审】" + plan["title"],
                [site.Source(**s) for s in sources],
                body="AI 合成 · 内部审片\n"
                + "\n".join(s["text"] for s in plan["shots"]),
                tags=tag,
            )
        record = site.get_item(match["id"])
        require(
            record["kind"] == "work"
            and not record["restricted"]
            and {(x["id"], x["usage"]) for x in record["sources"]}
            == {(x["id"], x["usage"]) for x in sources},
            "已提交，请核对网站中的来源或当前授权，勿重复上传",
        )
        note["work"] = record["code"]
        write(manifest, note)
        return {
            "已回存": record["code"],
            "成片库": site.API.removesuffix("/api") + "/#works",
            "说明": "未重复上传" if repeated else "已上传内部审片",
            "来源": describe(items, sources),
        }
    sample = (
        DEMO / "参考音.wav"
        if demo
        else ensure_file(items[item_id(plan["voice"]["id"])], cache)
    )
    wavs = speech(plan, sample, cache, start, seconds)
    preview = root / ("试听-" + stamp([w.name for w in wavs]) + ".wav")
    join_audio(wavs, preview)
    result = {"音色": owner, "试听": str(preview), "来源": describe(items, sources)}
    if voice_only:
        return result
    if not movie.exists() or not manifest.exists():
        require(not movie.exists(), "同名作品缺少来源记录，请换用新项目名")
        scenes = []
        for shot, wav in zip(plan["shots"], wavs):
            visual = (
                (DEMO / shot["visual"])
                if demo
                else ensure_file(items[item_id(shot["visual"])], cache)
            )
            avatar = shot.get("avatar", False)
            if avatar:
                face = cache / (
                    "口型-" + stamp([file_digest(visual), file_digest(wav)]) + ".mp4"
                )
                if not face.exists():
                    run_ai(
                        AVATAR,
                        "fy_avatar.py",
                        "--face",
                        visual,
                        "--audio",
                        wav,
                        "--output",
                        face,
                        "--models",
                        MODELS,
                    )
                visual = face
            scenes.append(
                {
                    "visual": visual,
                    "audio": wav,
                    "avatar": avatar,
                    "text": shot["text"],
                    "title": shot.get("title", ""),
                }
            )
        if not demo:
            collect(plan)
        render(scenes, movie)
        write(
            manifest,
            {
                "title": plan["title"],
                "sources": sources,
                "items": describe(items, sources),
                "script": plan,
                "digest": file_digest(movie),
                "demo": demo,
            },
        )
    result.update({"审片": str(movie), "来源清单": str(manifest)})
    return result
