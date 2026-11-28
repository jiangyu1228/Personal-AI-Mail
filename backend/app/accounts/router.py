from collections.abc import Callable, Coroutine
from typing import Annotated, Any
import uuid

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from app.accounts.dependencies import get_provider_builder
from app.accounts.schemas import (
    BindImapAccountRequest,
    EmailAccountOut,
    MailFolderOut,
    UpdateAccountRequest,
)
from app.accounts.service import (
    bind_qq_imap_account,
    disconnect_account,
    list_account_folders,
    list_accounts,
    update_account,
)
from app.auth.dependencies import get_current_workspace
from app.core.database import get_db
from app.models.identity import Workspace
from app.providers.factory import MailProviderBuilder


class _AccountRoute(APIRoute):
    """统一清除账号请求校验错误中的原始输入，避免回显授权码。"""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """保留 FastAPI 的校验错误结构与字段位置。"""
        handle_request = super().get_route_handler()

        async def handle_redacted(request: Request) -> Response:
            """传递剔除原始输入值的校验错误。"""
            try:
                return await handle_request(request)
            except RequestValidationError as exc:
                errors = [
                    {key: value for key, value in error.items() if key != "input"}
                    for error in exc.errors()
                ]
                raise RequestValidationError(errors) from None

        return handle_redacted


router = APIRouter(prefix="/accounts", tags=["accounts"], route_class=_AccountRoute)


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


@router.patch("/{account_id}", response_model=EmailAccountOut)
def update_account_endpoint(
    account_id: uuid.UUID,
    body: UpdateAccountRequest,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> EmailAccountOut:
    """更新当前工作区内指定账号的展示、AI 和默认发件设置。"""
    account = update_account(
        db, workspace_id=workspace.id, account_id=account_id, payload=body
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
