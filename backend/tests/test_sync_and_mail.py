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
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.accounts.dependencies import get_provider_builder
from app.cli import init_owner
from app.core.database import Base, get_db
from app.core.exceptions import ExternalServiceError
from app.main import app
from app.providers.base import (
    FetchedRawMessage,
    FolderInfo,
    FolderStatus,
    MailProvider,
)
from app.storage.dependencies import get_storage
from app.storage.local_disk import LocalDiskStorage
from app.sync.dependencies import get_sync_batch_size, get_sync_session_factory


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
