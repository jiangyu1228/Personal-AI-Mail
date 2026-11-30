"""Google OAuth 2.0 PKCE 授权、Redis 一次性 state 校验与并发安全令牌刷新模块。

安全红线：
1. OAuth state 绑定 user_id / workspace_id / code_verifier，并在回调时原子一次性消费防 CSRF 与重放；
2. 所有出站请求支持 OUTBOUND_HTTP_PROXY 与明确超时，且在无数据库事务状态下执行；
3. 令牌刷新按 account_id 加细粒度锁，遇 invalid_grant（如 Testing 应用 7 天过期或撤权）自动降级为 reauth_required；
4. 任何日志、异常或响应严禁回显 client_secret、code、access_token 或 refresh_token 明文。
"""

from abc import ABC, abstractmethod
import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import secrets
import threading
import time
from typing import Any
from urllib.parse import urlencode
import uuid

import httpx
import redis
from redis.exceptions import RedisError
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.exceptions import AppError, ExternalServiceError
from app.models.identity import AccountCredential, EmailAccount
from app.providers.credentials import CredentialEnvelope

logger = logging.getLogger("app.providers.gmail_oauth")

GOOGLE_AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

_UNSET = object()

_refresh_locks_guard = threading.Lock()
_refresh_locks: dict[uuid.UUID, threading.Lock] = {}


def _get_oauth_refresh_lock(account_id: uuid.UUID) -> threading.Lock:
    """获取按 account_id 隔离的令牌刷新锁，防止并发刷新互相覆盖新令牌。"""
    with _refresh_locks_guard:
        lock = _refresh_locks.get(account_id)
        if lock is None:
            lock = threading.Lock()
            _refresh_locks[account_id] = lock
        return lock


class OAuthReauthRequiredError(ExternalServiceError):
    """当 OAuth 刷新令牌失效或被撤销（invalid_grant）时抛出，提示用户重新授权。"""

    def __init__(
        self,
        message: str = "Gmail OAuth 授权已过期或被撤销，请前往账号管理页面重新授权连接",
    ) -> None:
        super().__init__(
            message=message,
            code="gmail_reauth_required",
            status_code=401,
        )


