from collections.abc import Generator
from datetime import UTC, date, datetime
from email.header import Header
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.accounts.dependencies import get_provider_builder
from app.cli import init_owner
from app.core.database import Base, get_db
from app.core.exceptions import ExternalServiceError
from app.core.security import encrypt_secret
from app.main import app
from app.models.identity import AccountCredential, EmailAccount, Workspace
from app.models.mail import MailFolder, MailMessage
from app.models.sync import SyncState
from app.providers.base import (
    FetchedRawMessage,
    FolderInfo,
    FolderStatus,
    MailProvider,
)
from app.providers.imap_qq import QQImapProvider
from app.storage.dependencies import get_storage
from app.storage.local_disk import LocalDiskStorage
from app.sync.dependencies import get_sync_batch_size, get_sync_session_factory
from app.sync.service import create_sync_run, execute_sync_run


def _make_raw_eml(uid: int, *, with_attachment: bool = False) -> bytes:
    msg = MIMEMultipart()
    msg["Message-ID"] = f"<uid-{uid}@qq.com>"
    msg["Subject"] = Header(f"测试邮件主题 #{uid}", "utf-8").encode()
    msg["From"] = f"sender{uid}@qq.com"
    msg["To"] = "myqq@qq.com"
    msg["Date"] = f"Wed, 25 Nov 2026 10:{uid % 60:02d}:00 +0800"
    msg.attach(MIMEText(f"这是第 {uid} 封邮件的纯文本正文内容。", "plain", "utf-8"))

    if with_attachment:
        att_data = f"附件二进制内容-{uid}".encode("utf-8")
        part = MIMEApplication(att_data)
        encoded_name = Header(f"项目说明_{uid}.txt", "utf-8").encode()
        part.add_header(
            "Content-Disposition", f'attachment; filename="{encoded_name}"'
        )
        msg.attach(part)
    return msg.as_bytes()


class FakeSyncImapServer:
    """可控的内存 IMAP 状态服务器，用于验证倒序分批、中断续传与增量同步。"""

    def __init__(self) -> None:
        self.uid_validity = 9001
        self.messages: dict[int, bytes] = {
            uid: _make_raw_eml(uid, with_attachment=(uid == 5))
            for uid in [1, 2, 3, 4, 5]
        }
        self.fetched_batches: list[list[int]] = []
        self.fail_on_fetch_call: int | None = None
        self._fetch_calls = 0

    @property
    def uid_next(self) -> int:
        return (max(self.messages.keys()) + 1) if self.messages else 1


class ControllableProvider(MailProvider):
    def __init__(self, server: FakeSyncImapServer) -> None:
        self.server = server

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
            uid_validity=self.server.uid_validity,
            uid_next=self.server.uid_next,
        )

    def search_uids_since(self, remote_folder: str, since_date: date) -> list[int]:
        return sorted(self.server.messages.keys())

    def search_uids_after(self, remote_folder: str, min_uid: int) -> list[int]:
        return sorted(u for u in self.server.messages.keys() if u >= min_uid)

    def fetch_messages_peek(
        self, remote_folder: str, uids: list[int]
    ) -> list[FetchedRawMessage]:
        self.server._fetch_calls += 1
        if self.server.fail_on_fetch_call == self.server._fetch_calls:
            raise ExternalServiceError("模拟网络中断", code="imap_fetch_failed")
        self.server.fetched_batches.append(list(uids))
        now = datetime(2026, 11, 25, 2, 0, tzinfo=UTC)
        return [
            FetchedRawMessage(
                uid=u,
                raw_bytes=self.server.messages[u],
                flags=("\\Seen",) if u == 5 else (),
                internal_date=now,
            )
            for u in uids
            if u in self.server.messages
        ]


