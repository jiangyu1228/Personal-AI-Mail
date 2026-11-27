from collections.abc import Generator
from datetime import UTC, date, datetime
import hashlib
from pathlib import Path
from typing import Any
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.approvals.dependencies import (
    get_approvals_provider_builder,
    get_approvals_session_factory,
    get_mail_sender_builder,
)
from app.cli import init_owner
from app.core.database import Base, get_db
from app.core.exceptions import ExternalServiceError
from app.core.security import encrypt_secret, hash_password
from app.main import app
from app.models.ai_approval import AIAnalysis, Approval
from app.models.identity import (
    AccountCredential,
    EmailAccount,
    User,
    Workspace,
    WorkspaceMember,
    utc_now,
)
from app.models.mail import (
    Attachment,
    MailDeletionTombstone,
    MailFolder,
    MailMessage,
)
from app.providers.base import (
    FetchedRawMessage,
    FolderInfo,
    FolderStatus,
    MailProvider,
    MailSender,
    OutboundEmailMessage,
    SentMailReceipt,
)
from app.providers.imap_qq import QQImapProvider
from app.storage.dependencies import get_storage
from app.storage.local_disk import LocalDiskStorage


class _DummySender(MailSender):
    def connect(self) -> None:
        pass

    def close(self) -> None:
        pass

    def send_message(self, message: OutboundEmailMessage) -> SentMailReceipt:
        return SentMailReceipt(internet_message_id="<dummy@qq.com>")


class SpyTrashMailProvider(MailProvider):
    """记录远端 move_to_trash 调用并支持模拟外部异常的测试 Provider。"""

    def __init__(self) -> None:
        self.moved_calls: list[tuple[str, list[int]]] = []
        self.fail_next = False
        self.uid_validity = 100

    def connect(self) -> None:
        pass

    def close(self) -> None:
        pass

    def verify_login(self) -> None:
        pass

    def list_folders(self) -> list[FolderInfo]:
        return [
            FolderInfo(remote_id="INBOX", name="INBOX"),
            FolderInfo(remote_id="Deleted Messages", name="已删除", flags=("\\Trash",)),
        ]

    def get_folder_status(self, remote_folder: str) -> FolderStatus:
        return FolderStatus(uid_validity=self.uid_validity, uid_next=10)

    def search_uids_since(self, remote_folder: str, since_date: date) -> list[int]:
        return []

    def search_uids_after(self, remote_folder: str, min_uid: int) -> list[int]:
        return []

    def fetch_messages_peek(
        self, remote_folder: str, uids: list[int]
    ) -> list[FetchedRawMessage]:
        return []

    def move_to_trash(self, remote_folder: str, uids: list[int]) -> int:
        if self.fail_next:
            raise ExternalServiceError("模拟 IMAP 移动至垃圾箱超时", code="imap_move_trash_failed")
        self.moved_calls.append((remote_folder, list(uids)))
        return len(uids)


@pytest.fixture
def delete_approval_env(tmp_path: Path) -> Generator[
    tuple[
        TestClient,
        sessionmaker[Session],
        LocalDiskStorage,
        SpyTrashMailProvider,
        uuid.UUID,
        list[uuid.UUID],
        dict[str, str],
    ],
    None,
    None,
]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    storage = LocalDiskStorage(tmp_path / "storage")
    spy_provider = SpyTrashMailProvider()

    def override_get_db() -> Generator[Session, None, None]:
        db = SF()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_approvals_session_factory] = lambda: SF
    app.dependency_overrides[get_mail_sender_builder] = lambda: (
        lambda _p, _e, _s: _DummySender()
    )
    app.dependency_overrides[get_approvals_provider_builder] = lambda: (
        lambda _p, _e, _s: spy_provider
    )
    app.dependency_overrides[get_storage] = lambda: storage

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
        ciphertext, key_ver = encrypt_secret("abcdefghijklmnop")
        db.add(
            AccountCredential(
                account_id=acc.id, ciphertext=ciphertext, key_version=key_ver
            )
        )
        folder = MailFolder(
            workspace_id=ws.id,
            account_id=acc.id,
            remote_id="INBOX",
            name="INBOX",
            is_sync_enabled=True,
        )
        db.add(folder)
        db.flush()

        # 写入真实磁盘文件：2 个独立 .eml、1 个共享附件、1 个独享附件
        raw1_key = f"{ws.id}/raw/{acc.id}/m1.eml.zst"
        raw2_key = f"{ws.id}/raw/{acc.id}/m2.eml.zst"
        shared_att_bytes = b"shared-pdf-content"
        shared_hash = hashlib.sha256(shared_att_bytes).hexdigest()
        shared_att_key = f"{ws.id}/attachments/{shared_hash}.zst"
        unique_att_bytes = b"unique-doc-content"
        unique_hash = hashlib.sha256(unique_att_bytes).hexdigest()
        unique_att_key = f"{ws.id}/attachments/{unique_hash}.zst"

        storage.put_bytes(raw1_key, b"raw-email-1", compress=True)
        storage.put_bytes(raw2_key, b"raw-email-2", compress=True)
        storage.put_bytes(shared_att_key, shared_att_bytes, compress=True)
        storage.put_bytes(unique_att_key, unique_att_bytes, compress=True)

        now = datetime(2026, 11, 26, 9, 0, tzinfo=UTC)
        m1 = MailMessage(
            workspace_id=ws.id,
            account_id=acc.id,
            folder_id=folder.id,
            remote_key="INBOX:100:11",
            internet_message_id="<m1@qq.com>",
            subject="待永久删除邮件 1",
            sender="sender1@example.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="正文 1",
            raw_mime_storage_key=raw1_key,
            received_at=now,
            deleted_at=utc_now(),
            deleted_reason="user_trash",
            content_hash="1" * 64,
        )
        m2 = MailMessage(
            workspace_id=ws.id,
            account_id=acc.id,
            folder_id=folder.id,
            remote_key="INBOX:100:12",
            internet_message_id="<m2@qq.com>",
            subject="待永久删除邮件 2",
            sender="sender2@example.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="正文 2",
            raw_mime_storage_key=raw2_key,
            received_at=now,
            deleted_at=utc_now(),
            deleted_reason="user_trash",
            content_hash="2" * 64,
        )
        db.add_all([m1, m2])
        db.flush()

        db.add_all(
            [
                Attachment(
                    workspace_id=ws.id,
                    message_id=m1.id,
                    filename="shared.pdf",
                    content_type="application/pdf",
                    size_bytes=len(shared_att_bytes),
                    checksum_sha256=shared_hash,
                    storage_key=shared_att_key,
                ),
                Attachment(
                    workspace_id=ws.id,
                    message_id=m1.id,
                    filename="unique.txt",
                    content_type="text/plain",
                    size_bytes=len(unique_att_bytes),
                    checksum_sha256=unique_hash,
                    storage_key=unique_att_key,
                ),
                Attachment(
                    workspace_id=ws.id,
                    message_id=m2.id,
                    filename="shared.pdf",
                    content_type="application/pdf",
                    size_bytes=len(shared_att_bytes),
                    checksum_sha256=shared_hash,
                    storage_key=shared_att_key,
                ),
                AIAnalysis(
                    workspace_id=ws.id,
                    message_id=m1.id,
                    category="通知",
                    summary="测试摘要",
                    action_items=[],
                    model_name="mock",
                    status="completed",
                ),
            ]
        )
        db.commit()
        ws_id = ws.id
        msg_ids = [m1.id, m2.id]
        keys = {
            "raw1": raw1_key,
            "raw2": raw2_key,
            "shared_att": shared_att_key,
            "unique_att": unique_att_key,
        }

    with TestClient(app) as client:
        yield client, SF, storage, spy_provider, ws_id, msg_ids, keys

    app.dependency_overrides.clear()


