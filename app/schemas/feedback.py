"""Feedback and analytics schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class FeedbackCreateRequest(BaseModel):
    message_id: str
    rating: Literal["helpful", "not_helpful"]
    comment: str | None = Field(default=None, max_length=1000)


class FeedbackResponse(BaseModel):
    id: str
    message_id: str
    rating: str
    comment: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}
