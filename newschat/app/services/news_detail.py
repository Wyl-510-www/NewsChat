# 新闻详情分析：提取零残词的关键词与实体，并复用预计算向量快速查找 Top-5 相似报道（纯标准库，0 token）。
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any

from app.core.contracts import News
from app.services import news_heat

_COLUMN_PREFIX_RE = re.compile(
    r"^(?:新华社(?:快讯|消息|权威快报|全媒\+?|评论员文章)?|人民日报(?:评论员文章)?|"
    r"综述|国际随笔|国际观察|财经聚焦|新华全媒\+|中国经济面面观|新华视点|"
    r"文化中国行|经济热点问答|学习进行时|第一观察|追光|记者手记|微镜头|"
    r"新闻分析|热点问答|时政微观察|权威发布|评论|专访|雄安日记|文旅新探[^丨｜|:：]*)\s*[丨｜|:：]\s*"
)
_DATELINE_RE = re.compile(
    r"^(?:新华社|人民网|中新社|央视新闻|本报)[\u4e00-\u9fff]{1,12}\d{1,2}月\d{1,2}日(?:电|讯)\s*(?:[（(][^）)]{1,40}[）)])?\s*"
)
_PUNCT_SPLIT_RE = re.compile(r"[，。！？、；：（）()【】\[\]《》“”‘’\"'—\-·\s|/]+")
_QUOTED_RE = re.compile(r"[“「『《]([^”」』》]{2,14})[”」』》]")
_ASCII_ENTITY_RE = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z][A-Za-z0-9.+-]{1,18}|[A-Za-z]+[0-9][A-Za-z0-9.-]*)(?![A-Za-z0-9])")
_CN_ONLY_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_BAD_SEG_END = set("的了着过给把被将向从由在称说")

_STOPWORDS = {
    "新华社", "人民网", "本报", "记者", "报道", "消息", "表示", "指出", "强调", "举行", "召开",
    "发布", "宣布", "显示", "目前", "日前", "近日", "今天", "昨日", "今年", "去年", "明天",
    "我国", "中国", "全国", "国际", "全球", "国内", "地方", "部门", "有关", "相关", "其中",
    "工作", "发展", "建设", "推进", "推动", "提升", "加强", "促进", "实现", "持续", "不断",
    "进一步", "全面", "深入", "正式", "已经", "正在", "通过", "进行", "开展", "完成", "坚持",
    "问题", "情况", "方面", "领域", "活动", "时间", "数据", "以上", "以下", "以及", "同时",
    "此外", "据悉", "据介绍", "据了解", "当地时间", "北京时间", "主要", "重要", "继续", "成为",
    "提供", "措施", "举措", "内容", "新闻", "媒体", "上新", "开局", "破壁垒", "抓改革",
}

# 精确地名/层级前缀 + 明确机构后缀：绝不贪婪吞吃前文动词或修饰半句。
_GEO_OR_LEVEL = (
    r"(?:中华全国|中国科学院|中国社会|中国|国家|中央|全国|国务院|最高人民|最高|世界|国际|联合国|欧盟|"
    r"北京|上海|天津|重庆|广州|深圳|香港|澳门|台湾|新疆|乌鲁木齐|西藏|黑龙江|哈尔滨|吉林|辽宁|"
    r"河南|郑州|安阳|河北|石家庄|雄安|山西|山东|江苏|南京|浙江|杭州|安徽|福建|福州|泉州|江西|"
    r"湖北|武汉|湖南|长沙|广东|广西|南宁|海南|三亚|四川|成都|贵州|云南|陕西|西安|甘肃|青海|宁夏|绥芬河|"
    r"巴西|美国|美|俄罗斯|俄|乌克兰|乌|伊朗|伊|沙特|也门|苏丹|朝鲜|日本|韩国|印度|法国|德国|英国|"
    r"加拿大|澳大利亚|维也纳|中亚|中俄|中美|中瑞|乌兹别克斯坦|哈萨克斯坦|吉尔吉斯斯坦|塔吉克斯坦|"
    r"北理工|红旗渠|联合健康|苹果|微软|谷歌|华为|腾讯|阿里|字节跳动|百度|宇树)"
)
_ORG_SUFFIX = (
    r"(?:人工智能合作组织|社会科学院|科学院大学|市场监督管理总局|市场监管总局|发展改革委|发展和改革委员会|"
    r"纪律检查委员会|纪委国家监委|人民检察院|人民法院|儿童权利保护委员会|国际经济交流中心|新闻工作者协会|"
    r"特别顾问办公室|爱乐乐团|合作组织|理事会|委员会|人民政府|外交部|商务部|财政部|教育部|公安部|国防部|"
    r"内政部|国务院|医保局|能源局|文物局|气象局|发改委|证监会|参议院|众议院|联邦法院|检察机关|总统府|"
    r"博物馆|图书馆|研究院|研究所|科学院|干部学院|物理学院|大学|学院|医院|银行|保险公司|航空公司|"
    r"集团|公司|协会|联盟|基金会|电视台|通讯社|议会|政府|实训基地|经济带)"
)
_PRECISE_ORG_RE = re.compile(f"(?:{_GEO_OR_LEVEL}[\\u4e00-\\u9fff]{{0,4}}{_ORG_SUFFIX})")
_STANDALONE_ORG_RE = re.compile(
    r"(?:中央经济工作会议|世界人工智能合作组织|世界顶尖科学家论坛|全国人民代表大会|全国政协|"
    r"中央纪委国家监委|国家市场监督管理总局|国家发展改革委|国家能源局|国家医保局|国家文物局|"
    r"最高人民检察院|最高人民法院|中国科学院大学|中国社会科学院|中国国际经济交流中心|"
    r"上海博物馆|国家博物馆|国家图书馆|维也纳爱乐乐团|国务院新闻办公室|外交部|财政部|商务部|国防部|教育部|公安部|内政部)"
)

