"""Chat, RAG citations, and conversation schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ChatTaskMode = Literal[
    "qa",
    "summarize",
    "compare",
    "key_points",
    "definitions",
    "faqs",
    "explain",
    "evidence",
]


class SourceCitation(BaseModel):
    source_id: str
    document_id: str
    filename: str
    page_number: int | None = None
    section_heading: str | None = None
    paragraph_index: int | None = None
    source_locator: str
    snippet: str
    relevance_score: float = Field(ge=0.0, le=1.0)
    chunk_index: int | None = None


class ChatRequest(BaseModel):
    workspace_id: str
    question: str = Field(min_length=1, max_length=4000)
    conversation_id: str | None = None
    selected_document_ids: list[str] | None = None
    task_mode: ChatTaskMode = "qa"
    top_k: int | None = Field(default=None, ge=1, le=20)
    use_hybrid: bool | None = None
    use_reranker: bool | None = None


class MessageResponseItem(BaseModel):
    id: str
    conversation_id: str
    role: str
    content: str
    source_citations: list[SourceCitation] = Field(default_factory=list)
    cited_document_ids: list[str] = Field(default_factory=list)
    model_name: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    insufficient_evidence: bool = False
    is_partial: bool = False
    feedback_rating: str | None = None
    created_at: datetime


class ChatResponse(BaseModel):
    conversation_id: str
    conversation_title: str
    user_message_id: str
    assistant_message: MessageResponseItem
    citations: list[SourceCitation]
    insufficient_evidence: bool = False


class ConversationSummary(BaseModel):
    id: str
    workspace_id: str
    title: str
    selected_document_ids: list[str] | None = None
    message_count: int = 0
    last_message_at: datetime
    created_at: datetime

    model_config = {"from_attributes": True}


class ConversationDetailResponse(BaseModel):
    id: str
    workspace_id: str
    title: str
    selected_document_ids: list[str] | None = None
    last_message_at: datetime
    created_at: datetime
    messages: list[MessageResponseItem]


class ConversationUpdateRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    selected_document_ids: list[str] | None = None
    clear_messages: bool = False
