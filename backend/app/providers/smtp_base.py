"""通用 SMTP 安全发信基类与 RFC 5322 UTF-8 MIME 组装器。

负责将业务层人工确认后的 OutboundEmailMessage 组装为符合 RFC 5322 的 UTF-8 MIME 邮件，
严格拦截 CRLF/Unicode 行分隔符头注入与非法地址；支持 SSL 直连（465）与 STARTTLS（587），
两种模式均强制开启 TLS 证书链与主机名校验，并在异常或取消时释放连接且零回显凭据。
"""

from collections.abc import Callable, Sequence
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid, parseaddr
import inspect
import re
import smtplib
import ssl
from typing import Any

from app.core.config import get_settings
from app.core.exceptions import AppError, ExternalServiceError
from app.providers.base import MailSender, OutboundEmailMessage, SentMailReceipt

_STRICT_EMAIL_RE = re.compile(
    r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
    r"[A-Za-z]{2,}$"
)
_LINE_BREAK_RE = re.compile(r"[\r\n\x00\x0b\x0c\x85\u2028\u2029]")
_TRAILING_ANGLE_RE = re.compile(r"^(.*?)<([^<>\s@]+@[^<>\s@]+)>\s*$")
_MSGID_ASCII_RE = re.compile(r"^<[\x21-\x3d\x3f-\x7e]+>$")


def _ensure_no_crlf(field_name: str, value: str) -> str:
    """严格禁止邮件头字段出现 CR/LF/NUL 及 Unicode 行分隔符，防止邮件头注入与 500 编码崩溃。"""
    if _LINE_BREAK_RE.search(value):
        raise AppError(
            f"邮件头字段 {field_name} 包含非法换行或控制字符",
            code="invalid_mail_header",
            status_code=400,
        )
    return value.strip()


def _parse_single_recipient(cleaned: str) -> tuple[str, str]:
    """解析单个收件人项，兼容含英文逗号的展示名并严格拒绝组语法、多地址与畸形域名。"""
    if ";" in cleaned:
        raise AppError(
            f"收件人地址不支持组语法或分号: {cleaned}",
            code="invalid_recipients",
            status_code=400,
        )

    m = _TRAILING_ANGLE_RE.match(cleaned)
    if m:
        raw_display = m.group(1).strip()
        email_addr = m.group(2).strip().lower()
        if raw_display.startswith('"') and raw_display.endswith('"') and len(raw_display) >= 2:
            raw_display = raw_display[1:-1].replace('\\"', '"').strip()
        # 拒绝尖括号前混入第二个邮箱（如 "a@b.com, <c@d.com>"）
        if "@" in raw_display or "<" in raw_display or ">" in raw_display:
            raise AppError(
                f"单个收件人项包含多个地址或非法符号: {cleaned}",
                code="invalid_recipients",
                status_code=400,
            )
        if not _STRICT_EMAIL_RE.match(email_addr) or ".." in email_addr:
            raise AppError(
                f"收件人地址格式不正确: {cleaned}",
                code="invalid_recipients",
                status_code=400,
            )
        header_val = (
            formataddr((raw_display, email_addr)) if raw_display else email_addr
        )
        return header_val, email_addr

    # 无尖括号场景：拒绝逗号并按纯邮箱校验
    if "," in cleaned or "<" in cleaned or ">" in cleaned:
        raise AppError(
            f"收件人地址格式不正确: {cleaned}",
            code="invalid_recipients",
            status_code=400,
        )
    _, parsed_addr = parseaddr(cleaned)
    email_addr = parsed_addr.strip().lower()
    if (
        email_addr != cleaned.lower()
        or not _STRICT_EMAIL_RE.match(email_addr)
        or ".." in email_addr
    ):
        raise AppError(
            f"收件人地址格式不正确: {cleaned}",
            code="invalid_recipients",
            status_code=400,
        )
    return email_addr, email_addr


def _parse_and_validate_recipients(
    raw_items: Sequence[str], *, field_name: str
) -> tuple[list[str], list[str]]:
    """校验收件人列表并返回（规范化展示头列表, 纯邮箱地址列表）。"""
    formatted_headers: list[str] = []
    envelope_addrs: list[str] = []

    for raw in raw_items:
        cleaned = _ensure_no_crlf(field_name, raw or "")
        if not cleaned:
            continue
        header_val, email_addr = _parse_single_recipient(cleaned)
        formatted_headers.append(header_val)
        envelope_addrs.append(email_addr)

    return formatted_headers, envelope_addrs


def _validate_ascii_msgid(field_name: str, value: str) -> str:
    cleaned = _ensure_no_crlf(field_name, value)
    if not cleaned.isascii() or not _MSGID_ASCII_RE.match(cleaned):
        raise AppError(
            f"{field_name} 必须为合法 ASCII Message-ID 格式",
            code="invalid_mail_header",
            status_code=400,
        )
    return cleaned


