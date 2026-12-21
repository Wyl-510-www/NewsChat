# 课程版入口：加载接口和页面；仅在 live 模式启动轻量采集，不启动上游全流程。
import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import date as CalendarDate
from pathlib import Path
from typing import AsyncIterator
from uuid import UUID, uuid4

import httpx
from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.core.contracts import ChatRequest, ChatResponse, Collection, Filters, News, ResetRequest, State
from app.services import data_service, llm, news_detail, news_heat, retrieval
from app.services.collection_scheduler import CollectionScheduler

MAX_PERSISTED_SESSIONS = 100


def _sessions_file() -> Path | None:
    if os.environ.get("NEWSCHAT_DATA_MODE", "live").lower() == "mock":
        return None
    custom = os.environ.get("NEWSCHAT_SESSIONS_PATH", "").strip()
    if custom:
        return Path(custom)
    db_path = os.environ.get("NEWSCHAT_DB_PATH", "").strip()
    base = Path(db_path).parent if db_path else (Path(__file__).resolve().parent / "data")
    return base / "sessions.db.json"


def _load_sessions() -> None:
    path = _sessions_file()
    if path is None or not path.exists():
        return
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return
        for key, item in raw.items():
            if not isinstance(item, dict):
                continue
            try:
                cid = UUID(str(key))
            except ValueError:
                continue
            flt = item.get("filters") if isinstance(item.get("filters"), dict) else {}
            hist_raw = item.get("history") if isinstance(item.get("history"), list) else []
            history = [
                (str(pair[0]), str(pair[1]))
                for pair in hist_raw
                if isinstance(pair, (list, tuple)) and len(pair) == 2
            ][-3:]
            sessions[cid] = State(
                display_ids=[int(x) for x in item.get("display_ids", []) if isinstance(x, int)],
                selected_ids=[int(x) for x in item.get("selected_ids", []) if isinstance(x, int)],
                filters=Filters(
                    topic=str(flt.get("topic", "")),
                    source=str(flt.get("source", "")),
                    date=str(flt.get("date", "")),
                ),
                history=history,
            )
    except (OSError, ValueError, TypeError):
        return


