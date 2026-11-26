"""QQ 邮箱 SMTP 安全发信实现（smtp.qq.com:465 SSL + 16 位授权码）。

负责将业务层确认后的 OutboundEmailMessage 组装为符合 RFC 5322 的 UTF-8 MIME 邮件，
拦截 CRLF 邮件头注入与非法地址，并在异常或取消时安全释放连接且零回显授权码。
"""

from collections.abc import Callable, Sequence
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
import re
import smtplib
from typing import Any

from app.core.config import get_settings
from app.core.exceptions import AppError, ExternalServiceError
from app.providers.base import MailSender, OutboundEmailMessage, SentMailReceipt

_SIMPLE_EMAIL_RE = re.compile(r"^[^@\s<>\",;:]+@[^@\s<>\",;:]+\.[^@\s<>\",;:]+$")


def _ensure_no_crlf(field_name: str, value: str) -> str:
    """严格禁止邮件头字段出现 CR/LF 字符，防止邮件头注入攻击。"""
    if "\r" in value or "\n" in value:
        raise AppError(
            f"邮件头字段 {field_name} 包含非法换行符",
            code="invalid_mail_header",
            status_code=400,
        )
    return value.strip()


def _parse_and_validate_recipients(
    raw_items: Sequence[str], *, field_name: str
) -> tuple[list[str], list[str]]:
    """校验收件人列表并返回（展示头列表, 纯邮箱地址列表）。"""
    formatted_headers: list[str] = []
    envelope_addrs: list[str] = []

    for raw in raw_items:
        cleaned = _ensure_no_crlf(field_name, raw or "")
        if not cleaned:
            continue
        _, addr = parseaddr(cleaned)
        email_addr = addr.strip().lower()
        if not _SIMPLE_EMAIL_RE.match(email_addr):
            raise AppError(
                f"收件人地址格式不正确: {cleaned}",
                code="invalid_recipients",
                status_code=400,
            )
        formatted_headers.append(cleaned)
        envelope_addrs.append(email_addr)

    return formatted_headers, envelope_addrs


def build_mime_email(
    outbound: OutboundEmailMessage,
) -> tuple[EmailMessage, str, list[str]]:
    """组装标准 UTF-8 纯文本 MIME 邮件，返回 (EmailMessage, message_id, 去重后信封收件人列表)。"""
    from_clean = _ensure_no_crlf("From", outbound.from_email)
    _, from_addr = parseaddr(from_clean)
    sender_addr = from_addr.strip().lower()
    if not _SIMPLE_EMAIL_RE.match(sender_addr):
        raise AppError(
            "发件人邮箱地址格式不正确",
            code="invalid_sender",
            status_code=400,
        )

    to_headers, to_addrs = _parse_and_validate_recipients(
        outbound.to_recipients, field_name="To"
    )
    cc_headers, cc_addrs = _parse_and_validate_recipients(
        outbound.cc_recipients, field_name="Cc"
    )
    if not to_addrs:
        raise AppError(
            "至少需要填写一位有效收件人（To）",
            code="invalid_recipients",
            status_code=400,
        )

    dedup_envelope: list[str] = []
    seen_rcpts: set[str] = set()
    for addr in [*to_addrs, *cc_addrs]:
        if addr not in seen_rcpts:
            seen_rcpts.add(addr)
            dedup_envelope.append(addr)

    subject_clean = _ensure_no_crlf("Subject", outbound.subject or "")
    domain_part = sender_addr.split("@", 1)[1]
    msg_id = make_msgid(domain=domain_part)

    msg = EmailMessage()
    msg["From"] = from_clean
    msg["To"] = ", ".join(to_headers)
    if cc_headers:
        msg["Cc"] = ", ".join(cc_headers)
    msg["Subject"] = subject_clean
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = msg_id

    if outbound.in_reply_to:
        in_reply_clean = _ensure_no_crlf("In-Reply-To", outbound.in_reply_to)
        if in_reply_clean:
            msg["In-Reply-To"] = in_reply_clean

    if outbound.references:
        refs_clean = [
            _ensure_no_crlf("References", ref)
            for ref in outbound.references
            if (ref or "").strip()
        ]
        if refs_clean:
            msg["References"] = " ".join(refs_clean)

    msg.set_content(outbound.body_text or "", subtype="plain", charset="utf-8")
    return msg, msg_id, dedup_envelope


class QQSmtpProvider(MailSender):
    """QQ 邮箱 SMTP_SSL 协议发送实现（默认 smtp.qq.com:465）。"""

    def __init__(
        self,
        email_address: str,
        auth_code: str,
        *,
        host: str | None = None,
        port: int | None = None,
        timeout_seconds: float | None = None,
        smtp_factory: Callable[..., Any] | None = None,
    ) -> None:
        settings = get_settings()
        self.email_address = email_address.strip()
        self._auth_code = auth_code.strip()
        self.host = host or settings.qq_smtp_host
        self.port = port or settings.qq_smtp_port
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.smtp_timeout_seconds
        )
        self._smtp_factory = smtp_factory or smtplib.SMTP_SSL
        self._client: Any | None = None

    @staticmethod
    def _safe_close(client: Any | None) -> None:
        if client is None:
            return
        try:
            client.quit()
        except Exception:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def connect(self) -> None:
        """建立 SSL 连接并登录 QQ SMTP，失败时确保释放连接且绝不暴露授权码。"""
        if self._client is not None:
            return
        client = None
        try:
            client = self._smtp_factory(
                host=self.host,
                port=self.port,
                timeout=self.timeout_seconds,
            )
            client.login(self.email_address, self._auth_code)
            self._client = client
        except smtplib.SMTPAuthenticationError as exc:
            self._safe_close(client)
            raise ExternalServiceError(
                "QQ 邮箱 SMTP 认证失败，请检查账户 SMTP 服务开关与 16 位授权码是否有效",
                code="smtp_auth_failed",
                status_code=400,
            ) from exc
        except (smtplib.SMTPException, OSError, TimeoutError) as exc:
            self._safe_close(client)
            raise ExternalServiceError(
                "连接 QQ 邮箱 SMTP 服务器失败或超时，请稍后重试",
                code="smtp_connection_failed",
                status_code=502,
            ) from exc

    def close(self) -> None:
        """关闭 SMTP 会话。"""
        client, self._client = self._client, None
        self._safe_close(client)

    def send_message(self, message: OutboundEmailMessage) -> SentMailReceipt:
        """组装 MIME 并通过已认证的 SMTP_SSL 通道发出邮件。"""
        mime_msg, msg_id, envelope_rcpts = build_mime_email(message)
        if self._client is None:
            self.connect()
        assert self._client is not None

        try:
            refused = self._client.sendmail(
                self.email_address,
                envelope_rcpts,
                mime_msg.as_bytes(),
            )
        except (smtplib.SMTPException, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                "QQ 邮箱 SMTP 发送邮件失败，请稍后重试",
                code="smtp_send_failed",
                status_code=502,
            ) from exc

        if refused:
            raise ExternalServiceError(
                "部分或全部收件人被 SMTP 服务器拒收",
                code="smtp_recipients_refused",
                status_code=502,
            )
        return SentMailReceipt(internet_message_id=msg_id)
