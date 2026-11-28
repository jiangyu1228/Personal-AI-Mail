import hashlib
from typing import Annotated
from urllib.parse import urlencode, urlsplit
import uuid

from fastapi import APIRouter, Depends, Form, Header, Query, Request, Response, status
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
    create_gmail_oauth_launch,
    disconnect_account,
    is_gmail_oauth_enabled,
    launch_gmail_oauth,
    list_account_folders,
    list_accounts,
    update_account,
)
from app.auth.dependencies import get_current_user, get_current_workspace
from app.core.config import get_settings
from app.core.database import get_db
from app.core.exceptions import AppError, PermissionDeniedError, RedactedValidationRoute
from app.models.identity import User, Workspace
from app.providers.factory import MailProviderBuilder
from app.providers.gmail_oauth import GoogleOAuthClient, OAuthStateStore


router = APIRouter(prefix="/accounts", tags=["accounts"], route_class=RedactedValidationRoute)

_OAUTH_RESPONSE_HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


def _gmail_oauth_frontend_origin(origin: str | None, *, required: bool = False) -> str:
    """顶层表单只接受配置的 Web 来源，并与领取票据时的来源一致。"""
    settings = get_settings()
    frontend = urlsplit(settings.google_oauth_frontend_redirect.strip())
    configured_origin = f"{frontend.scheme}://{frontend.netloc}"
    if origin is None and not required:
        return configured_origin
    if origin is not None and (origin == configured_origin or origin in settings.cors_origins):
        return origin
    raise PermissionDeniedError("该网页来源无权发起 Gmail 授权", code="oauth_origin_forbidden")


def _gmail_oauth_cookie_name(state: str, *, secure: bool) -> str:
    """为每次授权使用独立 Cookie，允许同一浏览器并行发起授权。"""
    prefix = "__Host-" if secure else ""
    return prefix + "mailos-gmail-" + hashlib.sha256(state.encode()).hexdigest()[:24]


def _gmail_oauth_feedback(
    ok: bool, reason: str, *, status_code: int = status.HTTP_303_SEE_OTHER
) -> RedirectResponse:
    """只向前端传递结果，避免在重定向里携带任何 OAuth 凭证。"""
    frontend_base = get_settings().google_oauth_frontend_redirect.strip()
    sep = "&" if "?" in frontend_base else "?"
    query = (
        urlencode({"oauth": "success"})
        if ok
        else urlencode({"oauth": "error", "reason": reason})
    )
    return RedirectResponse(
        f"{frontend_base}{sep}{query}",
        status_code=status_code,
        headers=_OAUTH_RESPONSE_HEADERS,
    )


@router.get("/capabilities", response_model=AccountCapabilitiesOut)
def get_account_capabilities_endpoint(
    _user: Annotated[User, Depends(get_current_user)],
) -> AccountCapabilitiesOut:
    """查询当前服务端已启用的多服务商接入能力（如是否配置了 Google OAuth）。"""
    return AccountCapabilitiesOut(gmail_oauth_enabled=is_gmail_oauth_enabled())


@router.get("/gmail/oauth/authorize", response_model=GmailOAuthAuthorizeOut)
def gmail_oauth_authorize_endpoint(
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_current_user)],
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    state_store: Annotated[OAuthStateStore, Depends(get_oauth_state_store)],
    ai_enabled: bool = Query(default=True),
    sync_months: int = Query(default=3, ge=1, le=12),
    account_id: uuid.UUID | None = Query(default=None),
    origin: str | None = Header(default=None),
    browser_proof: str = Header(default="", alias="X-OAuth-Browser-Proof", max_length=128),
) -> GmailOAuthAuthorizeOut:
    """领取经鉴权的一次性顶层导航凭证，避免依赖跨站 fetch 写 Cookie。"""
    ticket, expires_in = create_gmail_oauth_launch(
        db,
        user_id=user.id,
        user_token_version=user.token_version,
        workspace_id=workspace.id,
        ai_enabled=ai_enabled,
        sync_months=sync_months,
        target_account_id=account_id,
        browser_proof=browser_proof,
        frontend_origin=_gmail_oauth_frontend_origin(origin),
        state_store=state_store,
    )
    callback = urlsplit(get_settings().google_oauth_redirect_uri.strip())
    launch_path = callback.path.rpartition("/")[0] + "/launch"
    response.headers.update(_OAUTH_RESPONSE_HEADERS)
    return GmailOAuthAuthorizeOut(
        authorize_url=callback._replace(path=launch_path, query="", fragment="").geturl(),
        launch_ticket=ticket,
        state_expires_in=expires_in,
    )


@router.post("/gmail/oauth/launch")
def gmail_oauth_launch_endpoint(
    state_store: Annotated[OAuthStateStore, Depends(get_oauth_state_store)],
    launch_ticket: Annotated[str, Form(max_length=128)] = "",
    browser_proof: Annotated[str, Form(max_length=128)] = "",
    origin: str | None = Header(default=None),
) -> RedirectResponse:
    """在顶层浏览器导航中发放仅用于本次回调的 HttpOnly Cookie，再转到 Google。"""
    frontend_origin = _gmail_oauth_frontend_origin(origin, required=True)
    try:
        result = launch_gmail_oauth(
            launch_ticket,
            browser_proof=browser_proof,
            frontend_origin=frontend_origin,
            state_store=state_store,
        )
    except AppError:
        return _gmail_oauth_feedback(False, "state_store_unavailable")
    if result is None:
        return _gmail_oauth_feedback(False, "invalid_state")
    destination, state, browser_nonce = result
    settings = get_settings()
    secure = urlsplit(settings.google_oauth_redirect_uri.strip()).scheme == "https"
    response = RedirectResponse(
        destination, status_code=status.HTTP_303_SEE_OTHER, headers=_OAUTH_RESPONSE_HEADERS
    )
    response.set_cookie(
        key=_gmail_oauth_cookie_name(state, secure=secure),
        value=browser_nonce,
        max_age=settings.google_oauth_state_ttl_seconds,
        secure=secure,
        httponly=True,
        samesite="lax",
    )
    return response


@router.get("/gmail/oauth/callback")
def gmail_oauth_callback_endpoint(
    request: Request,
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
    secure = urlsplit(get_settings().google_oauth_redirect_uri.strip()).scheme == "https"
    cookie_name = _gmail_oauth_cookie_name(state, secure=secure) if state else None
    browser_nonce = request.cookies.get(cookie_name) if cookie_name else None
    ok, reason = complete_gmail_oauth_callback(
        db,
        code=code,
        state=state,
        browser_nonce=browser_nonce,
        error=error,
        state_store=state_store,
        oauth_client=oauth_client,
        gmail_api_builder=gmail_api_builder,
    )
    response = _gmail_oauth_feedback(ok, reason, status_code=status.HTTP_302_FOUND)
    if cookie_name and browser_nonce and reason != "state_store_unavailable":
        response.delete_cookie(cookie_name, secure=secure, httponly=True, samesite="lax")
    return response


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
