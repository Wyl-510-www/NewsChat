# 课程版入口，仅加载四个接口和独立页面，不启动上游任务。
from datetime import date as CalendarDate
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.core.contracts import ChatRequest, ChatResponse, News, ResetRequest, State
from app.services import data_service, llm, retrieval

app = FastAPI(title="闻讯 NewsChat")
WEB = Path(__file__).resolve().parent / "web"
app.mount("/web", StaticFiles(directory=WEB), name="web")
sessions: dict[UUID, State] = {}


# 打开课程版页面。
@app.get("/")
async def home() -> FileResponse:
    return FileResponse(WEB / "index.html")


# 交由数据服务更新配置中的来源。
@app.post("/api/collect")
async def collect() -> dict:
    return await data_service.collect()


# 组合筛选，按 ID 查询也保留相同的列表结构。日期未知时不参与日期匹配。
@app.get("/api/news")
async def news(keyword: str = "", source: str = "", date: CalendarDate | None = None,
               id: int | None = None) -> dict[str, list[News]]:
    rows = await data_service.list_news()
    query = keyword.strip().casefold()
    return {"items": [
        row for row in rows
        if (id is None or row.id == id)
        and (not source or row.source == source)
        and (not date or (row.published_at or "")[:10] == date.isoformat())
        and query in f"{row.title} {row.summary}".casefold()
    ]}


# 通过会话编号恢复上下文，按检索结果更新清单并封装回答。
@app.post("/api/chat")
async def chat(req: ChatRequest) -> ChatResponse:
    cid = req.conversation_id or uuid4()
    if req.single_turn:
        state = State()
    else:
        if cid not in sessions:
            cid = uuid4()
            sessions[cid] = State()
        state = sessions[cid]
    selection = retrieval.resolve(req, state, await data_service.list_news())
    refs = selection.refs[:3]
    if refs:
        result = await llm.answer(req.message, refs, state.history.copy())
        if result.mode == "insufficient":
            return ChatResponse(**result.model_dump(), conversation_id=cid,
                                references=[], display_ids=state.display_ids)
        state.selected_ids = [row.id for row in refs]
        if selection.replace_list:
            state.display_ids = state.selected_ids.copy()
        state.history = (state.history + [(req.message, result.answer)])[-3:]
        return ChatResponse(**result.model_dump(), conversation_id=cid,
                            references=refs, display_ids=state.display_ids)
    return ChatResponse(conversation_id=cid, references=[], display_ids=state.display_ids,
                        answer=selection.clarification or "材料不足，请换个问题或选中新闻。",
                        mode="clarify" if selection.clarification else "insufficient")


# 删除指定会话，发放空白会话编号。
@app.post("/api/chat/reset")
async def reset(req: ResetRequest) -> dict[str, UUID]:
    if req.conversation_id:
        sessions.pop(req.conversation_id, None)
    cid = uuid4()
    sessions[cid] = State()
    return {"conversation_id": cid}
