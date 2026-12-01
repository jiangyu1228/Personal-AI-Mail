from typing import Annotated
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Response, status
from sqlalchemy.orm import Session, sessionmaker

from app.ai.dependencies import get_ai_session_factory, get_llm_client
from app.ai.llm.client import LLMClient
from app.ai.schemas import (
    AIAnalysisOut,
    AIFilterRuleCreate,
    AIFilterRuleOut,
    AIFilterRuleUpdate,
    AnalyzePendingOut,
    ComposeDraftRequest,
    DraftReplyOut,
    DraftReplyRequest,
    ImportDefaultRulesOut,
)
from app.ai.service import (
    analyze_messages_batch,
    analyze_single_message,
    create_filter_rule,
    delete_filter_rule,
    generate_message_reply_draft,
    import_default_filter_rules,
    list_filter_rules,
    list_pending_message_ids,
    update_filter_rule,
)
from app.auth.dependencies import get_current_workspace
from app.core.database import get_db
from app.core.exceptions import RedactedValidationRoute
from app.models.identity import Workspace

router = APIRouter(prefix="/ai", tags=["ai"], route_class=RedactedValidationRoute)


@router.get("/rules", response_model=list[AIFilterRuleOut])
def list_ai_rules_endpoint(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> list[AIFilterRuleOut]:
    """查询当前工作区的全部本地 AI 拦截规则。"""
    rules = list_filter_rules(db, workspace_id=workspace.id)
    return [AIFilterRuleOut.model_validate(r) for r in rules]


@router.post(
    "/rules",
    response_model=AIFilterRuleOut,
    status_code=status.HTTP_201_CREATED,
)
def create_ai_rule_endpoint(
    body: AIFilterRuleCreate,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> AIFilterRuleOut:
    """新增本地 AI 敏感拦截规则。"""
    rule = create_filter_rule(db, workspace_id=workspace.id, payload=body)
    return AIFilterRuleOut.model_validate(rule)


@router.patch("/rules/{rule_id}", response_model=AIFilterRuleOut)
def update_ai_rule_endpoint(
    rule_id: uuid.UUID,
    body: AIFilterRuleUpdate,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> AIFilterRuleOut:
    """更新或启停本地 AI 敏感拦截规则。"""
    rule = update_filter_rule(
        db, workspace_id=workspace.id, rule_id=rule_id, payload=body
    )
    return AIFilterRuleOut.model_validate(rule)


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_ai_rule_endpoint(
    rule_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> Response:
    """删除本地 AI 敏感拦截规则。"""
    delete_filter_rule(db, workspace_id=workspace.id, rule_id=rule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/rules/import-defaults", response_model=ImportDefaultRulesOut)
def import_default_ai_rules_endpoint(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> ImportDefaultRulesOut:
    """幂等导入推荐的默认敏感拦截规则（验证码、动态密码、工资单、机密）。"""
    created_count, total_rules = import_default_filter_rules(
        db, workspace_id=workspace.id
    )
    return ImportDefaultRulesOut(
        created_count=created_count, total_rules=total_rules
    )


@router.post("/messages/{message_id}/analyze", response_model=AIAnalysisOut)
def analyze_message_endpoint(
    message_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_ai_session_factory)
    ],
    llm_client: Annotated[LLMClient | None, Depends(get_llm_client)],
) -> AIAnalysisOut:
    """手动触发单封邮件的 AI 分析或重新分析（严格遵循前置拦截与短事务）。"""
    workspace_id = workspace.id
    if db.in_transaction():
        db.commit()
    db.expunge_all()

    analysis = analyze_single_message(
        session_factory,
        workspace_id=workspace_id,
        message_id=message_id,
        llm_client=llm_client,
    )
    return AIAnalysisOut.model_validate(analysis)


@router.post("/analyze-pending", response_model=AnalyzePendingOut)
def analyze_pending_endpoint(
    background_tasks: BackgroundTasks,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_ai_session_factory)
    ],
    llm_client: Annotated[LLMClient | None, Depends(get_llm_client)],
    include_failed: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    background: bool = Query(default=True),
) -> AnalyzePendingOut:
    """批量补跑当前工作区内未分析（或失败）的邮件。"""
    workspace_id = workspace.id
    message_ids = list_pending_message_ids(
        db,
        workspace_id=workspace_id,
        include_failed=include_failed,
        limit=limit,
    )
    if db.in_transaction():
        db.commit()
    db.expunge_all()

    if message_ids:
        if background:
            background_tasks.add_task(
                analyze_messages_batch,
                session_factory,
                workspace_id=workspace_id,
                message_ids=message_ids,
                llm_client=llm_client,
            )
        else:
            analyze_messages_batch(
                session_factory,
                workspace_id=workspace_id,
                message_ids=message_ids,
                llm_client=llm_client,
            )

    return AnalyzePendingOut(
        queued_count=len(message_ids), background=background
    )


@router.post("/drafts/compose", response_model=DraftReplyOut)
def compose_draft_endpoint(
    body: ComposeDraftRequest,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_ai_session_factory)],
    llm_client: Annotated[LLMClient | None, Depends(get_llm_client)],
) -> DraftReplyOut:
    """生成可编辑的候选稿，在外部请求前结束鉴权事务。"""
    workspace_id = workspace.id
    if db.in_transaction():
        db.commit()
    db.expunge_all()
    draft = generate_message_reply_draft(
        session_factory, workspace_id=workspace_id, message_id=body.reply_to_message_id,
        account_id=body.account_id, instruction=body.instruction, compose=body, llm_client=llm_client,
    )
    return DraftReplyOut(subject=draft.subject, body_text=draft.body_text, model_name=draft.model_name)


@router.post("/messages/{message_id}/draft-reply", response_model=DraftReplyOut)
def draft_reply_endpoint(
    message_id: uuid.UUID,
    body: DraftReplyRequest,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_ai_session_factory)
    ],
    llm_client: Annotated[LLMClient | None, Depends(get_llm_client)],
) -> DraftReplyOut:
    """结合指定邮件上下文生成 AI 回复草稿（不直接发送，敏感邮件由本地规则拦截）。"""
    workspace_id = workspace.id
    if db.in_transaction():
        db.commit()
    db.expunge_all()

    draft = generate_message_reply_draft(
        session_factory,
        workspace_id=workspace_id,
        message_id=message_id,
        llm_client=llm_client,
        instruction=body.instruction,
    )
    return DraftReplyOut(
        subject=draft.subject,
        body_text=draft.body_text,
        model_name=draft.model_name,
    )
