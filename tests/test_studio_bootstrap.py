"""Check both packaged launchers without downloading or installing anything."""

import os
import shutil
import subprocess
import sys
from zipfile import ZipFile

import pytest

from server.studio_package import studio_zip


def test_launcher_line_endings_and_permissions():
    with ZipFile(studio_zip()) as package:
        for action in ("首次安装", "更换绑定"):
            mac = package.getinfo(f"FangyuStudio/{action}-Mac.command")
            assert (mac.external_attr >> 16) & 0o111 == 0o111
            assert b"\r" not in package.read(mac)
            windows = package.read(f"FangyuStudio/{action}-Windows.cmd")
            assert b"\r\n" in windows and b"\n" not in windows.replace(b"\r\n", b"")


@pytest.mark.skipif(not shutil.which("zsh"), reason="requires zsh")
def test_mac_skips_intel_python_and_retries_native_download(tmp_path):
    with ZipFile(studio_zip()) as package:
        launcher = package.read("FangyuStudio/首次安装-Mac.command").decode()
    # Keep any Python installations on the test host out of the search.
    for prefix in ("/opt/homebrew/", "/usr/local/", "/Library/Frameworks/"):
        launcher = launcher.replace(prefix, "./empty/")
    script = tmp_path / "首次安装-Mac.command"
    script.write_text(launcher, encoding="utf-8")
    (tmp_path / "install_studio.py").touch()

    def executable(name, body):
        path = tmp_path / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(0o700)

    executable("uname", "echo arm64")
    executable("python3.12", """case "$*" in
        *platform.machine*arm64*) exit 1 ;;
        *) exit 0 ;;
    esac""")
    executable("native-python", 'echo "$@" > started')
    executable("uv", """echo "$@" >> calls
    case "$*" in
        "python install --no-bin --mirror "*) exit 0 ;;
        "python find --managed-python "*) echo "$PWD/native-python" ;;
        *) exit 1 ;;
    esac""")
    (tmp_path / "mkdir").symlink_to(shutil.which("mkdir"))
    subprocess.run(
        [shutil.which("zsh"), "-f", script], cwd=tmp_path.parent,
        env={"HOME": str(tmp_path), "PATH": str(tmp_path)},
        stdin=subprocess.DEVNULL, check=True, timeout=10,
    )
    target = "cpython-3.12-macos-aarch64-none"
    assert (tmp_path / "calls").read_text().splitlines() == [
        f"python install --no-bin {target}",
        "python install --no-bin --mirror "
        f"https://registry.npmmirror.com/-/binary/python-build-standalone {target}",
        f"python find --managed-python {target}",
    ]
    assert (tmp_path / "started").read_text().strip() == "install_studio.py"


@pytest.mark.skipif(sys.platform != "win32", reason="requires cmd.exe")
def test_empty_path_reaches_uv_and_python_fallback(tmp_path):
    with ZipFile(studio_zip()) as package:
        launcher = package.read("FangyuStudio/首次安装-Windows.cmd").decode()
    # Replace only the uv fetcher. The first server fails. The second provides a
    # fake uv that records its arguments and fails without touching the network.
    before, fetcher = launcher.split("\r\n:download_uv\r\n")
    _, after = fetcher.split("\r\n:prepare\r\n")
    stub = (
        "\r\n:download_uv\r\n"
        "echo %1>>hosts.txt\r\n"
        'if "%1"=="https://files.pythonhosted.org" exit /b 1\r\n'
        'set "uvbin=%FAKE_UV%"\r\n'
        "exit /b 0\r\n:prepare\r\n"
    )
    (tmp_path / "bootstrap.cmd").write_bytes((before + stub + after).encode())
    (tmp_path / "install_studio.py").touch()
    (tmp_path / "python").write_text(
        "import sys\n"
        "with open('calls.txt', 'a') as log: print(*sys.argv[1:], file=log)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    env = dict(os.environ, PATH=str(tmp_path), USERPROFILE=str(tmp_path), FAKE_UV=sys.executable)
    result = subprocess.run(
        [os.environ["COMSPEC"], "/d", "/c", "bootstrap.cmd"],
        env=env, cwd=tmp_path, input=b"\r\n", capture_output=True, timeout=20,
    )
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert (tmp_path / "hosts.txt").read_text().splitlines() == [
        "https://files.pythonhosted.org", "https://pypi.tuna.tsinghua.edu.cn",
    ]
    assert (tmp_path / "calls.txt").read_text().splitlines() == [
        "install --no-bin --no-registry 3.12",
        "install --no-bin --no-registry --mirror "
        "https://registry.npmmirror.com/-/binary/python-build-standalone 3.12",
    ]
