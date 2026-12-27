#!/bin/zsh -f
set -eu
launcher=${0:A}
cd "${launcher:h}"
umask 077
export PYTHONUTF8=1
unset PYTHONHOME PYTHONPATH
trap 'rc=$?; if (( rc )); then echo "安装未完成。请保留上方报错，检查网络和解压目录后重试。"; fi; if [[ -t 0 ]]; then read -r "?按回车键关闭窗口。" || true; fi' EXIT
echo "方育视频工作室 · 正在检查电脑环境"
[[ -f install_studio.py ]] || { echo "请先完整解压安装包，再双击安装。"; exit 1; }

if [[ "$(uname -m)" != arm64 ]]; then
  if [[ "$(/usr/sbin/sysctl -in sysctl.proc_translated 2>/dev/null)" == 1 ]]; then
    # A Terminal running under Rosetta can otherwise select Intel Python and wheels.
    exec /usr/bin/arch -arm64 /bin/zsh -f "$launcher"
  fi
  echo "此版本需要 Apple 芯片的 Mac，系统版本为 macOS 14 或更高。"
  exit 1
fi

for v in 3.12 3.13; do
  for py in python$v /opt/homebrew/bin/python$v /usr/local/bin/python$v \
            /Library/Frameworks/Python.framework/Versions/$v/bin/python$v \
            .runtime/python/cpython-$v.*/bin/python$v(N); do
    if "$py" -I -c "import venv, ensurepip, platform, sys; sys.exit(platform.machine() != 'arm64' or not sys.version.startswith('$v.'))" 2>/dev/null; then
      "$py" install_studio.py
      exit 0
    fi
  done
done

echo "需要 Python 3.12。正在准备本项目专用的运行环境，请勿关闭窗口。"
mkdir -p .runtime
export UV_PYTHON_INSTALL_DIR="$PWD/.runtime/python"
uvbin=$(command -v uv || true)
for candidate in "$HOME/.local/bin/uv" /opt/homebrew/bin/uv /usr/local/bin/uv; do
  if [[ -z "$uvbin" && -x "$candidate" ]]; then uvbin=$candidate; fi
done
if [[ -z "$uvbin" ]]; then
  wheel=packages/d7/ca/bf37d86af6e16e45fa2b1a03300784ff3297aa9252a23dfbeaf6e391e72e/uv-0.8.22-py3-none-macosx_11_0_arm64.whl
  digest=6706b782ad75662df794e186d16b9ffa4946d57c88f21d0eadfd43425794d1b0
  archive=.runtime/uv.zip
  for host in https://files.pythonhosted.org https://pypi.tuna.tsinghua.edu.cn https://mirrors.aliyun.com/pypi; do
    echo "正在从 $host 下载 uv 并校验……"
    if /usr/bin/curl -q -fsSL --proto '=https' --proto-redir '=https' \
        --connect-timeout 10 --max-time 180 --max-filesize 30000000 -o "$archive" "$host/$wheel" &&
        echo "$digest  $archive" | /usr/bin/shasum -a 256 -c -; then
      /usr/bin/unzip -qo "$archive" 'uv-0.8.22.data/scripts/uv' -d .runtime
      uvbin="$PWD/.runtime/uv-0.8.22.data/scripts/uv"
      chmod 700 "$uvbin"
      break
    fi
  done
  [[ -n "$uvbin" ]] || { echo "uv 的下载源均未成功，请检查网络和可用空间。"; exit 1; }
fi
export UV_HTTP_TIMEOUT="${UV_HTTP_TIMEOUT:-20}" UV_HTTP_RETRIES="${UV_HTTP_RETRIES:-0}"
target=cpython-3.12-macos-aarch64-none
if ! "$uvbin" python install --no-bin "$target"; then
  echo "Python 下载失败，切换到国内 npmmirror 镜像……"
  "$uvbin" python install --no-bin --mirror https://registry.npmmirror.com/-/binary/python-build-standalone "$target"
fi
py=$("$uvbin" python find --managed-python "$target")
"$py" install_studio.py
