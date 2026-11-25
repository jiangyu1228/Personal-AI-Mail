import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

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
    """过滤并脱敏日志消息及其格式化参数中的敏感字段。"""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_text(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_text(a) if isinstance(a, str) else a for a in record.args
                )
        return True


class RequestIdFilter(logging.Filter):
    """向每条日志记录注入当前上下文的 request_id。"""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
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