# 完整中文新闻实词词表：精确词典匹配，绝不产生任何劈词或截断残词。
_DOMAIN_TERMS: tuple[str, ...] = tuple(sorted({
    # 科技与人工智能
    "人工智能", "大模型", "大语言模型", "智能体", "具身智能", "具身模型", "机器学习", "深度学习",
    "算力", "芯片", "半导体", "后量子密码", "量子计算", "量子通信", "自动驾驶", "机器人", "人形机器人",
    "低空经济", "商业航天", "人造卫星", "伴飞卫星", "航天发射", "国产大飞机", "大飞机", "民航", "航线",
    "新能源汽车", "新能源", "光伏", "风电", "储能", "氢能", "电池技术", "拓扑材料", "忆阻器",
    "生物医药", "基因编辑", "脑机接口", "科技创新", "新质生产力", "数字经济", "网络安全", "数据安全",
    "社交媒体", "聊天机器人",
    # 经济、财政、能源与市场
    "中央经济工作会议", "高质量发展", "对外开放", "高水平对外开放", "统一大市场", "全国统一电力市场",
    "全社会用电量", "售电行业", "电力零售市场", "增量政策", "宏观政策", "财政政策", "货币政策",
    "内需潜力", "消费热", "错峰游", "实体经济", "民营经济", "外资外贸", "一带一路", "中欧班列",
    "资本市场", "金融监管", "市场监管", "地方标准", "营商环境", "粮食产量", "大国粮仓", "南繁基地",
    "乡村振兴", "产业发展", "平陆运河", "经济带", "南水北调", "应急供水", "支柱产业", "转型发展",
    # 民生、医保、法治与社会
    "分娩镇痛", "医保基金", "医保骗保", "生育支持", "基本医保", "医疗改革", "公共卫生", "药品集采",
    "养老服务", "就业保障", "民生保障", "教育改革", "高校思政", "立德树人", "未成年人", "基础教育",
    "集中整治", "反腐败", "审查调查", "检察机关", "食品安全", "提级调查", "生态保护", "绿色低碳",
    "气候变化", "防灾减灾", "应急管理", "法治建设", "知识产权",
    # 文化、文旅与体育
    "中华文化", "文化强国", "文化遗产", "非物质文化遗产", "博物馆", "图书馆", "艺术展", "文物保护",
    "考古发掘", "丝绸之路", "丝路交流", "全媒体传播", "主流媒体", "系统性变革", "新闻年鉴",
    "冰雪旅游", "冰雪经济", "滑雪场", "文旅融合", "百年口岸", "新年音乐会", "诺贝尔化学奖",
    "体育赛事", "冬奥会", "奥运会", "亚运会", "世界杯",
    # 时政与国际外交
    "澳门回归", "粤港澳大湾区", "雄安新区", "长三角", "京津冀", "海南自贸港", "长江经济带",
    "外长会晤", "中国—中亚", "多边合作", "全球治理", "二十国集团", "外交部长", "新外长人选",
    "国防授权法案", "克里米亚大桥", "胡塞武装", "天然气", "石油部长", "能源危机", "节约能源",
    "俄乌冲突", "中东局势", "停火协议", "军事扩张", "和平国家", "中苏友谊", "领海", "无人机袭击",
}, key=len, reverse=True))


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
        if not item or len(item) < 2 or item in _STOPWORDS or item.isdigit():
            continue
        if any(item == prev or (len(item) >= 2 and item in prev) for prev in result):
            continue
        result = [prev for prev in result if not (len(prev) >= 2 and prev in item and len(item) <= 12)]
        result.append(item)
        if len(result) >= limit:
            break
    return result


