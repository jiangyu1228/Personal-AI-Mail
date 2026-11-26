from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.accounts.dependencies import get_provider_builder
from app.accounts.schemas import (
    BindImapAccountRequest,
    EmailAccountOut,
    MailFolderOut,
)
from app.accounts.service import (
    bind_qq_imap_account,
    disconnect_account,
    list_account_folders,
    list_accounts,
)
from app.auth.dependencies import get_current_workspace
from app.core.database import get_db
from app.models.identity import Workspace
from app.providers.factory import MailProviderBuilder

router = APIRouter(prefix="/accounts", tags=["accounts"])


@router.get("", response_model=list[EmailAccountOut])
def get_accounts_endpoint(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> list[EmailAccountOut]:
    """获取当前工作区已绑定的邮箱账号列表。"""
    accounts = list_accounts(db, workspace_id=workspace.id)
    return [EmailAccountOut.model_validate(a) for a in accounts]


@router.post(
    "/imap", response_model=EmailAccountOut, status_code=status.HTTP_201_CREATED
)
def bind_imap_account_endpoint(
    body: BindImapAccountRequest,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    provider_builder: Annotated[MailProviderBuilder, Depends(get_provider_builder)],
) -> EmailAccountOut:
    """验证 QQ 邮箱 16 位授权码并加密绑定到当前工作区。"""
    account = bind_qq_imap_account(
        db,
        workspace_id=workspace.id,
        payload=body,
        provider_builder=provider_builder,
    )
    return EmailAccountOut.model_validate(account)


@router.get("/{account_id}/folders", response_model=list[MailFolderOut])
def get_account_folders_endpoint(
    account_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> list[MailFolderOut]:
    """获取指定邮箱账号的文件夹列表。"""
    folders = list_account_folders(
        db, workspace_id=workspace.id, account_id=account_id
    )
    return [MailFolderOut.model_validate(f) for f in folders]


@router.post("/{account_id}/disconnect", response_model=EmailAccountOut)
def disconnect_account_endpoint(
    account_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> EmailAccountOut:
    """断开邮箱账号连接并清除授权码密文。"""
    account = disconnect_account(db, workspace_id=workspace.id, account_id=account_id)
    return EmailAccountOut.model_validate(account)
