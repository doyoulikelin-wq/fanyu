"""Build the portable studio without host settings, credentials or generated work."""

from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

BASE = Path(__file__).resolve().parents[1] / "codex"
STUDIO_NAME = "FangyuStudio"
FILES = (
    "先读我.txt",
    "首次安装-Mac.command",
    "首次安装-Windows.cmd",
    "更换绑定-Mac.command",
    "更换绑定-Windows.cmd",
    "AGENTS.md",
    ".agents/skills/fangyu-studio/SKILL.md",
    "install_studio.py",
    "studio_models.py",
    "studio_models.json",
    "studio.py",
    "fy_mcp.py",
    "fy_studio.py",
    "fy_voice.py",
    "fy_avatar.py",
    "fy_render.py",
    "requirements.txt",
    "requirements-studio.txt",
    "requirements-avatar.txt",
    "requirements-voice-mac.txt",
    "requirements-voice-torch.txt",
    "演示/示例.json",
    "演示/导购.png",
    "演示/开门.png",
    "演示/抽屉.png",
    "演示/参考音.wav",
)


def studio_zip() -> BytesIO:
    buf = BytesIO()
    # PNG dominates the payload. Stored entries keep the digest independent of zlib.
    with ZipFile(buf, "w") as archive:
        for name in FILES:
            data = (BASE / name).read_bytes()
            if name.endswith(".cmd"):
                data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            elif name.endswith(".command"):
                data = data.replace(b"\r\n", b"\n")
            info = ZipInfo(f"{STUDIO_NAME}/{name}", (2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (0o100755 if name.endswith(".command") else 0o100644) << 16
            archive.writestr(info, data)
    buf.seek(0)
    return buf
