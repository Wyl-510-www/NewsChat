# 创建课程专用环境，依赖清单不变时可离线启动。
import os
from pathlib import Path
import subprocess
import sys


# 读取同目录的固定依赖，按需安装，最后以前台单进程运行服务。
def main() -> None:
    if sys.version_info < (3, 11):
        raise SystemExit("请安装 Python 3.11 或 3.12。")
    root = Path(__file__).resolve().parent
    env = root / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
    requirements = root / "requirements-lite.txt"
    installed = env / "installed-lite.txt"
    if not installed.exists() or installed.read_bytes() != requirements.read_bytes():
        subprocess.run([str(python), "-m", "pip", "install", "-r", str(requirements)], check=True)
        installed.write_bytes(requirements.read_bytes())
    # 双击启动优先使用固定快照，终端显式指定的模式优先。
    if (root / "data/snapshot.json").is_file():
        os.environ.setdefault("NEWSCHAT_DATA_MODE", "snapshot")
    os.chdir(root)
    command = [str(python), "-m", "uvicorn", "lite_main:app",
               "--host", "127.0.0.1", "--port", "8000"]
    if os.name == "nt":
        try:
            raise SystemExit(subprocess.call(command))
        except KeyboardInterrupt:
            return
    os.execv(str(python), command)


if __name__ == "__main__":
    main()