def _login_headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    resp = client.post(
        "/auth/token", data={"username": email, "password": password}
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def test_create_delete_approval_requires_confirm_and_idempotency(
    delete_approval_env,
) -> None:
    client, sf, storage, _spy, _ws_id, msg_ids, keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    r1 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-key-001",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    )
    assert r1.status_code == 201
    a1 = r1.json()
    assert a1["action_type"] == "delete_mail"
    assert a1["status"] == "pending"
    assert len(a1["payload"]["messages"]) == 1
    assert a1["payload"]["messages"][0]["subject"] == "待永久删除邮件 1"

    # 未审批确认前，数据库与磁盘均不得被删除
    with sf() as db:
        assert db.get(MailMessage, msg_ids[0]) is not None
    assert storage.exists(keys["raw1"])

    # 同幂等键同载荷返回 200 且指向同一审批单
    r2 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-key-001",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    )
    assert r2.status_code == 200
    assert r2.json()["id"] == a1["id"]

    # 同幂等键异载荷必须返回 409
    r_conflict = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-key-001",
            "message_ids": [str(msg_ids[1])],
            "sync_remote_trash": False,
        },
        headers=headers,
    )
    assert r_conflict.status_code == 409

    # 驳回后邮件保持完好
    r_rej = client.post(f"/approvals/{a1['id']}/reject", headers=headers)
    assert r_rej.status_code == 200
    assert r_rej.json()["status"] == "rejected"
    with sf() as db:
        assert db.get(MailMessage, msg_ids[0]) is not None