def test_batch_sync_resume_incremental_and_mail_endpoints(tmp_path: Path) -> None:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )

    imap_server = FakeSyncImapServer()
    storage = LocalDiskStorage(tmp_path / "storage")

    def override_get_db() -> Generator[Session, None, None]:
        with TestingSessionLocal() as s:
            yield s

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_sync_session_factory] = lambda: TestingSessionLocal
    app.dependency_overrides[get_sync_batch_size] = lambda: 2  # 每批 2 封以便测试分批与续传
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_provider_builder] = (
        lambda: lambda _p, _e, _c: ControllableProvider(imap_server)
    )

    try:
        with TestingSessionLocal() as seed_db:
            init_owner(seed_db, "u1@example.com", "Pass123456!", workspace_name="WS1")
            init_owner(seed_db, "u2@example.com", "Pass123456!", workspace_name="WS2")

        with TestClient(app) as client:
            t1 = client.post(
                "/auth/token", data={"username": "u1@example.com", "password": "Pass123456!"}
            ).json()["access_token"]
            t2 = client.post(
                "/auth/token", data={"username": "u2@example.com", "password": "Pass123456!"}
            ).json()["access_token"]
            h1 = {"Authorization": f"Bearer {t1}"}
            h2 = {"Authorization": f"Bearer {t2}"}

            acc_resp = client.post(
                "/accounts/imap",
                headers=h1,
                json={"email_address": "myqq@qq.com", "auth_code": "abcdefghijkl1234"},
            )
            assert acc_resp.status_code == 201
            account_id = acc_resp.json()["id"]

            # 1. 模拟第 2 批拉取时中断：UID [5, 4] 成功落库，拉取 [3, 2] 时报错
            imap_server.fail_on_fetch_call = 2
            run1_resp = client.post(
                f"/sync/accounts/{account_id}/trigger?background=false",
                headers=h1,
            )
            assert run1_resp.status_code == 200
            run1 = run1_resp.json()
            assert run1["status"] == "failed"
            assert imap_server.fetched_batches == [[5, 4]]

            # 验证前 2 封（UID 5, 4）已经落库可见
            list_partial = client.get("/mail/messages", headers=h1)
            assert list_partial.status_code == 200
            assert list_partial.json()["total"] == 2

            # 2. 恢复网络后再次触发同步：应从断点 [3, 2] -> [1] 续传，不重复拉取 [5, 4]
            imap_server.fail_on_fetch_call = None
            imap_server._fetch_calls = 0
            imap_server.fetched_batches.clear()

            run2_resp = client.post(
                f"/sync/accounts/{account_id}/trigger?background=false",
                headers=h1,
            )
            assert run2_resp.status_code == 200
            run2 = run2_resp.json()
            assert run2["status"] == "completed"
            assert imap_server.fetched_batches == [[3, 2], [1]]

            list_all = client.get("/mail/messages", headers=h1).json()
            assert list_all["total"] == 5

            # 3. 增量同步（UIDNEXT）：服务器新到 UID 6，触发同步仅拉取 [6]
            imap_server.fetched_batches.clear()
            imap_server.messages[6] = _make_raw_eml(6)
            run3_resp = client.post(
                f"/sync/accounts/{account_id}/trigger?background=false",
                headers=h1,
            )
            assert run3_resp.status_code == 200
            assert run3_resp.json()["status"] == "completed"
            assert imap_server.fetched_batches == [[6]]
            assert client.get("/mail/messages", headers=h1).json()["total"] == 6

            # 4. 搜索、详情、标记已读/星标与中文附件下载验证
            search_resp = client.get("/mail/messages?q=%235", headers=h1)
            assert search_resp.status_code == 200
            items = search_resp.json()["items"]
            assert len(items) == 1
            msg5_id = items[0]["id"]
            assert items[0]["attachment_count"] == 1
            assert items[0]["is_read"] is True

            detail_resp = client.get(f"/mail/messages/{msg5_id}", headers=h1)
            assert detail_resp.status_code == 200
            detail = detail_resp.json()
            assert "这是第 5 封邮件的纯文本正文内容。" in detail["body_text"]
            assert len(detail["attachments"]) == 1
            att = detail["attachments"][0]
            assert att["filename"] == "项目说明_5.txt"

            patch_resp = client.patch(
                f"/mail/messages/{msg5_id}",
                headers=h1,
                json={"is_starred": True, "is_read": False},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["is_starred"] is True
            assert patch_resp.json()["is_read"] is False

            dl_resp = client.get(
                f"/mail/messages/{msg5_id}/attachments/{att['id']}/download",
                headers=h1,
            )
            assert dl_resp.status_code == 200
            expected_bytes = "附件二进制内容-5".encode("utf-8")
            assert dl_resp.content == expected_bytes
            assert (
                hashlib.sha256(dl_resp.content).hexdigest() == att["checksum_sha256"]
            )

            # 5. 跨工作区越权访问详情与下载附件必须拒绝（404）
            assert client.get(f"/mail/messages/{msg5_id}", headers=h2).status_code == 404
            assert (
                client.get(
                    f"/mail/messages/{msg5_id}/attachments/{att['id']}/download",
                    headers=h2,
                ).status_code
                == 404
            )

            # 6. 对账模式（reconcile）
            imap_server.fetched_batches.clear()
            run_reconcile = client.post(
                f"/sync/accounts/{account_id}/trigger?mode=reconcile&background=false",
                headers=h1,
            )
            assert run_reconcile.status_code == 200
            assert run_reconcile.json()["status"] == "completed"
            assert imap_server.fetched_batches == []  # 全部已存在时不重复拉取

            # 7. 搜索通配符转义：查询字面量 "%" 不应误匹配全部不含百分号的邮件
            pct_resp = client.get("/mail/messages?q=%25", headers=h1)
            assert pct_resp.status_code == 200
            assert pct_resp.json()["total"] == 0

            # 8. 增量跨批次中断续传应保留 incremental 模式而非被覆盖为 initial
            for u in (7, 8, 9):
                imap_server.messages[u] = _make_raw_eml(u)
            imap_server._fetch_calls = 0
            imap_server.fail_on_fetch_call = 2
            inc_fail = client.post(
                f"/sync/accounts/{account_id}/trigger?background=false",
                headers=h1,
            ).json()
            assert inc_fail["status"] == "failed"
            assert inc_fail["mode"] == "incremental"

            imap_server.fail_on_fetch_call = None
            imap_server._fetch_calls = 0
            inc_resume = client.post(
                f"/sync/accounts/{account_id}/trigger?background=false",
                headers=h1,
            ).json()
            assert inc_resume["status"] == "completed"
            assert inc_resume["mode"] == "incremental"
            assert client.get("/mail/messages", headers=h1).json()["total"] == 9
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)


