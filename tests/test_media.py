import subprocess
from pathlib import Path

import imageio_ffmpeg
import pytest
from PIL import Image

from server.media import inspect_media, make_preview


def generate(path: Path, *args: str):
    subprocess.run(
        [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", *args, str(path)], check=True
    )


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "GIF", "WEBP", "HEIF", "AVIF"])
def test_image_sniff_and_poster(tmp_path, fmt):
    source = tmp_path / "no-extension"
    Image.new("RGB", (160, 96), "#52cff2").save(source, fmt)
    with pytest.raises(ValueError):
        inspect_media(source, "video")
    info = inspect_media(source, "image")
    assert info["mime"].startswith("image/")
    assert (info["width"], info["height"]) == (160, 96)
    make_preview(source, "image", info, tmp_path / "poster", tmp_path / "play")
    with Image.open(tmp_path / "poster") as poster:
        assert poster.format == "JPEG"
        assert poster.size == (160, 96)
    assert not (tmp_path / "play").exists()


@pytest.mark.parametrize(
    "container,codec,mime,convert",
    [
        ("mp4", "libx264", "video/mp4", False),
        ("mov", "libx264", "video/quicktime", True),
        ("mp4", "libx265", "video/mp4", True),
        ("webm", "libvpx-vp9", "video/webm", True),
        ("matroska", "libx264", "video/x-matroska", True),
    ],
)
def test_movie(tmp_path, container, codec, mime, convert):
    source, poster, play = [tmp_path / name for name in ("source", "poster", "play")]
    generate(
        source,
        "-f",
        "lavfi",
        "-i",
        "color=c=red:s=320x240:d=0.5",
        "-f",
        "lavfi",
        "-i",
        "sine=d=0.5",
        "-c:v",
        codec,
        "-c:a",
        "libopus" if container == "webm" else "aac",
        "-f",
        container,
    )
    with pytest.raises(ValueError):
        inspect_media(source, "voice")
    info = inspect_media(source, "work")
    assert info["mime"] == mime
    assert info["transcode"] is convert
    assert 0.4 < info["duration"] < 0.7
    make_preview(source, "work", info, poster, play)
    assert inspect_media(poster, "image")["width"] == 320
    assert play.exists() is convert
    if convert:
        assert not inspect_media(play, "video")["transcode"]


def test_portrait_phone_video(tmp_path):
    original = tmp_path / "horizontal"
    source, poster, play = [tmp_path / name for name in ("source", "poster", "play")]
    generate(original, "-f", "lavfi", "-i", "color=c=red:s=320x240:d=0.5", "-f", "mp4")
    generate(source, "-display_rotation", "90", "-i", str(original), "-c", "copy", "-f", "mov")
    info = inspect_media(source, "video")
    make_preview(source, "video", info, poster, play)
    for item in (info, inspect_media(poster, "image"), inspect_media(play, "video")):
        assert (item["width"], item["height"]) == (240, 320)


def test_browser_recording_without_duration_field(tmp_path):
    source = tmp_path / "recording"
    generate(source, "-f", "lavfi", "-i", "sine=d=1", "-c:a", "libopus", "-live", "1", "-f", "webm")
    assert inspect_media(source, "voice")["duration"] == pytest.approx(1, abs=0.05)


@pytest.mark.parametrize(
    "container,codec,ext,convert",
    [
        ("mp3", "libmp3lame", "mp3", False),
        ("wav", "pcm_s16le", "wav", False),
        ("ipod", "aac", "m4a", False),
        ("adts", "aac", "aac", True),
        ("webm", "libopus", "webm", True),
        ("ogg", "libopus", "opus", True),
        ("ogg", "libvorbis", "ogg", True),
        ("flac", "flac", "flac", True),
    ],
)
def test_audio(tmp_path, container, codec, ext, convert):
    source, poster, play = [tmp_path / name for name in ("source", "poster", "play")]
    generate(source, "-f", "lavfi", "-i", "sine=d=0.5", "-c:a", codec, "-f", container)
    with pytest.raises(ValueError):
        inspect_media(source, "video")
    info = inspect_media(source, "voice")
    assert info["mime"].startswith("audio/")
    assert info["ext"] == ext
    assert info["transcode"] is convert
    make_preview(source, "audio", info, poster, play)
    assert not poster.exists()
    assert play.exists() is convert
    if convert:
        assert not inspect_media(play, "audio")["transcode"]


@pytest.mark.parametrize(
    "bad_data",
    [
        b"not a real file",
        b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4,\nfile:///nonexistent.ts\n#EXT-X-ENDLIST",
        b"ffconcat version 1.0\nfile 'https://example.invalid/test.mp4'",
        b"RIFF\x00\x01\x00\x00WAVE",
        b"<svg><script></script></svg>",
    ],
)
def test_invalid_upload(tmp_path, bad_data):
    source = tmp_path / "image.jpg"
    source.write_bytes(bad_data)
    for kind in ("image", "audio", "video"):
        with pytest.raises(ValueError):
            inspect_media(source, kind)
