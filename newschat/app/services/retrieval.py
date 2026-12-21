# E 负责选出本轮证据，B 的入口根据 Selection 保存有序清单、选文和历史。
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app.core import contracts
from app.core.contracts import ChatRequest, News, Selection, State
from app.services import news_heat
from app.services.search_index import search

ORDINAL = re.compile(r"第\s*([零〇一二两三四五六七八九十百]+|\d+)\s*[条篇则个]")
REFERENCE = re.compile(
    r"它们|这两篇|这两条|这几条|这些报道|它|这条|这篇|该报道|该新闻|刚才那条|上一条"
)
PLURAL = {"它们", "这两篇", "这两条", "这几条", "这些报道"}
NUMBERS = {"一": 1, "二": 2, "两": 2, "三": 3}
TIME = re.compile(
    r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}日?|今天|今日|昨天|昨日|前天|(?:最近|近|过去)(?:[一二两三四五六七八九十]|\d{1,3})天|近一周|不限时间|所有时间"
)
DAYS = dict(zip("一二三四五六七八九十", range(1, 11))) | {"两": 2}
NEW_TOPIC = re.compile(r"换个?话题|换成|改看|换到|换个主题|重新搜索")
RESET_TOPIC = re.compile(r"换个?话题|换个主题|重新搜索")
LIST = re.compile(r"清单|热点|新闻|报道|资讯|列出|列举|推荐|最新|哪些")
HOT_QUERY = re.compile(r"热点|热门|最热")
REQUESTED_LIMIT = re.compile(r"(?<!第)(?:前\s*)?([一二两三123])\s*[条篇则个]")
FILLER = re.compile(
    r"请问|请|帮我|给我|找一下|搜一下|搜索|查找|查询|关于|有关|相关|"
    r"列出|列举|推荐|只看|只要|仅看|来自|来源为|来源是|看看|有哪些|有什么|"
    r"发布了|发布|刊发了|刊发|播发了|播发|发了|哪些|什么|"
    r"最新|最近|近期|热门|热点|新闻|报道|资讯|清单|前?[一二两三123几][条篇则个]|"
    r"[的呢吗吧，。？！、：?！!,:\s]"
)


# 兼容尚未同步主分支的课程起步版。合入后统一使用 B 的 Filters。
@dataclass(frozen=True)
class LegacyFilters:
    topic: str = ""
    source: str = ""
    date: str = ""


Filters = getattr(contracts, "Filters", LegacyFilters)


# 日期与 B 的单日接口保持一致。多日条件保存绝对起止日期，跨日追问不漂移。
def date_filter(token: str, today: date) -> str:
    period = period_for(token, today)
    if not period:
        return ""
    start, end = period
    return (
        start.isoformat() if start == end else f"{start.isoformat()}/{end.isoformat()}"
    )


# 以北京时间解释相对时间，绝对日期使用与新闻列表接口一致的日期前缀。
def period_for(token: str, today: date) -> tuple[date, date] | None:
    if token in ("不限时间", "所有时间"):
        return None
    if token[0].isdigit():
        year, month, day = map(int, re.findall(r"\d+", token))
        value = date(year, month, day)
        return value, value
    if token.startswith(("近", "最近", "过去")):
        n = token.removeprefix("最近").removeprefix("过去").removeprefix("近")[:-1]
        days = 7 if token == "近一周" else int(n) if n.isdecimal() else DAYS[n]
        if not days:
            raise ValueError("天数必须大于零")
        return today - timedelta(days=days - 1), today
    offset = {"昨天": 1, "昨日": 1, "前天": 2}.get(token, 0)
    value = today - timedelta(days=offset)
    return value, value


BEIJING_TZ = timezone(timedelta(hours=8))


# 将带时区的发布时间统一换算为北京时间日期；无时区信息时保留原日期前缀。
def published_date(value: str | None) -> date | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    if dt.tzinfo is not None:
        return dt.astimezone(BEIJING_TZ).date()
    return dt.date()


# 缺少或无法识别发布时间的新闻只参与不限时间的查询。
def matches(row: News, filters: Filters) -> bool:
    if filters.source and row.source.strip() != filters.source:
        return False
    if not filters.date:
        return True
    published = published_date(row.published_at)
    if published is None:
        return False
    start, _, end = filters.date.partition("/")
    return start <= published.isoformat() <= (end or start)


