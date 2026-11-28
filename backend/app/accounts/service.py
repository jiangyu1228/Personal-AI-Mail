from datetime import UTC, datetime, timedelta
import hashlib
import logging
import re
import secrets
import uuid

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.accounts.dependencies import GmailApiProviderBuilder
from app.accounts.schemas import BindImapAccountRequest, UpdateAccountRequest
from app.ai.service import ensure_default_filter_rules_initialized
from app.core.config import get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.models.identity import (
    AccountCredential,
    EmailAccount,
    User,
    Workspace,
    WorkspaceMember,
    utc_now,
)
from app.models.mail import MailFolder
from app.providers.base import FolderInfo
from app.providers.credentials import CredentialEnvelope
from app.providers.factory import MailProviderBuilder
from app.providers.gmail_oauth import (
    GoogleOAuthClient,
    OAuthStatePayload,
    OAuthStateStore,
    build_google_authorize_url,
    generate_pkce_pair,
    pkce_code_challenge,
)
from app.providers.imap_gmail import (
    is_noselect_folder,
    should_enable_folder_default_sync,
)

logger = logging.getLogger("app.accounts")

_OAUTH_NONCE = re.compile(r"[A-Za-z0-9_-]{43}")
_OAUTH_BROWSER_PROOF = re.compile(r"[0-9a-f]{64}")


def _as_utc(dt: datetime | None) -> datetime | None:
    """将数据库读出的时间戳规范化为 UTC aware datetime（兼容 SQLite naive 存储）。"""
    if dt is None:
        return None
    return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _normalize_auth_code(raw_code: str, provider: str = "imap_qq") -> str:
    """移除授权码或应用专用密码中复制粘贴夹带的空白字符并按服务商校验基本长度。"""
    cleaned = "".join(raw_code.split())
    if provider == "imap_gmail":
        if len(cleaned) < 16:
            raise AppError(
                "Gmail 应用专用密码格式不正确（需为开启 Google 两步验证后生成的 16 位密码）",
                code="invalid_auth_code",
                status_code=400,
            )
        return cleaned

    if len(cleaned) < 8:
        raise AppError(
            "QQ 邮箱授权码格式不正确（通常为 16 位字符）",
            code="invalid_auth_code",
            status_code=400,
        )
    return cleaned


