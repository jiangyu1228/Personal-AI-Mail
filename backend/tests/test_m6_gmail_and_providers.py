"""M6.1 协议层重构、CredentialEnvelope 与 Gmail IMAP/SMTP 接入全量单元测试与集成测试。

严格不依赖真实外网：全部 IMAP / SMTP 均采用内存测试桩，验证安全红线、防重规则与向后兼容性。
"""

from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
import smtplib
import ssl
import uuid

from fastapi.testclient import TestClient
from imapclient.exceptions import LoginError
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.accounts.dependencies import get_provider_builder
from app.approvals.schemas import (
    CreateDeleteMailApprovalRequest,
    CreateSendMailApprovalRequest,
)
from app.approvals.service import (
    approve_and_execute,
    create_delete_mail_approval,
    create_send_mail_approval,
)
from app.cli import init_owner
from app.core.config import Settings
from app.core.database import Base, get_db
from app.core.exceptions import AppError, ExternalServiceError
from app.main import app
from app.models.identity import AccountCredential, EmailAccount
from app.models.mail import MailDeletionTombstone, MailFolder, MailMessage
from app.models.sync import SyncRun, SyncState
from app.providers.base import FolderInfo, MailProvider, OutboundEmailMessage
from app.providers.credentials import CredentialEnvelope
from app.providers.factory import build_mail_provider, build_mail_sender
from app.providers.imap_base import GenericImapProvider
from app.providers.imap_gmail import (
    GmailImapProvider,
    is_gmail_excluded_from_default_sync,
    is_noselect_folder,
    should_enable_folder_default_sync,
)
from app.providers.imap_qq import QQImapProvider
from app.providers.smtp_base import GenericSmtpProvider
from app.providers.smtp_gmail import GmailSmtpProvider
from app.providers.smtp_qq import QQSmtpProvider
from app.shared.constants import (
    AUTH_TYPES,
    CREDENTIAL_FORMATS,
    IMAP_MAIL_PROVIDERS,
    MAIL_PROVIDERS,
)
from app.storage.local_disk import LocalDiskStorage
from app.sync.service import create_sync_run, execute_sync_run


