"""Gmail REST API 收信、增量历史、移入垃圾箱与发信实现（M6.2）。

特点：
1. 全链路通过 httpx.Client 支持 OUTBOUND_HTTP_PROXY 与明确超时，异常或退出上下文自动释放连接；
2. 拉取原始 RFC 2822 邮件（format=raw），无缝复用既有 parse_raw_email、.eml zstd 落盘与附件 SHA-256 去重；
3. 支持 users.history.list 增量同步，当 historyId 过期（HTTP 404）时显式通知上层降级回时间窗口对账；
4. GmailApiSender 复用 build_mime_email 严格防 CRLF/Unicode 头注入与非法收件人，严禁日志或异常回显 Token。
"""

import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from types import TracebackType
from typing import Any

import httpx

from app.core.config import get_settings
from app.core.exceptions import ExternalServiceError
from app.providers.base import MailSender, OutboundEmailMessage, SentMailReceipt
from app.providers.gmail_oauth import OAuthReauthRequiredError
from app.providers.smtp_base import build_mime_email

GMAIL_API_BASE_URL = "https://gmail.googleapis.com/gmail/v1"
_UNSET = object()


@dataclass(frozen=True)
class GmailRawMessage:
    """从 Gmail REST API（format=raw）拉取到的原始邮件数据。"""

    gmail_id: str
    raw_bytes: bytes
    label_ids: tuple[str, ...] = ()
    internal_date: datetime | None = None


@dataclass(frozen=True)
class GmailMessagePage:
    """Gmail 邮件 ID 单页及续页令牌，历史接口末页可提供提交游标。"""

    message_ids: list[str]
    next_page_token: str | None
    history_id: str | None = None


class GmailApiOutcomeUnknownError(ExternalServiceError):
    """Gmail 写请求可能已生效，需要核对远端结果。"""

    def __init__(self, *, code: str) -> None:
        super().__init__("Gmail 操作结果未确认，请先核对远端邮箱", code=code)


class GmailPageTokenError(ExternalServiceError):
    """Gmail 拒绝已有续页令牌，调用方可以从已提交游标重新枚举。"""

    def __init__(self) -> None:
        super().__init__("Gmail 同步续页令牌已失效", code="gmail_page_token_invalid")


def _decode_base64url(data: str) -> bytes:
    """安全解码 Gmail API 返回的 URL-safe Base64（自动补齐缺失的 '=' 填充）。"""
    cleaned = data.strip().encode("ascii")
    padding = (-len(cleaned)) % 4
    if padding:
        cleaned += b"=" * padding
    return base64.urlsafe_b64decode(cleaned)


def _encode_base64url(raw_bytes: bytes) -> str:
    """将 RFC 2822 邮件字节流编码为 Gmail REST API 要求的 URL-safe Base64 字符串。"""
    return base64.urlsafe_b64encode(raw_bytes).decode("ascii")


def _parse_gmail_internal_date(raw_ms: Any) -> datetime | None:
    """解析 Gmail API 的毫秒时间戳字符串为 UTC datetime。"""
    if raw_ms is None or raw_ms == "":
        return None
    try:
        ms = int(raw_ms)
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


