"""Security utilities: Argon2 password hashing, JWT, refresh tokens, CSRF, and rate limiting."""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
import threading
import time
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
import jwt
from jwt import InvalidTokenError

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError, RateLimitError

ACCESS_COOKIE_NAME = "documind_access_token"
REFRESH_COOKIE_NAME = "documind_refresh_token"
CSRF_COOKIE_NAME = "documind_csrf_token"
CSRF_HEADER_NAME = "X-CSRF-Token"

_password_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    return _password_hasher.hash(password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    try:
        return _password_hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Check whether password hash parameters should be upgraded."""
    return _password_hasher.check_needs_rehash(password_hash)


def hash_token(token: str) -> str:
    """Deterministic SHA-256 hex digest for storing opaque refresh tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_opaque_token(nbytes: int = 48) -> str:
    """Generate a cryptographically random URL-safe token."""
    return secrets.token_urlsafe(nbytes)


def generate_csrf_token() -> str:
    """Generate a CSRF double-submit token."""
    return secrets.token_urlsafe(32)


def verify_csrf_tokens(cookie_token: str | None, header_token: str | None) -> bool:
    """Constant-time validation of CSRF double-submit tokens."""
    if not cookie_token or not header_token:
        return False
    return hmac.compare_digest(cookie_token, header_token)


def create_access_token(
    subject: str,
    email: str,
    role: str = "user",
    expires_minutes: int | None = None,
) -> str:
    """Create a signed JWT access token."""
    settings = get_settings()
    ttl = expires_minutes or settings.jwt_access_token_expire_minutes
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": subject,
        "email": email,
        "role": role,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
        "jti": secrets.token_hex(12),
    }
    return jwt.encode(payload, settings.app_secret_key, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    """Decode and validate a signed JWT access token."""
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.app_secret_key,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "exp", "iat", "type"]},
        )
    except InvalidTokenError as exc:
        raise AuthenticationError("Invalid or expired access token.") from exc

    if payload.get("type") != "access":
        raise AuthenticationError("Invalid token type.")
    return payload


class RateLimiter:
    """Sliding-window rate limiter using Redis with safe in-memory fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._memory_buckets: dict[str, list[float]] = defaultdict(list)
        self._redis_retry_after: float = 0.0

    def _get_redis(self):
        now = time.monotonic()
        if now < self._redis_retry_after:
            return None
        settings = get_settings()
        try:
            import redis

            client = redis.Redis.from_url(
                settings.redis_url,
                socket_connect_timeout=0.3,
                socket_timeout=0.3,
                decode_responses=True,
            )
            client.ping()
            return client
        except Exception:
            self._redis_retry_after = now + 15.0
            return None

    def check_rate_limit(self, key: str, max_attempts: int, window_seconds: int) -> None:
        """Raise RateLimitError if key exceeds max_attempts within window_seconds."""
        redis_client = self._get_redis()
        if redis_client is not None:
            try:
                redis_key = f"documind:ratelimit:{key}"
                current = redis_client.incr(redis_key)
                if current == 1:
                    redis_client.expire(redis_key, window_seconds)
                if current > max_attempts:
                    raise RateLimitError(
                        "Too many attempts. Please wait before trying again."
                    )
                return
            except RateLimitError:
                raise
            except Exception:
                pass

        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            entries = [ts for ts in self._memory_buckets[key] if ts > cutoff]
            if len(entries) >= max_attempts:
                self._memory_buckets[key] = entries
                raise RateLimitError("Too many attempts. Please wait before trying again.")
            entries.append(now)
            self._memory_buckets[key] = entries

    def reset(self, key: str) -> None:
        """Clear rate-limit counter on successful authentication."""
        redis_client = self._get_redis()
        if redis_client is not None:
            try:
                redis_client.delete(f"documind:ratelimit:{key}")
            except Exception:
                pass
        with self._lock:
            self._memory_buckets.pop(key, None)


login_rate_limiter = RateLimiter()
