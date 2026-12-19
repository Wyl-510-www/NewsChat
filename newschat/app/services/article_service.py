"""参考 TrendSonar 轻量正文抓取：用于 C 的抽样核查和显式正文补全，不使用浏览器或模型。"""
from __future__ import annotations

import asyncio
import re
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from bs4 import BeautifulSoup

from app.utils.news_data import clean_html_tags, parse_publish_date, utc_now

SELECTORS = ("#rm_txt_zw", ".rm_txt_con", ".rm_txt", "#detailContent", ".main-aticle", ".main-article",
             ".article-content", ".article_content", ".entry-content", "article")


def extract_article(body: bytes) -> dict[str, Any]:
    """输入原文 HTML，提取标题、日期、媒体来源及正文；无可靠正文选择器时返回空正文。"""
    soup = BeautifulSoup(body, "html.parser")
    title_meta = soup.find("meta", attrs={"property": "og:title"})
    title_node = next((node for node in soup.find_all("h1") if node.get_text(strip=True)), None) or soup.find("title")
    title = clean_html_tags(str(title_meta.get("content") or "") if title_meta else
                            title_node.get_text(" ", strip=True) if title_node else "")
    published_raw = ""
    publisher = ""
    for meta in soup.find_all("meta"):
        key = str(meta.get("name") or meta.get("property") or "").lower()
        value = str(meta.get("content") or "").strip()
        if key in {"publishdate", "pubdate", "article:published_time", "publication_date", "date"} and not published_raw:
            published_raw = value
        if key in {"source", "article:author", "og:site_name"} and not publisher:
            publisher = value
    if not re.search(r"\d{2}:\d{2}", published_raw):
        time_node = soup.select_one("#newstime, .header-time, .channel .time, .source .time, time")
        if time_node:
            text = time_node.get_text(" ", strip=True)
            text = re.sub(r"(\d{4})年(\d{1,2})月(\d{1,2})日", r"\1-\2-\3 ", text)
            text = re.sub(r"\s*/\s*", "-", text)
            text = re.sub(r"(\d{4})\s+(\d{2}-\d{2})", r"\1-\2", text)
            match = re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{2}:\d{2}(?::\d{2})?", text)
            if match:
                published_raw = match.group().replace("/", "-")
    for tag in soup.select("script,style,noscript,nav,footer,header,aside,form,.share,.related,.comment,.ad,.voice-wrap,.zdfy"):
        tag.decompose()
    candidates: list[tuple[str, str]] = []
    for selector in SELECTORS:
        for node in soup.select(selector):
            content = clean_html_tags(node.get_text(" ", strip=True))
            if len(content) >= 50:
                candidates.append((selector, content))
        if candidates:
            break
    selector, content = max(candidates, key=lambda pair: len(pair[1])) if candidates else (None, "")
    return {"page_title": title, "page_published_raw": published_raw or None,
            "page_published_at": parse_publish_date(published_raw) if re.search(r"\d{2}:\d{2}", published_raw) else None,
            "page_publisher": publisher or None,
            "content": content, "content_selector": selector}


async def inspect_article(session: aiohttp.ClientSession, row: dict[str, Any]) -> dict[str, Any]:
    """输入已入库新闻，读取其原文并逐项记录核查证据；失败保留原因，绝不编造通过结果。"""
    report: dict[str, Any] = {"id": row["id"], "source": row["source"], "title": row["title"],
                              "url": row["url"], "feed_published_at": row["publish_date"],
                              "crawled_at": row["crawled_at"], "checked_at": utc_now()}
    parts = urlsplit(row["url"])
    allowed = {"人民网": "people.com.cn", "新华社": "news.cn", "Readhub": "readhub.cn"}
    domain = allowed.get(row["source"])
    host = str(parts.hostname or "").lower()
    report["channel_domain_matches"] = bool(domain and (host == domain or host.endswith("." + domain)))
    if not report["channel_domain_matches"]:
        return {**report, "ok": False, "reason": "原文域名与预期渠道不符，未发起核查请求"}
    # 优先使用 HTTPS 读取同一官方原文，数据库仍保留 RSS 给出的原始协议。
    target = urlunsplit(("https", parts.netloc, parts.path, parts.query, ""))
    try:
        async with session.get(target, timeout=aiohttp.ClientTimeout(total=10), allow_redirects=False) as response:
            report["http_status"] = response.status
            report["checked_url"] = str(response.url)
            if response.status != 200:
                return {**report, "ok": False, "reason": f"原文 HTTP {response.status}"}
            content = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                content.extend(chunk)
                if len(content) > 2 * 1024 * 1024:
                    raise ValueError("原文超过 2 MiB")
            extracted = extract_article(bytes(content))
            report.update(extracted)
            def comparable(text: str) -> str:
                """去除标题标点与空白，用于核查原文标题是否基本对应。"""
                return re.sub(r"[\W_]+", "", text)
            expected, actual = comparable(row["title"]), comparable(extracted["page_title"])
            ratio = SequenceMatcher(None, expected, actual).ratio()
            title_matches = bool(expected and actual and (expected in actual or actual in expected or ratio >= 0.8))
            report["title_matches"] = title_matches
            report["title_similarity"] = round(ratio, 3)
            page_time = extracted["page_published_at"]
            if page_time is not None and row["publish_date"] is not None:
                from datetime import datetime
                seconds = abs((datetime.fromisoformat(page_time.replace("Z", "+00:00")) -
                               datetime.fromisoformat(row["publish_date"].replace("Z", "+00:00"))).total_seconds())
                report["time_matches"] = seconds <= 60
                report["time_difference_seconds"] = seconds
            else:
                report["time_matches"] = None
            report["ok"] = title_matches and report["channel_domain_matches"] and report["time_matches"] is not False
            report["reason"] = (None if report["ok"] else "标题或时间不一致，请人工复核")
            report["time_note"] = "原文时间已比对" if report["time_matches"] is not None else "原文时间未提取，尚不能确认时间一致"
            return report
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        return {**report, "ok": False, "reason": f"{type(exc).__name__}: {exc}"}


async def audit_articles(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """输入抽样新闻，限制并发为 2，返回每条原文核查与正文提取结果。"""
    gate = asyncio.Semaphore(2)
    async with aiohttp.ClientSession(trust_env=True, headers={"User-Agent": "NewsChat/1.0"}) as session:
        async def inspect(row: dict[str, Any]) -> dict[str, Any]:
            """对单篇核查加并发限制，避免同时访问过多原文页面。"""
            async with gate:
                return await inspect_article(session, row)
        return await asyncio.gather(*(inspect(row) for row in rows))
