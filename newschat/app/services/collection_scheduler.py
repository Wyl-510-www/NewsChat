"""参考 TrendSonar scheduled_task，按完成时间每 30 分钟执行轻量采集，不启动上游全流程。"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.services.data_service import DataService
from app.utils.collection_runtime import last_completed

logger = logging.getLogger(__name__)


class CollectionScheduler:
    """输入数据服务及可测试的时钟，按持久化完成时间触发采集，失败后等待下一检查周期。"""

    def __init__(self, service: DataService, *, interval_seconds: float = 1800,
                 poll_seconds: float = 30, now: Callable[[], datetime] | None = None) -> None:
        """默认每 30 秒检查、间隔 1800 秒；自定义较短间隔仅用于自动化验证。"""
        if interval_seconds <= 0 or poll_seconds <= 0:
            raise ValueError("调度间隔和检查周期必须大于零")
        self.service = service
        self.interval_seconds, self.poll_seconds = interval_seconds, poll_seconds
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.retry_after: datetime | None = None

    def _last_completed(self) -> datetime | None:
        """优先读取调度状态，升级首次没有状态时参考现有数据库的实际成功采集时间。"""
        saved = last_completed(self.service.store.path)
        if saved is not None:
            return saved
        previous = self.service.store.last_success()
        return datetime.fromisoformat(previous.replace("Z", "+00:00")) if previous else None

    async def tick(self) -> dict[str, Any] | None:
        """检查一次是否到期；快照/模拟不执行，无历史记录首次立即采集，到期才更新。"""
        if self.service.mode != "live":
            return None
        now = self.now()
        if self.retry_after is not None and now < self.retry_after:
            return None
        try:
            previous = await asyncio.to_thread(self._last_completed)
            if previous is not None and (now - previous).total_seconds() < self.interval_seconds:
                return None
            result = await self.service.collect(min_interval_seconds=self.interval_seconds, now=now)
            if result["mode"] in {"real", "partial"}:
                self.retry_after = None
                logger.info("自动采集完成：模式=%s，新增=%s，重复=%s", result["mode"],
                            result.get("added", 0), result.get("duplicates", 0))
            elif result.get("status") == "not_due":
                self.retry_after = None
            else:
                self.retry_after = self.now() + timedelta(seconds=self.poll_seconds)
                logger.warning("自动采集未完成，稍后重试：%s", result.get("reason") or result.get("sources"))
            return result
        except Exception:
            # 不吞掉 CancelledError；异常只影响当前轮，不能使后台调度器永久退出。
            self.retry_after = self.now() + timedelta(seconds=self.poll_seconds)
            logger.exception("自动采集异常，保留已有数据并等待下一轮检查")
            return {"mode": "failed", "reason": "自动采集异常，详情见后端日志"}

    async def run(self, stop: asyncio.Event) -> None:
        """收到停止信号后不再发起新一轮；正在进行的采集正常结束再退出，避免中断入库。"""
        logger.info("自动采集调度启动：每 %s 秒检查，完成后间隔 %s 秒", self.poll_seconds, self.interval_seconds)
        while not stop.is_set():
            await self.tick()
            try:
                await asyncio.wait_for(stop.wait(), timeout=self.poll_seconds)
            except asyncio.TimeoutError:
                pass
        logger.info("自动采集调度已停止")
