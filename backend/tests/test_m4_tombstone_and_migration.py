from datetime import UTC, date, datetime
from email.header import Header
from email.mime.text import MIMEText
from pathlib import Path
import uuid

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.cli import init_owner
from app.core.database import Base
from app.core.security import encrypt_secret
from app.models.identity import AccountCredential, EmailAccount, Workspace, utc_now
from app.models.mail import MailDeletionTombstone, MailFolder, MailMessage
from app.providers.base import (
    FetchedRawMessage,
    FolderInfo,
    FolderStatus,
    MailProvider,
)
from app.storage.local_disk import LocalDiskStorage
from app.sync.service import create_sync_run, execute_sync_run


def _raw_eml(uid: int) -> bytes:
    msg = MIMEText(f"正文内容 #{uid}", "plain", "utf-8")
    msg["Message-ID"] = f"<m4-uid-{uid}@qq.com>"
    msg["Subject"] = Header(f"测试防复活邮件 #{uid}", "utf-8").encode()
    msg["From"] = f"sender{uid}@example.com"
    msg["To"] = "owner@qq.com"
    msg["Date"] = f"Thu, 26 Nov 2026 10:{uid % 60:02d}:00 +0800"
    return msg.as_bytes()


class _StaticImapProvider(MailProvider):
    def __init__(self, messages: dict[int, bytes], uid_validity: int = 7777) -> None:
        self.messages = messages
        self.uid_validity = uid_validity
        self.fetched_uids: list[int] = []

    def connect(self) -> None:
        pass

    def close(self) -> None:
        pass

    def verify_login(self) -> None:
        pass

    def list_folders(self) -> list[FolderInfo]:
        return [FolderInfo(remote_id="INBOX", name="INBOX")]

    def get_folder_status(self, remote_folder: str) -> FolderStatus:
        return FolderStatus(
            uid_validity=self.uid_validity,
            uid_next=(max(self.messages) + 1) if self.messages else 1,
        )

    def search_uids_since(self, remote_folder: str, since_date: date) -> list[int]:
        return sorted(self.messages.keys())

    def search_uids_after(self, remote_folder: str, min_uid: int) -> list[int]:
        return sorted(u for u in self.messages if u >= min_uid)

    def fetch_messages_peek(
        self, remote_folder: str, uids: list[int]
    ) -> list[FetchedRawMessage]:
        self.fetched_uids.extend(uids)
        return [
            FetchedRawMessage(
                uid=u,
                raw_bytes=self.messages[u],
                flags=(),
                internal_date=datetime(2026, 11, 26, 2, u % 60, tzinfo=UTC),
            )
            for u in uids
            if u in self.messages
        ]


