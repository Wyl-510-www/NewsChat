"""C 的数据入口：真实 RSS、SQLite、固定快照及显式模拟模式，兼容 B 原有异步调用。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from app.core.contracts import News
from app.services.news_store import NewsStore, validate_snapshot
from app.services.rss_collector import RSSCollector, load_sources
from app.utils.collection_runtime import collection_lock, last_completed, record_completed
from app.utils.news_data import utc_now

BASE = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)

# 保留共同虚构样本；只有显式 mock 模式使用，不能当作真实新闻或评测成绩。
SAMPLES = (
    News(id=83, title="青禾市试点夜间公交", source="青禾日报",
         url="https://example.org/83", summary="两条夜间公交线将试运行一个月，末班车延至零点。"),
    News(id=41, title="夜班公交增加高校站点", source="湖畔周刊",
         url="https://example.org/41", summary="夜班公交新增三处高校站点，周五和周六加密班次。"),
    News(id=72, title="河湾图书馆开放自习室", source="河湾通讯",
         url="https://example.org/72", summary="图书馆新增六十个自习座位，可提前一天预约。"),
)


class DataNews(News):
    """扩展基础 News 而不改共享文件；完整字段从数据函数获取，公共 API 扩展交 B。"""
    content: str = ""
    crawled_at: str
    content_status: Literal["title_only", "summary_only", "body_available"]


def as_news(row: dict[str, Any]) -> DataNews:
    """输入数据库行，映射 publish_date 到公共 published_at，不改变 ID 或时间语义。"""
    return DataNews(id=row["id"], title=row["title"], source=row["source"], url=row["url"],
                    summary=row["summary"], published_at=row["publish_date"],
                    content=row["content"], collected_at=row["crawled_at"],
                    crawled_at=row["crawled_at"], content_status=row["content_status"])


class DataService:
    """输入可注入存储、配置和采集器，提供采集、查询、离线和快照操作。"""

    def __init__(self, store: NewsStore, sources_path: Path, snapshot_path: Path,
                 mode: str = "live", collector: RSSCollector | None = None,
                 *, bootstrap_snapshot: bool = True) -> None:
        """初始化配置；snapshot 模式冻结数据，live 模式仅空库首读时加载随包快照。"""
        if mode not in {"live", "snapshot"}:
            raise ValueError("DataService mode 必须为 live 或 snapshot")
        self.store, self.sources_path, self.snapshot_path = store, sources_path, snapshot_path
        self.mode, self.collector = mode, collector or RSSCollector()
        self.order: list[int] | None = None
        if mode == "snapshot":
            if not snapshot_path.exists():
                raise FileNotFoundError(f"快照不存在: {snapshot_path}")
            payload = validate_snapshot(json.loads(snapshot_path.read_text(encoding="utf-8-sig")))
            store.import_snapshot(snapshot_path)
            self.order = payload["ordered_ids"]
        elif bootstrap_snapshot and not store.list_records() and snapshot_path.exists():
            store.import_snapshot(snapshot_path)

    async def collect(self, *, min_interval_seconds: float | None = None,
                      now: datetime | None = None) -> dict[str, Any]:
        """无输入；快照不采集，其他模式先获取跨进程锁，手动和定时更新共用互斥。"""
        if self.mode == "snapshot":
            return {"mode": "failed", "data_mode": "snapshot", "added": 0, "duplicates": 0,
                    "sources": [], "last_success": await asyncio.to_thread(self.store.last_success),
                    "reason": "固定快照模式已冻结，未发起网络请求；切换 live 后才能更新。"}
        with collection_lock(self.store.path) as acquired:
            if not acquired:
                return {"mode": "failed", "status": "busy", "added": 0, "duplicates": 0,
                        "sources": [], "last_success": await asyncio.to_thread(self.store.last_success),
                        "reason": "已有采集任务正在运行，本次未重复发起请求。"}
            if min_interval_seconds is not None:
                # 取得锁后再复核到期时间，防止多个 worker 同时读到旧状态后连续重复采集。
                previous = await asyncio.to_thread(last_completed, self.store.path)
                if previous is None:
                    saved = await asyncio.to_thread(self.store.last_success)
                    previous = datetime.fromisoformat(saved.replace("Z", "+00:00")) if saved else None
                current = now or datetime.now(timezone.utc)
                if previous is not None and (current - previous).total_seconds() < min_interval_seconds:
                    return {"mode": "skipped", "status": "not_due", "added": 0,
                            "duplicates": 0, "sources": [], "reason": "其他采集已完成，尚未到期。"}
            result = await self._collect_live()
            if result["mode"] in {"real", "partial"}:
                try:
                    await asyncio.to_thread(record_completed, self.store.path, utc_now(), result["mode"])
                except OSError:
                    logger.exception("采集已完成，但调度状态写入失败；重启时将参考数据库日志")
            return result

    async def _collect_live(self) -> dict[str, Any]:
        """在已取得互斥锁后采集启用来源；返回分源结果，保留既有公共响应结构。"""
        try:
            sources = await asyncio.to_thread(load_sources, self.sources_path)
        except (OSError, ValueError) as exc:
            return {"mode": "failed", "added": 0, "duplicates": 0, "sources": [],
                    "last_success": await asyncio.to_thread(self.store.last_success),
                    "reason": f"新闻源配置错误: {exc}"}
        if not sources:
            return {"mode": "failed", "added": 0, "duplicates": 0, "sources": [],
                    "last_success": await asyncio.to_thread(self.store.last_success),
                    "reason": "没有启用的新闻源"}
        batch_id = str(uuid4())
        fetched = await self.collector.fetch_all(sources)
        results: list[dict[str, Any]] = []
        for result in fetched:
            results.append(await asyncio.to_thread(self.store.save_batch, batch_id, result))
        failures = sum(not row["ok"] for row in results)
        partial = any(row["status"] == "partial" for row in results)
        mode = "failed" if failures == len(results) else "partial" if failures or partial else "real"
        return {"mode": mode, "batch_id": batch_id, "added": sum(row["added"] for row in results),
                "duplicates": sum(row["duplicates"] for row in results),
                "rejected": sum(row["rejected"] for row in results), "sources": results,
                "last_success": await asyncio.to_thread(self.store.last_success)}

    async def list_news(self, *, source: str | None = None, keyword: str | None = None,
                        start: str | None = None, end: str | None = None,
                        ids: list[int] | None = None) -> list[DataNews]:
        """输入可选筛选，返回完整新闻；快照缺省列表使用导出顺序，ID 查询保持请求顺序。"""
        # 同库可能保留其他快照的行，显式查询只接受当前版本内的有效编号。
        if self.order is not None and ids is not None:
            allowed = set(self.order)
            if any(type(value) is not int or value <= 0 for value in ids):
                raise ValueError("新闻 ID 必须为正整数")
            ids = [value for value in ids if value in allowed]
        rows = await asyncio.to_thread(self.store.list_records, source=source, keyword=keyword,
                                       start=start, end=end, ids=ids if ids is not None else self.order)
        return [as_news(row) for row in rows]

    async def get_news(self, news_id: int) -> DataNews | None:
        """输入稳定新闻 ID，返回全文材料及元数据；快照不读取该版本以外的文章。"""
        if self.order is not None and news_id not in self.order:
            return None
        row = await asyncio.to_thread(self.store.get_record, news_id)
        return as_news(row) if row else None

    async def export_snapshot(self, path: Path, version: str) -> dict[str, Any]:
        """输入输出路径和版本号，导出新闻、顺序以及来源和采集结果元数据。"""
        sources = await asyncio.to_thread(load_sources, self.sources_path)
        metadata = [{"key": item.key, "name": item.name, "address": item.address, "role": item.role}
                    for item in sources]
        logs = await asyncio.to_thread(self.store.logs, 100)
        for source in metadata:
            source["last_collection"] = next((row for row in logs if row["source_key"] == source["key"]), None)
        return await asyncio.to_thread(self.store.export_snapshot, path, version, metadata, self.order)


def configured_service(*, bootstrap_snapshot: bool = True,
                       collector: RSSCollector | None = None) -> DataService:
    """读取环境变量创建独立服务；所有默认路径相对本模块定位，不依赖当前目录。"""
    mode = os.environ.get("NEWSCHAT_DATA_MODE", "live").lower()
    directory = Path(os.environ.get("NEWSCHAT_DATA_DIR", str(BASE / "data"))).resolve()
    default_db = "snapshot.db" if mode == "snapshot" else "news.db"
    db_path = Path(os.environ.get("NEWSCHAT_DB_PATH", str(directory / default_db)))
    source_path = Path(os.environ.get("NEWSCHAT_SOURCES_PATH", str(BASE / "data" / "news_sources.json")))
    snapshot_path = Path(os.environ.get("NEWSCHAT_SNAPSHOT_PATH", str(BASE / "data" / "snapshot.json")))
    return DataService(NewsStore(db_path), source_path, snapshot_path, mode,
                       collector=collector, bootstrap_snapshot=bootstrap_snapshot)


async def collect() -> dict[str, Any]:
    """兼容 B 的无参采集入口；仅 mock 模式返回共同虚构样本状态。"""
    if os.environ.get("NEWSCHAT_DATA_MODE", "live").lower() == "mock":
        return {"mode": "mock", "added": 0, "duplicates": len(SAMPLES), "sources": []}
    # 手动刷新并行访问所有来源各一次，定时任务和命令行仍使用默认重试策略。
    service = await asyncio.to_thread(configured_service, collector=RSSCollector(retries=0))
    return await service.collect()


async def list_news(*, source: str | None = None, keyword: str | None = None,
                    start: str | None = None, end: str | None = None,
                    ids: list[int] | None = None) -> list[News]:
    """兼容 B 的列表入口；新增筛选仅作可选参数，不修改现有路由。"""
    if os.environ.get("NEWSCHAT_DATA_MODE", "live").lower() == "mock":
        rows = list(SAMPLES)
        if source:
            rows = [row for row in rows if row.source == source]
        if keyword:
            rows = [row for row in rows if keyword in row.title + row.summary]
        if start or end:
            rows = []
        if ids is not None:
            by_id = {row.id: row for row in rows}
            rows = [by_id[value] for value in dict.fromkeys(ids) if value in by_id]
        return rows
    service = await asyncio.to_thread(configured_service)
    return await service.list_news(source=source, keyword=keyword, start=start, end=end, ids=ids)


async def get_news(news_id: int) -> News | None:
    """输入整数 ID，返回新闻或空值。"""
    if os.environ.get("NEWSCHAT_DATA_MODE", "live").lower() == "mock":
        return next((row for row in SAMPLES if row.id == news_id), None)
    service = await asyncio.to_thread(configured_service)
    return await service.get_news(news_id)
