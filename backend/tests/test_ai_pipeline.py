from collections.abc import Generator
from datetime import UTC, datetime
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.dependencies import get_ai_session_factory, get_llm_client
from app.ai.llm.client import LLMAnalysisResult
from app.cli import init_owner
from app.core.database import Base, get_db
from app.main import app
from app.models.identity import EmailAccount, Workspace
from app.models.mail import MailMessage


class SpyLLMClient:
    """可记录调用次数与可控返回值的测试用 LLM 客户端。"""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, str]] = []
        self.fail = fail

    def analyze_email(
        self,
        *,
        sender: str,
        subject: str,
        received_at_iso: str,
        body_text: str,
    ) -> LLMAnalysisResult:
        self.calls.append(
            {
                "sender": sender,
                "subject": subject,
                "received_at_iso": received_at_iso,
                "body_text": body_text,
            }
        )
        if self.fail:
            from app.core.exceptions import ExternalServiceError

            raise ExternalServiceError("模拟模型超时", code="llm_timeout")
        return LLMAnalysisResult(
            category="工作",
            summary=f"摘要：{subject}",
            action_items=[{"title": "跟进邮件事项", "due_hint": "明天"}],
            model_name="mock-llm-v1",
        )


@pytest.fixture
def ai_env() -> Generator[
    tuple[TestClient, sessionmaker[Session], SpyLLMClient, uuid.UUID, uuid.UUID],
    None,
    None,
]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    spy_llm = SpyLLMClient()

    def override_get_db() -> Generator[Session, None, None]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_ai_session_factory] = lambda: TestingSessionLocal
    app.dependency_overrides[get_llm_client] = lambda: spy_llm

    with TestingSessionLocal() as db:
        init_owner(db, "owner@example.com", "StrongPass123!")
        ws = db.query(Workspace).first()
        assert ws is not None
        acc = EmailAccount(
            workspace_id=ws.id,
            provider="imap_qq",
            email_address="owner@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=True,
        )
        db.add(acc)
        db.commit()
        ws_id = ws.id
        acc_id = acc.id

    with TestClient(app) as client:
        yield client, TestingSessionLocal, spy_llm, ws_id, acc_id

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def _auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        "/auth/token",
        data={"username": "owner@example.com", "password": "StrongPass123!"},
    )
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _seed_message(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID,
    sender: str,
    subject: str,
    body_text: str,
    remote_key: str,
) -> uuid.UUID:
    with session_factory() as db:
        msg = MailMessage(
            workspace_id=workspace_id,
            account_id=account_id,
            remote_key=remote_key,
            subject=subject,
            sender=sender,
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text=body_text,
            raw_mime_storage_key=f"raw/{remote_key}.eml.zst",
            received_at=datetime(2026, 11, 26, 9, 0, tzinfo=UTC),
            is_read=False,
            is_starred=False,
            content_hash=uuid.uuid4().hex,
        )
        db.add(msg)
        db.commit()
        return msg.id


def test_ai_rules_crud_and_import_defaults_idempotent(ai_env):
    """验证拦截规则 CRUD、工作区隔离与导入推荐默认规则的幂等性。"""
    client, _, _, _, _ = ai_env
    headers = _auth_headers(client)

    # 首次导入默认规则
    imp1 = client.post("/ai/rules/import-defaults", headers=headers)
    assert imp1.status_code == 200
    assert imp1.json()["created_count"] == 4

    # 重复导入应幂等（新增 0 条）
    imp2 = client.post("/ai/rules/import-defaults", headers=headers)
    assert imp2.status_code == 200
    assert imp2.json()["created_count"] == 0

    # 新增自定义域名规则
    created = client.post(
        "/ai/rules",
        headers=headers,
        json={
            "rule_type": "domain_blacklist",
            "pattern": "cmbchina.com",
            "description": "银行账单",
            "is_enabled": True,
        },
    )
    assert created.status_code == 201
    rule_id = created.json()["id"]

    # 停用规则
    updated = client.patch(
        f"/ai/rules/{rule_id}",
        headers=headers,
        json={"is_enabled": False, "description": "已暂停"},
    )
    assert updated.status_code == 200
    assert updated.json()["is_enabled"] is False
    assert updated.json()["description"] == "已暂停"

    # 列表应包含 5 条规则
    listed = client.get("/ai/rules", headers=headers)
    assert listed.status_code == 200
    assert len(listed.json()) == 5

    # 删除规则
    deleted = client.delete(f"/ai/rules/{rule_id}", headers=headers)
    assert deleted.status_code == 204
    assert len(client.get("/ai/rules", headers=headers).json()) == 4