class FakeGmailIMAPClient:
    """模拟 Gmail IMAP 服务器行为（含 [Gmail] 容器、All Mail、Trash/Bin、BODY.PEEK[] 与 MOVE）。"""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        use_uid: bool = True,
        ssl: bool = True,
        timeout: float | None = None,
        *,
        fail_login: bool = False,
        raw_folders: list[tuple[tuple[bytes, ...], bytes, str]] | None = None,
        messages_by_folder: dict[str, dict[int, bytes]] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.use_uid = use_uid
        self.ssl = ssl
        self.timeout = timeout
        self.fail_login = fail_login
        self.logged_in = False
        self.logged_out = False
        self.current_folder: str | None = None
        self.last_fetch_items: list[str] | None = None
        self.move_calls: list[tuple[list[int], str]] = []
        self.expunge_calls = 0
        self._raw_folders = raw_folders or [
            ((b"\\HasNoChildren",), b"/", "INBOX"),
            ((b"\\HasChildren", b"\\Noselect"), b"/", "[Gmail]"),
            ((b"\\All", b"\\HasNoChildren"), b"/", "[Gmail]/All Mail"),
            ((b"\\Sent", b"\\HasNoChildren"), b"/", "[Gmail]/Sent Mail"),
            ((b"\\Trash", b"\\HasNoChildren"), b"/", "[Gmail]/Trash"),
            ((b"\\Junk", b"\\HasNoChildren"), b"/", "[Gmail]/Spam"),
            ((b"\\Drafts", b"\\HasNoChildren"), b"/", "[Gmail]/Drafts"),
        ]
        self._messages_by_folder: dict[str, dict[int, bytes]] = (
            {k: dict(v) for k, v in messages_by_folder.items()}
            if messages_by_folder is not None
            else {
                "INBOX": {
                    201: (
                        b"From: Google Team <no-reply@google.com>\r\n"
                        b"To: alice@gmail.com\r\n"
                        b"Subject: Welcome to Gmail IMAP\r\n"
                        b"Date: Sat, 28 Nov 2026 09:00:00 +0000\r\n"
                        b"Message-ID: <gmail-msg-201@google.com>\r\n"
                        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
                        b"Hello from Gmail!"
                    ),
                },
                "[Gmail]/All Mail": {
                    201: (
                        b"From: Google Team <no-reply@google.com>\r\n"
                        b"To: alice@gmail.com\r\n"
                        b"Subject: Welcome to Gmail IMAP\r\n"
                        b"Message-ID: <gmail-msg-201@google.com>\r\n\r\n"
                        b"Duplicate in All Mail"
                    ),
                },
            }
        )

    def login(self, username: str, password: str) -> bytes:
        if self.fail_login:
            raise LoginError(f"AUTHENTICATIONFAILED for {username} secret={password}")
        self.logged_in = True
        return b"OK"

    def logout(self) -> bytes:
        self.logged_out = True
        return b"BYE"

    def has_capability(self, capability: str | bytes) -> bool:
        cap = (
            capability.decode("ascii").upper()
            if isinstance(capability, bytes)
            else str(capability).upper()
        )
        return cap in {"IMAP4REV1", "MOVE", "UIDPLUS"}

    def list_folders(self):
        return list(self._raw_folders)

    def folder_status(self, folder: str, what=None):
        uids = sorted(self._messages_by_folder.get(folder, {}).keys())
        uid_next = (max(uids) + 1) if uids else 1
        return {b"UIDVALIDITY": 1800000001, b"UIDNEXT": uid_next}

    def select_folder(self, folder: str, readonly: bool = False):
        self.current_folder = folder
        return self.folder_status(folder)

    def search(self, criteria="ALL", charset=None):
        assert self.current_folder is not None
        return sorted(self._messages_by_folder.get(self.current_folder, {}).keys())

    def fetch(self, messages, data):
        assert self.current_folder is not None
        self.last_fetch_items = list(data)
        folder_msgs = self._messages_by_folder.get(self.current_folder, {})
        now = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
        out = {}
        for uid in messages:
            if int(uid) in folder_msgs:
                out[int(uid)] = {
                    b"BODY[]": folder_msgs[int(uid)],
                    b"FLAGS": (),
                    b"INTERNALDATE": now,
                }
        return out

    def move(self, messages: list[int], folder: str) -> None:
        assert self.current_folder is not None
        clean = [int(u) for u in messages]
        self.move_calls.append((clean, folder))
        src = self._messages_by_folder.setdefault(self.current_folder, {})
        dst = self._messages_by_folder.setdefault(folder, {})
        for uid in clean:
            if uid in src:
                dst[uid] = src.pop(uid)


