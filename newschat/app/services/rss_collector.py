"""从 TrendSonar 的 RSS/Atom 分支抽出采集与清洗；去除 AI 兜底及模型、调度依赖。"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
from bs4 import BeautifulSoup
from lxml import etree

from app.utils.news_data import clean_html_tags, normalize_url, parse_publish_date, utc_now

MAX_FEED_BYTES = 5 * 1024 * 1024


@dataclass(frozen=True)
class Source:
    """输入配置字段，表示稳定来源键、名称、RSS 地址及默认时区。"""
    key: str
    name: str
    address: str
    role: str = "primary"
    timezone: str = "+08:00"


@dataclass
class FetchResult:
    """输出单源抓取结果；失败和被拒绝条目也保留原因，供数据库记录。"""
    source: Source
    started_at: str
    finished_at: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    received_count: int = 0
    rejected_count: int = 0
    errors: list[str] = field(default_factory=list)
    http_status: int | None = None
    failed: bool = False


def load_sources(path: Path) -> list[Source]:
    """输入 JSON 路径，返回启用来源；重复键、错误地址或时区直接报配置错误。"""
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, list):
        raise ValueError("新闻源配置必须是列表")
    sources: list[Source] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("每个新闻源必须为对象")
        if not isinstance(item.get("enabled", True), bool):
            raise ValueError("enabled 必须为布尔值")
        if not item.get("enabled", True):
            continue
        key, name = str(item.get("key", "")).strip(), str(item.get("name", "")).strip()
        if not key or not name or key in seen:
            raise ValueError("来源 key/name 不能为空，key 不能重复")
        zone = str(item.get("timezone", "+08:00"))
        from datetime import datetime
        datetime.fromisoformat("2000-01-01T00:00:00" + zone)
        sources.append(Source(key, name, normalize_url(item.get("address", "")),
                              str(item.get("role", "primary")), zone))
        seen.add(key)
    return sources


def parse_feed(body: bytes, source: Source, captured_at: str | None = None) -> FetchResult:
    """输入订阅源原始字节和来源；严格验证 RSS/Atom，再清洗条目，坏条目不阻塞其他条目。"""
    captured_at = captured_at or utc_now()
    result = FetchResult(source, captured_at, captured_at)
    try:
        if len(body) > MAX_FEED_BYTES:
            raise ValueError("RSS 超过 5 MiB")
        if b"<!DOCTYPE" in body.upper() or b"<!ENTITY" in body.upper():
            raise ValueError("RSS 不允许 DTD/实体声明")
        parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False)
        root = etree.fromstring(body, parser)
        root_name = etree.QName(root).localname.lower()
        if root_name not in {"rss", "rdf", "feed"}:
            raise ValueError("返回内容不是 RSS/Atom（可能为错误 HTML 页面）")
        soup = BeautifulSoup(body, "lxml-xml")
        items = soup.find_all("entry" if root_name == "feed" else "item")
        if root_name == "rss" and soup.find("channel") is None:
            raise ValueError("RSS 缺少 channel")
        result.received_count = len(items)
        for index, item in enumerate(items, 1):
            try:
                title_node = item.find("title")
                title = clean_html_tags(title_node.get_text() if title_node else "")
                if not title:
                    raise ValueError("缺少标题")
                links = item.find_all("link")
                raw_link = ""
                for node in links:
                    rel = str(node.get("rel") or "alternate")
                    if rel == "alternate":
                        raw_link = str(node.get("href") or node.get_text()).strip()
                        if raw_link:
                            break
                if not raw_link:
                    guid = item.find("guid")
                    if guid and str(guid.get("isPermaLink", "true")).lower() == "true":
                        raw_link = guid.get_text().strip()
                link = normalize_url(raw_link, source.address)
                summary_node = item.find("description") or item.find("summary")
                content_node = item.find("content:encoded") or item.find("encoded") or item.find("content")
                def material(node: Any) -> str:
                    """输入 XML 内容节点，提取 CDATA 或嵌套 XHTML 后清洗为纯文本。"""
                    if node is None:
                        return ""
                    return clean_html_tags(node.get_text(" ", strip=True))
                summary, content = material(summary_node), material(content_node)
                if content == summary:
                    content = ""
                if not summary and content:
                    summary = content[:500]
                date_node = (item.find("pubDate") or item.find("published")
                             or item.find("dc:date") or item.find("date") or item.find("updated"))
                published = parse_publish_date(date_node.get_text() if date_node else None, source.timezone)
                result.rows.append({"title": title, "source": source.name, "url": link,
                                    "summary": summary, "content": content,
                                    "publish_date": published, "crawled_at": captured_at,
                                    "content_status": "body_available" if content else
                                    "summary_only" if summary else "title_only"})
            except (ValueError, TypeError) as exc:
                result.rejected_count += 1
                result.errors.append(f"条目 {index}: {exc}")
        if items and not result.rows:
            result.failed = True
    except (etree.XMLSyntaxError, ValueError, TypeError) as exc:
        result.failed = True
        result.errors.append(str(exc))
    result.finished_at = utc_now()
    return result


class RSSCollector:
    """输入超时和重试次数；复用 aiohttp 会话并发采集，单源失败转为明确结果。"""

    def __init__(self, timeout: float = 8.0, retries: int = 1) -> None:
        """初始化请求预算；最多 1 次重试，避免页面 20 秒超时前仍持续采集。"""
        if not 0 < timeout <= 30 or retries not in {0, 1}:
            raise ValueError("timeout 必须在 (0,30]，retries 为 0 或 1")
        self.timeout, self.retries = timeout, retries

    async def fetch(self, session: aiohttp.ClientSession, source: Source) -> FetchResult:
        """输入会话和单个来源，返回解析结果；网络失败重试后保留 HTTP 状态与原因。"""
        started = utc_now()
        status: int | None = None
        error = ""
        for attempt in range(self.retries + 1):
            try:
                # 避免较长的请求超时被向上取整到下一个整秒。
                timeout = aiohttp.ClientTimeout(total=self.timeout, ceil_threshold=self.timeout + 1)
                async with session.get(source.address, timeout=timeout) as response:
                    status = response.status
                    if status != 200:
                        raise ValueError(f"HTTP {status}")
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data) > MAX_FEED_BYTES:
                            raise ValueError("RSS 超过 5 MiB")
                    result = parse_feed(bytes(data), source, started)
                    result.http_status = status
                    return result
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                error = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                if attempt < self.retries and (status is None or status >= 500 or status == 429):
                    await asyncio.sleep(0.25)
                else:
                    break
        return FetchResult(source, started, utc_now(), errors=[error], http_status=status, failed=True)

    async def fetch_all(self, sources: list[Source]) -> list[FetchResult]:
        """输入启用来源列表，返回同顺序结果；备用源也采集并按 role 在统计中标记。"""
        headers = {"User-Agent": "NewsChat/1.0 (+https://github.com/Wyl-510-www/NewsChat)",
                   "Accept": "application/rss+xml,application/atom+xml,application/xml,text/xml;q=0.9"}
        connector = aiohttp.TCPConnector(limit=6, limit_per_host=2)
        async with aiohttp.ClientSession(headers=headers, connector=connector, trust_env=True) as session:
            results = await asyncio.gather(*(self.fetch(session, source) for source in sources),
                                           return_exceptions=True)
        output: list[FetchResult] = []
        for source, result in zip(sources, results):
            if isinstance(result, BaseException):
                output.append(FetchResult(source, utc_now(), utc_now(),
                                          errors=[f"{type(result).__name__}: {result}"], failed=True))
            else:
                output.append(result)
        return output
