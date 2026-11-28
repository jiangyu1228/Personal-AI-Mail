"""QQ 邮箱 SMTP 安全发信实现（smtp.qq.com:465 SSL + 16 位授权码）。

继承 GenericSmtpProvider，并保留 build_mime_email 等原模块符号导出以兼容既有调用方与测试。
"""

from collections.abc import Callable
import ssl
from typing import Any

from app.core.config import get_settings
from app.providers.smtp_base import (
    GenericSmtpProvider,
    _ensure_no_crlf,
    _parse_and_validate_recipients,
    _parse_single_recipient,
    _validate_ascii_msgid,
    build_mime_email,
)


class QQSmtpProvider(GenericSmtpProvider):
    """QQ 邮箱 SMTP_SSL 协议发送实现（默认 smtp.qq.com:465，强制 TLS 证书与主机名校验）。"""

    def __init__(
        self,
        email_address: str,
        auth_code: str,
        *,
        host: str | None = None,
        port: int | None = None,
        timeout_seconds: float | None = None,
        smtp_factory: Callable[..., Any] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        """初始化 QQ SMTP 发送器，默认构建开启证书链与主机名校验的标准 SSLContext。"""
        settings = get_settings()
        super().__init__(
            email_address=email_address,
            auth_code=auth_code,
            host=host or settings.qq_smtp_host,
            port=port or settings.qq_smtp_port,
            use_starttls=False,
            timeout_seconds=timeout_seconds,
            smtp_factory=smtp_factory,
            ssl_context=ssl_context,
            provider_label="QQ 邮箱",
            auth_error_message="QQ 邮箱 SMTP 认证失败，请检查账户 SMTP 服务开关与 16 位授权码是否有效",
            connection_error_message="连接 QQ 邮箱 SMTP 服务器失败或超时，请稍后重试",
            send_error_message="QQ 邮箱 SMTP 发送邮件失败，请稍后重试",
        )


__all__ = [
    "QQSmtpProvider",
    "build_mime_email",
    "_ensure_no_crlf",
    "_parse_single_recipient",
    "_parse_and_validate_recipients",
    "_validate_ascii_msgid",
]