def test_m6_settings_constants_and_provider_hierarchy() -> None:
    """验证 M6 配置默认值、服务商常量、通用基类继承关系与工厂路由。"""
    settings = Settings(_env_file=None)
    assert settings.gmail_imap_host == "imap.gmail.com"
    assert settings.gmail_imap_port == 993
    assert settings.gmail_smtp_host == "smtp.gmail.com"
    assert settings.gmail_smtp_port == 465
    assert settings.gmail_smtp_use_starttls is False

    assert MAIL_PROVIDERS == ("imap_qq", "imap_gmail", "gmail_oauth")
    assert IMAP_MAIL_PROVIDERS == ("imap_qq", "imap_gmail")
    assert AUTH_TYPES == ("app_password", "oauth2")
    assert CREDENTIAL_FORMATS == ("raw_secret", "oauth2_json")

    qq_imap = build_mail_provider("imap_qq", "a@qq.com", "1234567890abcdef")
    gmail_imap = build_mail_provider("imap_gmail", "a@gmail.com", "abcdefghijklmnop")
    assert isinstance(qq_imap, QQImapProvider)
    assert isinstance(qq_imap, GenericImapProvider)
    assert isinstance(gmail_imap, GmailImapProvider)
    assert isinstance(gmail_imap, GenericImapProvider)
    assert gmail_imap.host == "imap.gmail.com"
    assert gmail_imap.port == 993

    qq_smtp = build_mail_sender("imap_qq", "a@qq.com", "1234567890abcdef")
    gmail_smtp = build_mail_sender("imap_gmail", "a@gmail.com", "abcdefghijklmnop")
    gmail_smtp_alias = build_mail_sender("smtp_gmail", "a@gmail.com", "abcdefghijklmnop")
    assert isinstance(qq_smtp, QQSmtpProvider)
    assert isinstance(qq_smtp, GenericSmtpProvider)
    assert isinstance(gmail_smtp, GmailSmtpProvider)
    assert isinstance(gmail_smtp, GenericSmtpProvider)
    assert isinstance(gmail_smtp_alias, GmailSmtpProvider)
    assert gmail_smtp.host == "smtp.gmail.com"
    assert gmail_smtp.port == 465
    assert gmail_smtp.use_starttls is False

    with pytest.raises(AppError) as exc_p:
        build_mail_provider("unknown_provider", "a@b.com", "1234567890abcdef")
    assert exc_p.value.code == "unsupported_provider"

    with pytest.raises(AppError) as exc_s:
        build_mail_sender("unknown_provider", "a@b.com", "1234567890abcdef")
    assert exc_s.value.code == "unsupported_sender_provider"


def test_credential_envelope_roundtrip_and_zero_secret_repr() -> None:
    """验证 CredentialEnvelope 对 raw_secret / oauth2_json 加解密及 repr 零明文回显红线。"""
    raw_secret = "abcd1234efgh5678"
    raw_env = CredentialEnvelope.from_raw_secret(raw_secret)
    assert raw_secret not in repr(raw_env)

    ct, ver, fmt, exp = raw_env.to_encrypted()
    assert fmt == "raw_secret"
    assert exp is None
    assert ver >= 1
    assert raw_secret not in ct

    restored_raw = CredentialEnvelope.from_encrypted(ct, credential_format=fmt)
    assert restored_raw.require_raw_secret() == raw_secret

    expires_at = datetime(2026, 12, 1, 10, 30, tzinfo=UTC)
    oauth_env = CredentialEnvelope.from_oauth2_tokens(
        access_token="ya29.super-secret-access",
        refresh_token="1//super-secret-refresh",
        expires_at=expires_at,
        scope="openid email https://www.googleapis.com/auth/gmail.modify",
    )
    assert "super-secret-access" not in repr(oauth_env)
    assert "super-secret-refresh" not in repr(oauth_env)

    o_ct, _, o_fmt, o_exp = oauth_env.to_encrypted()
    assert o_fmt == "oauth2_json"
    assert o_exp == expires_at
    assert "super-secret-access" not in o_ct
    assert "super-secret-refresh" not in o_ct

    restored_oauth = CredentialEnvelope.from_encrypted(
        o_ct, credential_format=o_fmt, token_expires_at=o_exp
    )
    assert restored_oauth.access_token == "ya29.super-secret-access"
    assert restored_oauth.refresh_token == "1//super-secret-refresh"
    assert restored_oauth.expires_at == expires_at
    assert "gmail.modify" in (restored_oauth.scope or "")
    # OAuth 令牌包严禁被当作明文密码传入 IMAP/SMTP
    with pytest.raises(ValueError):
        restored_oauth.require_raw_secret()

    with pytest.raises(ValueError):
        CredentialEnvelope.from_encrypted("not-a-valid-fernet-token", credential_format="raw_secret")


