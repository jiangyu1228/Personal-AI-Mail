"""Gmail SMTP 安全发信实现（默认 smtp.gmail.com:465 SSL，支持 587 STARTTLS 回退）。

继承 GenericSmtpProvider，强制 TLS 证书链与主机名校验，严格遵循 RFC 5322 头注入拦截与零回显凭据红线。
"""

from collections.abc import Callable
import ssl
from typing import Any

from app.core.config import get_settings
from app.providers.smtp_base import GenericSmtpProvider


class GmailSmtpProvider(GenericSmtpProvider):
    """Gmail SMTP 发送实现（默认 smtp.gmail.com:465 SSL，可配置 587 STARTTLS）。"""

    def __init__(
        self,
        email_address: str,
        auth_code: str,
        *,
        host: str | None = None,
        port: int | None = None,
        use_starttls: bool | None = None,
        timeout_seconds: float | None = None,
        smtp_factory: Callable[..., Any] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        settings = get_settings()
        resolved_port = port if port is not None else settings.gmail_smtp_port
        resolved_starttls = (
            use_starttls
            if use_starttls is not None
            else (settings.gmail_smtp_use_starttls or resolved_port == 587)
        )
        super().__init__(
            email_address=email_address,
            auth_code=auth_code,
            host=host or settings.gmail_smtp_host,
            port=resolved_port,
            use_starttls=resolved_starttls,
            timeout_seconds=timeout_seconds,
            smtp_factory=smtp_factory,
            ssl_context=ssl_context,
            provider_label="Gmail",
            auth_error_message="Gmail SMTP 认证失败，请确认 Google 16 位应用专用密码有效且未撤销",
            connection_error_message="连接 Gmail SMTP 服务器（smtp.gmail.com）失败或超时，请检查网络连通性后重试",
            send_error_message="Gmail SMTP 发送邮件失败，请稍后重试",
        )
