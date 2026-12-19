# 起步版只拼接本地摘要，便于离线联调。
from app.core.contracts import Answer, News


# 接收本轮问题、证据和历史，返回带 ID 的材料。
async def answer(message: str, refs: list[News], history: list[tuple[str, str]]) -> Answer:
    text = "\n".join(f"[{row.id}] {row.title}：{row.summary}" for row in refs)
    return Answer(answer=text, mode="local")
