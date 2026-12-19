"""用可控时钟验证 30 分钟调度、重启恢复、快照隔离及手动/自动的跨实例互斥。"""
from __future__ import annotations

import asyncio
import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.services.collection_scheduler import CollectionScheduler
from app.services.data_service import DataService
from app.services.news_store import NewsStore
from app.services.rss_collector import Source, parse_feed
from app.utils.collection_runtime import last_completed, record_completed, state_path
from app.utils.news_data import UTC_FORMAT, write_json


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    """在临时数据库和模拟 RSS 中推进时钟，避免真实等待三十分钟或请求外部网站。"""

    async def asyncSetUp(self) -> None:
        """准备单源、可控时间与注入采集器；调度记录的完成时间与测试时钟一致。"""
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(directory)
        self.clock = datetime(2026, 12, 20, 0, 0, tzinfo=timezone.utc)
        self.enterContext(patch("app.services.data_service.utc_now", side_effect=lambda: self.clock.strftime(UTC_FORMAT)))
        self.store = NewsStore(self.root / "news.db")
        self.config = self.root / "sources.json"
        write_json(self.config, [{"key": "people", "name": "人民网", "address": "https://example.org/rss"}])
        self.source = Source("people", "人民网", "https://example.org/rss")
        self.result = parse_feed(b'<rss><channel><item><title>News</title><link>https://example.org/a</link></item></channel></rss>', self.source)
        self.collector = AsyncMock()
        self.collector.fetch_all.return_value = [self.result]
        self.service = DataService(self.store, self.config, self.root / "absent.json", collector=self.collector)
        self.scheduler = CollectionScheduler(self.service, now=lambda: self.clock)

    async def test_first_run_and_exact_thirty_minute_boundary(self) -> None:
        """无历史首次立即采集；1799 秒不执行，1800 秒执行且重复新闻不新增。"""
        self.assertEqual((await self.scheduler.tick())["added"], 1)
        self.clock += timedelta(seconds=1799)
        self.assertIsNone(await self.scheduler.tick())
        self.clock += timedelta(seconds=1)
        result = await self.scheduler.tick()
        self.assertEqual((result["added"], result["duplicates"]), (0, 1))
        self.assertEqual(self.collector.fetch_all.await_count, 2)

    async def test_interval_starts_after_completion_and_recovers_on_restart(self) -> None:
        """采集耗时不算入后续 30 分钟；新建调度实例仍读取已保存完成时间。"""
        async def slow_fetch(sources: list[Source]) -> list:
            """模拟采集耗时两分钟，输入来源列表并返回固定条目。"""
            self.clock += timedelta(seconds=120)
            return [self.result]
        self.collector.fetch_all.side_effect = slow_fetch
        await self.scheduler.tick()
        completed = self.clock
        self.assertEqual(last_completed(self.store.path), completed)
        restarted = CollectionScheduler(self.service, now=lambda: self.clock)
        self.clock += timedelta(seconds=1799)
        self.assertIsNone(await restarted.tick())
        self.clock += timedelta(seconds=1)
        self.assertIsNotNone(await restarted.tick())

    async def test_failed_round_retries_without_advancing_success_time(self) -> None:
        """异常不会结束调度器或写成功状态；三十秒后恢复采集。"""
        self.collector.fetch_all.side_effect = [RuntimeError("temporary error"), [self.result]]
        with self.assertLogs("app.services.collection_scheduler", level="ERROR"):
            self.assertEqual((await self.scheduler.tick())["mode"], "failed")
        self.assertIsNone(last_completed(self.store.path))
        self.clock += timedelta(seconds=29)
        self.assertIsNone(await self.scheduler.tick())
        self.clock += timedelta(seconds=1)
        self.assertEqual((await self.scheduler.tick())["mode"], "real")

    async def test_partial_round_counts_as_completed(self) -> None:
        """部分来源失败仍保留已完成采集，随后等待完整间隔。"""
        self.result.errors.append("部分条目解析失败")
        self.assertEqual((await self.scheduler.tick())["mode"], "partial")
        self.clock += timedelta(seconds=30)
        self.assertIsNone(await self.scheduler.tick())
        self.assertEqual(self.collector.fetch_all.await_count, 1)

    async def test_manual_collect_resets_automatic_due_time(self) -> None:
        """手动更新与定时更新共享完成时间，手动成功后不立即重复自动采集。"""
        await self.service.collect()
        self.assertIsNone(await self.scheduler.tick())
        self.clock += timedelta(seconds=1800)
        self.assertIsNotNone(await self.scheduler.tick())

    async def test_two_service_instances_share_lock(self) -> None:
        """不同服务实例同库并发更新，第二个返回 busy 且不再次调用采集器。"""
        entered, release = asyncio.Event(), asyncio.Event()
        async def blocked_fetch(sources: list[Source]) -> list:
            """输入来源后等待放行，用于验证另一采集请求不能重叠。"""
            entered.set()
            await release.wait()
            return [self.result]
        self.collector.fetch_all.side_effect = blocked_fetch
        other = DataService(self.store, self.config, self.root / "absent.json", collector=self.collector)
        task = asyncio.create_task(self.service.collect())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            duplicate = await other.collect()
            self.assertEqual(duplicate["status"], "busy")
            self.assertEqual(self.collector.fetch_all.await_count, 1)
        finally:
            release.set()
            await task
        self.collector.fetch_all.side_effect = None
        self.assertEqual((await other.collect())["mode"], "real")

    async def test_recheck_due_time_after_lock(self) -> None:
        """即使外层读取了旧状态，取得互斥后也会看到其他进程刚完成的新状态。"""
        record_completed(self.store.path, self.clock.strftime(UTC_FORMAT), "real")
        with patch.object(self.scheduler, "_last_completed", return_value=None):
            result = await self.scheduler.tick()
        self.assertEqual(result["status"], "not_due")
        self.collector.fetch_all.assert_not_called()

    async def test_corrupt_state_recovers_using_database_log(self) -> None:
        """状态文件损坏仍能参考数据库日志，不能让调度循环永久退出。"""
        await self.service.collect()
        state_path(self.store.path).write_text("broken", encoding="utf-8")
        # 日志时间是当前实时时间，因此测试时钟调整到日志完成时间以验证恢复路径。
        self.clock = datetime.fromisoformat(self.store.last_success().replace("Z", "+00:00"))
        with self.assertLogs("app.utils.collection_runtime", level="WARNING"):
            self.assertIsNone(await self.scheduler.tick())

    async def test_snapshot_tick_does_not_collect(self) -> None:
        """即使误建调度对象，snapshot 模式也不会调用采集函数。"""
        self.service.mode = "snapshot"
        self.assertIsNone(await self.scheduler.tick())
        self.collector.fetch_all.assert_not_called()
        self.assertFalse(state_path(self.store.path).exists())