def test_approve_delete_mail_purges_db_writes_tombstone_and_preserves_shared_attachment(
    delete_approval_env,
) -> None:
    client, sf, storage, spy_provider, _ws_id, msg_ids, keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 1. 创建并审批删除 m1（含独享附件与共享附件）
    created1 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-m1",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()
    res1 = client.post(f"/approvals/{created1['id']}/approve", headers=headers)
    assert res1.status_code == 200
    assert res1.json()["status"] == "executed"
    assert res1.json()["payload"]["deleted_count"] == 1
    assert spy_provider.moved_calls == []

    # 校验：m1 行已删、墓碑已写、raw1 与独享附件已删盘、共享附件仍保留在磁盘
    with sf() as db:
        assert db.get(MailMessage, msg_ids[0]) is None
        tomb = db.scalar(
            select(MailDeletionTombstone).where(
                MailDeletionTombstone.remote_key == "INBOX:100:11"
            )
        )
        assert tomb is not None
    assert not storage.exists(keys["raw1"])
    assert not storage.exists(keys["unique_att"])
    assert storage.exists(keys["shared_att"])

    # 重复 approve 幂等返回 executed
    res1_dup = client.post(f"/approvals/{created1['id']}/approve", headers=headers)
    assert res1_dup.status_code == 200
    assert res1_dup.json()["status"] == "executed"

    # 2. 创建并审批删除 m2 后，共享附件归零引用，应被安全删盘
    created2 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-m2",
            "message_ids": [str(msg_ids[1])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()
    res2 = client.post(f"/approvals/{created2['id']}/approve", headers=headers)
    assert res2.status_code == 200
    assert res2.json()["status"] == "executed"
    assert not storage.exists(keys["raw2"])
    assert not storage.exists(keys["shared_att"])


def test_approve_delete_mail_sync_remote_trash_success_and_failure_preserves_local(
    delete_approval_env,
) -> None:
    client, sf, storage, spy_provider, _ws_id, msg_ids, keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 1. 远端失败时审批单标 failed，本地数据库、磁盘与墓碑均不受损
    spy_provider.fail_next = True
    a_fail = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-remote-fail",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": True,
        },
        headers=headers,
    ).json()
    r_fail = client.post(f"/approvals/{a_fail['id']}/approve", headers=headers)
    assert r_fail.status_code == 502

    with sf() as db:
        rec = db.get(Approval, uuid.UUID(a_fail["id"]))
        assert rec is not None and rec.status == "failed"
        assert db.get(MailMessage, msg_ids[0]) is not None
        assert (
            db.scalar(
                select(MailDeletionTombstone).where(
                    MailDeletionTombstone.remote_key == "INBOX:100:11"
                )
            )
            is None
        )
    assert storage.exists(keys["raw1"])

    # 2. 远端恢复正常后新建审批单执行，成功调用 move_to_trash 并清理本地
    spy_provider.fail_next = False
    a_ok = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-remote-ok",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": True,
        },
        headers=headers,
    ).json()
    r_ok = client.post(f"/approvals/{a_ok['id']}/approve", headers=headers)
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "executed"
    assert spy_provider.moved_calls == [("INBOX", [11])]
    with sf() as db:
        assert db.get(MailMessage, msg_ids[0]) is None


def test_delete_approval_blocks_cross_workspace_messages(
    delete_approval_env,
) -> None:
    client, sf, _storage, _spy, _ws_id, msg_ids, _keys = delete_approval_env
    with sf() as db:
        u2 = User(
            email="attacker@example.com",
            hashed_password=hash_password("OtherPass123!"),
            is_active=True,
        )
        ws2 = Workspace(name="WS2", slug="ws2-del")
        db.add_all([u2, ws2])
        db.flush()
        db.add(WorkspaceMember(workspace_id=ws2.id, user_id=u2.id, role="owner"))
        db.commit()

    headers_b = _login_headers(client, "attacker@example.com", "OtherPass123!")
    resp = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "cross-ws-del",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers_b,
    )
    assert resp.status_code == 404
    assert "待永久删除邮件 1" not in resp.text


def test_qq_imap_provider_move_to_trash() -> None:
    calls: list[tuple[str, Any]] = []

    class FakeImapClient:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def login(self, user: str, pwd: str) -> None:
            calls.append(("login", user))

        def list_folders(self) -> list[tuple[tuple[bytes, ...], bytes, str]]:
            return [
                ((b"\\HasNoChildren",), b"/", "INBOX"),
                ((b"\\Trash",), b"/", "Deleted Messages"),
            ]

        def select_folder(self, folder: str, readonly: bool = False) -> None:
            calls.append(("select", (folder, readonly)))

        def move(self, uids: list[int], folder: str) -> None:
            calls.append(("move", (list(uids), folder)))

        def logout(self) -> None:
            calls.append(("logout", None))

    provider = QQImapProvider(
        email_address="owner@qq.com",
        auth_code="abcdefghijklmnop",
        client_factory=FakeImapClient,
    )
    with provider:
        moved = provider.move_to_trash("INBOX", [11, 12])

    assert moved == 2
    assert ("select", ("INBOX", False)) in calls
    assert ("move", ([11, 12], "Deleted Messages")) in calls


def test_sync_remote_trash_aborts_on_uid_validity_mismatch(
    delete_approval_env,
) -> None:
    client, sf, storage, spy_provider, _ws_id, msg_ids, keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 模拟远端文件夹重建导致 UIDVALIDITY 变更（100 -> 999）
    spy_provider.uid_validity = 999
    approval = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-uid-validity-mismatch",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": True,
        },
        headers=headers,
    ).json()

    resp = client.post(f"/approvals/{approval['id']}/approve", headers=headers)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "imap_uid_validity_mismatch"
    assert spy_provider.moved_calls == []

    # 审批单标 failed，且本地邮件与磁盘原文完好保留
    with sf() as db:
        rec = db.get(Approval, uuid.UUID(approval["id"]))
        assert rec is not None and rec.status == "failed"
        assert db.get(MailMessage, msg_ids[0]) is not None
    assert storage.exists(keys["raw1"])


def test_duplicate_delete_approvals_and_preexisting_tombstone_do_not_fail(
    delete_approval_env,
) -> None:
    client, sf, _storage, _spy, ws_id, msg_ids, _keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 创建两张包含同一邮件的独立 pending 审批单
    a1 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "dup-del-1",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()
    a2 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "dup-del-2",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()

    # 模拟极端并发下墓碑已被提前写入，再执行审批不得触发 IntegrityError
    with sf() as db:
        m1 = db.get(MailMessage, msg_ids[0])
        assert m1 is not None
        db.add(
            MailDeletionTombstone(
                workspace_id=ws_id,
                account_id=m1.account_id,
                remote_key=m1.remote_key,
                deleted_at=utc_now(),
            )
        )
        db.commit()

    r1 = client.post(f"/approvals/{a1['id']}/approve", headers=headers)
    assert r1.status_code == 200
    assert r1.json()["status"] == "executed"

    r2 = client.post(f"/approvals/{a2['id']}/approve", headers=headers)
    assert r2.status_code == 200
    assert r2.json()["status"] == "executed"
    assert r2.json()["payload"]["deleted_count"] == 0


