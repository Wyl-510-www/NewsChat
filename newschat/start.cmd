@rem 进入脚本所在目录，优先复用已安装的虚拟环境。
@echo off
cd /d "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" launch.py
) else (
    where py >nul 2>nul
    if errorlevel 1 goto fallback
    py -3 launch.py
)
exit /b %errorlevel%
:fallback
python launch.py