def extract_entities(row: News, limit: int = 6) -> list[str]:
    text = f"{_clean_text(row.title)} {_clean_text(row.summary)[:450]}"
    candidates: list[str] = []
    # 1. 明确的独立专有机构/会议名称
    for m in _STANDALONE_ORG_RE.findall(text):
        candidates.append(m)
    # 2. 精确地名/层级前缀 + 机构后缀（绝不吞吃前文半句）
    for m in _PRECISE_ORG_RE.findall(text):
        if 2 <= len(m) <= 14 and m not in _STOPWORDS:
            candidates.append(m)
    # 3. 英文/型号专名（如 C919、AI、G20、DeepSeek）
    for m in _ASCII_ENTITY_RE.findall(text):
        if not m.isdigit() and len(m) >= 2:
            candidates.append(m)
    # 4. 书名号《...》内的作品/法规/刊物专名
    for m in re.findall(r"《([^》]{2,14})》", text):
        cleaned = m.strip()
        if cleaned and not any(ch in cleaned for ch in "，。！？；："):
            candidates.append(cleaned)
    return _dedup_keep_order(candidates, limit)


def extract_keywords(target: News, rows: list[News], entities: list[str], limit: int = 6) -> list[str]:
    title_clean = _clean_text(target.title)
    summary_clean = _clean_text(target.summary)[:500]
    counts: Counter[str] = Counter()

    # 1. 精确完整领域词典匹配（标题权重高于摘要，零劈词、零残词）
    for term in _DOMAIN_TERMS:
        in_t = title_clean.count(term)
        in_s = summary_clean.count(term)
        if in_t or in_s:
            counts[term] += in_t * 5 + min(in_s, 3) * 2

    # 2. 引号/书名号内的完整概念词（2~8 字）
    for src, weight in ((title_clean, 4), (summary_clean, 2)):
        for m in _QUOTED_RE.findall(src):
            c = m.strip()
            if 2 <= len(c) <= 8 and not any(ch in c for ch in "，。！？；：") and c not in _STOPWORDS:
                counts[c] += weight
        for m in _ASCII_ENTITY_RE.findall(src):
            if not m.isdigit() and len(m) >= 2:
                counts[m] += weight

    # 3. 已提取的精炼实体（长度 <= 10）
    for ent in entities:
        if 2 <= len(ent) <= 10 and ent not in _STOPWORDS:
            counts[ent] += 3

    # 4. 仅按标点切出的 2~7 字天然完整短语（绝不做单字切分或定长硬截断）
    for src, weight in ((title_clean, 3), (summary_clean, 1)):
        for seg in _PUNCT_SPLIT_RE.split(src):
            seg = seg.strip()
            if (
                2 <= len(seg) <= 7
                and _CN_ONLY_RE.match(seg)
                and seg not in _STOPWORDS
                and seg[0] not in _BAD_SEG_END
                and seg[-1] not in _BAD_SEG_END
                and not seg.endswith(("表示", "指出", "强调", "举行", "召开", "宣布"))
            ):
                counts[seg] += weight

    scored = sorted(
        ((score * (1.15 if 2 <= len(term) <= 6 else 1.0), term) for term, score in counts.items()),
        key=lambda pair: (-pair[0], -len(pair[1]), pair[1]),
    )
    picked = _dedup_keep_order([term for _, term in scored], limit)
    if not picked and entities:
        return entities[:limit]
    return picked


def find_similar_news(
    target: News,
    rows: list[News],
    heat_map: dict[int, news_heat.HeatMetrics],
    full_vecs: dict[int, dict[str, float]],
    limit: int = 5,
) -> list[dict[str, Any]]:
    if len(rows) <= 1:
        return []
    t_vec = full_vecs.get(target.id)
    if not t_vec:
        return []

    scored: list[tuple[float, News]] = []
    for row in rows:
        if row.id == target.id:
            continue
        vec = full_vecs.get(row.id)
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
    heat_map, full_vecs = news_heat.score_and_vectors(rows)
    metrics = heat_map[target.id]
    entities = extract_entities(target)
    keywords = extract_keywords(target, rows, entities)
    similar = find_similar_news(target, rows, heat_map, full_vecs, limit=5)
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
