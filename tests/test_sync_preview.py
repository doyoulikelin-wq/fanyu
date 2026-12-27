"""Review copies generated wholly from synthetic local inputs."""

import subprocess

import av
import imageio_ffmpeg
import pytest
from PIL import Image

from server import sync_preview
from server.media import inspect_media
from server.sync_preview import build_preview


def generate(src, *args):
    subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-v", "error", *args, str(src)],
        check=True,
    )


def test_reencoded_photo_honors_orientation_and_drops_exif(tmp_path):
    src, out = tmp_path / "original", tmp_path / "review"
    exif = Image.Exif()
    exif[274], exif[270] = 6, "private camera annotation"
    Image.new("RGB", (1600, 900), "red").save(src, "JPEG", exif=exif)
    original = src.read_bytes()
    build_preview(src, "image", out)
    assert src.read_bytes() == original != out.read_bytes()
    with Image.open(out) as image:
        assert image.format == "JPEG" and image.size == (720, 1280)
        assert not image.getexif()
        image.load()


def test_small_jpeg_never_crosses_unchanged(tmp_path):
    src, out = tmp_path / "picture", tmp_path / "preview"
    Image.new("RGB", (16, 16), "white").save(
        src, "JPEG", quality=78, progressive=True, optimize=True
    )
    build_preview(src, "image", out)
    assert out.read_bytes() != src.read_bytes()
    assert inspect_media(out, "image")["width"] == 16


@pytest.mark.parametrize("size,sound", [("540x960", True), ("320x180", False)])
def test_full_video_is_encoded_even_when_already_browser_compatible(
    tmp_path, size, sound
):
    src, out = tmp_path / "video", tmp_path / "preview"
    audio = ["-f", "lavfi", "-i", "sine=d=1.5", "-c:a", "aac"] if sound else []
    generate(
        src,
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=s={size}:r=8:d=1.5",
        *audio,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-metadata",
        "title=private",
        "-f",
        "mp4",
    )
    assert not inspect_media(src, "video")["transcode"]
    build_preview(src, "video", out)
    data = out.read_bytes()
    assert data != src.read_bytes()
    assert 0 < data.index(b"moov") < data.index(b"mdat")
    with av.open(str(out)) as container:
        assert "private" not in container.metadata.values()
        assert container.duration / av.time_base == pytest.approx(1.5, abs=0.1)
        video = container.streams.video[0]
        assert video.name == "h264"
        assert max(video.width, video.height) <= min(
            720, max(map(int, size.split("x")))
        )
        assert video.width % 2 == video.height % 2 == 0
        assert bool(container.streams.audio) == sound
        if sound:
            assert container.streams.audio[0].name == "aac"
        frames = list(container.decode(video))
        assert len(frames) == 12 and frames[0].format.name == "yuv420p"


@pytest.mark.parametrize("kind", ["audio", "voice"])
def test_complete_aac_review_for_sound_and_recordings(tmp_path, kind):
    src, out = tmp_path / "sound", tmp_path / "preview"
    generate(
        src,
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=500:d=2",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-f",
        "ipod",
    )
    build_preview(src, kind, out)
    assert src.read_bytes() != out.read_bytes()
    assert inspect_media(out, kind)["ext"] == "m4a"
    with av.open(str(out)) as container:
        assert not container.streams.video
        audio = container.streams.audio[0]
        assert audio.name == "aac" and 0 < audio.bit_rate < 96000
        assert container.duration / av.time_base == pytest.approx(2, abs=0.1)
        assert next(container.decode(audio)).samples > 0


@pytest.mark.parametrize("bad", [b"", b"partial", None])
def test_invalid_result_is_never_published(tmp_path, monkeypatch, bad):
    src, out = tmp_path / "source", tmp_path / "preview"
    Image.new("RGB", (32, 32), "red").save(src, "JPEG")
    out.write_bytes(b"previous preview")

    def invalid_encoder(source, temp):
        temp.write_bytes(source.read_bytes() if bad is None else bad)

    monkeypatch.setattr(sync_preview, "_photo", invalid_encoder)
    with pytest.raises(ValueError):
        build_preview(src, "image", out)
    assert out.read_bytes() == b"previous preview"
    assert set(tmp_path.iterdir()) == {src, out}


def test_never_overwrite_original_or_publish_an_unreadable_input(tmp_path):
    src, out = tmp_path / "source", tmp_path / "preview"
    Image.new("RGB", (32, 32), "red").save(src, "PNG")
    data = src.read_bytes()
    with pytest.raises(ValueError):
        build_preview(src, "image", src)
    assert src.read_bytes() == data
    with pytest.raises(ValueError):
        build_preview(src, "video", out)
    assert not out.exists()
