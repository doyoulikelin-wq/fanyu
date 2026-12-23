"""Install pinned local studio models. No employee data or credentials are used."""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

AVATAR = ("face", "whisper", "vae")
GROUPS = {
    "voice-mac": ("qwen-mlx",),
    "voice-torch": ("qwen-torch",),
    "avatar": AVATAR,
    "all-mac": ("qwen-mlx", *AVATAR),
    "all-torch": ("qwen-torch", *AVATAR),
}


def entries(group):
    manifest = json.loads(
        Path(__file__).with_suffix(".json").read_text(encoding="utf-8")
    )
    for folder in GROUPS[group]:
        source = manifest[folder]
        base = f"https://huggingface.co/{source['repo']}/resolve/{source['revision']}"
        for name, spec in source["files"].items():
            yield Path(folder) / name, f"{base}/{name}", spec["size"], spec["sha256"]


def valid(path, size, digest):
    if not path.is_file() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def download(dest, url, size, digest):
    curl = shutil.which("curl")
    if not curl:
        raise RuntimeError("未找到系统 curl，请安装 curl 后重试。")
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(f".studio-{digest}.part")
    if part.is_symlink() or (part.exists() and part.stat().st_nlink != 1):
        raise RuntimeError(f"临时文件指向其他位置，请先检查 {part}")
    for attempt in range(4):
        if attempt:
            print(f"  重新连接（{attempt}/3）", flush=True)
            time.sleep(2**attempt)
        if part.exists() and part.stat().st_size >= size:
            if valid(part, size, digest):
                break
            part.unlink()
        cmd = [
            curl,
            "-q",
            "--fail",
            "--location",
            "--proto",
            "=https",
            "--connect-timeout",
            "20",
            "--speed-limit",
            "1024",
            "--speed-time",
            "90",
            "--continue-at",
            "-",
            "--output",
            part.name,
            *(
                ["--progress-bar"]
                if sys.stderr.isatty() and size > 1024**2
                else ["-sS"]
            ),
            url,
        ]
        code = subprocess.run(cmd, check=False, cwd=part.parent).returncode
        if code == 0 and valid(part, size, digest):
            break
        if code == 33:
            # The server did not accept the requested resume offset.
            part.unlink(missing_ok=True)
    else:
        raise RuntimeError(
            f"下载或校验失败，请检查网络和可用空间后再运行安装程序。文件 {dest.name}"
        )
    if dest.exists() or dest.is_symlink():
        raise RuntimeError(f"目标文件已存在，已保留原文件 {dest}")
    part.rename(dest)


def prepare(target, group, check=False):
    root = Path(target).expanduser().resolve()
    files = list(entries(group))
    total = sum(item[2] for item in files)
    action = "离线校验" if check else "检查并准备"
    print(f"{action} {len(files)} 个模型文件，共 {total / 10**9:.2f} GB", flush=True)
    failed = []
    for number, (relative, url, size, digest) in enumerate(files, 1):
        dest = root / relative
        if not dest.resolve().is_relative_to(root) or dest.is_symlink():
            raise RuntimeError(f"请检查模型目录中的链接 {dest}")
        prefix = f"[{number}/{len(files)}] {relative}"
        if valid(dest, size, digest):
            print(f"{prefix}  已验证", flush=True)
        elif dest.exists() or check:
            reason = (
                "与清单不符，已保留原文件，请移出后重新安装"
                if dest.exists()
                else "缺失"
            )
            failed.append(f"{relative}  {reason}")
        else:
            print(
                f"{prefix}  下载中（{size / 10**6:.2f} MB）"
                if size >= 10**6
                else f"{prefix}  下载中（{size:,} B）",
                flush=True,
            )
            download(dest, url, size, digest)
    if failed:
        raise RuntimeError("以下模型文件需要处理\n" + "\n".join(failed))
    print("模型文件已全部通过 SHA-256 校验。", flush=True)


def main():
    parser = argparse.ArgumentParser(description="下载或离线检查方育本地制作模型")
    parser.add_argument("--target", required=True, type=Path, help="模型存放目录")
    parser.add_argument("--group", required=True, choices=GROUPS)
    parser.add_argument("--check", action="store_true", help="只核对本地文件，不下载")
    args = parser.parse_args()
    try:
        prepare(args.target, args.group, args.check)
    except (OSError, RuntimeError) as exc:
        parser.exit(1, str(exc) + "\n")
    except KeyboardInterrupt:
        parser.exit(130, "\n已暂停。下次运行时可继续下载。\n")


if __name__ == "__main__":
    main()
