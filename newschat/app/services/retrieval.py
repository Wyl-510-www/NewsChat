# E 负责选出本轮证据，B 的入口根据 Selection 保存有序清单、选文和历史。
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from app.core.contracts import ChatRequest, News, Selection, State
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
FILLER = re.compile(
    r"请问|请|帮我|给我|找一下|搜一下|搜索|查找|查询|关于|有关|相关|"
    r"列出|列举|推荐|只看|只要|仅看|来自|来源为|来源是|看看|有哪些|有什么|"
    r"最新|最近|近期|热门|热点|新闻|报道|资讯|清单|前?[一二两三123]条|"
    r"[的呢吗吧，。？！、：?！!,:\s]"
)


# 检索条件随会话生命周期保存，与选文和最近三轮自然语言历史相互独立。
@dataclass(frozen=True)
class Filters:
    topic: str = ""
    source: str = ""
    period: tuple[date, date] | None = None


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


# 缺少或无法识别发布时间的新闻只参与不限时间的查询。
def matches(row: News, filters: Filters) -> bool:
    if filters.source and row.source.strip() != filters.source:
        return False
    if filters.period is None:
        return True
    try:
        published = date.fromisoformat((row.published_at or "")[:10])
    except ValueError:
        return False
    start, end = filters.period
    return start <= published <= end


# 识别数据源名称，优先匹配更长的全名。只在库中没有同名源时映射新华网别称。
def parse_filters(text: str, previous: Filters, rows: list[News]) -> Filters | None:
    sources = {r.source.strip() for r in rows if r.source.strip()}
    sources.update({"新华社", "新华网", "人民网"})
    name = next(
        (s for s in sorted(sources, key=lambda s: (-len(s), s)) if s in text), ""
    )
    source = name
    if name in ("新华社", "新华网") and not any(r.source.strip() == name for r in rows):
        source = "新华网" if name == "新华社" else "新华社"
    clear_source = "全部来源" in text or "不限来源" in text
    when = TIME.search(text)
    change = RESET_TOPIC.search(text)
    # 如果来源与日期是唯一的新信息，就继续使用旧主题，不退回全库前三条。
    cleaned = text.replace(name, "") if name else text
    cleaned = cleaned.replace("全部来源", "").replace("不限来源", "")
    topic = FILLER.sub("", NEW_TOPIC.sub("", TIME.sub("", cleaned)))
    modifying = bool(name or clear_source or when)
    if not topic and not modifying and not LIST.search(text):
        return None
    if change or (topic and topic != previous.topic) or (not topic and not modifying):
        previous = Filters()
    period = previous.period
    if when:
        today = datetime.now(timezone(timedelta(hours=8))).date()
        period = period_for(when.group(), today)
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
    if RESET_TOPIC.search(text):
        # 明确换题后，即使新主题无命中也不能再以“它”引用旧文章。
        state.selected_ids.clear()
        state.display_ids.clear()
        setattr(state, "_search_filters", Filters())
    follow = follow_up(text, state, rows)
    if follow is not None:
        return follow
    # 仅在当前 State 上附加检索私有数据，避免修改 B 的共享结构和接口。
    previous = getattr(state, "_search_filters", Filters())
    try:
        filters = parse_filters(text, previous, rows)
    except ValueError:
        return Selection(clarification="请提供有效的日期或天数。")
    if filters is None:
        return Selection(clarification="请补充新闻关键词或指定清单中的序号。")
    candidates = [r for r in rows if r.summary.strip() and matches(r, filters)]
    refs = search(candidates, filters.topic)
    if not refs:
        return Selection()
    setattr(state, "_search_filters", filters)
    return Selection(refs=refs, replace_list=True)
