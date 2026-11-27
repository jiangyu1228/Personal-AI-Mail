from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email import message_from_bytes
from email.header import decode_header
import ipaddress
from pathlib import Path
import smtplib
import socket
import ssl
import threading

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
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
        def __init__(
            self,
            host: str,
            port: int,
            timeout: float,
            context: ssl.SSLContext | None = None,
        ) -> None:
            self.host = host
            self.port = port
            self.timeout = timeout
            self.context = context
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


def _write_test_tls_pki(tmp_path: Path) -> dict[str, Path]:
    """在临时目录生成自签名不可信证书与测试根 CA 签发的主机名不匹配证书（纯内存/本地文件，不依赖外部 openssl）。"""
    now = datetime.now(UTC)
    valid_from = now - timedelta(hours=1)
    valid_to = now + timedelta(days=1)

    # 1. 自签名不可信服务端证书（SAN 含 127.0.0.1，仅因未受信任根签发而应被拒绝）
    untrusted_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    untrusted_subject = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")]
    )
    untrusted_cert = (
        x509.CertificateBuilder()
        .subject_name(untrusted_subject)
        .issuer_name(untrusted_subject)
        .public_key(untrusted_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_to)
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None), critical=True
        )
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.DNSName("localhost"),
                ]
            ),
            critical=False,
        )
        .sign(untrusted_key, hashes.SHA256())
    )
    untrusted_cert_path = tmp_path / "untrusted_cert.pem"
    untrusted_key_path = tmp_path / "untrusted_key.pem"
    untrusted_cert_path.write_bytes(
        untrusted_cert.public_bytes(serialization.Encoding.PEM)
    )
    untrusted_key_path.write_bytes(
        untrusted_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )

    # 2. 受信任测试根 CA + 签发给 smtp.qq.com 的服务端证书（连接 127.0.0.1 时应触发主机名/IP 不匹配）
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_subject = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "Personal AI Mail Test Root CA")]
    )
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_subject)
        .issuer_name(ca_subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_to)
        .add_extension(
            x509.BasicConstraints(ca=True, path_length=None), critical=True
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_subject = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "smtp.qq.com")]
    )
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_subject)
        .issuer_name(ca_subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(valid_from)
        .not_valid_after(valid_to)
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None), critical=True
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("smtp.qq.com")]),
            critical=False,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_cert_path = tmp_path / "ca_cert.pem"
    mismatch_cert_path = tmp_path / "mismatch_leaf_cert.pem"
    mismatch_key_path = tmp_path / "mismatch_leaf_key.pem"
    ca_cert_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    mismatch_cert_path.write_bytes(leaf_cert.public_bytes(serialization.Encoding.PEM))
    mismatch_key_path.write_bytes(
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return {
        "untrusted_cert": untrusted_cert_path,
        "untrusted_key": untrusted_key_path,
        "ca_cert": ca_cert_path,
        "mismatch_cert": mismatch_cert_path,
        "mismatch_key": mismatch_key_path,
    }


@contextmanager
def _local_tls_smtp_server(cert_path: Path, key_path: Path):
    """在本地 127.0.0.1:0 启动单次握手的后台 TLS 假 SMTP 服务，记录是否收到 AUTH 登录指令。"""
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(5.0)
    port = listener.getsockname()[1]
    state: dict[str, object] = {
        "handshake_succeeded": False,
        "auth_received": False,
        "commands": [],
    }

    def _serve_once() -> None:
        try:
            raw_conn, _ = listener.accept()
        except OSError:
            return
        with raw_conn:
            raw_conn.settimeout(3.0)
            try:
                with server_ctx.wrap_socket(raw_conn, server_side=True) as tls_conn:
                    state["handshake_succeeded"] = True
                    tls_conn.sendall(b"220 smtp.qq.com ESMTP Fake Ready\r\n")
                    while True:
                        chunk = tls_conn.recv(1024)
                        if not chunk:
                            break
                        line = chunk.decode("utf-8", errors="replace").strip()
                        assert isinstance(state["commands"], list)
                        state["commands"].append(line)
                        upper = line.upper()
                        if upper.startswith(("EHLO", "HELO")):
                            tls_conn.sendall(
                                b"250-smtp.qq.com\r\n250 AUTH PLAIN LOGIN\r\n"
                            )
                        elif upper.startswith("AUTH"):
                            state["auth_received"] = True
                            tls_conn.sendall(
                                b"235 2.7.0 Authentication successful\r\n"
                            )
                        elif upper.startswith("QUIT"):
                            tls_conn.sendall(b"221 2.0.0 Bye\r\n")
                            break
                        else:
                            tls_conn.sendall(b"250 OK\r\n")
            except (ssl.SSLError, OSError):
                # 客户端在 TLS 握手阶段拒绝不可信/错主机名证书并断开连接属于预期路径
                pass

    worker = threading.Thread(target=_serve_once, daemon=True)
    worker.start()
    try:
        yield port, state
    finally:
        listener.close()
        worker.join(timeout=3.0)


def test_smtp_connect_passes_verified_ssl_context():
    """验证 QQSmtpProvider.connect() 默认向 smtp_factory 传入开启证书与主机名校验的 SSLContext，并支持显式注入与三参桩兼容。"""
    captured_contexts: list[ssl.SSLContext | None] = []

    class CapturingSmtpSSL:
        def __init__(
            self,
            host: str,
            port: int,
            timeout: float,
            context: ssl.SSLContext | None = None,
        ) -> None:
            captured_contexts.append(context)

        def login(self, user: str, password: str) -> None:
            return None

        def quit(self) -> None:
            return None

    provider = QQSmtpProvider(
        "owner@qq.com",
        "goodcode12345678",
        smtp_factory=CapturingSmtpSSL,
    )
    with provider:
        provider.connect()

    assert len(captured_contexts) == 1
    default_ctx = captured_contexts[0]
    assert isinstance(default_ctx, ssl.SSLContext)
    assert default_ctx.check_hostname is True
    assert default_ctx.verify_mode == ssl.CERT_REQUIRED

    # 显式传入自定义 ssl_context 时原样透传
    custom_ctx = ssl.create_default_context()
    provider_custom = QQSmtpProvider(
        "owner@qq.com",
        "goodcode12345678",
        smtp_factory=CapturingSmtpSSL,
        ssl_context=custom_ctx,
    )
    with provider_custom:
        provider_custom.connect()

    assert len(captured_contexts) == 2
    assert captured_contexts[1] is custom_ctx

    # 严格三参数旧版测试桩（不含 context 与 **kwargs）仍可兼容降级调用
    legacy_calls: list[tuple[str, int, float]] = []

    class LegacyThreeArgSmtp:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            legacy_calls.append((host, port, timeout))

        def login(self, user: str, password: str) -> None:
            return None

        def quit(self) -> None:
            return None

    provider_legacy = QQSmtpProvider(
        "owner@qq.com",
        "goodcode12345678",
        smtp_factory=LegacyThreeArgSmtp,
    )
    with provider_legacy:
        provider_legacy.connect()
    assert len(legacy_calls) == 1


def test_smtp_rejects_untrusted_certificate_and_hostname_mismatch(tmp_path: Path):
    """安全红线：真实 SMTP_SSL 连接遇到自签名不可信证书或受信任 CA 但主机名不匹配证书时，必须在 login 前拒绝连接且零回显授权码。"""
    pki = _write_test_tls_pki(tmp_path)
    secret_code = "qqsecret98765432"

    # 1. 自签名不可信证书：默认 SSLContext 必须在握手阶段即抛 smtp_connection_failed，绝不发送 AUTH 凭据
    with _local_tls_smtp_server(
        pki["untrusted_cert"], pki["untrusted_key"]
    ) as (port_untrusted, state_untrusted):
        provider_untrusted = QQSmtpProvider(
            "owner@qq.com",
            secret_code,
            host="127.0.0.1",
            port=port_untrusted,
            timeout_seconds=5.0,
        )
        try:
            with pytest.raises(ExternalServiceError) as exc_untrusted:
                provider_untrusted.connect()
        finally:
            provider_untrusted.close()

    assert exc_untrusted.value.code == "smtp_connection_failed"
    assert exc_untrusted.value.status_code == 502
    assert secret_code not in exc_untrusted.value.message
    assert secret_code not in str(exc_untrusted.value)
    assert state_untrusted["auth_received"] is False

    # 2. 受信任 CA 签发但主机名不匹配（证书 SAN 为 smtp.qq.com，实际连接 127.0.0.1）：必须在 login 前因主机名校验失败拒绝连接
    trusted_ca_ctx = ssl.create_default_context(cafile=str(pki["ca_cert"]))
    assert trusted_ca_ctx.check_hostname is True
    assert trusted_ca_ctx.verify_mode == ssl.CERT_REQUIRED

    # 预验证同一套 CA + 证书在 server_hostname="smtp.qq.com" 时可正常完成 TLS 握手，证明证书链本身有效
    with _local_tls_smtp_server(
        pki["mismatch_cert"], pki["mismatch_key"]
    ) as (port_valid_host, _):
        with socket.create_connection(
            ("127.0.0.1", port_valid_host), timeout=5.0
        ) as raw_sock:
            with trusted_ca_ctx.wrap_socket(
                raw_sock, server_hostname="smtp.qq.com"
            ) as tls_sock:
                banner = tls_sock.recv(256)
                assert banner.startswith(b"220 ")
                tls_sock.sendall(b"QUIT\r\n")

    with _local_tls_smtp_server(
        pki["mismatch_cert"], pki["mismatch_key"]
    ) as (port_mismatch, state_mismatch):
        provider_mismatch = QQSmtpProvider(
            "owner@qq.com",
            secret_code,
            host="127.0.0.1",
            port=port_mismatch,
            timeout_seconds=5.0,
            ssl_context=trusted_ca_ctx,
        )
        try:
            with pytest.raises(ExternalServiceError) as exc_mismatch:
                provider_mismatch.connect()
        finally:
            provider_mismatch.close()

    assert exc_mismatch.value.code == "smtp_connection_failed"
    assert exc_mismatch.value.status_code == 502
    assert secret_code not in exc_mismatch.value.message
    assert secret_code not in str(exc_mismatch.value)
    assert state_mismatch["auth_received"] is False
