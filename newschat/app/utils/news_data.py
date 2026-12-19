"""参考 TrendSonar 的 clean_html_tags 与 URL/日期规范化，提供无模型依赖的纯函数。"""
from __future__ import annotations

import html
import ipaddress
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
            "spm", "spm_id_from", "from_source", "share_token", "fbclid", "gclid"}
UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def clean_html_tags(text: str | None) -> str:
    """输入 RSS/HTML 文本，返回无标签和重复空白的材料，保留正文中的普通 URL。"""
    clean = str(text or "")
    for _ in range(10):
        previous = clean
        clean = html.unescape(clean)
        clean = re.sub(r"<(script|style|noscript)\b[^>]*>.*?</\1\s*>", " ", clean,
                       flags=re.I | re.S)
        clean = re.sub(r"!\[[^\]]*\]\((?:[^()]+|\([^()]*\))*\)", " ", clean)
        clean = re.sub(r"\[([^\]]+)\]\((?:[^()]+|\([^()]*\))*\)", r"\1", clean)
        clean = re.sub(r"<!--.*?-->", " ", clean, flags=re.S)
        clean = re.sub(r"</?[a-zA-Z][\w:-]*(?:\s+[^<>]*?)?/?>", " ", clean)
        if clean == previous:
            break
    return re.sub(r"\s+", " ", clean).strip()


def normalize_url(value: str, base_url: str = "") -> str:
    """输入链接及可选基地址，返回规范 HTTP(S) 地址；拒绝凭据、控制字符和本机地址。"""
    raw = str(value or "").strip()
    if not raw or re.search(r"[\x00-\x20\x7f]", raw):
        raise ValueError("链接为空或含空白/控制字符")
    parts = urlsplit(urljoin(base_url, raw))
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        raise ValueError("链接必须为 HTTP(S) 地址")
    if parts.username is not None or parts.password is not None:
        raise ValueError("链接不能包含凭据")
    host = parts.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith((".localhost", ".local")):
        raise ValueError("不接受本机地址")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not address.is_global:
            raise ValueError("不接受非公网 IP 地址")
    port = parts.port
    netloc = f"[{host}]" if ":" in host else host.encode("idna").decode("ascii")
    if port is not None and (parts.scheme.lower(), port) not in {("http", 80), ("https", 443)}:
        netloc += f":{port}"
    query = [(key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
             if key.lower() not in TRACKING]
    return urlunsplit((parts.scheme.lower(), netloc, parts.path or "/", urlencode(query), ""))


def utc_now() -> str:
    """无输入；返回固定格式的 UTC 当前时间。"""
    return datetime.now(timezone.utc).strftime(UTC_FORMAT)


def parse_publish_date(value: str | None, source_timezone: str = "+08:00") -> str | None:
    """输入来源日期和默认时区，返回 UTC 文本；未知、无效或显著未来时间返回空值。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        try:
            date = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            date = parsedate_to_datetime(raw)
        if date.tzinfo is None:
            offset = datetime.fromisoformat("2000-01-01T00:00:00" + source_timezone).tzinfo
            date = date.replace(tzinfo=offset)
        date = date.astimezone(timezone.utc)
        if date > datetime.now(timezone.utc) + timedelta(minutes=10):
            return None
        return date.strftime(UTC_FORMAT)
    except (ValueError, TypeError, OverflowError):
        return None


def valid_utc(value: Any) -> bool:
    """输入任意值，判断是否为可解析且格式固定的 UTC 时间文本。"""
    if not isinstance(value, str):
        return False
    try:
        return datetime.strptime(value, UTC_FORMAT).strftime(UTC_FORMAT) == value
    except ValueError:
        return False


def write_json(path: Path, payload: Any) -> None:
    """输入目标路径与 JSON 对象，使用同目录临时文件原子替换，防止快照写到一半。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         delete=False, suffix=".tmp") as stream:
            temporary = stream.name
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if temporary is not None and Path(temporary).exists():
            Path(temporary).unlink()