def test_delete_approval_records_partial_remote_progress_on_second_folder_failure(
    delete_approval_env,
) -> None:
    """验证多文件夹远端移入垃圾箱第一批成功、第二批失败时，数据库保留已完成远端批次明细与数量。"""
    client, sf, storage, spy_provider, ws_id, msg_ids, keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 新增第二个文件夹 Archive 及其下的一封待删除邮件 m3
    with sf() as db:
        m1 = db.get(MailMessage, msg_ids[0])
        assert m1 is not None
        acc_id = m1.account_id
        archive_folder = MailFolder(
            workspace_id=ws_id,
            account_id=acc_id,
            remote_id="Archive",
            name="归档",
            is_sync_enabled=True,
        )
        db.add(archive_folder)
        db.flush()
        raw3_key = f"{ws_id}/raw/{acc_id}/m3.eml.zst"
        storage.put_bytes(raw3_key, b"raw-email-3", compress=True)
        m3 = MailMessage(
            workspace_id=ws_id,
            account_id=acc_id,
            folder_id=archive_folder.id,
            remote_key="Archive:200:33",
            internet_message_id="<m3@qq.com>",
            subject="归档待删邮件 3",
            sender="sender3@example.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="正文 3",
            raw_mime_storage_key=raw3_key,
            received_at=datetime(2026, 11, 26, 10, 0, tzinfo=UTC),
            deleted_at=utc_now(),
            deleted_reason="user_trash",
            content_hash="3" * 64,
        )
        db.add(m3)
        db.commit()
        m3_id = m3.id

    def get_status_per_folder(remote_folder: str) -> FolderStatus:
        if remote_folder == "Archive":
            return FolderStatus(uid_validity=200, uid_next=50)
        return FolderStatus(uid_validity=100, uid_next=20)

    call_count = 0

    def move_first_ok_second_fail(remote_folder: str, uids: list[int]) -> int:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            spy_provider.moved_calls.append((remote_folder, list(uids)))
            return len(uids)
        raise ExternalServiceError(
            "模拟第二批文件夹移入远端垃圾箱失败",
            code="imap_move_trash_failed",
        )

    spy_provider.get_folder_status = get_status_per_folder  # type: ignore[method-assign]
    spy_provider.move_to_trash = move_first_ok_second_fail  # type: ignore[method-assign]

    approval = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-partial-two-folders",
            "message_ids": [str(msg_ids[0]), str(m3_id)],
            "sync_remote_trash": True,
        },
        headers=headers,
    ).json()

    resp = client.post(f"/approvals/{approval['id']}/approve", headers=headers)
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "imap_move_trash_failed"
    assert len(spy_provider.moved_calls) == 1

    with sf() as db:
        rec = db.get(Approval, uuid.UUID(approval["id"]))
        assert rec is not None
        assert rec.status == "failed"
        assert rec.payload["error_code"] == "imap_move_trash_failed"
        assert rec.payload["remote_trashed_count"] == 1
        execution = rec.payload.get("execution")
        assert isinstance(execution, dict)
        assert execution["stage"] == "failed"
        batches = execution.get("completed_remote_batches")
        assert isinstance(batches, list) and len(batches) == 1
        assert batches[0] == {
            "account_id": str(acc_id),
            "folder_remote_id": "INBOX",
            "uid_validity": 100,
            "uids": [11],
            "moved_count": 1,
        }
        # 远端部分失败时绝不删除本地记录与文件
        assert db.get(MailMessage, msg_ids[0]) is not None
        assert db.get(MailMessage, m3_id) is not None
    assert storage.exists(keys["raw1"])
    assert storage.exists(raw3_key)


