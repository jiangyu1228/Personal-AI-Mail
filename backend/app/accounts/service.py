from datetime import timedelta
import uuid

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.accounts.schemas import BindImapAccountRequest
from app.ai.service import ensure_default_filter_rules_initialized
from app.core.exceptions import AppError, NotFoundError
from app.core.security import encrypt_secret
from app.models.identity import AccountCredential, EmailAccount, utc_now
from app.models.mail import MailFolder
from app.providers.base import FolderInfo
from app.providers.factory import MailProviderBuilder


def _normalize_auth_code(raw_code: str) -> str:
    """移除授权码中复制粘贴夹带的空白字符并校验基本长度。"""
    cleaned = "".join(raw_code.split())
    if len(cleaned) < 8:
        raise AppError(
            "QQ 邮箱授权码格式不正确（通常为 16 位字符）",
            code="invalid_auth_code",
            status_code=400,
        )
    return cleaned


def bind_qq_imap_account(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    payload: BindImapAccountRequest,
    provider_builder: MailProviderBuilder,
) -> EmailAccount:
    """校验 QQ IMAP 登录凭据并在工作区内加密绑定邮箱账号。

    注意：外部 IMAP 网络校验在开启数据库写入前执行，避免长时间占用数据库事务。
    """
    clean_code = _normalize_auth_code(payload.auth_code)
    normalized_email = payload.email_address.strip().lower()

    # 释放前置鉴权依赖在当前 Session 上隐式开启的只读事务，避免外部 IMAP 期间持有连接事务
    if db.in_transaction():
        db.commit()

    provider = provider_builder("imap_qq", normalized_email, clean_code)
    with provider:
        provider.verify_login()
        remote_folders: list[FolderInfo] = provider.list_folders()

    if not any(f.remote_id.upper() == "INBOX" for f in remote_folders):
        remote_folders.insert(0, FolderInfo(remote_id="INBOX", name="INBOX"))

    ciphertext, key_version = encrypt_secret(clean_code)
    cutoff_at = utc_now() - timedelta(days=30 * payload.sync_months)

    account = db.scalar(
        select(EmailAccount).where(
            EmailAccount.workspace_id == workspace_id,
            EmailAccount.email_address == normalized_email,
        )
    )
    if account is None:
        account = EmailAccount(
            workspace_id=workspace_id,
            provider="imap_qq",
            email_address=normalized_email,
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=payload.ai_enabled,
            initial_cutoff_at=cutoff_at,
        )
        db.add(account)
        db.flush()
    else:
        account.connection_status = "connected"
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
            )
        )
    else:
        credential.ciphertext = ciphertext
        credential.key_version = key_version

    existing_folders = {
        f.remote_id: f
        for f in db.scalars(
            select(MailFolder).where(MailFolder.account_id == account.id)
        )
    }
    for folder_info in remote_folders:
        existing = existing_folders.get(folder_info.remote_id)
        if existing is None:
            is_inbox = folder_info.remote_id.upper() == "INBOX"
            db.add(
                MailFolder(
                    workspace_id=workspace_id,
                    account_id=account.id,
                    remote_id=folder_info.remote_id,
                    name=folder_info.name,
                    is_sync_enabled=is_inbox,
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
    db: Session, *, workspace_id: uuid.UUID, account_id: uuid.UUID
) -> EmailAccount:
    """在工作区范围内获取邮箱账号，不存在或跨工作区时抛出 NotFoundError。"""
    account = db.scalar(
        select(EmailAccount).where(
            EmailAccount.id == account_id,
            EmailAccount.workspace_id == workspace_id,
        )
    )
    if account is None:
        raise NotFoundError("邮箱账号不存在")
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
        db, workspace_id=workspace_id, account_id=account_id
    )
    db.execute(
        delete(AccountCredential).where(AccountCredential.account_id == account.id)
    )
    account.connection_status = "disconnected"
    db.commit()
    db.refresh(account)
    return account