def test_blocked_mail_never_calls_llm_and_normal_mail_completes(ai_env):
    """核心安全红线：命中拦截规则时绝对不得调用云端 LLM，未命中时正常分析落库。"""
    client, session_factory, spy_llm, ws_id, acc_id = ai_env
    headers = _auth_headers(client)

    client.post("/ai/rules/import-defaults", headers=headers)

    blocked_msg_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="security@bank.com",
        subject="登录安全提醒",
        body_text="您的动态验证码是 889900，切勿泄露。",
        remote_key="INBOX:1:101",
    )
    normal_msg_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="boss@company.com",
        subject="Q4 路线图评审",
        body_text="请明天上午十点参加 Q4 路线图评审会议。",
        remote_key="INBOX:1:102",
    )

    # 1. 敏感邮件分析 -> blocked_by_rule 且 LLM 调用次数必须为 0
    r_block = client.post(f"/ai/messages/{blocked_msg_id}/analyze", headers=headers)
    assert r_block.status_code == 200
    body_block = r_block.json()
    assert body_block["status"] == "blocked_by_rule"
    assert "889900" not in (body_block["summary"] or "")
    assert len(spy_llm.calls) == 0

    # 2. 普通邮件分析 -> completed 且 LLM 被调用 1 次
    r_ok = client.post(f"/ai/messages/{normal_msg_id}/analyze", headers=headers)
    assert r_ok.status_code == 200
    body_ok = r_ok.json()
    assert body_ok["status"] == "completed"
    assert body_ok["category"] == "工作"
    assert body_ok["summary"] == "摘要：Q4 路线图评审"
    assert body_ok["action_items"] == [{"title": "跟进邮件事项", "due_hint": "明天"}]
    assert len(spy_llm.calls) == 1


def test_unconfigured_llm_degrades_gracefully_and_batch_analyze_pending(ai_env):
    """未配置 LLM Key 时本地拦截仍有效，未命中邮件标记 failed；批量补跑可覆盖失败项。"""
    client, session_factory, spy_llm, ws_id, acc_id = ai_env
    headers = _auth_headers(client)
    client.post("/ai/rules/import-defaults", headers=headers)

    blocked_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="hr@company.com",
        subject="11月工资单",
        body_text="请查收本月工资单明细。",
        remote_key="INBOX:1:201",
    )
    normal_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="colleague@company.com",
        subject="周报同步",
        body_text="本周进展顺利。",
        remote_key="INBOX:1:202",
    )

    # 模拟未配置 LLM_API_KEY
    app.dependency_overrides[get_llm_client] = lambda: None
    r_block = client.post(f"/ai/messages/{blocked_id}/analyze", headers=headers)
    assert r_block.status_code == 200
    assert r_block.json()["status"] == "blocked_by_rule"

    r_no_key = client.post(f"/ai/messages/{normal_id}/analyze", headers=headers)
    assert r_no_key.status_code == 200
    assert r_no_key.json()["status"] == "failed"

    # 恢复 LLM 客户端后，调用 /ai/analyze-pending?include_failed=true&background=false
    app.dependency_overrides[get_llm_client] = lambda: spy_llm
    r_batch = client.post(
        "/ai/analyze-pending?include_failed=true&background=false",
        headers=headers,
    )
    assert r_batch.status_code == 200
    assert r_batch.json()["queued_count"] == 1
    assert len(spy_llm.calls) == 1


def test_mail_list_ai_filters_and_detail_action_items(ai_env):
    """验证 /mail/messages 支持 ai_category / ai_status 筛选且分页 total 准确，详情包含待办清单。"""
    client, session_factory, spy_llm, ws_id, acc_id = ai_env
    headers = _auth_headers(client)
    client.post("/ai/rules/import-defaults", headers=headers)

    blocked_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="notice@bank.com",
        subject="登录验证码",
        body_text="验证码 654321",
        remote_key="INBOX:1:301",
    )
    work_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="lead@company.com",
        subject="版本发布计划",
        body_text="请在明天下班前完成回归测试。",
        remote_key="INBOX:1:302",
    )

    client.post(f"/ai/messages/{blocked_id}/analyze", headers=headers)
    client.post(f"/ai/messages/{work_id}/analyze", headers=headers)

    # 按 ai_category=工作 筛选
    r_work = client.get("/mail/messages?ai_category=工作", headers=headers)
    assert r_work.status_code == 200
    assert r_work.json()["total"] == 1
    assert len(r_work.json()["items"]) == 1
    assert r_work.json()["items"][0]["id"] == str(work_id)

    # 按 ai_status=blocked_by_rule 筛选
    r_blocked = client.get(
        "/mail/messages?ai_status=blocked_by_rule", headers=headers
    )
    assert r_blocked.status_code == 200
    assert r_blocked.json()["total"] == 1
    assert r_blocked.json()["items"][0]["id"] == str(blocked_id)

    # 详情接口应返回 ai_action_items 与 ai_model_name
    r_detail = client.get(f"/mail/messages/{work_id}", headers=headers)
    assert r_detail.status_code == 200
    detail = r_detail.json()
    assert detail["ai_category"] == "工作"
    assert detail["ai_model_name"] == "mock-llm-v1"
    assert detail["ai_action_items"] == [{"title": "跟进邮件事项", "due_hint": "明天"}]


