@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
set "PYTHONUTF8=1"
if "%XUEBAN_PORT%"=="" set "XUEBAN_PORT=8100"

where uv >nul 2>&1
if errorlevel 1 (
  echo 没有找到 uv，请先安装：https://docs.astral.sh/uv/
  pause
  exit /b 1
)

echo 正在启动学伴：http://127.0.0.1:%XUEBAN_PORT%/
echo 关闭这个窗口，服务就会停止。
uv run uvicorn xueban.main:create_app --factory --host 127.0.0.1 --port %XUEBAN_PORT%
pause
