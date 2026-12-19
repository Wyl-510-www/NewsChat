# 三条虚构新闻，仅用于联调。C 后续接入采集与数据库。
from app.core.contracts import News

SAMPLES = (
    News(id=83, title="青禾市试点夜间公交", source="青禾日报",
         url="https://example.org/83", summary="两条夜间公交线将试运行一个月，末班车延至零点。"),
    News(id=41, title="夜班公交增加高校站点", source="湖畔周刊",
         url="https://example.org/41", summary="夜班公交新增三处高校站点，周五和周六加密班次。"),
    News(id=72, title="河湾图书馆开放自习室", source="河湾通讯",
         url="https://example.org/72", summary="图书馆新增六十个自习座位，可提前一天预约。"),
)


# 模拟重复采集，不发起网络请求。
async def collect() -> dict:
    return {"mode": "mock", "added": 0, "duplicates": len(SAMPLES), "sources": []}


# 返回独立列表，方便联调时模拟排序变化。
async def list_news() -> list[News]:
    return list(SAMPLES)
