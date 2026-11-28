import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import cli
from app.auth import service as auth_service
from app.auth.schemas import RegisterRequest
from app.cli import init_owner
from app.core.config import Settings, get_settings
from app.core.database import Base, get_db
from app.core.exceptions import ConflictError
from app.core.security import hash_password
from app.main import app
from app.models.ai_approval import AIFilterRule
from app.models.identity import EmailAccount, User, Workspace, WorkspaceMember
from app.models.mail import MailMessage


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

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_auth_flow_and_workspace_isolation(
    client: TestClient, db_session: Session
) -> None:
    # Unauthorized access returns 401 with unified error body + WWW-Authenticate
    unauth_me = client.get("/auth/me", headers={"X-Request-Id": "req-unauth-1"})
    assert unauth_me.status_code == 401
    assert unauth_me.headers.get("WWW-Authenticate") == "Bearer"
    assert unauth_me.json()["error"]["code"] == "unauthorized"
    assert unauth_me.json()["error"]["request_id"] == "req-unauth-1"
    assert client.get("/auth/workspace").status_code == 401

    # Initialize owner via CLI helper
    user, workspace, created = init_owner(
        db=db_session,
        email="owner@example.com",
        password="StrongPassword123!",
        full_name="Test Owner",
        workspace_name="My Mail",
    )
    assert created is True

    # Idempotent re-run
    _, _, created_again = init_owner(
        db=db_session,
        email="owner@example.com",
        password="StrongPassword123!",
    )
    assert created_again is False

    # Wrong password returns 401 with unified error structure
    bad_login = client.post(
        "/auth/token",
        data={"username": "owner@example.com", "password": "wrong"},
    )
    assert bad_login.status_code == 401
    assert bad_login.json()["error"]["code"] == "invalid_credentials"

    # Valid login returns access and refresh tokens
    login_resp = client.post(
        "/auth/token",
        data={"username": "owner@example.com", "password": "StrongPassword123!"},
    )
    assert login_resp.status_code == 200
    tokens = login_resp.json()
    assert tokens["token_type"] == "bearer"
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    # /auth/me returns user and workspace
    me_resp = client.get(
        "/auth/me", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert me_resp.status_code == 200
    me_data = me_resp.json()
    assert me_data["email"] == "owner@example.com"
    assert len(me_data["workspaces"]) == 1
    assert me_data["workspaces"][0]["id"] == str(workspace.id)

    # /auth/workspace resolves default workspace and blocks unknown workspace
    ws_resp = client.get(
        "/auth/workspace", headers={"Authorization": f"Bearer {access_token}"}
    )
    assert ws_resp.status_code == 200
    assert ws_resp.json()["id"] == str(workspace.id)

    forbidden_ws_resp = client.get(
        "/auth/workspace",
        headers={
            "Authorization": f"Bearer {access_token}",
            "X-Workspace-Id": str(uuid.uuid4()),
        },
    )
    assert forbidden_ws_resp.status_code == 403
    assert forbidden_ws_resp.json()["error"]["code"] == "workspace_access_denied"

    # /auth/refresh issues new tokens
    refresh_resp = client.post(
        "/auth/refresh", json={"refresh_token": refresh_token}
    )
    assert refresh_resp.status_code == 200
    assert "access_token" in refresh_resp.json()


@pytest.fixture
def registration_enabled(client: TestClient) -> TestClient:
    """用显式配置启用自注册，避免依赖本机环境变量。"""
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, auth_allow_self_register=True
    )
    return client


def _register(client: TestClient, email: str, password: str = "NewAccountPass123!"):
    """创建测试账号并读取登录用户和专属工作区。"""
    response = client.post("/auth/register", json={"email": email, "password": password})
    assert response.status_code == 201
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    profile = client.get("/auth/me", headers=headers).json()
    return headers, profile, uuid.UUID(profile["workspaces"][0]["id"])


