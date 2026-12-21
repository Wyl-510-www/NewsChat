# 参考 TrendSonar 的事件聚类与热度累加思路：
# 1. 来源基础权重来自可配置 news_sources.json（不模拟平台阅读量）；
# 2. 对同一事件的多篇报道做非破坏性分组，按 URL 去重后累加来源权重，并保留原始新闻与 ID；
# 3. 结合跨源共振与发布时间新鲜度（未知发布时间不补造，时效加成为 0），拉大热度区分度。
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.core.contracts import News
from app.services.search_index import features, vector

CLUSTERING_TIME_WINDOW_HOURS = 72.0
MIN_CLUSTER_TITLE_LEN = 6
TITLE_SIM_THRESHOLD = 0.30
COMBINED_SIM_THRESHOLD = 0.27
FULL_SIM_THRESHOLD = 0.60
UNKNOWN_TIME_TITLE_SIM_THRESHOLD = 0.45
CROSS_SOURCE_BONUS = 0.5
MAX_RECENCY_BONUS = 0.9
RECENCY_HALF_LIFE_HOURS = 24.0

# 去除常见电讯/栏目固定前缀，避免“新华社消息丨”等模板词干扰同事件识别或制造误聚合。
_COLUMN_PREFIX_RE = re.compile(
    r"^(?:新华社(?:快讯|消息|权威快报|全媒\+?|评论员文章)?|人民日报(?:评论员文章)?|"
    r"综述|国际随笔|国际观察|财经聚焦|新华全媒\+|中国经济面面观|新华视点|"
    r"文化中国行|经济热点问答|学习进行时|第一观察|追光|记者手记|微镜头|"
    r"新闻分析|热点问答|时政微观察|权威发布)\s*[丨｜|:：]\s*"
)


@dataclass(frozen=True)
class HeatMetrics:
    heat: float
    related_count: int
    event_sources: int
    cluster_id: int = 0


# 读取来源配置基础权重；未配置时采用上游默认值 1.0。
def source_weights() -> dict[str, float]:
    path = Path(os.environ.get("NEWSCHAT_SOURCES_PATH", str(
        Path(__file__).resolve().parents[2] / "data" / "news_sources.json")))
    result: dict[str, float] = {}
    for source in json.loads(path.read_text(encoding="utf-8-sig")):
        weight = float(source.get("weight", 1.0))
        if not math.isfinite(weight) or weight < 0:
            raise ValueError("来源热度权重必须是非负有限数值")
        result[source["name"]] = weight
    return result


def _clean_title(title: str) -> str:
    cur = title.strip()
    prev = None
    while cur != prev:
        prev = cur
        cur = _COLUMN_PREFIX_RE.sub("", cur).strip()
    return cur