class _TransientImapClient:
    """支持按 UID 模拟缺 BODY[] 不完整响应与永久缺失响应的轻量 IMAP 客户端测试桩。"""

    def __init__(
        self,
        *,
        uid_validity: int,
        uid_next: int,
        advertised_uids: list[int],
        full_messages: dict[int, bytes],
        incomplete_uids: set[int] | None = None,
    ) -> None:
        self.uid_validity = uid_validity
        self.uid_next = uid_next
        self.advertised_uids = list(advertised_uids)
        self.full_messages = dict(full_messages)
        self.incomplete_uids = set(incomplete_uids or ())

    def login(self, username: str, password: str) -> bytes:
        return b"OK"

    def logout(self) -> bytes:
        return b"BYE"

    def list_folders(self):
        return [((b"\\HasNoChildren",), b"/", "INBOX")]

    def folder_status(self, folder: str, what=None):
        return {b"UIDVALIDITY": self.uid_validity, b"UIDNEXT": self.uid_next}

    def select_folder(self, folder: str, readonly: bool = False):
        return {b"UIDVALIDITY": self.uid_validity, b"UIDNEXT": self.uid_next}

    def search(self, criteria="ALL", charset=None):
        return sorted(self.advertised_uids)

    def fetch(self, messages, data):
        now = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
        resp = {}
        for uid in messages:
            uid_int = int(uid)
            if uid_int in self.incomplete_uids:
                resp[uid_int] = {b"FLAGS": (b"\\Seen",), b"INTERNALDATE": now}
            elif uid_int in self.full_messages:
                resp[uid_int] = {
                    b"BODY[]": self.full_messages[uid_int],
                    b"FLAGS": (),
                    b"INTERNALDATE": now,
                }
        return resp


