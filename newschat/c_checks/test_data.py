"""C 模块离线验收：覆盖真实格式 RSS/Atom、事务隔离、快照冲突与公共接口。"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.services.data_service import DataService, collect, configured_service
from app.services.news_store import NewsStore, SnapshotError
from app.services.rss_collector import FetchResult, Source, parse_feed
from app.utils.news_data import clean_html_tags, normalize_url, parse_publish_date, utc_now, write_json
from app.services.article_service import extract_article

PEOPLE = Source("people", "人民网", "https://example.org/people")
XINHUA = Source("xinhua", "新华社", "https://example.org/xinhua")
RSS = b'''<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><title> News &amp; clean </title><link>https://example.org/a?utm_source=test</link>
<description><![CDATA[<p>Summary &nbsp; text</p><script>bad()</script>]]></description>
<pubDate>Fri, 18 Dec 2026 12:00:00 +0800</pubDate></item>
<item><title>News two</title><link>https://example.org/b</link>
<content:encoded><![CDATA[<p>Body <b>material</b></p>]]></content:encoded></item>
<item><title>Title only</title><link>https://example.org/c</link><pubDate>bad</pubDate></item>
<item><title>Missing link</title></item>
</channel></rss>'''
ATOM = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Atom</title>
<link rel="self" href="https://example.org/api"/><link rel="alternate" href="/article"/>
<summary type="html">&lt;p&gt;Atom summary&lt;/p&gt;</summary>
<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml"><p>First</p><p>Second</p></div></content>
<published>2026-12-18T12:00:00+08:00</published></entry></feed>'''


class ParsingTests(unittest.TestCase):
    """验证上游解析规则抽取后，缺失时间与正文状态符合课程要求。"""

    def test_rss_cleaning_and_missing_date(self) -> None:
        """输入带 HTML、CDATA、非法条目和空日期的 RSS，逐项检查输出。"""
        result = parse_feed(RSS, PEOPLE)
        self.assertEqual((result.received_count, result.rejected_count, len(result.rows)), (4, 1, 3))
        a, b, c = result.rows
        self.assertEqual(a["summary"], "Summary text")
        self.assertEqual(a["url"], "https://example.org/a")
        self.assertEqual(a["publish_date"], "2026-12-18T04:00:00.000000Z")
        self.assertEqual((b["content"], b["content_status"]), ("Body material", "body_available"))
        self.assertIsNone(c["publish_date"])
        self.assertEqual(c["content_status"], "title_only")

    def test_atom_links_and_xhtml(self) -> None:
        """Atom 优先 alternate 链接，保留嵌套正文的单词边界。"""
        row = parse_feed(ATOM, PEOPLE).rows[0]
        self.assertEqual(row["url"], "https://example.org/article")
        self.assertEqual(row["content"], "First Second")

    def test_reject_html_broken_xml_and_entities(self) -> None:
        """拒绝错误 HTML、损坏 XML 与实体声明，正常空 RSS 可以返回零条。"""
        for body in (b"<html>error</html>", b"<rss><channel>",
                     b'<!DOCTYPE rss [<!ENTITY x "x">]><rss><channel/></rss>'):
            self.assertTrue(parse_feed(body, PEOPLE).failed)
        self.assertFalse(parse_feed(b"<rss><channel/></rss>", PEOPLE).failed)

    def test_normalization_and_unsafe_urls(self) -> None:
        """保留文章标识参数，清理跟踪参数；拒绝无效协议及本机 URL。"""
        self.assertEqual(normalize_url("https://EXAMPLE.org/a?id=3&utm_source=x#part"), "https://example.org/a?id=3")
        for url in ("javascript:alert(1)", "http://127.0.0.1/a", "http://localhost/a", "http://a:b@example.org/"):
            with self.assertRaises(ValueError):
                normalize_url(url)
        self.assertIsNone(parse_publish_date(""))
        self.assertEqual(clean_html_tags("&lt;p&gt; a &nbsp; b &lt;/p&gt;"), "a b")
        import html
        nested = '<img src="https://example.org/image">文本'
        for _ in range(4):
            nested = html.escape(nested)
        self.assertEqual(clean_html_tags(nested), "文本")

    def test_article_title_and_time_precision(self) -> None:
        """跳过空 logo 标题；日期元信息不能误当午夜，优先采用正文区域完整时间。"""
        body = '<html><meta name="publishdate" content="2026-12-18"><h1><img></h1><h1>新闻标题</h1><b id="newstime">2026年12月18日17:19</b><div id="rm_txt_zw">' + '正文材料。' * 20 + '</div></html>'
        article = extract_article(body.encode())
        self.assertEqual(article["page_title"], "新闻标题")
        self.assertEqual(article["page_published_at"], "2026-12-18T09:19:00.000000Z")
        date_only = extract_article(b'<html><meta name="publishdate" content="2026-12-18"><h1>Title</h1></html>')
        self.assertIsNone(date_only["page_published_at"])


class StoreTests(unittest.TestCase):
    """用独立临时 SQLite 文件验证约束与快照，不依赖网络和真实新闻更新时间。"""

    def setUp(self) -> None:
        """初始化每例独立目录、数据库与包含有效新闻的批次。"""
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp)
        self.store = NewsStore(self.root / "news.db")
        self.result = parse_feed(RSS, PEOPLE)
        self.snapshot = self.root / "snapshot.json"

    # 复用全量库时，显式 ID 查询也只能命中当前快照，顺序由调用方指定。
    def test_snapshot_explicit_ids(self) -> None:
        data = Path(__file__).resolve().parents[1] / "data"
        self.store.import_snapshot(data / "snapshot.json")
        demo = DataService(self.store, data / "news_sources.json", data / "demo_snapshot.json", "snapshot")
        visible = [row.id for row in asyncio.run(demo.list_news())]
        hidden = next(row["id"] for row in self.store.list_records() if row["id"] not in visible)
        self.assertIsNone(asyncio.run(demo.get_news(hidden)))
        self.assertEqual(asyncio.run(demo.list_news(ids=[hidden])), [])
        requested = [visible[-1], hidden, visible[0]]
        rows = asyncio.run(demo.list_news(ids=requested))
        self.assertEqual([row.id for row in rows], [visible[-1], visible[0]])

    def test_duplicate_url_and_other_media(self) -> None:
        """重复导入不新增，其他媒体的同主题不同 URL 报道保留。"""
        first = self.store.save_batch("one", self.result)
        second = self.store.save_batch("two", self.result)
        other = parse_feed(RSS.replace(b"example.org/a", b"example.org/other"), XINHUA)
        third = self.store.save_batch("three", other)
        self.assertEqual((first["added"], second["added"], second["duplicates"], third["added"]), (3, 0, 3, 1))
        self.assertEqual(len(self.store.list_records()), 4)
        self.assertEqual(first["status"], "partial")
        self.assertEqual(self.store.get_record(1)["crawled_at"], self.result.started_at)

    def test_manual_update_timeout_does_not_retry(self) -> None:
        """模拟备用源超时，手动只请求一次，历史新闻可读，定时采集仍允许重试。"""
        self.store.save_batch("first", self.result)
        config = self.root / "sources.json"
        config.write_text(json.dumps([{"key": "slow", "name": "慢源", "role": "backup",
                                       "address": "https://example.org/slow"}]), encoding="utf-8")
        with patch.dict(os.environ, NEWSCHAT_DATA_MODE="live", NEWSCHAT_DB_PATH=str(self.store.path),
                        NEWSCHAT_SOURCES_PATH=str(config)), patch(
                "aiohttp.ClientSession.get", side_effect=asyncio.TimeoutError) as get:
            report = asyncio.run(collect())
            self.assertEqual(report["mode"], "failed")
            self.assertEqual(report["sources"][0]["reason"], "TimeoutError")
            get.assert_called_once()
            self.assertLessEqual(get.call_args.kwargs["timeout"].total, 8)
            self.assertEqual(configured_service().collector.retries, 1)
        self.assertEqual(len(self.store.list_records()), 3)

    def test_snapshot_twice_order_and_new_id(self) -> None:
        """原编号导入两次，顺序显式还原，后续在线插入不会复用已存在编号。"""
        self.store.save_batch("one", self.result)
        payload = self.store.export_snapshot(self.snapshot, "test-v1", [], [3, 1, 2])
        restored = NewsStore(self.root / "restored.db")
        self.assertEqual(restored.import_snapshot(self.snapshot)["added"], 3)
        self.assertEqual(restored.import_snapshot(self.snapshot)["added"], 0)
        self.assertEqual([r["id"] for r in restored.list_records(ids=payload["ordered_ids"])], [3, 1, 2])
        self.assertEqual(restored.get_record(1), self.store.get_record(1))
        fresh = parse_feed(b"<rss><channel><item><title>New</title><link>https://example.org/new</link></item></channel></rss>", PEOPLE)
        restored.save_batch("new", fresh)
        new_row = next(row for row in restored.list_records() if row["url"] == "https://example.org/new")
        self.assertGreater(new_row["id"], 3)

    def test_conflict_rolls_back_entire_snapshot(self) -> None:
        """后面的 ID 冲突必须撤销前面已插入的快照记录。"""
        self.store.save_batch("one", self.result)
        payload = self.store.export_snapshot(self.snapshot, "test-v1", [])
        destination = NewsStore(self.root / "conflict.db")
        conflict = parse_feed(b"<rss><channel><item><title>Conflict</title><link>https://example.org/conflict</link></item></channel></rss>", PEOPLE)
        destination.save_batch("conflict", conflict)
        payload["news"] = list(reversed(payload["news"]))
        write_json(self.snapshot, payload)
        with self.assertRaises(SnapshotError):
            destination.import_snapshot(self.snapshot)
        self.assertEqual(len(destination.list_records()), 1)

    def test_invalid_snapshot_fails_before_writes(self) -> None:
        """拒绝重复顺序、布尔 ID、错误计数与坏日期，数据库不受影响。"""
        self.store.save_batch("one", self.result)
        payload = self.store.export_snapshot(self.snapshot, "test-v1", [])
        for mutator in (
            lambda p: p.update(ordered_ids=[1, 1, 2]),
            lambda p: p["news"][0].update(id=True),
            lambda p: p.update(count=100),
            lambda p: p["news"][0].update(crawled_at="bad"),
        ):
            changed = copy.deepcopy(payload)
            mutator(changed)
            write_json(self.snapshot, changed)
            with self.assertRaises(SnapshotError):
                self.store.import_snapshot(self.snapshot)
        self.assertEqual(len(self.store.list_records()), 3)

    def test_sql_parameters_and_filter_order(self) -> None:
        """关键词不能注入 SQL，ID 列表保持请求顺序，未知时间不进入日期范围。"""
        self.store.save_batch("one", self.result)
        self.assertEqual(self.store.list_records(keyword="' OR 1=1 --"), [])
        self.assertEqual([r["id"] for r in self.store.list_records(ids=[3, 1, 3])], [3, 1])
        self.assertEqual(len(self.store.list_records(start="2026-12-18T00:00:00.000000Z")), 1)
        self.assertEqual(len(self.store.list_records(source="新华社")), 0)

    def test_failed_insert_rolls_back_source_only(self) -> None:
        """单源入库约束异常时撤销该源所有新条目，保留其他源并记录失败。"""
        self.store.save_batch("good", self.result)
        bad = parse_feed(RSS.replace(b"example.org/", b"other.example.org/"), XINHUA)
        bad.rows[1]["content_status"] = "invalid"
        summary = self.store.save_batch("bad", bad)
        self.assertEqual((summary["status"], summary["added"]), ("failed", 0))
        self.assertEqual(len(self.store.list_records()), 3)
        self.assertEqual(self.store.logs()[0]["rejected_count"], 4)


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    """验证异步服务、离线读取和与 B 的现有 HTTP 接口联调。"""

    async def asyncSetUp(self) -> None:
        """初始化每例独立存储及双来源配置。"""
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp)
        self.store = NewsStore(self.root / "news.db")
        self.config = self.root / "sources.json"
        self.snapshot = self.root / "snapshot.json"
        write_json(self.config, [{"key": "people", "name": "人民网", "address": PEOPLE.address},
                                 {"key": "xinhua", "name": "新华社", "address": XINHUA.address}])

    async def test_failed_source_does_not_block_other_source(self) -> None:
        """模拟一源成功、一源超时；返回 partial、保留旧成功时间和错误原因。"""
        fetched = [parse_feed(RSS, PEOPLE), FetchResult(XINHUA, utc_now(), utc_now(), failed=True, errors=["timeout"])]
        collector = AsyncMock()
        collector.fetch_all.return_value = fetched
        service = DataService(self.store, self.config, self.snapshot, collector=collector)
        result = await service.collect()
        self.assertEqual((result["mode"], result["added"]), ("partial", 3))
        self.assertEqual(len(self.store.logs()), 2)
        self.assertIsNotNone(result["last_success"])
        self.assertFalse(result["sources"][1]["ok"])

    async def test_offline_snapshot_read_and_collect_freeze(self) -> None:
        """加载快照顺序后禁用采集；全部网络调用被禁止仍能查详情。"""
        self.store.save_batch("one", parse_feed(RSS, PEOPLE))
        self.store.export_snapshot(self.snapshot, "test-v1", [], [3, 1, 2])
        collector = AsyncMock()
        service = DataService(NewsStore(self.root / "offline.db"), self.config, self.snapshot,
                              "snapshot", collector)
        self.assertEqual([r.id for r in await service.list_news()], [3, 1, 2])
        self.assertEqual((await service.get_news(2)).content, "Body material")
        self.assertEqual((await service.collect())["mode"], "failed")
        collector.fetch_all.assert_not_called()
        self.assertEqual(service.store.logs(), [])

    async def test_missing_config_and_all_failed(self) -> None:
        """缺配置或全源失败均保留已有新闻，返回明确失败而不假报更新成功。"""
        service = DataService(self.store, self.root / "missing.json", self.snapshot)
        self.assertEqual((await service.collect())["mode"], "failed")
        collector = AsyncMock()
        collector.fetch_all.return_value = [FetchResult(s, utc_now(), utc_now(), failed=True, errors=["timeout"])
                                            for s in (PEOPLE, XINHUA)]
        service = DataService(self.store, self.config, self.snapshot, collector=collector)
        self.assertEqual((await service.collect())["mode"], "failed")

    async def test_http_chat_uses_snapshot_ids_after_reorder(self) -> None:
        """通过 B 原有路由完成列出、第二条、比较，真实数据库顺序改变不影响旧会话。"""
        # B 的模型边界要求候选均有摘要；标题条目已在解析单测独立覆盖。
        material = RSS.replace(b"<title>Title only</title>",
                               b"<title>Third material</title><description>Third summary</description>")
        self.store.save_batch("one", parse_feed(material, PEOPLE))
        self.store.export_snapshot(self.snapshot, "test-v1", [], [3, 1, 2])
        from lite_main import app, sessions
        sessions.clear()
        with patch.dict(os.environ, {"NEWSCHAT_DATA_MODE": "snapshot", "NEWSCHAT_DB_PATH": str(self.root / "api.db"),
                                     "NEWSCHAT_SNAPSHOT_PATH": str(self.snapshot), "DEEPSEEK_API_KEY": ""}), TestClient(app) as client:
            news = client.get("/api/news").json()["items"]
            self.assertEqual([r["id"] for r in news], [3, 1, 2])
            self.assertIsNotNone(news[0]["collected_at"])
            self.assertEqual(news[2]["content"], "Body material")
            filtered = client.get("/api/news", params={"source": "人民网", "keyword": "Third", "id": 3})
            self.assertEqual([r["id"] for r in filtered.json()["items"]], [3])
            detail = client.get("/api/news", params={"id": 2}).json()["items"]
            self.assertEqual(detail[0]["content"], "Body material")
            first = client.post("/api/chat", json={"message": "列出三条新闻"}).json()
            cid = first["conversation_id"]
            second = client.post("/api/chat", json={"message": "第二条说了什么", "conversation_id": cid}).json()
            self.assertEqual([r["id"] for r in second["references"]], [1])
            comparison = client.post("/api/chat", json={"message": "它和第一条有什么不同", "conversation_id": cid}).json()
            self.assertEqual([r["id"] for r in comparison["references"]], [1, 3])


if __name__ == "__main__":
    unittest.main()
