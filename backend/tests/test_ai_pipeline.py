import asyncio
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

    # 工作区初始化已默认灌入 4 条规则；先清空后再测试手动导入与重复导入幂等性
    seeded = client.get("/ai/rules", headers=headers)
    assert seeded.status_code == 200
    assert len(seeded.json()) == 4
    for item in seeded.json():
        assert (
            client.delete(f"/ai/rules/{item['id']}", headers=headers).status_code == 204
        )

    # 首次手动导入默认规则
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


@pytest.mark.parametrize(
    ("subject", "body", "llm_fails", "status", "category"),
    [
        ("项目计划", "排期内部细节", False, "completed", "工作"),
        ("登录安全提醒", "您的动态验证码是 889900", False, "blocked_by_rule", None),
        ("项目计划", "排期内部细节", True, "failed", None),
    ],
)
def test_ai_analysis_publishes_only_committed_metadata(
    ai_env, subject, body, llm_fails, status, category
):
    """分析终态落库后才发工作区通知，事件载荷仅包含允许的字段。"""
    from app.core.events import workspace_event_bus
    from app.models.ai_approval import AIAnalysis

    client, factory, spy_llm, workspace_id, account_id = ai_env
    headers = _auth_headers(client)
    spy_llm.fail = llm_fails
    message_id = _seed_message(
        factory, workspace_id=workspace_id, account_id=account_id,
        sender="events@example.com", subject=subject, body_text=body,
        remote_key="INBOX:1:151",
    )

    async def expect_event() -> None:
        with workspace_event_bus.subscribe(workspace_id) as queue:
            post = asyncio.create_task(
                asyncio.to_thread(client.post, f"/ai/messages/{message_id}/analyze", headers=headers)
            )
            try:
                event = await asyncio.wait_for(queue.get(), timeout=1)
                assert event.kind == "ai.analyzed"
                assert {key: value for key, value in event.data.items() if key != "timestamp"} == {
                    "message_id": str(message_id), "status": status, "category": category,
                }
                with factory() as db:
                    assert db.query(AIAnalysis).filter_by(message_id=message_id).one().status == status
            finally:
                assert (await post).status_code == 200

    asyncio.run(expect_event())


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


