#!/bin/zsh -f
cd "${0:A:h}"
export PYTHONUTF8=1
unset PYTHONHOME PYTHONPATH
if [[ -x .venv/bin/python ]]; then
  .venv/bin/python studio.py bind
else
  echo "请先双击首次安装。"
fi
read -r "?按回车关闭。"
