"""Workspace CRUD endpoints with strict user ownership isolation."""

import math

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.dependencies import get_current_user, get_owned_workspace
from app.core.exceptions import ConflictError
from app.db.base import new_uuid
from app.db.models import Conversation, Document, DocumentStatus, User, Workspace
from app.db.session import get_db
from app.schemas.common import MessageResponse, PaginatedResponse
from app.schemas.workspace import (
    WorkspaceCreateRequest,
    WorkspaceResponse,
    WorkspaceUpdateRequest,
)
from app.services.audit import record_audit_log
from app.services.auth_service import make_collection_name
from app.services.storage_service import delete_stored_file
from app.services.vector_service import ChromaVectorService

router = APIRouter(prefix="/workspaces", tags=["Workspaces"])


def _to_workspace_response(db: Session, ws: Workspace) -> WorkspaceResponse:
    doc_count = db.scalar(
        select(func.count(Document.id)).where(Document.workspace_id == ws.id)
    ) or 0
    ready_count = db.scalar(
        select(func.count(Document.id)).where(
            Document.workspace_id == ws.id,
            Document.status == DocumentStatus.READY,
        )
    ) or 0
    conv_count = db.scalar(
        select(func.count(Conversation.id)).where(Conversation.workspace_id == ws.id)
    ) or 0
    return WorkspaceResponse(
        id=ws.id,
        name=ws.name,
        description=ws.description,
        embedding_model=ws.embedding_model,
        embedding_dimensions=ws.embedding_dimensions,
        document_count=doc_count,
        ready_document_count=ready_count,
        conversation_count=conv_count,
        created_at=ws.created_at,
        updated_at=ws.updated_at,
    )


@router.post("", response_model=WorkspaceResponse, status_code=status.HTTP_201_CREATED)
def create_workspace(
    payload: WorkspaceCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceResponse:
    """Create a new isolated knowledge workspace for the authenticated user."""
    name = payload.name.strip()
    existing = db.scalar(
        select(Workspace).where(
            Workspace.owner_id == current_user.id,
            Workspace.name == name,
        )
    )
    if existing is not None:
        raise ConflictError("A workspace with this name already exists.")

    ws_id = new_uuid()
    ws = Workspace(
        id=ws_id,
        owner_id=current_user.id,
        name=name,
        description=payload.description.strip() if payload.description else None,
        chroma_collection_name=make_collection_name(ws_id),
    )
    db.add(ws)
    record_audit_log(
        db,
        action="workspace.created",
        resource_type="workspace",
        owner_id=current_user.id,
        resource_id=ws.id,
        ip_address=request.client.host if request.client else None,
        details={"name": name},
    )
    db.commit()
    db.refresh(ws)
    return _to_workspace_response(db, ws)


@router.get("", response_model=PaginatedResponse[WorkspaceResponse])
def list_workspaces(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PaginatedResponse[WorkspaceResponse]:
    """List workspaces belonging to the authenticated user."""
    total = db.scalar(
        select(func.count(Workspace.id)).where(Workspace.owner_id == current_user.id)
    ) or 0
    rows = db.scalars(
        select(Workspace)
        .where(Workspace.owner_id == current_user.id)
        .order_by(Workspace.created_at.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = [_to_workspace_response(db, ws) for ws in rows]
    return PaginatedResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=math.ceil(total / page_size) if total else 0,
    )


@router.get("/{workspace_id}", response_model=WorkspaceResponse)
def get_workspace(
    workspace: Workspace = Depends(get_owned_workspace),
    db: Session = Depends(get_db),
) -> WorkspaceResponse:
    """Get details of an owned workspace."""
    return _to_workspace_response(db, workspace)


@router.put("/{workspace_id}", response_model=WorkspaceResponse)
def update_workspace(
    payload: WorkspaceUpdateRequest,
    request: Request,
    workspace: Workspace = Depends(get_owned_workspace),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> WorkspaceResponse:
    """Update workspace name or description."""
    new_name = payload.name.strip()
    conflict = db.scalar(
        select(Workspace).where(
            Workspace.owner_id == current_user.id,
            Workspace.name == new_name,
            Workspace.id != workspace.id,
        )
    )
    if conflict is not None:
        raise ConflictError("Another workspace already uses this name.")

    workspace.name = new_name
    workspace.description = payload.description.strip() if payload.description else None
    record_audit_log(
        db,
        action="workspace.updated",
        resource_type="workspace",
        owner_id=current_user.id,
        resource_id=workspace.id,
        ip_address=request.client.host if request.client else None,
        details={"name": new_name},
    )
    db.commit()
    db.refresh(workspace)
    return _to_workspace_response(db, workspace)


@router.delete("/{workspace_id}", response_model=MessageResponse)
def delete_workspace(
    request: Request,
    workspace: Workspace = Depends(get_owned_workspace),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Delete an owned workspace, its stored document files, and its Chroma collection."""
    docs = db.scalars(select(Document).where(Document.workspace_id == workspace.id)).all()
    stored_files = [d.stored_filename for d in docs]
    collection_name = workspace.chroma_collection_name
    ws_id = workspace.id

    db.delete(workspace)
    record_audit_log(
        db,
        action="workspace.deleted",
        resource_type="workspace",
        owner_id=current_user.id,
        resource_id=ws_id,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()

    for sf in stored_files:
        delete_stored_file(sf)
    ChromaVectorService().delete_collection(collection_name)

    return MessageResponse(message="Workspace deleted successfully.")
