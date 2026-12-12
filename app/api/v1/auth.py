"""Authentication, session cookies, CSRF, and profile endpoints."""

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.dependencies import get_current_user, require_csrf
from app.core.exceptions import AuthenticationError
from app.core.security import (
    ACCESS_COOKIE_NAME,
    CSRF_COOKIE_NAME,
    REFRESH_COOKIE_NAME,
)
from app.db.models import User
from app.db.session import get_db
from app.schemas.auth import (
    AuthSessionResponse,
    LoginRequest,
    PasswordChangeRequest,
    ProfileUpdateRequest,
    RegisterRequest,
    UserResponse,
)
from app.schemas.common import MessageResponse
from app.services.audit import record_audit_log
from app.services.auth_service import (
    authenticate_user,
    change_user_password,
    register_user,
    revoke_refresh_token,
    rotate_refresh_token,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])


def _set_auth_cookies(
    response: Response,
    *,
    access_token: str,
    refresh_token: str,
    csrf_token: str,
) -> None:
    settings = get_settings()
    response.set_cookie(
        key=ACCESS_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=settings.jwt_access_token_expire_minutes * 60,
        path="/",
    )
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=settings.jwt_refresh_token_expire_days * 86400,
        path="/api/v1/auth",
    )
    # Readable by same-origin JS to send in X-CSRF-Token header (double-submit pattern)
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        max_age=settings.jwt_refresh_token_expire_days * 86400,
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE_NAME, path="/")
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/api/v1/auth")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> UserResponse:
    """Register a new user account and provision a default workspace."""
    ip = request.client.host if request.client else None
    user = register_user(
        db,
        email=payload.email,
        full_name=payload.full_name,
        password=payload.password,
        ip_address=ip,
    )
    return UserResponse.model_validate(user)


@router.post("/login", response_model=AuthSessionResponse)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> AuthSessionResponse:
    """Authenticate user, set HTTP-only JWT/refresh cookies, and issue CSRF token."""
    settings = get_settings()
    ip = request.client.host if request.client else None
    ua = request.headers.get("User-Agent")
    user, access_token, raw_refresh, csrf_token = authenticate_user(
        db,
        email=payload.email,
        password=payload.password,
        ip_address=ip,
        user_agent=ua,
    )
    _set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=raw_refresh,
        csrf_token=csrf_token,
    )
    return AuthSessionResponse(
        user=UserResponse.model_validate(user),
        csrf_token=csrf_token,
        expires_in_minutes=settings.jwt_access_token_expire_minutes,
    )


@router.post("/refresh", response_model=AuthSessionResponse)
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> AuthSessionResponse:
    """Rotate refresh token and issue fresh HTTP-only cookies."""
    require_csrf(request)
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    if not raw_refresh:
        raise AuthenticationError("Refresh cookie is missing.")

    settings = get_settings()
    ip = request.client.host if request.client else None
    ua = request.headers.get("User-Agent")
    user, access_token, new_refresh, csrf_token = rotate_refresh_token(
        db,
        raw_refresh_token=raw_refresh,
        ip_address=ip,
        user_agent=ua,
    )
    _set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=new_refresh,
        csrf_token=csrf_token,
    )
    return AuthSessionResponse(
        user=UserResponse.model_validate(user),
        csrf_token=csrf_token,
        expires_in_minutes=settings.jwt_access_token_expire_minutes,
    )


@router.post("/logout", response_model=MessageResponse)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Revoke refresh session and clear authentication cookies."""
    require_csrf(request)
    raw_refresh = request.cookies.get(REFRESH_COOKIE_NAME)
    ip = request.client.host if request.client else None
    revoke_refresh_token(db, raw_refresh_token=raw_refresh, ip_address=ip)
    _clear_auth_cookies(response)
    return MessageResponse(message="Logged out successfully.")


@router.get("/me", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)) -> UserResponse:
    """Return authenticated user's profile."""
    return UserResponse.model_validate(current_user)


@router.patch("/me", response_model=UserResponse)
def update_me(
    payload: ProfileUpdateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> UserResponse:
    """Update authenticated user's profile name."""
    current_user.full_name = payload.full_name.strip()
    record_audit_log(
        db,
        action="user.profile_updated",
        resource_type="user",
        owner_id=current_user.id,
        resource_id=current_user.id,
        ip_address=request.client.host if request.client else None,
    )
    db.commit()
    db.refresh(current_user)
    return UserResponse.model_validate(current_user)


@router.post("/change-password", response_model=MessageResponse)
def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    response: Response,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageResponse:
    """Change user password and invalidate prior refresh sessions."""
    ip = request.client.host if request.client else None
    change_user_password(
        db,
        user=current_user,
        current_password=payload.current_password,
        new_password=payload.new_password,
        ip_address=ip,
    )
    _clear_auth_cookies(response)
    return MessageResponse(message="Password updated. Please log in again.")
