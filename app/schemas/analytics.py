"""Analytics dashboard schemas."""

from datetime import datetime

from pydantic import BaseModel


class MostUsedDocumentItem(BaseModel):
    document_id: str
    filename: str
    workspace_id: str
    citation_count: int


class RecentActivityItem(BaseModel):
    id: str
    action: str
    resource_type: str
    resource_id: str | None = None
    created_at: datetime
    details: dict | None = None


class ProcessingHistoryItem(BaseModel):
    job_id: str
    document_id: str
    filename: str
    status: str
    job_type: str
    attempts: int
    error_message: str | None = None
    created_at: datetime
    completed_at: datetime | None = None


class WorkspaceStatItem(BaseModel):
    workspace_id: str
    name: str
    document_count: int
    ready_documents: int
    chunk_count: int
    conversation_count: int


class AnalyticsDashboardResponse(BaseModel):
    total_documents: int
    ready_documents: int
    processing_documents: int
    failed_documents: int
    total_chunks: int
    total_conversations: int
    total_questions: int
    most_used_documents: list[MostUsedDocumentItem]
    recent_activity: list[RecentActivityItem]
    processing_history: list[ProcessingHistoryItem]
    workspace_stats: list[WorkspaceStatItem]