def test_gmail_imap_provider_auth_redaction_and_trash_detection() -> None:
    """验证 GmailImapProvider 认证失败零回显、BODY.PEEK[] 拉取及 \\Trash（含 [Gmail]/Bin）识别。"""
    created: list[FakeGmailIMAPClient] = []
    secret_pw = "gmailapppass1234"

    def fail_factory(**kwargs) -> FakeGmailIMAPClient:
        cli = FakeGmailIMAPClient(**kwargs, fail_login=True)
        created.append(cli)
        return cli

    bad_provider = GmailImapProvider(
        email_address="alice@gmail.com",
        auth_code=secret_pw,
        client_factory=fail_factory,
    )
    with pytest.raises(ExternalServiceError) as exc_info:
        with bad_provider:
            bad_provider.verify_login()
    assert exc_info.value.code == "imap_auth_failed"
    assert exc_info.value.status_code == 400
    assert "应用专用密码" in exc_info.value.message
    assert secret_pw not in exc_info.value.message
    assert created[0].host == "imap.gmail.com"
    assert created[0].port == 993
    assert created[0].logged_out is True

    # 英式英语区 Gmail 垃圾箱名为 [Gmail]/Bin（同样带 \Trash 标志）
    bin_clients: list[FakeGmailIMAPClient] = []

    def bin_factory(**kwargs) -> FakeGmailIMAPClient:
        cli = FakeGmailIMAPClient(
            **kwargs,
            raw_folders=[
                ((b"\\HasNoChildren",), b"/", "INBOX"),
                ((b"\\Trash", b"\\HasNoChildren"), b"/", "[Gmail]/Bin"),
            ],
        )
        bin_clients.append(cli)
        return cli

    provider = GmailImapProvider(
        email_address="alice@gmail.com",
        auth_code=secret_pw,
        client_factory=bin_factory,
    )
    with provider:
        fetched = provider.fetch_messages_peek("INBOX", [201])
        assert len(fetched) == 1
        assert bin_clients[0].last_fetch_items == ["BODY.PEEK[]", "FLAGS", "INTERNALDATE"]
        moved = provider.move_to_trash("INBOX", [201])
        assert moved == 1

    assert bin_clients[0].move_calls == [([201], "[Gmail]/Bin")]
    assert bin_clients[0].expunge_calls == 0
    assert bin_clients[0].logged_out is True


def test_gmail_smtp_provider_ssl_465_and_starttls_587_fallback() -> None:
    """验证 GmailSmtpProvider 默认 465 SSL 与 587 STARTTLS 回退均强制校验 SSLContext 且零回显密码。"""
    ssl_events: list[tuple[str, object]] = []

    class FakeSmtpSSL:
        def __init__(
            self,
            host: str,
            port: int,
            timeout: float,
            context: ssl.SSLContext | None = None,
        ) -> None:
            ssl_events.append(("init", (host, port, timeout, context)))

        def login(self, user: str, password: str) -> None:
            ssl_events.append(("login", user))
            if password == "badgmailpassword":
                raise smtplib.SMTPAuthenticationError(
                    535, f"Rejected {password}".encode("utf-8")
                )

        def sendmail(self, from_addr: str, to_addrs: list[str], msg_bytes: bytes) -> dict:
            ssl_events.append(("sendmail", (from_addr, to_addrs)))
            return {}

        def quit(self) -> None:
            ssl_events.append(("quit", True))

    ssl_provider = GmailSmtpProvider(
        "alice@gmail.com",
        "goodgmailpass123",
        smtp_factory=FakeSmtpSSL,
    )
    with ssl_provider:
        receipt = ssl_provider.send_message(
            OutboundEmailMessage(
                from_email="alice@gmail.com",
                to_recipients=("bob@example.com",),
                subject="Gmail SSL 测试",
                body_text="正文内容",
            )
        )
    assert receipt.internet_message_id.endswith("@gmail.com>")
    init_host, init_port, _, init_ctx = ssl_events[0][1]  # type: ignore[misc]
    assert init_host == "smtp.gmail.com"
    assert init_port == 465
    assert isinstance(init_ctx, ssl.SSLContext)
    assert init_ctx.check_hostname is True
    assert init_ctx.verify_mode == ssl.CERT_REQUIRED

    # 认证失败零回显且关闭连接
    bad_ssl = GmailSmtpProvider(
        "alice@gmail.com",
        "badgmailpassword",
        smtp_factory=FakeSmtpSSL,
    )
    with pytest.raises(ExternalServiceError) as exc_auth:
        with bad_ssl:
            pass
    assert exc_auth.value.code == "smtp_auth_failed"
    assert "badgmailpassword" not in exc_auth.value.message
    assert ssl_events[-1] == ("quit", True)

    # 587 STARTTLS 自动启用与严格顺序校验：ehlo -> starttls(context) -> ehlo -> login -> sendmail
    starttls_ops: list[str] = []
    starttls_ctx: list[ssl.SSLContext | None] = []

    class FakeStartTlsSmtp:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            starttls_ops.append(f"init:{host}:{port}")

        def ehlo(self) -> None:
            starttls_ops.append("ehlo")

        def starttls(self, context: ssl.SSLContext | None = None) -> None:
            starttls_ops.append("starttls")
            starttls_ctx.append(context)

        def login(self, user: str, password: str) -> None:
            starttls_ops.append("login")

        def sendmail(self, from_addr: str, to_addrs: list[str], msg_bytes: bytes) -> dict:
            starttls_ops.append("sendmail")
            return {}

        def quit(self) -> None:
            starttls_ops.append("quit")

    tls_provider = GmailSmtpProvider(
        "alice@gmail.com",
        "goodgmailpass123",
        port=587,
        smtp_factory=FakeStartTlsSmtp,
    )
    assert tls_provider.use_starttls is True
    with tls_provider:
        tls_provider.send_message(
            OutboundEmailMessage(
                from_email="alice@gmail.com",
                to_recipients=("bob@example.com",),
                subject="Gmail STARTTLS 测试",
                body_text="正文内容",
            )
        )
    assert starttls_ops == [
        "init:smtp.gmail.com:587",
        "ehlo",
        "starttls",
        "ehlo",
        "login",
        "sendmail",
        "quit",
    ]
    assert len(starttls_ctx) == 1
    assert isinstance(starttls_ctx[0], ssl.SSLContext)
    assert starttls_ctx[0].check_hostname is True
    assert starttls_ctx[0].verify_mode == ssl.CERT_REQUIRED