@dataclass(frozen=True)
class OAuthStatePayload:
    """存入一次性状态存储的 OAuth PKCE 上下文。"""

    user_id: str
    workspace_id: str
    code_verifier: str = field(repr=False)
    ai_enabled: bool = True
    sync_months: int = 3
    user_token_version: int = 1
    target_account_id: str | None = None
    authorization_revision: int | None = None

    def to_json(self) -> str:
        return json.dumps(
            {
                "user_id": self.user_id,
                "workspace_id": self.workspace_id,
                "code_verifier": self.code_verifier,
                "ai_enabled": self.ai_enabled,
                "sync_months": self.sync_months,
                "user_token_version": self.user_token_version,
                "target_account_id": self.target_account_id,
                "authorization_revision": self.authorization_revision,
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str) -> "OAuthStatePayload":
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Invalid OAuth state JSON")
        return cls(
            user_id=str(data["user_id"]),
            workspace_id=str(data["workspace_id"]),
            code_verifier=str(data["code_verifier"]),
            ai_enabled=bool(data.get("ai_enabled", True)),
            sync_months=max(1, min(int(data.get("sync_months", 3)), 12)),
            user_token_version=int(data.get("user_token_version", 1)),
            target_account_id=data.get("target_account_id"),
            authorization_revision=data.get("authorization_revision"),
        )


@dataclass(frozen=True)
class OAuthTokenResult:
    """Google OAuth Token Endpoint 换票或刷新结果（__repr__ 零回显令牌）。"""

    access_token: str
    refresh_token: str | None
    expires_at: datetime | None
    scope: str | None

    def __repr__(self) -> str:
        return (
            f"OAuthTokenResult(has_access_token={bool(self.access_token)}, "
            f"has_refresh_token={bool(self.refresh_token)}, "
            f"expires_at={self.expires_at.isoformat() if self.expires_at else None!r})"
        )


def generate_pkce_pair() -> tuple[str, str]:
    """生成符合 RFC 7636 S256 的 (code_verifier, code_challenge) 密钥对。"""
    verifier = secrets.token_urlsafe(64)
    return verifier, pkce_code_challenge(verifier)


def pkce_code_challenge(verifier: str) -> str:
    """从同次授权保存的 verifier 计算 PKCE S256 challenge。"""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def build_google_authorize_url(
    *,
    client_id: str,
    redirect_uri: str,
    scopes: str,
    state: str,
    code_challenge: str,
    authorize_base_url: str = GOOGLE_AUTHORIZE_URL,
) -> str:
    """组装带 PKCE S256 与离线 refresh_token 请求参数的 Google OAuth 授权跳转 URL。"""
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scopes,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    return f"{authorize_base_url}?{urlencode(params)}"


class OAuthStateStore(ABC):
    """一次性 OAuth state 状态存储抽象（生产使用 Redis，单测可注入内存实现）。"""

    @abstractmethod
    def save(self, state: str, payload: OAuthStatePayload, ttl_seconds: int) -> None:
        """写入带过期时间的 OAuth state 记录。"""

    @abstractmethod
    def consume(self, state: str) -> OAuthStatePayload | None:
        """原子校验并一次性消费 OAuth state；不存在或已过期返回 None。"""


class RedisOAuthStateStore(OAuthStateStore):
    """基于 Redis 7 `SET EX` + `GETDEL` 的原子一次性 OAuth state 存储。"""

    _KEY_PREFIX = "mailos:oauth:gmail:state:"

    def __init__(self, redis_url: str | None = None) -> None:
        settings = get_settings()
        self._redis_url = redis_url or settings.redis_url

    def _build_client(self) -> redis.Redis:
        return redis.Redis.from_url(
            self._redis_url,
            socket_connect_timeout=5.0,
            socket_timeout=5.0,
            decode_responses=True,
        )

    def save(self, state: str, payload: OAuthStatePayload, ttl_seconds: int) -> None:
        client = self._build_client()
        try:
            client.set(
                f"{self._KEY_PREFIX}{state}",
                payload.to_json(),
                ex=max(60, int(ttl_seconds)),
            )
        except RedisError as exc:
            raise ExternalServiceError(
                "OAuth 状态存储服务（Redis）暂不可用，请稍后重试",
                code="oauth_state_store_unavailable",
                status_code=503,
            ) from exc
        finally:
            try:
                client.close()
            except Exception:
                pass

    def consume(self, state: str) -> OAuthStatePayload | None:
        clean_state = (state or "").strip()
        if not clean_state:
            return None
        client = self._build_client()
        try:
            raw = client.getdel(f"{self._KEY_PREFIX}{clean_state}")
        except RedisError as exc:
            raise ExternalServiceError(
                "OAuth 状态存储服务（Redis）暂不可用，请稍后重试",
                code="oauth_state_store_unavailable",
                status_code=503,
            ) from exc
        finally:
            try:
                client.close()
            except Exception:
                pass

        if not raw or not isinstance(raw, str):
            return None
        try:
            return OAuthStatePayload.from_json(raw)
        except (ValueError, KeyError):
            return None


class InMemoryOAuthStateStore(OAuthStateStore):
    """线程安全的内存一次性 OAuth state 存储（仅用于离线单元测试）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, OAuthStatePayload]] = {}

    def save(self, state: str, payload: OAuthStatePayload, ttl_seconds: int) -> None:
        expires_at = time.monotonic() + max(1, int(ttl_seconds))
        with self._lock:
            self._entries[state] = (expires_at, payload)

    def consume(self, state: str) -> OAuthStatePayload | None:
        clean_state = (state or "").strip()
        if not clean_state:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._entries.pop(clean_state, None)
        if entry is None:
            return None
        expires_at, payload = entry
        if now > expires_at:
            return None
        return payload


class GoogleOAuthClient:
    """Google OAuth 2.0 令牌换取与刷新客户端（支持 OUTBOUND_HTTP_PROXY 与明确超时）。"""

    def __init__(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_uri: str | None = None,
        proxy: str | None | object = _UNSET,
        timeout_seconds: float | None = None,
        token_url: str = GOOGLE_TOKEN_URL,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        self.client_id = (
            client_id if client_id is not None else settings.google_oauth_client_id
        ).strip()
        self._client_secret = (
            client_secret
            if client_secret is not None
            else settings.google_oauth_client_secret
        ).strip()
        self.redirect_uri = (
            redirect_uri
            if redirect_uri is not None
            else settings.google_oauth_redirect_uri
        ).strip()
        self.proxy: str | None = (
            settings.outbound_http_proxy
            if proxy is _UNSET
            else (proxy if isinstance(proxy, str) and proxy.strip() else None)
        )
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.google_oauth_timeout_seconds
        )
        self.token_url = token_url
        self._transport = transport

    def _ensure_configured(self) -> None:
        if not self.client_id or not self._client_secret:
            raise AppError(
                "服务端尚未配置 Google OAuth 凭据（GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET）",
                code="oauth_not_configured",
                status_code=400,
            )

    def _build_http_client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {
            "timeout": self.timeout_seconds,
            "follow_redirects": False,
        }
        if self.proxy:
            kwargs["proxy"] = self.proxy
        if self._transport is not None:
            kwargs["transport"] = self._transport
        return httpx.Client(**kwargs)

    @staticmethod
    def _parse_token_response(response: httpx.Response, *, is_refresh: bool) -> OAuthTokenResult:
        try:
            payload = response.json()
        except ValueError:
            payload = {}

        if response.status_code >= 400:
            error_code = str(payload.get("error") or "").strip().lower() if isinstance(payload, dict) else ""
            if error_code == "invalid_grant":
                if is_refresh:
                    raise OAuthReauthRequiredError()
                raise ExternalServiceError(
                    "Google 授权码已过期或无效，请重新发起授权",
                    code="oauth_invalid_grant",
                    status_code=400,
                )
            raise ExternalServiceError(
                "Google OAuth 令牌接口返回错误，请稍后重试或检查 OAuth 配置",
                code="oauth_token_exchange_failed",
                status_code=502,
            )

        if not isinstance(payload, dict):
            raise ExternalServiceError(
                "Google OAuth 令牌响应格式异常",
                code="oauth_token_exchange_failed",
                status_code=502,
            )

        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise ExternalServiceError(
                "Google OAuth 令牌响应缺少 access_token",
                code="oauth_token_exchange_failed",
                status_code=502,
            )

        raw_refresh = payload.get("refresh_token")
        refresh_token = (
            raw_refresh.strip()
            if isinstance(raw_refresh, str) and raw_refresh.strip()
            else None
        )
        expires_at: datetime | None = None
        raw_expires = payload.get("expires_in")
        if isinstance(raw_expires, (int, float)) and raw_expires > 0:
            expires_at = datetime.now(UTC) + timedelta(seconds=int(raw_expires))
        raw_scope = payload.get("scope")
        scope = raw_scope.strip() if isinstance(raw_scope, str) and raw_scope.strip() else None
        return OAuthTokenResult(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            scope=scope,
        )

    def exchange_code(self, *, code: str, code_verifier: str) -> OAuthTokenResult:
        """用一次性授权码与 PKCE code_verifier 换取 Google OAuth 令牌包。"""
        self._ensure_configured()
        form_data = {
            "grant_type": "authorization_code",
            "code": code.strip(),
            "client_id": self.client_id,
            "client_secret": self._client_secret,
            "redirect_uri": self.redirect_uri,
            "code_verifier": code_verifier,
        }
        try:
            with self._build_http_client() as client:
                response = client.post(self.token_url, data=form_data)
        except httpx.HTTPError as exc:
            raise ExternalServiceError(
                "连接 Google OAuth 令牌服务失败或超时，请检查网络或 OUTBOUND_HTTP_PROXY 配置",
                code="oauth_connection_failed",
                status_code=502,
            ) from exc
        return self._parse_token_response(response, is_refresh=False)

    def refresh_access_token(self, refresh_token: str) -> OAuthTokenResult:
        """使用 refresh_token 刷新 Google OAuth access_token；invalid_grant 抛出 OAuthReauthRequiredError。"""
        self._ensure_configured()
        form_data = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token.strip(),
            "client_id": self.client_id,
            "client_secret": self._client_secret,
        }
        try:
            with self._build_http_client() as client:
                response = client.post(self.token_url, data=form_data)
        except httpx.HTTPError as exc:
            raise ExternalServiceError(
                "刷新 Google OAuth 令牌网络失败或超时，请检查网络或 OUTBOUND_HTTP_PROXY 配置",
                code="oauth_connection_failed",
                status_code=502,
            ) from exc
        return self._parse_token_response(response, is_refresh=True)


def _load_connected_oauth_credential(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID,
    for_write: bool = False,
) -> tuple[EmailAccount, AccountCredential]:
    """写回前先锁账号再读凭据，与重授权和断开连接保持同一顺序。"""
    scope = (
        EmailAccount.id == account_id,
        EmailAccount.workspace_id == workspace_id,
        EmailAccount.provider == "gmail_oauth",
    )
    if for_write:
        if db.get_bind().dialect.name == "sqlite":
            db.execute(update(EmailAccount).where(*scope).values(updated_at=EmailAccount.updated_at))
        else:
            db.scalar(select(EmailAccount.id).where(*scope).with_for_update(key_share=True))
    row = db.execute(
        select(EmailAccount, AccountCredential)
        .join(AccountCredential, AccountCredential.account_id == EmailAccount.id)
        .where(*scope)
    ).one_or_none()
    if row is None or row[0].connection_status not in {"connected", "reauth_required"}:
        raise AppError(
            "邮箱账号未连接或授权凭据缺失，请重新授权绑定",
            code="account_disconnected",
            status_code=400,
        )
    if row[0].connection_status == "reauth_required":
        raise OAuthReauthRequiredError()
    return row[0], row[1]


def ensure_fresh_gmail_oauth_token(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID,
    oauth_client: GoogleOAuthClient | None = None,
    force_refresh: bool = False,
    refresh_buffer_seconds: int = 120,
) -> tuple[str, str]:
    """并发安全地确保 Gmail OAuth 账号具备有效 access_token，返回 (access_token, email_address)。

    严格遵循短事务原则：读取凭据 -> 释放会话 -> 无事务刷新令牌 -> 短事务加密回写。
    遇 refresh_token 缺失或 invalid_grant 时自动将账号标记为 reauth_required 并抛出 OAuthReauthRequiredError。
    """
    with _get_oauth_refresh_lock(account_id):
        for _ in range(3):
            with session_factory() as db:
                account, cred = _load_connected_oauth_credential(
                    db, workspace_id=workspace_id, account_id=account_id
                )
                email_address = account.email_address
                credential_version = (cred.id, cred.ciphertext)
                try:
                    envelope = CredentialEnvelope.from_model(cred)
                except ValueError as exc:
                    raise AppError(
                        "Gmail OAuth 授权凭据解密失败，请重新授权绑定",
                        code="credential_decrypt_failed",
                        status_code=400,
                    ) from exc

            if envelope.credential_format != "oauth2_json" or not envelope.access_token:
                raise AppError(
                    "账号凭据不是有效的 OAuth2 令牌包，请重新授权绑定",
                    code="credential_decrypt_failed",
                    status_code=400,
                )
            if (
                not force_refresh
                and envelope.expires_at is not None
                and envelope.expires_at
                > datetime.now(UTC) + timedelta(seconds=refresh_buffer_seconds)
            ):
                return envelope.access_token, email_address

            refreshed = None
            if envelope.refresh_token:
                client = oauth_client or GoogleOAuthClient()
                try:
                    refreshed = client.refresh_access_token(envelope.refresh_token)
                except OAuthReauthRequiredError:
                    logger.warning("Gmail OAuth refresh rejected account_id=%s", account_id)

            with session_factory() as db:
                account, cred = _load_connected_oauth_credential(
                    db, workspace_id=workspace_id, account_id=account_id, for_write=True
                )
                if (cred.id, cred.ciphertext) != credential_version:
                    force_refresh = False
                    continue
                if refreshed is None:
                    account.connection_status = "reauth_required"
                else:
                    merged = CredentialEnvelope.from_oauth2_tokens(
                        access_token=refreshed.access_token,
                        refresh_token=refreshed.refresh_token or envelope.refresh_token,
                        expires_at=refreshed.expires_at,
                        scope=refreshed.scope or envelope.scope,
                    )
                    (
                        cred.ciphertext,
                        cred.key_version,
                        cred.credential_format,
                        cred.token_expires_at,
                    ) = merged.to_encrypted()
                db.commit()

            if refreshed is None:
                raise OAuthReauthRequiredError()
            logger.info("Refreshed Gmail OAuth token account_id=%s", account_id)
            return refreshed.access_token, email_address

    raise ExternalServiceError(
        "Gmail 授权凭据正在更新，请稍后重试", code="gmail_credential_changed"
    )
