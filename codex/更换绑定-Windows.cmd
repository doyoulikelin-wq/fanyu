@echo off
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
set "PYTHONHOME="
set "PYTHONPATH="
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" (
  .venv\Scripts\python.exe studio.py bind
) else (
  echo 请先双击首次安装。
)
popd
pause
