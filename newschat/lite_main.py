# 课程版入口：加载接口和页面；仅在 live 模式启动轻量采集，不启动上游全流程。
import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.core.contracts import ChatRequest, ChatResponse, News, ResetRequest, State
from app.services import data_service, llm, retrieval
from app.services.collection_scheduler import CollectionScheduler


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """输入应用，按模式启动唯一采集循环；退出时停止新任务并等待当前采集完成。"""
    application.state.collection_scheduler = None
    application.state.collection_task = None
    stop = asyncio.Event()
    task: asyncio.Task[None] | None = None
    if os.environ.get("NEWSCHAT_DATA_MODE", "live").lower() == "live":
        service = await asyncio.to_thread(data_service.configured_service)
        scheduler = CollectionScheduler(service)
        task = asyncio.create_task(scheduler.run(stop), name="newschat-auto-collect")
        application.state.collection_scheduler = scheduler
        application.state.collection_task = task
    try:
        yield
    finally:
        stop.set()
        if task is not None:
            await task


app = FastAPI(title="闻讯 NewsChat", lifespan=lifespan)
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


# 返回按当前数据顺序排列的新闻。
@app.get("/api/news")
async def news() -> dict[str, list[News]]:
    return {"items": await data_service.list_news()}


# 通过会话编号恢复上下文，按检索结果更新清单并封装回答。
@app.post("/api/chat")
async def chat(req: ChatRequest) -> ChatResponse:
    cid = req.conversation_id if req.conversation_id in sessions else uuid4()
    state = sessions.setdefault(cid, State())
    selection = retrieval.resolve(req, state, await data_service.list_news())
    refs = selection.refs
    if refs:
        result = await llm.answer(req.message, refs, state.history.copy())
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
