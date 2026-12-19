#!/bin/sh
# 进入脚本目录，选择支持的 Python 启动课程服务。
set -eu
cd "$(dirname "$0")"
for python in .venv/bin/python python3.12 python3.11 "$HOME/.local/bin/python3.12" "$HOME/.local/bin/python3.11" python3; do
    if "$python" -c 'import sys; sys.exit(sys.version_info < (3,11))' 2>/dev/null; then
        exec "$python" launch.py
    fi
done
echo '请安装 Python 3.11 或 3.12 后重试。' >&2
exit 1
