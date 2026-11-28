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
from app.core.security import create_access_token, decrypt_secret
from app.main import app
from app.models.ai_approval import AIFilterRule
from app.models.identity import AccountCredential, EmailAccount, User, Workspace, WorkspaceMember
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
    assert body["display_name"] is None
    assert body["color_tag"] is None
    assert body["is_default_sender"] is False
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


@pytest.fixture()
def account_workspace(
    db_session: Session,
) -> tuple[Workspace, EmailAccount, EmailAccount, dict[str, str]]:
    """构造未初始化默认规则的旧工作区与两个账号，保留真实鉴权路径。"""
    user = User(email="metadata@example.com", hashed_password="unused")
    workspace = Workspace(name="Metadata", slug="metadata")
    db_session.add_all([user, workspace])
    db_session.flush()
    first = EmailAccount(
        workspace_id=workspace.id,
        email_address="first@qq.com",
        connection_status="connected",
        ai_enabled=False,
    )
    second = EmailAccount(
        workspace_id=workspace.id,
        email_address="second@qq.com",
        connection_status="connected",
    )
    db_session.add_all(
        [WorkspaceMember(user_id=user.id, workspace_id=workspace.id), first, second]
    )
    db_session.commit()
    return workspace, first, second, {
        "Authorization": f"Bearer {create_access_token(str(user.id))}"
    }


def test_patch_account_normalizes_and_clears_display_fields(
    client: TestClient, account_workspace
) -> None:
    """只更新提供的字段，展示字段的 null 可以覆盖已有值。"""
    _, first, _, headers = account_workspace
    url = f"/accounts/{first.id}"
    response = client.patch(
        url,
        headers=headers,
        json={
            "display_name": "  工作邮箱 & 项目  ",
            "color_tag": " violet ",
            "is_default_sender": True,
        },
    )
    assert response.status_code == 200
    metadata = {
        "display_name": "工作邮箱 & 项目",
        "color_tag": "violet",
        "is_default_sender": True,
        "ai_enabled": False,
    }
    accounts = client.get("/accounts", headers=headers).json()
    listed = next(item for item in accounts if item["id"] == str(first.id))
    for item in (response.json(), listed):
        assert {field: item[field] for field in metadata} == metadata
        assert {"auth_code", "ciphertext", "credential"}.isdisjoint(item)

    cleared = client.patch(
        url, headers=headers, json={"display_name": None, "color_tag": None}
    )
    assert cleared.status_code == 200
    assert cleared.json()["display_name"] is None
    assert cleared.json()["color_tag"] is None
    assert cleared.json()["is_default_sender"] is True
    assert cleared.json()["ai_enabled"] is False
    assert client.patch(url, headers=headers, json={}).json() == cleared.json()


@pytest.mark.parametrize(
    "changes",
    [
        {"display_name": "<script>"},
        {"display_name": "工作\u202e邮箱"},
        {"display_name": "第一行\n第二行"},
        {"display_name": "邮箱\x00"},
        {"display_name": "名" * 121},
        {"color_tag": "green"},
        {"ai_enabled": None},
        {"is_default_sender": None},
        {"ai_enabled": "false"},
    ],
)
def test_patch_account_rejects_invalid_metadata(
    client: TestClient, account_workspace, changes: dict
) -> None:
    """非法字段使整个 PATCH 失败，其他字段也不写入。"""
    _, first, _, headers = account_workspace
    response = client.patch(
        f"/accounts/{first.id}",
        headers=headers,
        json={"color_tag": "blue", "is_default_sender": True, **changes},
    )
    assert response.status_code == 422
    listed = client.get("/accounts", headers=headers).json()
    account = next(item for item in listed if item["id"] == str(first.id))
    assert account["color_tag"] is None
    assert account["is_default_sender"] is False


def test_account_validation_errors_exclude_credential_input(
    client: TestClient, account_workspace
) -> None:
    """绑定和编辑请求的 422 错误均不回显提交的授权码。"""
    _, first, _, headers = account_workspace
    short_code = "x9!"
    invalid_bind = client.post(
        "/accounts/imap",
        headers=headers,
        json={"email_address": "first@qq.com", "auth_code": short_code},
    )
    assert invalid_bind.status_code == 422
    assert short_code not in invalid_bind.text

    invalid_patch = client.patch(
        f"/accounts/{first.id}",
        headers=headers,
        json={"color_tag": "fake-credential-1234", "auth_code": "fake-credential-5678"},
    )
    assert invalid_patch.status_code == 422
    assert "fake-credential" not in invalid_patch.text


