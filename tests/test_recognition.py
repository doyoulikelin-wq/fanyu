"""Exercise inference inputs with synthetic frames and a local model stub."""

import base64
import json
import sys
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from server import recognition


@pytest.mark.parametrize("length,expected", [(1, [0]), (4, [0, 2]), (20, [0, 10, 17])])
def test_frame_selection_and_custom_endpoint(tmp_path, monkeypatch, length, expected):
    sampled = []
    endpoint = "http://localhost:8080/v1/chat/completions"
    monkeypatch.setenv("FY_VISION_URL", endpoint)

    def decode(src, args, seek):
        sampled.append(seek)
        return SimpleNamespace(returncode=0, stdout=f"frame {seek}".encode())

    def respond(req, timeout):
        assert req.full_url == endpoint
        parts = json.loads(req.data)["messages"][0]["content"]
        images = [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]
        assert [base64.b64decode(url.split(",")[1]) for url in images] == [
            f"frame {sec}".encode() for sec in expected
        ]
        return BytesIO(json.dumps({"choices": [{"message": {"content": "门店陈列"}}]}).encode())

    monkeypatch.setattr(recognition, "_decode", decode)
    monkeypatch.setattr(recognition._local, "open", respond)
    monkeypatch.setattr(recognition, "_speech", lambda _: "[00:00] 欢迎光临")
    summary = recognition.infer(tmp_path / "movie", tmp_path / "poster", "video", length)
    assert sampled == expected
    assert "门店陈列" in summary and "欢迎光临" in summary


def test_image_downsizing_and_whisper_location(tmp_path, monkeypatch):
    poster = tmp_path / "poster.jpg"
    Image.new("RGB", (880, 440), "green").save(poster)

    def respond(req, timeout):
        parts = json.loads(req.data)["messages"][0]["content"]
        jpg = base64.b64decode(parts[0]["image_url"]["url"].split(",")[1])
        with Image.open(BytesIO(jpg)) as image:
            assert image.size == (448, 224)
        return BytesIO(json.dumps({"choices": [{"message": {"content": "绿色背景"}}]}).encode())

    monkeypatch.setattr(recognition._local, "open", respond)
    assert "绿色背景" in recognition.infer(tmp_path / "original", poster, "image", 0)
    monkeypatch.setenv("FY_MODEL_DIR", str(tmp_path))
    monkeypatch.setitem(
        sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=lambda path, **opts: (path, opts))
    )
    path, opts = recognition._model.__wrapped__()
    assert path == str(tmp_path / "whisper")
    assert opts["local_files_only"]
