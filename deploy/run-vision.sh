#!/bin/sh
set -eu
: "${FY_MODEL_DIR:?Set FY_MODEL_DIR to an absolute path}"
docker run -d --name fangyu-vision --restart unless-stopped --user 65534:65534 \
  --read-only --cap-drop ALL --security-opt no-new-privileges --memory 3300m --cpus 2 --network host \
  -v "$FY_MODEL_DIR/qwen:/models:ro" --log-opt max-size=5m --log-opt max-file=2 \
  ghcr.io/ggml-org/llama.cpp@sha256:f023d5250214d4f28efa3edba6d095d8fe60cd8717d18f195135bf51827c4170 \
  -m /models/Qwen3VL-2B-Instruct-Q4_K_M.gguf --mmproj /models/mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf \
  -t 2 -tb 2 -c 2048 -np 1 --host 127.0.0.1 --port 8080 --no-webui