def test_self_registration_is_closed_by_default(client, db_session):
    """能力探测不需要登录，关闭开关时拒绝注册且不写库。"""
    assert Settings(_env_file=None).auth_allow_self_register is False
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, auth_allow_self_register=False
    )
    assert client.get("/auth/capabilities").json() == {"self_register_enabled": False}
    denied = client.post("/auth/register", json={"email": "new@example.com", "password": "ValidPass123"})
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "self_registration_disabled"
    assert db_session.scalar(select(func.count()).select_from(User)) == 0


def test_registration_provisions_only_the_new_users_workspace(registration_enabled, db_session):
    """验证专属工作区、默认拦截规则和普通用户权限随注册一起提交。"""
    client = registration_enabled
    assert client.get("/auth/capabilities").json() == {"self_register_enabled": True}
    headers, profile, workspace_id = _register(client, "New@EXAMPLE.com", "界" * 24)
    assert profile["email"] == "new@example.com"
    assert profile["is_active"] is True
    assert profile["is_superuser"] is False
    assert len(profile["workspaces"]) == 1
    assert db_session.scalar(select(WorkspaceMember)).role == "owner"
    assert db_session.get(Workspace, workspace_id).default_ai_rules_initialized is True
    assert db_session.scalar(select(func.count()).select_from(AIFilterRule)) > 0
    assert client.get("/auth/workspace", headers=headers).json()["id"] == str(workspace_id)

    duplicate = client.post(
        "/auth/register", json={"email": "NEW@example.com", "password": "OtherPassword123!"}
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "email_already_registered"
    assert db_session.scalar(select(func.count()).select_from(Workspace)) == 1
    assert client.post(
        "/auth/token", data={"username": "NEW@EXAMPLE.COM", "password": "界" * 24}
    ).status_code == 200


@pytest.mark.parametrize(
    ("field", "invalid"),
    [("email", "not-an-email"), ("password", "a123"), ("password", "界" * 25),
     ("password", {"value": "test-secret"}), ("workspace_name", " \t "),
     ("workspace_name", "Personal\x00Workspace")],
)
def test_registration_validation_does_not_echo_password(registration_enabled, field, invalid):
    """校验错误保留字段位置，避免回显敏感输入或整个请求。"""
    payload = {"email": "new@example.com", "password": "test-secret", field: invalid}
    response = registration_enabled.post("/auth/register", json=payload)
    assert response.status_code == 422
    assert "test-secret" not in response.text
    assert "input" not in response.json()["detail"][0]
    assert response.json()["detail"][0]["loc"] == ["body", field]


def test_registration_rejects_malformed_body_without_echo(registration_enabled):
    """不合法的 JSON 同样经过敏感请求校验脱敏。"""
    response = registration_enabled.post(
        "/auth/register",
        content='{"password":"test-secret",]',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert "test-secret" not in response.text
    assert "input" not in response.json()["detail"][0]


def test_registration_rolls_back_on_workspace_setup_failure(registration_enabled, db_session, monkeypatch):
    """工作区初始化失败时回滚用户、工作区及成员关系。"""
    def fail_setup(*_args, **_kwargs):
        raise RuntimeError("模拟工作区初始化失败")

    monkeypatch.setattr(auth_service, "ensure_default_filter_rules_initialized", fail_setup)
    with pytest.raises(RuntimeError, match="模拟工作区初始化失败"):
        registration_enabled.post(
            "/auth/register", json={"email": "new@example.com", "password": "TestPass123!"}
        )
    for model in (User, Workspace, WorkspaceMember, AIFilterRule):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0


def test_registration_rolls_back_when_token_signing_fails(registration_enabled, db_session, monkeypatch):
    """令牌签发失败时，注册和工作区仍可用同一邮箱重试。"""
    def fail_signing(_user):
        raise RuntimeError("模拟签发失败")

    with monkeypatch.context() as patches:
        patches.setattr(auth_service, "issue_tokens", fail_signing)
        with pytest.raises(RuntimeError, match="模拟签发失败"):
            _register(registration_enabled, "retry@example.com")
    for model in (User, Workspace, WorkspaceMember, AIFilterRule):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0
    assert _register(registration_enabled, "retry@example.com")[1]["email"] == "retry@example.com"


def test_concurrent_registration_keeps_one_membership(tmp_path, monkeypatch):
    """两个独立数据库连接都通过预检查时，由唯一约束决定唯一成功者。"""
    engine = create_engine(f"sqlite+pysqlite:///{(tmp_path / 'register.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    barrier = Barrier(2)
    original_hash = auth_service.hash_password

    def hash_after_precheck(password):
        barrier.wait(timeout=5)
        return original_hash(password)

    def create(email):
        with factory() as db:
            request = RegisterRequest(email=email, password="TestPass123!")
            try:
                auth_service.create_personal_user(db, request)
            except ConflictError as exc:
                return exc.code
        return "created"

    monkeypatch.setattr(auth_service, "hash_password", hash_after_precheck)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(create, ["One@EXAMPLE.com", "one@example.com"]))
        assert sorted(outcomes) == ["created", "email_already_registered"]
        with factory() as db:
            for model in (User, Workspace, WorkspaceMember):
                assert db.scalar(select(func.count()).select_from(model)) == 1
    finally:
        engine.dispose()


def test_registered_users_data_and_workspaces_are_isolated(registration_enabled, db_session):
    """注册用户只访问自己的邮箱和邮件，成为成员后才能显式切换工作区。"""
    client = registration_enabled
    first_headers, first_profile, first_workspace = _register(client, "first@example.com")
    second_headers, _, second_workspace = _register(client, "second@example.com")
    accounts = [
        EmailAccount(workspace_id=workspace_id, email_address=f"{index}@qq.com")
        for index, workspace_id in enumerate((first_workspace, second_workspace))
    ]
    db_session.add_all(accounts)
    db_session.flush()
    messages = [
        MailMessage(
            workspace_id=account.workspace_id, account_id=account.id,
            remote_key="INBOX:1", subject=account.email_address, sender="sender@example.com",
            raw_mime_storage_key="synthetic", received_at=datetime.now(UTC), content_hash="a" * 64,
        )
        for account in accounts
    ]
    db_session.add_all(messages)
    db_session.commit()

    for headers, index, other in ((first_headers, 0, 1), (second_headers, 1, 0)):
        assert [item["id"] for item in client.get("/accounts", headers=headers).json()] == [
            str(accounts[index].id)
        ]
        assert [
            item["id"] for item in client.get("/mail/messages", headers=headers).json()["items"]
        ] == [str(messages[index].id)]
        assert client.get(f"/mail/messages/{messages[other].id}", headers=headers).status_code == 404
        target = {**headers, "X-Workspace-Id": str(accounts[other].workspace_id)}
        for path in ("/auth/workspace", "/mail/messages", "/events/stream"):
            response = client.get(path, headers=target)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "workspace_access_denied"

    db_session.add(
        WorkspaceMember(
            user_id=uuid.UUID(first_profile["id"]), workspace_id=second_workspace, role="member"
        )
    )
    db_session.commit()
    target = {**first_headers, "X-Workspace-Id": str(second_workspace)}
    assert client.get("/auth/workspace", headers=target).json()["id"] == str(second_workspace)
    assert len(client.get("/auth/me", headers=first_headers).json()["workspaces"]) == 2
    assert client.get("/mail/messages", headers=target).json()["items"][0]["id"] == str(messages[1].id)


def test_change_password_is_bound_to_the_authenticated_user(client, db_session):
    """保持旧版登录兼容，验证改密后旧令牌失效、新令牌生效及新旧密码登录。"""
    user = User(email="Legacy@Example.com", hashed_password=hash_password("short"))
    db_session.add(user)
    db_session.commit()
    login_data = {"username": "Legacy@Example.com", "password": "short"}
    login = client.post("/auth/token", data=login_data)
    assert login.status_code == 200
    old_access = login.json()["access_token"]
    old_refresh = login.json()["refresh_token"]
    headers = {"Authorization": f"Bearer {old_access}"}
    payload = {"old_password": "short", "new_password": "ChangedPass123!"}
    assert client.post("/auth/change-password", json=payload).status_code == 401
    wrong = client.post("/auth/change-password", headers=headers, json={**payload, "old_password": "wrong"})
    assert wrong.status_code == 400
    assert wrong.json()["error"]["code"] == "invalid_current_password"
    invalid = client.post(
        "/auth/change-password", headers=headers,
        json={**payload, "old_password": {"value": "test-secret"}},
    )
    assert invalid.status_code == 422
    assert "test-secret" not in invalid.text

    changed = client.post("/auth/change-password", headers=headers, json=payload)
    assert changed.status_code == 200
    rotated = changed.json()
    assert rotated["access_token"] != old_access
    assert rotated["refresh_token"] != old_refresh

    # 改密后旧 Access / Refresh Token 立即全部失效，新令牌对立即可用
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": old_refresh}).status_code == 401
    new_headers = {"Authorization": f"Bearer {rotated['access_token']}"}
    assert client.get("/auth/me", headers=new_headers).json()["id"] == str(user.id)
    assert client.post("/auth/refresh", json={"refresh_token": rotated["refresh_token"]}).status_code == 200

    # 旧密码拒绝，新密码支持历史原大小写及全小写/全大写登录
    assert client.post("/auth/token", data=login_data).status_code == 401
    for variant in ("Legacy@Example.com", "legacy@example.com", "LEGACY@EXAMPLE.COM"):
        updated = client.post("/auth/token", data={"username": variant, "password": payload["new_password"]})
        assert updated.status_code == 200
    assert client.post("/auth/token", data={**login_data, "password": "x" * 100}).status_code == 401


def test_legacy_duplicate_case_emails_never_login_ambiguously(client, db_session):
    """若历史库中存在两条仅大小写不同的邮箱，非精确大小写输入拒绝歧义登录。"""
    u1 = User(email="DupA@Example.com", hashed_password=hash_password("PassForFirst1!"))
    u2 = User(email="dupa@EXAMPLE.com", hashed_password=hash_password("PassForSecond2!"))
    db_session.add_all([u1, u2])
    db_session.commit()

    # 精确匹配各自成功
    assert client.post("/auth/token", data={"username": "DupA@Example.com", "password": "PassForFirst1!"}).status_code == 200
    assert client.post("/auth/token", data={"username": "dupa@EXAMPLE.com", "password": "PassForSecond2!"}).status_code == 200
    # 存在两条大小写冲突记录时，小写非精确输入绝不误匹配
    assert client.post("/auth/token", data={"username": "dupa@example.com", "password": "PassForFirst1!"}).status_code == 401
    assert client.post("/auth/token", data={"username": "dupa@example.com", "password": "PassForSecond2!"}).status_code == 401


def test_init_owner_orphan_workspace_allocates_unique_slug(db_session):
    """既有管理员缺失工作区且默认 slug 已被占用时，自动分配唯一 slug 避免唯一约束冲突。"""
    occupied = Workspace(name="Personal", slug="personal")
    orphan = User(email="orphan@example.com", hashed_password=hash_password("StrongPass123!"), is_superuser=True)
    db_session.add_all([occupied, orphan])
    db_session.commit()

    _, ws, created = init_owner(db_session, "orphan@example.com", "StrongPass123!", workspace_name="Personal")
    assert created is False
    assert ws.slug == "personal-2"


def test_migration_0006_user_token_version_upgrade_and_downgrade():
    """验证 0006 迁移对既有用户默认填充 token_version=1 且可安全降级。"""
    from pathlib import Path
    import sqlalchemy as sa
    from alembic.config import Config
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    backend_dir = Path(__file__).resolve().parents[1]
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "alembic"))
    config.set_main_option("path_separator", "os")
    scripts = ScriptDirectory.from_config(config)
    migration = next(
        (script for script in scripts.walk_revisions() if script.revision == "0006_user_token_version"),
        None,
    )
    assert migration is not None
    assert migration.down_revision == "0005_multi_account_metadata"

    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        for script in reversed(list(scripts.iterate_revisions(migration.down_revision, "base"))):
            script.module.upgrade()

        pre = sa.MetaData()
        users_table = sa.Table("users", pre, autoload_with=conn)
        now = datetime.now(UTC)
        conn.execute(
            users_table.insert(),
            dict(
                id=uuid.uuid4().hex,
                email="legacy@example.com",
                hashed_password="hash",
                is_active=True,
                is_superuser=False,
                created_at=now,
                updated_at=now,
            ),
        )
        migration.module.upgrade()
        upgraded = sa.Table("users", sa.MetaData(), autoload_with=conn)
        assert conn.scalars(sa.select(upgraded.c.token_version)).all() == [1]

        migration.module.downgrade()
        restored = sa.Table("users", sa.MetaData(), autoload_with=conn)
        assert "token_version" not in restored.c
        assert conn.scalars(sa.select(restored.c.email)).all() == ["legacy@example.com"]
    engine.dispose()