def build_mime_email(
    outbound: OutboundEmailMessage,
) -> tuple[EmailMessage, str, list[str]]:
    """组装标准 UTF-8 纯文本 MIME 邮件，返回 (EmailMessage, message_id, 去重后信封收件人列表)。"""
    from_clean = _ensure_no_crlf("From", outbound.from_email)
    from_header, sender_addr = _parse_single_recipient(from_clean)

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
    msg["From"] = from_header
    msg["To"] = ", ".join(to_headers)
    if cc_headers:
        msg["Cc"] = ", ".join(cc_headers)
    msg["Subject"] = subject_clean
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = msg_id

    if outbound.in_reply_to and outbound.in_reply_to.strip():
        msg["In-Reply-To"] = _validate_ascii_msgid(
            "In-Reply-To", outbound.in_reply_to
        )

    if outbound.references:
        refs_clean = [
            _validate_ascii_msgid("References", ref)
            for ref in outbound.references
            if (ref or "").strip()
        ]
        if refs_clean:
            msg["References"] = " ".join(refs_clean)

    msg.set_content(outbound.body_text or "", subtype="plain", charset="utf-8")

    # 预执行字节流编码检查，确保任何潜在头编码异常在创建审批阶段即以 400 拦截
    try:
        msg.as_bytes()
    except (ValueError, UnicodeEncodeError) as exc:
        raise AppError(
            "邮件头包含无法编码的非法字符",
            code="invalid_mail_header",
            status_code=400,
        ) from None

    return msg, msg_id, dedup_envelope


class GenericSmtpProvider(MailSender):
    """通用 SMTP 安全发信基类（支持 465 SSL 与 587 STARTTLS，强制 TLS 证书与主机名校验）。"""

    def __init__(
        self,
        email_address: str,
        auth_code: str,
        *,
        host: str,
        port: int = 465,
        use_starttls: bool = False,
        timeout_seconds: float | None = None,
        smtp_factory: Callable[..., Any] | None = None,
        ssl_context: ssl.SSLContext | None = None,
        provider_label: str = "SMTP 邮箱",
        auth_error_message: str | None = None,
        connection_error_message: str | None = None,
        send_error_message: str | None = None,
    ) -> None:
        settings = get_settings()
        self.email_address = email_address.strip()
        self._auth_code = auth_code.strip()
        self.host = host
        self.port = port
        self.use_starttls = use_starttls
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.smtp_timeout_seconds
        )
        if smtp_factory is not None:
            self._smtp_factory = smtp_factory
        else:
            self._smtp_factory = smtplib.SMTP if use_starttls else smtplib.SMTP_SSL
        self._ssl_context = (
            ssl_context
            if ssl_context is not None
            else ssl.create_default_context()
        )
        self._provider_label = provider_label
        self._auth_error_message = auth_error_message or (
            f"{provider_label} SMTP 认证失败，请检查账户 SMTP 服务开关与授权凭据是否有效"
        )
        self._connection_error_message = connection_error_message or (
            f"连接 {provider_label} SMTP 服务器失败或超时，请稍后重试"
        )
        self._send_error_message = send_error_message or (
            f"{provider_label} SMTP 发送邮件失败，请稍后重试"
        )
        self._client: Any | None = None

    @staticmethod
    def _factory_accepts_ssl_context(factory: Callable[..., Any]) -> bool:
        """判断 smtp_factory 是否支持 context 关键字参数，仅在旧版严格三参测试桩下回退。"""
        try:
            sig = inspect.signature(factory)
        except (TypeError, ValueError):
            return True
        if "context" in sig.parameters:
            return True
        return any(
            param.kind == inspect.Parameter.VAR_KEYWORD
            for param in sig.parameters.values()
        )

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
        """建立严格校验 TLS 证书与主机名的 SMTP 连接并完成认证，失败时释放连接且绝不回显凭据。"""
        if self._client is not None:
            return
        client = None
        try:
            factory_kwargs: dict[str, Any] = {
                "host": self.host,
                "port": self.port,
                "timeout": self.timeout_seconds,
            }
            if not self.use_starttls and self._factory_accepts_ssl_context(
                self._smtp_factory
            ):
                factory_kwargs["context"] = self._ssl_context
            client = self._smtp_factory(**factory_kwargs)
            if self.use_starttls:
                client.ehlo()
                client.starttls(context=self._ssl_context)
                client.ehlo()
            client.login(self.email_address, self._auth_code)
            self._client = client
        except smtplib.SMTPAuthenticationError:
            self._safe_close(client)
            raise ExternalServiceError(
                self._auth_error_message,
                code="smtp_auth_failed",
                status_code=400,
            ) from None
        except (smtplib.SMTPException, ssl.SSLError, OSError, TimeoutError):
            self._safe_close(client)
            raise ExternalServiceError(
                self._connection_error_message,
                code="smtp_connection_failed",
                status_code=502,
            ) from None
        except BaseException:
            self._safe_close(client)
            raise

    def close(self) -> None:
        """关闭 SMTP 会话。"""
        client, self._client = self._client, None
        self._safe_close(client)

    def send_message(self, message: OutboundEmailMessage) -> SentMailReceipt:
        """组装 MIME 并通过已认证的加密 SMTP 通道发出邮件。"""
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
        except (smtplib.SMTPException, OSError, TimeoutError):
            raise ExternalServiceError(
                self._send_error_message,
                code="smtp_send_failed",
                status_code=502,
            ) from None

        if refused:
            raise ExternalServiceError(
                "部分收件人被 SMTP 服务器拒收，其余有效地址可能已投递，请核实收件人列表",
                code="smtp_recipients_refused",
                status_code=502,
            )
        return SentMailReceipt(internet_message_id=msg_id)
