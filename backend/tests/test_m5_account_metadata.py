from datetime import UTC, datetime, timedelta
from pathlib import Path
import uuid

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.mail.service import list_mail_messages
from app.models import Base
from app.models.identity import EmailAccount, Workspace
from app.models.mail import MailMessage


def test_m5_migration_preserves_existing_accounts_and_enforces_single_default() -> None:
    """从已部署的 0004 升级及回退，旧账号可继续访问且默认发件人互斥。"""
    backend_dir = Path(__file__).resolve().parents[1]
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "alembic"))
    config.set_main_option("path_separator", "os")
    scripts = ScriptDirectory.from_config(config)
    migration = next(
        (script for script in scripts.walk_revisions() if script.revision == "0005_multi_account_metadata"),
        None,
    )
    assert migration is not None
    assert migration.down_revision == "0004_storage_cleanup_queue"

    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        for script in reversed(list(scripts.iterate_revisions(migration.down_revision, "base"))):
            script.module.upgrade()

        pre = sa.MetaData()
        workspace_table = sa.Table("workspaces", pre, autoload_with=conn)
        account_table = sa.Table("email_accounts", pre, autoload_with=conn)
        now = datetime.now(UTC)
        workspace_id = uuid.uuid4().hex
        conn.execute(
            workspace_table.insert(),
            dict(id=workspace_id, name="Legacy", slug="legacy", created_at=now, updated_at=now),
        )
        conn.execute(
            account_table.insert(),
            [
                dict(
                    id=uuid.uuid4().hex,
                    workspace_id=workspace_id,
                    email_address=email,
                    provider="imap_qq",
                    auth_type="app_password",
                    connection_status="connected",
                    ai_enabled=True,
                    created_at=now,
                    updated_at=now,
                )
                for email in ("first@qq.com", "second@qq.com")
            ],
        )
        migration.module.upgrade()

        upgraded = sa.Table("email_accounts", sa.MetaData(), autoload_with=conn)
        assert conn.execute(
            sa.select(upgraded.c.display_name, upgraded.c.color_tag, upgraded.c.is_default_sender)
        ).all() == [(None, None, False), (None, None, False)]
        with pytest.raises(IntegrityError), conn.begin_nested():
            conn.execute(upgraded.update().values(is_default_sender=True))

        migration.module.downgrade()
        restored = sa.Table("email_accounts", sa.MetaData(), autoload_with=conn)
        assert set(restored.c.keys()) == set(account_table.c.keys())
        assert set(conn.scalars(sa.select(restored.c.email_address))) == {
            "first@qq.com", "second@qq.com"
        }
    engine.dispose()


def test_mail_list_enriches_current_page_with_workspace_scoped_account_metadata() -> None:
    """列表在固定查询次数内追加账号字段，并避免跨工作区账号数据泄漏。"""
    engine = sa.create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        own = Workspace(name="Own", slug="own")
        other = Workspace(name="Other", slug="other")
        db.add_all([own, other])
        db.flush()
        first = EmailAccount(workspace_id=own.id, email_address="work@qq.com")
        first.display_name = "工作"
        first.color_tag = "emerald"
        legacy = EmailAccount(workspace_id=own.id, email_address="legacy@qq.com")
        foreign = EmailAccount(workspace_id=other.id, email_address="hidden@qq.com")
        foreign.display_name = "其他工作区"
        db.add_all([first, legacy, foreign])
        db.flush()
        now = datetime.now(UTC)
        for offset, (workspace, account) in enumerate(
            ((own, first), (own, legacy), (own, foreign), (other, foreign))
        ):
            db.add(
                MailMessage(
                    workspace_id=workspace.id,
                    account_id=account.id,
                    remote_key=str(offset),
                    subject=f"邮件 {offset}",
                    sender="sender@example.com",
                    body_text="正文",
                    raw_mime_storage_key=f"raw/{offset}",
                    received_at=now - timedelta(seconds=offset),
                    content_hash="a" * 64,
                )
            )
        db.commit()

        statements: list[str] = []

        def capture_query(_conn, _cursor, statement, _params, _context, _many) -> None:
            """记录列表查询，避免未来按每封邮件额外加载账号。"""
            statements.append(statement)

        sa.event.listen(engine, "before_cursor_execute", capture_query)
        try:
            page = list_mail_messages(db, workspace_id=own.id, page_size=3)
        finally:
            sa.event.remove(engine, "before_cursor_execute", capture_query)

        assert len(statements) == 3
        assert page.total == 3
        items = [item.model_dump() for item in page.items]
        assert [item["subject"] for item in items] == ["邮件 0", "邮件 1", "邮件 2"]
        fields = ("account_email", "account_display_name", "account_color_tag", "account_provider")
        assert [tuple(item.get(field) for field in fields) for item in items] == [
            ("work@qq.com", "工作", "emerald", "imap_qq"),
            ("legacy@qq.com", None, None, "imap_qq"),
            (None, None, None, None),
        ]
    engine.dispose()
