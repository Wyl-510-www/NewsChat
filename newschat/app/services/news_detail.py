# 新闻详情分析：提取关键词、实体，并基于 TF-IDF 查找可能相似的报道（纯标准库，不调用外部模型）。
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import Any

from app.core.contracts import News
from app.services import news_heat
from app.services.search_index import features, vector

_COLUMN_PREFIX_RE = re.compile(
    r"^(?:新华社(?:快讯|消息|权威快报|全媒\+?|评论员文章)?|人民日报(?:评论员文章)?|"
    r"综述|国际随笔|国际观察|财经聚焦|新华全媒\+|中国经济面面观|新华视点|"
    r"文化中国行|经济热点问答|学习进行时|第一观察|追光|记者手记|微镜头|"
    r"新闻分析|热点问答|时政微观察|权威发布)\s*[丨｜|:：]\s*"
)
_DATELINE_RE = re.compile(r"^(?:新华社|人民网|中新社|央视新闻)[\u4e00-\u9fff]{1,12}\d{1,2}月\d{1,2}日(?:电|讯)\s*(?:[（(][^）)]{1,40}[）)])?\s*")

_STOPWORDS = {
    "新华社", "人民网", "记者", "报道", "消息", "表示", "指出", "强调", "举行", "召开",
    "发布", "宣布", "显示", "目前", "日前", "近日", "今天", "昨日", "今年", "去年",
    "我国", "中国", "全国", "国际", "全球", "国内", "地方", "部门", "有关", "相关",
    "工作", "发展", "建设", "推进", "推动", "提升", "加强", "促进", "实现", "持续",
    "进一步", "全面", "深入", "正式", "已经", "正在", "通过", "进行", "开展", "完成",
    "问题", "情况", "方面", "领域", "活动", "时间", "数据", "以上", "以下", "其中",
    "以及", "同时", "此外", "据悉", "据介绍", "据了解", "当地时间", "北京时间",
}

_ENTITY_SUFFIX_RE = re.compile(
    r"[\u4e00-\u9fff]{2,12}(?:合作组织|理事会|委员会|人民政府|外交部|商务部|财政部|教育部|公安部|国务院|"
    r"博物馆|图书馆|研究院|研究所|科学院|大学|学院|医院|银行|集团|公司|协会|联盟|基金会|"
    r"电视台|日报|通讯社|议会|参议院|众议院|政府|部门|组织|中心|基地|航线|站)"
)
_QUOTED_RE = re.compile(r"[“「『《]([^”」』》]{2,16})[”」』》]")
_ASCII_ENTITY_RE = re.compile(r"\b(?:[A-Z][A-Za-z0-9.+-]{1,18}|[A-Za-z]+[0-9][A-Za-z0-9.-]*)\b")
_CN_WORD_RE = re.compile(r"[\u4e00-\u9fff]{2,8}")
_SPLIT_RE = re.compile(r"[，。！？、；：（）()【】\[\]《》“”‘’\"'—\-·\s|/]+")


