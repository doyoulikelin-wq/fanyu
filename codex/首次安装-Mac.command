#!/bin/zsh -f
set -eu
cd "${0:A:h}"
umask 077
export PYTHONUTF8=1
unset PYTHONHOME PYTHONPATH
trap 'rc=$?; if (( rc )); then echo "安装未完成。请保留上方报错，检查网络和解压目录后重试。"; fi; if [[ -t 0 ]]; then read -r "?按回车键关闭窗口。" || true; fi' EXIT
echo "方育视频工作室 · 正在检查电脑环境"
[[ -f install_studio.py ]] || { echo "请先完整解压安装包，再双击安装。"; exit 1; }

for v in 3.12 3.13; do
  for py in python$v /opt/homebrew/bin/python$v /usr/local/bin/python$v \
            /Library/Frameworks/Python.framework/Versions/$v/bin/python$v \
            .runtime/python/cpython-$v.*/bin/python$v(N); do
    if "$py" -I -c "import venv, ensurepip, sys; sys.exit(not sys.version.startswith('$v.'))" 2>/dev/null; then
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
  case "$(uname -m)" in
    arm64) arch=aarch64; digest=3f61099e261e449527141dbf125629fab33ad696468c8c90cebbac40185a306c ;;
    x86_64) arch=x86_64; digest=76638fdcfa91357858771551a1c88de1f7c3b270b33ab1866f8a0618d9e442d8 ;;
    *) echo "不支持此处理器。"; exit 1 ;;
  esac
  name=uv-$arch-apple-darwin
  archive=.runtime/uv.tar.gz
  /usr/bin/curl -fL --retry 3 --connect-timeout 20 --proto '=https' --proto-redir '=https' \
    "https://github.com/astral-sh/uv/releases/download/0.8.22/$name.tar.gz" -o "$archive"
  echo "$digest  $archive" | /usr/bin/shasum -a 256 -c -
  /usr/bin/tar -xzf "$archive" -C .runtime "$name/uv"
  uvbin="$PWD/.runtime/$name/uv"
fi
"$uvbin" python install --no-bin 3.12
py=$("$uvbin" python find --managed-python 3.12)
"$py" install_studio.py
