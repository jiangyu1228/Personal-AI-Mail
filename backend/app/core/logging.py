import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from app.core.middleware import get_request_id

_KV_SENSITIVE_PATTERN = re.compile(
    r"(password|secret|token|authorization|auth_code|ciphertext|api_key)\s*[:=]\s*[^\s,;]+",
    re.IGNORECASE,
)
_BEARER_PATTERN = re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)


def redact_text(value: str) -> str:
    """对文本中的敏感凭据键值及 Bearer Token 进行脱敏替换。"""
    masked = _BEARER_PATTERN.sub("Bearer ***REDACTED***", value)
    return _KV_SENSITIVE_PATTERN.sub(r"\1=***REDACTED***", masked)


class RedactingFilter(logging.Filter):
    """过滤并脱敏日志消息及其格式化参数中的敏感字段。

    先执行 getMessage() 完成占位符插值再整体脱敏并清空 args，
    既保证 key=%s 传入的参数值被遮蔽，又避免抹除 %s 后触发格式化 TypeError。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_text(rendered)
        record.args = None
        return True


class RequestIdFilter(logging.Filter):
    """向每条日志记录注入当前上下文的 request_id。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
        return True


class OAuthAccessLogFilter(logging.Filter):
    """在 Uvicorn 自有 AccessFormatter 渲染前移除 OAuth 回调查询串。"""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path, query_separator, _ = args[2].partition("?")
            if query_separator and unquote(path).rstrip("/").endswith(
                "/accounts/gmail/oauth/callback"
            ):
                record.args = (*args[:2], path, *args[3:])
        return True


def configure_logging(debug: bool = False, log_file: Path | None = None) -> None:
    """配置全局日志格式、脱敏过滤器与可选本地滚动日志文件。"""
    level = logging.DEBUG if debug else logging.INFO
    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(request_id)s | %(name)s | %(message)s"
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not root_logger.handlers:
        stream_handler = logging.StreamHandler()
        root_logger.addHandler(stream_handler)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        resolved = str(log_file.resolve())
        has_file_handler = any(
            isinstance(h, RotatingFileHandler) and h.baseFilename == resolved
            for h in root_logger.handlers
        )
        if not has_file_handler:
            file_handler = RotatingFileHandler(
                resolved, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
            )
            root_logger.addHandler(file_handler)

    redactor = RedactingFilter()
    req_id_filter = RequestIdFilter()
    for handler in root_logger.handlers:
        handler.setFormatter(formatter)
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(redactor)
        if not any(isinstance(f, RequestIdFilter) for f in handler.filters):
            handler.addFilter(req_id_filter)

    access_log = logging.getLogger("uvicorn.access")
    if not any(isinstance(log_filter, OAuthAccessLogFilter) for log_filter in access_log.filters):
        access_log.addFilter(OAuthAccessLogFilter())
