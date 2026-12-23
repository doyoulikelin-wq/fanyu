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
set "arch=x86_64"
set "digest=5049375aa2a5162f132b2c1cb992e25d42d47d934cab8c174dbe6f60973dcc12"
if /I "%PROCESSOR_ARCHITECTURE%"=="ARM64" (
  set "arch=aarch64"
  set "digest=dbb3a5bd06d20c9ab8bb9a79c7c4fb5832ca1c7ba5f231a020bc92e5a3c6dcf4"
)
powershell.exe -NoProfile -Command ^
  "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
  "$uri='https://github.com/astral-sh/uv/releases/download/0.8.22/uv-'+$env:arch+'-pc-windows-msvc.zip';" ^
  "Invoke-WebRequest -UseBasicParsing -Uri $uri -OutFile '.runtime\uv.zip';" ^
  "if ((Get-FileHash -LiteralPath '.runtime\uv.zip' -Algorithm SHA256).Hash -ne $env:digest) { throw 'uv SHA256 mismatch' };" ^
  "Expand-Archive -LiteralPath '.runtime\uv.zip' -DestinationPath '.runtime\uv' -Force"
if errorlevel 1 goto failed
set "uvbin=%CD%\.runtime\uv\uv.exe"
:prepare
"%uvbin%" python install --no-bin --no-registry 3.12
if errorlevel 1 goto failed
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
if defined candidate if /I "%candidate:WindowsApps=%"=="%candidate%" (
  "%candidate%" -I -c "import venv, ensurepip, sys; sys.exit(not sys.version.startswith('%1.'))" >nul 2>&1
  if not errorlevel 1 set "pyexe=%candidate%"
)
if defined pyexe exit /b 0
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
