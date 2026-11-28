from collections.abc import Callable

from app.providers.factory import MailProviderBuilder, build_mail_provider
from app.providers.gmail_api import GmailApiProvider
from app.providers.gmail_oauth import (
    GoogleOAuthClient,
    OAuthStateStore,
    RedisOAuthStateStore,
)

GmailApiProviderBuilder = Callable[[str, str], GmailApiProvider]


def get_provider_builder() -> MailProviderBuilder:
    """提供可注入的 MailProvider 工厂函数，便于测试替换外部 IMAP 连接。"""
    return build_mail_provider


def get_oauth_state_store() -> OAuthStateStore:
    """提供可注入的 OAuth state 一次性存储（生产默认 Redis，测试可注入内存桩）。"""
    return RedisOAuthStateStore()


def get_google_oauth_client() -> GoogleOAuthClient:
    """提供可注入的 Google OAuth 2.0 换票/刷新客户端（测试可注入 Mock Transport）。"""
    return GoogleOAuthClient()


def get_gmail_api_provider_builder() -> GmailApiProviderBuilder:
    """提供可注入的 Gmail REST API 客户端工厂，便于回调与同步测试离线 Mock。"""

    def _build(email_address: str, access_token: str) -> GmailApiProvider:
        return GmailApiProvider(email_address=email_address, access_token=access_token)

    return _build
