from email import message_from_bytes
from email.header import decode_header
import smtplib

import pytest

from app.core.config import Settings
from app.core.exceptions import AppError, ExternalServiceError
from app.providers.base import OutboundEmailMessage
from app.providers.factory import build_mail_sender
from app.providers.smtp_qq import QQSmtpProvider, build_mime_email
from app.shared.constants import APPROVAL_ACTION_TYPES


def _decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts = decode_header(raw_val)
    out = []
    for data, enc in parts:
        if isinstance(data, bytes):
            out.append(data.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(str(data))
    return "".join(out)


def test_smtp_settings_and_constants():
    """验证 M3 QQ SMTP 配置默认值与审批动作常量完整。"""
    settings = Settings(_env_file=None)
    assert settings.qq_smtp_host == "smtp.qq.com"
    assert settings.qq_smtp_port == 465
    assert settings.smtp_timeout_seconds == 20.0
    assert APPROVAL_ACTION_TYPES == ("send_mail", "delete_mail")


def test_build_mime_email_utf8_headers_and_thread_preservation():
    """验证 UTF-8 中文主题/正文 MIME 组装、线程头保持与收件人去重。"""
    outbound = OutboundEmailMessage(
        from_email="owner@qq.com",
        to_recipients=("张三 <zhangsan@example.com>", "lisi@example.com"),
        cc_recipients=("Lisi <lisi@example.com>", "wangwu@example.com"),
        subject="Re: 项目里程碑评审安排",
        body_text="各位好，评审材料已更新，请查收确认。",
        in_reply_to="<orig-msg-001@qq.com>",
        references=("<root-msg@qq.com>", "<orig-msg-001@qq.com>"),
    )
    mime_msg, msg_id, envelope_rcpts = build_mime_email(outbound)

    assert msg_id.startswith("<") and msg_id.endswith(">")
    assert envelope_rcpts == [
        "zhangsan@example.com",
        "lisi@example.com",
        "wangwu@example.com",
    ]

    parsed = message_from_bytes(mime_msg.as_bytes())
    assert _decode_mime_header(parsed["Subject"]) == "Re: 项目里程碑评审安排"
    assert parsed["In-Reply-To"] == "<orig-msg-001@qq.com>"
    assert parsed["References"] == "<root-msg@qq.com> <orig-msg-001@qq.com>"
    body = parsed.get_payload(decode=True).decode("utf-8")
    assert "评审材料已更新" in body


def test_build_mime_email_rejects_crlf_header_injection_and_invalid_recipients():
    """安全红线：拒绝含 CRLF 换行符的邮件头注入或无效收件人。"""
    with pytest.raises(AppError) as exc_crlf:
        build_mime_email(
            OutboundEmailMessage(
                from_email="owner@qq.com",
                to_recipients=("victim@example.com",),
                subject="正常主题\r\nBcc: attacker@evil.com",
                body_text="正文",
            )
        )
    assert exc_crlf.value.code == "invalid_mail_header"

    with pytest.raises(AppError) as exc_rcpt:
        build_mime_email(
            OutboundEmailMessage(
                from_email="owner@qq.com",
                to_recipients=("not-an-email",),
                subject="测试",
                body_text="正文",
            )
        )
    assert exc_rcpt.value.code == "invalid_recipients"


def test_build_mime_handles_comma_display_name_unicode_separators_and_malformed_domains():
    """Important 回归：兼容含逗号展示名、拦截 Unicode 行分隔符/畸形域名/非 ASCII Message-ID，且 connect 未知异常不泄漏连接。"""
    # 1. 站内解析出的未加引号逗号展示名应能被规范加引号组装
    mime_msg, _, rcpts = build_mime_email(
        OutboundEmailMessage(
            from_email="owner@qq.com",
            to_recipients=("Amazon.com, Inc. <auto-confirm@amazon.com>",),
            subject="Re: Order",
            body_text="Thanks",
        )
    )
    assert rcpts == ["auto-confirm@amazon.com"]
    assert mime_msg.as_bytes()

    # 2. Unicode 行分隔符（如 \u2028 / \x85）必须返回 400 invalid_mail_header 而非 500 ValueError
    with pytest.raises(AppError) as exc_uni:
        build_mime_email(
            OutboundEmailMessage(
                from_email="owner@qq.com",
                to_recipients=("user@example.com",),
                subject="标题\u2028注入",
                body_text="正文",
            )
        )
    assert exc_uni.value.code == "invalid_mail_header"

    # 3. 畸形域名（尾点、连续点）必须返回 400 invalid_recipients
    for bad_rcpt in ("a@b.com.", "a@b..com", "a@.b.com", "Group: a@b.com;"):
        with pytest.raises(AppError) as exc_dom:
            build_mime_email(
                OutboundEmailMessage(
                    from_email="owner@qq.com",
                    to_recipients=(bad_rcpt,),
                    subject="测试",
                    body_text="正文",
                )
            )
        assert exc_dom.value.code == "invalid_recipients"

    # 4. 非 ASCII In-Reply-To 必须在 build_mime_email 阶段即报 400 invalid_mail_header
    with pytest.raises(AppError) as exc_msgid:
        build_mime_email(
            OutboundEmailMessage(
                from_email="owner@qq.com",
                to_recipients=("user@example.com",),
                subject="测试",
                body_text="正文",
                in_reply_to="<中文@example.com>",
            )
        )
    assert exc_msgid.value.code == "invalid_mail_header"

    # 5. connect() 遇到非 SMTPException（如 RuntimeError）也必须关闭底层连接
    closed = []

    class WeirdFailSmtp:
        def __init__(self, **kwargs) -> None:
            pass

        def login(self, user: str, password: str) -> None:
            raise RuntimeError("unexpected codec error")

        def quit(self) -> None:
            closed.append(True)

    prov = QQSmtpProvider("owner@qq.com", "secret1234567890", smtp_factory=WeirdFailSmtp)
    with pytest.raises(RuntimeError):
        prov.connect()
    assert len(closed) == 1


def test_qq_smtp_provider_send_success_and_auth_failure_redacts_secret():
    """验证 QQSmtpProvider SSL 发送闭环，且认证报错时绝不回显 16 位授权码且关闭连接。"""
    sent_records: list[tuple[str, list[str], bytes]] = []
    closed_flags: list[bool] = []

    class FakeSmtpSSL:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            self.host = host
            self.port = port
            self.timeout = timeout
            self.logged_in = False

        def login(self, user: str, password: str) -> None:
            if password == "badcode1234567890":
                raise smtplib.SMTPAuthenticationError(
                    535, f"Auth failed for secret {password}".encode("utf-8")
                )
            self.logged_in = True

        def sendmail(
            self, from_addr: str, to_addrs: list[str], msg_bytes: bytes
        ) -> dict:
            assert self.logged_in is True
            sent_records.append((from_addr, to_addrs, msg_bytes))
            return {}

        def quit(self) -> None:
            closed_flags.append(True)

    # 1. 成功发送与工厂函数校验
    sender_from_factory = build_mail_sender(
        "imap_qq", "owner@qq.com", "goodcode12345678"
    )
    assert isinstance(sender_from_factory, QQSmtpProvider)

    provider = QQSmtpProvider(
        "owner@qq.com",
        "goodcode12345678",
        smtp_factory=FakeSmtpSSL,
    )
    with provider:
        receipt = provider.send_message(
            OutboundEmailMessage(
                from_email="owner@qq.com",
                to_recipients=("target@example.com",),
                subject="问候",
                body_text="你好！",
            )
        )
    assert receipt.internet_message_id.startswith("<")
    assert len(sent_records) == 1
    assert sent_records[0][0] == "owner@qq.com"
    assert sent_records[0][1] == ["target@example.com"]
    assert len(closed_flags) == 1

    # 2. 认证失败：不得回显授权码，且底层连接被安全关闭
    bad_secret = "badcode1234567890"
    bad_provider = QQSmtpProvider(
        "owner@qq.com",
        bad_secret,
        smtp_factory=FakeSmtpSSL,
    )
    with pytest.raises(ExternalServiceError) as exc_auth:
        with bad_provider:
            pass
    assert exc_auth.value.code == "smtp_auth_failed"
    assert bad_secret not in exc_auth.value.message
    assert len(closed_flags) == 2