def _lock_workspace_for_account_write(db: Session, workspace_id: uuid.UUID) -> None:
    """写账号前先锁工作区，与默认规则初始化使用相同锁顺序。

    PostgreSQL 的 NO KEY UPDATE 允许同步入队对工作区外键取 KEY SHARE；
    SQLite 通过保持时间戳原值的写操作提前取得写锁。
    """
    if db.get_bind().dialect.name == "sqlite":
        result = db.execute(
            update(Workspace)
            .where(Workspace.id == workspace_id)
            .values(updated_at=Workspace.updated_at)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount:
            return
    elif db.scalar(
        select(Workspace.id)
        .where(Workspace.id == workspace_id)
        .with_for_update(key_share=True)
    ) is not None:
        return

    raise NotFoundError("工作区不存在")


def _advance_oauth_authorization_revision(db: Session, workspace_id: uuid.UUID) -> int:
    """持有工作区写锁时推进授权版本，与该次邮箱账号变更一起提交。"""
    return db.execute(
        update(Workspace)
        .where(Workspace.id == workspace_id)
        .values(
            oauth_authorization_revision=Workspace.oauth_authorization_revision + 1,
            updated_at=Workspace.updated_at,
        )
        .returning(Workspace.oauth_authorization_revision)
        .execution_options(synchronize_session=False)
    ).scalar_one()


def bind_imap_account(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    payload: BindImapAccountRequest,
    provider_builder: MailProviderBuilder,
) -> EmailAccount:
    """校验 IMAP 登录凭据（QQ 邮箱 / Gmail）并在工作区内加密绑定邮箱账号。

    注意：外部 IMAP 网络校验在开启数据库写入前执行，避免长时间占用数据库事务；
    Gmail 场景跳过 \\Noselect 容器目录且仅对 INBOX 默认开启同步，防止 [Gmail]/All Mail 重复拉信。
    """
    provider_type = payload.provider
    clean_code = _normalize_auth_code(payload.auth_code, provider_type)
    normalized_email = payload.email_address.strip().lower()

    # 释放前置鉴权依赖在当前 Session 上隐式开启的只读事务，避免外部 IMAP 期间持有连接事务
    if db.in_transaction():
        db.commit()

    provider = provider_builder(provider_type, normalized_email, clean_code)
    with provider:
        provider.verify_login()
        remote_folders: list[FolderInfo] = provider.list_folders()

    selectable_folders = [f for f in remote_folders if not is_noselect_folder(f)]
    if not any(f.remote_id.upper() == "INBOX" for f in selectable_folders):
        selectable_folders.insert(0, FolderInfo(remote_id="INBOX", name="INBOX"))

    ciphertext, key_version, credential_format, token_expires_at = (
        CredentialEnvelope.from_raw_secret(clean_code).to_encrypted()
    )
    cutoff_at = utc_now() - timedelta(days=30 * payload.sync_months)

    _lock_workspace_for_account_write(db, workspace_id)
    account = db.scalar(
        select(EmailAccount)
        .where(
            EmailAccount.workspace_id == workspace_id,
            EmailAccount.email_address == normalized_email,
        )
        .execution_options(populate_existing=True)
    )
    if account is None:
        account = EmailAccount(
            workspace_id=workspace_id,
            provider=provider_type,
            email_address=normalized_email,
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=payload.ai_enabled,
            initial_cutoff_at=cutoff_at,
        )
        db.add(account)
        db.flush()
    else:
        if account.provider != provider_type:
            raise ConflictError(
                "该邮箱已使用其他服务商方式绑定，请使用原服务商类型重新连接",
                code="account_provider_mismatch",
            )
        account.connection_status = "connected"
        account.auth_type = "app_password"
        account.ai_enabled = payload.ai_enabled
        existing_cutoff = _as_utc(account.initial_cutoff_at)
        if existing_cutoff is None or cutoff_at < existing_cutoff:
            account.initial_cutoff_at = cutoff_at
        db.flush()

    credential = db.scalar(
        select(AccountCredential).where(AccountCredential.account_id == account.id)
    )
    if credential is None:
        db.add(
            AccountCredential(
                account_id=account.id,
                ciphertext=ciphertext,
                key_version=key_version,
                credential_format=credential_format,
                token_expires_at=token_expires_at,
            )
        )
    else:
        credential.ciphertext = ciphertext
        credential.key_version = key_version
        credential.credential_format = credential_format
        credential.token_expires_at = token_expires_at

    existing_folders = {
        f.remote_id: f
        for f in db.scalars(
            select(MailFolder).where(MailFolder.account_id == account.id)
        )
    }
    for folder_info in selectable_folders:
        existing = existing_folders.get(folder_info.remote_id)
        if existing is None:
            db.add(
                MailFolder(
                    workspace_id=workspace_id,
                    account_id=account.id,
                    remote_id=folder_info.remote_id,
                    name=folder_info.name,
                    is_sync_enabled=should_enable_folder_default_sync(
                        folder_info, provider_type
                    ),
                )
            )
        else:
            existing.name = folder_info.name

    if payload.ai_enabled:
        ensure_default_filter_rules_initialized(
            db, workspace_id=workspace_id, commit=False
        )

    db.commit()
    db.refresh(account)
    return account


def bind_qq_imap_account(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    payload: BindImapAccountRequest,
    provider_builder: MailProviderBuilder,
) -> EmailAccount:
    """兼容旧版调用方与测试的绑定入口，内部委托给 bind_imap_account。"""
    return bind_imap_account(
        db,
        workspace_id=workspace_id,
        payload=payload,
        provider_builder=provider_builder,
    )


def list_accounts(db: Session, *, workspace_id: uuid.UUID) -> list[EmailAccount]:
    """查询指定工作区下的全部邮箱账号。"""
    return list(
        db.scalars(
            select(EmailAccount)
            .where(EmailAccount.workspace_id == workspace_id)
            .order_by(EmailAccount.created_at.asc())
        )
    )


def get_workspace_account(
    db: Session, *, workspace_id: uuid.UUID, account_id: uuid.UUID, for_write: bool = False
) -> EmailAccount:
    """在工作区内获取邮箱账号；写入时先锁工作区，再读取最新账号状态。"""
    stmt = select(EmailAccount).where(
        EmailAccount.id == account_id,
        EmailAccount.workspace_id == workspace_id,
    )
    if for_write:
        _lock_workspace_for_account_write(db, workspace_id)
        stmt = stmt.execution_options(populate_existing=True)
    account = db.scalar(stmt)
    if account is None:
        raise NotFoundError("邮箱账号不存在")
    return account


def update_account(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID,
    payload: UpdateAccountRequest,
) -> EmailAccount:
    """按补丁更新账号，同事务切换默认发件人并为首次启用的 AI 初始化保护规则。

    切换默认发件人时按批量同步的账号锁顺序锁定新旧账号。
    """
    changes = payload.model_dump(exclude_unset=True)
    account = get_workspace_account(
        db, workspace_id=workspace_id, account_id=account_id, for_write=bool(changes)
    )
    if not changes:
        return account

    if changes.get("is_default_sender") is True:
        db.scalars(
            select(EmailAccount.id)
            .where(
                EmailAccount.workspace_id == workspace_id,
                or_(EmailAccount.id == account_id, EmailAccount.is_default_sender.is_(True)),
            )
            .order_by(EmailAccount.id)
            .with_for_update(key_share=True)
        ).all()
        db.execute(
            update(EmailAccount)
            .where(
                EmailAccount.workspace_id == workspace_id,
                EmailAccount.id != account_id,
                EmailAccount.is_default_sender.is_(True),
            )
            .values(is_default_sender=False)
        )
    if changes.get("ai_enabled") is True:
        ensure_default_filter_rules_initialized(db, workspace_id=workspace_id, commit=False)

    for field, value in changes.items():
        setattr(account, field, value)
    db.commit()
    db.refresh(account)
    return account


def list_account_folders(
    db: Session, *, workspace_id: uuid.UUID, account_id: uuid.UUID
) -> list[MailFolder]:
    """查询指定邮箱账号下的文件夹列表（严格校验工作区归属）。"""
    account = get_workspace_account(
        db, workspace_id=workspace_id, account_id=account_id
    )
    return list(
        db.scalars(
            select(MailFolder)
            .where(
                MailFolder.workspace_id == workspace_id,
                MailFolder.account_id == account.id,
            )
            .order_by(MailFolder.is_sync_enabled.desc(), MailFolder.created_at.asc())
        )
    )


def disconnect_account(
    db: Session, *, workspace_id: uuid.UUID, account_id: uuid.UUID
) -> EmailAccount:
    """先写入账号状态再删除凭据，与 Gmail 令牌刷新保持同一加锁顺序。"""
    account = get_workspace_account(
        db, workspace_id=workspace_id, account_id=account_id, for_write=True
    )
    if account.provider == "gmail_oauth":
        account.oauth_authorization_revision = _advance_oauth_authorization_revision(db, workspace_id)
    account.connection_status = "disconnected"
    db.flush()
    db.execute(
        delete(AccountCredential).where(AccountCredential.account_id == account.id)
    )
    db.commit()
    db.refresh(account)
    return account


def is_gmail_oauth_enabled() -> bool:
    """检查服务端是否已配置 Google OAuth 2.0 客户端凭据。"""
    settings = get_settings()
    return bool(
        settings.google_oauth_client_id.strip()
        and settings.google_oauth_client_secret.strip()
    )


def _oauth_launch_key(ticket: str, browser_proof: str, frontend_origin: str) -> str:
    """用发起端独立持有的证明及来源绑定票据，错误请求无法消费有效票据。"""
    binding = f"{ticket}:{browser_proof}:{frontend_origin}"
    return "launch:" + hashlib.sha256(binding.encode()).hexdigest()


def _oauth_callback_key(state: str, browser_nonce: str) -> str:
    """把 state 和浏览器凭证共同作为一次性消费键，错误浏览器无法取走正确的状态。"""
    return "callback:" + hashlib.sha256(f"{state}:{browser_nonce}".encode("ascii")).hexdigest()


def create_gmail_oauth_launch(
    db: Session,
    *,
    user_id: uuid.UUID,
    user_token_version: int,
    workspace_id: uuid.UUID,
    ai_enabled: bool,
    sync_months: int,
    target_account_id: uuid.UUID | None,
    browser_proof: str,
    frontend_origin: str,
    state_store: OAuthStateStore,
) -> tuple[str, int]:
    """由已鉴权的前端领取一次性表单凭证，重授权目标先按工作区校验。"""
    settings = get_settings()
    if not is_gmail_oauth_enabled():
        raise AppError(
            "服务端尚未配置 Google OAuth 凭据（GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET）",
            code="oauth_not_configured",
            status_code=400,
        )

    if not _OAUTH_BROWSER_PROOF.fullmatch(browser_proof):
        raise AppError("授权会话证明无效，请重新发起授权", code="invalid_browser_proof", status_code=400)

    if target_account_id is not None:
        account = get_workspace_account(db, workspace_id=workspace_id, account_id=target_account_id)
        if account.provider != "gmail_oauth":
            raise ConflictError("目标账号使用其他方式连接", code="account_provider_mismatch")
    authorization_revision = db.scalar(
        select(Workspace.oauth_authorization_revision).where(Workspace.id == workspace_id)
    )
    db.rollback()
    if authorization_revision is None:
        raise NotFoundError("工作区不存在")

    launch_ticket = secrets.token_urlsafe(32)
    code_verifier, _ = generate_pkce_pair()
    ttl_seconds = settings.google_oauth_state_ttl_seconds
    state_store.save(
        _oauth_launch_key(launch_ticket, browser_proof, frontend_origin),
        OAuthStatePayload(
            user_id=str(user_id),
            workspace_id=str(workspace_id),
            code_verifier=code_verifier,
            ai_enabled=ai_enabled,
            sync_months=max(1, min(int(sync_months), 12)),
            user_token_version=user_token_version,
            target_account_id=str(target_account_id) if target_account_id is not None else None,
            authorization_revision=authorization_revision,
        ),
        ttl_seconds=ttl_seconds,
    )
    return launch_ticket, ttl_seconds


def launch_gmail_oauth(
    ticket: str, *, browser_proof: str, frontend_origin: str, state_store: OAuthStateStore
) -> tuple[str, str, str] | None:
    """消费启动凭证，并生成绑定本次顶层导航浏览器的 Google 授权地址。"""
    if not _OAUTH_NONCE.fullmatch(ticket) or not _OAUTH_BROWSER_PROOF.fullmatch(browser_proof):
        return None
    payload = state_store.consume(_oauth_launch_key(ticket, browser_proof, frontend_origin))
    if payload is None:
        return None
    settings = get_settings()
    state = secrets.token_urlsafe(32)
    browser_nonce = secrets.token_urlsafe(32)
    state_store.save(
        _oauth_callback_key(state, browser_nonce),
        payload,
        ttl_seconds=settings.google_oauth_state_ttl_seconds,
    )
    authorize_url = build_google_authorize_url(
        client_id=settings.google_oauth_client_id.strip(),
        redirect_uri=settings.google_oauth_redirect_uri.strip(),
        scopes=settings.google_oauth_scopes.strip(),
        state=state,
        code_challenge=pkce_code_challenge(payload.code_verifier),
    )
    return authorize_url, state, browser_nonce


def _oauth_member_is_active(
    db: Session,
    *,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    token_version: int,
    for_write: bool = False,
) -> bool:
    """检查原发起人及其 JWT 版本，写入时锁定用户和成员行直至提交。"""
    stmt = (
        select(WorkspaceMember.id)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(
            WorkspaceMember.user_id == user_id,
            WorkspaceMember.workspace_id == workspace_id,
            User.is_active.is_(True),
            User.token_version == token_version,
        )
    )
    if for_write:
        stmt = stmt.with_for_update(read=True, of=(User, WorkspaceMember))
    return db.scalar(stmt) is not None


def complete_gmail_oauth_callback(
    db: Session,
    *,
    code: str | None,
    state: str | None,
    browser_nonce: str | None,
    error: str | None,
    state_store: OAuthStateStore,
    oauth_client: GoogleOAuthClient,
    gmail_api_builder: GmailApiProviderBuilder,
) -> tuple[bool, str]:
    """校验并一次性消费 OAuth state、无事务换取令牌并加密绑定 Gmail OAuth 账号。

    返回 `(is_ok, code_or_reason)`，供回调路由构造不含任何敏感信息的前端重定向地址。
    """
    if (
        not state
        or not _OAUTH_NONCE.fullmatch(state)
        or not browser_nonce
        or not _OAUTH_NONCE.fullmatch(browser_nonce)
    ):
        return False, "invalid_state"

    try:
        state_payload = state_store.consume(_oauth_callback_key(state, browser_nonce))
    except AppError:
        return False, "state_store_unavailable"

    if state_payload is None:
        return False, "invalid_state"

    if error:
        return False, "access_denied" if error == "access_denied" else "oauth_denied"
    if not code or not code.strip():
        return False, "missing_code"

    authorization_revision = state_payload.authorization_revision
    if type(authorization_revision) is not int or authorization_revision < 0:
        return False, "invalid_state"
    try:
        user_uuid = uuid.UUID(state_payload.user_id)
        workspace_uuid = uuid.UUID(state_payload.workspace_id)
        target_id = (
            uuid.UUID(state_payload.target_account_id) if state_payload.target_account_id else None
        )
    except (AttributeError, TypeError, ValueError):
        return False, "invalid_state"

    member_ok = _oauth_member_is_active(
        db,
        user_id=user_uuid,
        workspace_id=workspace_uuid,
        token_version=state_payload.user_token_version,
    )
    db.rollback()
    if not member_ok:
        return False, "workspace_forbidden"

    # 无数据库事务下执行 Google Token 换取与 Gmail Profile 查询
    try:
        token_result = oauth_client.exchange_code(
            code=code.strip(),
            code_verifier=state_payload.code_verifier,
        )
        api_provider = gmail_api_builder("", token_result.access_token)
        with api_provider:
            normalized_email, _history_id = api_provider.get_profile()
    except AppError as exc:
        logger.warning("Gmail OAuth callback exchange failed code=%s", exc.code)
        return False, exc.code
    except Exception as exc:
        logger.warning("Gmail OAuth callback unexpected error err=%s", type(exc).__name__)
        return False, "oauth_exchange_failed"

    cutoff_at = utc_now() - timedelta(days=30 * state_payload.sync_months)

    try:
        _lock_workspace_for_account_write(db, workspace_uuid)
    except NotFoundError:
        db.rollback()
        return False, "workspace_forbidden"
    if not _oauth_member_is_active(
        db,
        user_id=user_uuid,
        workspace_id=workspace_uuid,
        token_version=state_payload.user_token_version,
        for_write=True,
    ):
        db.rollback()
        return False, "workspace_forbidden"

    account_query = (
        select(EmailAccount)
        .where(EmailAccount.workspace_id == workspace_uuid)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if target_id is not None:
        account = db.scalar(account_query.where(EmailAccount.id == target_id))
        if account is None or account.provider != "gmail_oauth":
            db.rollback()
            return False, "oauth_target_unavailable"
        if account.email_address.lower() != normalized_email:
            db.rollback()
            return False, "oauth_account_mismatch"
    else:
        account = db.scalar(account_query.where(EmailAccount.email_address == normalized_email))
    if account is not None and account.provider != "gmail_oauth":
        db.rollback()
        return False, "account_provider_mismatch"

    preserved_refresh_token: str | None = None
    existing_cred: AccountCredential | None = None
    if account is not None:
        if account.oauth_authorization_revision > authorization_revision:
            db.rollback()
            return False, "oauth_target_changed"
        existing_cred = db.scalar(
            select(AccountCredential).where(AccountCredential.account_id == account.id)
        )
        if existing_cred is not None and not token_result.refresh_token:
            try:
                old_env = CredentialEnvelope.from_model(existing_cred)
                preserved_refresh_token = old_env.refresh_token
            except ValueError:
                preserved_refresh_token = None

    envelope = CredentialEnvelope.from_oauth2_tokens(
        access_token=token_result.access_token,
        refresh_token=token_result.refresh_token or preserved_refresh_token,
        expires_at=token_result.expires_at,
        scope=token_result.scope,
    )
    ciphertext, key_version, credential_format, token_expires_at = envelope.to_encrypted()
    next_revision = _advance_oauth_authorization_revision(db, workspace_uuid)

    if account is None:
        account = EmailAccount(
            workspace_id=workspace_uuid,
            provider="gmail_oauth",
            email_address=normalized_email,
            auth_type="oauth2",
            connection_status="connected",
            oauth_authorization_revision=next_revision,
            ai_enabled=state_payload.ai_enabled,
            initial_cutoff_at=cutoff_at,
        )
        db.add(account)
        db.flush()
    else:
        account.connection_status = "connected"
        account.oauth_authorization_revision = next_revision
        account.auth_type = "oauth2"
        if target_id is None:
            account.ai_enabled = state_payload.ai_enabled
            existing_cutoff = _as_utc(account.initial_cutoff_at)
            if existing_cutoff is None or cutoff_at < existing_cutoff:
                account.initial_cutoff_at = cutoff_at
        db.flush()

    if existing_cred is None:
        db.add(
            AccountCredential(
                account_id=account.id,
                ciphertext=ciphertext,
                key_version=key_version,
                credential_format=credential_format,
                token_expires_at=token_expires_at,
            )
        )
    else:
        existing_cred.ciphertext = ciphertext
        existing_cred.key_version = key_version
        existing_cred.credential_format = credential_format
        existing_cred.token_expires_at = token_expires_at

    inbox = db.scalar(
        select(MailFolder).where(
            MailFolder.account_id == account.id,
            MailFolder.remote_id == "INBOX",
        )
    )
    if inbox is None:
        db.add(
            MailFolder(
                workspace_id=workspace_uuid,
                account_id=account.id,
                remote_id="INBOX",
                name="INBOX",
                is_sync_enabled=True,
            )
        )

    if account.ai_enabled:
        ensure_default_filter_rules_initialized(
            db, workspace_id=workspace_uuid, commit=False
        )

    db.commit()
    logger.info(
        "Bound Gmail OAuth account account_id=%s workspace_id=%s",
        account.id,
        workspace_uuid,
    )
    return True, "ok"
