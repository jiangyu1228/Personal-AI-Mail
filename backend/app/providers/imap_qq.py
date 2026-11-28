"""QQ 邮箱 IMAP 协议实现（imap.qq.com:993 SSL + 16 位授权码）。

继承 GenericImapProvider，保留原类名、构造签名、QQ 专属提示文案与 decode_modified_utf7 导出，
确保所有既有调用方与 M1~M5 回归测试 100% 向后兼容。
"""

from collections.abc import Callable
from typing import Any

from app.core.config import get_settings
from app.providers.imap_base import (
    DEFAULT_TRASH_FOLDER_CANDIDATES,
    GenericImapProvider,
    _client_has_capability,
    _decode_flag,
    decode_modified_utf7,
)


class QQImapProvider(GenericImapProvider):
    """QQ 邮箱 IMAP 协议实现（imap.qq.com:993 SSL + 16 位授权码）。"""

    def __init__(
        self,
        email_address: str,
        auth_code: str,
        *,
        host: str | None = None,
        port: int | None = None,
        timeout_seconds: float | None = None,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        settings = get_settings()
        super().__init__(
            email_address=email_address,
            auth_code=auth_code,
            host=host or settings.qq_imap_host,
            port=port or settings.qq_imap_port,
            timeout_seconds=timeout_seconds,
            client_factory=client_factory,
            provider_label="QQ 邮箱",
            auth_error_message="QQ 邮箱认证失败，请确认已在网页端开启 IMAP/SMTP 服务并填写正确的 16 位授权码",
            connection_error_message="连接 QQ 邮箱 IMAP 服务器失败或超时，请稍后重试",
            trash_folder_candidates=DEFAULT_TRASH_FOLDER_CANDIDATES,
        )


__all__ = [
    "QQImapProvider",
    "decode_modified_utf7",
    "_decode_flag",
    "_client_has_capability",
]
