"""使用实际 uvicorn 进程验证固定快照 HTTP 启动；测试完成后停止服务，不留下后台进程。"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

from app.utils.news_data import utc_now, write_json


def main() -> None:
    """启动临时本地端口，检查列表与追问，保存证据；绕过系统代理仅访问本机。"""
    root = Path(__file__).resolve().parent
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with tempfile.TemporaryDirectory() as temporary:
        env = os.environ.copy()
        env.update(NEWSCHAT_DATA_MODE="snapshot", NEWSCHAT_DB_PATH=str(Path(temporary) / "http.db"),
                   NEWSCHAT_SNAPSHOT_PATH=str(root / "data" / "snapshot.json"), DEEPSEEK_API_KEY="")
        with (Path(temporary) / "server.txt").open("w+", encoding="utf-8") as log:
            process = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "uvicorn", "lite_main:app",
                "--host", "127.0.0.1", "--port", str(port)], cwd=root, env=env,
                stdout=log, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=2) as client:
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        try:
                            response = client.get("/api/news")
                            response.raise_for_status()
                            items = response.json()["items"]
                            break
                        except httpx.ConnectError:
                            if process.poll() is not None:
                                log.seek(0)
                                raise RuntimeError(log.read())
                            time.sleep(0.1)
                    else:
                        raise RuntimeError("服务十秒内未就绪")
                    first = client.post("/api/chat", json={"message": "列出三条新闻"}).json()
                    follow = client.post("/api/chat", json={"message": "第二条说了什么",
                        "conversation_id": first["conversation_id"]}).json()
                    assert [row["id"] for row in first["references"]] == [2, 39, 3]
                    assert [row["id"] for row in follow["references"]] == [39]
                    result = {"checked_at": utc_now(), "transport": "实际 uvicorn + HTTP（非 TestClient）",
                              "news_count": len(items), "first_ids": [2, 39, 3], "follow_ids": [39],
                              "answer_mode": follow["mode"], "network_feeds_requested": False}
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            result["server_stopped_after_check"] = True
            write_json(root / "c_materials" / "startup_check.json", result)
            print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
