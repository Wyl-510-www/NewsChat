# 页面联调检查：筛选、范围提示与四种运行模式必须存在，防止后续合并把页面改回退。
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from lite_main import app


class PageTests(unittest.TestCase):
    # 每个用例禁止使用真实密钥，并复用进程内客户端。
    def setUp(self) -> None:
        self.enterContext(patch.dict(os.environ, DEEPSEEK_API_KEY=""))
        self.client = self.enterContext(TestClient(app))
        self.html = self.client.get("/").text

    # 左侧更新、搜索、来源/时间筛选、右侧范围/清单、新对话与输入框都要在页面上。
    def test_page_controls(self) -> None:
        for marker in (
            'id="collect"',
            'id="filterQ"',
            'id="filterSource"',
            'id="filterRange"',
            'id="range"',
            'id="scope"',
            'id="reset"',
            'id="message"',
        ):
            self.assertIn(marker, self.html)

    # 四种运行模式的标签要能显示，回退原因也要有渲染位置。
    def test_page_marks_modes(self) -> None:
        for label in ("本地材料", "模型回答", "等待澄清", "证据不足", "回退原因"):
            self.assertIn(label, self.html)


if __name__ == "__main__":
    unittest.main()
