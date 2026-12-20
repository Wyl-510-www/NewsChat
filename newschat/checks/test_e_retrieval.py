# E 的检索与上下文回归测试。全部使用固定虚构样本，不依赖 C 的实时数据或模型密钥。
import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core import contracts
from app.core.contracts import News
from app.services import data_service, retrieval
from app.services.search_index import features, search
from lite_main import app, sessions


# 用最小语料同时构造同题异源、同源异题和未知日期。
def article(i: int, title: str, source: str, day: str | None, summary: str) -> News:
    return News(
        id=i,
        title=title,
        source=source,
        published_at=day,
        summary=summary,
        url=f"https://example.org/{i}",
    )


ROWS = [
    article(83, "夜间公交", "青禾日报", "2026-03-01", "公交延时"),
    article(41, "高校公交", "湖畔周刊", "2026-03-02T08:00:00+08:00", "公交增站"),
    article(72, "河湾图书馆", "湖畔周刊", "2026-03-02", "自习预约"),
    article(64, "夜间公交", "新华网", None, "公交预约"),
    article(15, "AI 与机器人", "新华网", "2026-03-01", "展览开幕"),
]


# 检查检索排序及接口返回的有序证据。
class RetrievalTests(unittest.TestCase):
    # 每例只在临时数据和无密钥环境中执行。
    def setUp(self) -> None:
        sessions.clear()
        self.addCleanup(sessions.clear)
        self.enterContext(
            patch.dict(os.environ, DEEPSEEK_API_KEY="", NEWSCHAT_DATA_MODE="mock")
        )
        self.enterContext(patch.object(data_service, "list_news", return_value=ROWS))
        self.client = self.enterContext(TestClient(app))
        self.cid = None

    # 保存服务签发的会话编号并检查文章实际顺序。
    def ask(self, message: str, ids: list[int] | set[int], **kwargs: object) -> dict:
        res = self.client.post(
            "/api/chat",
            json={
                "conversation_id": self.cid,
                "message": message,
                **kwargs,
            },
        )
        self.assertEqual(res.status_code, 200)
        result = res.json()
        self.cid = result["conversation_id"]
        actual = [r["id"] for r in result["references"]]
        if isinstance(ids, set):
            self.assertCountEqual(actual, ids, message)
        else:
            self.assertEqual(actual, ids, message)
        return result

    # 主题词来自标题或摘要，不能用不相关材料凑数。
    def test_relevance(self) -> None:
        self.ask("列出图书馆新闻", [72])
        self.ask("自习预约", [72, 64])
        self.ask("Ａｉ", [15])
        self.assertEqual(self.ask("深海勘探新闻", [])["mode"], "insufficient")
        self.assertEqual(features(" 图 书馆 "), {"图书": 1, "书馆": 1, "图书馆": 1})
        self.assertEqual(len(search(ROWS, "", 10)), 3)

    # 同分沿用输入顺序，明确命中的标题应排在只命中摘要的新闻之前。
    def test_ranking(self) -> None:
        rows = [article(i, "开幕", "本地", None, "书展") for i in range(4)]
        rows.append(article(9, "书展", "本地", None, "开幕"))
        self.assertEqual([n.id for n in search(rows, "书展")], [9, 0, 1])

    # 主题、来源和日期相互独立，替换一个条件保留另外两个。
    def test_filter_chain(self) -> None:
        self.ask("公交新闻", {83, 41, 64})
        self.ask("只看湖畔周刊", [41])
        self.ask("只看2026-03-02", [41])
        self.ask("全部来源", [41])
        self.ask("不限时间", {83, 41, 64})
        self.ask("只看新华社", [64])
        self.ask("换个话题，图书馆新闻", [72])
        self.ask("它呢", [72])
        self.assertEqual(self.ask("第二条呢", [])["mode"], "clarify")

    # 过滤条件不依赖最近三轮的文本，重置后不能泄露给其他窗口。
    def test_memory(self) -> None:
        order = self.ask("公交", {83, 41, 64})["display_ids"]
        for _ in range(4):
            self.ask("第二条", [order[1]])
        self.ask("只看湖畔周刊", [41])
        self.assertEqual(len(next(iter(sessions.values())).history), 3)
        self.cid = self.client.post(
            "/api/chat/reset", json={"conversation_id": self.cid}
        ).json()["conversation_id"]
        self.ask("只看湖畔周刊", [41, 72])

    # 无结果时保留上一份有效清单，成功换题才更新编号。
    def test_switch(self) -> None:
        self.ask("公交新闻", {83, 41, 64})
        self.ask("只看青禾日报", [83])
        self.ask("改看湖畔周刊", [41])
        result = self.ask("换个话题，深海科考", [])
        self.assertEqual(result["display_ids"], [41])
        self.assertEqual(result["mode"], "insufficient")
        self.ask("它呢", [41])
        self.ask("换个话题，图书馆", [72])
        self.ask("它呢", [72])

    # 直接从 B 提供的条件开始，验证仅提出新条件，不提前修改原会话。
    @unittest.skipUnless(hasattr(contracts, "Filters"), "需要 main 的共享筛选接口")
    def test_shared_filters(self) -> None:
        old = contracts.Filters(topic="公交", date="2026-03-02")
        state = contracts.State(filters=old)
        chosen = retrieval.resolve(
            contracts.ChatRequest(message="只看湖畔周刊"), state, ROWS
        )
        self.assertEqual([n.id for n in chosen.refs], [41])
        self.assertEqual(
            chosen.filters, contracts.Filters("公交", "湖畔周刊", "2026-03-02")
        )
        self.assertEqual(state.filters, old)
        self.assertIsNone(
            retrieval.resolve(
                contracts.ChatRequest(message="第二条"), state, ROWS
            ).filters
        )
        self.assertEqual(
            retrieval.resolve(
                contracts.ChatRequest(message="列出新闻"), state, ROWS
            ).filters,
            contracts.Filters(),
        )

    # 单轮对照不读取也不覆盖多轮条件和显示顺序。
    @unittest.skipUnless(hasattr(contracts, "Filters"), "需要 main 的单轮对照接口")
    def test_single_turn_isolation(self) -> None:
        self.ask("公交新闻", {83, 41, 64})
        self.ask("只看湖畔周刊", [41])
        state = next(iter(sessions.values()))
        self.assertEqual(
            state.filters, contracts.Filters(topic="公交", source="湖畔周刊")
        )
        self.ask("只看湖畔周刊", [41, 72], single_turn=True)
        self.assertFalse(self.ask("第二条", [], single_turn=True)["list_updated"])
        self.assertFalse(self.ask("它呢", [41])["list_updated"])
        self.assertEqual(state.filters.topic, "公交")

    # 日期范围应可序列化并在跨月时保留两端和天数。
    def test_date_span(self) -> None:
        from datetime import date

        self.assertEqual(
            retrieval.date_filter("近三天", date(2026, 3, 2)), "2026-02-28/2026-03-02"
        )
        filters = retrieval.Filters("公交", "", "2026-03-01/2026-03-02")
        self.assertEqual(
            [r.id for r in ROWS if retrieval.matches(r, filters)], [83, 41, 72, 15]
        )

    # 无效日期要澄清，日期未知的材料不能进入有时间约束的清单。
    def test_missing_and_bad_dates(self) -> None:
        self.ask("2026年3月1日的公交新闻", [83])
        self.assertEqual(self.ask("2026-02-30", [])["mode"], "clarify")
        self.assertEqual(self.ask("只看新华社", [])["mode"], "insufficient")
        self.ask("第一条", [83])

    # 明确选择优先，纠正与比较不改变上次列出的清单。
    def test_references(self) -> None:
        self.ask("列出三条新闻", [83, 41, 72])
        self.ask("第二条", [72], selected_ids=[72, 72])
        self.ask("不是第三条，是第二条", [41])
        self.ask("第 １ 篇和它对比", [83, 41])
        self.ask("这两条呢", [83, 41])
        self.assertEqual(self.ask("它呢", [])["mode"], "clarify")
        self.assertEqual(self.ask("第0条", [])["mode"], "clarify")
        self.ask("第三条", [72])