def test_gmail_folder_deduplication_helpers() -> None:
    """验证 Gmail 文件夹防重规则覆盖 [Gmail]/All Mail、\\All、本地化名称及 \\Noselect 容器。"""
    inbox = FolderInfo(remote_id="INBOX", name="INBOX", flags=("\\HasNoChildren",))
    container = FolderInfo(remote_id="[Gmail]", name="[Gmail]", flags=("\\Noselect",))
    all_mail = FolderInfo(remote_id="[Gmail]/All Mail", name="[Gmail]/All Mail", flags=("\\All",))
    all_mail_cn = FolderInfo(remote_id="[Gmail]/&YkBnCZCuTvY-", name="[Gmail]/所有邮件", flags=())
    spam = FolderInfo(remote_id="[Gmail]/Spam", name="[Gmail]/Spam", flags=("\\Junk",))
    trash = FolderInfo(remote_id="[Gmail]/Trash", name="[Gmail]/Trash", flags=("\\Trash",))

    assert is_noselect_folder(container) is True
    assert is_noselect_folder(inbox) is False
    assert is_gmail_excluded_from_default_sync(all_mail) is True
    assert is_gmail_excluded_from_default_sync(all_mail_cn) is True
    assert is_gmail_excluded_from_default_sync(spam) is True
    assert is_gmail_excluded_from_default_sync(trash) is True

    assert should_enable_folder_default_sync(inbox, "imap_gmail") is True
    assert should_enable_folder_default_sync(container, "imap_gmail") is False
    assert should_enable_folder_default_sync(all_mail, "imap_gmail") is False
    assert should_enable_folder_default_sync(all_mail_cn, "imap_gmail") is False
    assert should_enable_folder_default_sync(spam, "imap_gmail") is False
    assert should_enable_folder_default_sync(trash, "imap_gmail") is False


@pytest.fixture()
def db_bundle() -> Generator[tuple[sessionmaker[Session], Session], None, None]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    with TestingSessionLocal() as session:
        yield TestingSessionLocal, session
    Base.metadata.drop_all(bind=engine)


