import argparse
import re
import sys
from getpass import getpass

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.service import ensure_default_filter_rules_initialized
from app.auth.schemas import RegisterRequest
from app.auth.service import create_personal_user, find_email_owner, normalize_login_email
from app.core.database import get_session_factory
from app.core.exceptions import AppError, ConflictError
from app.core.security import hash_password
from app.models.identity import User, Workspace, WorkspaceMember


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "personal"


def _allocate_unique_workspace_slug(db: Session, workspace_name: str) -> str:
    """基于工作区名称生成唯一的 slug，避免与其他工作区撞名。"""
    base_slug = _slugify(workspace_name)
    slug = base_slug
    suffix = 1
    while db.scalar(select(Workspace).where(Workspace.slug == slug)) is not None:
        suffix += 1
        slug = f"{base_slug}-{suffix}"
    return slug


def init_owner(
    db: Session,
    email: str,
    password: str,
    full_name: str = "Owner",
    workspace_name: str = "Personal",
    *,
    require_superuser: bool = False,
) -> tuple[User, Workspace, bool]:
    """初始化系统管理员与默认工作区；新建工作区时同步一次性灌入默认 AI 敏感拦截规则。"""
    normalized_email = normalize_login_email(email)
    existing_user = db.scalar(select(User).where(User.email == email))
    if existing_user is None:
        existing_user = find_email_owner(db, normalized_email)
    if existing_user is not None:
        if require_superuser and not existing_user.is_superuser:
            raise ConflictError("该邮箱已被普通用户使用", code="email_already_registered")
        membership = db.scalar(
            select(WorkspaceMember).where(WorkspaceMember.user_id == existing_user.id)
        )
        workspace = db.get(Workspace, membership.workspace_id) if membership else None
        if workspace is None:
            workspace = Workspace(
                name=workspace_name,
                slug=_allocate_unique_workspace_slug(db, workspace_name),
            )
            db.add(workspace)
            db.flush()
            db.add(
                WorkspaceMember(
                    workspace_id=workspace.id, user_id=existing_user.id, role="owner"
                )
            )
            ensure_default_filter_rules_initialized(
                db, workspace_id=workspace.id, commit=False
            )
            db.commit()
            db.refresh(workspace)
        return existing_user, workspace, False

    user = User(
        email=normalized_email,
        hashed_password=hash_password(password),
        full_name=full_name,
        is_active=True,
        is_superuser=True,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        if find_email_owner(db, normalized_email) is not None:
            raise ConflictError("该邮箱已被使用", code="email_already_registered") from None
        raise

    workspace = Workspace(
        name=workspace_name,
        slug=_allocate_unique_workspace_slug(db, workspace_name),
    )
    db.add(workspace)
    db.flush()

    db.add(WorkspaceMember(workspace_id=workspace.id, user_id=user.id, role="owner"))
    ensure_default_filter_rules_initialized(
        db, workspace_id=workspace.id, commit=False
    )
    db.commit()
    db.refresh(user)
    db.refresh(workspace)
    return user, workspace, True


def main(argv: list[str] | None = None) -> int:
    """解析管理员命令并在独立数据库会话中执行。"""
    parser = argparse.ArgumentParser(description="Personal AI Mail OS CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser(
        "init-owner", help="Initialize the owner account and default workspace"
    )
    init_parser.add_argument("--email", required=True, help="Owner login email")
    init_parser.add_argument("--password", required=True, help="Owner login password")
    init_parser.add_argument("--full-name", default="Owner", help="Owner display name")
    init_parser.add_argument(
        "--workspace-name", default="Personal", help="Default workspace name"
    )

    create_parser = subparsers.add_parser(
        "create-user", help="Create a user with a personal workspace"
    )
    create_parser.add_argument("--email", required=True, help="Login email")
    create_parser.add_argument("--password", help="Login password (prompted if omitted)")
    create_parser.add_argument("--workspace-name", required=True, help="Personal workspace name")

    args = parser.parse_args(argv)

    if args.command == "init-owner":
        session_factory = get_session_factory()
        try:
            with session_factory() as db:
                user, workspace, created = init_owner(
                    db=db,
                    email=args.email,
                    password=args.password,
                    full_name=args.full_name,
                    workspace_name=args.workspace_name,
                    require_superuser=True,
                )
                status_label = "Created" if created else "Already exists"
                print(
                    f"{status_label}: user={user.email} (id={user.id}), "
                    f"workspace={workspace.name} (id={workspace.id})"
                )
        except AppError as exc:
            print(exc.message, file=sys.stderr)
            return 1
        return 0

    if args.command == "create-user":
        try:
            request = RegisterRequest(
                email=args.email,
                password=args.password if args.password is not None else getpass("新用户密码："),
                workspace_name=args.workspace_name,
            )
        except ValidationError:
            print(
                "邮箱或工作区名称无效，或密码不符合要求（至少 8 个字符，UTF-8 不超过 72 字节）。",
                file=sys.stderr,
            )
            return 2
        try:
            session_factory = get_session_factory()
            with session_factory() as db:
                user, workspace = create_personal_user(db, request)
                print(
                    f"Created: user={user.email} (id={user.id}), "
                    f"workspace={workspace.name} (id={workspace.id})"
                )
        except AppError as exc:
            print(exc.message, file=sys.stderr)
            return 1
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
