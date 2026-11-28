"""Gmail IMAP 协议实现（imap.gmail.com:993 SSL + 16 位 Google 应用专用密码）。

包含 Gmail 特有的特殊文件夹识别与防重规则（[Gmail]/All Mail、\\All、\\Noselect 等），
确保首次绑定仅默认同步 INBOX，避免同一封邮件因同时归属 INBOX 与 All Mail 被重复拉取和重复扣费 AI 分析。
"""

from collections.abc import Callable
from typing import Any

from app.core.config import get_settings
from app.providers.base import FolderInfo
from app.providers.imap_base import GenericImapProvider

GMAIL_TRASH_FOLDER_CANDIDATES: tuple[str, ...] = (
    "[gmail]/trash",
    "[gmail]/bin",
    "[google mail]/trash",
    "[google mail]/bin",
    "[gmail]/已删除邮件",
    "[google mail]/已删除邮件",
    "trash",
)

_GMAIL_EXCLUDED_FLAGS: frozenset[str] = frozenset(
    {"\\all", "\\junk", "\\trash", "\\drafts", "\\sent", "\\noselect"}
)

_GMAIL_EXCLUDED_FOLDER_NAMES: frozenset[str] = frozenset(
    {
        "[gmail]/all mail",
        "[google mail]/all mail",
        "[gmail]/所有邮件",
        "[google mail]/所有邮件",
        "[gmail]/spam",
        "[google mail]/spam",
        "[gmail]/垃圾邮件",
        "[google mail]/垃圾邮件",
        "[gmail]/trash",
        "[gmail]/bin",
        "[google mail]/trash",
        "[google mail]/bin",
        "[gmail]/已删除邮件",
        "[google mail]/已删除邮件",
        "[gmail]/drafts",
        "[google mail]/drafts",
        "[gmail]/草稿",
        "[google mail]/草稿",
        "[gmail]/sent mail",
        "[google mail]/sent mail",
        "[gmail]/已发邮件",
        "[google mail]/已发邮件",
    }
)


def is_noselect_folder(folder: FolderInfo) -> bool:
    """判断 IMAP 文件夹是否带有 \\Noselect 容器标志（如 Gmail 的 [Gmail] 父级目录）。"""
    return any(flag.strip().lower() == "\\noselect" for flag in folder.flags)


def is_gmail_excluded_from_default_sync(folder: FolderInfo) -> bool:
    """判断文件夹是否命中 Gmail 防重或特殊排除规则（如 [Gmail]/All Mail、Spam、Trash 等）。"""
    lowered_flags = {flag.strip().lower() for flag in folder.flags}
    if lowered_flags & _GMAIL_EXCLUDED_FLAGS:
        return True
    if folder.remote_id.strip().lower() in _GMAIL_EXCLUDED_FOLDER_NAMES:
        return True
    if folder.name.strip().lower() in _GMAIL_EXCLUDED_FOLDER_NAMES:
        return True
    return False


def should_enable_folder_default_sync(folder: FolderInfo, provider: str) -> bool:
    """判断首次绑定或刷新文件夹列表时是否默认开启同步。

    规则：
    - 严禁对 \\Noselect 虚拟父目录启用同步；
    - Gmail（imap_gmail）严格排除 [Gmail]/All Mail（\\All）、Spam、Trash 等特殊文件夹防重；
    - 默认仅对 INBOX 开启同步。
    """
    if is_noselect_folder(folder):
        return False
    if provider == "imap_gmail" and is_gmail_excluded_from_default_sync(folder):
        return False
    return folder.remote_id.strip().upper() == "INBOX"


class GmailImapProvider(GenericImapProvider):
    """Gmail IMAP 协议实现（默认 imap.gmail.com:993 SSL + 16 位应用专用密码）。"""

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
            host=host or settings.gmail_imap_host,
            port=port or settings.gmail_imap_port,
            timeout_seconds=timeout_seconds,
            client_factory=client_factory,
            provider_label="Gmail",
            auth_error_message="Gmail 认证失败，请确认已开启 Google 两步验证、启用 IMAP 访问并填写正确的 16 位应用专用密码",
            connection_error_message="连接 Gmail IMAP 服务器（imap.gmail.com）失败或超时，请检查网络连通性后重试",
            trash_folder_candidates=GMAIL_TRASH_FOLDER_CANDIDATES,
        )