def test_init_owner_and_bind_account_seed_default_rules_once_without_overriding_user_clear(
    ai_env,
):
    """验证新工作区初始化或首次绑定 ai_enabled=True 账号后自动灌入默认规则，且用户主动清空后不再重复补灌。"""
    from datetime import date

    from sqlalchemy import select

    from app.accounts.schemas import BindImapAccountRequest
    from app.accounts.service import bind_qq_imap_account
    from app.ai.service import analyze_single_message, list_filter_rules
    from app.core.security import hash_password
    from app.models.identity import User
    from app.providers.base import (
        FetchedRawMessage,
        FolderInfo,
        FolderStatus,
        MailProvider,
    )

    class _StubBindProvider(MailProvider):
        def connect(self) -> None:
            pass

        def close(self) -> None:
            pass

        def verify_login(self) -> None:
            pass

        def list_folders(self) -> list[FolderInfo]:
            return [FolderInfo(remote_id="INBOX", name="INBOX")]

        def get_folder_status(self, remote_folder: str) -> FolderStatus:
            return FolderStatus(uid_validity=1, uid_next=1)

        def search_uids_since(self, remote_folder: str, since_date: date) -> list[int]:
            return []

        def search_uids_after(self, remote_folder: str, min_uid: int) -> list[int]:
            return []

        def fetch_messages_peek(
            self, remote_folder: str, uids: list[int]
        ) -> list[FetchedRawMessage]:
            return []

    client, session_factory, spy_llm, ws_id, acc_id = ai_env
    headers = _auth_headers(client)

    # 1. init_owner 新建工作区后无需手动调用 import-defaults，默认拦截规则已就绪且标志为 True
    with session_factory() as db:
        ws = db.get(Workspace, ws_id)
        assert ws is not None
        assert ws.default_ai_rules_initialized is True

    initial_rules = client.get("/ai/rules", headers=headers)
    assert initial_rules.status_code == 200
    assert len(initial_rules.json()) == 4

    otp_msg_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="security@service.com",
        subject="登录验证码通知",
        body_text="您的验证码为 445566，5 分钟内有效。",
        remote_key="INBOX:1:601",
    )
    r_otp = client.post(f"/ai/messages/{otp_msg_id}/analyze", headers=headers)
    assert r_otp.status_code == 200
    assert r_otp.json()["status"] == "blocked_by_rule"
    assert len(spy_llm.calls) == 0

    # 2. init_owner 针对已存在但无工作区的用户补建工作区时，同样初始化默认规则
    with session_factory() as db:
        orphan = User(
            email="orphan@example.com",
            hashed_password=hash_password("StrongPass123!"),
            full_name="Orphan",
            is_active=True,
            is_superuser=False,
        )
        db.add(orphan)
        db.commit()
        _, orphan_ws, created = init_owner(
            db, "orphan@example.com", "StrongPass123!", workspace_name="OrphanWS"
        )
        assert created is False
        assert orphan_ws.default_ai_rules_initialized is True
        assert len(list_filter_rules(db, workspace_id=orphan_ws.id)) == 4

    # 3. 存量未初始化工作区：绑定 ai_enabled=False 不触发补灌，首次绑定 ai_enabled=True 自动补灌
    with session_factory() as db:
        legacy_ws = Workspace(name="Legacy", slug="legacy-ws")
        db.add(legacy_ws)
        db.commit()
        db.refresh(legacy_ws)
        assert legacy_ws.default_ai_rules_initialized is False

        bind_qq_imap_account(
            db,
            workspace_id=legacy_ws.id,
            payload=BindImapAccountRequest(
                email_address="legacy_off@qq.com",
                auth_code="abcdefghijkl1234",
                ai_enabled=False,
            ),
            provider_builder=lambda *_: _StubBindProvider(),
        )
        db.refresh(legacy_ws)
        assert legacy_ws.default_ai_rules_initialized is False
        assert len(list_filter_rules(db, workspace_id=legacy_ws.id)) == 0

        legacy_acc = bind_qq_imap_account(
            db,
            workspace_id=legacy_ws.id,
            payload=BindImapAccountRequest(
                email_address="legacy_on@qq.com",
                auth_code="abcdefghijkl1234",
                ai_enabled=True,
            ),
            provider_builder=lambda *_: _StubBindProvider(),
        )
        db.refresh(legacy_ws)
        assert legacy_ws.default_ai_rules_initialized is True
        assert len(list_filter_rules(db, workspace_id=legacy_ws.id)) == 4
        legacy_ws_id = legacy_ws.id
        legacy_acc_id = legacy_acc.id

    legacy_otp_id = _seed_message(
        session_factory,
        workspace_id=legacy_ws_id,
        account_id=legacy_acc_id,
        sender="auth@bank.com",
        subject="安全提示",
        body_text="本次交易动态密码：778899",
        remote_key="INBOX:1:602",
    )
    legacy_analysis = analyze_single_message(
        session_factory,
        workspace_id=legacy_ws_id,
        message_id=legacy_otp_id,
        llm_client=spy_llm,
    )
    assert legacy_analysis.status == "blocked_by_rule"
    assert len(spy_llm.calls) == 0

    # 4. 用户主动删除全部规则后，再次绑定 ai_enabled=True 账号或触发分析不得覆盖用户选择
    for rule_item in initial_rules.json():
        del_resp = client.delete(f"/ai/rules/{rule_item['id']}", headers=headers)
        assert del_resp.status_code == 204
    assert client.get("/ai/rules", headers=headers).json() == []

    with session_factory() as db:
        second_acc = bind_qq_imap_account(
            db,
            workspace_id=ws_id,
            payload=BindImapAccountRequest(
                email_address="second_on@qq.com",
                auth_code="abcdefghijkl1234",
                ai_enabled=True,
            ),
            provider_builder=lambda *_: _StubBindProvider(),
        )
        second_acc_id = second_acc.id
        ws_after = db.scalar(select(Workspace).where(Workspace.id == ws_id))
        assert ws_after is not None and ws_after.default_ai_rules_initialized is True

    assert client.get("/ai/rules", headers=headers).json() == []

    after_clear_msg_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=second_acc_id,
        sender="security@service.com",
        subject="验证码放行验证",
        body_text="验证码 112233（用户已清空规则）",
        remote_key="INBOX:1:603",
    )
    r_after_clear = client.post(
        f"/ai/messages/{after_clear_msg_id}/analyze", headers=headers
    )
    assert r_after_clear.status_code == 200
    assert r_after_clear.json()["status"] == "completed"
    assert len(spy_llm.calls) == 1
    assert client.get("/ai/rules", headers=headers).json() == []


