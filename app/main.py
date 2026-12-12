"""FastAPI application entrypoint, security middleware, health checks, and frontend serving."""

from contextlib import asynccontextmanager
from pathlib import Path
import uuid

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import redis

from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging, request_id_ctx
from app.db.session import check_db_health
from app.services.vector_service import ChromaVectorService

FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging("INFO" if settings.app_env == "production" else "DEBUG")
    # Ensure private upload directory exists
    _ = settings.upload_path
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="DocuMind API",
        version="1.0.0",
        description="AI-Powered Multi-Document RAG Chatbot & Knowledge Intelligence Platform",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )

    @app.middleware("http")
    async def request_context_and_security_headers(request: Request, call_next) -> Response:
        req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
        request.state.request_id = req_id
        token = request_id_ctx.set(req_id)
        try:
            response = await call_next(request)
        finally:
            request_id_ctx.reset(token)

        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "font-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none';"
        )
        return response

    register_exception_handlers(app)
    app.include_router(api_router)

    @app.get("/health/live", tags=["Health"])
    def health_live() -> dict:
        return {"status": "alive", "service": "documind"}

    @app.get("/health/ready", tags=["Health"])
    def health_ready() -> JSONResponse:
        db_ok = check_db_health()
        redis_ok = False
        try:
            r = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1.0)
            redis_ok = bool(r.ping())
        except Exception:
            redis_ok = False
        chroma_ok = ChromaVectorService().heartbeat()

        all_ready = db_ok and redis_ok and chroma_ok
        payload = {
            "status": "ready" if all_ready else "degraded",
            "checks": {
                "mysql": db_ok,
                "redis": redis_ok,
                "chromadb": chroma_ok,
            },
        }
        return JSONResponse(status_code=200 if all_ready else 503, content=payload)

    if FRONTEND_DIR.exists():
        static_dir = FRONTEND_DIR / "static"
        if static_dir.exists():
            app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/", include_in_schema=False)
        @app.get("/login", include_in_schema=False)
        @app.get("/register", include_in_schema=False)
        @app.get("/app", include_in_schema=False)
        @app.get("/app/{subpath:path}", include_in_schema=False)
        @app.get("/access-denied", include_in_schema=False)
        @app.get("/error", include_in_schema=False)
        def serve_spa() -> FileResponse:
            return FileResponse(str(FRONTEND_DIR / "index.html"))

    return app


app = create_app()
