"""Check the browser upload path. Only --probe starts a disposable OSS upload."""

import argparse
import os
import re
import secrets
import sys
from urllib.parse import urlsplit

import requests
from alibabacloud_oss_v2.credentials import AnonymousCredentialsProvider

from .oss_storage import OSSStorage


class CheckError(Exception):
    """Only messages constructed here may be printed by the CLI."""


def _origin(value):
    try:
        url = urlsplit(value)
        if (
            url.scheme == "https"
            and url.hostname
            and url.port != 0
            and re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?/?", value)
        ):
            port = f":{url.port}" if url.port not in (None, 443) else ""
            return f"https://{url.hostname}{port}"
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("请填写 HTTPS 来源，例如 https://example.org，不含网站路径")


def _request(session, method, url, origin, headers, data=None):
    try:
        with session.request(
            method,
            url,
            headers={"Origin": origin, **headers},
            data=data,
            timeout=(5, 20),
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise CheckError(f"OSS {method} 未通过，HTTP {response.status_code}")
            if response.headers.get("Access-Control-Allow-Origin") != origin:
                raise CheckError(f"OSS {method} 缺少精确匹配的 Access-Control-Allow-Origin")
            return response.headers
    except requests.RequestException:
        # A requests exception can include a signed query string.
        raise CheckError(f"OSS {method} 连接失败，请检查网络、地域和证书") from None


def _probe(session, origin, key, url):
    store = OSSStorage.from_env()
    if store.head(key) is not None:
        raise CheckError("随机检查路径已有对象，已停止")
    data = bytes(128 * 1024)
    task = store.initiate(key)
    try:
        signed = store.sign_part(key, task, 1, len(data))
        if signed["url"].partition("?")[0] != url:
            raise CheckError("分片签名地址与公网检查路径不一致")
        headers = _request(session, "PUT", signed["url"], origin, signed["headers"], data)
        parts = store.list_parts(key, task)
        if (
            len(parts) != 1
            or parts[0].number != 1
            or parts[0].size != len(data)
            or not parts[0].etag
            or parts[0].etag.strip('"') != headers.get("ETag", "").strip('"')
        ):
            raise CheckError("OSS 分片编号、大小或 ETag 与上传结果不符")
    finally:
        try:
            store.abort(key, task)
        except Exception:
            raise CheckError("本次分片任务未能确认中止，请检查 AbortMultipartUpload 权限") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description="验证 OSS 浏览器直传配置", allow_abbrev=False)
    parser.add_argument("--origin", required=True, type=_origin, help="网站 HTTPS 来源，不含 /fy/")
    parser.add_argument(
        "--probe", action="store_true", help="签名上传 128 KiB 测试分片并中止该任务"
    )
    args = parser.parse_args(argv)
    try:
        key = "media/" + secrets.token_hex(20)
        # Reuse adapter validation without resolving credentials or accessing instance metadata.
        target = OSSStorage(
            bucket=os.environ["FY_OSS_BUCKET"].strip(),
            region=os.environ["FY_OSS_REGION"].strip(),
            prefix=os.environ.get("FY_OSS_PREFIX", "fangyu").strip("/"),
            internal=False,
            provider=AnonymousCredentialsProvider(),
        )
        url = f"{target._origin}/{target._key(key)}"
        with requests.Session() as session:
            session.trust_env = False  # No .netrc authentication, even on the preflight.
            headers = _request(
                session,
                "OPTIONS",
                url,
                args.origin,
                {
                    "Access-Control-Request-Method": "PUT",
                    "Access-Control-Request-Headers": "content-type",
                },
            )
            methods = headers.get("Access-Control-Allow-Methods", "").split(",")
            allowed = headers.get("Access-Control-Allow-Headers", "").split(",")
            if "PUT" not in {s.strip() for s in methods} or "content-type" not in {
                s.strip().lower() for s in allowed
            }:
                raise CheckError("OSS CORS 未明确允许 PUT 和 Content-Type")
            print("OSS 跨域预检通过")
            if args.probe:
                _probe(session, args.origin, key, url)
                print("签名上传和分片核对通过，已中止测试任务，未合并对象")
    except CheckError as exc:
        print(exc, file=sys.stderr)
        return 1
    except Exception:
        print(
            "OSS 检查失败，请核对 FY_OSS_BUCKET、FY_OSS_REGION、FY_OSS_PREFIX 和授权",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
