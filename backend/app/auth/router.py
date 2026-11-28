from typing import Annotated
import uuid

import jwt
from fastapi import APIRouter, Depends, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user, get_current_workspace
from app.auth.schemas import (
    AuthCapabilities,
    ChangePasswordRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserOut,
    WorkspaceOut,
)
from app.auth.service import (
    change_user_password,
    find_login_user,
    issue_tokens,
    register_personal_user,
)
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import AuthenticationError, PermissionDeniedError, RedactedValidationRoute
from app.core.security import decode_token, extract_token_version, verify_password
from app.models.identity import User, Workspace, WorkspaceMember

router = APIRouter(prefix="/auth", tags=["auth"], route_class=RedactedValidationRoute)


def _require_self_registration(settings: Annotated[Settings, Depends(get_settings)]) -> None:
    """在接收注册资料前检查服务端开关。"""
    if not settings.auth_allow_self_register:
        raise PermissionDeniedError("当前服务未开放自主注册", code="self_registration_disabled")


@router.get("/capabilities", response_model=AuthCapabilities)
def read_auth_capabilities(settings: Annotated[Settings, Depends(get_settings)]) -> AuthCapabilities:
    """公开登录页所需的注册开关。"""
    return AuthCapabilities(self_register_enabled=settings.auth_allow_self_register)


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(_require_self_registration)],
)
def register_user(
    body: RegisterRequest,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """创建用户与专属工作区，事务提交后返回登录令牌。"""
    return register_personal_user(db, body)


@router.post("/change-password", response_model=TokenResponse)
def change_password(
    body: ChangePasswordRequest,
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """修改登录用户的密码并递增令牌版本号，吊销全部旧令牌并返回当前会话的新令牌对。"""
    return change_user_password(
        db, current_user, body.old_password.get_secret_value(), body.new_password.get_secret_value()
    )


@router.post("/token", response_model=TokenResponse)
def login_for_access_token(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """校验用户邮箱与密码并签发 Access / Refresh JWT 令牌。"""
    user = find_login_user(db, form_data.username)
    if user is None or not verify_password(form_data.password, user.hashed_password):
        raise AuthenticationError("邮箱或密码错误", code="invalid_credentials")
    if not user.is_active:
        raise PermissionDeniedError("账号已被停用", code="inactive_user")

    return issue_tokens(user)


@router.post("/refresh", response_model=TokenResponse)
def refresh_access_token(
    body: RefreshRequest,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """校验 Refresh Token 并轮换签发新的令牌对。"""
    try:
        payload = decode_token(body.refresh_token, expected_type="refresh")
        sub = payload.get("sub")
        token_ver = extract_token_version(payload)
        if not sub or token_ver is None:
            raise AuthenticationError("无效的刷新令牌", code="invalid_refresh_token")
        user_id = uuid.UUID(sub)
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise AuthenticationError(
            "无效或已过期的刷新令牌", code="invalid_refresh_token"
        ) from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active or user.token_version != token_ver:
        raise AuthenticationError("用户不存在、已停用或刷新令牌已失效", code="invalid_refresh_token")

    return issue_tokens(user)


@router.get("/me", response_model=UserOut)
def read_current_user(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
) -> UserOut:
    """返回当前登录用户信息及其可访问的工作区列表。"""
    workspaces = list(
        db.scalars(
            select(Workspace)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(WorkspaceMember.user_id == current_user.id)
            .order_by(Workspace.created_at.asc())
        )
    )
    return UserOut(
        id=current_user.id,
        email=current_user.email,
        full_name=current_user.full_name,
        is_active=current_user.is_active,
        is_superuser=current_user.is_superuser,
        workspaces=[WorkspaceOut.model_validate(w) for w in workspaces],
    )


@router.get("/workspace", response_model=WorkspaceOut)
def read_active_workspace(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
) -> WorkspaceOut:
    """校验工作区依赖并返回当前激活的工作区信息。"""
    return WorkspaceOut.model_validate(workspace)
