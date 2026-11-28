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
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.accounts.dependencies import (
    get_gmail_api_provider_builder,
    get_google_oauth_client,
    get_oauth_state_store,
)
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
from app.core.config import Settings, get_settings
from app.core.database import Base, get_db
from app.core.exceptions import AppError
from app.main import app
from app.models.identity import AccountCredential, EmailAccount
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
    state_store = InMemoryOAuthStateStore()
    exchange_calls: list[dict[str, str]] = []
    return_refresh_token = {"value": True}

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
            200, json={"emailAddress": "Alice@Gmail.com", "historyId": "9001"}
        )

    def override_get_db() -> Generator[Session, None, None]:
        yield db_session

    def override_oauth_client() -> GoogleOAuthClient:
        return GoogleOAuthClient(
            client_id="google-cid",
            client_secret="google-csecret-never-leak",
            redirect_uri="http://localhost:8000/accounts/gmail/oauth/callback",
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
        get_settings.cache_clear()

        with TestClient(app) as client:
            tok = client.post(
                "/auth/token",
                data={"username": "owner@example.com", "password": "Pass123456!"},
            ).json()["access_token"]
            headers = {"Authorization": f"Bearer {tok}"}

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

            auth_resp = client.get(
                "/accounts/gmail/oauth/authorize?ai_enabled=true&sync_months=6",
                headers=headers,
            )
            assert auth_resp.status_code == 200
            auth_data = auth_resp.json()
            assert auth_data["state_expires_in"] == 600
            state_val = parse_qs(urlparse(auth_data["authorize_url"]).query)["state"][0]

            cb_resp = client.get(
                f"/accounts/gmail/oauth/callback?code=auth-code-001&state={state_val}",
                follow_redirects=False,
            )
            assert cb_resp.status_code == 302
            loc = cb_resp.headers["location"]
            assert loc == "http://localhost:3000/accounts?oauth=success"
            assert "ya29" not in loc
            assert "refresh" not in loc
            assert "google-csecret" not in loc
            assert len(exchange_calls) == 1
            assert exchange_calls[0]["code"] == "auth-code-001"
            assert exchange_calls[0]["code_verifier"]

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
                follow_redirects=False,
            )
            assert replay_resp.status_code == 302
            assert replay_resp.headers["location"].endswith("oauth=error&reason=invalid_state")

            # 4. 账号被标记 reauth_required 后重新授权（模拟 Google 不再返回 refresh_token），应保留旧 refresh_token 并恢复 connected
            acc.connection_status = "reauth_required"
            db_session.commit()
            return_refresh_token["value"] = False
            auth_resp2 = client.get("/accounts/gmail/oauth/authorize", headers=headers)
            state_val2 = parse_qs(urlparse(auth_resp2.json()["authorize_url"]).query)["state"][0]
            cb_resp2 = client.get(
                f"/accounts/gmail/oauth/callback?code=auth-code-002&state={state_val2}",
                follow_redirects=False,
            )
            assert cb_resp2.status_code == 302
            assert cb_resp2.headers["location"].endswith("oauth=success")
            db_session.refresh(acc)
            db_session.refresh(cred)
            assert acc.connection_status == "connected"
            env2 = CredentialEnvelope.from_model(cred)
            assert env2.access_token == "ya29.access-2"
            assert env2.refresh_token == "1//initial-refresh-token"

            # 5. 用户点击取消授权（access_denied）消费 state 并返回清晰错误
            auth_resp3 = client.get("/accounts/gmail/oauth/authorize", headers=headers)
            state_val3 = parse_qs(urlparse(auth_resp3.json()["authorize_url"]).query)["state"][0]
            denied = client.get(
                f"/accounts/gmail/oauth/callback?error=access_denied&state={state_val3}",
                follow_redirects=False,
            )
            assert denied.status_code == 302
            assert denied.headers["location"].endswith("oauth=error&reason=access_denied")
            assert state_store.consume(state_val3) is None
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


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
