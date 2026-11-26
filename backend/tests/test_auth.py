import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.cli import init_owner
from app.core.database import Base, get_db
from app.main import app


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
