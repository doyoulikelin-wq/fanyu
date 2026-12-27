"""Validate upload contents and create browser-friendly derivatives."""

import subprocess
from contextlib import contextmanager, nullcontext
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO

import av
import imageio_ffmpeg
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()

IMAGES = {
    "JPEG": ("jpg", "image/jpeg"),
    "PNG": ("png", "image/png"),
    "GIF": ("gif", "image/gif"),
    "WEBP": ("webp", "image/webp"),
    "HEIF": ("heic", "image/heic"),
    "AVIF": ("avif", "image/avif"),
}
AUDIO = {
    "mp3": ("mp3", "audio/mpeg"),
    "aac": ("aac", "audio/aac"),
    "wav": ("wav", "audio/wav"),
    "ogg": ("ogg", "audio/ogg"),
    "flac": ("flac", "audio/flac"),
}
FORMATS = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm," + ",".join(AUDIO)
IMAGE_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"avis"}


def inspect_media(src: Path | BinaryIO, kind: str) -> dict:
    """Use content, not the browser's filename or Content-Type, for type and metadata."""
    if isinstance(src, Path) and (not src.is_file() or src.is_symlink()):
        raise ValueError("找不到上传文件，请重新上传")
    if kind == "image":
        try:
            with Image.open(src, formats=list(IMAGES)) as image:
                ext, mime = IMAGES[image.format]
                width, height = image.size
                if width * height > Image.MAX_IMAGE_PIXELS:
                    raise ValueError("图片尺寸过大，请缩小后上传")
                if image.getexif().get(274) in (5, 6, 7, 8):
                    width, height = height, width
                image.load()
                return dict(
                    mime=mime, ext=ext, width=width, height=height, duration=0, transcode=False
                )
        except (
            OSError,
            SyntaxError,
            Image.DecompressionBombError,
            RuntimeError,
            ValueError,
        ) as exc:
            raise ValueError("图片无法读取，请使用清晰、完整的 JPG、PNG、HEIC 等图片") from exc
    if kind not in ("audio", "voice", "video", "work"):
        raise ValueError("不支持的素材类型")

    video = kind in ("video", "work")
    # Only container formats, no playlist demuxers, device protocols or remote references.
    options = {"format_whitelist": FORMATS, "protocol_whitelist": "file"}
    try:
        with (src.open("rb") if isinstance(src, Path) else nullcontext(src)) as file:
            header = file.read(128)
            # The MOV demuxer also opens HEIC/AVIF as one-frame video streams.
            if header[4:8] == b"ftyp" and header[8:12] in IMAGE_BRANDS:
                raise ValueError("这是图片，请从图片入口上传")
            file.seek(0)
            with av.open(file, options=options) as container:
                fmt = container.format.name.split(",")[0]
                picture = next(
                    (
                        s
                        for s in container.streams.video
                        if not s.disposition & av.stream.Disposition.attached_pic
                    ),
                    None,
                )
                sound = next(iter(container.streams.audio), None)
                if video != bool(picture) or not (picture or sound):
                    raise ValueError("请选择视频文件" if video else "请选择音频文件或重新录音")
                stream = picture or sound
                stream.codec_context.thread_count = 2
                frame = next(container.decode(stream))
                width = height = 0
                if video:
                    width, height = frame.width, frame.height
                    if frame.rotation % 180:
                        width, height = height, width
                duration = max(0, (container.duration or 0) / av.time_base)
                # MediaRecorder's live WebM omits duration. Read encoded packet timestamps only.
                if not duration and fmt == "matroska" and not video:
                    for packet in container.demux(stream):
                        if packet.pts is not None:
                            duration = max(
                                duration, float((packet.pts + packet.duration) * packet.time_base)
                            )
                if fmt == "mov":
                    if video and header[8:12] == b"qt  ":
                        ext, mime = "mov", "video/quicktime"
                    else:
                        ext, mime = ("mp4", "video/mp4") if video else ("m4a", "audio/mp4")
                elif fmt == "matroska":
                    if b"webm" in header:
                        ext, mime = "webm", "video/webm" if video else "audio/webm"
                    else:
                        ext, mime = (
                            ("mkv", "video/x-matroska") if video else ("mka", "audio/x-matroska")
                        )
                elif fmt in AUDIO and not video:
                    ext, mime = AUDIO[fmt]
                    if fmt == "ogg" and sound.name == "opus":
                        ext = "opus"
                else:
                    raise ValueError("暂不支持此文件，请换用 MP4、M4A 或 MP3")
                if video:
                    direct = (
                        ext == "mp4"
                        and picture.name == "h264"
                        and frame.format.name == "yuv420p"
                        and (not sound or sound.name == "aac")
                    )
                else:
                    direct = (
                        (ext == "mp3" and sound.name.startswith("mp3"))
                        or (ext == "m4a" and sound.name == "aac")
                        or (ext == "wav" and sound.name == "pcm_s16le")
                    )
                return dict(
                    mime=mime,
                    ext=ext,
                    width=width,
                    height=height,
                    duration=duration,
                    transcode=not direct,
                )
    except (av.error.FFmpegError, StopIteration, OSError, EOFError) as exc:
        raise ValueError("音视频文件无法读取，请检查文件格式和完整性") from exc


@contextmanager
def _output(destination: Path):
    with NamedTemporaryFile(dir=destination.parent, delete=False) as file:
        temp = Path(file.name)
    try:
        yield temp
        temp.replace(destination)
    finally:
        temp.unlink(missing_ok=True)


def _render(src: Path, dst: Path, args: list[str]):
    with _output(dst) as temp:
        subprocess.run(
            [
                imageio_ffmpeg.get_ffmpeg_exe(),
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-threads",
                "2",
                "-filter_threads",
                "2",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                FORMATS,
                "-i",
                str(src),
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                *args,
                str(temp),
            ],
            check=True,
        )
        if not temp.stat().st_size:
            raise ValueError("没有可用的预览画面或音频")


def make_preview(src: Path, kind: str, info: dict, poster: Path, playable: Path) -> None:
    if kind == "image":
        with Image.open(src, formats=list(IMAGES)) as image, _output(poster) as temp:
            image.thumbnail((1440, 1440), Image.Resampling.LANCZOS)
            ImageOps.exif_transpose(image).convert("RGB").save(temp, "JPEG", quality=87)
        return

    video = kind in ("video", "work")
    if video:
        _render(
            src,
            poster,
            [
                "-map",
                "0:V:0",
                "-frames:v",
                "1",
                "-vf",
                "scale=w='min(960,iw)':h='min(960,ih)':force_original_aspect_ratio=decrease",
                "-c:v",
                "mjpeg",
                "-q:v",
                "3",
                "-f",
                "image2",
                "-update",
                "1",
            ],
        )
    if not info["transcode"]:
        return
    args = ["-map", "0:a:0"]
    if video:
        args = [
            "-map",
            "0:V:0",
            "-map",
            "0:a:0?",
            "-vf",
            "scale=w='min(1280,iw)':h='min(1280,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
        ]
    _render(
        src,
        playable,
        [
            *args,
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
        ],
    )
