from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.middleware import get_request_id

_HTTP_STATUS_CODE_MAP: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    422: "validation_error",
    502: "external_service_error",
}


class RedactedValidationRoute(APIRoute):
    """保留校验错误结构，移除可能包含凭据的原始输入。"""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """只调整请求校验错误，沿用框架的响应状态和字段位置。"""
        handle_request = super().get_route_handler()

        async def handle_redacted(request: Request) -> Response:
            """移除校验错误中的字段值和请求体。"""
            try:
                return await handle_request(request)
            except RequestValidationError as exc:
                errors = [
                    {key: value for key, value in error.items() if key != "input"}
                    for error in exc.errors()
                ]
                raise RequestValidationError(errors) from None

        return handle_redacted


class AppError(Exception):
    """业务与系统基础异常类，用于统一输出结构化错误响应。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "internal_error",
        status_code: int = 500,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details
        self.headers = headers


class AuthenticationError(AppError):
    """身份认证失败异常（401），默认携带 Bearer WWW-Authenticate 响应头。"""

    def __init__(
        self,
        message: str = "认证失败",
        code: str = "unauthorized",
        headers: dict[str, str] | None = None,
    ) -> None:
        effective_headers = headers if headers is not None else {"WWW-Authenticate": "Bearer"}
        super().__init__(
            message, code=code, status_code=401, headers=effective_headers
        )


class PermissionDeniedError(AppError):
    """权限不足或工作区越权异常（403）。"""

    def __init__(self, message: str = "无权访问目标资源", code: str = "forbidden") -> None:
        super().__init__(message, code=code, status_code=403)


class NotFoundError(AppError):
    """资源不存在异常（404）。"""

    def __init__(self, message: str = "资源不存在", code: str = "not_found") -> None:
        super().__init__(message, code=code, status_code=404)


class ConflictError(AppError):
    """状态冲突或幂等重复异常（409）。"""

    def __init__(self, message: str = "操作状态冲突", code: str = "conflict") -> None:
        super().__init__(message, code=code, status_code=409)


class ExternalServiceError(AppError):
    """外部依赖（QQ IMAP/SMTP、云端 LLM）调用失败异常（默认 502）。"""

    def __init__(
        self,
        message: str = "外部服务调用失败",
        code: str = "external_service_error",
        status_code: int = 502,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code)


def register_exception_handlers(app: FastAPI) -> None:
    """向 FastAPI 应用注册全局异常处理器，统一错误响应格式并兼容 detail 字段。"""

    @app.exception_handler(AppError)
    async def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        error_body: dict[str, Any] = {
            "code": exc.code,
            "message": exc.message,
            "request_id": get_request_id(),
        }
        if exc.details is not None:
            error_body["details"] = exc.details
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.message, "error": error_body},
            headers=exc.headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        msg = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        code = _HTTP_STATUS_CODE_MAP.get(exc.status_code, "http_error")
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "detail": msg,
                "error": {
                    "code": code,
                    "message": msg,
                    "request_id": get_request_id(),
                },
            },
            headers=exc.headers,
        )
