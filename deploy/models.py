"""Download public CPU recognition weights with pinned revisions and verify before use."""

import hashlib
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def fetch(asset):
    folder, repo, rev, name, sha = asset
    path = Path(os.environ.get("FY_MODEL_DIR", "models")) / folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    if not path.exists():
        subprocess.run(
            [
                "curl",
                "-fsSL",
                "--retry",
                "3",
                "-C",
                "-",
                "-o",
                str(tmp),
                "https://huggingface.co/" + repo + "/resolve/" + rev + "/" + name,
            ],
            check=True,
        )
    with open(path if path.exists() else tmp, "rb") as f:
        if sha and hashlib.file_digest(f, "sha256").hexdigest() != sha:
            raise ValueError("mismatched weight " + name)
    if not path.exists():
        tmp.replace(path)
    print(name, path.stat().st_size, flush=True)


qwen = ("qwen", "Qwen/Qwen3-VL-2B-Instruct-GGUF", "52d6c8ffea26cc873ac5ad116f8631268d7eb503")
whisper = ("whisper", "Systran/faster-whisper-small", "536b0662742c02347bc0e980a01041f333bce120")
with ThreadPoolExecutor(3) as pool:
    list(
        pool.map(
            fetch,
            [
                (
                    *qwen,
                    "Qwen3VL-2B-Instruct-Q4_K_M.gguf",
                    "089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae",
                ),
                (
                    *qwen,
                    "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf",
                    "f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82",
                ),
                (
                    *whisper,
                    "model.bin",
                    "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
                ),
                *(
                    (*whisper, name, None)
                    for name in ("config.json", "tokenizer.json", "vocabulary.txt")
                ),
            ],
        )
    )
