# B 独立回归，使用异步进程内请求，不调用真实模型或新闻源。
import asyncio
import os
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch
from uuid import UUID

import httpx

from app.core.contracts import Filters, Selection
from app.services import data_service, retrieval
from lite_main import app, sessions


# 每个测试在独立事件循环中运行。
class ApiTests(IsolatedAsyncioTestCase):
    # 清空会话并注入本地传输。
    async def asyncSetUp(self) -> None:
        sessions.clear()
        self.enterContext(patch.dict(os.environ, DEEPSEEK_API_KEY="", NEWSCHAT_DATA_MODE="mock"))
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"))

    # 发问并取得一次性响应。
    async def ask(self, message: str, **options: object) -> dict:
        response = await self.client.post("/api/chat", json=dict(message=message, **options))
        return response.raise_for_status().json()

    # 部分失败保留计数，整次网络失败仍可读旧列表。
    async def test_collect(self) -> None:
        report = dict(mode="ok", added=1, duplicates=2, sources=[
            dict(source="甲", ok=True, added=1, duplicates=2),
            dict(source="乙", ok=False, reason="超时")])
        with patch.object(data_service, "collect", return_value=report) as call:
            result = (await self.client.post("/api/collect", json={"url":"ignored"})).json()
            call.assert_awaited_once_with()
            self.assertEqual((result["mode"], result["added"], result["duplicates"]), ("partial", 1, 2))
        with patch.object(data_service, "collect", side_effect=TimeoutError):
            self.assertEqual((await self.client.post("/api/collect")).json()["mode"], "failed")
            self.assertEqual(len((await self.client.get("/api/news")).json()["items"]), 3)

        request = httpx.Request("GET", "https://example.org")
        error = httpx.HTTPStatusError("不可用", request=request, response=httpx.Response(503))
        with patch.object(data_service, "collect", side_effect=error):
            self.assertEqual((await self.client.post("/api/collect")).json()["mode"], "failed")

    # 日期按原始发布时间匹配，详情仍使用同一列表结构。
    async def test_news(self) -> None:
        row = data_service.SAMPLES[1].model_copy(update={"published_at":"2026-01-02T09:00:00"})
        with patch.object(data_service, "list_news", return_value=[row]):
            params = dict(keyword="高校", source=row.source, date="2026-01-02", id=41)
            self.assertEqual((await self.client.get("/api/news", params=params)).json()["items"],
                             [row.model_dump()])
        self.assertFalse((await self.client.get("/api/news", params=params)).json()["items"])
        with patch.object(data_service, "list_news", side_effect=OSError):
            self.assertEqual((await self.client.get("/api/news")).status_code, 503)
        self.assertEqual((await self.client.get("/api/news?date=bad")).status_code, 422)
        for path, data in [("chat/reset", {"conversation_id":"bad"}), ("chat", {"message":" "})]:
            self.assertEqual((await self.client.post("/api/"+path, json=data)).status_code, 422)

    # 双窗口并发和同窗口连续请求不串写，单轮不消费旧状态。
    async def test_windows(self) -> None:
        a, b = await asyncio.gather(self.ask("列出新闻"), self.ask("总结", selected_ids=[72]))
        cid = a["conversation_id"]
        state = sessions[UUID(cid)]
        self.assertEqual((await self.ask("第二条", conversation_id=cid, single_turn=True))["mode"], "clarify")
        self.assertEqual(len(state.history), 1)
        await asyncio.gather(*(self.ask(f"第二条 {i}", conversation_id=cid) for i in range(4)))
        self.assertEqual([q for q, _ in state.history], [f"第二条 {i}" for i in (1,2,3)])
        self.assertEqual(state.selected_ids, [41])
        reset = await self.client.post("/api/chat/reset", json={"conversation_id":cid})
        self.assertNotIn(UUID(cid), sessions)
        self.assertFalse(sessions[UUID(reset.json()["conversation_id"])].history)
        self.assertEqual((await self.ask("它", conversation_id=b["conversation_id"]))["references"][0]["id"],72)

    # 用替身验收 E 的筛选交接，不实现检索算法。
    async def test_filters(self) -> None:
        selection = Selection(refs=list(data_service.SAMPLES), filters=Filters(topic="公交"))
        with patch.object(retrieval, "resolve", return_value=selection):
            result = await self.ask("公交")
        self.assertEqual(sessions[UUID(result["conversation_id"])].filters, selection.filters)

    # 连续检索可得到相同清单，只有真正替换清单时才记录更新。
    async def test_list_updated(self) -> None:
        first = await self.ask("列出三条新闻")
        cid = first["conversation_id"]
        self.assertTrue(first["list_updated"])
        for question, updated in (("列出三条新闻", True), ("第二条说了什么", False),
                                  ("第四条呢", False)):
            result = await self.ask(question, conversation_id=cid)
            self.assertEqual(result["display_ids"], first["display_ids"])
            self.assertIs(result["list_updated"], updated)
