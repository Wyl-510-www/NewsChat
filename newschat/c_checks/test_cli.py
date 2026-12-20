"""验证命令行快照导入不被默认启动快照污染，并保持重复导入及冲突回滚语义。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.services.news_store import NewsStore
from app.services.rss_collector import Source, parse_feed


class CliImportTests(unittest.TestCase):
    """使用独立子进程运行真实 CLI，覆盖函数单测没有覆盖的初始化顺序。"""

    def setUp(self) -> None:
        """准备默认快照与同编号不同 URL 的指定快照，以及全新的目标数据库。"""
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = Path(__file__).resolve().parents[1]
        source = Source("people", "人民网", "https://example.org/rss")
        for name in ("seed", "incoming"):
            store = NewsStore(self.directory / (name + ".db"))
            xml = f'<rss><channel><item><title>{name}</title><link>https://example.org/{name}</link></item></channel></rss>'
            store.save_batch(name, parse_feed(xml.encode(), source))
            store.export_snapshot(self.directory / (name + ".json"), name, [])
        self.environment = {**os.environ, "NEWSCHAT_DATA_MODE": "live",
                            "NEWSCHAT_DB_PATH": str(self.directory / "target.db"),
                            "NEWSCHAT_SNAPSHOT_PATH": str(self.directory / "seed.json")}

    def invoke(self, snapshot: str) -> subprocess.CompletedProcess[str]:
        """输入快照文件名，以单独进程运行导入并返回退出码和输出。"""
        return subprocess.run([sys.executable, "-X", "utf8", "c_data.py", "import",
                               str(self.directory / snapshot)], cwd=self.root, env=self.environment,
                              capture_output=True, text=True, encoding="utf-8", timeout=10)

    def test_explicit_snapshot_into_empty_database_and_twice(self) -> None:
        """空库只导入指定版本；第二次新增零，默认快照的同编号记录不应抢先占位。"""
        first = self.invoke("incoming.json")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["added"], 1)
        second = self.invoke("incoming.json")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout)["added"], 0)
        store = NewsStore(self.directory / "target.db")
        self.assertEqual([row["url"] for row in store.list_records()], ["https://example.org/incoming"])

    def test_explicit_import_preserves_real_existing_conflict(self) -> None:
        """目标库确实已有另一版本时仍拒绝冲突，不能为修复初始化而放松编号保护。"""
        store = NewsStore(self.directory / "target.db")
        store.import_snapshot(self.directory / "seed.json")
        result = self.invoke("incoming.json")
        self.assertEqual(result.returncode, 2)
        self.assertIn("冲突", result.stderr)
        self.assertEqual([row["url"] for row in store.list_records()], ["https://example.org/seed"])


if __name__ == "__main__":
    unittest.main()