def _save_sessions() -> None:
    path = _sessions_file()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        items = list(sessions.items())[-MAX_PERSISTED_SESSIONS:]
        data = {
            str(cid): {
                "display_ids": st.display_ids,
                "selected_ids": st.selected_ids,
                "filters": {
                    "topic": st.filters.topic,
                    "source": st.filters.source,
                    "date": st.filters.date,
                },
                "history": [[q, a] for q, a in st.history[-3:]],
            }
            for cid, st in items
            if st.display_ids or st.selected_ids or st.history
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """输入应用，按模式启动唯一采集循环；退出时停止新任务并等待当前采集完成。"""
    _load_sessions()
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


# 仅加载课程目录的模型配置，保留终端显式设置的值（包括空密钥）。
def load_model_settings(path: Path) -> None:
    values = dotenv_values(path, interpolate=False, encoding="utf-8-sig")
    for name in ("DEEPSEEK_API_KEY", "DEEPSEEK_MODEL", "DEEPSEEK_TIMEOUT_SECONDS"):
        if values.get(name) is not None:
            os.environ.setdefault(name, values[name])


load_model_settings(Path(__file__).resolve().with_name(".env"))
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
async def collect() -> Collection:
    try:
        report = Collection.model_validate(await data_service.collect())
    except (OSError, httpx.HTTPError):
        return Collection(mode="failed", added=0, duplicates=0, sources=[],
                          reason="采集服务异常或超时，请查看已有新闻。")
    if report.sources:
        successes = sum(item.ok for item in report.sources)
        if successes < len(report.sources):
            report.mode = "partial" if successes else "failed"
    return report


# 列表与聊天共享读取边界，读库失败与真实空列表分开处理。
async def read_rows() -> list[News]:
    try:
        return await data_service.list_news()
    except (OSError, httpx.HTTPError) as exc:
        raise HTTPException(503, "新闻数据暂不可用") from exc


# 组合筛选，按 ID 查询也保留相同的列表结构。日期未知时不参与日期匹配。
@app.get("/api/news")
async def news(keyword: str = "", source: str = "", date: CalendarDate | None = None,
               id: int | None = None) -> dict[str, list[News]]:
    rows = await read_rows()
    query = keyword.strip().casefold()
    heat_map = await asyncio.to_thread(news_heat.score_news_items, rows)
    return {"items": [
        row.model_copy(update={
            "heat": heat_map[row.id].heat,
            "related_count": heat_map[row.id].related_count,
        }) for row in rows
        if (id is None or row.id == id)
        and (not source or row.source == source)
        and (not date or retrieval.published_date(row.published_at) == date)
        and query in f"{row.title} {row.summary}".casefold()
    ]}


# 返回单条新闻详情（含摘要、原文链接、热度、关联报道数、关键词、实体与可能相似报道）。
@app.get("/api/news/{news_id}/detail")
async def get_news_detail(news_id: int) -> dict[str, object]:
    rows = await read_rows()
    detail = await asyncio.to_thread(news_detail.build_detail, news_id, rows)
    if detail is None:
        raise HTTPException(404, "未找到该新闻")
    return detail


# 通过会话编号恢复上下文，按检索结果更新清单并封装回答。
@app.post("/api/chat")
async def chat(req: ChatRequest) -> ChatResponse:
    cid = req.conversation_id or uuid4()
    if req.single_turn:
        return await respond(req, cid, State())
    if cid not in sessions:
        cid = uuid4()
        sessions[cid] = State()
    state = sessions[cid]
    async with state.lock:
        if sessions.get(cid) is not state:
            raise HTTPException(409, "会话已重置，请使用新编号")
        return await respond(req, cid, state)


# 在同一会话内串行读取材料并更新状态，单轮调用的临时状态随请求释放。
async def respond(req: ChatRequest, cid: UUID, state: State) -> ChatResponse:
    rows = await read_rows()
    selection = retrieval.resolve(req, state, rows)
    refs = selection.refs[:3]
    if refs:
        result = await llm.answer(req.message, refs, state.history.copy())
        if result.mode == "insufficient":
            return ChatResponse(**result.model_dump(), conversation_id=cid,
                                references=[], display_ids=state.display_ids)
        if selection.filters is not None:
            state.filters = selection.filters
        state.selected_ids = [row.id for row in refs]
        if selection.replace_list:
            state.display_ids = state.selected_ids.copy()
        state.history = (state.history + [(req.message, result.answer)])[-3:]
        if not req.single_turn:
            _save_sessions()
        return ChatResponse(**result.model_dump(), conversation_id=cid,
                            references=refs, display_ids=state.display_ids,
                            list_updated=selection.replace_list)
    return ChatResponse(conversation_id=cid, references=[], display_ids=state.display_ids,
                        answer=selection.clarification or "材料不足，请换个问题或选中新闻。",
                        mode="clarify" if selection.clarification else "insufficient")


def _sse(event: dict[str, object]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


# 流式问答接口（SSE）：逐块推送模型生成文本，并在结束时返回与 /api/chat 一致的完整校验结果。
@app.post("/api/chat/stream")
async def chat_stream(req: ChatRequest) -> StreamingResponse:
    cid = req.conversation_id or uuid4()
    if req.single_turn:
        state = State()
    else:
        if cid not in sessions:
            cid = uuid4()
            sessions[cid] = State()
        state = sessions[cid]

    async def event_generator() -> AsyncIterator[str]:
        async with state.lock:
            if not req.single_turn and sessions.get(cid) is not state:
                yield _sse({"type": "error", "detail": "会话已重置，请使用新编号"})
                return
            try:
                rows = await read_rows()
            except HTTPException as exc:
                yield _sse({"type": "error", "detail": str(exc.detail)})
                return
            selection = retrieval.resolve(req, state, rows)
            refs = selection.refs[:3]
            if not refs:
                resp = ChatResponse(
                    conversation_id=cid, references=[], display_ids=state.display_ids,
                    answer=selection.clarification or "材料不足，请换个问题或选中新闻。",
                    mode="clarify" if selection.clarification else "insufficient",
                )
                yield _sse({"type": "done", "result": resp.model_dump(mode="json")})
                return
            async for kind, payload_data in llm.stream_answer(req.message, refs, state.history.copy()):
                if kind == "delta":
                    yield _sse({"type": "delta", "content": payload_data})
                elif kind == "status":
                    yield _sse({"type": "status", "content": payload_data})
                elif kind == "reset":
                    yield _sse({"type": "reset"})
                elif kind == "done":
                    result = payload_data
                    if result.mode == "insufficient":
                        resp = ChatResponse(**result.model_dump(), conversation_id=cid,
                                            references=[], display_ids=state.display_ids)
                    else:
                        if selection.filters is not None:
                            state.filters = selection.filters
                        state.selected_ids = [row.id for row in refs]
                        if selection.replace_list:
                            state.display_ids = state.selected_ids.copy()
                        state.history = (state.history + [(req.message, result.answer)])[-3:]
                        if not req.single_turn:
                            _save_sessions()
                        resp = ChatResponse(**result.model_dump(), conversation_id=cid,
                                            references=refs, display_ids=state.display_ids,
                                            list_updated=selection.replace_list)
                    yield _sse({"type": "done", "result": resp.model_dump(mode="json")})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# 删除指定会话，发放空白会话编号。
@app.post("/api/chat/reset")
async def reset(req: ResetRequest) -> dict[str, UUID]:
    if req.conversation_id:
        sessions.pop(req.conversation_id, None)
        _save_sessions()
    cid = uuid4()
    sessions[cid] = State()
    return {"conversation_id": cid}