def test_analyze_single_and_batch_block_trashed_message(ai_env):
    """验证单封分析对回收站邮件返回 409 message_in_trash 且不调 LLM；批量入队后移入回收站的邮件静默跳过。"""
    from sqlalchemy import select

    from app.ai.service import analyze_messages_batch, list_pending_message_ids
    from app.models.ai_approval import AIAnalysis
    from app.models.identity import utc_now

    client, session_factory, spy_llm, ws_id, acc_id = ai_env
    headers = _auth_headers(client)

    trashed_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="colleague@company.com",
        subject="已删除的项目讨论",
        body_text="这封邮件已经在回收站中。",
        remote_key="INBOX:1:701",
    )
    queued_then_trashed_id = _seed_message(
        session_factory,
        workspace_id=ws_id,
        account_id=acc_id,
        sender="partner@company.com",
        subject="入队后移入回收站的邮件",
        body_text="入队时尚未删除，执行批处理前被移入回收站。",
        remote_key="INBOX:1:702",
    )

    with session_factory() as db:
        msg_trashed = db.get(MailMessage, trashed_id)
        assert msg_trashed is not None
        msg_trashed.deleted_at = utc_now()
        msg_trashed.deleted_reason = "user_trash"
        db.commit()

        # 入队查询：已删除的不在待处理列表，未删除的正常入队
        pending_ids = list_pending_message_ids(db, workspace_id=ws_id)
        assert trashed_id not in pending_ids
        assert queued_then_trashed_id in pending_ids

        # 模拟竞态：入队后、批处理执行前，用户将该邮件移入回收站
        msg_race = db.get(MailMessage, queued_then_trashed_id)
        assert msg_race is not None
        msg_race.deleted_at = utc_now()
        msg_race.deleted_reason = "user_trash"
        db.commit()

    # 1. 直接对回收站邮件调用单封分析接口 -> 409 message_in_trash，LLM 0 次调用
    r_single = client.post(f"/ai/messages/{trashed_id}/analyze", headers=headers)
    assert r_single.status_code == 409
    assert r_single.json()["error"]["code"] == "message_in_trash"
    assert len(spy_llm.calls) == 0

    # 2. 批处理执行已入队的回收站邮件 -> 静默跳过，不抛异常，LLM 0 次调用，不写分析结果
    processed = analyze_messages_batch(
        session_factory,
        workspace_id=ws_id,
        message_ids=pending_ids,
        llm_client=spy_llm,
    )
    assert processed == 0
    assert len(spy_llm.calls) == 0
    with session_factory() as db:
        analyses = list(
            db.scalars(
                select(AIAnalysis).where(
                    AIAnalysis.message_id.in_([trashed_id, queued_then_trashed_id])
                )
            )
        )
        assert analyses == []


