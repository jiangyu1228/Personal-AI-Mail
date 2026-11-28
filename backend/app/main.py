from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.core.config import get_settings
from app.core.database import get_engine
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.router_registry import register_routers
from app.sync.scheduler import sync_scheduler

settings = get_settings()
configure_logging(debug=settings.debug, log_file=settings.log_file)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    """管理后台定时同步调度器的启动与优雅释放。"""
    try:
        sync_scheduler.start()
        yield
    finally:
        sync_scheduler.shutdown()


app = FastAPI(
    title=settings.app_name,
    version="0.2.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id", "Content-Disposition"],
)
app.add_middleware(RequestContextMiddleware)
register_exception_handlers(app)
register_routers(app)


@app.get("/health", tags=["system"])
def health_check() -> dict[str, str]:
    """Liveness and database connectivity check."""
    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok", "database": "ok"}
