import argparse
import re
import sys

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.service import ensure_default_filter_rules_initialized
from app.core.database import get_session_factory
from app.core.security import hash_password
from app.models.identity import User, Workspace, WorkspaceMember


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "personal"


def init_owner(
    db: Session,
    email: str,
    password: str,
    full_name: str = "Owner",
    workspace_name: str = "Personal",
) -> tuple[User, Workspace, bool]:
    """初始化系统管理员与默认工作区；新建工作区时同步一次性灌入默认 AI 敏感拦截规则。"""
    existing_user = db.scalar(select(User).where(User.email == email))
    if existing_user is not None:
        membership = db.scalar(
            select(WorkspaceMember).where(WorkspaceMember.user_id == existing_user.id)
        )
        workspace = db.get(Workspace, membership.workspace_id) if membership else None
        if workspace is None:
            workspace = Workspace(name=workspace_name, slug=_slugify(workspace_name))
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
        email=email,
        hashed_password=hash_password(password),
        full_name=full_name,
        is_active=True,
        is_superuser=True,
    )
    db.add(user)
    db.flush()

    base_slug = _slugify(workspace_name)
    slug = base_slug
    suffix = 1
    while db.scalar(select(Workspace).where(Workspace.slug == slug)) is not None:
        suffix += 1
        slug = f"{base_slug}-{suffix}"

    workspace = Workspace(name=workspace_name, slug=slug)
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

    args = parser.parse_args(argv)

    if args.command == "init-owner":
        session_factory = get_session_factory()
        with session_factory() as db:
            user, workspace, created = init_owner(
                db=db,
                email=args.email,
                password=args.password,
                full_name=args.full_name,
                workspace_name=args.workspace_name,
            )
            status_label = "Created" if created else "Already exists"
            print(
                f"{status_label}: user={user.email} (id={user.id}), "
                f"workspace={workspace.name} (id={workspace.id})"
            )
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