def test_mail_message_has_soft_delete_columns_and_tombstone_model() -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with SF() as db:
        init_owner(db, "owner@example.com", "StrongPass123!")
        ws = db.scalar(select(Workspace))
        assert ws is not None
        acc = EmailAccount(
            workspace_id=ws.id,
            provider="imap_qq",
            email_address="owner@qq.com",
            auth_type="app_password",
            connection_status="connected",
        )
        db.add(acc)
        db.flush()

        now = utc_now()
        msg = MailMessage(
            workspace_id=ws.id,
            account_id=acc.id,
            remote_key="INBOX:7777:1",
            subject="软删除测试",
            sender="a@example.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="hello",
            raw_mime_storage_key="k1",
            received_at=now,
            content_hash="a" * 64,
            deleted_at=now,
            deleted_reason="user_trash",
        )
        db.add(msg)
        db.add(
            MailDeletionTombstone(
                workspace_id=ws.id,
                account_id=acc.id,
                remote_key="INBOX:7777:2",
                internet_message_id="<m4-uid-2@qq.com>",
                deleted_at=now,
            )
        )
        db.commit()

        # 同一账号同一 remote_key 重复写墓碑必须触发唯一约束
        db.add(
            MailDeletionTombstone(
                workspace_id=ws.id,
                account_id=acc.id,
                remote_key="INBOX:7777:2",
                deleted_at=now,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_sync_skips_soft_deleted_and_tombstoned_messages_on_reconcile_and_initial(
    tmp_path: Path,
) -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    storage = LocalDiskStorage(tmp_path / "storage")

    raw_messages = {1: _raw_eml(1), 2: _raw_eml(2), 3: _raw_eml(3)}
    provider = _StaticImapProvider(raw_messages, uid_validity=7777)

    with SF() as db:
        init_owner(db, "owner@example.com", "StrongPass123!")
        ws = db.scalar(select(Workspace))
        assert ws is not None
        acc = EmailAccount(
            workspace_id=ws.id,
            provider="imap_qq",
            email_address="owner@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=False,
        )
        db.add(acc)
        db.flush()
        ciphertext, key_ver = encrypt_secret("abcdefghijklmnop")
        db.add(
            AccountCredential(
                account_id=acc.id,
                ciphertext=ciphertext,
                key_version=key_ver,
            )
        )
        db.add(
            MailFolder(
                workspace_id=ws.id,
                account_id=acc.id,
                remote_id="INBOX",
                name="INBOX",
                is_sync_enabled=True,
            )
        )
        db.commit()
        ws_id = ws.id
        acc_id = acc.id

    # 首次同步导入 3 封邮件
    with SF() as db:
        run1 = create_sync_run(
            db, workspace_id=ws_id, account_id=acc_id, requested_mode="initial"
        )
        run1_id = run1.id
    execute_sync_run(
        run_id=run1_id,
        requested_mode="initial",
        session_factory=SF,
        provider_builder=lambda _p, _e, _s: provider,
        storage=storage,
    )

    # 将 uid=1 软删除，将 uid=2 物理删除、清理磁盘原文并写入墓碑
    with SF() as db:
        msg1 = db.scalar(
            select(MailMessage).where(MailMessage.remote_key == "INBOX:7777:1")
        )
        msg2 = db.scalar(
            select(MailMessage).where(MailMessage.remote_key == "INBOX:7777:2")
        )
        assert msg1 is not None and msg2 is not None
        msg2_raw_key = msg2.raw_mime_storage_key
        msg1.deleted_at = utc_now()
        msg1.deleted_reason = "user_trash"
        db.add(
            MailDeletionTombstone(
                workspace_id=ws_id,
                account_id=acc_id,
                remote_key=msg2.remote_key,
                internet_message_id=msg2.internet_message_id,
                deleted_at=utc_now(),
            )
        )
        db.delete(msg2)
        db.commit()

    storage.delete(msg2_raw_key)
    assert not storage.exists(msg2_raw_key)

    # 1) reconcile 同步不得重新拉取或复活 uid=1 / uid=2
    provider.fetched_uids.clear()
    with SF() as db:
        run2 = create_sync_run(
            db, workspace_id=ws_id, account_id=acc_id, requested_mode="reconcile"
        )
        run2_id = run2.id
    execute_sync_run(
        run_id=run2_id,
        requested_mode="reconcile",
        session_factory=SF,
        provider_builder=lambda _p, _e, _s: provider,
        storage=storage,
    )
    assert provider.fetched_uids == []
    assert not storage.exists(msg2_raw_key)

    # 2) 强制 initial 全量重跑也不得拉取 uid=2、不得把已永久删除的 .eml.zst 重新写回磁盘
    provider.fetched_uids.clear()
    with SF() as db:
        run3 = create_sync_run(
            db, workspace_id=ws_id, account_id=acc_id, requested_mode="initial"
        )
        run3_id = run3.id
    execute_sync_run(
        run_id=run3_id,
        requested_mode="initial",
        session_factory=SF,
        provider_builder=lambda _p, _e, _s: provider,
        storage=storage,
    )
    assert 2 not in provider.fetched_uids
    assert not storage.exists(msg2_raw_key)

    with SF() as db:
        all_msgs = list(
            db.scalars(
                select(MailMessage)
                .where(MailMessage.account_id == acc_id)
                .order_by(MailMessage.remote_key.asc())
            )
        )
        keys = [m.remote_key for m in all_msgs]
        assert keys == ["INBOX:7777:1", "INBOX:7777:3"]
        assert all_msgs[0].deleted_at is not None
        assert all_msgs[1].deleted_at is None


def test_storage_delete_is_idempotent_and_blocks_traversal(tmp_path: Path) -> None:
    storage = LocalDiskStorage(tmp_path / "storage")
    key = f"{uuid.uuid4()}/attachments/sample.zst"
    storage.put_bytes(key, b"payload", compress=True)
    assert storage.exists(key)

    storage.delete(key)
    assert not storage.exists(key)
    # 再次删除不存在的对象应幂等无异常
    storage.delete(key)

    with pytest.raises(ValueError):
        storage.delete("../outside.txt")


def test_all_alembic_revisions_fit_default_varchar32() -> None:
    """校验全部 Alembic 迁移脚本的 revision 与 down_revision 长度均不超过默认的 VARCHAR(32) 上限。"""
    backend_dir = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("path_separator", "os")
    script_dir = ScriptDirectory.from_config(cfg)

    scripts = list(script_dir.walk_revisions())
    assert scripts, "未扫描到任何 Alembic 迁移脚本"

    for script in scripts:
        assert len(script.revision) <= 32, (
            f"迁移脚本 {script.path} 的 revision {script.revision!r} "
            f"长度为 {len(script.revision)}，超过 alembic_version.version_num 默认 VARCHAR(32) 限制"
        )
        down_rev = script.down_revision
        if isinstance(down_rev, str):
            assert len(down_rev) <= 32, (
                f"迁移脚本 {script.path} 的 down_revision {down_rev!r} "
                f"长度为 {len(down_rev)}，超过 VARCHAR(32) 限制"
            )
        elif isinstance(down_rev, tuple):
            for item in down_rev:
                assert len(item) <= 32, (
                    f"迁移脚本 {script.path} 的 down_revision 项 {item!r} "
                    f"长度为 {len(item)}，超过 VARCHAR(32) 限制"
                )


def test_migration_0003_backfills_initialized_flag_for_workspaces_with_existing_rules() -> None:
    """验证 0003 迁移升级时将已有 ai_filter_rules 记录的工作区回填为已初始化，空规则工作区保持 False。"""
    import importlib.util

    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext
    import sqlalchemy as sa

    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0003_ai_rule_init_flag.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0003", mig_path)
    assert spec is not None and spec.loader is not None
    mig_0003 = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig_0003)

    engine = create_engine("sqlite://")
    meta = sa.MetaData()
    workspaces_pre = sa.Table(
        "workspaces",
        meta,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
    )
    rules_pre = sa.Table(
        "ai_filter_rules",
        meta,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=False),
        sa.Column("rule_type", sa.String(32), nullable=False),
        sa.Column("pattern", sa.String(255), nullable=False),
    )
    meta.create_all(engine)

    ws_custom_id = uuid.uuid4()
    ws_empty_id = uuid.uuid4()

    with engine.begin() as conn:
        conn.execute(
            sa.insert(workspaces_pre),
            [
                {"id": ws_custom_id, "name": "CustomWS", "slug": "custom-ws"},
                {"id": ws_empty_id, "name": "EmptyWS", "slug": "empty-ws"},
            ],
        )
        conn.execute(
            sa.insert(rules_pre),
            [
                {
                    "id": uuid.uuid4(),
                    "workspace_id": ws_custom_id,
                    "rule_type": "keyword_block",
                    "pattern": "机密",
                }
            ],
        )

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig_0003.upgrade()

        workspaces_post = sa.table(
            "workspaces",
            sa.column("id", sa.Uuid()),
            sa.column("default_ai_rules_initialized", sa.Boolean()),
        )
        rows = {
            row.id: bool(row.default_ai_rules_initialized)
            for row in conn.execute(sa.select(workspaces_post))
        }

    assert rows[ws_custom_id] is True
    assert rows[ws_empty_id] is False