def _clean_text(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").strip()
    prev = None
    while s != prev:
        prev = s
        s = _COLUMN_PREFIX_RE.sub("", s).strip()
    s = _DATELINE_RE.sub("", s).strip()
    return s


def _dedup_keep_order(items: list[str], limit: int) -> list[str]:
    result: list[str] = []
    for raw in items:
        item = raw.strip()
        if not item or item in _STOPWORDS:
            continue
        if any(item == prev or (len(item) >= 2 and item in prev) for prev in result):
            continue
        result = [prev for prev in result if not (len(prev) >= 2 and prev in item and len(item) <= 12)]
        result.append(item)
        if len(result) >= limit:
            break
    return result


def extract_entities(row: News, limit: int = 6) -> list[str]:
    text = f"{_clean_text(row.title)} {_clean_text(row.summary)}"
    candidates: list[str] = []
    for m in _ASCII_ENTITY_RE.findall(text):
        if not m.isdigit() and len(m) >= 2:
            candidates.append(m)
    for m in _QUOTED_RE.findall(text):
        cleaned = m.strip()
        if cleaned and not any(ch in cleaned for ch in "，。！？；："):
            candidates.append(cleaned)
    for m in _ENTITY_SUFFIX_RE.findall(text):
        # 去掉前导常见虚词/动词，保持实体干净
        trimmed = re.sub(r"^(?:在|由|向|与|对|于|为|将|把|被|从|赴|到|出席|访问|召开|举行|宣布|支持|成立|进入)", "", m)
        if len(trimmed) >= 3:
            candidates.append(trimmed)
    return _dedup_keep_order(candidates, limit)


def _phrase_tokens(text: str) -> Counter[str]:
    counts: Counter[str] = Counter()
    cleaned = _clean_text(text)
    for seg in _SPLIT_RE.split(cleaned):
        if not seg:
            continue
        for asc in _ASCII_ENTITY_RE.findall(seg):
            if not asc.isdigit():
                counts[asc] += 1
        for run in _CN_WORD_RE.findall(seg):
            if 2 <= len(run) <= 6 and run not in _STOPWORDS:
                counts[run] += 1
            for size in (4, 3, 2):
                if len(run) < size:
                    continue
                for i in range(len(run) - size + 1):
                    gram = run[i : i + size]
                    if gram not in _STOPWORDS:
                        counts[gram] += 1
    return counts


def extract_keywords(target: News, rows: list[News], entities: list[str], limit: int = 6) -> list[str]:
    # 统计语料文档频率，优先保留区分度高且出现在标题或高频摘要中的词项。
    doc_freq: Counter[str] = Counter()
    for row in rows:
        doc_freq.update(_phrase_tokens(f"{row.title} {row.summary}").keys())

    n_docs = max(1, len(rows))
    title_tokens = _phrase_tokens(target.title)
    summary_tokens = _phrase_tokens(target.summary)
    combined = title_tokens + title_tokens + summary_tokens

    scored: list[tuple[float, str]] = []
    for term, tf in combined.items():
        if term in _STOPWORDS or term.isdigit():
            continue
        if len(term) == 2 and term in {"表示", "进行", "开展", "成为", "提供", "通过", "相关", "主要", "重要", "继续", "目前", "今年"}:
            continue
        idf = 1.0 + math.log((n_docs + 1) / (doc_freq.get(term, 1) + 1))
        in_title = 1.6 if term in title_tokens else 1.0
        len_bonus = 1.25 if 3 <= len(term) <= 6 else 1.0
        scored.append(((1.0 + math.log(tf)) * idf * in_title * len_bonus, term))

    scored.sort(key=lambda pair: (-pair[0], -len(pair[1]), pair[1]))
    # 优先纳入高区分度短语，并避免与已选实体完全重复过多
    ordered = [term for _, term in scored]
    picked = _dedup_keep_order(ordered, limit)
    if not picked and entities:
        return entities[:limit]
    return picked


def find_similar_news(
    target: News,
    rows: list[News],
    heat_map: dict[int, news_heat.HeatMetrics],
    limit: int = 5,
) -> list[dict[str, Any]]:
    if len(rows) <= 1:
        return []
    cleaned = [_clean_text(row.title) for row in rows]
    docs = [features(f"{ct} {ct} {_clean_text(row.summary)}") for ct, row in zip(cleaned, rows)]
    df = Counter(term for doc in docs for term in doc)
    n_docs = len(docs)
    idf = {term: 1.0 + math.log((n_docs + 1) / (count + 1)) for term, count in df.items()}
    vecs = [vector(doc, idf) for doc in docs]

    target_idx = next((i for i, r in enumerate(rows) if r.id == target.id), -1)
    if target_idx < 0:
        return []
    t_vec = vecs[target_idx]
    if not t_vec:
        return []

    scored: list[tuple[float, News]] = []
    for idx, row in enumerate(rows):
        if idx == target_idx:
            continue
        vec = vecs[idx]
        if not vec:
            continue
        sim = sum(val * vec.get(term, 0.0) for term, val in t_vec.items())
        if sim >= 0.08:
            scored.append((sim, row))

    scored.sort(
        key=lambda pair: (
            pair[0],
            heat_map[pair[1].id].heat if pair[1].id in heat_map else 0.0,
            pair[1].published_at or "",
        ),
        reverse=True,
    )
    results: list[dict[str, Any]] = []
    for sim, row in scored[:limit]:
        m = heat_map.get(row.id)
        results.append({
            "id": row.id,
            "title": row.title,
            "source": row.source,
            "published_at": row.published_at,
            "heat": m.heat if m else 1.0,
            "related_count": m.related_count if m else 1,
            "similarity": round(sim, 3),
        })
    return results


def build_detail(news_id: int, rows: list[News]) -> dict[str, Any] | None:
    target = next((row for row in rows if row.id == news_id), None)
    if target is None:
        return None
    heat_map = news_heat.score_news_items(rows)
    metrics = heat_map[target.id]
    entities = extract_entities(target)
    keywords = extract_keywords(target, rows, entities)
    similar = find_similar_news(target, rows, heat_map, limit=5)
    summary_text = (target.summary or "").strip()
    content_text = (target.content or "").strip()
    summary_status = "已有摘要" if summary_text else ("仅标题" if not content_text else "正文可用")
    return {
        "id": target.id,
        "title": target.title,
        "source": target.source,
        "url": target.url,
        "summary": summary_text,
        "content": content_text or None,
        "published_at": target.published_at,
        "heat": metrics.heat,
        "related_count": metrics.related_count,
        "summary_status": summary_status,
        "keywords": keywords,
        "entities": entities,
        "similar_news": similar,
    }