def test_bind_gmail_account_dedup_folders_and_provider_mismatch_guard(
    db_bundle: tuple[sessionmaker[Session], Session],
) -> None:
    """验证 POST /accounts/imap 支持 imap_gmail、去空格校验、跳过 \\Noselect 且仅 INBOX 默认同步。"""
    _, db_session = db_bundle
    init_owner(db_session, "owner@example.com", "Pass123456!", workspace_name="WS1")
    init_owner(db_session, "other@example.com", "Pass123456!", workspace_name="WS2")

    builder_calls: list[tuple[str, str, str]] = []

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    def override_builder():
        def _build(provider: str, email_address: str, auth_code: str) -> MailProvider:
            assert db_session.in_transaction() is False
            builder_calls.append((provider, email_address, auth_code))
            if provider == "imap_gmail":
                return GmailImapProvider(
                    email_address=email_address,
                    auth_code=auth_code,
                    client_factory=lambda **kw: FakeGmailIMAPClient(**kw),
                )
            return QQImapProvider(
                email_address=email_address,
                auth_code=auth_code,
                client_factory=lambda **kw: FakeGmailIMAPClient(
                    **kw,
                    raw_folders=[
                        ((b"\\HasNoChildren",), b"/", "INBOX"),
                        ((b"\\Sent",), b"/", "&XfJT0ZAB-"),
                    ],
                ),
            )

        return _build

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_provider_builder] = override_builder
    try:
        with TestClient(app) as client:
            tok1 = client.post(
                "/auth/token", data={"username": "owner@example.com", "password": "Pass123456!"}
            ).json()["access_token"]
            tok2 = client.post(
                "/auth/token", data={"username": "other@example.com", "password": "Pass123456!"}
            ).json()["access_token"]
            h1 = {"Authorization": f"Bearer {tok1}"}
            h2 = {"Authorization": f"Bearer {tok2}"}

            # 1. Gmail 密码不足 16 位必须拦截且零回显
            short_pw = "short12345"
            bad_resp = client.post(
                "/accounts/imap",
                headers=h1,
                json={
                    "provider": "imap_gmail",
                    "email_address": "alice@gmail.com",
                    "auth_code": short_pw,
                },
            )
            assert bad_resp.status_code == 400
            assert bad_resp.json()["error"]["code"] == "invalid_auth_code"
            assert "Gmail" in bad_resp.json()["error"]["message"]
            assert short_pw not in bad_resp.text

            # 2. 正常 16 位空格分组应用专用密码成功绑定 Gmail
            resp = client.post(
                "/accounts/imap",
                headers=h1,
                json={
                    "provider": "imap_gmail",
                    "email_address": "Alice@Gmail.com",
                    "auth_code": "abcd efgh ijkl mnop",
                },
            )
            assert resp.status_code == 201
            body = resp.json()
            assert body["provider"] == "imap_gmail"
            assert body["email_address"] == "alice@gmail.com"
            assert body["auth_type"] == "app_password"
            assert body["connection_status"] == "connected"
            assert "abcdefghijklmnop" not in resp.text
            assert builder_calls[-1] == ("imap_gmail", "alice@gmail.com", "abcdefghijklmnop")

            # 验证凭据表新列 credential_format / token_expires_at
            cred = db_session.scalar(
                select(AccountCredential).where(
                    AccountCredential.account_id == uuid.UUID(body["id"])
                )
            )
            assert cred is not None
            assert cred.credential_format == "raw_secret"
            assert cred.token_expires_at is None
            assert CredentialEnvelope.from_model(cred).require_raw_secret() == "abcdefghijklmnop"

            # 3. 文件夹防重断言：跳过 [Gmail] (\Noselect)，仅 INBOX 开启同步，[Gmail]/All Mail 关闭
            folders_resp = client.get(f"/accounts/{body['id']}/folders", headers=h1)
            assert folders_resp.status_code == 200
            folders = folders_resp.json()
            remote_ids = {f["remote_id"] for f in folders}
            assert "[Gmail]" not in remote_ids
            assert "INBOX" in remote_ids
            assert "[Gmail]/All Mail" in remote_ids
            assert "[Gmail]/Trash" in remote_ids
            assert "[Gmail]/Spam" in remote_ids
            for folder in folders:
                if folder["remote_id"] == "INBOX":
                    assert folder["is_sync_enabled"] is True
                else:
                    assert folder["is_sync_enabled"] is False

            # 4. 同邮箱误以 imap_qq 方式重绑返回 409 account_provider_mismatch
            mismatch = client.post(
                "/accounts/imap",
                headers=h1,
                json={
                    "provider": "imap_qq",
                    "email_address": "alice@gmail.com",
                    "auth_code": "1234567890abcdef",
                },
            )
            assert mismatch.status_code == 409
            assert mismatch.json()["error"]["code"] == "account_provider_mismatch"

            # 5. 工作区隔离：WS2 不可见 WS1 的 Gmail 账号
            assert client.get("/accounts", headers=h2).json() == []
    finally:
        app.dependency_overrides.clear()