def test_sync_retains_incomplete_uid_and_recovers_on_next_run_without_duplication(
    tmp_path: Path,
) -> None:
    """首轮拉取返回缺正文的不完整响应时保留 remaining_uids 且不越过该 UID 推进 uid_next，次轮恢复且无重复。"""
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    storage = LocalDiskStorage(tmp_path / "storage")

    fake_client = _TransientImapClient(
        uid_validity=9500,
        uid_next=102,
        advertised_uids=[101],
        full_messages={
            101: _make_raw_eml(101),
            102: _make_raw_eml(102),
            103: _make_raw_eml(103),
        },
    )

    def build_provider(provider: str, email_address: str, auth_code: str) -> MailProvider:
        return QQImapProvider(
            email_address=email_address,
            auth_code=auth_code,
            client_factory=lambda **_kw: fake_client,
        )

    try:
        with SF() as db:
            init_owner(db, "owner@example.com", "Pass123456!")
            ws = db.scalar(select(Workspace))
            assert ws is not None
            acc = EmailAccount(
                workspace_id=ws.id,
                provider="imap_qq",
                email_address="myqq@qq.com",
                auth_type="app_password",
                connection_status="connected",
                ai_enabled=False,
            )
            db.add(acc)
            db.flush()
            ciphertext, key_ver = encrypt_secret("abcdefghijkl1234")
            db.add(
                AccountCredential(
                    account_id=acc.id,
                    ciphertext=ciphertext,
                    key_version=key_ver,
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
            db.commit()
            ws_id = ws.id
            acc_id = acc.id
            folder_id = folder.id

        # 0. 先完成基线同步（UID 101），确立初始增量游标 uid_next=102
        with SF() as db:
            run0 = create_sync_run(
                db, workspace_id=ws_id, account_id=acc_id, requested_mode="initial"
            )
            run0_id = run0.id
        execute_sync_run(
            run_id=run0_id,
            requested_mode="initial",
            session_factory=SF,
            provider_builder=build_provider,
            storage=storage,
        )

        # 1. 新到达 UID 102 与 103（远端 UIDNEXT=104），首轮增量拉取时 UID 102 仅返回 FLAGS 缺 BODY[]
        fake_client.advertised_uids = [101, 102, 103]
        fake_client.uid_next = 104
        fake_client.incomplete_uids = {102}

        with SF() as db:
            run1 = create_sync_run(
                db, workspace_id=ws_id, account_id=acc_id, requested_mode="auto"
            )
            run1_id = run1.id
        execute_sync_run(
            run_id=run1_id,
            requested_mode="auto",
            session_factory=SF,
            provider_builder=build_provider,
            storage=storage,
        )

        with SF() as db:
            state_after_1 = db.scalar(
                select(SyncState).where(
                    SyncState.account_id == acc_id,
                    SyncState.folder_id == folder_id,
                )
            )
            assert state_after_1 is not None
            assert 102 in state_after_1.resume_state.get("remaining_uids", [])
            assert state_after_1.uid_next is not None and state_after_1.uid_next <= 102
            saved_keys_1 = sorted(
                db.scalars(
                    select(MailMessage.remote_key).where(MailMessage.account_id == acc_id)
                )
            )
            assert saved_keys_1 == ["INBOX:9500:101", "INBOX:9500:103"]

        # 2. 第二轮同步时服务端恢复完整返回 UID 102：应成功补齐入库、无重复记录，并推进游标清空断点
        fake_client.incomplete_uids.clear()
        with SF() as db:
            run2 = create_sync_run(
                db, workspace_id=ws_id, account_id=acc_id, requested_mode="auto"
            )
            run2_id = run2.id
        execute_sync_run(
            run_id=run2_id,
            requested_mode="auto",
            session_factory=SF,
            provider_builder=build_provider,
            storage=storage,
        )

        with SF() as db:
            state_after_2 = db.scalar(
                select(SyncState).where(
                    SyncState.account_id == acc_id,
                    SyncState.folder_id == folder_id,
                )
            )
            assert state_after_2 is not None
            assert state_after_2.resume_state == {}
            assert state_after_2.uid_next == 104
            all_msgs = list(
                db.scalars(select(MailMessage).where(MailMessage.account_id == acc_id))
            )
            assert len(all_msgs) == 3
            assert sorted(m.remote_key for m in all_msgs) == [
                "INBOX:9500:101",
                "INBOX:9500:102",
                "INBOX:9500:103",
            ]
    finally:
        Base.metadata.drop_all(bind=engine)


def test_sync_drops_permanently_missing_uid_after_retry_cap(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """当某 UID 连续缺失达到重试上限（3 次）时，记录 warning 并跳过该幽灵 UID、正常推进 uid_next。"""
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    storage = LocalDiskStorage(tmp_path / "storage")

    # UID 101 正常存在，UID 102 在 SEARCH 中出现但 FETCH 始终不返回（例如并发物理清除或幽灵索引）
    fake_client = _TransientImapClient(
        uid_validity=9600,
        uid_next=104,
        advertised_uids=[101, 102, 103],
        full_messages={
            101: _make_raw_eml(101),
            103: _make_raw_eml(103),
        },
    )

    def build_provider(provider: str, email_address: str, auth_code: str) -> MailProvider:
        return QQImapProvider(
            email_address=email_address,
            auth_code=auth_code,
            client_factory=lambda **_kw: fake_client,
        )

    try:
        with SF() as db:
            init_owner(db, "owner@example.com", "Pass123456!")
            ws = db.scalar(select(Workspace))
            assert ws is not None
            acc = EmailAccount(
                workspace_id=ws.id,
                provider="imap_qq",
                email_address="myqq@qq.com",
                auth_type="app_password",
                connection_status="connected",
                ai_enabled=False,
            )
            db.add(acc)
            db.flush()
            ciphertext, key_ver = encrypt_secret("abcdefghijkl1234")
            db.add(
                AccountCredential(
                    account_id=acc.id,
                    ciphertext=ciphertext,
                    key_version=key_ver,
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
            db.commit()
            ws_id = ws.id
            acc_id = acc.id
            folder_id = folder.id

        # 前 2 轮：未达重试上限（1, 2 < 3），UID 102 仍保留在 remaining_uids 中且不推进 uid_next
        for expected_attempt in (1, 2):
            with SF() as db:
                run = create_sync_run(
                    db, workspace_id=ws_id, account_id=acc_id, requested_mode="auto"
                )
                run_id = run.id
            execute_sync_run(
                run_id=run_id,
                requested_mode="auto",
                session_factory=SF,
                provider_builder=build_provider,
                storage=storage,
            )
            with SF() as db:
                state = db.scalar(
                    select(SyncState).where(
                        SyncState.account_id == acc_id,
                        SyncState.folder_id == folder_id,
                    )
                )
                assert state is not None
                assert state.resume_state.get("remaining_uids") == [102]
                assert state.resume_state.get("retry_counts", {}).get("102") == expected_attempt
                assert state.uid_next is None or state.uid_next <= 102

        # 第 3 轮：达到上限（3 次），应记录 warning、跳过 UID 102、清空 resume_state 并将 uid_next 推至 104
        caplog.clear()
        with caplog.at_level("WARNING", logger="app.sync"):
            with SF() as db:
                run3 = create_sync_run(
                    db, workspace_id=ws_id, account_id=acc_id, requested_mode="auto"
                )
                run3_id = run3.id
            execute_sync_run(
                run_id=run3_id,
                requested_mode="auto",
                session_factory=SF,
                provider_builder=build_provider,
                storage=storage,
            )

        assert any("102" in rec.message for rec in caplog.records)

        with SF() as db:
            final_state = db.scalar(
                select(SyncState).where(
                    SyncState.account_id == acc_id,
                    SyncState.folder_id == folder_id,
                )
            )
            assert final_state is not None
            assert final_state.resume_state == {}
            assert final_state.uid_next == 104
            saved_keys = sorted(
                db.scalars(
                    select(MailMessage.remote_key).where(MailMessage.account_id == acc_id)
                )
            )
            assert saved_keys == ["INBOX:9600:101", "INBOX:9600:103"]
    finally:
        Base.metadata.drop_all(bind=engine)


def test_sync_fetches_new_arrivals_and_reconciles_while_incomplete_uid_retained(
    tmp_path: Path,
) -> None:
    """当存在不完整响应 UID 滞留于 resume_state 时，后续新到达增量邮件与显式 reconcile 邮件均不得被队头阻塞，且 uid_next 不越过滞留 UID。"""
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    storage = LocalDiskStorage(tmp_path / "storage")

    fake_client = _TransientImapClient(
        uid_validity=9700,
        uid_next=102,
        advertised_uids=[101],
        full_messages={
            100: _make_raw_eml(100),
            101: _make_raw_eml(101),
            102: _make_raw_eml(102),
            103: _make_raw_eml(103),
            105: _make_raw_eml(105),
        },
    )

    def build_provider(provider: str, email_address: str, auth_code: str) -> MailProvider:
        return QQImapProvider(
            email_address=email_address,
            auth_code=auth_code,
            client_factory=lambda **_kw: fake_client,
        )

    try:
        with SF() as db:
            init_owner(db, "owner@example.com", "Pass123456!")
            ws = db.scalar(select(Workspace))
            assert ws is not None
            acc = EmailAccount(
                workspace_id=ws.id,
                provider="imap_qq",
                email_address="myqq@qq.com",
                auth_type="app_password",
                connection_status="connected",
                ai_enabled=False,
            )
            db.add(acc)
            db.flush()
            ciphertext, key_ver = encrypt_secret("abcdefghijkl1234")
            db.add(
                AccountCredential(
                    account_id=acc.id,
                    ciphertext=ciphertext,
                    key_version=key_ver,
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
            db.commit()
            ws_id = ws.id
            acc_id = acc.id
            folder_id = folder.id

        # 0. 基线同步导入 UID 101，确立初始 uid_next=102
        with SF() as db:
            run0 = create_sync_run(
                db, workspace_id=ws_id, account_id=acc_id, requested_mode="initial"
            )
            run0_id = run0.id
        execute_sync_run(
            run_id=run0_id,
            requested_mode="initial",
            session_factory=SF,
            provider_builder=build_provider,
            storage=storage,
        )

        # 1. 增量到达 UID 102（不完整响应）、103（完整）以及缺失的 104（UIDNEXT=105）
        fake_client.advertised_uids = [101, 102, 103, 104]
        fake_client.uid_next = 105
        fake_client.incomplete_uids = {102}
        with SF() as db:
            run1 = create_sync_run(
                db, workspace_id=ws_id, account_id=acc_id, requested_mode="auto"
            )
            run1_id = run1.id
        execute_sync_run(
            run_id=run1_id,
            requested_mode="auto",
            session_factory=SF,
            provider_builder=build_provider,
            storage=storage,
        )

        with SF() as db:
            state1 = db.scalar(
                select(SyncState).where(
                    SyncState.account_id == acc_id,
                    SyncState.folder_id == folder_id,
                )
            )
            assert state1 is not None
            assert set(state1.resume_state.get("remaining_uids", [])) == {102, 104}
            assert state1.resume_state.get("retry_counts") == {"104": 1}
            assert state1.uid_next == 102

        # 2. UID 102 持续不完整期间，新邮件 UID 105 到达（UIDNEXT=106）：
        #    下一轮 auto 同步必须立即拉取并保存 UID 105，不得被滞留的 102 饿死，且 uid_next 仍不得越过 102
        fake_client.advertised_uids = [101, 102, 103, 104, 105]
        fake_client.uid_next = 106
        with SF() as db:
            run2 = create_sync_run(
                db, workspace_id=ws_id, account_id=acc_id, requested_mode="auto"
            )
            run2_id = run2.id
        execute_sync_run(
            run_id=run2_id,
            requested_mode="auto",
            session_factory=SF,
            provider_builder=build_provider,
            storage=storage,
        )

        with SF() as db:
            state2 = db.scalar(
                select(SyncState).where(
                    SyncState.account_id == acc_id,
                    SyncState.folder_id == folder_id,
                )
            )
            assert state2 is not None
            saved_after_2 = sorted(
                db.scalars(
                    select(MailMessage.remote_key).where(MailMessage.account_id == acc_id)
                )
            )
            assert saved_after_2 == [
                "INBOX:9700:101",
                "INBOX:9700:103",
                "INBOX:9700:105",
            ]
            assert set(state2.resume_state.get("remaining_uids", [])) == {102, 104}
            assert state2.resume_state.get("target_uid_next") == 106
            assert state2.resume_state.get("retry_counts") == {"104": 2}
            assert state2.uid_next is not None and state2.uid_next <= 102

        # 3. UID 102 仍滞留期间，显式触发 reconcile：历史补漏邮件 UID 100 应正常合并入库，且 UID 104 达到第 3 次缺失上限后移除
        fake_client.advertised_uids = [100, 101, 102, 103, 104, 105]
        with SF() as db:
            run3 = create_sync_run(
                db, workspace_id=ws_id, account_id=acc_id, requested_mode="reconcile"
            )
            run3_id = run3.id
        execute_sync_run(
            run_id=run3_id,
            requested_mode="reconcile",
            session_factory=SF,
            provider_builder=build_provider,
            storage=storage,
        )

        with SF() as db:
            state3 = db.scalar(
                select(SyncState).where(
                    SyncState.account_id == acc_id,
                    SyncState.folder_id == folder_id,
                )
            )
            assert state3 is not None
            saved_after_3 = sorted(
                db.scalars(
                    select(MailMessage.remote_key).where(MailMessage.account_id == acc_id)
                )
            )
            assert saved_after_3 == [
                "INBOX:9700:100",
                "INBOX:9700:101",
                "INBOX:9700:103",
                "INBOX:9700:105",
            ]
            assert state3.resume_state.get("remaining_uids") == [102]
            assert state3.resume_state.get("retry_counts") == {}
            assert state3.uid_next is not None and state3.uid_next <= 102

        # 4. 最终 UID 102 恢复完整正文：补齐入库，uid_next 推进至 106 且 resume_state 清空
        fake_client.incomplete_uids.clear()
        with SF() as db:
            run4 = create_sync_run(
                db, workspace_id=ws_id, account_id=acc_id, requested_mode="auto"
            )
            run4_id = run4.id
        execute_sync_run(
            run_id=run4_id,
            requested_mode="auto",
            session_factory=SF,
            provider_builder=build_provider,
            storage=storage,
        )

        with SF() as db:
            state4 = db.scalar(
                select(SyncState).where(
                    SyncState.account_id == acc_id,
                    SyncState.folder_id == folder_id,
                )
            )
            assert state4 is not None
            assert state4.resume_state == {}
            assert state4.uid_next == 106
            saved_after_4 = sorted(
                db.scalars(
                    select(MailMessage.remote_key).where(MailMessage.account_id == acc_id)
                )
            )
            assert saved_after_4 == [
                "INBOX:9700:100",
                "INBOX:9700:101",
                "INBOX:9700:102",
                "INBOX:9700:103",
                "INBOX:9700:105",
            ]
    finally:
        Base.metadata.drop_all(bind=engine)


