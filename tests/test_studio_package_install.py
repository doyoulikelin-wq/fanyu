"""Exercise the installer without creating environments or contacting package indexes."""

import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from codex import studio_models

with patch.dict(sys.modules, {"studio_models": studio_models}):
    from codex import install_studio as studio


@pytest.fixture
def run(monkeypatch, tmp_path):
    commands = Mock()
    monkeypatch.setattr(studio, "BASE", tmp_path)
    monkeypatch.setattr(studio, "run", commands)
    return commands


def index(args):
    return args[args.index("--index-url") + 1] if "--index-url" in args else None


@pytest.mark.parametrize("windows", [False, True])
def test_fallback_reuses_working_mirror_for_next_environment(run, windows, monkeypatch):
    monkeypatch.setattr(studio, "WINDOWS", windows)
    sources = list(studio.PYPI_SOURCES)

    def fail_default(*args):
        if "install" in args and not index(args):
            raise subprocess.CalledProcessError(1, args)

    run.side_effect = fail_default
    core = studio.environment(".venv", "requirements-studio.txt", pypi=sources)
    voice = studio.environment(".venv-voice", "requirements-voice.txt", pypi=sources)
    installs = [c.args for c in run.call_args_list if "install" in c.args]
    mirror = "https://pypi.tuna.tsinghua.edu.cn/simple"
    assert [index(c) for c in installs] == [None, mirror, mirror]
    assert [c[0] for c in installs] == [core, core, voice]
    assert [c[-1] for c in installs] == [
        "requirements-studio.txt",
        "requirements-studio.txt",
        "requirements-voice.txt",
    ]
    for args in installs:
        assert "--require-virtualenv" in args
        assert "--trusted-host" not in args and "--extra-index-url" not in args
    checks = [c.args[0] for c in run.call_args_list if c.args[-1] == "check"]
    assert checks == [core, voice]
    assert studio.PYPI_SOURCES[0][1] is None


def test_all_package_sources_failed_stops_install(run):
    def fail_install(*args):
        if "install" in args:
            raise subprocess.CalledProcessError(1, args)

    run.side_effect = fail_install
    with pytest.raises(subprocess.CalledProcessError):
        studio.environment(".venv", "requirements-studio.txt")
    installs = [c.args for c in run.call_args_list if "install" in c.args]
    assert [index(c) for c in installs] == [source for _, source in studio.PYPI_SOURCES]
    assert run.call_args.args == installs[-1]


@pytest.mark.parametrize("success", [0, 1, 2, None])
def test_cuda_sources_and_generic_fallback(run, success, capsys):
    sources = list(studio.CUDA_SOURCES)
    working = None if success is None else sources[success][1]
    expected = sources[:] if success is None else sources[: success + 1]

    def fail_cuda(*args):
        if "--no-deps" in args and index(args) != working:
            raise subprocess.CalledProcessError(1, args)

    run.side_effect = fail_cuda
    studio.environment(
        ".venv-voice", "requirements-voice-torch.txt", cuda=True, pytorch=sources
    )
    installs = [c.args for c in run.call_args_list if "install" in c.args]
    assert [index(c) for c in installs[:-1]] == [src for _, src in expected]
    for args in installs[:-1]:
        assert args[-3:] == ("--no-deps", "torch==2.9.1+cu128", "torchaudio==2.9.1+cu128")
    assert ("将尝试通用版本" in capsys.readouterr().out) == (success is None)
    assert not index(installs[-1]) and "--no-deps" not in installs[-1]
    assert installs[-1][-2:] == ("-r", "requirements-voice-torch.txt")
    assert run.call_args_list[-2].args[-1] == "check"
    if success is not None:
        run.reset_mock()
        studio.environment(
            ".venv-avatar", "requirements-avatar.txt", cuda=True, pytorch=sources
        )
        cuda = [c.args for c in run.call_args_list if "--no-deps" in c.args]
        assert [index(c) for c in cuda] == [working]
        assert cuda[0][-1] == "torch==2.9.1+cu128"


def test_check_failure_does_not_switch_package_sources(run):
    def fail_check(*args):
        if args[-1] == "check":
            raise subprocess.CalledProcessError(1, args)

    run.side_effect = fail_check
    with pytest.raises(subprocess.CalledProcessError):
        studio.environment(".venv", "requirements-studio.txt")
    assert sum("install" in c.args for c in run.call_args_list) == 1
    assert run.call_args.args[-1] == "check"
