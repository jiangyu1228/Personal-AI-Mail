from collections.abc import Callable

from app.core.exceptions import AppError
from app.providers.base import MailProvider, MailSender
from app.providers.gmail_api import GmailApiSender
from app.providers.imap_gmail import GmailImapProvider
from app.providers.imap_qq import QQImapProvider
from app.providers.smtp_gmail import GmailSmtpProvider
from app.providers.smtp_qq import QQSmtpProvider

MailProviderBuilder = Callable[[str, str, str], MailProvider]
MailSenderBuilder = Callable[[str, str, str], MailSender]


def build_mail_provider(
    provider: str, email_address: str, auth_code: str
) -> MailProvider:
    """根据 provider 标识创建对应的 MailProvider 实例（保持 3 参数向后兼容）。"""
    if provider == "imap_qq":
        return QQImapProvider(email_address=email_address, auth_code=auth_code)
    if provider == "imap_gmail":
        return GmailImapProvider(email_address=email_address, auth_code=auth_code)
    raise AppError(
        f"暂不支持的邮箱服务商类型: {provider}",
        code="unsupported_provider",
        status_code=400,
    )


def build_mail_sender(
    provider: str, email_address: str, auth_code: str
) -> MailSender:
    """根据账号 provider 标识创建对应的 SMTP MailSender 实例（保持 3 参数向后兼容）。"""
    if provider in {"imap_qq", "smtp_qq"}:
        return QQSmtpProvider(email_address=email_address, auth_code=auth_code)
    if provider in {"imap_gmail", "smtp_gmail"}:
        return GmailSmtpProvider(email_address=email_address, auth_code=auth_code)
    if provider == "gmail_oauth":
        return GmailApiSender(email_address=email_address, access_token=auth_code)
    raise AppError(
        f"暂不支持该邮箱服务商的发信能力: {provider}",
        code="unsupported_sender_provider",
        status_code=400,
    )