def test_gmail_end_to_end_sync_send_and_delete_approval_with_mock_providers(
    db_bundle: tuple[sessionmaker[Session], Session], tmp_path: Path
) -> None:
    """验证 Gmail 账号的同步防重、发信审批、删信远端移入 [Gmail]/Trash 与非 raw_secret 安全失败路径。"""
    session_factory, db_session = db_bundle
    _, workspace, _ = init_owner(db_session, "owner@example.com", "Pass123456!", workspace_name="WS1")
    storage = LocalDiskStorage(tmp_path / "storage")

    ct, ver, fmt, exp = CredentialEnvelope.from_raw_secret("abcdefghijklmnop").to_encrypted()
    account = EmailAccount(
        workspace_id=workspace.id,
        provider="imap_gmail",
        email_address="alice@gmail.com",
        auth_type="app_password",
        connection_status="connected",
        ai_enabled=False,
    )
    db_session.add(account)
    db_session.flush()
    db_session.add(
        AccountCredential(
            account_id=account.id,
            ciphertext=ct,
            key_version=ver,
            credential_format=fmt,
            token_expires_at=exp,
        )
    )
    db_session.add_all(
        [
            MailFolder(
                workspace_id=workspace.id,
                account_id=account.id,
                remote_id="INBOX",
                name="INBOX",
                is_sync_enabled=True,
            ),
            MailFolder(
                workspace_id=workspace.id,
                account_id=account.id,
                remote_id="[Gmail]/All Mail",
                name="[Gmail]/All Mail",
                is_sync_enabled=False,
            ),
        ]
    )
    db_session.commit()

    shared_imap_client = FakeGmailIMAPClient(host="imap.gmail.com", port=993)

    def gmail_provider_builder(provider: str, email_address: str, auth_code: str) -> MailProvider:
        assert provider == "imap_gmail"
        assert auth_code == "abcdefghijklmnop"
        return GmailImapProvider(
            email_address=email_address,
            auth_code=auth_code,
            client_factory=lambda **kw: shared_imap_client,
        )

    # 1. 同步仅拉取 INBOX，不重复拉取 [Gmail]/All Mail，且 SyncState.remote_cursor 兼容存在
    run = create_sync_run(db_session, workspace_id=workspace.id, account_id=account.id)
    execute_sync_run(
        run_id=run.id,
        requested_mode="initial",
        session_factory=session_factory,
        provider_builder=gmail_provider_builder,
        storage=storage,
    )

    with session_factory() as check_db:
        done_run = check_db.get(SyncRun, run.id)
        assert done_run is not None and done_run.status == "completed"
        msgs = list(
            check_db.scalars(select(MailMessage).where(MailMessage.account_id == account.id))
        )
        assert len(msgs) == 1
        assert msgs[0].subject == "Welcome to Gmail IMAP"
        sync_state = check_db.scalar(
            select(SyncState).where(SyncState.account_id == account.id)
        )
        assert sync_state is not None
        assert sync_state.remote_cursor is None
        saved_msg_id = msgs[0].id
        saved_raw_key = msgs[0].raw_mime_storage_key

    # 2. Gmail 发信审批闭环（Mock GmailSmtpProvider）
    sent_payloads: list[tuple[str, list[str]]] = []

    class FakeSmtpForApproval:
        def __init__(self, host: str, port: int, timeout: float, context=None) -> None:
            assert host == "smtp.gmail.com"
            assert port == 465

        def login(self, user: str, password: str) -> None:
            assert user == "alice@gmail.com"
            assert password == "abcdefghijklmnop"

        def sendmail(self, from_addr: str, to_addrs: list[str], msg_bytes: bytes) -> dict:
            sent_payloads.append((from_addr, list(to_addrs)))
            return {}

        def quit(self) -> None:
            pass

    def gmail_sender_builder(provider: str, email_address: str, auth_code: str):
        assert provider == "imap_gmail"
        return GmailSmtpProvider(
            email_address=email_address,
            auth_code=auth_code,
            smtp_factory=FakeSmtpForApproval,
        )

    send_approval, created = create_send_mail_approval(
        db_session,
        workspace_id=workspace.id,
        request=CreateSendMailApprovalRequest(
            idempotency_key="gmail-send-1",
            account_id=account.id,
            to_recipients=["bob@example.com"],
            subject="Gmail 审批发信",
            body_text="确认后由 Gmail SMTP 发送",
        ),
    )
    assert created is True
    executed_send = approve_and_execute(
        session_factory,
        workspace_id=workspace.id,
        approval_id=send_approval.id,
        sender_builder=gmail_sender_builder,
    )
    assert executed_send.status == "executed"
    assert sent_payloads == [("alice@gmail.com", ["bob@example.com"])]

    # 3. Gmail 永久删信审批闭环（联动移入 [Gmail]/Trash + 写墓碑 + 清理磁盘）
    del_approval, created_del = create_delete_mail_approval(
        db_session,
        workspace_id=workspace.id,
        request=CreateDeleteMailApprovalRequest(
            idempotency_key="gmail-del-1",
            message_ids=[saved_msg_id],
            sync_remote_trash=True,
        ),
    )
    assert created_del is True
    executed_del = approve_and_execute(
        session_factory,
        workspace_id=workspace.id,
        approval_id=del_approval.id,
        sender_builder=gmail_sender_builder,
        provider_builder=gmail_provider_builder,
        storage=storage,
    )
    assert executed_del.status == "executed"
    assert shared_imap_client.move_calls == [([201], "[Gmail]/Trash")]
    assert storage.exists(saved_raw_key) is False
    with session_factory() as check_db:
        assert check_db.scalar(select(MailMessage).where(MailMessage.id == saved_msg_id)) is None
        tombstone = check_db.scalar(
            select(MailDeletionTombstone).where(MailDeletionTombstone.account_id == account.id)
        )
        assert tombstone is not None

    # 4. 非 raw_secret 凭据（如 oauth2_json）尝试走密码同步时必须安全标记失败且不崩溃
    o_ct, o_ver, o_fmt, o_exp = CredentialEnvelope.from_oauth2_tokens(
        access_token="ya29.test-token",
        refresh_token="1//test-refresh",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    ).to_encrypted()
    with session_factory() as upd_db:
        cred_row = upd_db.scalar(
            select(AccountCredential).where(AccountCredential.account_id == account.id)
        )
        assert cred_row is not None
        cred_row.ciphertext = o_ct
        cred_row.key_version = o_ver
        cred_row.credential_format = o_fmt
        cred_row.token_expires_at = o_exp
        upd_db.commit()

    oauth_run = create_sync_run(db_session, workspace_id=workspace.id, account_id=account.id)
    execute_sync_run(
        run_id=oauth_run.id,
        requested_mode="incremental",
        session_factory=session_factory,
        provider_builder=gmail_provider_builder,
        storage=storage,
    )
    with session_factory() as check_db:
        failed_run = check_db.get(SyncRun, oauth_run.id)
        assert failed_run is not None
        assert failed_run.status == "failed"
        assert failed_run.error_code == "invalid_credentials"
