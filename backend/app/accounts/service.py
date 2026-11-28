from datetime import timedelta
import uuid

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.accounts.schemas import BindImapAccountRequest, UpdateAccountRequest
from app.ai.service import ensure_default_filter_rules_initialized
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.models.identity import AccountCredential, EmailAccount, Workspace, utc_now
from app.models.mail import MailFolder
from app.providers.base import FolderInfo
from app.providers.credentials import CredentialEnvelope
from app.providers.factory import MailProviderBuilder
from app.providers.imap_gmail import (
    is_noselect_folder,
    should_enable_folder_default_sync,
)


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
        if account.initial_cutoff_at is None or cutoff_at < account.initial_cutoff_at:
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
    """断开邮箱账号连接并销毁已保存的加密授权码凭据。"""
    account = get_workspace_account(
        db, workspace_id=workspace_id, account_id=account_id, for_write=True
    )
    db.execute(
        delete(AccountCredential).where(AccountCredential.account_id == account.id)
    )
    account.connection_status = "disconnected"
    db.commit()
    db.refresh(account)
    return account
