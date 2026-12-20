# 页面联调检查：筛选、范围提示、单轮/多轮切换与四种运行模式必须存在，防止后续合并把页面改回退。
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

    # 左侧更新、搜索、来源/时间筛选、右侧范围/清单、单轮切换、新对话与输入框都要在页面上。
    def test_page_controls(self) -> None:
        for marker in (
            'id="collect"',
            'id="filterQ"',
            'id="filterSource"',
            'id="filterRange"',
            'id="range"',
            'id="scope"',
            'id="singleTurn"',
            'id="reset"',
            'id="message"',
        ):
            self.assertIn(marker, self.html)

    # 四种运行模式、回退原因、单轮对照、采集部分失败/失败、上次成功更新以及左栏筛选范围说明都要能显示。
    def test_page_marks_modes(self) -> None:
        for label in (
            "本地材料",
            "模型回答",
            "等待澄清",
            "证据不足",
            "回退原因",
            "单轮对照",
            "部分来源更新",
            "采集失败",
            "上次成功更新",
            "左栏筛选",
            "只影响列表展示",
            "不改问答检索",
            "已取消选择",
            "被左栏筛选隐藏",
            "本轮清单：已更新",
            "本轮清单：未更新",
        ):
            self.assertIn(label, self.html)

    # 聊天超时必须大于后端模型预算（最大 120 秒），否则模型还没回退页面就先报超时；普通请求仍为 20 秒。
    def test_timeout_budget(self) -> None:
        self.assertIn("CHAT_TIMEOUT = 135000", self.html)
        self.assertIn("DEFAULT_TIMEOUT = 20000", self.html)
        self.assertIn("request('chat', data, CHAT_TIMEOUT)", self.html)


if __name__ == "__main__":
    unittest.main()
