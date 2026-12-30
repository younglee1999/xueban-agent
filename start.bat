@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
set "PYTHONUTF8=1"
set "SYNC_WITH_UV="
if "%XUEBAN_PORT%"=="" set "XUEBAN_PORT=8100"

if exist "backend\.venv\Scripts\python.exe" (
  "backend\.venv\Scripts\python.exe" -B -c "import uvicorn, fastapi, sqlalchemy, yaml, cryptography, httpx, PIL, multipart" >nul 2>&1
  if not errorlevel 1 goto ready
)
where uv >nul 2>&1
if errorlevel 1 (
  echo 没有找到 uv，请先安装：https://docs.astral.sh/uv/
  pause
  exit /b 1
)

set "SYNC_WITH_UV=1"
:ready
rem 后端在 backend\ 目录里；数据目录默认是工程根目录下的 data\。
cd /d "%~dp0backend"
echo 正在启动问号岛 · AI 辅助 http://127.0.0.1:%XUEBAN_PORT%/
echo 关闭这个窗口，服务就会停止。
if defined SYNC_WITH_UV (
  uv run uvicorn app.main:create_app --factory --host 127.0.0.1 --port "%XUEBAN_PORT%"
) else (
  ".venv\Scripts\python.exe" -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port "%XUEBAN_PORT%"
)
pause
