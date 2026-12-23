"""The project-local command interface for the Fangyu production skill."""

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys

import httpx

import fy_mcp as site
from fy_studio import (
    AVATAR,
    BASE,
    ENGINE,
    MODELS,
    VOICE,
    WORK,
    item_id,
    produce,
    python_in,
    read,
    require,
    write,
)
from studio_models import entries

CONFIG = BASE / ".studio.local"


def bind():
    require(sys.stdin.isatty(), "请在本机双击更换绑定，令牌只在交互窗口中输入。")
    address = input(
        "网页登录后，在「我的 → Codex 接入」创建令牌。粘贴网站地址，或回车跳过绑定 > "
    ).strip()
    if not address:
        return {"提示": "本次没有更改网站绑定。可先做本机演示。"}
    endpoint = site.api_url(address)
    print("请确认你的站点", endpoint)
    token = getpass.getpass("粘贴本站令牌，输入不会显示 > ").strip()
    require(token and token.isascii() and token.isprintable(), "令牌格式不正确")
    with httpx.Client(
        base_url=endpoint + "/",
        headers={"Authorization": "Bearer " + token},
        timeout=20,
        follow_redirects=False,
    ) as client:
        user = site.request(client, "GET", "me")["user"]
        require(user["role"] == "admin", "需要绑定管理员账号")
    site.store_token(endpoint, token)
    write(CONFIG, {"api": endpoint})
    return {"已绑定": user["name"], "下一步": "用 Codex 打开整个方育工作室文件夹。"}


def connect():
    require(
        CONFIG.is_file(),
        "尚未绑定网站。双击「更换绑定」在本机输入网址和令牌，无需发给 Codex。",
    )
    site.API = site.api_url(read(CONFIG)["api"])


def doctor():
    report = {
        "本机语音引擎": ENGINE,
        "剩余空间GB": round(shutil.disk_usage(BASE).free / 1e9, 1),
    }
    packages = {
        "voice-mac": ["mlx", "mlx_audio", "transformers", "numpy"],
        "voice-torch": ["qwen_tts", "torch", "torchaudio", "soundfile"],
        "avatar": [
            "torch",
            "diffusers",
            "cv2",
            "accelerate",
            "transformers",
            "scipy",
            "soundfile",
            "imageio_ffmpeg",
        ],
    }
    for title, env, group in [
        ("配音", VOICE, "voice-mac" if ENGINE == "mlx" else "voice-torch"),
        ("口型", AVATAR, "avatar"),
    ]:
        missing = [
            str(rel)
            for rel, _, size, _ in entries(group)
            if not (MODELS / rel).is_file() or (MODELS / rel).stat().st_size != size
        ]
        py = python_in(env)
        probe = "import importlib.util as u,sys; sys.exit(any(u.find_spec(m) is None for m in sys.argv[1:]))"
        ready = (
            py.is_file()
            and subprocess.run(
                [str(py), "-I", "-c", probe, *packages[group]], check=False
            ).returncode
            == 0
        )
        report[title] = {"环境已安装": ready, "待安装模型文件": missing}
    report["网站"] = "尚未绑定，可做本机演示"
    if CONFIG.is_file():
        connect()
        report["网站"] = {
            "当前用户": site.get("me")["user"]["name"],
            "统计": site.get_stats(),
        }
    return report


def command(args):
    cmd = args.command
    if cmd == "bind":
        return bind()
    if cmd == "doctor":
        return doctor()
    if cmd == "demo":
        return produce(
            "冰箱选购", "voice" if args.voice else "render", demo=True, mix=args.mix
        )
    connect()
    if cmd == "people":
        return site.list_people(q=args.keyword, page=args.page)
    if cmd == "find":
        data = site.search_items(
            q=args.keyword, kind=args.kind, user_id=args.person, page=args.page
        )
        keys = (
            "code",
            "title",
            "kind",
            "owner_name",
            "user_id",
            "created_at",
            "duration",
            "consent",
            "restricted",
            "preview_status",
        )
        data["items"] = [{k: i[k] for k in keys} for i in data["items"]]
        return data
    if cmd in {"inspect", "views"}:
        item = site.get_item(item_id(args.id))
        require(args.id.isdigit() or args.id == item["code"], "请确认素材编号")
        if cmd == "inspect":
            return item
        require(
            item["kind"] == "work" and args.count >= 0, "请提供成片编号和实际累计播放量"
        )
        data = site.update_item(
            item_id=item["id"], external_views=args.count, url=args.url
        )
        return {
            k: data[k]
            for k in ("code", "title", "views", "external_views", "external_at", "url")
        }
    return produce(args.project, cmd)


def main():
    os.environ.pop("FY_TOKEN", None)
    if os.name != "nt":
        os.umask(0o077)
    sys.stdout.reconfigure(encoding="utf-8")
    WORK.mkdir(exist_ok=True)
    parser = argparse.ArgumentParser(description="方育工作室 · 本机制作与网站回存")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser("bind")
    demo = sub.add_parser("demo")
    demo.add_argument("--voice", action="store_true")
    demo.add_argument("--mix", action="store_true")
    for cmd in ("people", "find"):
        p = sub.add_parser(cmd)
        p.add_argument("keyword", nargs="?", default="")
        p.add_argument("--page", type=int, default=1)
        if cmd == "find":
            p.add_argument("--person", type=int)
            p.add_argument(
                "--kind",
                default="all",
                choices=(
                    "all",
                    "image",
                    "voice",
                    "video",
                    "audio",
                    "idea",
                    "douyin",
                    "work",
                    "media",
                    "inspiration",
                ),
            )
    sub.add_parser("inspect").add_argument("id")
    for cmd in ("voice", "render", "save"):
        sub.add_parser(cmd).add_argument("project")
    plays = sub.add_parser("views")
    plays.add_argument("id")
    plays.add_argument("count", type=int)
    plays.add_argument("--url")
    try:
        result = command(parser.parse_args())
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except httpx.HTTPError:
        sys.exit("暂时连不上网站，请检查网络、证书和绑定地址。")
    except (KeyError, ValueError, TypeError, OSError, RuntimeError) as exc:
        sys.exit("需要处理：" + str(exc))


if __name__ == "__main__":
    main()
