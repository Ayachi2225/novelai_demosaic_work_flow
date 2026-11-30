@echo off
chcp 65001 >nul
setlocal

cd /d "%~dp0"

if "%PORT%"=="" set PORT=8765

rem 可选：自定义 Python 解释器（PYTHON 环境变量优先，其次项目目录下的 python_path.txt）
if defined PYTHON set "PYTHON_EXE=%PYTHON%"
if not defined PYTHON_EXE if exist "python_path.txt" set /p PYTHON_EXE=<python_path.txt

if not exist ".venv\Scripts\python.exe" (
    echo [WebWuMa] 正在创建 Python 虚拟环境...
    if defined PYTHON_EXE (
        "%PYTHON_EXE%" -m venv .venv
    ) else (
        where py >nul 2>nul
        if not errorlevel 1 py -3 -m venv .venv
        if not exist ".venv\Scripts\python.exe" python -m venv .venv
    )
    if not exist ".venv\Scripts\python.exe" (
        echo [错误] 未检测到可用的 Python 3。请先安装 Python 3.9+ 并勾选 "Add Python to PATH"，
        echo        或在项目目录的 python_path.txt 中写入 python.exe 的完整路径，或设置 PYTHON 环境变量。
        pause
        exit /b 1
    )
    echo [WebWuMa] 正在安装依赖包，请稍候...
    .venv\Scripts\python.exe -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络或代理设置。
        pause
        exit /b 1
    )
)

echo [WebWuMa] 正在启动本地服务: http://127.0.0.1:%PORT%
start "" "http://127.0.0.1:%PORT%"
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port %PORT%

pause
