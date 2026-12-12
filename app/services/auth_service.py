"""Authentication, user management, and refresh token rotation service."""

from datetime import datetime, timedelta, timezone
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.exceptions import (
    AuthenticationError,
    ConflictError,
    PermissionDeniedError,
)
from app.core.security import (
    create_access_token,
    generate_csrf_token,
    generate_opaque_token,
    hash_password,
    hash_token,
    login_rate_limiter,
    needs_rehash,
    verify_password,
)
from app.db.base import new_uuid, utc_now
from app.db.models import AccountStatus, RefreshToken, User, Workspace
from app.services.audit import record_audit_log


def make_collection_name(workspace_id: str) -> str:
    """Build a Chroma-compliant collection name (3-63 chars, alphanumeric/underscore/hyphen)."""
    settings = get_settings()
    short_id = workspace_id.replace("-", "")
    prefix = settings.chroma_collection_prefix[:20].strip("_-") or "documind_ws"
    return f"{prefix}_{short_id}"[:63]


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def register_user(
    db: Session,
    *,
    email: str,
    full_name: str,
    password: str,
    ip_address: str | None = None,
) -> User:
    """Register a new user and provision a default workspace."""
    normalized_email = email.strip().lower()
    existing = db.scalar(select(User).where(User.email == normalized_email))
    if existing is not None:
        raise ConflictError("An account with this email already exists.")

    user = User(
        id=new_uuid(),
        email=normalized_email,
        full_name=full_name.strip(),
        password_hash=hash_password(password),
        status=AccountStatus.ACTIVE,
        role="user",
    )
    db.add(user)
    db.flush()

    ws_id = new_uuid()
    default_ws = Workspace(
        id=ws_id,
        owner_id=user.id,
        name="Personal Knowledge Base",
        description="Default workspace created on registration.",
        chroma_collection_name=make_collection_name(ws_id),
    )
    db.add(default_ws)
    record_audit_log(
        db,
        action="user.register",
        resource_type="user",
        owner_id=user.id,
        resource_id=user.id,
        ip_address=ip_address,
        details={"email": normalized_email},
    )
    db.commit()
    db.refresh(user)
    return user


def issue_auth_session(
    db: Session,
    *,
    user: User,
    user_agent: str | None = None,
    ip_address: str | None = None,
    family_id: str | None = None,
) -> tuple[str, str, str, RefreshToken]:
    """Create access token, refresh token, CSRF token, and persist hashed refresh token."""
    settings = get_settings()
    access_token = create_access_token(subject=user.id, email=user.email, role=user.role)
    raw_refresh = generate_opaque_token(48)
    csrf_token = generate_csrf_token()
    now = utc_now()
    refresh_row = RefreshToken(
        id=new_uuid(),
        user_id=user.id,
        token_hash=hash_token(raw_refresh),
        family_id=family_id or str(uuid.uuid4()),
        expires_at=now + timedelta(days=settings.jwt_refresh_token_expire_days),
        user_agent=(user_agent or "")[:255] or None,
        ip_address=(ip_address or "")[:64] or None,
    )
    db.add(refresh_row)
    return access_token, raw_refresh, csrf_token, refresh_row


def authenticate_user(
    db: Session,
    *,
    email: str,
    password: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[User, str, str, str]:
    """Validate credentials with login rate limiting and issue session tokens."""
    settings = get_settings()
    normalized_email = email.strip().lower()
    rate_key = f"login:{ip_address or 'unknown'}:{normalized_email}"
    login_rate_limiter.check_rate_limit(
        rate_key,
        max_attempts=settings.login_rate_limit_max_attempts,
        window_seconds=settings.login_rate_limit_window_seconds,
    )

    user = db.scalar(select(User).where(User.email == normalized_email))
    if user is None or not verify_password(password, user.password_hash):
        record_audit_log(
            db,
            action="user.login_failed",
            resource_type="user",
            owner_id=user.id if user else None,
            resource_id=user.id if user else None,
            ip_address=ip_address,
            details={"email": normalized_email},
        )
        db.commit()
        raise AuthenticationError("Invalid email or password.")

    if user.status != AccountStatus.ACTIVE:
        raise PermissionDeniedError("Account is disabled or pending activation.")

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)

    user.last_login_at = utc_now()
    login_rate_limiter.reset(rate_key)
    access_token, raw_refresh, csrf_token, _ = issue_auth_session(
        db,
        user=user,
        user_agent=user_agent,
        ip_address=ip_address,
    )
    record_audit_log(
        db,
        action="user.login",
        resource_type="user",
        owner_id=user.id,
        resource_id=user.id,
        ip_address=ip_address,
    )
    db.commit()
    db.refresh(user)
    return user, access_token, raw_refresh, csrf_token


def rotate_refresh_token(
    db: Session,
    *,
    raw_refresh_token: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[User, str, str, str]:
    """Rotate refresh token; revoke token family on reuse detection."""
    token_digest = hash_token(raw_refresh_token)
    existing = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_digest))
    if existing is None:
        raise AuthenticationError("Invalid refresh token.")

    now = utc_now()
    if existing.revoked_at is not None:
        # Refresh token reuse detected -> revoke entire token family.
        db.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == existing.family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        record_audit_log(
            db,
            action="auth.refresh_reuse_detected",
            resource_type="refresh_token",
            owner_id=existing.user_id,
            resource_id=existing.id,
            ip_address=ip_address,
        )
        db.commit()
        raise AuthenticationError("Refresh token has already been used or revoked.")

    if _ensure_utc(existing.expires_at) <= now:
        existing.revoked_at = now
        db.commit()
        raise AuthenticationError("Refresh token expired.")

    user = db.scalar(select(User).where(User.id == existing.user_id))
    if user is None or user.status != AccountStatus.ACTIVE:
        raise AuthenticationError("User account is inactive.")

    access_token, new_raw_refresh, csrf_token, new_row = issue_auth_session(
        db,
        user=user,
        user_agent=user_agent,
        ip_address=ip_address,
        family_id=existing.family_id,
    )
    db.flush()
    existing.revoked_at = now
    existing.replaced_by_id = new_row.id
    record_audit_log(
        db,
        action="auth.refresh",
        resource_type="refresh_token",
        owner_id=user.id,
        resource_id=new_row.id,
        ip_address=ip_address,
    )
    db.commit()
    return user, access_token, new_raw_refresh, csrf_token


def revoke_refresh_token(
    db: Session,
    *,
    raw_refresh_token: str | None,
    user_id: str | None = None,
    ip_address: str | None = None,
) -> None:
    """Revoke refresh token on logout."""
    if raw_refresh_token:
        token_digest = hash_token(raw_refresh_token)
        token_row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_digest))
        if token_row and token_row.revoked_at is None:
            token_row.revoked_at = utc_now()
    if user_id:
        record_audit_log(
            db,
            action="user.logout",
            resource_type="user",
            owner_id=user_id,
            resource_id=user_id,
            ip_address=ip_address,
        )
    db.commit()


def change_user_password(
    db: Session,
    *,
    user: User,
    current_password: str,
    new_password: str,
    ip_address: str | None = None,
) -> None:
    """Verify current password, update Argon2 hash, and revoke active refresh tokens."""
    if not verify_password(current_password, user.password_hash):
        raise AuthenticationError("Current password is incorrect.")
    if current_password == new_password:
        raise ConflictError("New password must be different from the current password.")

    user.password_hash = hash_password(new_password)
    now = utc_now()
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    record_audit_log(
        db,
        action="user.password_changed",
        resource_type="user",
        owner_id=user.id,
        resource_id=user.id,
        ip_address=ip_address,
    )
    db.commit()
