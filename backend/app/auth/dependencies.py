from typing import Annotated
import uuid

import jwt
from fastapi import Depends, Header
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.exceptions import AuthenticationError, PermissionDeniedError
from app.core.security import decode_token, extract_token_version
from app.models.identity import User, Workspace, WorkspaceMember

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token")


def get_current_user(
    token: Annotated[str, Depends(oauth2_scheme)],
    db: Annotated[Session, Depends(get_db)],
) -> User:
    """校验 Bearer JWT 访问令牌及其版本号并返回当前活跃用户。"""
    try:
        payload = decode_token(token, expected_type="access")
        sub = payload.get("sub")
        token_ver = extract_token_version(payload)
        if not sub or token_ver is None:
            raise AuthenticationError("无效的访问令牌", code="unauthorized")
        user_id = uuid.UUID(sub)
    except (jwt.InvalidTokenError, ValueError) as exc:
        raise AuthenticationError("无效或已过期的访问令牌", code="unauthorized") from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active or user.token_version != token_ver:
        raise AuthenticationError("用户不存在、已停用或令牌已失效", code="unauthorized")
    return user


def get_current_workspace(
    current_user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    x_workspace_id: Annotated[uuid.UUID | None, Header(alias="X-Workspace-Id")] = None,
) -> Workspace:
    """解析并强制校验当前用户对目标工作区的访问权限（失败时 fail-closed 返回 403）。"""
    stmt = (
        select(Workspace)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == current_user.id)
    )
    if x_workspace_id is not None:
        stmt = stmt.where(Workspace.id == x_workspace_id)
        workspace = db.scalar(stmt)
        if workspace is None:
            raise PermissionDeniedError(
                "无权访问目标工作区", code="workspace_access_denied"
            )
        return workspace

    workspace = db.scalar(stmt.order_by(Workspace.created_at.asc()))
    if workspace is None:
        raise PermissionDeniedError(
            "当前用户未关联任何工作区", code="workspace_not_assigned"
        )
    return workspace