def test_legacy_uninitialized_workspace_auto_seeds_on_analyze_and_preserves_custom_rules(
    ai_env,
):
    """回归验证：存量 M0-M4 未初始化且无规则工作区首次分析时自动补灌默认规则；已有自定义规则的工作区仅置位标志不覆盖规则。"""
    from app.ai.service import analyze_single_message, list_filter_rules
    from app.models.ai_approval import AIFilterRule

    _, session_factory, spy_llm, _, _ = ai_env

    # 场景 A：存量已绑定 ai_enabled=True 账号但从未初始化规则（0 条规则，flag=False）
    with session_factory() as db:
        legacy_empty_ws = Workspace(name="LegacyEmpty", slug="legacy-empty")
        db.add(legacy_empty_ws)
        db.flush()
        legacy_acc = EmailAccount(
            workspace_id=legacy_empty_ws.id,
            provider="imap_qq",
            email_address="legacy_sync@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=True,
        )
        db.add(legacy_acc)
        db.commit()
        assert legacy_empty_ws.default_ai_rules_initialized is False
        legacy_empty_ws_id = legacy_empty_ws.id
        legacy_acc_id = legacy_acc.id

    otp_msg_id = _seed_message(
        session_factory,
        workspace_id=legacy_empty_ws_id,
        account_id=legacy_acc_id,
        sender="notice@bank.com",
        subject="交易验证码",
        body_text="您的验证码是 334455，请勿告知他人。",
        remote_key="INBOX:1:801",
    )
    res_otp = analyze_single_message(
        session_factory,
        workspace_id=legacy_empty_ws_id,
        message_id=otp_msg_id,
        llm_client=spy_llm,
    )
    assert res_otp.status == "blocked_by_rule"
    assert len(spy_llm.calls) == 0

    with session_factory() as db:
        ws_reloaded = db.get(Workspace, legacy_empty_ws_id)
        assert ws_reloaded is not None
        assert ws_reloaded.default_ai_rules_initialized is True
        assert len(list_filter_rules(db, workspace_id=legacy_empty_ws_id)) == 4

    # 场景 B：存量工作区已有用户自定义保留的 1 条规则（例如曾删除了验证码规则，仅保留机密规则）
    with session_factory() as db:
        legacy_custom_ws = Workspace(name="LegacyCustom", slug="legacy-custom")
        db.add(legacy_custom_ws)
        db.flush()
        custom_acc = EmailAccount(
            workspace_id=legacy_custom_ws.id,
            provider="imap_qq",
            email_address="legacy_custom@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=True,
        )
        db.add(custom_acc)
        db.add(
            AIFilterRule(
                workspace_id=legacy_custom_ws.id,
                rule_type="keyword_block",
                pattern="机密",
                description="仅保留机密拦截",
                is_enabled=True,
            )
        )
        db.commit()
        assert legacy_custom_ws.default_ai_rules_initialized is False
        legacy_custom_ws_id = legacy_custom_ws.id
        custom_acc_id = custom_acc.id

    custom_msg_id = _seed_message(
        session_factory,
        workspace_id=legacy_custom_ws_id,
        account_id=custom_acc_id,
        sender="service@app.com",
        subject="验证码测试",
        body_text="验证码 990011（用户已删掉验证码默认规则）",
        remote_key="INBOX:1:802",
    )
    res_custom = analyze_single_message(
        session_factory,
        workspace_id=legacy_custom_ws_id,
        message_id=custom_msg_id,
        llm_client=spy_llm,
    )
    assert res_custom.status == "completed"
    assert len(spy_llm.calls) == 1

    with session_factory() as db:
        ws_custom_after = db.get(Workspace, legacy_custom_ws_id)
        assert ws_custom_after is not None
        assert ws_custom_after.default_ai_rules_initialized is True
        remaining = list_filter_rules(db, workspace_id=legacy_custom_ws_id)
        assert len(remaining) == 1
        assert remaining[0].pattern == "机密"