class LifespanTests(unittest.TestCase):
    """验证应用启停确实挂接后台调度，且固定演示和模拟模式不创建任务。"""

    def test_snapshot_and_mock_create_no_task(self) -> None:
        """两种非实时模式启动页面时完全不初始化自动采集服务。"""
        from lite_main import app
        for mode in ("snapshot", "mock"):
            with self.subTest(mode=mode), patch.dict(os.environ, NEWSCHAT_DATA_MODE=mode), \
                 patch("app.services.data_service.configured_service", side_effect=AssertionError("不应初始化采集器")), \
                 TestClient(app) as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertIsNone(app.state.collection_task)

    def test_live_starts_and_shutdown_stops_task(self) -> None:
        """live 启动唯一后台任务，退出 lifespan 时发停止信号并等待循环结束。"""
        from lite_main import app
        observed = []
        async def run(stop: asyncio.Event) -> None:
            """模拟后台循环：等待应用发出的停止信号，然后记录已正常退出。"""
            await stop.wait()
            observed.append("stopped")
        with patch.dict(os.environ, NEWSCHAT_DATA_MODE="live"), \
             patch("app.services.data_service.configured_service", return_value=object()), \
             patch("app.services.collection_scheduler.CollectionScheduler.run", side_effect=run) as runner:
            with TestClient(app) as client:
                self.assertEqual(client.get("/").status_code, 200)
                self.assertIsNotNone(app.state.collection_task)
                self.assertFalse(app.state.collection_task.done())
            self.assertTrue(app.state.collection_task.done())
            runner.assert_awaited_once()
            self.assertEqual(observed, ["stopped"])

    def test_live_collects_automatically_without_button(self) -> None:
        """实际运行 lifespan 与调度循环，未调用更新接口就自动写入首次采集结果。"""
        from lite_main import app
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "sources.json"
            write_json(config, [{"key": "people", "name": "人民网", "address": "https://example.org/rss"}])
            source = Source("people", "人民网", "https://example.org/rss")
            fetched = parse_feed(b'<rss><channel><item><title>News</title><link>https://example.org/a</link></item></channel></rss>', source)
            collector = AsyncMock()
            collector.fetch_all.return_value = [fetched]
            store = NewsStore(root / "live.db")
            service = DataService(store, config, root / "absent.json", collector=collector)
            with patch.dict(os.environ, NEWSCHAT_DATA_MODE="live"), \
                 patch("app.services.data_service.configured_service", return_value=service), TestClient(app) as client:
                self.assertEqual(client.get("/").status_code, 200)
                deadline = time.monotonic() + 2
                while last_completed(store.path) is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(len(store.list_records()), 1)
                self.assertIsNotNone(last_completed(store.path))
                collector.fetch_all.assert_awaited_once()
            self.assertTrue(app.state.collection_task.done())


if __name__ == "__main__":
    unittest.main()