def test_patch_account_switches_default_only_in_current_workspace(
    client: TestClient, db_session: Session, account_workspace
) -> None:
    """用两个账号切换默认发件人时，只清除当前工作区旧默认。"""
    _, first, second, headers = account_workspace
    other_user, other_workspace, _ = init_owner(
        db_session, "other@example.com", "Pass123456!", workspace_name="Other"
    )
    other = EmailAccount(workspace_id=other_workspace.id, email_address="other@qq.com")
    db_session.add(other)
    db_session.commit()
    other_headers = {"Authorization": f"Bearer {create_access_token(str(other_user.id))}"}

    for account, owner_headers in ((other, other_headers), (first, headers), (second, headers)):
        response = client.patch(
            f"/accounts/{account.id}",
            headers=owner_headers,
            json={"is_default_sender": True},
        )
        assert response.status_code == 200
        assert response.json()["is_default_sender"] is True

    for owner_headers, expected_id in ((headers, second.id), (other_headers, other.id)):
        response = client.get("/accounts", headers=owner_headers)
        assert [item["id"] for item in response.json() if item["is_default_sender"]] == [
            str(expected_id)
        ]

    unset = client.patch(
        f"/accounts/{second.id}", headers=headers, json={"is_default_sender": False}
    )
    assert unset.status_code == 200
    assert not any(
        item["is_default_sender"] for item in client.get("/accounts", headers=headers).json()
    )


def test_patch_account_requires_authorized_workspace(
    client: TestClient, db_session: Session, account_workspace
) -> None:
    """未登录、越权请求头和跨工作区账号均不能修改元数据。"""
    _, first, _, headers = account_workspace
    _, other_workspace, _ = init_owner(
        db_session, "another@example.com", "Pass123456!", workspace_name="Another"
    )
    other = EmailAccount(workspace_id=other_workspace.id, email_address="other@qq.com")
    db_session.add(other)
    db_session.commit()
    changes = {"display_name": "工作"}
    own_url = f"/accounts/{first.id}"

    assert client.patch(own_url, json=changes).status_code == 401
    assert client.patch(
        own_url, headers={**headers, "X-Workspace-Id": str(other_workspace.id)}, json=changes
    ).status_code == 403
    assert client.patch(
        f"/accounts/{other.id}", headers=headers, json=changes
    ).status_code == 404


def test_patch_account_enabling_ai_preserves_default_rule_initialization(
    client: TestClient, db_session: Session, account_workspace
) -> None:
    """旧工作区首次开启 AI 时初始化保护规则，重复启用保留规则集合。"""
    workspace, first, _, headers = account_workspace
    rules = select(AIFilterRule.id).where(AIFilterRule.workspace_id == workspace.id)
    assert db_session.scalars(rules).all() == []
    assert workspace.default_ai_rules_initialized is False
    url = f"/accounts/{first.id}"

    enabled = client.patch(url, headers=headers, json={"ai_enabled": True})
    assert enabled.status_code == 200
    assert enabled.json()["ai_enabled"] is True
    first_rules = set(db_session.scalars(rules))
    assert first_rules
    db_session.refresh(workspace)
    assert workspace.default_ai_rules_initialized is True

    for ai_enabled in (False, True):
        response = client.patch(url, headers=headers, json={"ai_enabled": ai_enabled})
        assert response.status_code == 200
        assert response.json()["ai_enabled"] is ai_enabled
    assert set(db_session.scalars(rules)) == first_rules


def test_rebinding_account_keeps_display_and_default_preference(
    client: TestClient, account_workspace
) -> None:
    """断开及重新验证凭据时保留已有的账号展示和默认发件设置。"""
    _, first, _, headers = account_workspace
    metadata = {"display_name": "工作", "color_tag": "slate", "is_default_sender": True}
    url = f"/accounts/{first.id}"
    assert client.patch(url, headers=headers, json=metadata).status_code == 200

    disconnected = client.post(f"{url}/disconnect", headers=headers)
    assert disconnected.status_code == 200
    assert disconnected.json()["connection_status"] == "disconnected"
    assert {field: disconnected.json()[field] for field in metadata} == metadata

    rebound = client.post(
        "/accounts/imap",
        headers=headers,
        json={"email_address": first.email_address, "auth_code": "abcdefghijkl1234"},
    )
    assert rebound.status_code == 201
    assert rebound.json()["id"] == str(first.id)
    assert rebound.json()["connection_status"] == "connected"
    assert {field: rebound.json()[field] for field in metadata} == metadata
