# E 的课程版新闻索引。只使用标准库，在本轮筛选出的候选中计算 TF-IDF。
import math
import re
import unicodedata
from collections import Counter

from app.core.contracts import News


# 统一全角字符与大小写，中文相邻空格不打断词组，标点分隔不同片段。
def features(text: str) -> Counter[str]:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", text)
    counts: Counter[str] = Counter()
    for part in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text):
        if part.isascii():
            counts[part] += 1
            continue
        for size in (2, 3):
            counts.update(part[i : i + size] for i in range(len(part) - size + 1))
    return counts


# 标题权重为摘要的两倍。分开提取，避免跨字段生成虚假词组。
def document(row: News) -> Counter[str]:
    title = features(row.title)
    return title + title + features(row.summary)


# 使用对数词频和平滑逆文档频率，归一化后点积即为余弦相似度。
def vector(counts: Counter[str], idf: dict[str, float]) -> dict[str, float]:
    weights = {
        term: (1 + math.log(n)) * idf[term] for term, n in counts.items() if term in idf
    }
    norm = math.sqrt(sum(x * x for x in weights.values())) or 1.0
    return {term: weight / norm for term, weight in weights.items()}


# 只返回有重叠词项的新闻。同分保留数据服务的原始顺序，无主题时沿用清单顺序。
def search(rows: list[News], topic: str, limit: int = 3) -> list[News]:
    limit = max(0, min(3, limit))
    if not topic:
        return rows[:limit]
    docs = [document(row) for row in rows]
    df = Counter(term for doc in docs for term in doc)
    idf = {t: 1 + math.log((len(rows) + 1) / (n + 1)) for t, n in df.items()}
    query = vector(features(topic), idf)
    if not query:
        return []
    hits: list[tuple[float, News]] = []
    for row, doc in zip(rows, docs):
        if query.keys().isdisjoint(doc):
            continue
        weights = vector(doc, idf)
        score = sum(q * weights.get(term, 0.0) for term, q in query.items())
        hits.append((score, row))
    hits.sort(key=lambda pair: pair[0], reverse=True)
    if not hits:
        return []
    # 较长主题（特征数 >= 6）时过滤远弱于最高分的边角沾边报道，避免混入无关新闻凑数。
    if len(query) >= 6:
        floor = hits[0][0] * 0.20
        hits = [(score, row) for score, row in hits if score >= floor]
    return [row for _, row in hits[:limit]]
