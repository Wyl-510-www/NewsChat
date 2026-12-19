@echo off
chcp 65001 >nul
setlocal
rem 优先使用本目录虚拟环境，其次使用本次工作区已经安装的独立环境。
set "NEWSCHAT_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%NEWSCHAT_PYTHON%" set "NEWSCHAT_PYTHON=%~dp0..\..\.venv-c-data\Scripts\python.exe"
if not exist "%NEWSCHAT_PYTHON%" (
    echo 没有找到虚拟环境，请按 C_README.md 先安装 Python 3.11 和依赖。
    pause
    exit /b 1
)
set "NEWSCHAT_DATA_MODE=snapshot"
set "NEWSCHAT_DB_PATH=%~dp0data\snapshot.db"
set "NEWSCHAT_SNAPSHOT_PATH=%~dp0data\snapshot.json"
pushd "%~dp0"
echo 固定快照演示：请在浏览器打开 http://127.0.0.1:8000
echo 在此窗口按 Ctrl+C 停止服务。
"%NEWSCHAT_PYTHON%" -X utf8 -m uvicorn lite_main:app --host 127.0.0.1 --port 8000
popd
endlocal
