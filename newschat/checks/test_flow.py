# 从网页使用的 HTTP 接口验证共同样例，全程无需联网。
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from lite_main import app, sessions
from app.services import data_service


# 每个用例隔离会话并禁止使用真实密钥。
class FlowTests(unittest.TestCase):
    # 清空内存，准备进程内客户端。
    def setUp(self) -> None:
        sessions.clear()
        self.enterContext(patch.dict(os.environ, DEEPSEEK_API_KEY="", NEWSCHAT_DATA_MODE="mock"))
        self.client = self.enterContext(TestClient(app))

    # 发问并检查状态码与有序引用。
    def ask(self, message: str, expected: list[int], cid: str | None = None, **kwargs: object) -> dict:
        response = self.client.post("/api/chat", json={
            "message": message, "conversation_id": cid, **kwargs,
        })
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual([row["id"] for row in body["references"]], expected)
        if expected:
            self.assertEqual(body["mode"], "local")
        return body

    # 检查页面、采集和新闻列表。
    def test_startup(self) -> None:
        self.assertIn("NewsChat", self.client.get("/").text)
        self.assertEqual(self.client.post("/api/collect").json()["mode"], "mock")
        rows = self.client.get("/api/news").json()["items"]
        self.assertEqual([row["id"] for row in rows], [83, 41, 72])

    # 把原第二条移到第一位，验证追问与比较仍依据旧清单。
    def test_reorder_and_compare(self) -> None:
        first = self.ask("列出三条新闻", [83, 41, 72])
        cid = first["conversation_id"]
        self.assertEqual(first["display_ids"], [83, 41, 72])
        a, b, c = data_service.SAMPLES
        with patch.object(data_service, "list_news", return_value=[b, c, a]):
            follow = self.ask("第二条说了什么", [41], cid)
            self.assertEqual(follow["display_ids"], first["display_ids"])
            self.ask("它和第一条有什么不同？", [41, 83], cid)

    # 清空一个窗口后，新旧编号均不泄漏历史，另一个窗口仍可追问。
    def test_reset_and_isolation(self) -> None:
        a, b = [self.ask("列出新闻", [83, 41, 72])["conversation_id"] for _ in range(2)]
        self.assertNotEqual(a, b)
        new = self.client.post("/api/chat/reset", json={"conversation_id": a}).json()["conversation_id"]
        self.assertNotEqual(new, a)
        for cid in (new, a, None):
            result = self.ask("第二条说了什么", [], cid)
            self.assertEqual(result["mode"], "clarify")
            self.assertIn("先列出新闻", result["answer"])
        self.ask("第二条说了什么", [41], b)

    # 拒绝无效输入，材料消失后不把其他文章当成原文章。
    def test_invalid_selection(self) -> None:
        self.assertEqual(self.client.post("/api/chat", json={"message": "  "}).status_code, 422)
        cid = self.ask("列出新闻", [83, 41, 72])["conversation_id"]
        self.assertEqual(self.ask("第四条呢", [], cid)["mode"], "clarify")
        self.assertEqual(self.ask("它呢", [], cid)["mode"], "clarify")
        self.ask("总结", [72], cid, selected_ids=[72])
        with patch.object(data_service, "list_news", return_value=[]):
            self.assertIn("失效", self.ask("第二条呢", [], cid)["answer"])
        self.assertEqual(self.ask("天气如何", [])["mode"], "insufficient")
