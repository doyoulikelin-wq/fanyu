"""Prepare private, re-encoded review copies before a cross-site transfer."""

import filecmp
from pathlib import Path

from PIL import Image, ImageOps

from .media import IMAGES, _output, _render, inspect_media


def _photo(src: Path, out: Path) -> None:
    with Image.open(src, formats=list(IMAGES)) as image:
        if image.width * image.height > Image.MAX_IMAGE_PIXELS:
            raise ValueError("图片尺寸过大")
        image.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        rgb = ImageOps.exif_transpose(image).convert("RGB")
        rgb.info.clear()
        rgb.save(out, "JPEG", quality=78, progressive=True, optimize=True)
        # A tiny, flat JPEG may have been saved with exactly these parameters.
        if filecmp.cmp(src, out, shallow=False):
            rgb.save(out, "JPEG", quality=70, progressive=False)


def _transcode(src: Path, kind: str, out: Path) -> None:
    video = kind == "video"
    args = ["-map", "0:a:0"]
    if video:
        args = [
            "-map",
            "0:V:0",
            "-map",
            "0:a:0?",
            "-vf",
            "scale=w='min(720,iw)':h='min(720,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-c:v",
            "libx264",
            "-threads",
            "2",
            "-preset",
            "veryfast",
            "-pix_fmt",
            "yuv420p",
            "-b:v",
            "760k",
            "-maxrate",
            "900k",
            "-bufsize",
            "1600k",
        ]
    # _render restricts inputs to local files and supported containers, drops metadata
    # and chapters, and only publishes a successfully encoded, non-empty file.
    _render(
        src,
        out,
        [
            "-xerror",
            "-map_metadata:s",
            "-1",
            *args,
            "-c:a",
            "aac",
            "-b:a",
            "40k" if kind == "voice" else "64k",
            "-ac",
            "1" if kind == "voice" else "2",
            "-ar",
            "44100",
            "-movflags",
            "+faststart",
            "-f",
            "mp4" if video else "ipod",
        ],
    )


def build_preview(src: Path, kind: str, dest: Path) -> None:
    """Atomically publish a JPEG, MP4 or M4A. Never substitute the source on error."""
    if kind not in ("image", "video", "audio", "voice"):
        raise ValueError("不支持的预览类型")
    if (
        src.is_symlink()
        or not src.is_file()
        or dest.is_symlink()
        or (dest.exists() and src.samefile(dest))
    ):
        raise ValueError("预览文件路径无效")
    with _output(dest) as temp:
        if kind == "image":
            _photo(src, temp)
        else:
            inspect_media(src, kind)
            _transcode(src, kind, temp)
        if not temp.stat().st_size or filecmp.cmp(src, temp, shallow=False):
            raise ValueError("未生成独立预览文件")
        info = inspect_media(temp, kind)
        expected = {"image": "jpg", "video": "mp4", "voice": "m4a", "audio": "m4a"}
        if info["ext"] != expected[kind] or info["transcode"]:
            raise ValueError("生成的预览格式无效")
