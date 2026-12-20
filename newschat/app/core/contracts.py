# 定义四个接口共用的数据结构，新闻 ID 与列表序号分开保存。
from asyncio import Lock
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


# 由数据服务提供，未取得发布时间时保留空值。
class News(BaseModel):
    id: int
    title: str
    source: str
    url: str
    summary: str
    published_at: str | None = None
    content: str | None = None
    collected_at: str | None = None
    heat: float = Field(default=1.0, ge=0, description="同事件来源权重累加、跨源共振与时效综合热度，不代表平台阅读量")
    related_count: int = Field(default=1, ge=1, description="同事件关联报道数（含本条，按 URL 去重）")


# 由 C 汇总各来源，失败原因只填脱敏短语。
class SourceResult(BaseModel):
    source: str
    ok: bool
    added: int = Field(default=0, ge=0)
    duplicates: int = Field(default=0, ge=0)
    reason: str | None = None


# 采集统计只描述本次操作，不改变已有新闻。
class Collection(BaseModel):
    mode: str
    added: int = Field(ge=0)
    duplicates: int = Field(ge=0)
    sources: list[SourceResult]
    last_success: str | None = None
    data_mode: str | None = None
    status: str | None = None
    reason: str | None = None


# 聊天请求可指定文章，缺省时由检索服务判断。
class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: UUID | None = None
    single_turn: bool = False
    selected_ids: list[int] = Field(default_factory=list, max_length=3)


# 仅清空请求中指定的会话。
class ResetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    conversation_id: UUID | None = None


# E 可返回完整筛选快照，空对象表示清空条件。
@dataclass(frozen=True)
class Filters:
    topic: str = ""
    source: str = ""
    date: str = ""


# 保存当前清单、选文和最近三轮问答。
@dataclass
class State:
    display_ids: list[int] = field(default_factory=list)
    selected_ids: list[int] = field(default_factory=list)
    filters: Filters = field(default_factory=Filters)
    lock: Lock = field(default_factory=Lock, repr=False, compare=False)
    history: list[tuple[str, str]] = field(default_factory=list)


# 检索服务返回材料或提示，仅新清单更新展示顺序。
@dataclass
class Selection:
    refs: list[News] = field(default_factory=list)
    clarification: str = ""
    replace_list: bool = False
    filters: Filters | None = None


# 回答服务返回正文和运行模式。
class Answer(BaseModel):
    answer: str
    fallback_reason: str | None = None
    mode: Literal["local", "model", "clarify", "insufficient"]


# 返回有序清单与本轮引用，两者可不同。
class ChatResponse(Answer):
    conversation_id: UUID
    references: list[News]
    display_ids: list[int]
    list_updated: bool = False