def test_delete_approval_persists_local_cleanup_stage_and_handles_stage3_db_failure(
    delete_approval_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证进入本地清理前持久化 stage=local_cleanup，且阶段 3 数据库异常时安全回滚并标记 failed。"""
    import app.approvals.service as approval_service

    client, sf, storage, spy_provider, ws_id, msg_ids, keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 1) 拦截 get_workspace_storage_lock，验证进入阶段 3 前数据库已提交 stage == "local_cleanup"
    observed_stages: list[str] = []
    orig_lock = approval_service.get_workspace_storage_lock

    a1 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-local-cleanup-stage-1",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()
    a1_id = uuid.UUID(a1["id"])

    def spy_lock(target_ws_id: uuid.UUID):
        with sf() as check_db:
            snap = check_db.get(Approval, a1_id)
            if snap is not None and isinstance(snap.payload.get("execution"), dict):
                observed_stages.append(str(snap.payload["execution"].get("stage")))
        return orig_lock(target_ws_id)

    monkeypatch.setattr(approval_service, "get_workspace_storage_lock", spy_lock)
    r1 = client.post(f"/approvals/{a1['id']}/approve", headers=headers)
    assert r1.status_code == 200
    assert observed_stages == ["local_cleanup"]
    assert r1.json()["payload"]["execution"]["stage"] == "completed"
    monkeypatch.setattr(approval_service, "get_workspace_storage_lock", orig_lock)

    # 2) 模拟阶段 3 写墓碑时突发数据库异常：本地邮件/磁盘不丢失，审批单标记 failed 并保留远端批次与失败阶段
    a2 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-stage3-db-err-2",
            "message_ids": [str(msg_ids[1])],
            "sync_remote_trash": True,
        },
        headers=headers,
    ).json()
    a2_id = uuid.UUID(a2["id"])

    def boom_tombstone(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("simulated stage 3 db write failure")

    monkeypatch.setattr(approval_service, "_insert_tombstone_idempotent", boom_tombstone)
    r2 = client.post(f"/approvals/{a2['id']}/approve", headers=headers)
    assert r2.status_code == 502
    assert r2.json()["error"]["code"] == "local_cleanup_failed"

    with sf() as db:
        rec2 = db.get(Approval, a2_id)
        assert rec2 is not None
        assert rec2.status == "failed"
        assert rec2.payload["error_code"] == "local_cleanup_failed"
        assert rec2.payload["execution"]["stage"] == "failed"
        assert rec2.payload["execution"]["failed_at_stage"] == "local_cleanup"
        assert len(rec2.payload["execution"]["completed_remote_batches"]) == 1
        assert db.get(MailMessage, msg_ids[1]) is not None
    assert storage.exists(keys["raw2"])


def test_zombie_delete_worker_aborts_stage2_and_stage3_when_reconciled(
    delete_approval_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证慢速删信任务被恢复并人工结案后，僵尸工作线程立即中止远端后续批次且绝不物理删除本地邮件。"""
    import app.approvals.service as approval_service
    from app.approvals.service import recover_stalled_approvals

    client, sf, storage, spy_provider, ws_id, msg_ids, keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    with sf() as db:
        m1 = db.get(MailMessage, msg_ids[0])
        assert m1 is not None
        acc_id = m1.account_id
        archive_folder = MailFolder(
            workspace_id=ws_id,
            account_id=acc_id,
            remote_id="Archive",
            name="归档",
            is_sync_enabled=True,
        )
        db.add(archive_folder)
        db.flush()
        raw3_key = f"{ws_id}/raw/{acc_id}/m3-zombie.eml.zst"
        storage.put_bytes(raw3_key, b"raw-email-3-zombie", compress=True)
        m3 = MailMessage(
            workspace_id=ws_id,
            account_id=acc_id,
            folder_id=archive_folder.id,
            remote_key="Archive:200:39",
            internet_message_id="<m3-zombie@qq.com>",
            subject="归档邮件防僵尸误删",
            sender="sender3@example.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="正文 3",
            raw_mime_storage_key=raw3_key,
            received_at=datetime(2026, 11, 26, 10, 0, tzinfo=UTC),
            deleted_at=utc_now(),
            deleted_reason="user_trash",
            content_hash="9" * 64,
        )
        db.add(m3)
        db.commit()
        m3_id = m3.id

    def get_status_per_folder(remote_folder: str) -> FolderStatus:
        if remote_folder == "Archive":
            return FolderStatus(uid_validity=200, uid_next=50)
        return FolderStatus(uid_validity=100, uid_next=20)

    approval = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-zombie-guard-1",
            "message_ids": [str(msg_ids[0]), str(m3_id)],
            "sync_remote_trash": True,
        },
        headers=headers,
    ).json()
    app_id = uuid.UUID(approval["id"])

    def slow_move_first_then_reconciled(remote_folder: str, uids: list[int]) -> int:
        spy_provider.moved_calls.append((remote_folder, list(uids)))
        # 模拟第一批远端耗时超过阈值，期间审批单被恢复为 needs_reconciliation 并由人工结案为 failed
        recover_stalled_approvals(sf, stale_after_seconds=0, workspace_id=ws_id)
        r_rec = client.post(
            f"/approvals/{app_id}/reconcile",
            headers=headers,
            json={"resolution": "mark_failed", "note": "远端超时人工中止结案"},
        )
        assert r_rec.status_code == 200
        return len(uids)

    spy_provider.get_folder_status = get_status_per_folder  # type: ignore[method-assign]
    spy_provider.move_to_trash = slow_move_first_then_reconciled  # type: ignore[method-assign]

    resp = client.post(f"/approvals/{app_id}/approve", headers=headers)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "approval_state_changed"
    # 第二批文件夹 Archive 绝不被调用，本地两封邮件及磁盘原文全部完好保留，人工结案状态不被覆盖
    assert spy_provider.moved_calls == [("INBOX", [11])]

    with sf() as db:
        rec = db.get(Approval, app_id)
        assert rec is not None
        assert rec.status == "failed"
        assert rec.payload["reconcile_resolution"] == "mark_failed"
        assert rec.payload["reconcile_note"] == "远端超时人工中止结案"
        assert db.get(MailMessage, msg_ids[0]) is not None
        assert db.get(MailMessage, m3_id) is not None
    assert storage.exists(keys["raw1"])
    assert storage.exists(raw3_key)

    # 2) 验证进入阶段 3 本地事务前夕才被恢复并结案时，阶段 3 同样拒绝写墓碑或删除本地邮件/磁盘
    approval_s3 = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-zombie-stage3-guard-2",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()
    app_s3_id = uuid.UUID(approval_s3["id"])
    orig_lock = approval_service.get_workspace_storage_lock

    def reconcile_right_before_stage3(target_ws_id: uuid.UUID):
        recover_stalled_approvals(sf, stale_after_seconds=0, workspace_id=ws_id)
        r_s3_rec = client.post(
            f"/approvals/{app_s3_id}/reconcile",
            headers=headers,
            json={"resolution": "mark_failed", "note": "进入阶段 3 前人工中止结案"},
        )
        assert r_s3_rec.status_code == 200
        return orig_lock(target_ws_id)

    monkeypatch.setattr(
        approval_service, "get_workspace_storage_lock", reconcile_right_before_stage3
    )
    resp_s3 = client.post(f"/approvals/{app_s3_id}/approve", headers=headers)
    assert resp_s3.status_code == 409
    assert resp_s3.json()["error"]["code"] == "approval_state_changed"

    with sf() as db:
        rec_s3 = db.get(Approval, app_s3_id)
        assert rec_s3 is not None
        assert rec_s3.status == "failed"
        assert rec_s3.payload["reconcile_note"] == "进入阶段 3 前人工中止结案"
        assert db.get(MailMessage, msg_ids[0]) is not None
        assert (
            db.scalar(
                select(MailDeletionTombstone).where(
                    MailDeletionTombstone.remote_key == "INBOX:100:11"
                )
            )
            is None
        )
    assert storage.exists(keys["raw1"])


