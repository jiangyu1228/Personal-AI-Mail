from collections.abc import Callable

from app.core.exceptions import AppError
from app.providers.base import MailProvider
from app.providers.imap_qq import QQImapProvider

MailProviderBuilder = Callable[[str, str, str], MailProvider]


def build_mail_provider(
    provider: str, email_address: str, auth_code: str
) -> MailProvider:
    """根据 provider 标识创建对应的 MailProvider 实例。"""
    if provider == "imap_qq":
        return QQImapProvider(email_address=email_address, auth_code=auth_code)
    raise AppError(
        f"暂不支持的邮箱服务商类型: {provider}",
        code="unsupported_provider",
        status_code=400,
    )
