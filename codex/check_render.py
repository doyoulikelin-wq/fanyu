"""Offline render smoke test with generated shapes, tones and silent shots."""

import itertools
from array import array
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from fy_render import _run, render


def check(folder):
    still = folder / "门店.jpg"
    Image.new("RGB", (800, 400), "#448899").save(still)
    movie = folder / "vertical.mp4"
    _run(
        "-f",
        "lavfi",
        "-i",
        "color=orange:size=360x640:rate=30:duration=0.3",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=1000:duration=0.3",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        movie,
    )
    scenes = []
    for i, (visual, duration, subtitle) in enumerate(
        [
            (
                still,
                1.23,
                "冰箱买回家，门能完全打开吗？先量好预留的位置，再看开门空间。",
            ),
            (movie, 1.15, "别忘了门边的距离。"),
            (movie, 0.30, "记住了吗？"),
        ]
    ):
        audio = folder / f"{i}.wav"
        _run(
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency=440:duration={duration}",
            "-ar",
            "24000",
            "-c:a",
            "pcm_f32le" if i == 1 else "pcm_s16le",
            audio,
        )
        scenes.append(
            {
                "visual": visual,
                "audio": audio,
                "text": subtitle,
                "title": "选购冰箱小贴士",
                "avatar": i == 2,
            }
        )
    out = render(scenes, folder / "合成测试.mp4")
    assert out.read_bytes().index(b"moov") < out.read_bytes().index(b"mdat")
    raw = folder / "frames"
    _run(
        "-i",
        out,
        "-map",
        "0:v",
        "-vf",
        "scale=1:1",
        "-pix_fmt",
        "gray",
        "-f",
        "rawvideo",
        raw,
    )
    assert raw.stat().st_size == round(2.68 * 30), raw.stat().st_size
    voice = folder / "audio"
    _run("-i", out, "-map", "0:a", "-ac", 1, "-ar", "48000", "-f", "s16le", voice)
    assert abs(voice.stat().st_size / 96000 - 2.68) < 0.025
    # The vertical source carries a 1 kHz tone. Only the 440 Hz narration should remain.
    samples = array("h", voice.read_bytes())[72000:96000]
    crossings = sum(a < 0 <= b for a, b in itertools.pairwise(samples))
    assert abs(crossings - 220) <= 2
    for sample in (0.2, 1.8):
        poster = folder / f"sample{sample}.png"
        _run("-ss", sample, "-i", out, "-frames:v", 1, poster)
        with Image.open(poster) as img:
            assert img.size == (1080, 1920)
            red = img.getpixel((540, 820))[0]
            assert (red < 100) if sample < 1 else (red > 200)
    try:
        render(scenes, out)
    except FileExistsError:
        pass
    else:
        raise AssertionError("Expected overwrite protection")
    print("Render OK: portrait, mixed WAV, product loop, avatar, duration, faststart")


if __name__ == "__main__":
    with TemporaryDirectory() as path:
        check(Path(path))