class _FlakyDeleteStorage(LocalDiskStorage):
    """测试用存储包装器：可对指定 storage_key 在 delete 时注入 OSError。"""

    def __init__(self, inner: LocalDiskStorage, fail_keys: set[str]) -> None:
        self._inner = inner
        self.fail_keys = set(fail_keys)

    def put_bytes(self, key: str, data: bytes, compress: bool = True):
        return self._inner.put_bytes(key, data, compress=compress)

    def get_bytes(self, key: str, decompress: bool = True) -> bytes:
        return self._inner.get_bytes(key, decompress=decompress)

    def delete(self, key: str) -> None:
        if key in self.fail_keys:
            raise OSError(f"simulated disk lock on {key}")
        self._inner.delete(key)

    def exists(self, key: str) -> bool:
        return self._inner.exists(key)

    def verify_checksum(
        self, key: str, expected_sha256: str, decompress: bool = True
    ) -> bool:
        return self._inner.verify_checksum(key, expected_sha256, decompress=decompress)


def test_delete_approval_reports_actual_purged_and_queues_failed_disk_deletes(
    delete_approval_env,
) -> None:
    """验证删盘部分失败时回执如实区分已清理与待重试数，并持久化队列且故障恢复后重试成功。"""
    from app.approvals.service import retry_pending_storage_cleanups
    from app.models.mail import StorageCleanupTask

    client, sf, storage, _spy, ws_id, msg_ids, keys = delete_approval_env
    flaky_storage = _FlakyDeleteStorage(storage, fail_keys={keys["unique_att"]})
    app.dependency_overrides[get_storage] = lambda: flaky_storage
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 删除 m1：raw1 成功删盘，unique_att 抛 OSError 入队，shared_att 仍被 m2 引用不入删盘列表
    created = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-disk-partial-fail-1",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()
    res = client.post(f"/approvals/{created['id']}/approve", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "executed"
    assert body["payload"]["deleted_count"] == 1
    assert body["payload"]["purged_files_count"] == 1
    assert body["payload"]["pending_purge_files_count"] == 1
    assert body["payload"]["execution"]["stage"] == "completed"

    assert not storage.exists(keys["raw1"])
    assert storage.exists(keys["unique_att"])
    assert storage.exists(keys["shared_att"])

    approval_uuid = uuid.UUID(created["id"])
    with sf() as db:
        tasks = list(
            db.scalars(
                select(StorageCleanupTask).where(
                    StorageCleanupTask.workspace_id == ws_id
                )
            )
        )
        assert len(tasks) == 2
        tasks_by_key = {t.storage_key: t for t in tasks}
        assert set(tasks_by_key.keys()) == {keys["raw1"], keys["unique_att"]}

        raw_task = tasks_by_key[keys["raw1"]]
        assert raw_task.approval_id == approval_uuid
        assert raw_task.status == "completed"
        assert raw_task.attempts == 1
        assert raw_task.last_error is None

        att_task = tasks_by_key[keys["unique_att"]]
        assert att_task.approval_id == approval_uuid
        assert att_task.status == "pending"
        assert att_task.attempts == 1
        assert att_task.last_error == "OSError"

    # 故障尚未恢复时重试：仍保持 pending 且递增 attempts
    still_fail = retry_pending_storage_cleanups(
        sf, storage=flaky_storage, workspace_id=ws_id
    )
    assert still_fail == {"completed": 0, "skipped_referenced": 0, "failed": 1}
    assert storage.exists(keys["unique_att"])
    with sf() as db:
        t = db.scalar(
            select(StorageCleanupTask).where(
                StorageCleanupTask.storage_key == keys["unique_att"]
            )
        )
        assert t is not None
        assert t.status == "pending"
        assert t.attempts == 2
        assert t.last_error == "OSError"

    # 故障解除后重试：成功删盘、任务标记 completed、审批回执计数同步更新
    flaky_storage.fail_keys.clear()
    recovered = retry_pending_storage_cleanups(
        sf, storage=flaky_storage, workspace_id=ws_id
    )
    assert recovered == {"completed": 1, "skipped_referenced": 0, "failed": 0}
    assert not storage.exists(keys["unique_att"])

    with sf() as db:
        t = db.scalar(
            select(StorageCleanupTask).where(
                StorageCleanupTask.storage_key == keys["unique_att"]
            )
        )
        assert t is not None
        assert t.status == "completed"
        assert t.attempts == 3
        assert t.last_error is None
        rec = db.get(Approval, approval_uuid)
        assert rec is not None
        assert rec.payload["purged_files_count"] == 2
        assert rec.payload["pending_purge_files_count"] == 0
        assert rec.payload["execution"]["stage"] == "completed"


def test_retry_cleanup_skips_key_re_referenced_by_new_message(
    delete_approval_env,
) -> None:
    """验证待清理共享附件键在重试前若被新邮件再次引用，重试标记 skipped_referenced 且绝不删盘。"""
    from app.approvals.service import retry_pending_storage_cleanups
    from app.models.mail import StorageCleanupTask

    client, sf, storage, _spy, ws_id, msg_ids, keys = delete_approval_env
    flaky_storage = _FlakyDeleteStorage(storage, fail_keys={keys["shared_att"]})
    app.dependency_overrides[get_storage] = lambda: flaky_storage
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 同时删除 m1 和 m2：raw1/raw2/unique_att 成功删盘，shared_att 归零引用但删盘抛 OSError 入队
    created = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-shared-re-ref-1",
            "message_ids": [str(msg_ids[0]), str(msg_ids[1])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()
    res = client.post(f"/approvals/{created['id']}/approve", headers=headers)
    assert res.status_code == 200
    body = res.json()
    assert body["payload"]["deleted_count"] == 2
    assert body["payload"]["purged_files_count"] == 3
    assert body["payload"]["pending_purge_files_count"] == 1
    assert storage.exists(keys["shared_att"])

    # 在重试执行前，一封新同步的邮件再次引用相同的 shared_att storage_key
    with sf() as db:
        acc = db.scalar(select(EmailAccount).where(EmailAccount.workspace_id == ws_id))
        folder = db.scalar(select(MailFolder).where(MailFolder.workspace_id == ws_id))
        assert acc is not None and folder is not None
        m3 = MailMessage(
            workspace_id=ws_id,
            account_id=acc.id,
            folder_id=folder.id,
            remote_key="INBOX:100:99",
            internet_message_id="<m3-re-ref@qq.com>",
            subject="新到达含相同附件邮件",
            sender="new@example.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="新正文",
            raw_mime_storage_key=f"{ws_id}/raw/{acc.id}/m3.eml.zst",
            received_at=datetime(2026, 11, 27, 9, 0, tzinfo=UTC),
            content_hash="9" * 64,
        )
        db.add(m3)
        db.flush()
        shared_bytes = b"shared-pdf-content"
        db.add(
            Attachment(
                workspace_id=ws_id,
                message_id=m3.id,
                filename="shared-again.pdf",
                content_type="application/pdf",
                size_bytes=len(shared_bytes),
                checksum_sha256=hashlib.sha256(shared_bytes).hexdigest(),
                storage_key=keys["shared_att"],
            )
        )
        db.commit()

    # 解除磁盘故障后重试：因仍被新邮件附件引用，必须跳过删盘并标 skipped_referenced
    flaky_storage.fail_keys.clear()
    summary = retry_pending_storage_cleanups(
        sf, storage=flaky_storage, workspace_id=ws_id
    )
    assert summary == {"completed": 0, "skipped_referenced": 1, "failed": 0}
    assert storage.exists(keys["shared_att"])
    assert storage.get_bytes(keys["shared_att"]) == b"shared-pdf-content"

    with sf() as db:
        task = db.scalar(
            select(StorageCleanupTask).where(
                StorageCleanupTask.storage_key == keys["shared_att"]
            )
        )
        assert task is not None
        assert task.status == "skipped_referenced"
        assert task.attempts == 2
        rec = db.get(Approval, uuid.UUID(created["id"]))
        assert rec is not None
        assert rec.payload["purged_files_count"] == 3
        assert rec.payload["pending_purge_files_count"] == 0


def test_scheduler_poll_triggers_pending_storage_cleanup_retry(
    delete_approval_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证定时同步调度轮询时会自动触发待清理磁盘队列重试。"""
    import app.sync.scheduler as scheduler_mod
    from app.models.mail import StorageCleanupTask

    _client, sf, storage, _spy, ws_id, _msg_ids, keys = delete_approval_env
    orphan_key = f"{ws_id}/attachments/orphan-retry-file.zst"
    storage.put_bytes(orphan_key, b"orphan-data", compress=True)
    assert storage.exists(orphan_key)

    with sf() as db:
        # 将账号设为 disconnected，仅验证 poll_connected_accounts 也会执行待清理重试
        acc = db.scalar(select(EmailAccount).where(EmailAccount.workspace_id == ws_id))
        assert acc is not None
        acc.connection_status = "disconnected"
        db.add(
            StorageCleanupTask(
                workspace_id=ws_id,
                approval_id=None,
                storage_key=orphan_key,
                status="pending",
                attempts=1,
                last_error="OSError",
            )
        )
        db.commit()

    monkeypatch.setattr(scheduler_mod, "get_session_factory", lambda: sf)
    monkeypatch.setattr(scheduler_mod, "get_storage", lambda: storage)

    manager = scheduler_mod.SyncSchedulerManager()
    manager.poll_connected_accounts()

    assert not storage.exists(orphan_key)
    with sf() as db:
        task = db.scalar(
            select(StorageCleanupTask).where(
                StorageCleanupTask.storage_key == orphan_key
            )
        )
        assert task is not None
        assert task.status == "completed"
        assert task.attempts == 2
        assert task.last_error is None


def test_delete_approval_outbox_preinserted_on_stage3_and_self_heals_on_receipt_failure(
    delete_approval_env,
) -> None:
    """验证阶段 3 提交即原子预写 StorageCleanupTask Outbox，且 receipt_db 崩溃/失败后可自愈对账。"""
    from app.approvals.service import retry_pending_storage_cleanups
    from app.models.mail import StorageCleanupTask

    client, sf, storage, _spy, ws_id, msg_ids, keys = delete_approval_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    created = client.post(
        "/approvals/delete-mail",
        json={
            "idempotency_key": "del-outbox-atomic-self-heal-1",
            "message_ids": [str(msg_ids[0])],
            "sync_remote_trash": False,
        },
        headers=headers,
    ).json()
    approval_uuid = uuid.UUID(created["id"])

    observed_pre_delete: list[dict[str, Any]] = []
    fail_next_receipt_session = {"enabled": False}

    class _ObservingFlakyStorage(_FlakyDeleteStorage):
        def delete(self, key: str) -> None:
            if not observed_pre_delete:
                with sf() as check_db:
                    pre_tasks = list(
                        check_db.scalars(
                            select(StorageCleanupTask).where(
                                StorageCleanupTask.workspace_id == ws_id,
                                StorageCleanupTask.approval_id == approval_uuid,
                            )
                        )
                    )
                    rec_mid = check_db.get(Approval, approval_uuid)
                    assert rec_mid is not None
                    observed_pre_delete.append(
                        {
                            "approval_status": rec_mid.status,
                            "purged": rec_mid.payload["purged_files_count"],
                            "pending": rec_mid.payload["pending_purge_files_count"],
                            "tasks": {
                                t.storage_key: (t.status, t.attempts, t.last_error)
                                for t in pre_tasks
                            },
                        }
                    )
                # 触发即将执行的 receipt_db 短事务异常，模拟阶段 3 提交后、回执落库前进程故障
                fail_next_receipt_session["enabled"] = True
            super().delete(key)

    observing_storage = _ObservingFlakyStorage(
        storage, fail_keys={keys["unique_att"]}
    )

    def flaky_session_factory() -> Session:
        if fail_next_receipt_session["enabled"]:
            fail_next_receipt_session["enabled"] = False
            raise RuntimeError("simulated crash before receipt_db commit")
        return sf()

    app.dependency_overrides[get_storage] = lambda: observing_storage
    app.dependency_overrides[get_approvals_session_factory] = (
        lambda: flaky_session_factory
    )

    res = client.post(f"/approvals/{created['id']}/approve", headers=headers)
    assert res.status_code == 200
    body = res.json()

    # 1) 验证在首次删盘与 receipt_db 之前，阶段 3 事务提交后 Outbox 行已原子落库
    assert len(observed_pre_delete) == 1
    snap = observed_pre_delete[0]
    assert snap["approval_status"] == "executed"
    assert snap["purged"] == 0
    assert snap["pending"] == 2
    assert snap["tasks"] == {
        keys["raw1"]: ("pending", 0, None),
        keys["unique_att"]: ("pending", 0, None),
    }

    # 2) 因 receipt_db 异常中断，审批回执仍停留在 pending=2，且两条 Outbox 仍保持 pending 等待自愈
    assert body["status"] == "executed"
    assert body["payload"]["purged_files_count"] == 0
    assert body["payload"]["pending_purge_files_count"] == 2
    assert not storage.exists(keys["raw1"])
    assert storage.exists(keys["unique_att"])
    assert storage.exists(keys["shared_att"])

    with sf() as db:
        pending_rows = list(
            db.scalars(
                select(StorageCleanupTask).where(
                    StorageCleanupTask.workspace_id == ws_id,
                    StorageCleanupTask.approval_id == approval_uuid,
                )
            )
        )
        assert {r.storage_key: (r.status, r.attempts) for r in pending_rows} == {
            keys["raw1"]: ("pending", 0),
            keys["unique_att"]: ("pending", 0),
        }

    # 3) 故障恢复后由后台重试队列自愈：补删残余文件并把审批计数对账为 purged=2 / pending=0
    observing_storage.fail_keys.clear()
    summary = retry_pending_storage_cleanups(
        sf, storage=observing_storage, workspace_id=ws_id
    )
    assert summary == {"completed": 2, "skipped_referenced": 0, "failed": 0}
    assert not storage.exists(keys["raw1"])
    assert not storage.exists(keys["unique_att"])
    assert storage.exists(keys["shared_att"])

    with sf() as db:
        reconciled_rows = list(
            db.scalars(
                select(StorageCleanupTask).where(
                    StorageCleanupTask.workspace_id == ws_id,
                    StorageCleanupTask.approval_id == approval_uuid,
                )
            )
        )
        assert {
            r.storage_key: (r.status, r.attempts, r.last_error)
            for r in reconciled_rows
        } == {
            keys["raw1"]: ("completed", 1, None),
            keys["unique_att"]: ("completed", 1, None),
        }
        rec_final = db.get(Approval, approval_uuid)
        assert rec_final is not None
        assert rec_final.payload["purged_files_count"] == 2
        assert rec_final.payload["pending_purge_files_count"] == 0
        assert rec_final.payload["execution"]["stage"] == "completed"




