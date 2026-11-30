"""M6.2 Google OAuth 2.0 PKCE、加密令牌自动刷新、出站代理与 Gmail REST API 全量测试。

严格不依赖真实外网或真实 Redis：全部 Google OAuth / Gmail REST API 均通过 httpx.MockTransport
与 InMemoryOAuthStateStore 本地模拟，覆盖授权回调、重放拦截、令牌刷新、7 天失效降级、
historyId 增量同步、404 对账降级、以及 Gmail OAuth 发信/删信审批闭环。
"""

import base64
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import uuid

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import DateTime, create_engine, delete, func, literal, select, update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.accounts.dependencies import (
    get_gmail_api_provider_builder,
    get_google_oauth_client,
    get_oauth_state_store,
)
from app.accounts.service import (
    complete_gmail_oauth_callback,
    create_gmail_oauth_launch,
    disconnect_account,
    launch_gmail_oauth,
)
from app.approvals.schemas import (
    CreateDeleteMailApprovalRequest,
    CreateSendMailApprovalRequest,
    ReconcileApprovalRequest,
)
from app.approvals.service import (
    approve_and_execute,
    create_delete_mail_approval,
    create_send_mail_approval,
    reconcile_approval,
    recover_stalled_approvals,
)
from app.cli import init_owner
from app.core.config import Settings, get_settings
from app.core.database import Base, get_db
from app.core.exceptions import AppError
from app.main import app
from app.models.ai_approval import Approval
from app.models.identity import AccountCredential, EmailAccount, User, WorkspaceMember
from app.models.mail import MailDeletionTombstone, MailFolder, MailMessage
from app.models.sync import SyncRun, SyncState
from app.providers.base import OutboundEmailMessage
from app.providers.credentials import CredentialEnvelope
from app.providers.factory import build_mail_sender
from app.providers.gmail_api import GmailApiProvider, GmailApiSender
from app.providers.gmail_oauth import (
    GoogleOAuthClient,
    InMemoryOAuthStateStore,
    OAuthReauthRequiredError,
    OAuthStatePayload,
    build_google_authorize_url,
    ensure_fresh_gmail_oauth_token,
    generate_pkce_pair,
)
from app.storage.local_disk import LocalDiskStorage
from app.sync.service import (
    create_sync_run,
    create_workspace_sync_runs,
    execute_sync_run,
)

_TEST_BROWSER_PROOF = "b" * 64
_TEST_FRONTEND_ORIGIN = "https://mail.example"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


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


def _start_authorization(client: TestClient, data: dict) -> tuple[httpx.Response, dict[str, list[str]]]:
    """按网页契约将一次性凭证通过顶层表单交给 API，再读取模拟 Google 跳转。"""
    launch = client.post(
        data["authorize_url"],
        data={"launch_ticket": data["launch_ticket"], "browser_proof": _TEST_BROWSER_PROOF},
        headers={"Origin": _TEST_FRONTEND_ORIGIN},
        follow_redirects=False,
    )
    assert launch.status_code == 303
    destination = urlparse(launch.headers["location"])
    assert destination.netloc == "accounts.google.com"
    return launch, parse_qs(destination.query)


def _add_gmail_account(db: Session, workspace_id: uuid.UUID, email: str) -> EmailAccount:
    """创建带加密凭据的测试账号，模拟 Google 授权已生效。"""
    account = EmailAccount(
        workspace_id=workspace_id,
        provider="gmail_oauth",
        email_address=email,
        auth_type="oauth2",
        connection_status="connected",
        ai_enabled=False,
    )
    db.add(account)
    db.flush()
    ciphertext, key_version, credential_format, expires_at = CredentialEnvelope.from_oauth2_tokens(
        access_token="ya29.valid-api-token",
        refresh_token="1//api-refresh-token",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    ).to_encrypted()
    db.add(AccountCredential(
        account_id=account.id,
        ciphertext=ciphertext,
        key_version=key_version,
        credential_format=credential_format,
        token_expires_at=expires_at,
    ))
    db.add(MailFolder(
        workspace_id=workspace_id,
        account_id=account.id,
        remote_id="INBOX",
        name="INBOX",
        is_sync_enabled=True,
    ))
    db.commit()
    return account


def _unexpected_imap(*_args):
    """Gmail API 测试若调用 IMAP 则失败。"""
    raise AssertionError("gmail_oauth 不应调用 IMAP")


def test_m62_settings_proxy_pkce_and_one_time_state_store() -> None:
    """验证 M6.2 配置与 OUTBOUND_HTTP_PROXY 透传、PKCE S256 算法及一次性 state 防重放。"""
    settings_empty = Settings(_env_file=None, outbound_http_proxy="   ")
    assert settings_empty.outbound_http_proxy is None
    assert settings_empty.google_oauth_state_ttl_seconds == 600

    settings_proxy = Settings(_env_file=None, outbound_http_proxy="http://127.0.0.1:7890")
    assert settings_proxy.outbound_http_proxy == "http://127.0.0.1:7890"

    oauth_cli = GoogleOAuthClient(
        client_id="cid", client_secret="csec", proxy="http://127.0.0.1:7890"
    )
    assert oauth_cli.proxy == "http://127.0.0.1:7890"
    api_cli = GmailApiProvider("a@gmail.com", "tok", proxy="http://127.0.0.1:7890")
    assert api_cli.proxy == "http://127.0.0.1:7890"
    sender_cli = GmailApiSender("a@gmail.com", "tok", proxy="http://127.0.0.1:7890")
    assert sender_cli.proxy == "http://127.0.0.1:7890"
    assert isinstance(build_mail_sender("gmail_oauth", "a@gmail.com", "tok"), GmailApiSender)

    verifier, challenge = generate_pkce_pair()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected

    auth_url = build_google_authorize_url(
        client_id="cid-123",
        redirect_uri="http://localhost:8000/accounts/gmail/oauth/callback",
        scopes="openid email https://www.googleapis.com/auth/gmail.modify",
        state="state-xyz",
        code_challenge=challenge,
    )
    parsed = parse_qs(urlparse(auth_url).query)
    assert parsed["code_challenge"] == [challenge]
    assert parsed["code_challenge_method"] == ["S256"]
    assert parsed["access_type"] == ["offline"]
    assert parsed["prompt"] == ["consent"]

    store = InMemoryOAuthStateStore()
    payload = OAuthStatePayload(
        user_id="u1", workspace_id="w1", code_verifier=verifier, ai_enabled=True, sync_months=3
    )
    store.save("state-xyz", payload, ttl_seconds=60)
    assert store.consume("state-xyz") == payload
    # 一次性消费后重放必须返回 None
    assert store.consume("state-xyz") is None


