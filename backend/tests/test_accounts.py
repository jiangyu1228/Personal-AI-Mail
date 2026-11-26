from collections.abc import Generator
from datetime import date

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.accounts.dependencies import get_provider_builder
from app.cli import init_owner
from app.core.database import Base, get_db
from app.core.exceptions import ExternalServiceError
from app.core.security import decrypt_secret
from app.main import app
from app.models.identity import AccountCredential, EmailAccount
from app.providers.base import (
    FetchedRawMessage,
    FolderInfo,
    FolderStatus,
    MailProvider,
)


class StubAccountProvider(MailProvider):
    """用于账号绑定接口测试的内存 MailProvider。"""

    def __init__(
        self, email_address: str, auth_code: str, db_session: Session | None = None
    ) -> None:
        self.email_address = email_address
        self.auth_code = auth_code
        self.db_session = db_session

    def connect(self) -> None:
        # 红线断言：执行外部 IMAP 网络连接期间，请求级 Session 严禁持有未结束的事务
        if self.db_session is not None:
            assert self.db_session.in_transaction() is False
        if self.auth_code != "abcdefghijkl1234".replace(" ", ""):
            raise ExternalServiceError(
                "QQ 邮箱认证失败", code="imap_auth_failed", status_code=400
            )

    def close(self) -> None:
        pass

    def verify_login(self) -> None:
        self.connect()

    def list_folders(self) -> list[FolderInfo]:
        return [
            FolderInfo(remote_id="INBOX", name="INBOX"),
            FolderInfo(remote_id="&XfJT0ZAB-", name="已发送"),
        ]

    def get_folder_status(self, remote_folder: str) -> FolderStatus:
        return FolderStatus(uid_validity=1, uid_next=1)

    def search_uids_since(self, remote_folder: str, since_date: date) -> list[int]:
        return []

    def search_uids_after(self, remote_folder: str, min_uid: int) -> list[int]:
        return []

    def fetch_messages_peek(
        self, remote_folder: str, uids: list[int]
    ) -> list[FetchedRawMessage]:
        return []


@pytest.fixture()
def db_session() -> Generator[Session, None, None]:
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
        yield session
    Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def client(db_session: Session) -> Generator[TestClient, None, None]:
    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    def override_builder():
        def _build(provider: str, email_address: str, auth_code: str) -> MailProvider:
            return StubAccountProvider(email_address, auth_code, db_session=db_session)

        return _build

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_provider_builder] = override_builder
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _login_headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    resp = client.post("/auth/token", data={"username": email, "password": password})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_bind_qq_imap_account_encrypts_credential_and_isolates_workspace(
    client: TestClient, db_session: Session
) -> None:
    init_owner(db_session, "owner1@example.com", "Pass123456!", workspace_name="WS1")
    init_owner(db_session, "owner2@example.com", "Pass123456!", workspace_name="WS2")

    headers_ws1 = _login_headers(client, "owner1@example.com", "Pass123456!")
    headers_ws2 = _login_headers(client, "owner2@example.com", "Pass123456!")

    # 1. 错误授权码必须拦截报错且不落库、不回显明文
    bad_code = "wrongcode1234567"
    bad_resp = client.post(
        "/accounts/imap",
        headers=headers_ws1,
        json={"email_address": "myqq@qq.com", "auth_code": bad_code},
    )
    assert bad_resp.status_code == 400
    assert bad_resp.json()["error"]["code"] == "imap_auth_failed"
    assert bad_code not in bad_resp.text
    assert db_session.scalar(select(EmailAccount)) is None

    # 2. 正确 16 位授权码（含空格自动清理）成功绑定，数据库存储密文，响应零回显
    raw_valid_code = "abcd efgh ijkl 1234"
    ok_resp = client.post(
        "/accounts/imap",
        headers=headers_ws1,
        json={"email_address": "myqq@qq.com", "auth_code": raw_valid_code},
    )
    assert ok_resp.status_code == 201
    body = ok_resp.json()
    assert body["email_address"] == "myqq@qq.com"
    assert body["connection_status"] == "connected"
    assert "abcdefghijkl1234" not in ok_resp.text
    assert "ciphertext" not in ok_resp.text
    account_id = body["id"]

    cred = db_session.scalar(select(AccountCredential))
    assert cred is not None
    assert cred.ciphertext != "abcdefghijkl1234"
    assert decrypt_secret(cred.ciphertext) == "abcdefghijkl1234"

    # 3. 文件夹自动初始化，INBOX 默认启用同步
    folders_resp = client.get(f"/accounts/{account_id}/folders", headers=headers_ws1)
    assert folders_resp.status_code == 200
    folders = folders_resp.json()
    assert len(folders) == 2
    inbox = next(f for f in folders if f["remote_id"] == "INBOX")
    sent = next(f for f in folders if f["name"] == "已发送")
    assert inbox["is_sync_enabled"] is True
    assert sent["is_sync_enabled"] is False

    # 4. 工作区隔离：WS2 看不到 WS1 的账号，也无法断开它
    ws2_list = client.get("/accounts", headers=headers_ws2)
    assert ws2_list.status_code == 200
    assert ws2_list.json() == []
    ws2_disc = client.post(f"/accounts/{account_id}/disconnect", headers=headers_ws2)
    assert ws2_disc.status_code == 404

    # 5. WS1 断开账号后，状态变为 disconnected 且密文凭据已清理
    disc_resp = client.post(f"/accounts/{account_id}/disconnect", headers=headers_ws1)
    assert disc_resp.status_code == 200
    assert disc_resp.json()["connection_status"] == "disconnected"
    assert db_session.scalar(select(AccountCredential)) is None
