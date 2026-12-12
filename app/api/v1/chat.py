"""Multi-document RAG chat, SSE streaming, and conversation management endpoints."""

import asyncio
from collections.abc import AsyncIterator
import json
import logging
import math

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, get_owned_conversation
from app.core.exceptions import DocuMindError, ExternalServiceError, ResourceNotFoundError
from app.db.base import new_uuid, utc_now
from app.db.models import (
    Conversation,
    Document,
    Feedback,
    Message,
    MessageRole,
    User,
    Workspace,
)
from app.db.session import SessionLocal, get_db
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ConversationDetailResponse,
    ConversationSummary,
    ConversationUpdateRequest,
    MessageResponseItem,
    SourceCitation,
)
from app.schemas.common import MessageResponse, PaginatedResponse
from app.services.audit import record_audit_log
from app.services.rag_service import RagGenerationService
from app.services.retrieval_service import RetrievalService

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Chat & Conversations"])


def _derive_title(question: str) -> str:
    clean = " ".join(question.strip().split())
    return clean[:80] + ("..." if len(clean) > 80 else "") if clean else "New Conversation"


def _sse_event(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _prepare_chat_turn(
    db: Session,
    *,
    current_user: User,
    payload: ChatRequest,
) -> tuple[Workspace, Conversation, list[Message], list[str] | None]:
    workspace = db.scalar(
        select(Workspace).where(
            Workspace.id == payload.workspace_id,
            Workspace.owner_id == current_user.id,
        )
    )
    if workspace is None:
        raise ResourceNotFoundError("Workspace not found.")

    if payload.conversation_id:
        conversation = db.scalar(
            select(Conversation).where(
                Conversation.id == payload.conversation_id,
                Conversation.owner_id == current_user.id,
                Conversation.workspace_id == workspace.id,
            )
        )
        if conversation is None:
            raise ResourceNotFoundError("Conversation not found in this workspace.")
    else:
        conversation = Conversation(
            id=new_uuid(),
            workspace_id=workspace.id,
            owner_id=current_user.id,
            title=_derive_title(payload.question),
            selected_document_ids=payload.selected_document_ids,
            last_message_at=utc_now(),
        )
        db.add(conversation)
        db.flush()

    # Validate selected_document_ids belong to user & workspace (never trust arbitrary IDs)
    effective_doc_ids = payload.selected_document_ids
    if effective_doc_ids is not None:
        if len(effective_doc_ids) > 0:
            owned_ids = list(
                db.scalars(
                    select(Document.id).where(
                        Document.owner_id == current_user.id,
                        Document.workspace_id == workspace.id,
                        Document.id.in_(effective_doc_ids),
                    )
                ).all()
            )
            if not owned_ids:
                raise DocuMindError(
                    "None of the selected documents are accessible in this workspace.",
                    status_code=400,
                )
            effective_doc_ids = owned_ids
        conversation.selected_document_ids = effective_doc_ids

    history = list(
        db.scalars(
            select(Message)
            .where(
                Message.conversation_id == conversation.id,
                Message.owner_id == current_user.id,
            )
            .order_by(Message.created_at.asc())
        ).all()
    )
    return workspace, conversation, history, effective_doc_ids


@router.post("/chat", response_model=ChatResponse)
def chat_sync(
    payload: ChatRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ChatResponse:
    """Execute a synchronous grounded RAG turn and persist question, answer, and citations."""
    workspace, conversation, history, effective_doc_ids = _prepare_chat_turn(
        db, current_user=current_user, payload=payload
    )

    if conversation.title == "New Conversation":
        conversation.title = _derive_title(payload.question)

    user_msg = Message(
        id=new_uuid(),
        conversation_id=conversation.id,
        owner_id=current_user.id,
        role=MessageRole.USER,
        content=payload.question.strip(),
    )
    db.add(user_msg)
    db.flush()

    retrieval = RetrievalService().retrieve(
        db,
        owner_id=current_user.id,
        workspace=workspace,
        question=payload.question,
        selected_document_ids=effective_doc_ids,
        top_k=payload.top_k,
        use_hybrid=payload.use_hybrid,
        use_reranker=payload.use_reranker,
        task_mode=payload.task_mode,
    )

    generated = RagGenerationService().generate_answer(
        question=payload.question,
        context_blocks=retrieval.context_blocks,
        citations=retrieval.citations,
        history_messages=history,
        summary_context=conversation.summary_context,
        task_mode=payload.task_mode,
    )

    serialized_citations = [c.model_dump() for c in retrieval.citations]
    cited_doc_ids = sorted({c.document_id for c in retrieval.citations})
    assistant_msg = Message(
        id=new_uuid(),
        conversation_id=conversation.id,
        owner_id=current_user.id,
        role=MessageRole.ASSISTANT,
        content=generated.content,
        source_citations=serialized_citations,
        cited_document_ids=cited_doc_ids,
        model_name=generated.model_name,
        prompt_tokens=generated.prompt_tokens,
        completion_tokens=generated.completion_tokens,
        total_tokens=generated.total_tokens,
        insufficient_evidence=generated.insufficient_evidence,
    )
    conversation.last_message_at = utc_now()
    db.add(assistant_msg)
    record_audit_log(
        db,
        action="chat.query",
        resource_type="conversation",
        owner_id=current_user.id,
        resource_id=conversation.id,
        ip_address=request.client.host if request.client else None,
        details={
            "task_mode": payload.task_mode,
            "citations": len(retrieval.citations),
            "insufficient_evidence": generated.insufficient_evidence,
        },
    )
    db.commit()
    db.refresh(assistant_msg)

    msg_item = MessageResponseItem(
        id=assistant_msg.id,
        conversation_id=conversation.id,
        role=assistant_msg.role.value,
        content=assistant_msg.content,
        source_citations=retrieval.citations,
        cited_document_ids=cited_doc_ids,
        model_name=assistant_msg.model_name,
        prompt_tokens=assistant_msg.prompt_tokens,
        completion_tokens=assistant_msg.completion_tokens,
        total_tokens=assistant_msg.total_tokens,
        insufficient_evidence=assistant_msg.insufficient_evidence,
        is_partial=assistant_msg.is_partial,
        created_at=assistant_msg.created_at,
    )
    return ChatResponse(
        conversation_id=conversation.id,
        conversation_title=conversation.title,
        user_message_id=user_msg.id,
        assistant_message=msg_item,
        citations=retrieval.citations,
        insufficient_evidence=generated.insufficient_evidence,
    )


@router.post("/chat/stream")
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Stream grounded RAG responses over Server-Sent Events (SSE)."""
    workspace, conversation, history, effective_doc_ids = _prepare_chat_turn(
        db, current_user=current_user, payload=payload
    )

    if conversation.title == "New Conversation":
        conversation.title = _derive_title(payload.question)

    user_msg = Message(
        id=new_uuid(),
        conversation_id=conversation.id,
        owner_id=current_user.id,
        role=MessageRole.USER,
        content=payload.question.strip(),
    )
    conversation.last_message_at = utc_now()
    db.add(user_msg)
    db.commit()

    conv_id = conversation.id
    conv_title = conversation.title
    user_msg_id = user_msg.id
    owner_id = current_user.id
    summary_context = conversation.summary_context

    retrieval = RetrievalService().retrieve(
        db,
        owner_id=current_user.id,
        workspace=workspace,
        question=payload.question,
        selected_document_ids=effective_doc_ids,
        top_k=payload.top_k,
        use_hybrid=payload.use_hybrid,
        use_reranker=payload.use_reranker,
        task_mode=payload.task_mode,
    )
    serialized_citations = [c.model_dump() for c in retrieval.citations]
    cited_doc_ids = sorted({c.document_id for c in retrieval.citations})
    rag_service = RagGenerationService()

    async def event_generator() -> AsyncIterator[str]:
        accumulated: list[str] = []
        model_name: str | None = None
        prompt_tokens = completion_tokens = total_tokens = None
        insufficient = retrieval.insufficient_evidence
        is_partial = False

        yield _sse_event(
            "metadata",
            {
                "conversation_id": conv_id,
                "conversation_title": conv_title,
                "user_message_id": user_msg_id,
                "citations": serialized_citations,
                "insufficient_evidence": insufficient,
            },
        )

        try:
            async for item in rag_service.stream_answer(
                question=payload.question,
                context_blocks=retrieval.context_blocks,
                citations=retrieval.citations,
                history_messages=history,
                summary_context=summary_context,
                task_mode=payload.task_mode,
            ):
                if await request.is_disconnected():
                    is_partial = True
                    break
                ev = item["event"]
                data = item["data"]
                if ev == "token":
                    text_piece = data.get("text", "")
                    if text_piece:
                        accumulated.append(text_piece)
                        yield _sse_event("token", {"text": text_piece})
                elif ev == "complete":
                    model_name = data.get("model_name")
                    prompt_tokens = data.get("prompt_tokens")
                    completion_tokens = data.get("completion_tokens")
                    total_tokens = data.get("total_tokens")
                    insufficient = bool(data.get("insufficient_evidence", insufficient))
        except asyncio.CancelledError:
            is_partial = True
        except ExternalServiceError as exc:
            is_partial = True
            yield _sse_event("error", {"message": exc.message})
        except Exception:
            is_partial = True
            yield _sse_event("error", {"message": "Streaming interrupted unexpectedly."})

        final_text = "".join(accumulated).strip()
        if final_text or not is_partial:
            with SessionLocal() as save_db:
                assistant_msg = Message(
                    id=new_uuid(),
                    conversation_id=conv_id,
                    owner_id=owner_id,
                    role=MessageRole.ASSISTANT,
                    content=final_text or "(Generation stopped before output was received.)",
                    source_citations=serialized_citations,
                    cited_document_ids=cited_doc_ids,
                    model_name=model_name,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    insufficient_evidence=insufficient,
                    is_partial=is_partial,
                )
                conv_row = save_db.scalar(select(Conversation).where(Conversation.id == conv_id))
                if conv_row is not None:
                    conv_row.last_message_at = utc_now()
                save_db.add(assistant_msg)
                save_db.commit()
                assistant_id = assistant_msg.id
        else:
            assistant_id = None

        if not is_partial:
            yield _sse_event(
                "done",
                {
                    "conversation_id": conv_id,
                    "assistant_message_id": assistant_id,
                    "citations": serialized_citations,
                    "insufficient_evidence": insufficient,
                    "model_name": model_name,
                    "usage": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": total_tokens,
                    },
                },
            )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/conversations", response_model=PaginatedResponse[ConversationSummary])
def list_conversations(
    workspace_id: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[ConversationSummary]:
    """List or search conversations belonging to the authenticated user."""
    conditions = [Conversation.owner_id == current_user.id]
    if workspace_id:
        conditions.append(Conversation.workspace_id == workspace_id)
    if q:
        conditions.append(Conversation.title.ilike(f"%{q.strip()}%"))

    total = db.scalar(select(func.count(Conversation.id)).where(*conditions)) or 0
    rows = db.scalars(
        select(Conversation)
        .where(*conditions)
        .order_by(Conversation.last_message_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()

    items: list[ConversationSummary] = []
    for conv in rows:
        msg_count = db.scalar(
            select(func.count(Message.id)).where(Message.conversation_id == conv.id)
        ) or 0
        items.append(
            ConversationSummary(
                id=conv.id,
                workspace_id=conv.workspace_id,
                title=conv.title,
                selected_document_ids=conv.selected_document_ids,
                message_count=msg_count,
                last_message_at=conv.last_message_at,
                created_at=conv.created_at,
            )
        )

    return PaginatedResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=math.ceil(total / page_size) if total else 0,
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailResponse)
def get_conversation(
    conversation: Conversation = Depends(get_owned_conversation),
    db: Session = Depends(get_db),
) -> ConversationDetailResponse:
    """Fetch full message history and citations for an owned conversation."""
    messages = db.scalars(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.created_at.asc())
    ).all()

    msg_ids = [m.id for m in messages]
    feedback_map: dict[str, str] = {}
    if msg_ids:
        fb_rows = db.scalars(
            select(Feedback).where(
                Feedback.owner_id == conversation.owner_id,
                Feedback.message_id.in_(msg_ids),
            )
        ).all()
        feedback_map = {fb.message_id: fb.rating.value for fb in fb_rows}

    items = [
        MessageResponseItem(
            id=m.id,
            conversation_id=m.conversation_id,
            role=m.role.value,
            content=m.content,
            source_citations=[SourceCitation(**c) for c in (m.source_citations or [])],
            cited_document_ids=m.cited_document_ids or [],
            model_name=m.model_name,
            prompt_tokens=m.prompt_tokens,
            completion_tokens=m.completion_tokens,
            total_tokens=m.total_tokens,
            insufficient_evidence=m.insufficient_evidence,
            is_partial=m.is_partial,
            feedback_rating=feedback_map.get(m.id),
            created_at=m.created_at,
        )
        for m in messages
    ]
    return ConversationDetailResponse(
        id=conversation.id,
        workspace_id=conversation.workspace_id,
        title=conversation.title,
        selected_document_ids=conversation.selected_document_ids,
        last_message_at=conversation.last_message_at,
        created_at=conversation.created_at,
        messages=items,
    )


@router.get("/conversations/{conversation_id}/export")
def export_conversation(
    format: str = Query(default="markdown", pattern="^(markdown|json)$"),
    conversation: Conversation = Depends(get_owned_conversation),
    db: Session = Depends(get_db),
) -> Response:
    """Export an owned conversation in Markdown or JSON format."""
    detail = get_conversation(conversation=conversation, db=db)
    if format == "json":
        return Response(
            content=detail.model_dump_json(indent=2),
            media_type="application/json",
            headers={
                "Content-Disposition": f'attachment; filename="conversation-{conversation.id[:8]}.json"'
            },
        )

    lines = [f"# {detail.title}", ""]
    for msg in detail.messages:
        speaker = "User" if msg.role == "user" else "DocuMind"
        lines.append(f"## {speaker} ({msg.created_at.isoformat()})")
        lines.append("")
        lines.append(msg.content)
        if msg.source_citations:
            lines.append("")
            lines.append("**Sources:**")
            for cit in msg.source_citations:
                lines.append(f"- [{cit.source_id}] {cit.filename} — {cit.source_locator}")
        lines.append("")

    return PlainTextResponse(
        content="\n".join(lines),
        media_type="text/markdown",
        headers={
            "Content-Disposition": f'attachment; filename="conversation-{conversation.id[:8]}.md"'
        },
    )


@router.patch("/conversations/{conversation_id}", response_model=ConversationSummary)
def update_conversation(
    payload: ConversationUpdateRequest,
    conversation: Conversation = Depends(get_owned_conversation),
    db: Session = Depends(get_db),
) -> ConversationSummary:
    """Rename conversation, update selected document filter, or clear conversation messages."""
    if payload.title is not None:
        conversation.title = payload.title.strip()
    if payload.selected_document_ids is not None:
        if len(payload.selected_document_ids) > 0:
            owned_ids = list(
                db.scalars(
                    select(Document.id).where(
                        Document.owner_id == conversation.owner_id,
                        Document.workspace_id == conversation.workspace_id,
                        Document.id.in_(payload.selected_document_ids),
                    )
                ).all()
            )
            conversation.selected_document_ids = owned_ids
        else:
            conversation.selected_document_ids = []
    if payload.clear_messages:
        db.execute(delete(Message).where(Message.conversation_id == conversation.id))
        conversation.summary_context = None
        conversation.last_message_at = utc_now()

    db.commit()
    db.refresh(conversation)
    msg_count = db.scalar(
        select(func.count(Message.id)).where(Message.conversation_id == conversation.id)
    ) or 0
    return ConversationSummary(
        id=conversation.id,
        workspace_id=conversation.workspace_id,
        title=conversation.title,
        selected_document_ids=conversation.selected_document_ids,
        message_count=msg_count,
        last_message_at=conversation.last_message_at,
        created_at=conversation.created_at,
    )


@router.delete("/conversations/{conversation_id}", response_model=MessageResponse)
def delete_conversation(
    request: Request,
    conversation: Conversation = Depends(get_owned_conversation),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Delete an owned conversation and all of its messages."""
    conv_id = conversation.id
    owner_id = conversation.owner_id
    db.delete(conversation)
    record_audit_log(
        db,
        action="conversation.deleted",
        resource_type="conversation",
        owner_id=owner_id,
        resource_id=conv_id,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    return MessageResponse(message="Conversation deleted successfully.")