def test_gmail_oauth_authorize_and_callback_flow_with_replay_and_reauth_preservation(
    db_bundle: tuple[sessionmaker[Session], Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 OAuth 能力探测、PKCE 发起、回调换票入库、重放拦截、重授权保留 refresh_token 与冲突防护。"""
    _, db_session = db_bundle
    _, workspace, _ = init_owner(
        db_session, "owner@example.com", "Pass123456!", workspace_name="WS1"
    )
    _, foreign_workspace, _ = init_owner(
        db_session, "foreign@example.com", "Pass123456!", workspace_name="WS2"
    )
    foreign_account = _add_gmail_account(db_session, foreign_workspace.id, "alice@gmail.com")
    state_store = InMemoryOAuthStateStore()
    exchange_calls: list[dict[str, str]] = []
    return_refresh_token = {"value": True}
    google_identity = {"address": "Alice@Gmail.com"}

    def oauth_handler(request: httpx.Request) -> httpx.Response:
        assert db_session.in_transaction() is False
        form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
        exchange_calls.append(form)
        body: dict[str, object] = {
            "access_token": f"ya29.access-{len(exchange_calls)}",
            "expires_in": 3600,
            "scope": "openid email https://www.googleapis.com/auth/gmail.modify",
            "token_type": "Bearer",
        }
        if return_refresh_token["value"]:
            body["refresh_token"] = "1//initial-refresh-token"
        return httpx.Response(200, json=body)

    def gmail_profile_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/users/me/profile")
        assert request.headers["Authorization"].startswith("Bearer ya29.access-")
        return httpx.Response(
            200, json={"emailAddress": google_identity["address"], "historyId": "9001"}
        )

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    def override_oauth_client() -> GoogleOAuthClient:
        return GoogleOAuthClient(
            client_id="google-cid",
            client_secret="google-csecret-never-leak",
            redirect_uri="https://api.mail.test/accounts/gmail/oauth/callback",
            transport=httpx.MockTransport(oauth_handler),
        )

    def override_gmail_builder():
        def _build(email_address: str, access_token: str) -> GmailApiProvider:
            return GmailApiProvider(
                email_address=email_address,
                access_token=access_token,
                transport=httpx.MockTransport(gmail_profile_handler),
            )

        return _build

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_oauth_state_store] = lambda: state_store
    app.dependency_overrides[get_google_oauth_client] = override_oauth_client
    app.dependency_overrides[get_gmail_api_provider_builder] = override_gmail_builder
    try:
        # 1. 未配置 OAuth 凭据时 capabilities=false 且 authorize 报 400
        monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "")
        monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
        monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "https://api.mail.test/accounts/gmail/oauth/callback")
        monkeypatch.setenv("GOOGLE_OAUTH_FRONTEND_REDIRECT", "https://mail.example/accounts")
        get_settings.cache_clear()

        with TestClient(app, base_url="https://api.mail.test") as client:
            tok = client.post(
                "/auth/token",
                data={"username": "owner@example.com", "password": "Pass123456!"},
            ).json()["access_token"]
            headers = {
                "Authorization": f"Bearer {tok}",
                "X-OAuth-Browser-Proof": _TEST_BROWSER_PROOF,
                "Origin": _TEST_FRONTEND_ORIGIN,
            }

            assert client.get("/accounts/capabilities", headers=headers).json() == {
                "gmail_oauth_enabled": False
            }
            unconf = client.get("/accounts/gmail/oauth/authorize", headers=headers)
            assert unconf.status_code == 400
            assert unconf.json()["error"]["code"] == "oauth_not_configured"

            # 2. 开启 OAuth 配置后发起授权并完成回调
            monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "google-cid")
            monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "google-csecret-never-leak")
            get_settings.cache_clear()

            assert client.get("/accounts/capabilities", headers=headers).json() == {
                "gmail_oauth_enabled": True
            }
            assert client.get("/accounts/gmail/oauth/authorize").status_code == 401
            assert client.get(
                "/accounts/gmail/oauth/authorize",
                headers={**headers, "X-Workspace-Id": str(foreign_workspace.id)},
            ).status_code == 403
            assert client.get(
                "/accounts/gmail/oauth/authorize",
                params={"account_id": str(foreign_account.id)},
                headers=headers,
            ).status_code == 404

            auth_resp = client.get(
                "/accounts/gmail/oauth/authorize?ai_enabled=true&sync_months=6",
                headers={**headers, "Origin": "https://mail.example"},
            )
            assert auth_resp.status_code == 200
            assert auth_resp.headers["cache-control"] == "no-store"
            auth_data = auth_resp.json()
            assert auth_data["state_expires_in"] == 600
            assert "browser_proof" not in auth_data
            for origin, proof, expected_code in (
                ("https://untrusted.example", _TEST_BROWSER_PROOF, 403),
                (_TEST_FRONTEND_ORIGIN, "c" * 64, 303),
                (_TEST_FRONTEND_ORIGIN, "", 303),
            ):
                wrong_launch = client.post(
                    auth_data["authorize_url"],
                    headers={"Origin": origin},
                    data={"launch_ticket": auth_data["launch_ticket"], "browser_proof": proof},
                    follow_redirects=False,
                )
                assert wrong_launch.status_code == expected_code
                assert "set-cookie" not in wrong_launch.headers
                if expected_code == 303:
                    assert wrong_launch.headers["location"].endswith("reason=invalid_state")
            launch, google_params = _start_authorization(client, auth_data)
            state_val = google_params["state"][0]
            assert google_params["code_challenge_method"] == ["S256"]
            assert launch.headers["referrer-policy"] == "no-referrer"
            cookie, = client.cookies.jar
            assert cookie.name.startswith("__Host-mailos-gmail-")
            assert "HttpOnly" in launch.headers["set-cookie"]
            assert "SameSite=lax" in launch.headers["set-cookie"]
            assert cookie.secure and cookie.path == "/"
            with TestClient(app, base_url="https://api.mail.test") as other_browser:
                launch_replay = other_browser.post(
                    auth_data["authorize_url"],
                    headers={"Origin": _TEST_FRONTEND_ORIGIN},
                    data={"launch_ticket": auth_data["launch_ticket"], "browser_proof": _TEST_BROWSER_PROOF},
                    follow_redirects=False,
                )
                assert launch_replay.headers["location"].endswith("reason=invalid_state")
                for cookie_header in ({}, {"Cookie": f"{cookie.name}={'a' * 43}"}):
                    wrong_browser = other_browser.get(
                        "/accounts/gmail/oauth/callback",
                        params={"code": "auth-code-001", "state": state_val},
                        headers=cookie_header,
                        follow_redirects=False,
                    )
                    assert wrong_browser.headers["location"].endswith("reason=invalid_state")
                assert exchange_calls == []

            cb_resp = client.get(
                f"/accounts/gmail/oauth/callback?code=auth-code-001&state={state_val}",
                follow_redirects=False,
            )
            assert cb_resp.status_code == 302
            loc = cb_resp.headers["location"]
            assert loc == "https://mail.example/accounts?oauth=success"
            assert "ya29" not in loc
            assert "refresh" not in loc
            assert "google-csecret" not in loc
            assert len(exchange_calls) == 1
            assert exchange_calls[0]["code"] == "auth-code-001"
            assert google_params["code_challenge"] == [
                _b64url(hashlib.sha256(exchange_calls[0]["code_verifier"].encode()).digest())
            ]

            # 核实数据库落库状态与加密信封
            acc = db_session.scalar(
                select(EmailAccount).where(
                    EmailAccount.workspace_id == workspace.id,
                    EmailAccount.email_address == "alice@gmail.com",
                )
            )
            assert acc is not None
            assert acc.provider == "gmail_oauth"
            assert acc.auth_type == "oauth2"
            assert acc.connection_status == "connected"
            cred = db_session.scalar(
                select(AccountCredential).where(AccountCredential.account_id == acc.id)
            )
            assert cred is not None
            assert cred.credential_format == "oauth2_json"
            assert cred.token_expires_at is not None
            env = CredentialEnvelope.from_model(cred)
            assert env.access_token == "ya29.access-1"
            assert env.refresh_token == "1//initial-refresh-token"

            inbox = db_session.scalar(
                select(MailFolder).where(
                    MailFolder.account_id == acc.id, MailFolder.remote_id == "INBOX"
                )
            )
            assert inbox is not None and inbox.is_sync_enabled is True

            # 3. 同一 state 重放必须拒绝（invalid_state）
            replay_resp = client.get(
                f"/accounts/gmail/oauth/callback?code=auth-code-001&state={state_val}",
                headers={"Cookie": f"{cookie.name}={cookie.value}"},
                follow_redirects=False,
            )
            assert replay_resp.status_code == 302
            assert replay_resp.headers["location"].endswith("oauth=error&reason=invalid_state")

            # 4. 账号被标记 reauth_required 后重新授权（模拟 Google 不再返回 refresh_token），应保留旧 refresh_token 并恢复 connected
            acc.connection_status = "reauth_required"
            db_session.commit()
            return_refresh_token["value"] = False
            target = {"account_id": str(acc.id), "ai_enabled": "false", "sync_months": "12"}
            auth_wrong_account = client.get("/accounts/gmail/oauth/authorize", headers=headers, params=target)
            _, wrong_google = _start_authorization(client, auth_wrong_account.json())
            google_identity["address"] = "other@gmail.com"
            wrong_account = client.get(
                "/accounts/gmail/oauth/callback",
                params={"code": "wrong-account", "state": wrong_google["state"][0]},
                follow_redirects=False,
            )
            assert wrong_account.headers["location"].endswith("reason=oauth_account_mismatch")
            db_session.refresh(acc)
            db_session.refresh(cred)
            assert acc.connection_status == "reauth_required"
            assert CredentialEnvelope.from_model(cred).access_token == "ya29.access-1"
            assert db_session.scalar(
                select(EmailAccount.id).where(
                    EmailAccount.workspace_id == workspace.id, EmailAccount.email_address == "other@gmail.com"
                )
            ) is None

            google_identity["address"] = "alice@gmail.com"
            cutoff_before_reauth = acc.initial_cutoff_at
            auth_resp2 = client.get("/accounts/gmail/oauth/authorize", headers=headers, params=target)
            _, google_params2 = _start_authorization(client, auth_resp2.json())
            state_val2 = google_params2["state"][0]
            cb_resp2 = client.get(
                f"/accounts/gmail/oauth/callback?code=auth-code-002&state={state_val2}",
                follow_redirects=False,
            )
            assert cb_resp2.status_code == 302
            assert cb_resp2.headers["location"].endswith("oauth=success")
            db_session.refresh(acc)
            db_session.refresh(cred)
            assert acc.connection_status == "connected"
            assert acc.ai_enabled is True and acc.initial_cutoff_at == cutoff_before_reauth
            env2 = CredentialEnvelope.from_model(cred)
            assert env2.access_token == "ya29.access-3"
            assert env2.refresh_token == "1//initial-refresh-token"

            parallel_states = []
            for _ in range(2):
                parallel = client.get("/accounts/gmail/oauth/authorize", headers=headers, params=target)
                _, params = _start_authorization(client, parallel.json())
                parallel_states.append(params["state"][0])
            latest = client.get(
                "/accounts/gmail/oauth/callback",
                params={"code": "newer-reauth", "state": parallel_states[1]},
                follow_redirects=False,
            )
            assert latest.headers["location"].endswith("oauth=success")
            stale = client.get(
                "/accounts/gmail/oauth/callback",
                params={"code": "older-reauth", "state": parallel_states[0]},
                follow_redirects=False,
            )
            assert stale.headers["location"].endswith("reason=oauth_target_changed")
            db_session.refresh(cred)
            assert CredentialEnvelope.from_model(cred).access_token == "ya29.access-4"

            clock = datetime.now(UTC) + timedelta(seconds=20)
            monkeypatch.setattr("app.accounts.service.utc_now", lambda: clock)
            monkeypatch.setattr(func, "clock_timestamp", lambda: literal(clock, DateTime(timezone=True)))
            pending_disconnect = client.get("/accounts/gmail/oauth/authorize", headers=headers, params=target)
            _, pending_params = _start_authorization(client, pending_disconnect.json())
            generic = client.get("/accounts/gmail/oauth/authorize", headers=headers)
            _, generic_params = _start_authorization(client, generic.json())
            clock -= timedelta(seconds=1)
            disconnect_account(db_session, workspace_id=workspace.id, account_id=acc.id)
            for callback_params in (pending_params, generic_params):
                after_disconnect = client.get(
                    "/accounts/gmail/oauth/callback",
                    params={"code": "after-disconnect", "state": callback_params["state"][0]},
                    follow_redirects=False,
                )
                assert after_disconnect.headers["location"].endswith("reason=oauth_target_changed")
            db_session.refresh(acc)
            assert acc.connection_status == "disconnected"
            assert db_session.scalar(select(AccountCredential).where(AccountCredential.account_id == acc.id)) is None

            disconnected_auth = client.get("/accounts/gmail/oauth/authorize", headers=headers, params=target)
            _, disconnected_params = _start_authorization(client, disconnected_auth.json())
            fresh_generic = client.get("/accounts/gmail/oauth/authorize", headers=headers)
            _, fresh_generic_params = _start_authorization(client, fresh_generic.json())
            other_account = _add_gmail_account(db_session, workspace.id, "other@gmail.com")
            disconnect_account(db_session, workspace_id=workspace.id, account_id=other_account.id)
            return_refresh_token["value"] = True
            reconnected = client.get(
                "/accounts/gmail/oauth/callback",
                params={"code": "new-after-disconnect", "state": fresh_generic_params["state"][0]},
                follow_redirects=False,
            )
            assert reconnected.headers["location"].endswith("oauth=success")
            db_session.refresh(acc)
            assert acc.connection_status == "connected"
            disconnect_account(db_session, workspace_id=workspace.id, account_id=acc.id)
            twice_disconnected = client.get(
                "/accounts/gmail/oauth/callback",
                params={"code": "older-from-disconnected", "state": disconnected_params["state"][0]},
                follow_redirects=False,
            )
            assert twice_disconnected.headers["location"].endswith("reason=oauth_target_changed")
            db_session.refresh(acc)
            assert acc.connection_status == "disconnected"

            # 5. 用户点击取消授权（access_denied）消费 state 并返回清晰错误
            auth_resp3 = client.get("/accounts/gmail/oauth/authorize", headers=headers)
            _, google_params3 = _start_authorization(client, auth_resp3.json())
            state_val3 = google_params3["state"][0]
            cancel_cookie, = client.cookies.jar
            pending_auth = client.get("/accounts/gmail/oauth/authorize", headers=headers)
            _, pending_google_params = _start_authorization(client, pending_auth.json())
            denied = client.get(
                f"/accounts/gmail/oauth/callback?error=access_denied&state={state_val3}",
                follow_redirects=False,
            )
            assert denied.status_code == 302
            assert denied.headers["location"].endswith("oauth=error&reason=access_denied")
            replay_cancel = client.get(
                "/accounts/gmail/oauth/callback",
                params={"error": "access_denied", "state": state_val3},
                headers={"Cookie": f"{cancel_cookie.name}={cancel_cookie.value}"},
                follow_redirects=False,
            )
            assert replay_cancel.headers["location"].endswith("reason=invalid_state")
            assert client.get(
                "/accounts/gmail/oauth/callback",
                params={"state": pending_google_params["state"][0]},
                follow_redirects=False,
            ).headers["location"].endswith("reason=missing_code")
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


@pytest.mark.parametrize("change", ["remove_membership", "disable_user", "change_password"])
def test_gmail_callback_rechecks_authorization_after_google_exchange(
    db_bundle: tuple[sessionmaker[Session], Session],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """换票期间失去成员资格、账号停用或令牌吊销时，回调不写入邮箱凭据。"""
    session_factory, db_session = db_bundle
    user, workspace, _ = init_owner(db_session, "owner@example.com", "Pass123456!")
    user_id, workspace_id = user.id, workspace.id
    settings = get_settings().model_copy(
        update={"google_oauth_client_id": "test-client", "google_oauth_client_secret": "test-secret"}
    )
    monkeypatch.setattr("app.accounts.service.get_settings", lambda: settings)
    state_store = InMemoryOAuthStateStore()
    ticket, _ = create_gmail_oauth_launch(
        db_session,
        user_id=user_id,
        user_token_version=user.token_version,
        workspace_id=workspace_id,
        ai_enabled=False,
        sync_months=3,
        target_account_id=None,
        browser_proof=_TEST_BROWSER_PROOF,
        frontend_origin=_TEST_FRONTEND_ORIGIN,
        state_store=state_store,
    )
    launch = launch_gmail_oauth(
        ticket, browser_proof=_TEST_BROWSER_PROOF,
        frontend_origin=_TEST_FRONTEND_ORIGIN, state_store=state_store,
    )
    assert launch is not None
    _, callback_state, nonce = launch

    def exchange_handler(_request: httpx.Request) -> httpx.Response:
        assert not db_session.in_transaction()
        with session_factory() as writer:
            if change == "remove_membership":
                writer.execute(
                    delete(WorkspaceMember).where(
                        WorkspaceMember.user_id == user_id, WorkspaceMember.workspace_id == workspace_id
                    )
                )
            elif change == "disable_user":
                writer.execute(update(User).where(User.id == user_id).values(is_active=False))
            else:
                writer.execute(
                    update(User).where(User.id == user_id).values(token_version=User.token_version + 1)
                )
            writer.commit()
        return httpx.Response(200, json={"access_token": "mock-access", "refresh_token": "mock-refresh"})

    def profile_handler(_request: httpx.Request) -> httpx.Response:
        assert not db_session.in_transaction()
        return httpx.Response(200, json={"emailAddress": "alice@gmail.com", "historyId": "100"})

    assert complete_gmail_oauth_callback(
        db_session,
        code="mock-code",
        state=callback_state,
        browser_nonce=nonce,
        error=None,
        state_store=state_store,
        oauth_client=GoogleOAuthClient(
            client_id="test-client", client_secret="test-secret", transport=httpx.MockTransport(exchange_handler)
        ),
        gmail_api_builder=lambda email, token: GmailApiProvider(
            email, token, transport=httpx.MockTransport(profile_handler)
        ),
    ) == (False, "workspace_forbidden")
    assert not db_session.in_transaction()
    assert db_session.scalar(select(EmailAccount)) is None
    assert db_session.scalar(select(AccountCredential)) is None


def test_gmail_oauth_token_refresh_and_7day_invalid_grant_degradation(
    db_bundle: tuple[sessionmaker[Session], Session],
) -> None:
    """验证临期自动刷新回写密文，以及 invalid_grant（如 7 天过期/撤权）自动降级为 reauth_required。"""
    session_factory, db_session = db_bundle
    _, workspace, _ = init_owner(
        db_session, "owner@example.com", "Pass123456!", workspace_name="WS1"
    )

    acc = EmailAccount(
        workspace_id=workspace.id,
        provider="gmail_oauth",
        email_address="oauth@gmail.com",
        auth_type="oauth2",
        connection_status="connected",
        ai_enabled=False,
    )
    db_session.add(acc)
    db_session.flush()

    # 1. 尚有 30 分钟有效期时，不调用外部刷新接口
    valid_ct, ver, fmt, exp = CredentialEnvelope.from_oauth2_tokens(
        access_token="ya29.still-valid",
        refresh_token="1//my-refresh",
        expires_at=datetime.now(UTC) + timedelta(minutes=30),
    ).to_encrypted()
    cred = AccountCredential(
        account_id=acc.id,
        ciphertext=valid_ct,
        key_version=ver,
        credential_format=fmt,
        token_expires_at=exp,
    )
    db_session.add(cred)
    db_session.commit()

    refresh_calls: list[str] = []

    def refresh_ok_handler(request: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(request.content.decode("utf-8")).items()}
        refresh_calls.append(form["refresh_token"])
        return httpx.Response(
            200,
            json={"access_token": "ya29.refreshed-new", "expires_in": 3600},
        )

    ok_client = GoogleOAuthClient(
        client_id="cid",
        client_secret="csecret-hidden",
        transport=httpx.MockTransport(refresh_ok_handler),
    )
    tok1, email1 = ensure_fresh_gmail_oauth_token(
        session_factory, workspace_id=workspace.id, account_id=acc.id, oauth_client=ok_client
    )
    assert tok1 == "ya29.still-valid"
    assert email1 == "oauth@gmail.com"
    assert refresh_calls == []

    # 2. 距过期不足 120 秒时自动刷新并加密回写新令牌、保留原 refresh_token
    near_ct, ver, fmt, near_exp = CredentialEnvelope.from_oauth2_tokens(
        access_token="ya29.expiring-soon",
        refresh_token="1//my-refresh",
        expires_at=datetime.now(UTC) + timedelta(seconds=30),
    ).to_encrypted()
    with session_factory() as upd:
        c = upd.scalar(select(AccountCredential).where(AccountCredential.account_id == acc.id))
        assert c is not None
        c.ciphertext = near_ct
        c.token_expires_at = near_exp
        upd.commit()

    tok2, _ = ensure_fresh_gmail_oauth_token(
        session_factory, workspace_id=workspace.id, account_id=acc.id, oauth_client=ok_client
    )
    assert tok2 == "ya29.refreshed-new"
    assert refresh_calls == ["1//my-refresh"]
    with session_factory() as chk:
        c = chk.scalar(select(AccountCredential).where(AccountCredential.account_id == acc.id))
        assert c is not None
        restored = CredentialEnvelope.from_model(c)
        assert restored.access_token == "ya29.refreshed-new"
        assert restored.refresh_token == "1//my-refresh"

    # 3. 模拟 Google 返回 invalid_grant（Testing 应用 7 天过期或用户撤销）
    def invalid_grant_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error": "invalid_grant",
                "error_description": "Token has been expired or revoked.",
            },
        )

    revoked_client = GoogleOAuthClient(
        client_id="cid",
        client_secret="csecret-hidden",
        transport=httpx.MockTransport(invalid_grant_handler),
    )
    with pytest.raises(OAuthReauthRequiredError) as exc_info:
        ensure_fresh_gmail_oauth_token(
            session_factory,
            workspace_id=workspace.id,
            account_id=acc.id,
            oauth_client=revoked_client,
            force_refresh=True,
        )
    assert exc_info.value.code == "gmail_reauth_required"
    assert "csecret-hidden" not in exc_info.value.message
    assert "1//my-refresh" not in exc_info.value.message

    with session_factory() as chk:
        reloaded = chk.get(EmailAccount, acc.id)
        assert reloaded is not None
        assert reloaded.connection_status == "reauth_required"

    # 被标记 reauth_required 后，单账号触发报错、全量触发安全跳过
    with pytest.raises(AppError) as exc_sync:
        create_sync_run(db_session, workspace_id=workspace.id, account_id=acc.id)
    assert exc_sync.value.code == "gmail_reauth_required"
    trigger_all = create_workspace_sync_runs(db_session, workspace_id=workspace.id)
    assert trigger_all.triggered == []


@pytest.mark.parametrize("late_result", ["success", "invalid_grant"])
@pytest.mark.parametrize("change", ["reauthorize", "disconnect"])
def test_gmail_late_refresh_respects_credential_version(
    db_bundle: tuple[sessionmaker[Session], Session],
    late_result: str,
    change: str,
) -> None:
    """旧刷新响应迟到时保留新的授权结果或断开状态，并避免使用已撤销的凭据。"""
    session_factory, db_session = db_bundle
    _, workspace, _ = init_owner(db_session, "owner@example.com", "Pass123456!")
    workspace_id = workspace.id
    account_id = _add_gmail_account(db_session, workspace_id, "oauth@gmail.com").id
    replies = []

    def refresh_handler(request: httpx.Request) -> httpx.Response:
        replies.append(parse_qs(request.content.decode())["refresh_token"])
        with session_factory() as writer:
            if change == "disconnect":
                disconnect_account(writer, workspace_id=workspace_id, account_id=account_id)
            else:
                cred = writer.scalar(select(AccountCredential).where(AccountCredential.account_id == account_id))
                assert cred is not None
                renewed = CredentialEnvelope.from_oauth2_tokens(
                    access_token="new-authorization",
                    refresh_token="new-refresh",
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
                cred.ciphertext, cred.key_version, cred.credential_format, cred.token_expires_at = renewed.to_encrypted()
                writer.commit()
        if late_result == "invalid_grant":
            return httpx.Response(400, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"access_token": "late-token", "expires_in": 3600})

    client = GoogleOAuthClient(client_id="test", client_secret="test", transport=httpx.MockTransport(refresh_handler))
    kwargs = {
        "workspace_id": workspace_id,
        "account_id": account_id,
        "oauth_client": client,
        "force_refresh": True,
    }
    if change == "disconnect":
        with pytest.raises(AppError) as exc:
            ensure_fresh_gmail_oauth_token(session_factory, **kwargs)
        assert exc.value.code == "account_disconnected"
    else:
        assert ensure_fresh_gmail_oauth_token(session_factory, **kwargs) == ("new-authorization", "oauth@gmail.com")
    assert replies == [["1//api-refresh-token"]]
    with session_factory() as check:
        account = check.get(EmailAccount, account_id)
        assert account is not None
        credential = check.scalar(select(AccountCredential).where(AccountCredential.account_id == account_id))
        if change == "disconnect":
            assert account.connection_status == "disconnected" and credential is None
        else:
            assert account.connection_status == "connected" and credential is not None
            assert CredentialEnvelope.from_model(credential).access_token == "new-authorization"


@pytest.mark.parametrize("mode", ["initial", "incremental", "expired", "legacy", "rejected_token"])
def test_gmail_pagination_resumes_unprocessed_pages_and_messages(
    db_bundle: tuple[sessionmaker[Session], Session], tmp_path: Path, mode: str
) -> None:
    """从第 21 页及该页未入库邮件分别续跑，只在末页提交后推进游标。"""
    session_factory, db_session = db_bundle
    _, workspace, _ = init_owner(db_session, "owner@example.com", "Pass123456!")
    workspace_id = workspace.id
    account_id = _add_gmail_account(db_session, workspace_id, "oauth@gmail.com").id
    folder_id = db_session.scalar(select(MailFolder.id).where(MailFolder.account_id == account_id))
    old_cursor = None if mode in {"initial", "rejected_token"} else "1000"
    if old_cursor:
        resume = {"gmail_paging_version": 1}
        if mode == "legacy":
            resume = {"mode": "incremental", "target_cursor": "1001", "remaining_gmail_ids": ["legacy-pending"]}
        db_session.add(SyncState(
            workspace_id=workspace_id, account_id=account_id, folder_id=folder_id,
            remote_cursor=old_cursor, resume_state=resume,
        ))
        db_session.commit()
    page_requests: list[int] = []
    fetches: list[str] = []
    profile_queries = []
    search_window = set()

    def gmail_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/profile"):
            profile_queries.append(path)
            return httpx.Response(200, json={"emailAddress": "oauth@gmail.com", "historyId": "9000"})
        if path.endswith(("/history", "/messages")):
            history = path.endswith("/history")
            if history:
                assert request.url.params["startHistoryId"] == "1000"
            page_token = request.url.params.get("pageToken")
            if mode == "legacy" and history:
                assert page_token is None
                return httpx.Response(200, json={
                    "historyId": "9000",
                    "history": [{"messagesAdded": [{"message": {"id": "legacy-history"}}]}],
                })
            if mode == "expired" and history:
                if page_token == "expired-page":
                    return httpx.Response(404)
                return httpx.Response(200, json={
                    "nextPageToken": "expired-page",
                    "historyId": "1500",
                    "history": [{"messagesAdded": [{"message": {"id": "before-expiry"}}]}],
                })
            assert history == (mode == "incremental")
            if not history:
                search_window.add(request.url.params["q"])
            page = int(page_token or "1")
            page_requests.append(page)
            if page == 21 and page_requests.count(21) == 1:
                return httpx.Response(429)
            if mode == "rejected_token" and page == 21 and page_requests.count(21) == 2:
                return httpx.Response(400)
            ids = [] if page == 2 else [{"id": f"page-{page}"}]
            if history:
                body = {
                    "historyId": "9000" if page == 21 else "8500",
                    "history": [{"messagesAdded": [{"message": item} for item in ids]}],
                }
            else:
                body = {"messages": ids}
            if page < 21:
                body["nextPageToken"] = str(page + 1)
            return httpx.Response(200, json=body)

        gmail_id = path.rsplit("/", 1)[-1]
        fetches.append(gmail_id)
        if gmail_id == "page-21" and fetches.count(gmail_id) == 1:
            return httpx.Response(200, json={"id": gmail_id})
        raw = (
            f"From: sender@example.com\r\nTo: oauth@gmail.com\r\nSubject: {gmail_id}\r\n"
            f"Message-ID: <{gmail_id}@example.com>\r\n\r\nMail text."
        )
        return httpx.Response(200, json={"raw": _b64url(raw.encode()), "labelIds": ["INBOX"]})

    def run() -> uuid.UUID:
        record = create_sync_run(db_session, workspace_id=workspace_id, account_id=account_id)
        execute_sync_run(
            run_id=record.id, requested_mode="auto", session_factory=session_factory,
            provider_builder=_unexpected_imap, storage=LocalDiskStorage(tmp_path),
            gmail_api_builder=lambda email, token, **_: GmailApiProvider(
                email, token, transport=httpx.MockTransport(gmail_handler)
            ),
        )
        return record.id

    first_run = run()
    with session_factory() as check:
        state = check.scalar(select(SyncState).where(SyncState.account_id == account_id))
        assert state is not None and state.remote_cursor == old_cursor
        assert state.resume_state["next_page_token"] == "21"
        assert state.resume_state["remaining_gmail_ids"] == []
        assert check.get(SyncRun, first_run).error_code == "gmail_api_rate_limited"
    second_run = run()
    with session_factory() as check:
        state = check.scalar(select(SyncState).where(SyncState.account_id == account_id))
        assert state is not None and state.remote_cursor == old_cursor
        assert state.resume_state["remaining_gmail_ids"] == ["page-21"]
        assert check.get(SyncRun, second_run).error_code == "gmail_api_decode_failed"
    third_run = run()
    with session_factory() as check:
        state = check.scalar(select(SyncState).where(SyncState.account_id == account_id))
        assert state is not None and state.remote_cursor == "9000"
        assert state.resume_state == {"gmail_paging_version": 1}
        assert check.get(SyncRun, third_run).status == "completed"
        expected_ids = {f"gmail:page-{page}" for page in range(1, 22) if page != 2}
        if mode == "expired":
            expected_ids.add("gmail:before-expiry")
        if mode == "legacy":
            expected_ids.update({"gmail:legacy-pending", "gmail:legacy-history"})
        assert set(check.scalars(
            select(MailMessage.remote_key).where(
                MailMessage.workspace_id == workspace_id, MailMessage.account_id == account_id
            )
        )) == expected_ids
    assert page_requests == [
        *range(1, 22), 21, *(range(1, 22) if mode == "rejected_token" else [])
    ]
    assert fetches.count("page-21") == 2
    assert fetches.count("page-1") == 1
    assert len(profile_queries) == (0 if mode in {"incremental", "legacy"} else 1)
    assert len(search_window) == (0 if mode == "incremental" else 1)


@pytest.mark.parametrize(
    ("outcome", "expected_status", "error_code"),
    [
        ("read_timeout", "needs_reconciliation", "gmail_send_outcome_unknown"),
        ("upstream_error", "needs_reconciliation", "gmail_send_outcome_unknown"),
        ("rejected", "failed", "gmail_api_request_failed"),
        ("connect_timeout", "failed", "gmail_api_connection_failed"),
    ],
)
def test_gmail_send_uncertainty_is_distinct_from_confirmed_failure(
    db_bundle: tuple[sessionmaker[Session], Session],
    outcome: str,
    expected_status: str,
    error_code: str,
) -> None:
    """Gmail 发信响应不明进入人工核对，明确拒绝进入失败，同一审批均不会重发。"""
    session_factory, db_session = db_bundle
    _, workspace, _ = init_owner(db_session, "owner@example.com", "Pass123456!")
    _, foreign_workspace, _ = init_owner(db_session, "foreign@example.com", "Pass123456!")
    account = _add_gmail_account(db_session, workspace.id, "oauth@gmail.com")
    request = CreateSendMailApprovalRequest(
        idempotency_key="gmail-send-outcome", account_id=account.id,
        to_recipients=["recipient@example.com"], subject="Send status", body_text="Mail text",
    )
    approval, _ = create_send_mail_approval(db_session, workspace_id=workspace.id, request=request)
    send_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/messages/send")
        send_requests.append(request.method)
        if outcome == "connect_timeout":
            raise httpx.ConnectTimeout("mock connect deadline", request=request)
        if outcome == "read_timeout":
            raise httpx.ReadTimeout("mock response lost after send", request=request)
        return httpx.Response(503 if outcome == "upstream_error" else 400)

    def builder(_provider: str, email: str, token: str) -> GmailApiSender:
        return GmailApiSender(email, token, transport=httpx.MockTransport(handler))

    with pytest.raises(AppError) as foreign:
        approve_and_execute(
            session_factory, workspace_id=foreign_workspace.id, approval_id=approval.id, sender_builder=builder
        )
    assert foreign.value.status_code == 404 and not send_requests
    with pytest.raises(AppError) as first:
        approve_and_execute(
            session_factory, workspace_id=workspace.id, approval_id=approval.id, sender_builder=builder
        )
    assert first.value.code == error_code
    with session_factory() as check:
        saved = check.get(Approval, approval.id)
        assert saved is not None and saved.status == expected_status
        assert saved.payload["error_code"] == error_code
    with pytest.raises(AppError) as retry:
        approve_and_execute(
            session_factory, workspace_id=workspace.id, approval_id=approval.id, sender_builder=builder
        )
    assert retry.value.status_code == 409
    if expected_status == "needs_reconciliation":
        assert retry.value.code == "approval_needs_reconciliation"
        with session_factory() as check:
            settled = reconcile_approval(
                check, workspace_id=workspace.id, approval_id=approval.id,
                request=ReconcileApprovalRequest(resolution="mark_executed"),
            )
            assert settled.status == "executed"
    assert send_requests == ["POST"]


@pytest.mark.parametrize(
    "interruption",
    ["recover", "reconciled", "recover_reject", "reconciled_reject", "rate_limit", "read_timeout", "missing"],
)
def test_gmail_trash_preserves_confirmed_progress_and_respects_approval_state(
    db_bundle: tuple[sessionmaker[Session], Session], tmp_path: Path, interruption: str
) -> None:
    """逐封提交 Gmail 移信结果，保留挂起前的确认记录并禁止后续远端及本地删除。"""
    session_factory, db_session = db_bundle
    _, workspace, _ = init_owner(db_session, "owner@example.com", "Pass123456!")
    workspace_id = workspace.id
    account_id = _add_gmail_account(db_session, workspace_id, "oauth@gmail.com").id
    folder_id = db_session.scalar(select(MailFolder.id).where(MailFolder.account_id == account_id))
    messages = [
        MailMessage(
            workspace_id=workspace_id, account_id=account_id, folder_id=folder_id,
            remote_key=f"gmail:message{number}", subject="Delete message", sender="sender@example.com",
            body_text="body", raw_mime_storage_key=f"{workspace_id}/message{number}.eml",
            content_hash=f"hash{number}", received_at=datetime.now(UTC),
        )
        for number in (1, 2)
    ]
    db_session.add_all(messages)
    db_session.commit()
    message_ids = [message.id for message in messages]
    approval, _ = create_delete_mail_approval(
        db_session, workspace_id=workspace_id,
        request=CreateDeleteMailApprovalRequest(
            idempotency_key="gmail-trash-confirmed", message_ids=message_ids, sync_remote_trash=True
        ),
    )
    requests: list[str] = []
    reviewed_versions: list[datetime] = []
    interrupted = interruption in {"recover", "reconciled", "recover_reject", "reconciled_reject"}
    manually_resolved = interruption in {"reconciled", "reconciled_reject"}
    late_rejection = interruption in {"recover_reject", "reconciled_reject"}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path.endswith("/trash")
        gmail_id = request.url.path.split("/")[-2]
        requests.append(gmail_id)
        if gmail_id == "message1":
            if interrupted:
                assert recover_stalled_approvals(
                    session_factory, workspace_id=workspace_id, stale_after_seconds=0
                ) == 1
                with session_factory() as check:
                    recovered = check.get(Approval, approval.id)
                    assert recovered.payload["execution"]["gmail_trash_in_flight"]["gmail_id"] == "message1"
                    reviewed_versions.append(recovered.updated_at)
                    if manually_resolved:
                        settled = reconcile_approval(
                            check, workspace_id=workspace_id, approval_id=approval.id,
                            request=ReconcileApprovalRequest(
                                resolution="mark_failed", expected_updated_at=recovered.updated_at,
                                note="Operator checked before the response arrived",
                            ),
                        )
                        assert settled.status == "failed"
            if late_rejection:
                return httpx.Response(429)
            return httpx.Response(404 if interruption == "missing" else 200)
        with session_factory() as check:
            saved = check.get(Approval, approval.id)
            assert saved is not None
            batches = saved.payload["execution"]["completed_remote_batches"]
            assert batches[0]["gmail_ids"] == ["message1"]
            assert batches[0]["moved_count"] == (0 if interruption == "missing" else 1)
        if interruption == "read_timeout":
            raise httpx.ReadTimeout("mock trash response lost", request=request)
        return httpx.Response(429 if interruption == "rate_limit" else 200)

    execution = {
        "workspace_id": workspace_id,
        "approval_id": approval.id,
        "sender_builder": build_mail_sender,
        "provider_builder": _unexpected_imap,
        "storage": LocalDiskStorage(tmp_path),
        "gmail_api_builder": lambda email, token: GmailApiProvider(
            email, token, transport=httpx.MockTransport(handler)
        ),
    }
    if interruption == "missing":
        executed = approve_and_execute(session_factory, **execution)
        assert executed.status == "executed"
        assert executed.payload["remote_trashed_count"] == 1
        assert requests == ["message1", "message2"]
        return
    with pytest.raises(AppError) as error:
        approve_and_execute(session_factory, **execution)
    assert error.value.code == {
        "recover": "approval_state_changed",
        "reconciled": "approval_state_changed",
        "recover_reject": "approval_state_changed",
        "reconciled_reject": "approval_state_changed",
        "rate_limit": "gmail_api_rate_limited",
        "read_timeout": "gmail_trash_outcome_unknown",
    }[interruption]
    assert requests == (["message1"] if interrupted else ["message1", "message2"])
    with session_factory() as check:
        saved = check.get(Approval, approval.id)
        assert saved is not None
        assert saved.status == ("failed" if manually_resolved else "needs_reconciliation")
        assert saved.payload.get("remote_trashed_count", 0) == (0 if late_rejection else 1)
        execution = saved.payload["execution"]
        if late_rejection:
            assert execution["gmail_trash_rejected"]["gmail_id"] == "message1"
            assert execution["gmail_trash_rejected"]["error_code"] == "gmail_api_rate_limited"
        else:
            assert execution["completed_remote_batches"][0]["gmail_ids"] == ["message1"]
        if interruption == "read_timeout":
            assert execution["gmail_trash_in_flight"]["gmail_id"] == "message2"
        else:
            assert execution["gmail_trash_in_flight"] is None
        if manually_resolved:
            assert execution["gmail_receipt_after_resolution"] is True
            assert saved.payload["reconcile_note"] == "Operator checked before the response arrived"
        assert all(check.get(MailMessage, message_id) is not None for message_id in message_ids)
        assert check.scalar(select(MailDeletionTombstone)) is None
        if interrupted and not manually_resolved:
            with pytest.raises(AppError) as stale_review:
                reconcile_approval(
                    check, workspace_id=workspace_id, approval_id=approval.id,
                    request=ReconcileApprovalRequest(
                        resolution="mark_failed", expected_updated_at=reviewed_versions[0]
                    ),
                )
            assert stale_review.value.code == "approval_state_changed"


def test_gmail_api_history_incremental_404_fallback_send_and_delete_approval(
    db_bundle: tuple[sessionmaker[Session], Session],
    tmp_path: Path,
) -> None:
    """端到端覆盖 Gmail REST API 首次同步、historyId 增量、404 降级对账、发信与远端删信审批闭环。"""
    session_factory, db_session = db_bundle
    _, workspace, _ = init_owner(
        db_session, "owner@example.com", "Pass123456!", workspace_name="WS1"
    )
    storage = LocalDiskStorage(tmp_path / "storage")

    ct, ver, fmt, exp = CredentialEnvelope.from_oauth2_tokens(
        access_token="ya29.valid-api-token",
        refresh_token="1//api-refresh-token",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    ).to_encrypted()
    account = EmailAccount(
        workspace_id=workspace.id,
        provider="gmail_oauth",
        email_address="oauth@gmail.com",
        auth_type="oauth2",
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
    db_session.add(
        MailFolder(
            workspace_id=workspace.id,
            account_id=account.id,
            remote_id="INBOX",
            name="INBOX",
            is_sync_enabled=True,
        )
    )
    db_session.commit()

    raw_msg_1 = (
        b"From: Sender One <one@example.com>\r\n"
        b"To: oauth@gmail.com\r\n"
        b"Subject: First Gmail API Mail\r\n"
        b"Date: Sat, 28 Nov 2026 08:00:00 +0000\r\n"
        b"Message-ID: <gapi-1@example.com>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Body of first Gmail REST message."
    )
    raw_msg_2 = (
        b"From: Sender Two <two@example.com>\r\n"
        b"To: oauth@gmail.com\r\n"
        b"Subject: Incremental History Mail\r\n"
        b"Date: Sat, 28 Nov 2026 09:00:00 +0000\r\n"
        b"Message-ID: <gapi-2@example.com>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Body via users.history.list."
    )
    raw_msg_3 = (
        b"From: Sender Three <three@example.com>\r\n"
        b"To: oauth@gmail.com\r\n"
        b"Subject: Reconciled After 404 History\r\n"
        b"Date: Sat, 28 Nov 2026 10:00:00 +0000\r\n"
        b"Message-ID: <gapi-3@example.com>\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
        b"Recovered after historyId expiration."
    )

    api_state: dict[str, object] = {
        "profile_history_id": "1001",
        "list_ids": ["gm_1"],
        "history_mode": "ok",  # ok | expired_404
        "sent_raws": [],
        "trashed_ids": [],
        "raw_map": {
            "gm_1": (raw_msg_1, ["INBOX", "UNREAD", "STARRED"]),
            "gm_2": (raw_msg_2, ["INBOX"]),
            "gm_3": (raw_msg_3, ["INBOX", "UNREAD"]),
        },
    }

    def gmail_api_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer ya29.valid-api-token"
        path = request.url.path
        if path.endswith("/users/me/profile"):
            return httpx.Response(
                200,
                json={
                    "emailAddress": "oauth@gmail.com",
                    "historyId": api_state["profile_history_id"],
                },
            )
        if path.endswith("/users/me/messages") and request.method == "GET":
            return httpx.Response(
                200,
                json={"messages": [{"id": mid} for mid in api_state["list_ids"]]},
            )
        if path.endswith("/users/me/history"):
            if api_state["history_mode"] == "expired_404":
                return httpx.Response(404, json={"error": {"code": 404, "message": "Not Found"}})
            return httpx.Response(
                200,
                json={
                    "historyId": "1005",
                    "history": [
                        {
                            "messagesAdded": [
                                {"message": {"id": "gm_2", "labelIds": ["INBOX"]}}
                            ]
                        }
                    ],
                },
            )
        if path.endswith("/users/me/messages/send") and request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            api_state["sent_raws"].append(body["raw"])  # type: ignore[union-attr]
            return httpx.Response(200, json={"id": "sent_999"})
        if path.endswith("/trash") and request.method == "POST":
            gid = path.split("/")[-2]
            api_state["trashed_ids"].append(gid)  # type: ignore[union-attr]
            return httpx.Response(200, json={"id": gid, "labelIds": ["TRASH"]})
        if "/users/me/messages/" in path and request.method == "GET":
            gid = path.rsplit("/", 1)[-1]
            raw_map: dict[str, tuple[bytes, list[str]]] = api_state["raw_map"]  # type: ignore[assignment]
            if gid not in raw_map:
                return httpx.Response(404, json={})
            raw_bytes, labels = raw_map[gid]
            return httpx.Response(
                200,
                json={
                    "id": gid,
                    "raw": _b64url(raw_bytes),
                    "labelIds": labels,
                    "internalDate": "1795852800000",
                },
            )
        return httpx.Response(500, json={"error": "unexpected path"})

    transport = httpx.MockTransport(gmail_api_handler)

    def api_builder(email_address: str, access_token: str, **kwargs) -> GmailApiProvider:
        return GmailApiProvider(
            email_address=email_address,
            access_token=access_token,
            transport=transport,
            on_unauthorized=kwargs.get("on_unauthorized"),
        )

    def sender_builder(provider: str, email_address: str, access_token: str) -> GmailApiSender:
        assert provider == "gmail_oauth"
        return GmailApiSender(
            email_address=email_address,
            access_token=access_token,
            transport=transport,
        )

    def unused_imap_builder(*_args):
        raise AssertionError("gmail_oauth 不应调用 IMAP builder")

    # 1. 首次同步：落盘 gm_1，设置 remote_cursor="1001"
    run1 = create_sync_run(db_session, workspace_id=workspace.id, account_id=account.id)
    execute_sync_run(
        run_id=run1.id,
        requested_mode="auto",
        session_factory=session_factory,
        provider_builder=unused_imap_builder,
        storage=storage,
        gmail_api_builder=api_builder,
    )
    with session_factory() as chk:
        assert chk.get(SyncRun, run1.id).status == "completed"  # type: ignore[union-attr]
        state = chk.scalar(select(SyncState).where(SyncState.account_id == account.id))
        assert state is not None and state.remote_cursor == "1001"
        msgs = list(chk.scalars(select(MailMessage).where(MailMessage.account_id == account.id)))
        assert len(msgs) == 1
        assert msgs[0].remote_key == "gmail:gm_1"
        assert msgs[0].is_read is False
        assert msgs[0].is_starred is True
        msg1_id = msgs[0].id
        msg1_raw_key = msgs[0].raw_mime_storage_key

    # 2. 增量同步：基于 historyId=1001 拉取 gm_2 并推进 remote_cursor="1005"
    run2 = create_sync_run(db_session, workspace_id=workspace.id, account_id=account.id)
    execute_sync_run(
        run_id=run2.id,
        requested_mode="incremental",
        session_factory=session_factory,
        provider_builder=unused_imap_builder,
        storage=storage,
        gmail_api_builder=api_builder,
    )
    with session_factory() as chk:
        state = chk.scalar(select(SyncState).where(SyncState.account_id == account.id))
        assert state is not None and state.remote_cursor == "1005"
        keys = set(
            chk.scalars(select(MailMessage.remote_key).where(MailMessage.account_id == account.id))
        )
        assert keys == {"gmail:gm_1", "gmail:gm_2"}

    # 3. 永久删除 gm_1 审批闭环（联动 Gmail REST trash + 写墓碑 + 清理磁盘）
    del_app, _ = create_delete_mail_approval(
        db_session,
        workspace_id=workspace.id,
        request=CreateDeleteMailApprovalRequest(
            idempotency_key="gmail-oauth-del-1",
            message_ids=[msg1_id],
            sync_remote_trash=True,
        ),
    )
    del_done = approve_and_execute(
        session_factory,
        workspace_id=workspace.id,
        approval_id=del_app.id,
        sender_builder=sender_builder,
        provider_builder=unused_imap_builder,
        storage=storage,
        gmail_api_builder=api_builder,
    )
    assert del_done.status == "executed"
    assert api_state["trashed_ids"] == ["gm_1"]
    assert storage.exists(msg1_raw_key) is False
    with session_factory() as chk:
        tomb = chk.scalar(
            select(MailDeletionTombstone).where(
                MailDeletionTombstone.account_id == account.id,
                MailDeletionTombstone.remote_key == "gmail:gm_1",
            )
        )
        assert tomb is not None

    # 4. historyId 过期（HTTP 404）降级回时间窗口对账：恢复拉取 gm_3，同时墓碑阻止 gm_1 复活！
    api_state["history_mode"] = "expired_404"
    api_state["profile_history_id"] = "2001"
    api_state["list_ids"] = ["gm_3", "gm_2", "gm_1"]

    run3 = create_sync_run(db_session, workspace_id=workspace.id, account_id=account.id)
    execute_sync_run(
        run_id=run3.id,
        requested_mode="incremental",
        session_factory=session_factory,
        provider_builder=unused_imap_builder,
        storage=storage,
        gmail_api_builder=api_builder,
    )
    with session_factory() as chk:
        state = chk.scalar(select(SyncState).where(SyncState.account_id == account.id))
        assert state is not None and state.remote_cursor == "2001"
        keys = set(
            chk.scalars(select(MailMessage.remote_key).where(MailMessage.account_id == account.id))
        )
        assert keys == {"gmail:gm_2", "gmail:gm_3"}
        assert "gmail:gm_1" not in keys

    # 5. Gmail OAuth 发信审批闭环
    send_app, _ = create_send_mail_approval(
        db_session,
        workspace_id=workspace.id,
        request=CreateSendMailApprovalRequest(
            idempotency_key="gmail-oauth-send-1",
            account_id=account.id,
            to_recipients=["bob@example.com"],
            subject="Gmail API OAuth 发信测试",
            body_text="经审批后通过 Gmail REST API 发送。",
        ),
    )
    send_done = approve_and_execute(
        session_factory,
        workspace_id=workspace.id,
        approval_id=send_app.id,
        sender_builder=sender_builder,
    )
    assert send_done.status == "executed"
    assert len(api_state["sent_raws"]) == 1  # type: ignore[arg-type]
    decoded_sent = base64.urlsafe_b64decode(api_state["sent_raws"][0])  # type: ignore[index]
    assert b"bob@example.com" in decoded_sent
