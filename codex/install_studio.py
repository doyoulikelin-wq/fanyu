"""First-run installer for an extracted Fangyu Studio project."""

import argparse
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import studio_models

BASE = Path(__file__).resolve().parent
WINDOWS = sys.platform == "win32"
PYPI_SOURCES = (
    ("pip 当前配置", None),
    ("清华大学镜像", "https://pypi.tuna.tsinghua.edu.cn/simple"),
    ("中国科学技术大学镜像", "https://mirrors.ustc.edu.cn/pypi/simple"),
    ("PyPI 官方源", "https://pypi.org/simple"),
)
CUDA_SOURCES = (
    ("PyTorch 官方源", "https://download.pytorch.org/whl/cu128"),
    ("南京大学镜像", "https://mirrors.nju.edu.cn/pytorch/whl/cu128/"),
    ("上海交通大学镜像", "https://mirror.sjtu.edu.cn/pytorch-wheels/cu128/"),
)


def run(*args):
    subprocess.run(args, cwd=BASE, check=True)


def install_packages(pip, sources, *packages):
    for attempt, (name, index) in enumerate(sources):
        action = "安装未成功，切换到" if attempt else "安装依赖，使用"
        print(f"{action}{name}……", flush=True)
        options = ("--index-url", index) if index else ()
        try:
            run(*pip, "install", "--timeout", "20", "--retries", "1", *options, *packages)
        except subprocess.CalledProcessError:
            if attempt + 1 == len(sources):
                raise
        else:
            # Reuse a working mirror for the next environment in this run only.
            if attempt:
                sources.insert(0, sources.pop(attempt))
            return


def environment(folder, requirements, cuda=False, *, pypi=None, pytorch=None):
    home = BASE / folder
    py = home / ("Scripts/python.exe" if WINDOWS else "bin/python")
    if not py.is_file():
        run(sys.executable, "-I", "-m", "venv", home)
    pip = (py, "-I", "-m", "pip", "--require-virtualenv", "--disable-pip-version-check")
    if cuda:
        packages = ["torch==2.9.1+cu128"]
        if folder == ".venv-voice":
            packages.append("torchaudio==2.9.1+cu128")
        try:
            # CUDA mirrors may only carry PyTorch wheels. The requirements
            # include torch/torchaudio and resolve their dependencies on PyPI.
            install_packages(pip, pytorch or list(CUDA_SOURCES), "--no-deps", *packages)
        except subprocess.CalledProcessError:
            print("显卡加速组件下载失败，将尝试通用版本。")
    install_packages(pip, pypi or list(PYPI_SOURCES), "-r", requirements)
    run(*pip, "check")
    if cuda:
        run(
            py,
            "-I",
            "-c",
            "import torch; print('显卡加速可用' if torch.cuda.is_available() "
            "else '显卡加速不可用，将使用 CPU。生成会较慢，请检查显卡驱动。')",
        )
    return py


def main():
    parser = argparse.ArgumentParser(description="方育视频工作室首次安装")
    parser.add_argument("--voice-only", action="store_true", help="仅配音和混剪")
    parser.add_argument("--no-bind", action="store_true", help="不询问绑定网站")
    args = parser.parse_args()
    if sys.version_info[:2] not in ((3, 12), (3, 13)):
        parser.error("请使用安装包内的首次安装脚本启动，需要 Python 3.12 或 3.13。")
    cpu = platform.machine().lower()
    if sys.platform == "darwin" and cpu == "arm64":
        if int(platform.mac_ver()[0].split(".")[0]) < 14:
            parser.error("请先升级至 macOS 14 或更高版本，再运行安装。")
        engine = "mac"
    elif WINDOWS and cpu in ("amd64", "x86_64"):
        engine = "torch"
    else:
        parser.error("本安装包适用于苹果芯片 Mac 或 64 位 Intel / AMD Windows 电脑。")

    print("首次安装需要联网。中断后可重新双击安装，已下载的模型会先校验再复用。")
    print("请把解压后的文件夹放在固定位置。安装后移动文件夹可能需要重建运行环境。")
    root = BASE / "模型"
    if not root.is_dir():
        root = Path.home() / ".cache" / "fangyu-studio" / "models"
    print(f"模型目录：{root}")
    for mode, title in (
        ("all", "1  数字人口型、配音和混剪"),
        ("voice", "2  仅配音和混剪"),
    ):
        files = list(studio_models.entries(f"{mode}-{engine}"))
        total = sum(size for _, _, size, _ in files)
        present = sum((root / path).is_file() for path, *_ in files)
        print(
            f"{title}，模型共 {total / 1e9:.2f} GB，已有 {present}/{len(files)} 个文件待核验。"
        )
    free = shutil.disk_usage(BASE).free / 1e9
    print(f"安装位置可用 {free:.1f} GB。运行组件、下载缓存和成片还需要额外空间。")
    if args.voice_only or args.no_bind or not sys.stdin.isatty():
        voice_only = args.voice_only
    else:
        choice = input(
            "直接回车安装全套，输入 2 仅装配音和混剪，输入 0 取消 > "
        ).strip()
        if choice == "0":
            print("已取消安装。")
            return
        if choice not in ("", "1", "2"):
            parser.error("请重新启动安装脚本，选择 1 或 2。")
        voice_only = choice == "2"
    mode = "voice" if voice_only else "all"
    smi = shutil.which("nvidia-smi") if WINDOWS else None
    cuda = bool(
        smi
        and subprocess.run([smi, "-L"], check=False, capture_output=True).returncode
        == 0
    )
    if WINDOWS and not cuda:
        print("未检测到可用的 NVIDIA 驱动，将优先使用通用组件。CPU 生成速度较慢。")

    print("正在准备素材检索和剪辑组件……", flush=True)
    sources = {"pypi": list(PYPI_SOURCES), "pytorch": list(CUDA_SOURCES)}
    core = environment(".venv", "requirements-studio.txt", **sources)
    print("正在准备千问配音……", flush=True)
    environment(".venv-voice", f"requirements-voice-{engine}.txt", cuda, **sources)
    if not voice_only:
        print("正在准备数字人口型……", flush=True)
        environment(".venv-avatar", "requirements-avatar.txt", cuda, **sources)
    studio_models.prepare(root, f"{mode}-{engine}")
    if not args.no_bind:
        run(core, "studio.py", "bind")
    print(
        "安装完成。请在电脑的 Codex 中打开这个文件夹，输入「检查方育工作室，做一条演示片」。"
    )


if __name__ == "__main__":
    os.environ["PYTHONUTF8"] = "1"
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\n安装已暂停，稍后可重新双击继续。")
    except subprocess.CalledProcessError:
        sys.exit("当前步骤未完成，请查看上方提示。检查网络和磁盘空间后重新双击安装。")
    except (OSError, RuntimeError) as exc:
        sys.exit(f"安装未完成。{exc}")
