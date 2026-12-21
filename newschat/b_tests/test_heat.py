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
        sel = retrieval.resolve(ChatRequest(message="2026-12-20有哪些热点新闻？"), State(), rows)
        ids = [r.id for r in sel.refs]
        self.assertEqual(len(ids), 3)
        # 澳门回归（热事件）排第一，且 2 和 3 只取 1 篇代表，另两槽留给不同事件 4 和 1
        self.assertEqual(ids[0], 2)
        self.assertNotIn(3, ids)
        self.assertEqual(set(ids), {2, 4, 1})

    # UTC 23:xx（北京时间次日 07:xx）应按北京时间归入次日，避免清晨 0:00-8:00 漏判“今天”。
    async def test_utc_early_morning_matches_beijing_date(self) -> None:
        from app.core.contracts import Filters
        from app.services import retrieval

        row = News(
            id=2276,
            title="巴西总统卢拉宣布新外长人选",
            source="新华社",
            url="https://xinhua.example/2276",
            summary="新华社里约热内卢12月20日电，巴西总统卢拉宣布新外长人选。",
            published_at="2026-12-20T23:39:17.000000Z",
        )
        self.assertEqual(retrieval.published_date(row.published_at).isoformat(), "2026-12-21")
        self.assertTrue(retrieval.matches(row, Filters(date="2026-12-21")))
        self.assertFalse(retrieval.matches(row, Filters(date="2026-12-20")))
        with patch.object(data_service, "list_news", return_value=[row]):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                hit = (await client.get("/api/news", params={"date": "2026-12-21"})).raise_for_status().json()["items"]
                miss = (await client.get("/api/news", params={"date": "2026-12-20"})).raise_for_status().json()["items"]
                self.assertEqual([item["id"] for item in hit], [2276])
                self.assertEqual(miss, [])

    # 流式问答接口应返回 SSE 增量事件与最终校验结果，并正常更新会话状态。
    async def test_chat_stream_endpoint(self) -> None:
        import json
        from app.core.contracts import Answer
        from app.services import llm

        row = News(
            id=301,
            title="世界人工智能合作组织在上海运行",
            source="人民网",
            url="https://people.example/301",
            summary="世界人工智能合作组织在上海启动实体化运行。",
            published_at="2026-12-20T10:00:00Z",
        )

        async def fake_stream(message, refs, history):
            yield ("delta", "这是")
            yield ("delta", "流式回答 [301]")
            yield ("done", Answer(answer="这是流式回答 [301]", mode="model"))

        with patch.object(data_service, "list_news", return_value=[row]), \
             patch.object(llm, "stream_answer", side_effect=fake_stream):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                resp = await client.post("/api/chat/stream", json={"message": "世界人工智能合作组织"})
                self.assertEqual(resp.status_code, 200)
                self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
                events = [
                    json.loads(line[5:].strip())
                    for line in resp.text.splitlines()
                    if line.startswith("data:")
                ]
                deltas = [e["content"] for e in events if e["type"] == "delta"]
                done = [e["result"] for e in events if e["type"] == "done"]
                self.assertEqual("".join(deltas), "这是流式回答 [301]")
                self.assertEqual(len(done), 1)
                self.assertEqual(done[0]["mode"], "model")
                self.assertEqual(done[0]["display_ids"], [301])
                self.assertTrue(done[0]["list_updated"])

    # “新华社今天发了哪些新闻？”等提问不应把“发了哪些/发布3篇”误解析为正文检索主题词。
    def test_filler_strips_publish_and_question_words(self) -> None:
        from app.core.contracts import Filters
        from app.services import retrieval

        f1 = retrieval.parse_filters("新华社今天发了哪些新闻？", Filters(), [])
        f2 = retrieval.parse_filters("给我列举新华社今天发布的3篇新闻", Filters(), [])
        self.assertEqual(f1.topic, "")
        self.assertEqual(f2.topic, "")

    # 流式响应在未收到 finish_reason=stop 或 [DONE] 前中断时，不能把半截内容判为成功。
    async def test_stream_truncated_falls_back_to_local(self) -> None:
        import os
        from app.services import llm

        row = News(
            id=401,
            title="测试新闻",
            source="人民网",
            url="https://people.example/401",
            summary="这是一段完整摘要。",
            published_at="2026-12-21T01:00:00Z",
        )

        class FakeResp:
            def raise_for_status(self) -> None:
                return None

            async def aiter_lines(self):
                yield 'data: {"choices":[{"delta":{"content":"半截内容 [401]"},"finish_reason":null}]}'

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        with patch.dict(os.environ, DEEPSEEK_API_KEY="sk-test", DEEPSEEK_TIMEOUT_SECONDS="10"), \
             patch.object(httpx.AsyncClient, "stream", return_value=FakeResp()):
            events = [ev async for ev in llm.stream_answer("概括", [row], [])]
        done = [payload for kind, payload in events if kind == "done"]
        self.assertEqual(len(done), 1)
        self.assertEqual(done[0].mode, "local")
        self.assertEqual(done[0].fallback_reason, "模型回答未正常结束")

    # 会话持久化后模拟服务重启（清空内存 sessions 并重新加载），原上下文可无缝恢复续聊。
    def test_session_persistence_restores_context_after_restart(self) -> None:
        import os
        import tempfile
        from pathlib import Path
        from uuid import uuid4
        import lite_main
        from app.core.contracts import Filters, State

        with tempfile.TemporaryDirectory() as tmpdir:
            session_file = Path(tmpdir) / "sessions.db.json"
            cid = uuid4()
            with patch.dict(os.environ, NEWSCHAT_DATA_MODE="live", NEWSCHAT_SESSIONS_PATH=str(session_file)):
                lite_main.sessions.clear()
                lite_main.sessions[cid] = State(
                    display_ids=[10, 20],
                    selected_ids=[10],
                    filters=Filters(topic="人工智能", source="新华社", date="2026-12-21"),
                    history=[("问1", "答1 [10]")],
                )
                lite_main._save_sessions()
                lite_main.sessions.clear()
                lite_main._load_sessions()
                self.assertIn(cid, lite_main.sessions)
                restored = lite_main.sessions[cid]
                self.assertEqual(restored.display_ids, [10, 20])
                self.assertEqual(restored.selected_ids, [10])
                self.assertEqual(restored.filters.source, "新华社")
                self.assertEqual(restored.history, [("问1", "答1 [10]")])
                lite_main.sessions.clear()

    # 实体与关键词不得把“中国政府/外交部长王毅”切残，且摘要等长修改时缓存必须失效。
    def test_detail_no_broken_words_and_cache_invalidation(self) -> None:
        from app.services import news_detail, news_heat

        row = News(
            id=501,
            title="外交部长王毅出席中国政府合作论坛",
            source="新华社",
            url="https://xinhua.example/501",
            summary="外交部长王毅表示中国政府将持续推进合作。",
            published_at="2026-12-21T01:00:00Z",
        )
        detail = news_detail.build_detail(501, [row])
        all_tags = detail["keywords"] + detail["entities"]
        self.assertFalse(any("国政府" in t and "中国政府" not in t for t in all_tags))
        self.assertFalse(any("交部长" in t and "外交部长" not in t for t in all_tags))

        # 民航、图书馆、医保、艺术展四类不同题材均不得出现截断残词。
        diverse = [
            News(id=511, title="C919国产大飞机新航线首飞成功", source="新华社", url="https://x/511",
                 summary="中国东方航空C919国产大飞机执飞上海至成都航线，民航运力提升。", published_at="2026-12-21T01:00:00Z"),
            News(id=512, title="国家图书馆推出特展助力大众了解中华文化", source="人民网", url="https://x/512",
                 summary="国家图书馆举办古籍展览，让读者深入了解中华文化与非物质文化遗产。", published_at="2026-12-21T01:00:00Z"),
            News(id=513, title="2026年前三季度分娩镇痛医保基金支出超11亿元", source="新华社", url="https://x/513",
                 summary="据国家医保局消息，分娩镇痛全面纳入基本医保，生育支持政策持续推进。", published_at="2026-12-21T01:00:00Z"),
            News(id=514, title="丝绸之路文物艺术展在沪启幕", source="人民网", url="https://x/514",
                 summary="本次大展涵盖上海博物馆、陕西历史博物馆等机构珍贵藏品。", published_at="2026-12-21T01:00:00Z"),
        ]
        d511 = news_detail.build_detail(511, diverse)
        d512 = news_detail.build_detail(512, diverse)
        d513 = news_detail.build_detail(513, diverse)
        d514 = news_detail.build_detail(514, diverse)
        self.assertIn("国产大飞机", d511["keywords"])
        self.assertIn("C919", d511["entities"])
        self.assertNotIn("产大飞机", d511["keywords"])
        self.assertIn("中华文化", d512["keywords"])
        self.assertNotIn("解中华文化", d512["keywords"])
        self.assertIn("分娩镇痛", d513["keywords"])
        self.assertNotIn("镇痛医保基金支", d513["keywords"])
        self.assertNotIn("出超", d513["keywords"])
        self.assertIn("上海博物馆", d514["entities"])
        self.assertFalse(any("次大展" in e for e in d514["entities"]))

        # 等长修改摘要后，缓存键必须变化，向量同步更新。
        row_a = News(id=601, title="测试缓存A", source="人民网", url="https://p/601",
                     summary="人工智能芯片研发取得重大突破", published_at="2026-12-21T01:00:00Z")
        row_b = News(id=601, title="测试缓存A", source="人民网", url="https://p/601",
                     summary="新能源光伏电站建设迎来新高潮", published_at="2026-12-21T01:00:00Z")
        self.assertEqual(len(row_a.summary), len(row_b.summary))
        _, vec_a = news_heat.score_and_vectors([row_a])
        _, vec_b = news_heat.score_and_vectors([row_b])
        self.assertNotEqual(vec_a[601], vec_b[601])

    # 明确要求“两条特定主题新闻”时应严格返回不超过 2 条，且不混入仅弱沾边的无关报道。
    def test_requested_limit_and_weak_hit_filtering(self) -> None:
        from app.core.contracts import ChatRequest, State
        from app.services import retrieval

        rows = [
            News(id=701, title="世界人工智能合作组织理事会在上海举行", source="人民网", url="https://p/701",
                 summary="世界人工智能合作组织正式启动实体化运行。", published_at="2026-12-20T10:00:00Z"),
            News(id=702, title="世界人工智能合作组织审议通过议事规则", source="新华社", url="https://x/702",
                 summary="世界人工智能合作组织推动多边治理合作。", published_at="2026-12-20T11:00:00Z"),
            News(id=703, title="世界人工智能合作组织发布年度报告", source="人民网", url="https://p/703",
                 summary="世界人工智能合作组织总结年度工作进展。", published_at="2026-12-20T12:00:00Z"),
            News(id=704, title="冬季滑雪场迎来客流高峰", source="人民网", url="https://p/704",
                 summary="当地文旅部门积极组织冰雪旅游活动。", published_at="2026-12-20T12:00:00Z"),
        ]
        sel_two = retrieval.resolve(ChatRequest(message="给我两条世界人工智能合作组织的新闻"), State(), rows)
        self.assertEqual(len(sel_two.refs), 2)
        self.assertNotIn(704, [r.id for r in sel_two.refs])

        # 仅 2 篇高相关 + 1 篇弱沾边“组织”时，即使未限制条数也不混入无关报道 704。
        sel_clean = retrieval.resolve(ChatRequest(message="世界人工智能合作组织"), State(), [rows[0], rows[1], rows[3]])
        self.assertEqual({r.id for r in sel_clean.refs}, {701, 702})
