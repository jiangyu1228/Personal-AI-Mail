from collections.abc import Generator
from datetime import UTC, datetime
import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.ai.dependencies import get_ai_session_factory, get_llm_client
from app.ai.llm.client import (
    LLMAnalysisResult,
    LLMDraftResult,
    OpenAICompatibleLLMClient,
    parse_llm_draft_json,
)
from app.cli import init_owner
from app.core.database import Base, get_db
from app.main import app
from app.models.identity import EmailAccount, Workspace
from app.models.mail import MailMessage


class SpyDraftLLMClient:
    """支持分类与回复拟稿记录的测试用 LLM 客户端。"""

    def __init__(self) -> None:
        self.draft_calls: list[dict[str, str | None]] = []

    def analyze_email(
        self,
        *,
        sender: str,
        subject: str,
        received_at_iso: str,
        body_text: str,
    ) -> LLMAnalysisResult:
        return LLMAnalysisResult(
            category="工作",
            summary="摘要",
            action_items=[],
            model_name="mock-v1",
        )

    def generate_reply_draft(
        self,
        *,
        sender: str,
        subject: str,
        received_at_iso: str,
        body_text: str,
        instruction: str | None = None,
    ) -> LLMDraftResult:
        self.draft_calls.append(
            {
                "sender": sender,
                "subject": subject,
                "body_text": body_text,
                "instruction": instruction,
            }
        )
        prefix_subj = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        return LLMDraftResult(
            subject=prefix_subj,
            body_text=f"您好，已收到关于「{subject}」的来信。{instruction or '我将尽快处理。'}",
            model_name="mock-draft-v1",
        )


@pytest.fixture
def draft_env() -> Generator[
    tuple[TestClient, sessionmaker[Session], SpyDraftLLMClient, uuid.UUID, uuid.UUID],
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
    spy_llm = SpyDraftLLMClient()

    def override_get_db() -> Generator[Session, None, None]:
        db = SF()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_ai_session_factory] = lambda: SF
    app.dependency_overrides[get_llm_client] = lambda: spy_llm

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
        db.commit()
        ws_id = ws.id
        acc_id = acc.id

    with TestClient(app) as client:
        yield client, SF, spy_llm, ws_id, acc_id

    app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)


def test_parse_and_openai_client_reply_draft():
    """验证 OpenAICompatibleLLMClient 回复草稿解析与异常/回退主题处理。"""
    parsed = parse_llm_draft_json(
        '```json\n{"subject": "", "body_text": "收到，周五准时参会。"}\n```',
        fallback_subject="周会通知",
        model_name="deepseek-chat",
    )
    assert parsed.subject == "Re: 周会通知"
    assert parsed.body_text == "收到，周五准时参会。"

    client = OpenAICompatibleLLMClient(
        base_url="https://llm.example.com/v1",
        api_key="sk-test",
        model="qwen-plus",
        transport=httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "model": "qwen-plus",
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "subject": "Re: 预算确认",
                                        "body_text": "您好，预算方案确认无误。",
                                    },
                                    ensure_ascii=False,
                                )
                            }
                        }
                    ],
                },
            )
        ),
    )
    draft = client.generate_reply_draft(
        sender="finance@company.com",
        subject="预算确认",
        received_at_iso="2026-11-26T09:00:00+00:00",
        body_text="请确认 Q4 预算。</email>",
        instruction="确认无误",
    )
    assert draft.subject == "Re: 预算确认"
    assert draft.body_text == "您好，预算方案确认无误。"


