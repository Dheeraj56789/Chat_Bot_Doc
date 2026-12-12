"""Safe, consistent application exceptions and HTTP error payloads."""

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class DocuMindError(Exception):
    """Base domain exception with HTTP status and safe public detail."""

    def __init__(
        self,
        message: str,
        status_code: int = status.HTTP_400_BAD_REQUEST,
        code: str = "bad_request",
    ) -> None:
        self.message = message
        self.status_code = status_code
        self.code = code
        super().__init__(message)


class AuthenticationError(DocuMindError):
    def __init__(self, message: str = "Invalid authentication credentials.") -> None:
        super().__init__(message, status.HTTP_401_UNAUTHORIZED, "unauthorized")


class PermissionDeniedError(DocuMindError):
    def __init__(self, message: str = "You do not have permission to access this resource.") -> None:
        super().__init__(message, status.HTTP_403_FORBIDDEN, "forbidden")


class ResourceNotFoundError(DocuMindError):
    def __init__(self, message: str = "Requested resource was not found.") -> None:
        super().__init__(message, status.HTTP_404_NOT_FOUND, "not_found")


class ConflictError(DocuMindError):
    def __init__(self, message: str = "Resource conflict.") -> None:
        super().__init__(message, status.HTTP_409_CONFLICT, "conflict")


class RateLimitError(DocuMindError):
    def __init__(self, message: str = "Too many requests. Please try again later.") -> None:
        super().__init__(message, status.HTTP_429_TOO_MANY_REQUESTS, "rate_limited")


class ExternalServiceError(DocuMindError):
    def __init__(self, message: str = "An external service is temporarily unavailable.") -> None:
        super().__init__(message, status.HTTP_503_SERVICE_UNAVAILABLE, "service_unavailable")


def _error_payload(request: Request, code: str, message: str, details: object = None) -> dict:
    payload: dict[str, object] = {
        "error": {
            "code": code,
            "message": message,
            "request_id": getattr(request.state, "request_id", None),
        }
    }
    if details is not None:
        payload["error"]["details"] = details
    return payload


def register_exception_handlers(app: FastAPI) -> None:
    """Register safe global exception handlers that never leak stack traces or secrets."""

    @app.exception_handler(DocuMindError)
    async def documind_error_handler(request: Request, exc: DocuMindError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(request, exc.code, exc.message),
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_payload(request, "http_error", str(exc.detail)),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        sanitized = [
            {
                "loc": err.get("loc"),
                "msg": err.get("msg"),
                "type": err.get("type"),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content=_error_payload(request, "validation_error", "Invalid request payload.", sanitized),
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=_error_payload(
                request,
                "internal_error",
                "An unexpected internal error occurred.",
            ),
        )
