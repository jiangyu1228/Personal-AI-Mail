from collections.abc import Generator
from datetime import UTC, datetime, timedelta
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.approvals.dependencies import (
    get_approvals_session_factory,
    get_mail_sender_builder,
)
from app.cli import init_owner
from app.core.database import Base, get_db
from app.core.exceptions import ExternalServiceError
from app.core.security import encrypt_secret, hash_password
from app.main import app
from app.models.ai_approval import Approval
from app.models.identity import (
    AccountCredential,
    EmailAccount,
    User,
    Workspace,
    WorkspaceMember,
)
from app.models.mail import MailMessage
from app.providers.base import MailSender, OutboundEmailMessage, SentMailReceipt


class SpyMailSender(MailSender):
    """记录所有 SMTP 发送调用且可模拟故障的测试发送器。"""

    def __init__(self) -> None:
        self.sent_messages: list[OutboundEmailMessage] = []
        self.fail_next = False

    def connect(self) -> None:
        pass

    def close(self) -> None:
        pass

    def send_message(self, message: OutboundEmailMessage) -> SentMailReceipt:
        if self.fail_next:
            raise ExternalServiceError("模拟 SMTP 连接中断", code="smtp_send_failed")
        self.sent_messages.append(message)
        return SentMailReceipt(
            internet_message_id=f"<sent-{len(self.sent_messages)}@qq.com>"
        )