class _GmailHttpBase:
    """Gmail REST API HTTP 客户端公共封装（代理、超时、401 一次性刷新重试与资源释放）。"""

    def __init__(
        self,
        email_address: str,
        access_token: str,
        *,
        proxy: str | None | object = _UNSET,
        timeout_seconds: float | None = None,
        base_url: str = GMAIL_API_BASE_URL,
        transport: httpx.BaseTransport | None = None,
        on_unauthorized: Callable[[], str] | None = None,
    ) -> None:
        settings = get_settings()
        self.email_address = email_address.strip().lower()
        self._access_token = access_token.strip()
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
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._on_unauthorized = on_unauthorized
        self._client: httpx.Client | None = None

    def connect(self) -> None:
        if self._client is not None:
            return
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "timeout": self.timeout_seconds,
            "follow_redirects": False,
        }
        if self.proxy:
            kwargs["proxy"] = self.proxy
        if self._transport is not None:
            kwargs["transport"] = self._transport
        self._client = httpx.Client(**kwargs)

    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _ensure_client(self) -> httpx.Client:
        if self._client is None:
            self.connect()
        assert self._client is not None
        return self._client

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        allow_404: bool = False,
        unknown_outcome_code: str | None = None,
    ) -> httpx.Response:
        """发送 Gmail 请求，区分明确拒绝和可能已经生效的写操作。"""
        client = self._ensure_client()
        retried = False
        while True:
            headers = {"Authorization": f"Bearer {self._access_token}"}
            try:
                resp = client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except httpx.HTTPError as exc:
                if unknown_outcome_code and not isinstance(
                    exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
                ):
                    raise GmailApiOutcomeUnknownError(code=unknown_outcome_code) from exc
                raise ExternalServiceError(
                    "连接 Gmail REST API 失败或超时，请检查网络或 OUTBOUND_HTTP_PROXY 配置",
                    code="gmail_api_connection_failed",
                    status_code=502,
                ) from exc

            if resp.status_code == 401 and not retried and self._on_unauthorized is not None:
                retried = True
                self._access_token = self._on_unauthorized().strip()
                continue

            if resp.status_code == 401:
                raise OAuthReauthRequiredError()

            if resp.status_code == 404 and allow_404:
                return resp

            if resp.status_code == 400 and params and params.get("pageToken"):
                raise GmailPageTokenError()

            if resp.status_code == 429:
                raise ExternalServiceError(
                    "Gmail API 触发频率限制，请稍后重试",
                    code="gmail_api_rate_limited",
                    status_code=502,
                )

            if unknown_outcome_code and (resp.status_code == 408 or resp.status_code >= 500):
                raise GmailApiOutcomeUnknownError(code=unknown_outcome_code)
            if not resp.is_success:
                raise ExternalServiceError(
                    f"Gmail REST API 请求失败（HTTP {resp.status_code}）",
                    code="gmail_api_request_failed",
                    status_code=502,
                )
            return resp