def _parse_published_at(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _cosine(v1: dict[str, float], v2: dict[str, float]) -> float:
    if not v1 or not v2:
        return 0.0
    if len(v1) > len(v2):
        v1, v2 = v2, v1
    return sum(val * v2.get(term, 0.0) for term, val in v1.items())


def _build_tfidf_vectors(texts: list[str]) -> list[dict[str, float]]:
    docs = [features(text) for text in texts]
    df = Counter(term for doc in docs for term in doc)
    n_docs = len(docs)
    idf = {term: 1.0 + math.log((n_docs + 1) / (count + 1)) for term, count in df.items()}
    return [vector(doc, idf) for doc in docs]


def _within_time_window(t1: datetime | None, t2: datetime | None) -> bool:
    if t1 is None or t2 is None:
        return True
    return abs((t1 - t2).total_seconds()) <= CLUSTERING_TIME_WINDOW_HOURS * 3600.0


def _recency_bonus(published: datetime | None, reference_time: datetime | None) -> float:
    if published is None or reference_time is None:
        return 0.0
    age_hours = max(0.0, (reference_time - published).total_seconds() / 3600.0)
    return MAX_RECENCY_BONUS * math.exp(-age_hours / RECENCY_HALF_LIFE_HOURS)


# 为新闻列表计算非破坏性事件聚合热度，不修改输入顺序、ID 或发布时间。
def score_news_items(rows: list[News], weights: dict[str, float] | None = None) -> dict[int, HeatMetrics]:
    if not rows:
        return {}
    weight_map = source_weights() if weights is None else weights
    cleaned_titles = [_clean_title(row.title) for row in rows]
    title_vecs = _build_tfidf_vectors(cleaned_titles)
    full_vecs = _build_tfidf_vectors(
        [f"{ct} {ct} {row.summary}" for ct, row in zip(cleaned_titles, rows)]
    )
    times = [_parse_published_at(row.published_at) for row in rows]
    valid_times = [dt for dt in times if dt is not None]
    reference_time = max(valid_times) if len(valid_times) >= 2 and max(valid_times) > min(valid_times) else None

    # 高权重、较新报道优先作为簇 Leader；候选只与 Leader 比对，避免传递漂移。
    order = sorted(
        range(len(rows)),
        key=lambda idx: (
            -weight_map.get(rows[idx].source, 1.0),
            -(times[idx].timestamp() if times[idx] is not None else float("-inf")),
            rows[idx].id,
        ),
    )

    clusters: list[list[int]] = []
    for idx in order:
        ct = cleaned_titles[idx]
        if len(ct) < MIN_CLUSTER_TITLE_LEN:
            clusters.append([idx])
            continue

        best_cluster = -1
        best_sim = 0.0
        for c_idx, members in enumerate(clusters):
            leader = members[0]
            if len(cleaned_titles[leader]) < MIN_CLUSTER_TITLE_LEN:
                continue
            if not _within_time_window(times[leader], times[idx]):
                continue
            t_sim = _cosine(title_vecs[leader], title_vecs[idx])
            f_sim = _cosine(full_vecs[leader], full_vecs[idx])
            combined = 0.65 * t_sim + 0.35 * f_sim
            either_time_unknown = times[leader] is None or times[idx] is None
            if either_time_unknown:
                matched = t_sim >= UNKNOWN_TIME_TITLE_SIM_THRESHOLD
            else:
                matched = (
                    (t_sim >= TITLE_SIM_THRESHOLD and combined >= COMBINED_SIM_THRESHOLD)
                    or f_sim >= FULL_SIM_THRESHOLD
                )
            if matched and combined > best_sim:
                best_sim = combined
                best_cluster = c_idx

        if best_cluster >= 0:
            clusters[best_cluster].append(idx)
        else:
            clusters.append([idx])

    metrics: dict[int, HeatMetrics] = {}
    for cluster_idx, members in enumerate(clusters, 1):
        # 对齐 TrendSonar：按 URL 去重后累加事件内各报道的来源权重。
        seen_urls: set[str] = set()
        unique_members: list[News] = []
        for idx in members:
            row = rows[idx]
            url = row.url.strip()
            if url:
                if url in seen_urls:
                    continue
                seen_urls.add(url)
            unique_members.append(row)

        event_weight = sum(weight_map.get(m.source, 1.0) for m in unique_members)
        unique_sources = len({m.source.strip() for m in unique_members if m.source.strip()})
        cross_bonus = CROSS_SOURCE_BONUS * max(0, unique_sources - 1)
        related_count = max(1, len(unique_members))

        for idx in members:
            row = rows[idx]
            recency = _recency_bonus(times[idx], reference_time)
            score = round(event_weight + cross_bonus + recency, 1)
            metrics[row.id] = HeatMetrics(
                heat=score,
                related_count=related_count,
                event_sources=max(1, unique_sources),
                cluster_id=cluster_idx,
            )

    return metrics


# 面向“热点/热门/最热”问答：按全库事件热度降序，优先选出不同事件的代表报道。
def pick_hot_distinct(candidates: list[News], all_rows: list[News], limit: int = 3) -> list[News]:
    if not candidates or limit <= 0:
        return []
    heat_map = score_news_items(all_rows or candidates)
    ranked = sorted(
        enumerate(candidates),
        key=lambda pair: (
            -(heat_map[pair[1].id].heat if pair[1].id in heat_map else 0.0),
            -(_parse_published_at(pair[1].published_at).timestamp()
              if _parse_published_at(pair[1].published_at) is not None else float("-inf")),
            pair[0],
        ),
    )
    picked: list[News] = []
    seen_clusters: set[int] = set()
    deferred: list[News] = []
    for _, row in ranked:
        cid = heat_map[row.id].cluster_id if row.id in heat_map else 0
        if cid and cid in seen_clusters:
            deferred.append(row)
            continue
        if cid:
            seen_clusters.add(cid)
        picked.append(row)
        if len(picked) >= limit:
            return picked
    for row in deferred:
        picked.append(row)
        if len(picked) >= limit:
            break
    return picked
