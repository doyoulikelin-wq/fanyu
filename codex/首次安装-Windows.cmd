@echo off
setlocal DisableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONHOME="
set "PYTHONPATH="
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "NoDefaultCurrentDirectoryInExePath=1"
pushd "%~dp0" || exit /b 1
echo 方育视频工作室 · 正在检查电脑环境
if not exist "install_studio.py" (
  echo 请先完整解压安装包，再双击安装。
  goto failed
)
set "pyexe="
set "pyarg="
for %%V in (3.12 3.13) do (
  if not defined pyexe call :find_python %%V
)
if defined pyexe goto ready

echo 需要 Python 3.12。正在准备本项目专用的运行环境，请勿关闭窗口。
if not exist ".runtime" mkdir ".runtime" || goto failed
set "UV_PYTHON_INSTALL_DIR=%CD%\.runtime\python"
set "uvbin="
for %%U in (uv.exe) do set "uvbin=%%~$PATH:U"
if not defined uvbin if exist "%USERPROFILE%\.local\bin\uv.exe" set "uvbin=%USERPROFILE%\.local\bin\uv.exe"
if defined uvbin goto prepare
rem The official PyPI wheel is a ZIP containing uv.exe. No Python is needed to unpack it.
set "wheel=packages/38/82/94f08992eeb193dc3d5baac437d1867cd37f040f34c7b1a4b1bde2bc4b4b/uv-0.8.22-py3-none-win_amd64.whl"
set "digest=cda349c9ea53644d8d9ceae30db71616b733eb5330375ab4259765aef494b74e"
if /I "%PROCESSOR_ARCHITECTURE%"=="ARM64" (
  set "wheel=packages/f9/00/2c7a93bbe93b74dc0496a8e875bac11027cb30c29636c106c6e49038b95f/uv-0.8.22-py3-none-win_arm64.whl"
  set "digest=2a436b941b6e79fe1e1065b705a5689d72210f4367cbe885e19910cbcde2e4a1"
)
for %%S in (https://files.pythonhosted.org https://pypi.tuna.tsinghua.edu.cn https://mirrors.aliyun.com/pypi) do (
  call :download_uv %%S
  if not errorlevel 1 goto prepare
)
echo uv 的下载源均未成功，请检查网络和可用空间。
goto failed

:download_uv
echo 正在从 %1 下载 uv 并校验……
curl.exe -q -fsSL --proto "=https" --proto-redir "=https" --connect-timeout 10 --max-time 180 --max-filesize 30000000 -o ".runtime\uv.zip" "%1/%wheel%"
if errorlevel 1 exit /b 1
powershell.exe -NoProfile -NonInteractive -Command ^
  "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
  "if ((Get-FileHash -LiteralPath '.runtime\uv.zip' -Algorithm SHA256).Hash -ne $env:digest) { throw 'uv SHA256 mismatch' };" ^
  "Expand-Archive -LiteralPath '.runtime\uv.zip' -DestinationPath '.runtime\uv' -Force"
if errorlevel 1 exit /b 1
set "uvbin=%CD%\.runtime\uv\uv-0.8.22.data\scripts\uv.exe"
if not exist "%uvbin%" exit /b 1
exit /b 0

:prepare
if not defined UV_HTTP_TIMEOUT set "UV_HTTP_TIMEOUT=20"
if not defined UV_HTTP_RETRIES set "UV_HTTP_RETRIES=0"
"%uvbin%" python install --no-bin --no-registry 3.12
if not errorlevel 1 goto installed
echo Python 下载失败，切换到国内 npmmirror 镜像……
"%uvbin%" python install --no-bin --no-registry --mirror https://registry.npmmirror.com/-/binary/python-build-standalone 3.12
if errorlevel 1 goto failed
:installed
call :find_managed 3.12
if not defined pyexe goto failed
:ready
"%pyexe%" %pyarg% install_studio.py
if errorlevel 1 goto failed
popd
pause
exit /b 0

:find_python
call :find_managed %1
if defined pyexe exit /b 0
for %%P in (python.exe) do set "candidate=%%~$PATH:P"
if not defined candidate goto find_launcher
if /I "%candidate:WindowsApps=%"=="%candidate%" (
  "%candidate%" -I -c "import venv, ensurepip, sys; sys.exit(not sys.version.startswith('%1.'))" >nul 2>&1
  if not errorlevel 1 set "pyexe=%candidate%"
)
if defined pyexe exit /b 0
:find_launcher
for %%L in (py.exe) do if "%%~$PATH:L"=="" exit /b 0
py -0p 2>nul | findstr /L /C:"%1" >nul
if errorlevel 1 exit /b 0
py -%1 -I -c "import venv, ensurepip, sys; print(sys.executable)" >nul 2>&1
if errorlevel 1 exit /b 0
set "pyexe=py"
set "pyarg=-%1"
exit /b 0

:find_managed
for /D %%P in (".runtime\python\cpython-%1.*") do if exist "%%P\python.exe" set "pyexe=%%P\python.exe"
exit /b 0

:failed
echo 安装未完成。请保留上方报错，检查网络和解压目录后重试。
popd
pause
exit /b 1