class GmailApiProvider(_GmailHttpBase):
    """Gmail REST API 同步与远端垃圾箱客户端（支持 historyId 增量与 format=raw 拉信）。"""

    def __enter__(self) -> "GmailApiProvider":
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def get_profile(self) -> tuple[str, str | None]:
        """查询当前授权用户的 Gmail 地址与最新 historyId。"""
        resp = self._request("GET", "/users/me/profile")
        data = resp.json()
        email = str(data.get("emailAddress") or "").strip().lower()
        if not email:
            raise ExternalServiceError(
                "未能从 Gmail Profile 获取邮箱地址",
                code="gmail_api_profile_failed",
                status_code=502,
            )
        raw_history = data.get("historyId")
        history_id = str(raw_history).strip() if raw_history is not None and str(raw_history).strip() else None
        return email, history_id

    def list_inbox_message_ids_page(
        self,
        since_date: date,
        *,
        page_token: str | None = None,
        page_size: int = 100,
    ) -> GmailMessagePage:
        """查询时间窗口内的一页 INBOX 邮件，续页时沿用相同起始日期。"""
        since_dt = datetime(since_date.year, since_date.month, since_date.day, tzinfo=UTC)
        params: dict[str, Any] = {
            "labelIds": "INBOX",
            "q": f"after:{int(since_dt.timestamp())}",
            "maxResults": max(1, min(page_size, 500)),
        }
        if page_token:
            params["pageToken"] = page_token
        data = self._request("GET", "/users/me/messages", params=params).json()
        ids = [
            str(item["id"]).strip()
            for item in (data.get("messages") or [])
            if isinstance(item, dict) and item.get("id")
        ]
        return GmailMessagePage(list(dict.fromkeys(filter(None, ids))), data.get("nextPageToken"))

    def list_history_added_message_ids_page(
        self,
        start_history_id: str,
        *,
        page_token: str | None = None,
    ) -> GmailMessagePage | None:
        """查询一页 INBOX 新增记录；历史游标过期时返回 None 以启动对账。"""
        params: dict[str, Any] = {
            "startHistoryId": start_history_id,
            "labelId": "INBOX",
            "historyTypes": "messageAdded",
        }
        if page_token:
            params["pageToken"] = page_token
        resp = self._request("GET", "/users/me/history", params=params, allow_404=True)
        if resp.status_code == 404:
            return None
        data = resp.json()
        ids: list[str] = []
        for record in data.get("history") or []:
            if not isinstance(record, dict):
                continue
            for added in record.get("messagesAdded") or []:
                if not isinstance(added, dict):
                    continue
                msg = added.get("message")
                if not isinstance(msg, dict):
                    continue
                label_ids = msg.get("labelIds")
                if isinstance(label_ids, list) and "INBOX" not in label_ids:
                    continue
                mid = str(msg.get("id") or "").strip()
                if mid:
                    ids.append(mid)
        return GmailMessagePage(
            list(dict.fromkeys(ids)),
            data.get("nextPageToken"),
            str(data.get("historyId") or "").strip() or None,
        )

    def list_inbox_message_ids_since(
        self,
        since_date: date,
        *,
        page_size: int = 100,
        max_pages: int | None = None,
    ) -> tuple[list[str], str | None]:
        """兼容整批查询，调用方指定页数上限时仅在读完全部页后返回游标。"""
        _, history_id = self.get_profile()
        ids: dict[str, None] = {}
        page_token = None
        page_count = 0
        while max_pages is None or page_count < max(1, max_pages):
            page = self.list_inbox_message_ids_page(
                since_date, page_token=page_token, page_size=page_size
            )
            ids.update(dict.fromkeys(page.message_ids))
            page_count += 1
            page_token = page.next_page_token
            if not page_token:
                return list(ids), history_id
        return list(ids), None

    def list_history_added_message_ids(
        self, start_history_id: str, *, max_pages: int | None = None
    ) -> tuple[list[str], str | None, bool]:
        """兼容整批历史查询，截断时保留原起点，404 时仍通知调用方对账。"""
        ids: dict[str, None] = {}
        page_token = None
        page_count = 0
        while max_pages is None or page_count < max(1, max_pages):
            page = self.list_history_added_message_ids_page(
                start_history_id, page_token=page_token
            )
            if page is None:
                return [], None, True
            ids.update(dict.fromkeys(page.message_ids))
            page_count += 1
            page_token = page.next_page_token
            if not page_token:
                return list(ids), page.history_id or start_history_id, False
        return list(ids), start_history_id, False

    def fetch_raw_message(self, gmail_id: str) -> GmailRawMessage | None:
        """按 format=raw 获取单封邮件原始 RFC 2822 字节流；远端已删（404）返回 None。"""
        resp = self._request(
            "GET",
            f"/users/me/messages/{gmail_id}",
            params={"format": "raw"},
            allow_404=True,
        )
        if resp.status_code == 404:
            return None
        data = resp.json()
        raw_b64 = data.get("raw")
        if not isinstance(raw_b64, str) or not raw_b64.strip():
            raise ExternalServiceError(
                "Gmail 响应缺少原始邮件内容", code="gmail_api_decode_failed", status_code=502
            )
        try:
            raw_bytes = _decode_base64url(raw_b64)
        except Exception as exc:
            raise ExternalServiceError(
                "解码 Gmail 原始邮件内容失败",
                code="gmail_api_decode_failed",
                status_code=502,
            ) from exc
        raw_labels = data.get("labelIds") or []
        labels = tuple(str(label) for label in raw_labels if isinstance(label, str))
        return GmailRawMessage(
            gmail_id=gmail_id,
            raw_bytes=raw_bytes,
            label_ids=labels,
            internal_date=_parse_gmail_internal_date(data.get("internalDate")),
        )

    def trash_message(self, gmail_id: str) -> bool:
        """将指定 Gmail 邮件移入远端垃圾箱（仅在人工二次确认删信审批后显式调用）。"""
        resp = self._request(
            "POST",
            f"/users/me/messages/{gmail_id}/trash",
            allow_404=True,
            unknown_outcome_code="gmail_trash_outcome_unknown",
        )
        return resp.status_code != 404


class GmailApiSender(_GmailHttpBase, MailSender):
    """基于 Gmail REST API（users.messages.send）的安全发信器，复用 RFC 5322 MIME 组装与校验。"""

    def send_message(self, message: OutboundEmailMessage) -> SentMailReceipt:
        """校验邮件头并组装标准 UTF-8 MIME 后，经 Gmail REST API 发送。"""
        mime_msg, msg_id, _envelope_rcpts = build_mime_email(message)
        raw_encoded = _encode_base64url(mime_msg.as_bytes())
        self._request(
            "POST",
            "/users/me/messages/send",
            json_body={"raw": raw_encoded},
            unknown_outcome_code="gmail_send_outcome_unknown",
        )
        return SentMailReceipt(internet_message_id=msg_id)