def test_post_sync_auto_analysis_callback_isolated_on_llm_failure(tmp_path):
    """验证同步完成后自动触发 AI 分析，且 LLM 失败不会导致 SyncRun 失败。"""
    from datetime import date
    from email.mime.text import MIMEText

    from app.ai.service import analyze_messages_batch
    from app.core.security import encrypt_secret
    from app.models.ai_approval import AIAnalysis
    from app.models.identity import AccountCredential
    from app.models.sync import SyncRun
    from app.providers.base import (
        FetchedRawMessage,
        FolderInfo,
        FolderStatus,
        MailProvider,
    )
    from app.storage.local_disk import LocalDiskStorage
    from app.sync.service import create_sync_run, execute_sync_run

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with SF() as db:
        init_owner(db, "syncai@example.com", "StrongPass123!")
        ws = db.query(Workspace).first()
        assert ws is not None
        acc = EmailAccount(
            workspace_id=ws.id,
            provider="imap_qq",
            email_address="syncai@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=True,
        )
        db.add(acc)
        db.flush()
        ciphertext, key_version = encrypt_secret("abcd1234efgh5678")
        db.add(
            AccountCredential(
                account_id=acc.id,
                ciphertext=ciphertext,
                key_version=key_version,
            )
        )
        db.commit()
        ws_id = ws.id
        acc_id = acc.id
        run = create_sync_run(db, workspace_id=ws_id, account_id=acc_id)
        run_id = run.id

    raw_msg = MIMEText("测试自动分析正文", "plain", "utf-8")
    raw_msg["Subject"] = "自动分析测试邮件"
    raw_msg["From"] = "pm@example.com"
    raw_msg["To"] = "syncai@qq.com"
    raw_bytes = raw_msg.as_bytes()

    class OneMailProvider(MailProvider):
        def connect(self) -> None:
            pass

        def close(self) -> None:
            pass

        def verify_login(self) -> None:
            pass

        def list_folders(self) -> list[FolderInfo]:
            return [FolderInfo(remote_id="INBOX", name="INBOX")]

        def get_folder_status(self, remote_folder: str) -> FolderStatus:
            return FolderStatus(uid_validity=100, uid_next=2)

        def search_uids_since(self, remote_folder: str, since_date: date) -> list[int]:
            return [1]

        def search_uids_after(self, remote_folder: str, min_uid: int) -> list[int]:
            return [1]

        def fetch_messages_peek(
            self, remote_folder: str, uids: list[int]
        ) -> list[FetchedRawMessage]:
            return [
                FetchedRawMessage(
                    uid=1,
                    raw_bytes=raw_bytes,
                    flags=(),
                    internal_date=datetime(2026, 11, 26, 9, 0, tzinfo=UTC),
                )
            ]

    failing_llm = SpyLLMClient(fail=True)
    lock_was_released_in_callback = False

    def _callback(w_id: uuid.UUID, ids: list[uuid.UUID]) -> None:
        nonlocal lock_was_released_in_callback
        from app.sync.service import _get_account_lock

        lock_was_released_in_callback = not _get_account_lock(acc_id).locked()
        analyze_messages_batch(
            SF, workspace_id=w_id, message_ids=ids, llm_client=failing_llm
        )

    execute_sync_run(
        run_id=run_id,
        requested_mode="auto",
        session_factory=SF,
        provider_builder=lambda *_: OneMailProvider(),
        storage=LocalDiskStorage(tmp_path),
        batch_size=10,
        on_messages_saved=_callback,
    )

    assert lock_was_released_in_callback is True
    with SF() as db:
        run_after = db.get(SyncRun, run_id)
        assert run_after is not None
        assert run_after.status == "completed"
        analysis = db.query(AIAnalysis).first()
        assert analysis is not None
        assert analysis.status == "failed"
    assert len(failing_llm.calls) == 1


def test_analyze_pending_respects_account_ai_enabled_flag(ai_env):
    """Important 回归：关闭 ai_enabled 的邮箱账号不得被 /ai/analyze-pending 静默送往云端。"""
    client, session_factory, spy_llm, ws_id, _ = ai_env
    headers = _auth_headers(client)

    with session_factory() as db:
        disabled_acc = EmailAccount(
            workspace_id=ws_id,
            provider="imap_qq",
            email_address="noai@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=False,
        )
        db.add(disabled_acc)
        db.commit()
        disabled_acc_id = disabled_acc.id

    _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=disabled_acc_id,
        sender="friend@example.com",
        subject="私密信件",
        body_text="不希望被 AI 分析",
        remote_key="INBOX:1:401",
    )

    r_batch = client.post(
        "/ai/analyze-pending?include_failed=true&background=false",
        headers=headers,
    )
    assert r_batch.status_code == 200
    assert r_batch.json()["queued_count"] == 0
    assert len(spy_llm.calls) == 0


