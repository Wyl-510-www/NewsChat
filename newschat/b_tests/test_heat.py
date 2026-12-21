# 使用临时配置验证上游来源权重、同事件聚合热度、时效区分及 API 热度字段，不调用新闻源或模型。
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from app.core.contracts import News
from app.services import data_service, news_heat
from lite_main import app


# 热度只用于浏览列表，不改变聊天中的稳定清单。
class HeatTests(unittest.IsolatedAsyncioTestCase):
    # 准备独立来源配置，覆盖权重与缺省值分支。
    def setUp(self) -> None:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "sources.json"
        self.path.write_text(json.dumps([
            {"name": "人民网", "weight": 3.0}, {"name": "新华社", "weight": 2.0},
            {"name": "Readhub", "weight": 1.5}, {"name": "其他"}
        ]), encoding="utf-8")
        self.enterContext(patch.dict(os.environ, NEWSCHAT_SOURCES_PATH=str(self.path)))

    # 核对上游实际来源配置权重，而不是用随机数或选读次数替代。
    def test_weights(self) -> None:
        self.assertEqual(news_heat.source_weights(), {"人民网": 3.0, "新华社": 2.0,
                                                     "Readhub": 1.5, "其他": 1.0})
        self.path.write_text('[{"name":"甲","weight":-1}]', encoding="utf-8")
        with self.assertRaises(ValueError):
            news_heat.source_weights()

    # 独立单篇返回基础权重，包括未知来源；原始输入顺序和发布时间均不改变。
    async def test_api_heat(self) -> None:
        rows = [
            News(id=i, title="新闻", source=source, summary="摘要", url=f"https://example.org/{i}")
            for i, source in enumerate(["新华社", "人民网", "Readhub", "未知"], 1)
        ]
        with patch.object(data_service, "list_news", return_value=rows):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                items = (await client.get("/api/news")).raise_for_status().json()["items"]
                self.assertEqual([r["heat"] for r in items], [2.0, 3.0, 1.5, 1.0])
                self.assertEqual([r["related_count"] for r in items], [1, 1, 1, 1])
                self.assertEqual([r["id"] for r in items], [1, 2, 3, 4])
                self.assertTrue(all(r["published_at"] is None for r in items))

    # 同一事件跨源报道累加权重且保留原记录与 ID；同 URL 去重；单源筛选不丢失全库事件热度。
    async def test_event_cluster_heat_and_url_dedup(self) -> None:
        rows = [
            News(
                id=10,
                title="世界人工智能合作组织进入实体化运行新阶段",
                source="人民网",
                url="https://people.example/10",
                summary="世界人工智能合作组织正式启动实体化运行。",
                published_at="2026-12-19T10:00:00Z",
            ),
            News(
                id=20,
                title="新华社快讯：世界人工智能合作组织进入实体化运行新阶段",
                source="新华社",
                url="https://xinhua.example/20",
                summary="世界人工智能合作组织正式启动实体化运行，各方代表出席。",
                published_at="2026-12-19T09:00:00Z",
            ),
            News(
                id=21,
                title="新华社消息丨世界人工智能合作组织进入实体化运行新阶段",
                source="新华社",
                url="https://xinhua.example/20",  # 重复 URL 不重复累加
                summary="世界人工智能合作组织正式启动实体化运行。",
                published_at="2026-12-19T09:00:00Z",
            ),
            News(
                id=30,
                title="河湾市新建社区图书馆正式向市民免费开放",
                source="人民网",
                url="https://people.example/30",
                summary="该图书馆新增大量自习座位并延长晚间开放时间。",
                published_at="2026-12-19T10:00:00Z",
            ),
        ]
        with patch.object(data_service, "list_news", return_value=rows):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                all_items = (await client.get("/api/news")).raise_for_status().json()["items"]
                by_id = {item["id"]: item for item in all_items}
                # 10 与 20/21 为同一事件，按 URL 去重后为 2 篇（人民网 3.0 + 新华社 2.0 + 跨源 0.5 + 时效）
                self.assertEqual(by_id[10]["related_count"], 2)
                self.assertEqual(by_id[20]["related_count"], 2)
                self.assertEqual(by_id[30]["related_count"], 1)
                self.assertGreater(by_id[10]["heat"], by_id[30]["heat"])
                self.assertEqual(by_id[10]["heat"], round(3.0 + 2.0 + 0.5 + 0.9, 1))

                # 按来源筛选后仍保留基于全库计算的事件热度与关联数
                filtered = (await client.get("/api/news", params={"source": "人民网"})).raise_for_status().json()["items"]
                self.assertEqual([item["id"] for item in filtered], [10, 30])
                self.assertEqual(filtered[0]["heat"], by_id[10]["heat"])
                self.assertEqual(filtered[0]["related_count"], 2)

    # 同源单篇新闻按发布时效区分热度，未知发布时间不补造且不获得时效加成。
    def test_recency_differentiates_same_source_and_preserves_unknown_time(self) -> None:
        rows = [
            News(
                id=1,
                title="国产大飞机C919新开上海至澳门定期航线",
                source="新华社",
                url="https://xinhua.example/1",
                summary="首航顺利完成。",
                published_at="2026-12-19T12:00:00Z",
            ),
            News(
                id=2,
                title="厄瓜多尔沿海地区发生持续强降雨天气",
                source="新华社",
                url="https://xinhua.example/2",
                summary="当地启动应急响应。",
                published_at="2026-12-18T12:00:00Z",
            ),
            News(
                id=3,
                title="某科技公司发布新一代开源语音助手模型",
                source="新华社",
                url="https://xinhua.example/3",
                summary="支持多语种实时交互。",
                published_at=None,
            ),
        ]
        scored = news_heat.score_news_items(rows)
        self.assertGreater(scored[1].heat, scored[2].heat)
        self.assertGreater(scored[2].heat, scored[3].heat)
        self.assertEqual(scored[3].heat, 2.0)

    # 宽泛主题或超出时间窗的报道不误合并。
    def test_broad_topic_and_out_of_window_not_merged(self) -> None:
        rows = [
            News(
                id=1,
                title="新华社消息丨第十四届中国郑州国际少林武术大赛在郑州开幕",
                source="新华社",
                url="https://xinhua.example/1",
                summary="来自多国运动员参赛。",
                published_at="2026-12-19T10:00:00Z",
            ),
            News(
                id=2,
                title="新华社消息丨2026乡村振兴与产业发展大会在京开幕",
                source="新华社",
                url="https://xinhua.example/2",
                summary="会议聚焦现代农业发展。",
                published_at="2026-12-19T10:30:00Z",
            ),
            News(
                id=3,
                title="四部门约谈哈尔滨市人民政府主要负责人",
                source="人民网",
                url="https://people.example/3",
                summary="要求限期整改相关问题。",
                published_at="2026-12-19T10:00:00Z",
            ),
            News(
                id=4,
                title="四部门约谈哈尔滨市人民政府主要负责人",
                source="新华社",
                url="https://xinhua.example/4",
                summary="要求限期整改相关问题。",
                published_at="2026-12-10T10:00:00Z",  # 超过 72 小时时间窗
            ),
        ]
        scored = news_heat.score_news_items(rows)
        self.assertEqual(scored[1].related_count, 1)
        self.assertEqual(scored[2].related_count, 1)
        self.assertEqual(scored[3].related_count, 1)
        self.assertEqual(scored[4].related_count, 1)

    # 详情接口返回原文链接、热度、关联数、关键词、实体和相似报道；不存在返回 404。
    async def test_news_detail_endpoint(self) -> None:
        rows = [
            News(
                id=10,
                title="世界人工智能合作组织进入实体化运行新阶段",
                source="人民网",
                url="https://people.example/10",
                summary="世界人工智能合作组织理事会全体会议在上海举行，审议通过议事规则。",
                published_at="2026-12-19T10:00:00Z",
            ),
            News(
                id=20,
                title="王毅宣布世界人工智能合作组织正式投入实体化运行",
                source="新华社",
                url="https://xinhua.example/20",
                summary="外交部长王毅在上海出席世界人工智能合作组织理事会全体会议并提出四点建议。",
                published_at="2026-12-19T11:00:00Z",
            ),
        ]
        with patch.object(data_service, "list_news", return_value=rows):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                detail = (await client.get("/api/news/10/detail")).raise_for_status().json()
                self.assertEqual(detail["id"], 10)
                self.assertEqual(detail["url"], "https://people.example/10")
                self.assertEqual(detail["related_count"], 2)
                self.assertTrue(detail["keywords"])
                self.assertTrue(detail["entities"])
                self.assertEqual([item["id"] for item in detail["similar_news"]], [20])
                missing = await client.get("/api/news/999/detail")
                self.assertEqual(missing.status_code, 404)

    # 问“热点/热门/最热”时按事件热度优先且尽量选出 3 个不同事件，不被同事件重复占满。
    def test_hot_query_picks_distinct_events(self) -> None:
        from app.core.contracts import ChatRequest, State
        from app.services import retrieval

        rows = [
            News(id=1, title="伊朗议会批准博瓦尔德正式出任石油部长", source="新华社",
                 url="https://xinhua.example/1", summary="伊朗议会通过信任投票。", published_at="2026-12-20T10:21:00Z"),
            News(id=2, title="澳门举行升旗仪式和酒会庆祝回归祖国27周年", source="人民网",
                 url="https://people.example/2", summary="澳门特别行政区举行升旗仪式庆祝回归27周年。", published_at="2026-12-20T10:10:00Z"),
            News(id=3, title="澳门举行升旗仪式和酒会庆祝回归祖国27周年", source="新华社",
                 url="https://xinhua.example/3", summary="澳门特别行政区举行升旗仪式和酒会庆祝回归祖国27周年。", published_at="2026-12-20T10:07:00Z"),
            News(id=4, title="冰雪新疆热气腾腾冬季旅游持续升温", source="人民网",
                 url="https://people.example/4", summary="新疆多地滑雪场迎来客流高峰。", published_at="2026-12-20T09:57:00Z"),
        ]
        sel = retrieval.resolve(ChatRequest(message="今天有哪些热点新闻？"), State(), rows)
        ids = [r.id for r in sel.refs]
        self.assertEqual(len(ids), 3)
        # 澳门回归（热事件）排第一，且 2 和 3 只取 1 篇代表，另两槽留给不同事件 4 和 1
        self.assertEqual(ids[0], 2)
        self.assertNotIn(3, ids)
        self.assertEqual(set(ids), {2, 4, 1})
