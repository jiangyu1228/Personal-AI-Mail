import uuid

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.service import ensure_default_filter_rules_initialized
from app.auth.schemas import AccountEmail, RegisterRequest, TokenResponse
from app.core.exceptions import AppError, ConflictError
from app.core.security import (
    create_access_token,
    create_refresh_token,
    hash_password,
    verify_password,
)
from app.models.identity import User, Workspace, WorkspaceMember

_login_email = TypeAdapter(AccountEmail)


def normalize_login_email(email: str) -> str:
    """规范化新账号邮箱，并允许旧管理员命令仍识别历史登录名。"""
    try:
        return _login_email.validate_python(email)
    except ValidationError:
        return email.lower()


def find_email_owner(db: Session, email: str) -> User | None:
    """识别旧账号中仅大小写不同的邮箱，防止同一邮箱重复建号。"""
    return db.scalar(select(User).where(func.lower(User.email) == email).limit(1))


def find_login_user(db: Session, email: str) -> User | None:
    """优先匹配邮箱原值与规范化小写值，未命中时对唯一的历史混合大小写账号做兼容兜底。"""
    user = db.scalar(select(User).where(User.email == email))
    if user is not None:
        return user
    normalized = normalize_login_email(email)
    if normalized != email:
        user = db.scalar(select(User).where(User.email == normalized))
        if user is not None:
            return user
    matches = list(db.scalars(select(User).where(func.lower(User.email) == normalized).limit(2)))
    if len(matches) == 1:
        return matches[0]
    return None


def issue_tokens(user: User, *, token_version: int | None = None) -> TokenResponse:
    """为已通过身份校验或刚创建的用户签发绑定当前 token_version 的令牌对。"""
    subject = str(user.id)
    ver = user.token_version if token_version is None else token_version
    return TokenResponse(
        access_token=create_access_token(subject=subject, token_version=ver),
        refresh_token=create_refresh_token(subject=subject, token_version=ver),
    )


def create_personal_user(
    db: Session, request: RegisterRequest, *, commit: bool = True
) -> tuple[User, Workspace]:
    """在同一事务中创建普通用户、工作区、成员和默认规则，允许调用方延后提交。"""
    duplicate_email = ConflictError("该邮箱已注册", code="email_already_registered")
    if find_email_owner(db, request.email) is not None:
        raise duplicate_email

    workspace_id = uuid.uuid4()
    workspace = Workspace(
        id=workspace_id, name=request.workspace_name, slug=f"personal-{workspace_id.hex}"
    )
    user = User(
        email=request.email, hashed_password=hash_password(request.password.get_secret_value())
    )

    try:
        db.add(WorkspaceMember(user=user, workspace=workspace, role="owner"))
        db.flush()
        ensure_default_filter_rules_initialized(db, workspace_id=workspace_id, commit=False)
        if commit:
            db.commit()
    except IntegrityError:
        db.rollback()
        if find_email_owner(db, request.email) is not None:
            raise duplicate_email from None
        raise
    except Exception:
        db.rollback()
        raise
    return user, workspace


def register_personal_user(db: Session, request: RegisterRequest) -> TokenResponse:
    """令牌签发成功后提交注册，失败时回滚，避免留下无法重试的账号。"""
    try:
        user, _ = create_personal_user(db, request, commit=False)
        tokens = issue_tokens(user)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return tokens


def change_user_password(
    db: Session, user: User, old_password: str, new_password: str
) -> TokenResponse:
    """验证旧密码，原子更新哈希并递增 token_version 以失效全部旧令牌，再返回新令牌对。"""
    previous_hash = user.hashed_password
    if not verify_password(old_password, previous_hash):
        raise AppError("当前密码错误", code="invalid_current_password", status_code=400)
    try:
        new_version = db.scalar(
            update(User)
            .where(
                User.id == user.id,
                User.is_active.is_(True),
                User.hashed_password == previous_hash,
            )
            .values(
                hashed_password=hash_password(new_password),
                token_version=User.token_version + 1,
            )
            .returning(User.token_version)
        )
        if new_version is None:
            db.rollback()
            raise ConflictError("账号状态已改变，请重试", code="password_change_conflict")
        tokens = issue_tokens(user, token_version=int(new_version))
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(user)
    return tokens
