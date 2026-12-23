"""Assemble local product shots and voiced sentences into a vertical review cut."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import imageio_ffmpeg
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

FPS = 30
RATE = 48000
SIZE = (1080, 1920)


def _font_path(requested):
    configured = requested or os.environ.get("FY_FONT")
    paths = (
        [configured]
        if configured
        else [
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            str(Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/msyhbd.ttc"),
            "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        ]
    )
    for path in paths:
        if Path(path).expanduser().is_file():
            return str(Path(path).expanduser())
    raise ValueError("请安装中文字体，或用 FY_FONT 指定中文字体文件")


def _run(*args, stdout=subprocess.DEVNULL):
    result = subprocess.run(
        [
            imageio_ffmpeg.get_ffmpeg_exe(),
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            *map(str, args),
        ],
        stdout=stdout,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()[-500:]
        raise ValueError(f"媒体合成失败，请检查素材格式和文件完整性。{detail}")


def _pages(text, font):
    """Break at natural punctuation when possible, up to two lines per caption."""
    remaining = " ".join(text.split())
    if not remaining:
        raise ValueError("每个镜头需填写对应的旁白字幕")
    lines = []
    punctuation = " ，、。？！；：,.!?;:"
    while remaining:
        n = 1
        while n < len(remaining) and font.getlength(remaining[: n + 1]) <= 830:
            n += 1
        if n < len(remaining):
            end = next(
                (
                    i
                    for i in range(n, max(1, n // 3), -1)
                    if remaining[i - 1] in punctuation
                ),
                0,
            )
            if end:
                n = end
            elif remaining[n] in punctuation:
                n = max(1, n - 1)
        lines.append(remaining[:n].strip())
        remaining = remaining[n:].lstrip()
    if len(lines) >= 3 and len(lines) % 2 and len(lines[-1]) <= 3:
        # Avoid flashing just the final character and punctuation on a new page.
        joined = lines[-2] + lines[-1]
        split = len(joined) // 2
        lines[-2:] = [joined[:split], joined[split:]]
    return ["\n".join(lines[i : i + 2]) for i in range(0, len(lines), 2)]


def _card(path, title, caption, font_file, font):
    layer = Image.new("RGBA", SIZE)
    draw = ImageDraw.Draw(layer)
    if title:
        for y in range(425):
            draw.line((0, y, 1080, y), fill=(5, 15, 26, int(185 * (1 - y / 425))))
        title_font = ImageFont.truetype(font_file, 58)
        width = title_font.getlength(title)
        if width > 640:
            title_font = ImageFont.truetype(font_file, max(1, int(58 * 640 / width)))
            if title_font.size < 30:
                raise ValueError("镜头标题过长，请缩短至 20 个汉字以内")
        draw.rounded_rectangle((72, 162, 82, 218), radius=5, fill="#73CEFF")
        draw.text(
            (105, 190),
            title,
            font=title_font,
            fill="white",
            anchor="lm",
            stroke_width=1,
            stroke_fill="white",
        )
    draw.rounded_rectangle(
        (787, 155, 993, 225),
        radius=35,
        fill=(8, 24, 49, 185),
        outline=(210, 232, 255, 145),
        width=2,
    )
    draw.text(
        (890, 190),
        "AI 生成",
        font=ImageFont.truetype(font_file, 38),
        anchor="mm",
        fill="white",
    )
    # Keep both lines above mobile playback controls and clear of the right-hand action rail.
    width = max(font.getlength(line) for line in caption.splitlines())
    x, y = 500, 1512
    half_w, half_h = round(width / 2) + 36, 99 if "\n" in caption else 62
    draw.rounded_rectangle(
        (x - half_w, y - half_h, x + half_w, y + half_h),
        radius=30,
        fill=(7, 15, 31, 215),
    )
    draw.multiline_text(
        (x, y),
        caption,
        font=font,
        fill="white",
        anchor="mm",
        align="center",
        spacing=17,
        stroke_width=1,
        stroke_fill="white",
    )
    layer.save(path)


def _clip(scene, folder, frames, font_file, output):
    visual = Path(scene["visual"])
    # Decode stills with their orientation metadata, then feed one constant frame to FFmpeg.
    try:
        image = Image.open(visual)
    except UnidentifiedImageError:
        image = None
    if image is not None:
        with image:
            visual = folder / "still.png"
            ImageOps.exif_transpose(image).convert("RGB").save(visual)
        inputs = ["-loop", "1", "-framerate", FPS]
    else:
        inputs = [] if scene.get("avatar") else ["-stream_loop", "-1"]
    inputs += ["-i", visual]
    filters = [
        # Portraits fill the frame. Keep wide product shots clear of the subtitles.
        (
            f"[0:v:0]setpts=PTS-STARTPTS,fps={FPS},tpad=stop_mode=clone:stop={frames},"
            f"trim=end_frame={frames},split[bg][fg]"
        ),
        (
            "[bg]scale=144:256:force_original_aspect_ratio=increase,crop=144:256,"
            "setsar=1,gblur=sigma=11,eq=brightness=-0.27:contrast=0.6:saturation=0.65,scale=1080:1920[base]"
        ),
        (
            "[fg]scale='trunc(min(1080,if(between(dar,0.50,0.68),1920,1100)*dar)/2)*2':"
            "'trunc(min(if(between(dar,0.50,0.68),1920,1100),1080/dar)/2)*2',setsar=1[shot]"
        ),
        "[base][shot]overlay=(W-w)/2:'if(gt(h,1370),(H-h)/2,830-h/2)'[lay0]",
    ]
    font = ImageFont.truetype(font_file, 62)
    pages = _pages(scene["text"], font)
    total = sum(len(p) for p in pages)
    chars = start = 0
    for i, caption in enumerate(pages, 1):
        card = folder / f"caption{i}.png"
        _card(
            card, " ".join((scene.get("title") or "").split()), caption, font_file, font
        )
        inputs += ["-i", card]
        chars += len(caption)
        end = round(chars * frames / total)
        if end <= start:
            raise ValueError("字幕过长，请核对本句配音时长")
        filters.append(
            f"[lay{i - 1}][{i}:v]overlay=enable='between(n,{start},{end - 1})'[lay{i}]"
        )
        start = end
    _run(
        *inputs,
        "-filter_complex",
        ";".join(filters),
        "-map",
        f"[lay{len(pages)}]",
        "-an",
        "-frames:v",
        frames,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "veryfast",
        "-crf",
        18,
        output,
    )


def render(scenes: list[dict], output: Path, *, font_path: str | None = None) -> Path:
    """Each scene supplies visual, audio (WAV), text, optional title and avatar flag."""
    output = Path(output)
    if not scenes or output.suffix.lower() != ".mp4":
        raise ValueError("请提供至少一组镜头并指定 .mp4 输出文件")
    if output.exists():
        raise FileExistsError("成片文件已存在，请更换文件名")
    font_file = _font_path(font_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as tmp:
        folder = Path(tmp)
        samples = folder / "voice.pcm"
        clips = folder / "shots.txt"
        done = 0
        with samples.open("wb") as sound, clips.open("w", encoding="ascii") as playlist:
            for i, scene in enumerate(scenes):
                _run(
                    "-i",
                    scene["audio"],
                    "-map",
                    "0:a:0",
                    "-ac",
                    1,
                    "-ar",
                    RATE,
                    "-f",
                    "s16le",
                    "pipe:1",
                    stdout=sound,
                )
                # Round cumulative timestamps so individual rounding errors cannot accumulate.
                end = round(sound.tell() * FPS / (2 * RATE))
                if end <= done:
                    raise ValueError(f"第 {i + 1} 句无有效配音")
                clip = folder / f"{i}.mp4"
                _clip(scene, folder, end - done, font_file, clip)
                playlist.write(f"file '{clip.name}'\n")
                done = end
        final = folder / "final.mp4"
        _run(
            "-f",
            "concat",
            "-i",
            clips,
            "-f",
            "s16le",
            "-ac",
            1,
            "-ar",
            RATE,
            "-i",
            samples,
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            final,
        )
        final.rename(output)
    return output
