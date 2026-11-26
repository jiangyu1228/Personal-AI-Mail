from typing import Annotated
import uuid

import jwt
from fastapi import APIRouter, Depends
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_user, get_current_workspace
from app.auth.schemas import RefreshRequest, TokenResponse, UserOut, WorkspaceOut
from app.core.database import get_db
from app.core.exceptions import AuthenticationError, PermissionDeniedError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)
from app.models.identity import User, Workspace, WorkspaceMember

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/token", response_model=TokenResponse)
def login_for_access_token(
    form_data: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """校验用户邮箱与密码并签发 Access / Refresh JWT 令牌。"""
    user = db.scalar(select(User).where(User.email == form_data.username))
    if user is None or not verify_password(form_data.password, user.hashed_password):
        raise AuthenticationError("邮箱或密码错误", code="invalid_credentials")
    if not user.is_active:
        raise PermissionDeniedError("账号已被停用", code="inactive_user")

    subject = str(user.id)
    return TokenResponse(
        access_token=create_access_token(subject=subject),
        refresh_token=create_refresh_token(subject=subject),
    )


@router.post("/refresh", response_model=TokenResponse)
def refresh_access_token(
    body: RefreshRequest,
    db: Annotated[Session, Depends(get_db)],
) -> TokenResponse:
    """校验 Refresh Token 并轮换签发新的令牌对。"""
    try:
        payload = decode_token(body.refresh_token, expected_type="refresh")
        sub = payload.get("sub")
        if not sub:
            raise AuthenticationError("无效的刷新令牌", code="invalid_refresh_token")
        user_id = uuid.UUID(sub)
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise AuthenticationError(
            "无效或已过期的刷新令牌", code="invalid_refresh_token"
        ) from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise AuthenticationError("用户不存在或已停用", code="invalid_refresh_token")

    subject = str(user.id)
    return TokenResponse(
        access_token=create_access_token(subject=subject),
        refresh_token=create_refresh_token(subject=subject),
    )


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