def test_stale_password_update_cannot_overwrite_new_password(db_session):
    """第二个请求持有旧哈希时，比较更新拒绝覆盖已完成的改密。"""
    user, _, _ = init_owner(db_session, "user@example.com", "InitialTestPass!")
    with Session(db_session.bind, expire_on_commit=False) as snapshot_session:
        stale_user = snapshot_session.get(User, user.id)
        snapshot_session.commit()
        auth_service.change_user_password(db_session, user, "InitialTestPass!", "FirstNewPass!")
        with pytest.raises(ConflictError, match="账号状态已改变"):
            auth_service.change_user_password(
                snapshot_session, stale_user, "InitialTestPass!", "SecondNewPass!"
            )
    assert auth_service.verify_password("FirstNewPass!", user.hashed_password)


def test_create_user_cli_uses_registration_validation_with_switch_off(client, db_session, monkeypatch, capsys):
    """管理员建号独立于自注册开关，并复用校验、去重和工作区初始化。"""
    app.dependency_overrides[get_settings] = lambda: Settings(
        _env_file=None, auth_allow_self_register=False
    )
    monkeypatch.setattr(cli, "get_session_factory", lambda: sessionmaker(db_session.bind))
    args = ["create-user", "--email", "family@example.com", "--workspace-name", "家庭工作区"]
    assert cli.main([*args, "--password", "short"]) == 2
    assert "short" not in capsys.readouterr().err
    assert cli.main([*args, "--password", "FamilyTestPass!"]) == 0
    output = capsys.readouterr().out
    assert "家庭工作区" in output
    assert "FamilyTestPass!" not in output
    monkeypatch.setattr(cli, "getpass", lambda _prompt: "AnotherTestPass!")
    assert cli.main(args) == 1
    assert "已注册" in capsys.readouterr().err

    response = client.post("/auth/token", data={"username": "family@example.com", "password": "FamilyTestPass!"})
    assert response.status_code == 200
    headers = {"Authorization": "Bearer " + response.json()["access_token"]}
    profile = client.get("/auth/me", headers=headers).json()
    assert profile["workspaces"][0]["name"] == "家庭工作区"
    assert profile["is_superuser"] is False
    for email in ("family@example.com", "Family@EXAMPLE.com"):
        assert cli.main([
            "init-owner", "--email", email, "--password", "AdminTestPass!",
        ]) == 1
        assert "普通用户使用" in capsys.readouterr().err
    assert db_session.scalar(select(func.count()).select_from(User)) == 1
