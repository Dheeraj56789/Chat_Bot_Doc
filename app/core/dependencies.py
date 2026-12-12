"""FastAPI authentication, CSRF, and ownership authorization dependencies."""

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import (
    AuthenticationError,
    PermissionDeniedError,
    ResourceNotFoundError,
)
from app.core.security import (
    ACCESS_COOKIE_NAME,
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    decode_access_token,
    verify_csrf_tokens,
)
from app.db.models import AccountStatus, Conversation, Document, User, Workspace
from app.db.session import get_db

UNSAFE_HTTP_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _extract_access_token(request: Request) -> tuple[str | None, bool]:
    """Return (token, from_cookie). Cookie auth takes precedence for browser sessions."""
    cookie_token = request.cookies.get(ACCESS_COOKIE_NAME)
    if cookie_token:
        return cookie_token, True
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip(), False
    return None, False


def require_csrf(request: Request) -> None:
    """Enforce CSRF double-submit check for cookie-authenticated unsafe requests."""
    if request.method.upper() not in UNSAFE_HTTP_METHODS:
        return
    has_session_cookie = bool(
        request.cookies.get(ACCESS_COOKIE_NAME) or request.cookies.get("documind_refresh_token")
    )
    if not has_session_cookie:
        # Pure Bearer-header API calls without auth cookies are not CSRF-vulnerable.
        return
    cookie_csrf = request.cookies.get(CSRF_COOKIE_NAME)
    header_csrf = request.headers.get(CSRF_HEADER_NAME)
    if not verify_csrf_tokens(cookie_csrf, header_csrf):
        raise PermissionDeniedError("CSRF validation failed.")


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> User:
    """Authenticate current user from HTTP-only cookie or Bearer token and verify account status."""
    token, from_cookie = _extract_access_token(request)
    if not token:
        raise AuthenticationError("Authentication required.")
    if from_cookie:
        require_csrf(request)

    payload = decode_access_token(token)
    user_id = payload.get("sub")
    if not user_id:
        raise AuthenticationError("Invalid authentication token.")

    user = db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise AuthenticationError("User account not found.")
    if user.status != AccountStatus.ACTIVE:
        raise PermissionDeniedError("Account is disabled or inactive.")
    return user


def get_owned_workspace(
    workspace_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Workspace:
    """Fetch a workspace only if owned by the authenticated user."""
    workspace = db.scalar(
        select(Workspace).where(
            Workspace.id == workspace_id,
            Workspace.owner_id == current_user.id,
        )
    )
    if workspace is None:
        raise ResourceNotFoundError("Workspace not found.")
    return workspace


def get_owned_document(
    document_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Document:
    """Fetch a document only if owned by the authenticated user."""
    doc = db.scalar(
        select(Document).where(
            Document.id == document_id,
            Document.owner_id == current_user.id,
        )
    )
    if doc is None:
        raise ResourceNotFoundError("Document not found.")
    return doc


def get_owned_conversation(
    conversation_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Conversation:
    """Fetch a conversation only if owned by the authenticated user."""
    conv = db.scalar(
        select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.owner_id == current_user.id,
        )
    )
    if conv is None:
        raise ResourceNotFoundError("Conversation not found.")
    return conv
