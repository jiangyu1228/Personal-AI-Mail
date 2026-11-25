import logging
import time
import uuid
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

_request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")
logger = logging.getLogger("app.http")


def get_request_id() -> str:
    """获取当前请求上下文的 request_id。"""
    return _request_id_ctx.get()


class RequestContextMiddleware(BaseHTTPMiddleware):
    """为每个 HTTP 请求注入 request_id 并记录基础访问耗时日志。"""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        req_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex[:12]
        token = _request_id_ctx.set(req_id)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.perf_counter() - start) * 1000
            logger.exception(
                "HTTP %s %s failed in %.1fms",
                request.method,
                request.url.path,
                duration_ms,
            )
            raise
        else:
            duration_ms = (time.perf_counter() - start) * 1000
            response.headers["X-Request-Id"] = req_id
            logger.info(
                "HTTP %s %s -> %s (%.1fms)",
                request.method,
                request.url.path,
                response.status_code,
                duration_ms,
            )
            return response
        finally:
            _request_id_ctx.reset(token)
