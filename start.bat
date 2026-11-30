@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

if "%PORT%"=="" set PORT=8765

if not exist ".venv\Scripts\python.exe" (
    echo [WebWuMa] 正在创建 Python 虚拟环境...
    where py >nul 2>nul
    if %errorlevel%==0 (
        py -3 -m venv .venv
    ) else (
        python -m venv .venv
    )
    if not exist ".venv\Scripts\python.exe" (
        echo [错误] 未检测到 Python 3，请先从 https://www.python.org/downloads/ 安装 Python 3.9+ 并勾选 "Add Python to PATH"。
        pause
        exit /b 1
    )
    echo [WebWuMa] 正在安装依赖包，请稍候...
    .venv\Scripts\python.exe -m pip install -r requirements.txt
    if %errorlevel% neq 0 (
        echo [错误] 依赖安装失败，请检查网络或代理设置。
        pause
        exit /b 1
    )
)

echo [WebWuMa] 正在启动本地服务: http://127.0.0.1:%PORT%
start "" "http://127.0.0.1:%PORT%"
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port %PORT%

pause