# 识别数据源名称，优先匹配更长的全名。只在库中没有同名源时映射新华网别称。
def parse_filters(text: str, previous: Filters, rows: list[News]) -> Filters | None:
    sources = {r.source.strip() for r in rows if r.source.strip()}
    sources.update({"新华社", "新华网", "人民网", "Readhub"})
    name = next(
        (
            s
            for s in sorted(sources, key=lambda s: (-len(s), s))
            if s.casefold() in text.casefold()
        ),
        "",
    )
    source = name
    if name in ("新华社", "新华网") and not any(r.source.strip() == name for r in rows):
        source = "新华网" if name == "新华社" else "新华社"
    clear_source = "全部来源" in text or "不限来源" in text
    when = TIME.search(text)
    change = RESET_TOPIC.search(text)
    # 如果来源与日期是唯一的新信息，就继续使用旧主题，不退回全库前三条。
    cleaned = re.sub(re.escape(name), "", text, flags=re.IGNORECASE) if name else text
    cleaned = cleaned.replace("全部来源", "").replace("不限来源", "")
    topic = FILLER.sub("", NEW_TOPIC.sub("", TIME.sub("", cleaned)))
    modifying = bool(name or clear_source or when)
    if not topic and not modifying and not LIST.search(text):
        return None
    if change or (topic and topic != previous.topic) or (not topic and not modifying):
        previous = Filters()
    period = previous.date
    if when:
        today = datetime.now(timezone(timedelta(hours=8))).date()
        period = date_filter(when.group(), today)
    return Filters(
        topic or previous.topic,
        "" if clear_source else source or previous.source,
        period,
    )


# 保持用户给出的顺序并去重，失效时整次澄清，不能悄悄换成其他文章。
def by_ids(ids: list[int], rows: list[News]) -> Selection:
    lookup = {r.id: r for r in rows}
    unique = list(dict.fromkeys(ids))
    if any(i not in lookup for i in unique):
        return Selection(clarification="材料已失效，请重新列出新闻。")
    if len(unique) > 3:
        return Selection(clarification="一次最多比较三篇新闻，请重新选择。")
    return Selection(refs=[lookup[i] for i in unique])


# 按问题中的出现顺序组合“它”和序号。数据库刷新不能改变已经展示的编号。
def follow_up(text: str, state: State, rows: list[News]) -> Selection | None:
    correction = re.search(r"不是.+?(?:而是|是|改成|改为)(?=第)", text)
    if correction:
        text = text[correction.end() :]
    ids: list[int] = []
    for match in re.finditer(f"{ORDINAL.pattern}|{REFERENCE.pattern}", text):
        number = match.group(1)
        if number:
            if not state.display_ids:
                return Selection(clarification="请先列出新闻，再按序号追问。")
            pos = int(number) if number.isdecimal() else NUMBERS.get(number, 0)
            if not 1 <= pos <= len(state.display_ids):
                return Selection(clarification="序号超出当前清单，请重新选择。")
            ids.append(state.display_ids[pos - 1])
        elif match.group() in PLURAL:
            selected = state.selected_ids
            if len(selected) < 2 or ("两" in match.group() and len(selected) != 2):
                return Selection(clarification="请说明要比较哪几条新闻。")
            ids.extend(selected)
        elif len(state.selected_ids) == 1:
            ids.extend(state.selected_ids)
        else:
            return Selection(clarification="请先选中一条新闻，再使用指代。")
    return by_ids(ids, rows) if ids else None


# 优先采用手选 ID，其次解析旧清单，最后按条件筛选和排序。
def resolve(req: ChatRequest, state: State, rows: list[News]) -> Selection:
    if req.selected_ids:
        return by_ids(req.selected_ids, rows)
    text = unicodedata.normalize("NFKC", req.message).strip()
    # 未命中的换题不推进状态。只有成功列出新清单后，入口才替换旧编号。
    follow = None if RESET_TOPIC.search(text) else follow_up(text, state, rows)
    if follow is not None:
        return follow
    previous = getattr(state, "filters", Filters())
    try:
        filters = parse_filters(text, previous, rows)
    except ValueError:
        return Selection(clarification="请提供有效的日期或天数。")
    if filters is None:
        return Selection(clarification="请补充新闻关键词或指定清单中的序号。")
    candidates = [r for r in rows if r.summary.strip() and matches(r, filters)]
    lim_match = REQUESTED_LIMIT.search(text)
    limit = (
        int(lim_match.group(1)) if lim_match and lim_match.group(1).isdecimal()
        else NUMBERS.get(lim_match.group(1), 3) if lim_match
        else 3
    )
    if not filters.topic and HOT_QUERY.search(text):
        refs = news_heat.pick_hot_distinct(candidates, rows, limit=limit)
    else:
        refs = search(candidates, filters.topic, limit=limit)
    if not refs:
        return Selection()
    if hasattr(Selection, "filters"):
        # 最新入口由 B 统一提交状态。追问、澄清和空结果不会改写条件。
        return Selection(refs=refs, replace_list=True, filters=filters)
    # 仅为起步版入口补齐会话字段，避免分支独立运行时丢失筛选。
    state.filters = filters
    return Selection(refs=refs, replace_list=True)