@pytest.fixture
def approval_env() -> Generator[
    tuple[
        TestClient,
        sessionmaker[Session],
        SpyMailSender,
        uuid.UUID,
        uuid.UUID,
        uuid.UUID,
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
    spy_sender = SpyMailSender()

    def override_get_db() -> Generator[Session, None, None]:
        db = SF()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_approvals_session_factory] = lambda: SF
    app.dependency_overrides[get_mail_sender_builder] = lambda: (
        lambda _prov, _email, _secret: spy_sender
    )

    with SF() as db:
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
        db.flush()
        ct, kv = encrypt_secret("qqsecret12345678")
        db.add(
            AccountCredential(
                account_id=acc.id, ciphertext=ct, key_version=kv
            )
        )
        orig_msg = MailMessage(
            workspace_id=ws.id,
            account_id=acc.id,
            remote_key="INBOX:1:701",
            internet_message_id="<orig-701@partner.com>",
            subject="合作合同确认",
            sender="李经理 <li@partner.com>",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="请确认附件合同条款。",
            raw_mime_storage_key="raw/701.eml.zst",
            received_at=datetime(2026, 11, 26, 8, 0, tzinfo=UTC),
            content_hash=uuid.uuid4().hex,
        )
        db.add(orig_msg)

        # 第二个独立工作区与用户，验证幂等键作用域与跨工作区隔离
        user2 = User(
            email="other@example.com",
            hashed_password=hash_password("StrongPass123!"),
            full_name="Other",
            is_active=True,
            is_superuser=False,
        )
        ws2 = Workspace(name="Other WS", slug="other-ws")
        db.add_all([user2, ws2])
        db.flush()
        db.add(
            WorkspaceMember(
                workspace_id=ws2.id, user_id=user2.id, role="owner"
            )
        )
        acc2 = EmailAccount(
            workspace_id=ws2.id,
            provider="imap_qq",
            email_address="other@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=True,
        )
        db.add(acc2)
        db.flush()
        db.add(
            AccountCredential(
                account_id=acc2.id, ciphertext=ct, key_version=kv
            )
        )
        db.commit()
        ws_id = ws.id
        acc_id = acc.id
        orig_msg_id = orig_msg.id

    with TestClient(app) as client:
        yield client, SF, spy_sender, ws_id, acc_id, orig_msg_id

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def _login_headers(client: TestClient, email: str) -> dict[str, str]:
    tok = client.post(
        "/auth/token",
        data={"username": email, "password": "StrongPass123!"},
    ).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


def test_create_idempotency_reject_and_workspace_isolation(approval_env):
    """验证创建审批单不发信、幂等键防重与载荷冲突 409、跨工作区隔离及驳回状态流转。"""
    client, SF, spy_sender, _, acc_id, _ = approval_env
    h1 = _login_headers(client, "owner@example.com")
    h2 = _login_headers(client, "other@example.com")

    payload = {
        "idempotency_key": "idem-key-001",
        "account_id": str(acc_id),
        "to_recipients": ["alice@example.com"],
        "cc_recipients": [],
        "subject": "项目周报",
        "body_text": "本周进度正常。",
    }
    r1 = client.post("/approvals/send-mail", headers=h1, json=payload)
    assert r1.status_code == 201
    approval_id = r1.json()["id"]
    assert r1.json()["status"] == "pending"
    # 创建 pending 绝不触发 SMTP
    assert len(spy_sender.sent_messages) == 0

    # 同一工作区相同 idempotency_key + 相同载荷 -> 幂等返回同一条记录
    r1_dup = client.post("/approvals/send-mail", headers=h1, json=payload)
    assert r1_dup.status_code in (200, 201)
    assert r1_dup.json()["id"] == approval_id

    # 同一工作区相同 idempotency_key + 篡改收件人 -> 409 Conflict
    r_mismatch = client.post(
        "/approvals/send-mail",
        headers=h1,
        json={**payload, "to_recipients": ["evil@example.com"]},
    )
    assert r_mismatch.status_code == 409
    assert r_mismatch.json()["error"]["code"] == "idempotency_payload_mismatch"

    # 跨工作区用户不可读取、确认或驳回工作区 1 的审批单
    assert client.get(f"/approvals/{approval_id}", headers=h2).status_code == 404
    assert (
        client.post(f"/approvals/{approval_id}/approve", headers=h2).status_code
        == 404
    )

    # 驳回审批单 -> rejected，且绝不触发 SMTP；驳回后再点 approve 必须 409
    r_rej = client.post(f"/approvals/{approval_id}/reject", headers=h1)
    assert r_rej.status_code == 200
    assert r_rej.json()["status"] == "rejected"
    assert len(spy_sender.sent_messages) == 0

    r_after_rej = client.post(f"/approvals/{approval_id}/approve", headers=h1)
    assert r_after_rej.status_code == 409


def test_approve_executes_once_with_thread_headers_and_prevents_double_send(
    approval_env,
):
    """核心红线：首次确认通过 SMTP 发送且保持 In-Reply-To 线程；重复/并发确认绝不重发第二封。"""
    client, SF, spy_sender, _, acc_id, orig_msg_id = approval_env
    h1 = _login_headers(client, "owner@example.com")

    created = client.post(
        "/approvals/send-mail",
        headers=h1,
        json={
            "idempotency_key": "idem-reply-001",
            "account_id": str(acc_id),
            "reply_to_message_id": str(orig_msg_id),
            "to_recipients": ["li@partner.com"],
            "cc_recipients": ["legal@partner.com"],
            "subject": "Re: 合作合同确认",
            "body_text": "李经理您好，合同条款已确认无误。",
        },
    )
    assert created.status_code == 201
    app_id = created.json()["id"]
    assert len(spy_sender.sent_messages) == 0

    # 1. 首次人工确认 -> executed，真实触发 1 次 SMTP 发送且携带 In-Reply-To
    approved1 = client.post(f"/approvals/{app_id}/approve", headers=h1)
    assert approved1.status_code == 200
    body1 = approved1.json()
    assert body1["status"] == "executed"
    assert body1["executed_at"] is not None
    assert len(spy_sender.sent_messages) == 1
    sent = spy_sender.sent_messages[0]
    assert sent.in_reply_to == "<orig-701@partner.com>"
    assert sent.to_recipients == ("li@partner.com",)
    assert sent.cc_recipients == ("legal@partner.com",)

    # 2. 重复点击确认同一已执行审批单 -> 幂等返回 executed，绝不发出第二封邮件！
    approved2 = client.post(f"/approvals/{app_id}/approve", headers=h1)
    assert approved2.status_code == 200
    assert approved2.json()["status"] == "executed"
    assert len(spy_sender.sent_messages) == 1

    # 3. 模拟另一并发请求已将某审批单抢占为 approved（正在发送中）-> 后来者必须 409 且不调 SMTP
    c_in_flight = client.post(
        "/approvals/send-mail",
        headers=h1,
        json={
            "idempotency_key": "idem-inflight-002",
            "account_id": str(acc_id),
            "to_recipients": ["bob@example.com"],
            "cc_recipients": [],
            "subject": "并发测试",
            "body_text": "内容",
        },
    )
    inflight_id = uuid.UUID(c_in_flight.json()["id"])
    with SF() as db:
        rec = db.get(Approval, inflight_id)
        assert rec is not None
        rec.status = "approved"
        db.commit()

    r_concurrent = client.post(f"/approvals/{inflight_id}/approve", headers=h1)
    assert r_concurrent.status_code == 409
    assert r_concurrent.json()["error"]["code"] == "approval_in_progress"
    assert len(spy_sender.sent_messages) == 1


def test_smtp_failure_marks_approval_failed_and_rejects_crlf(approval_env):
    """验证 SMTP 发送失败时审批单准确落库 failed，且创建阶段直接拦截 CRLF 头注入。"""
    client, SF, spy_sender, _, acc_id, _ = approval_env
    h1 = _login_headers(client, "owner@example.com")

    # 创建阶段拦截 CRLF 注入
    r_crlf = client.post(
        "/approvals/send-mail",
        headers=h1,
        json={
            "idempotency_key": "idem-crlf",
            "account_id": str(acc_id),
            "to_recipients": ["target@example.com"],
            "cc_recipients": [],
            "subject": "标题\r\nBcc: hacker@evil.com",
            "body_text": "正文",
        },
    )
    assert r_crlf.status_code == 400
    assert r_crlf.json()["error"]["code"] == "invalid_mail_header"

    # 模拟 SMTP 网络发送报错 -> 返回 502，且数据库中状态已落库为 failed
    c_fail = client.post(
        "/approvals/send-mail",
        headers=h1,
        json={
            "idempotency_key": "idem-smtp-fail",
            "account_id": str(acc_id),
            "to_recipients": ["target@example.com"],
            "cc_recipients": [],
            "subject": "故障演练",
            "body_text": "测试失败恢复",
        },
    )
    fail_id = c_fail.json()["id"]
    spy_sender.fail_next = True

    r_exec = client.post(f"/approvals/{fail_id}/approve", headers=h1)
    assert r_exec.status_code == 502
    assert r_exec.json()["error"]["code"] == "smtp_send_failed"

    r_detail = client.get(f"/approvals/{fail_id}", headers=h1)
    assert r_detail.status_code == 200
    assert r_detail.json()["status"] == "failed"
    assert r_detail.json()["payload"]["execution"]["stage"] == "failed"


def test_stalled_send_approval_recovers_to_needs_reconciliation_and_never_resends(
    approval_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证中断卡死在 approved 状态的发信审批单转为 needs_reconciliation、严禁自动重发且支持人工核对结案。"""
    from app.approvals.service import recover_stalled_approvals
    from app.shared.constants import APPROVAL_STATUSES
    from app.sync.scheduler import SyncSchedulerManager

    assert "needs_reconciliation" in APPROVAL_STATUSES

    client, SF, spy_sender, ws_id, acc_id, _ = approval_env
    h1 = _login_headers(client, "owner@example.com")
    h2 = _login_headers(client, "other@example.com")

    # 1. 构造卡在 approved 且阶段为 remote_io_started 的发信审批单（模拟 SMTP 发送途中进程崩溃）
    c1 = client.post(
        "/approvals/send-mail",
        headers=h1,
        json={
            "idempotency_key": "idem-stalled-send-1",
            "account_id": str(acc_id),
            "to_recipients": ["partner@example.com"],
            "cc_recipients": [],
            "subject": "关键报价单",
            "body_text": "请查收最新报价。",
        },
    )
    assert c1.status_code == 201
    stalled_id = uuid.UUID(c1.json()["id"])

    with SF() as db:
        rec = db.get(Approval, stalled_id)
        assert rec is not None
        rec.status = "approved"
        rec.payload = {
            **dict(rec.payload or {}),
            "execution": {
                "attempt": 1,
                "stage": "remote_io_started",
                "started_at": datetime(2026, 11, 27, 7, 0, tzinfo=UTC).isoformat(),
                "completed_remote_batches": [],
            },
        }
        db.commit()

    # 通过调度器启动恢复入口（内部以 stale_after_seconds=0 调用 recover_stalled_approvals）执行恢复
    monkeypatch.setattr("app.sync.scheduler.get_session_factory", lambda: SF)
    SyncSchedulerManager().recover_interrupted_runs()

    r_recovered = client.get(f"/approvals/{stalled_id}", headers=h1)
    assert r_recovered.status_code == 200
    rec_body = r_recovered.json()
    assert rec_body["status"] == "needs_reconciliation"
    assert rec_body["payload"]["error_code"] == "interrupted_during_execution"
    assert rec_body["payload"]["execution"]["stage"] == "remote_io_started"
    assert len(spy_sender.sent_messages) == 0

    # 2. 处于 needs_reconciliation 状态时再次点击 approve 必须返回 409，绝不调用 SMTP 重发！
    r_approve_again = client.post(f"/approvals/{stalled_id}/approve", headers=h1)
    assert r_approve_again.status_code == 409
    assert r_approve_again.json()["error"]["code"] == "approval_needs_reconciliation"
    assert len(spy_sender.sent_messages) == 0

    # 3. 跨工作区隔离校验：其他工作区用户调用 reconcile 必须返回 404
    r_cross = client.post(
        f"/approvals/{stalled_id}/reconcile",
        headers=h2,
        json={"resolution": "mark_executed", "note": "跨区越权尝试"},
    )
    assert r_cross.status_code == 404

    # 4. 人工核实 QQ 发件箱已发出后调用 reconcile -> mark_executed 结案，仍不触发任何 SMTP 调用
    r_reconcile_exec = client.post(
        f"/approvals/{stalled_id}/reconcile",
        headers=h1,
        json={"resolution": "mark_executed", "note": "已核对 QQ 邮箱发件箱确认送达"},
    )
    assert r_reconcile_exec.status_code == 200
    exec_body = r_reconcile_exec.json()
    assert exec_body["status"] == "executed"
    assert exec_body["executed_at"] is not None
    assert exec_body["payload"]["error_code"] is None
    assert exec_body["payload"]["reconciled_at"] is not None
    assert exec_body["payload"]["reconcile_resolution"] == "mark_executed"
    assert exec_body["payload"]["reconcile_note"] == "已核对 QQ 邮箱发件箱确认送达"
    assert len(spy_sender.sent_messages) == 0

    # 已结案后再调用 reconcile 必须 409 拒绝
    r_reconcile_dup = client.post(
        f"/approvals/{stalled_id}/reconcile",
        headers=h1,
        json={"resolution": "mark_failed"},
    )
    assert r_reconcile_dup.status_code == 409
    assert r_reconcile_dup.json()["error"]["code"] == "invalid_approval_transition"

    # 5. 验证无调度器部署下超时（>300s）惰性恢复及 mark_failed 人工结案路径
    c2 = client.post(
        "/approvals/send-mail",
        headers=h1,
        json={
            "idempotency_key": "idem-stalled-send-2",
            "account_id": str(acc_id),
            "to_recipients": ["client@example.com"],
            "cc_recipients": [],
            "subject": "超时中断演练",
            "body_text": "正文",
        },
    )
    stalled_id2 = uuid.UUID(c2.json()["id"])
    stale_time = datetime.now(UTC) - timedelta(seconds=360)
    with SF() as db:
        rec2 = db.get(Approval, stalled_id2)
        assert rec2 is not None
        rec2.status = "approved"
        rec2.updated_at = stale_time
        rec2.payload = {
            **dict(rec2.payload or {}),
            "execution": {
                "attempt": 1,
                "stage": "remote_io_started",
                "started_at": stale_time.isoformat(),
                "completed_remote_batches": [],
            },
        }
        db.commit()

    # 直接调用 approve 触发超时惰性恢复为 needs_reconciliation 并返回 409，绝不自动重发
    r_lazy = client.post(f"/approvals/{stalled_id2}/approve", headers=h1)
    assert r_lazy.status_code == 409
    assert r_lazy.json()["error"]["code"] == "approval_needs_reconciliation"
    assert len(spy_sender.sent_messages) == 0

    # 再次直接调用 recover_stalled_approvals 幂等返回 0（因为已转为 needs_reconciliation）
    assert recover_stalled_approvals(SF, stale_after_seconds=300, workspace_id=ws_id) == 0

    r_reconcile_fail = client.post(
        f"/approvals/{stalled_id2}/reconcile",
        headers=h1,
        json={"resolution": "mark_failed", "note": "核对发件箱确认未发出"},
    )
    assert r_reconcile_fail.status_code == 200
    fail_body = r_reconcile_fail.json()
    assert fail_body["status"] == "failed"
    assert fail_body["payload"]["error_code"] == "interrupted_during_execution"
    assert fail_body["payload"]["reconciled_at"] is not None
    assert fail_body["payload"]["reconcile_resolution"] == "mark_failed"
    assert fail_body["payload"]["reconcile_note"] == "核对发件箱确认未发出"
    assert len(spy_sender.sent_messages) == 0

