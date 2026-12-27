"""Exercise the installer with a simulated curl and real temporary partial files."""

import hashlib
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from codex import studio_models as models

DATA = b"model data"
SHA = hashlib.sha256(DATA).hexdigest()
PART = f".studio-{SHA}.part"
URL = next(models.entries("voice-torch"))[1]
MIRROR = URL.replace("https://huggingface.co/", "https://hf-mirror.com/")


@pytest.fixture
def curl(monkeypatch):
    calls = []
    responses = []

    def run(command, *, cwd, check, stdout):
        assert command[command.index("--proto") + 1] == "=https"
        assert command[command.index("--proto-redir") + 1] == "=https"
        assert command[command.index("--continue-at") + 1] == "-"
        part = cwd / command[command.index("--output") + 1]
        calls.append((command[-1], part.read_bytes() if part.exists() else b""))
        code, status, data = responses.pop(0)
        if data:
            with part.open("ab") as stream:
                stream.write(data)
        return CompletedProcess(command, code, status)

    monkeypatch.setattr(models.shutil, "which", lambda _: "curl")
    monkeypatch.setattr(models.subprocess, "run", run)
    monkeypatch.setattr(models.time, "sleep", lambda _: None)
    return calls, responses


def test_switch_preserves_revision_resumes_and_reuses_working_host(tmp_path, curl, monkeypatch):
    calls, responses = curl
    responses.extend([(28, b"200", DATA[:3]), (0, b"206", DATA[3:]), (0, b"200", DATA)])
    files = [
        (Path("first"), URL, len(DATA), SHA),
        (Path("second"), URL + ".other", len(DATA), SHA),
    ]
    monkeypatch.setattr(models, "entries", lambda _: files)
    models.prepare(tmp_path, "voice-torch")
    models.prepare(tmp_path, "voice-torch", check=True)
    assert calls == [(URL, b""), (MIRROR, DATA[:3]), (MIRROR + ".other", b"")]
    assert not (tmp_path / PART).exists()


@pytest.mark.parametrize("invalid", [b"<html>", b"X" * len(DATA)])
def test_bad_size_or_digest_never_installed(tmp_path, curl, invalid):
    calls, responses = curl
    responses.extend([(0, b"200", invalid), (0, b"200", DATA)])
    dest = tmp_path / "file"
    models.download(dest, URL, len(DATA), SHA)
    assert calls == [(URL, b""), (MIRROR, b"")]
    assert dest.read_bytes() == DATA


def test_range_rejection_tries_other_host_before_reset(tmp_path, curl):
    calls, responses = curl
    (tmp_path / PART).write_bytes(DATA[:3])
    responses.extend([(22, b"416", b""), (33, b"200", b""), (0, b"200", DATA)])
    models.download(tmp_path / "file", URL, len(DATA), SHA)
    assert calls == [(URL, DATA[:3]), (MIRROR, DATA[:3]), (URL, b"")]


def test_all_hosts_down_keep_partial_for_next_launch(tmp_path, curl):
    calls, responses = curl
    (tmp_path / PART).write_bytes(DATA[:3])
    responses.extend([(28, b"000", b"")] * 4)
    dest = tmp_path / "file"
    with pytest.raises(RuntimeError):
        models.download(dest, URL, len(DATA), SHA)
    assert not dest.exists()
    assert (tmp_path / PART).read_bytes() == DATA[:3]
    assert calls == [(URL, DATA[:3]), (MIRROR, DATA[:3])] * 2
    responses.append((0, b"206", DATA[3:]))
    models.download(dest, URL, len(DATA), SHA)
    assert dest.read_bytes() == DATA
