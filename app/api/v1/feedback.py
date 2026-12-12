"""Feedback endpoints for assistant responses."""

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user
from app.core.exceptions import ResourceNotFoundError
from app.db.base import new_uuid
from app.db.models import Feedback, FeedbackRating, Message, MessageRole, User
from app.db.session import get_db
from app.schemas.feedback import FeedbackCreateRequest, FeedbackResponse

router = APIRouter(prefix="/feedback", tags=["Feedback"])


@router.post("", response_model=FeedbackResponse, status_code=status.HTTP_201_CREATED)
def submit_feedback(
    payload: FeedbackCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> FeedbackResponse:
    """Record or update helpful/not-helpful feedback for an owned assistant message."""
    msg = db.scalar(
        select(Message).where(
            Message.id == payload.message_id,
            Message.owner_id == current_user.id,
            Message.role == MessageRole.ASSISTANT,
        )
    )
    if msg is None:
        raise ResourceNotFoundError("Assistant message not found.")

    existing = db.scalar(
        select(Feedback).where(
            Feedback.message_id == msg.id,
            Feedback.owner_id == current_user.id,
        )
    )
    rating_enum = FeedbackRating(payload.rating)
    if existing is not None:
        existing.rating = rating_enum
        existing.comment = payload.comment.strip() if payload.comment else None
        db.commit()
        db.refresh(existing)
        return FeedbackResponse(
            id=existing.id,
            message_id=existing.message_id,
            rating=existing.rating.value,
            comment=existing.comment,
            created_at=existing.created_at,
        )

    fb = Feedback(
        id=new_uuid(),
        message_id=msg.id,
        owner_id=current_user.id,
        rating=rating_enum,
        comment=payload.comment.strip() if payload.comment else None,
    )
    db.add(fb)
    db.commit()
    db.refresh(fb)
    return FeedbackResponse(
        id=fb.id,
        message_id=fb.message_id,
        rating=fb.rating.value,
        comment=fb.comment,
        created_at=fb.created_at,
    )