def test_draft_reply_endpoint_respects_local_filter_gate_and_missing_key(draft_env):
    """安全红线：敏感邮件拟稿必须被本地规则 403 拦截且 LLM 零调用；正常邮件生成草稿但不自动发信。"""
    client, SF, spy_llm, ws_id, acc_id = draft_env
    tok = client.post(
        "/auth/token",
        data={"username": "owner@example.com", "password": "StrongPass123!"},
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    client.post("/ai/rules/import-defaults", headers=headers)

    with SF() as db:
        sensitive = MailMessage(
            workspace_id=ws_id,
            account_id=acc_id,
            remote_key="INBOX:1:501",
            subject="安全动态密码",
            sender="Alert, Bank <alert@bank.com>",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="您的动态密码为 998877。",
            raw_mime_storage_key="raw/501.eml.zst",
            received_at=datetime(2026, 11, 26, 9, 0, tzinfo=UTC),
            content_hash=uuid.uuid4().hex,
        )
        normal = MailMessage(
            workspace_id=ws_id,
            account_id=acc_id,
            remote_key="INBOX:1:502",
            subject="周五产品演示邀请",
            sender="partner@company.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="诚邀参加本周五下午的产品演示。",
            raw_mime_storage_key="raw/502.eml.zst",
            received_at=datetime(2026, 11, 26, 9, 5, tzinfo=UTC),
            content_hash=uuid.uuid4().hex,
        )
        db.add_all([sensitive, normal])
        db.commit()
        sensitive_id = sensitive.id
        normal_id = normal.id

    # 1. 命中敏感拦截规则 -> 403 draft_blocked_by_rule，且 LLM 调用次数必须为 0
    r_blocked = client.post(
        f"/ai/messages/{sensitive_id}/draft-reply",
        headers=headers,
        json={"instruction": "回复收到"},
    )
    assert r_blocked.status_code == 403
    assert r_blocked.json()["error"]["code"] == "draft_blocked_by_rule"
    assert len(spy_llm.draft_calls) == 0

    # 2. 正常邮件拟稿 -> 200 返回推荐主题与草稿正文
    r_ok = client.post(
        f"/ai/messages/{normal_id}/draft-reply",
        headers=headers,
        json={"instruction": "确认准时参加"},
    )
    assert r_ok.status_code == 200
    data = r_ok.json()
    assert data["subject"] == "Re: 周五产品演示邀请"
    assert "确认准时参加" in data["body_text"]
    assert len(spy_llm.draft_calls) == 1

    # 3. 未配置 LLM API Key -> 400 llm_not_configured
    app.dependency_overrides[get_llm_client] = lambda: None
    r_nokey = client.post(
        f"/ai/messages/{normal_id}/draft-reply",
        headers=headers,
        json={},
    )
    assert r_nokey.status_code == 400
    assert r_nokey.json()["error"]["code"] == "llm_not_configured"

    # 4. Important 回归：账号关闭 ai_enabled=False 时禁止调用云端拟稿（返回 403）
    app.dependency_overrides[get_llm_client] = lambda: spy_llm
    with SF() as db:
        noai_acc = EmailAccount(
            workspace_id=ws_id,
            provider="imap_qq",
            email_address="noai@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=False,
        )
        db.add(noai_acc)
        db.flush()
        noai_msg = MailMessage(
            workspace_id=ws_id,
            account_id=noai_acc.id,
            remote_key="INBOX:1:503",
            subject="内部通知",
            sender="colleague@company.com",
            to_recipients=["noai@qq.com"],
            cc_recipients=[],
            body_text="请勿外发云端。",
            raw_mime_storage_key="raw/503.eml.zst",
            received_at=datetime(2026, 11, 26, 9, 10, tzinfo=UTC),
            content_hash=uuid.uuid4().hex,
        )
        db.add(noai_msg)
        db.commit()
        noai_msg_id = noai_msg.id

    r_disabled = client.post(
        f"/ai/messages/{noai_msg_id}/draft-reply",
        headers=headers,
        json={"instruction": "回复"},
    )
    assert r_disabled.status_code == 403
    assert r_disabled.json()["error"]["code"] == "account_ai_disabled"
    assert len(spy_llm.draft_calls) == 1


def test_draft_reply_rejects_trashed_message(draft_env):
    """安全红线：对回收站邮件调用回复拟稿接口必须返回 409 message_in_trash 且不调用云端 LLM。"""
    client, SF, spy_llm, ws_id, acc_id = draft_env
    tok = client.post(
        "/auth/token",
        data={"username": "owner@example.com", "password": "StrongPass123!"},
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {tok}"}

    with SF() as db:
        trashed_msg = MailMessage(
            workspace_id=ws_id,
            account_id=acc_id,
            remote_key="INBOX:1:599",
            subject="回收站中的合作咨询",
            sender="client@company.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="请问下周方便沟通合作细节吗？",
            raw_mime_storage_key="raw/599.eml.zst",
            received_at=datetime(2026, 11, 26, 10, 0, tzinfo=UTC),
            deleted_at=datetime(2026, 11, 26, 10, 30, tzinfo=UTC),
            deleted_reason="user_trash",
            content_hash=uuid.uuid4().hex,
        )
        db.add(trashed_msg)
        db.commit()
        trashed_id = trashed_msg.id

    resp = client.post(
        f"/ai/messages/{trashed_id}/draft-reply",
        headers=headers,
        json={"instruction": "礼貌回复"},
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "message_in_trash"
    assert len(spy_llm.draft_calls) == 0

