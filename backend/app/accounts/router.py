from typing import Annotated
from urllib.parse import urlencode
import uuid

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.accounts.dependencies import (
    GmailApiProviderBuilder,
    get_gmail_api_provider_builder,
    get_google_oauth_client,
    get_oauth_state_store,
    get_provider_builder,
)
from app.accounts.schemas import (
    AccountCapabilitiesOut,
    BindImapAccountRequest,
    EmailAccountOut,
    GmailOAuthAuthorizeOut,
    MailFolderOut,
    UpdateAccountRequest,
)
from app.accounts.service import (
    bind_imap_account,
    complete_gmail_oauth_callback,
    create_gmail_oauth_authorize_url,
    disconnect_account,
    is_gmail_oauth_enabled,
    list_account_folders,
    list_accounts,
    update_account,
)
from app.auth.dependencies import get_current_user, get_current_workspace
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import RedactedValidationRoute
from app.models.identity import User, Workspace
from app.providers.factory import MailProviderBuilder
from app.providers.gmail_oauth import GoogleOAuthClient, OAuthStateStore


router = APIRouter(prefix="/accounts", tags=["accounts"], route_class=RedactedValidationRoute)


@router.get("/capabilities", response_model=AccountCapabilitiesOut)
def get_account_capabilities_endpoint(
    _user: Annotated[User, Depends(get_current_user)],
) -> AccountCapabilitiesOut:
    """查询当前服务端已启用的多服务商接入能力（如是否配置了 Google OAuth）。"""
    return AccountCapabilitiesOut(gmail_oauth_enabled=is_gmail_oauth_enabled())


@router.get("/gmail/oauth/authorize", response_model=GmailOAuthAuthorizeOut)
def gmail_oauth_authorize_endpoint(
    user: Annotated[User, Depends(get_current_user)],
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    state_store: Annotated[OAuthStateStore, Depends(get_oauth_state_store)],
    ai_enabled: bool = Query(default=True),
    sync_months: int = Query(default=3, ge=1, le=12),
) -> GmailOAuthAuthorizeOut:
    """生成带 PKCE 与一次性 state 的 Google OAuth 2.0 授权跳转 URL。"""
    authorize_url, expires_in = create_gmail_oauth_authorize_url(
        user_id=user.id,
        workspace_id=workspace.id,
        ai_enabled=ai_enabled,
        sync_months=sync_months,
        state_store=state_store,
    )
    return GmailOAuthAuthorizeOut(
        authorize_url=authorize_url,
        state_expires_in=expires_in,
    )


@router.get("/gmail/oauth/callback")
def gmail_oauth_callback_endpoint(
    db: Annotated[Session, Depends(get_db)],
    state_store: Annotated[OAuthStateStore, Depends(get_oauth_state_store)],
    oauth_client: Annotated[GoogleOAuthClient, Depends(get_google_oauth_client)],
    gmail_api_builder: Annotated[
        GmailApiProviderBuilder, Depends(get_gmail_api_provider_builder)
    ],
    code: str | None = Query(default=None),
    state: str | None = Query(default=None),
    error: str | None = Query(default=None),
) -> RedirectResponse:
    """处理 Google OAuth 2.0 回调并安全重定向回前端（URL 严禁携带任何 Token 或密钥）。"""
    ok, reason = complete_gmail_oauth_callback(
        db,
        code=code,
        state=state,
        error=error,
        state_store=state_store,
        oauth_client=oauth_client,
        gmail_api_builder=gmail_api_builder,
    )
    frontend_base = get_settings().google_oauth_frontend_redirect.strip()
    sep = "&" if "?" in frontend_base else "?"
    query = (
        urlencode({"oauth": "success"})
        if ok
        else urlencode({"oauth": "error", "reason": reason})
    )
    return RedirectResponse(url=f"{frontend_base}{sep}{query}", status_code=status.HTTP_302_FOUND)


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
    """验证邮箱（QQ / Gmail）IMAP 授权码或应用专用密码并加密绑定到当前工作区。"""
    account = bind_imap_account(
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
