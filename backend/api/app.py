"""FastAPI application factory for LendFlow AI."""
import uuid
from datetime import datetime, timezone

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.api.routes_analysis import router as analysis_router
from backend.api.routes_extraction import router as extraction_router
from backend.api.routes_underwriting import router as underwriting_router
from backend.config import Settings, get_settings
from backend.logging_config import configure_logging
from backend.ocr.processor import OCRProcessor

logger = structlog.get_logger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the LendFlow AI FastAPI application."""
    cfg = settings or get_settings()
    configure_logging(cfg.log_level)

    app = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        description="Multi-Agent AI Loan Origination & Underwriting Platform (Local-First)",
    )
    if settings is not None:
        app.dependency_overrides[get_settings] = lambda: cfg

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):
        correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        request.state.correlation_id = correlation_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            correlation_id=correlation_id,
            method=request.method,
            path=request.url.path,
        )
        try:
            response = await call_next(request)
            response.headers["X-Correlation-ID"] = correlation_id
            return response
        finally:
            structlog.contextvars.clear_contextvars()

    @app.exception_handler(ValueError)
    async def value_error_handler(request: Request, exc: ValueError):
        return JSONResponse(
            status_code=400,
            content={
                "error": "validation_error",
                "detail": str(exc),
                "correlation_id": getattr(request.state, "correlation_id", None),
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("Unhandled server exception", error=str(exc))
        return JSONResponse(
            status_code=500,
            content={
                "error": "internal_server_error",
                "detail": "An unexpected error occurred while processing the request.",
                "correlation_id": getattr(request.state, "correlation_id", None),
            },
        )

    @app.get("/", tags=["Health"])
    async def root():
        return {
            "service": cfg.app_name,
            "version": cfg.app_version,
            "docs_url": "/docs",
            "health_url": "/health",
        }

    @app.get("/health", tags=["Health"])
    async def health():
        return {
            "status": "healthy",
            "version": cfg.app_version,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "components": {
                "api": "healthy",
                "tesseract_ocr": "available" if OCRProcessor.is_tesseract_available() else "missing",
                "llm_provider": cfg.llm_provider,
                "llm_model": cfg.ollama_model if cfg.llm_provider == "ollama" else cfg.openai_model,
            },
        }

    app.include_router(extraction_router, prefix=cfg.api_v1_prefix)
    app.include_router(analysis_router, prefix=cfg.api_v1_prefix)
    app.include_router(underwriting_router, prefix=cfg.api_v1_prefix)
    return app


app = create_app()
