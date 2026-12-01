from collections.abc import Generator
from datetime import UTC, datetime
import json
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import OperationalError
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
from app.models.ai_approval import AIFilterRule, Approval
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


@pytest.fixture
def draft_headers(draft_env):
    """取得合成工作区的登录请求头。"""
    client = draft_env[0]
    response = client.post(
        "/auth/token",
        data={"username": "owner@example.com", "password": "StrongPass123!"},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _add_draft_source(db, workspace_id, account_id, **fields) -> uuid.UUID:
    """写入一封可用于拟稿的合成原信，允许用例指定敏感字段或回收站状态。"""
    values = {
        "subject": "演示排期",
        "body_text": "请确认周五的演示时间。",
        "sender": "Demo <partner@example.test>",
        "to_recipients": ["original-recipient@example.test"],
        "raw_mime_storage_key": "raw/fixture-only.eml.zst",
    }
    message = MailMessage(
        workspace_id=workspace_id,
        account_id=account_id,
        remote_key=uuid.uuid4().hex,
        received_at=datetime(2026, 11, 26, 9, 0, tzinfo=UTC),
        content_hash=uuid.uuid4().hex,
        **(values | fields),
    )
    db.add(message)
    db.flush()
    return message.id


def _use_draft_transport(handler):
    """让请求走真实拟稿协议和清洗器，仅替换外部 HTTP 传输。"""
    model = OpenAICompatibleLLMClient(
        base_url="https://model.example.test/v1",
        api_key="fixture-only",
        model="fixture-model",
        transport=httpx.MockTransport(handler),
    )
    app.dependency_overrides[get_llm_client] = lambda: model


def _model_response(content):
    """构造模型协议响应，保留原始字符串以测试无效 JSON。"""
    if not isinstance(content, str):
        content = json.dumps(content, ensure_ascii=False)
    return httpx.Response(200, json={
        "model": "fixture-model",
        "choices": [{"message": {"content": content}}],
    })


@pytest.fixture
def draft_http_calls(draft_env):
    """记录实际出站消息，并检查鉴权和业务读库事务在 HTTP 传输前均已释放。"""
    sessions = draft_env[1]
    transactions = set()
    calls = []

    @event.listens_for(sessions, "after_begin")
    def track_begin(session, transaction, connection):
        transactions.add(transaction)

    @event.listens_for(sessions, "after_transaction_end")
    def track_end(session, transaction):
        transactions.discard(transaction)

    def respond(request):
        assert not transactions
        calls.append(json.loads(request.content)["messages"])
        return _model_response({
            "subject": "  Demo\r\nschedule  ",
            "body_text": "  First paragraph.\n\nSecond paragraph.  ",
            "to": ["model-chosen@example.test"],
            "cc": ["model-copy@example.test"],
            "model_name": "model-chosen-name",
        })

    _use_draft_transport(respond)
    return calls


def test_legacy_reply_blocks_sensitive_instruction(draft_env, draft_headers):
    client, sessions, spy, workspace_id, account_id = draft_env
    with sessions.begin() as db:
        message_id = _add_draft_source(db, workspace_id, account_id)

    response = client.post(
        f"/ai/messages/{message_id}/draft-reply",
        headers=draft_headers,
        json={"instruction": "请回复并附上动态密码"},
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "draft_blocked_by_rule"
    assert spy.draft_calls == []


def test_legacy_reply_requires_source_account_in_workspace(draft_env, draft_headers):
    client, sessions, spy, workspace_id, _ = draft_env
    with sessions.begin() as db:
        other = Workspace(name="Other", slug="other")
        db.add(other)
        db.flush()
        account = EmailAccount(workspace_id=other.id, email_address="other@example.test")
        db.add(account)
        db.flush()
        message_id = _add_draft_source(db, workspace_id, account.id)

    response = client.post(
        f"/ai/messages/{message_id}/draft-reply", headers=draft_headers, json={}
    )

    assert response.status_code == 404
    assert spy.draft_calls == []


@pytest.mark.parametrize(("language", "revise", "reply"), [
    ("en-US", False, False),
    ("zh-CN", True, False),
    ("en-US", False, True),
    (None, True, True),
], ids=["new", "revise", "reply", "revise-reply"])
def test_compose_returns_clean_candidate_and_sends_only_selected_context(
    draft_env, draft_headers, draft_http_calls, language, revise, reply,
):
    client, sessions, _, workspace_id, account_id = draft_env
    with sessions.begin() as db:
        message_id = _add_draft_source(db, workspace_id, account_id)
        _add_draft_source(db, workspace_id, account_id, body_text="unselected-source")

    payload = {"account_id": str(account_id), "instruction": "请写得简短一些"}
    if language:
        payload["language"] = language
    if revise:
        payload["draft"] = {"subject": "人工编辑的主题", "body_text": "手工保留的段落"}
    if reply:
        payload["reply_to_message_id"] = str(message_id)
    elif not revise:
        payload["reply_to_message_id"] = None

    response = client.post("/ai/drafts/compose", headers=draft_headers, json=payload)

    assert response.status_code == 200
    assert response.json() == {
        "subject": "Demo schedule",
        "body_text": "First paragraph.\n\nSecond paragraph.",
        "model_name": "fixture-model",
    }
    assert len(draft_http_calls) == 1
    sent = "\n".join(message["content"] for message in draft_http_calls[0])
    assert "请写得简短一些" in sent
    if language:
        assert language in sent
    for original in ("演示排期", "请确认周五的演示时间。", "partner@example.test"):
        assert (original in sent) == reply
    for edited in ("人工编辑的主题", "手工保留的段落"):
        assert (edited in sent) == revise
    for local_only in ("original-recipient@example.test", "fixture-only.eml", "unselected-source",
                       str(message_id), str(account_id)):
        assert local_only not in sent
    with sessions() as db:
        assert db.scalar(select(Approval.id)) is None
        assert db.get(MailMessage, message_id).subject == "演示排期"


@pytest.mark.parametrize(("source", "fields"), [
    (None, {"instruction": "请说明验证码"}),
    (None, {"draft": {"subject": "机密事项", "body_text": "公开正文"}}),
    (None, {"draft": {"subject": "公开主题", "body_text": "A" * 9000 + "工资单"}}),
    ({"sender": "Demo <blocked@example.test>"}, {}),
    ({"sender": "Demo <person@sub.private.test>"}, {}),
    ({"subject": "动态密码"}, {}),
    ({"body_text": "A" * 9000 + "机密"}, {}),
    ({}, {"instruction": "请加入验证码"}),
    ({}, {"draft": {"subject": "继续回复", "body_text": "这段涉及工资单"}}),
], ids=["instruction", "draft-subject", "draft-tail", "sender", "domain", "source-subject",
        "source-tail", "reply-instruction", "reply-edits"])
def test_compose_filters_every_outbound_field_before_http(
    draft_env, draft_headers, draft_http_calls, source, fields,
):
    client, sessions, _, workspace_id, account_id = draft_env
    payload = {"account_id": str(account_id), "instruction": "请回复", **fields}
    with sessions.begin() as db:
        db.add_all([
            AIFilterRule(workspace_id=workspace_id, rule_type="sender_blacklist",
                         pattern="blocked@example.test"),
            AIFilterRule(workspace_id=workspace_id, rule_type="domain_blacklist",
                         pattern="private.test"),
        ])
        if source is not None:
            payload["reply_to_message_id"] = str(
                _add_draft_source(db, workspace_id, account_id, **source)
            )

    response = client.post("/ai/drafts/compose", headers=draft_headers, json=payload)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "draft_blocked_by_rule"
    assert draft_http_calls == []


def test_compose_applies_only_enabled_workspace_rules_and_respects_rule_type(
    draft_env, draft_headers, draft_http_calls,
):
    client, sessions, _, workspace_id, account_id = draft_env
    with sessions.begin() as db:
        other = Workspace(name="Other", slug="other")
        db.add(other)
        db.flush()
        db.add_all([
            AIFilterRule(workspace_id=other.id, rule_type="keyword_block", pattern="cloud"),
            AIFilterRule(workspace_id=workspace_id, rule_type="keyword_block",
                         pattern="cloud", is_enabled=False),
            AIFilterRule(workspace_id=workspace_id, rule_type="domain_blacklist",
                         pattern="example.test"),
        ])

    response = client.post("/ai/drafts/compose", headers=draft_headers, json={
        "account_id": str(account_id), "instruction": "About cloud for user@example.test",
    })

    assert response.status_code == 200
    assert len(draft_http_calls) == 1


def test_compose_checks_membership_account_and_reply_source_before_http(
    draft_env, draft_headers, draft_http_calls,
):
    client, sessions, _, workspace_id, account_id = draft_env
    with sessions.begin() as db:
        other = Workspace(name="Other", slug="other")
        db.add(other)
        db.flush()
        foreign = EmailAccount(workspace_id=other.id, email_address="foreign@example.test")
        second = EmailAccount(workspace_id=workspace_id, email_address="second@example.test")
        disabled = EmailAccount(workspace_id=workspace_id, email_address="off@example.test",
                                ai_enabled=False)
        db.add_all([foreign, second, disabled])
        db.flush()
        foreign_id, disabled_id, foreign_ws = foreign.id, disabled.id, other.id
        foreign_mail = _add_draft_source(db, other.id, foreign.id)
        wrong_workspace_mail = _add_draft_source(db, other.id, account_id)
        second_mail = _add_draft_source(db, workspace_id, second.id)
        disabled_mail = _add_draft_source(db, workspace_id, disabled.id)
        trashed = _add_draft_source(db, workspace_id, account_id, deleted_at=datetime.now(UTC))

    cases = [
        ({}, account_id, None, 401, "unauthorized"),
        (draft_headers | {"X-Workspace-Id": str(foreign_ws)}, foreign_id, None, 403,
         "workspace_access_denied"),
        (draft_headers, foreign_id, None, 404, "not_found"),
        (draft_headers, uuid.uuid4(), None, 404, "not_found"),
        (draft_headers, disabled_id, None, 403, "account_ai_disabled"),
        (draft_headers, disabled_id, disabled_mail, 403, "account_ai_disabled"),
        (draft_headers, account_id, foreign_mail, 404, "not_found"),
        (draft_headers, account_id, wrong_workspace_mail, 404, "not_found"),
        (draft_headers, account_id, second_mail, 404, "not_found"),
        (draft_headers, account_id, uuid.uuid4(), 404, "not_found"),
        (draft_headers, account_id, trashed, 409, "message_in_trash"),
    ]
    for headers, account, source, status, code in cases:
        response = client.post("/ai/drafts/compose", headers=headers, json={
            "account_id": str(account), "instruction": "起草",
            "reply_to_message_id": str(source) if source else None,
        })
        assert response.status_code == status
        assert response.json()["error"]["code"] == code
    assert draft_http_calls == []


def test_compose_rejects_invalid_input_without_echo_or_http(
    draft_env, draft_headers, draft_http_calls,
):
    client, _, _, _, account_id = draft_env
    valid = {"account_id": str(account_id), "instruction": "fixture-private-text"}
    for payload in (
        {"instruction": valid["instruction"]}, {"account_id": str(account_id)},
        valid | {"instruction": " \n "}, valid | {"language": "fr-FR"},
        valid | {"language": None}, valid | {"draft": None},
        valid | {"draft": {"subject": "fixture-private-text"}},
        valid | {"draft": {"subject": "", "body_text": ["fixture-private-text"]}},
        valid | {"reply_to_message_id": "fixture-private-text"},
        valid | {"to": ["fixture-private-text"]},
    ):
        response = client.post("/ai/drafts/compose", headers=draft_headers, json=payload)
        assert response.status_code == 422
        assert "fixture-private-text" not in response.text
    assert draft_http_calls == []


def test_draft_rule_read_failure_is_closed_for_both_endpoints(
    draft_env, draft_headers, draft_http_calls,
):
    client, sessions, _, workspace_id, account_id = draft_env
    with sessions.begin() as db:
        message_id = _add_draft_source(db, workspace_id, account_id)
        engine = db.get_bind()

    @event.listens_for(engine, "before_cursor_execute")
    def fail_read(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT") and "ai_filter_rules" in statement:
            raise OperationalError("fixture-private-text", {}, RuntimeError())

    try:
        for path, fields in (
            ("/ai/drafts/compose", {"account_id": str(account_id)}),
            (f"/ai/messages/{message_id}/draft-reply", {}),
        ):
            response = client.post(path, headers=draft_headers,
                                   json={"instruction": "fixture-private-text", **fields})
            assert response.status_code == 503
            assert "fixture-private-text" not in response.text
            assert draft_http_calls == []
    finally:
        event.remove(engine, "before_cursor_execute", fail_read)


@pytest.mark.parametrize(("output", "code"), [
    (None, "llm_timeout"),
    ("invalid JSON", "llm_invalid_output"),
    ({"subject": "Demo", "body_text": {"text": "wrong type"}}, "llm_invalid_output"),
    ({"subject": ["Demo"], "body_text": "Text"}, "llm_invalid_output"),
    ({"subject": "", "body_text": "Text"}, "llm_invalid_output"),
    ({"subject": "Demo", "body_text": "  "}, "llm_invalid_output"),
], ids=["timeout", "invalid-json", "invalid-body", "invalid-subject", "empty-subject", "empty-body"])
def test_compose_reports_model_failures(draft_env, draft_headers, output, code):
    client, _, _, _, account_id = draft_env

    def respond(request):
        if output is None:
            raise httpx.ReadTimeout("fixture-private-text", request=request)
        return _model_response(output)

    _use_draft_transport(respond)
    response = client.post("/ai/drafts/compose", headers=draft_headers, json={
        "account_id": str(account_id), "instruction": "fixture-private-text",
    })

    assert response.status_code == 502
    assert response.json()["error"]["code"] == code
    assert "fixture-private-text" not in response.text


def test_compose_reports_unconfigured_model(draft_env, draft_headers):
    client, _, _, _, account_id = draft_env
    app.dependency_overrides[get_llm_client] = lambda: None
    response = client.post("/ai/drafts/compose", headers=draft_headers, json={
        "account_id": str(account_id), "instruction": "起草",
    })
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "llm_not_configured"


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


def test_draft_reply_auto_seeds_default_rules_for_legacy_uninitialized_workspace(
    draft_env,
):
    """回归验证：存量 M0-M4 未初始化规则工作区直接调用拟稿时自动补灌默认规则并拦截敏感邮件。"""
    from app.ai.service import generate_message_reply_draft, list_filter_rules
    from app.core.exceptions import AppError

    _, SF, spy_llm, _, _ = draft_env

    with SF() as db:
        legacy_ws = Workspace(name="LegacyDraft", slug="legacy-draft")
        db.add(legacy_ws)
        db.flush()
        legacy_acc = EmailAccount(
            workspace_id=legacy_ws.id,
            provider="imap_qq",
            email_address="legacy_draft@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=True,
        )
        db.add(legacy_acc)
        db.flush()
        otp_msg = MailMessage(
            workspace_id=legacy_ws.id,
            account_id=legacy_acc.id,
            remote_key="INBOX:1:699",
            subject="安全动态密码通知",
            sender="security@bank.com",
            to_recipients=["legacy_draft@qq.com"],
            cc_recipients=[],
            body_text="您的动态密码为 667788，请勿泄露。",
            raw_mime_storage_key="raw/699.eml.zst",
            received_at=datetime(2026, 11, 26, 11, 0, tzinfo=UTC),
            content_hash=uuid.uuid4().hex,
        )
        db.add(otp_msg)
        db.commit()
        assert legacy_ws.default_ai_rules_initialized is False
        legacy_ws_id = legacy_ws.id
        otp_msg_id = otp_msg.id

    with pytest.raises(AppError) as exc_info:
        generate_message_reply_draft(
            SF,
            workspace_id=legacy_ws_id,
            message_id=otp_msg_id,
            llm_client=spy_llm,
            instruction="回复收到",
        )
    assert exc_info.value.code == "draft_blocked_by_rule"
    assert exc_info.value.status_code == 403
    assert len(spy_llm.draft_calls) == 0

    with SF() as db:
        ws_after = db.get(Workspace, legacy_ws_id)
        assert ws_after is not None
        assert ws_after.default_ai_rules_initialized is True
        assert len(list_filter_rules(db, workspace_id=legacy_ws_id)) == 4


