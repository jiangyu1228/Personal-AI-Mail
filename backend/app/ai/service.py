"""AI 拦截规则管理与云端邮件分析流水线服务。

核心约束：
1. 所有规则与分析读写均严格限制 workspace_id；
2. 组装 Prompt 前必经本地 evaluate_filter_rules 前置拦截，命中即标记 blocked_by_rule 且不调用 LLM；
3. 等待外部 LLM 响应期间绝不持有数据库事务，采用「读短事务 -> 外部 I/O -> 写短事务」模式。
"""

from collections.abc import Sequence
from dataclasses import dataclass
import logging
import uuid

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.ai.llm.client import LLMClient, LLMDraftResult
from app.ai.rules.matcher import RuleCandidate, evaluate_filter_rules
from app.ai.schemas import AIFilterRuleCreate, AIFilterRuleUpdate, ComposeDraftRequest
from app.core.events import publish_workspace_event
from app.core.exceptions import AppError, NotFoundError
from app.models.ai_approval import AIAnalysis, AIFilterRule
from app.models.identity import EmailAccount, Workspace, utc_now
from app.models.mail import MailMessage
from app.shared.constants import AI_CATEGORIES, DEFAULT_AI_FILTER_RULES

logger = logging.getLogger("app.ai")

BLOCKED_SUMMARY_TEXT = "已由本地安全规则拦截，未发送至云端模型"
MISSING_LLM_KEY_SUMMARY = "未配置云端 LLM API Key，暂无法自动分析"
FAILED_LLM_SUMMARY = "云端模型分析失败，请稍后重试"


@dataclass(frozen=True)
class _MailSnapshot:
    message_id: uuid.UUID
    sender: str
    subject: str
    body_text: str
    received_at_iso: str


def list_filter_rules(
    db: Session, *, workspace_id: uuid.UUID
) -> list[AIFilterRule]:
    """列出工作区内的全部 AI 敏感拦截规则。"""
    stmt = (
        select(AIFilterRule)
        .where(AIFilterRule.workspace_id == workspace_id)
        .order_by(AIFilterRule.created_at.asc())
    )
    return list(db.scalars(stmt))


def create_filter_rule(
    db: Session, *, workspace_id: uuid.UUID, payload: AIFilterRuleCreate
) -> AIFilterRule:
    """在指定工作区内创建一条本地敏感拦截规则。"""
    rule = AIFilterRule(
        workspace_id=workspace_id,
        rule_type=payload.rule_type,
        pattern=payload.pattern,
        description=payload.description.strip() if payload.description else None,
        is_enabled=payload.is_enabled,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    return rule


def update_filter_rule(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    rule_id: uuid.UUID,
    payload: AIFilterRuleUpdate,
) -> AIFilterRule:
    """更新指定工作区内的敏感拦截规则。"""
    rule = db.scalar(
        select(AIFilterRule).where(
            AIFilterRule.id == rule_id,
            AIFilterRule.workspace_id == workspace_id,
        )
    )
    if rule is None:
        raise NotFoundError("拦截规则不存在")

    if payload.rule_type is not None:
        rule.rule_type = payload.rule_type
    if payload.pattern is not None:
        rule.pattern = payload.pattern
    if payload.description is not None:
        rule.description = payload.description.strip() or None
    if payload.is_enabled is not None:
        rule.is_enabled = payload.is_enabled

    db.commit()
    db.refresh(rule)
    return rule


def delete_filter_rule(
    db: Session, *, workspace_id: uuid.UUID, rule_id: uuid.UUID
) -> None:
    """删除指定工作区内的敏感拦截规则。"""
    rule = db.scalar(
        select(AIFilterRule).where(
            AIFilterRule.id == rule_id,
            AIFilterRule.workspace_id == workspace_id,
        )
    )
    if rule is None:
        raise NotFoundError("拦截规则不存在")
    db.delete(rule)
    db.commit()


def _seed_missing_default_rules(
    db: Session, *, workspace_id: uuid.UUID
) -> tuple[int, int]:
    """向工作区补充缺失的推荐默认敏感拦截规则（仅暂存至当前会话，不自动提交事务）。"""
    existing_rules = list_filter_rules(db, workspace_id=workspace_id)
    existing_keys = {
        (r.rule_type, r.pattern.strip().lower()) for r in existing_rules
    }

    created_count = 0
    for item in DEFAULT_AI_FILTER_RULES:
        key = (item["rule_type"], item["pattern"].strip().lower())
        if key in existing_keys:
            continue
        db.add(
            AIFilterRule(
                workspace_id=workspace_id,
                rule_type=item["rule_type"],
                pattern=item["pattern"],
                description=item.get("description"),
                is_enabled=True,
            )
        )
        existing_keys.add(key)
        created_count += 1

    return created_count, len(existing_keys)


def ensure_default_filter_rules_initialized(
    db: Session, *, workspace_id: uuid.UUID, commit: bool = True
) -> int:
    """一次性原子初始化工作区默认敏感拦截规则；若已初始化或已存在规则记录则跳过补灌，不覆盖用户配置。

    使用条件 UPDATE（CAS）抢占初始化权，在 PostgreSQL 并发首次请求下避免重复灌入默认规则。
    """
    res = db.execute(
        update(Workspace)
        .where(
            Workspace.id == workspace_id,
            Workspace.default_ai_rules_initialized.is_(False),
        )
        .values(default_ai_rules_initialized=True)
    )
    if (res.rowcount or 0) == 0:
        return 0

    existing_rules = list_filter_rules(db, workspace_id=workspace_id)
    if existing_rules:
        if commit:
            db.commit()
        else:
            db.flush()
        return 0

    created_count, _ = _seed_missing_default_rules(db, workspace_id=workspace_id)
    if commit:
        db.commit()
    else:
        db.flush()
    return created_count


def import_default_filter_rules(
    db: Session, *, workspace_id: uuid.UUID
) -> tuple[int, int]:
    """幂等导入推荐的默认敏感拦截规则（按 rule_type + 小写 pattern 去重），并标记工作区已初始化。"""
    created_count, total_count = _seed_missing_default_rules(
        db, workspace_id=workspace_id
    )
    workspace = db.get(Workspace, workspace_id)
    flag_updated = False
    if workspace is not None and not workspace.default_ai_rules_initialized:
        workspace.default_ai_rules_initialized = True
        flag_updated = True

    if created_count > 0 or flag_updated:
        db.commit()

    return created_count, total_count


def list_pending_message_ids(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    include_failed: bool = False,
    limit: int = 50,
) -> list[uuid.UUID]:
    """查询工作区内开启 AI 的账号下尚未完成分析（或失败待补跑）的邮件 ID 列表。"""
    safe_limit = max(1, min(limit, 200))
    status_cond = (
        or_(AIAnalysis.id.is_(None), AIAnalysis.status.in_(("pending", "failed")))
        if include_failed
        else or_(AIAnalysis.id.is_(None), AIAnalysis.status == "pending")
    )
    stmt = (
        select(MailMessage.id)
        .join(
            EmailAccount,
            (EmailAccount.id == MailMessage.account_id)
            & (EmailAccount.workspace_id == workspace_id),
        )
        .outerjoin(
            AIAnalysis,
            (AIAnalysis.message_id == MailMessage.id)
            & (AIAnalysis.workspace_id == workspace_id),
        )
        .where(
            MailMessage.workspace_id == workspace_id,
            MailMessage.deleted_at.is_(None),
            EmailAccount.ai_enabled.is_(True),
            status_cond,
        )
        .order_by(MailMessage.received_at.desc())
        .limit(safe_limit)
    )
    return list(db.scalars(stmt))


def _upsert_analysis(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    message_id: uuid.UUID,
    status: str,
    category: str | None,
    summary: str | None,
    action_items: list[dict[str, str | None]],
    model_name: str | None,
) -> AIAnalysis:
    """幂等写入或更新单封邮件的分析结果（并发插入冲突时自动回滚转为更新）。"""
    record = db.scalar(
        select(AIAnalysis).where(
            AIAnalysis.message_id == message_id,
            AIAnalysis.workspace_id == workspace_id,
        )
    )
    now = utc_now()
    if record is None:
        record = AIAnalysis(
            workspace_id=workspace_id,
            message_id=message_id,
            category=category,
            summary=summary,
            action_items=action_items,
            model_name=model_name,
            status=status,
            created_at=now,
            updated_at=now,
        )
        db.add(record)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            existing = db.scalar(
                select(AIAnalysis).where(
                    AIAnalysis.message_id == message_id,
                    AIAnalysis.workspace_id == workspace_id,
                )
            )
            if existing is None:
                raise
            existing.category = category
            existing.summary = summary
            existing.action_items = action_items
            existing.model_name = model_name
            existing.status = status
            existing.updated_at = now
            db.commit()
            db.refresh(existing)
            return existing
    else:
        record.category = category
        record.summary = summary
        record.action_items = action_items
        record.model_name = model_name
        record.status = status
        record.updated_at = now
        db.commit()

    db.refresh(record)
    return record


def _save_analysis(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    message_id: uuid.UUID,
    status: str,
    category: str | None,
    summary: str,
    action_items: list[dict[str, str | None]],
    model_name: str | None,
) -> AIAnalysis:
    """提交分析结果并在归还连接后通知前端，只发布预定义分类与状态。"""
    with session_factory() as db:
        record = _upsert_analysis(
            db,
            workspace_id=workspace_id,
            message_id=message_id,
            status=status,
            category=category,
            summary=summary,
            action_items=action_items,
            model_name=model_name,
        )
    publish_workspace_event(
        workspace_id,
        "ai.analyzed",
        {
            "message_id": str(message_id),
            "status": status,
            "category": category if category in AI_CATEGORIES else None,
        },
    )
    return record


def analyze_single_message(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    message_id: uuid.UUID,
    llm_client: LLMClient | None,
) -> AIAnalysis:
    """分析单封邮件：短事务读数据 -> 本地前置拦截 -> 云端 LLM -> 短事务写回。"""
    # 短事务 1：读取邮件内容快照与启用的拦截规则，随后立即释放数据库连接
    with session_factory() as db:
        msg = db.scalar(
            select(MailMessage).where(
                MailMessage.id == message_id,
                MailMessage.workspace_id == workspace_id,
            )
        )
        if msg is None:
            raise NotFoundError("邮件不存在")
        if msg.deleted_at is not None:
            raise AppError(
                "回收站邮件不可进行云端 AI 分析或拟稿，请先恢复后再操作",
                code="message_in_trash",
                status_code=409,
            )

        account = db.scalar(
            select(EmailAccount).where(
                EmailAccount.id == msg.account_id,
                EmailAccount.workspace_id == workspace_id,
            )
        )
        if account is not None and not account.ai_enabled:
            raise AppError(
                "该邮箱账号已关闭云端 AI 功能，禁止外发邮件正文至云端模型",
                code="account_ai_disabled",
                status_code=403,
            )

        snapshot = _MailSnapshot(
            message_id=msg.id,
            sender=msg.sender,
            subject=msg.subject,
            body_text=msg.body_text,
            received_at_iso=msg.received_at.isoformat(),
        )
        ensure_default_filter_rules_initialized(
            db, workspace_id=workspace_id, commit=True
        )

        db_rules = list(
            db.scalars(
                select(AIFilterRule)
                .where(
                    AIFilterRule.workspace_id == workspace_id,
                    AIFilterRule.is_enabled.is_(True),
                )
                .order_by(AIFilterRule.created_at.asc())
            )
        )
        rule_candidates = [
            RuleCandidate(
                id=r.id,
                rule_type=r.rule_type,
                pattern=r.pattern,
                is_enabled=r.is_enabled,
                description=r.description,
            )
            for r in db_rules
        ]

    # 本地前置拦截网关（不持有 DB 事务，命中则严禁调用云端 LLM）
    match_res = evaluate_filter_rules(
        sender=snapshot.sender,
        subject=snapshot.subject,
        body_text=snapshot.body_text,
        rules=rule_candidates,
    )
    if match_res.blocked:
        logger.info(
            "AI analysis blocked by local rule message_id=%s rule_id=%s rule_type=%s",
            message_id,
            match_res.rule_id,
            match_res.rule_type,
        )
        return _save_analysis(
            session_factory,
            workspace_id=workspace_id,
            message_id=message_id,
            status="blocked_by_rule",
            category=None,
            summary=BLOCKED_SUMMARY_TEXT,
            action_items=[],
            model_name="local_rule_engine",
        )

    # 未命中拦截规则：检查是否配置云端 LLM 客户端
    if llm_client is None:
        logger.info(
            "AI analysis skipped (no LLM API key) message_id=%s", message_id
        )
        return _save_analysis(
            session_factory,
            workspace_id=workspace_id,
            message_id=message_id,
            status="failed",
            category=None,
            summary=MISSING_LLM_KEY_SUMMARY,
            action_items=[],
            model_name=None,
        )

    # 外部网络 I/O（不持有 DB 事务）
    try:
        llm_res = llm_client.analyze_email(
            sender=snapshot.sender,
            subject=snapshot.subject,
            received_at_iso=snapshot.received_at_iso,
            body_text=snapshot.body_text,
        )
    except Exception as exc:
        err_code = getattr(exc, "code", "llm_unexpected_error")
        logger.warning(
            "AI analysis failed message_id=%s error_code=%s",
            message_id,
            err_code,
        )
        return _save_analysis(
            session_factory,
            workspace_id=workspace_id,
            message_id=message_id,
            status="failed",
            category=None,
            summary=FAILED_LLM_SUMMARY,
            action_items=[],
            model_name=None,
        )

    # 短事务 2：写回结构化分析结果
    return _save_analysis(
        session_factory,
        workspace_id=workspace_id,
        message_id=message_id,
        status="completed",
        category=llm_res.category,
        summary=llm_res.summary,
        action_items=llm_res.action_items,
        model_name=llm_res.model_name,
    )


def analyze_messages_batch(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    message_ids: Sequence[uuid.UUID],
    llm_client: LLMClient | None,
) -> int:
    """批量顺序分析多封邮件，单封异常隔离不中断整批任务，回收站邮件静默跳过。"""
    processed = 0
    for msg_id in message_ids:
        try:
            analyze_single_message(
                session_factory,
                workspace_id=workspace_id,
                message_id=msg_id,
                llm_client=llm_client,
            )
            processed += 1
        except NotFoundError:
            continue
        except AppError as exc:
            if exc.code == "message_in_trash":
                continue
            logger.warning(
                "Unexpected error in batch AI analysis message_id=%s error_code=%s",
                msg_id,
                exc.code,
            )
        except Exception:
            logger.warning(
                "Unexpected error in batch AI analysis message_id=%s", msg_id
            )
    return processed


def generate_message_reply_draft(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    message_id: uuid.UUID | None,
    account_id: uuid.UUID | None = None,
    compose: ComposeDraftRequest | None = None,
    llm_client: LLMClient | None,
    instruction: str | None = None,
) -> LLMDraftResult:
    """基于原邮件上下文生成回复草稿（必过本地前置敏感拦截，且在释放 DB 会话后请求 LLM）。"""
    with session_factory() as db:
        msg = None
        if message_id is not None:
            query = select(MailMessage).where(MailMessage.id == message_id, MailMessage.workspace_id == workspace_id)
            if account_id is not None:
                query = query.where(MailMessage.account_id == account_id)
            msg = db.scalar(query)
            if msg is None:
                raise NotFoundError("邮件不存在")
            account_id = msg.account_id
        if msg is not None and msg.deleted_at is not None:
            raise AppError(
                "回收站邮件不可进行云端 AI 分析或拟稿，请先恢复后再操作",
                code="message_in_trash",
                status_code=409,
            )

        account = db.scalar(
            select(EmailAccount).where(
                EmailAccount.id == account_id,
                EmailAccount.workspace_id == workspace_id,
            )
        )
        if account is None:
            raise NotFoundError("邮箱账号不存在")
        if not account.ai_enabled:
            raise AppError(
                "该邮箱账号已关闭云端 AI 功能，禁止外发邮件正文至云端模型",
                code="account_ai_disabled",
                status_code=403,
            )

        snapshot = _MailSnapshot(
            message_id=msg.id,
            sender=msg.sender,
            subject=msg.subject,
            body_text=msg.body_text,
            received_at_iso=msg.received_at.isoformat(),
        ) if msg is not None else None
        try:
            ensure_default_filter_rules_initialized(
                db, workspace_id=workspace_id, commit=True
            )
            db_rules = list(
                db.scalars(
                    select(AIFilterRule)
                    .where(
                        AIFilterRule.workspace_id == workspace_id,
                        AIFilterRule.is_enabled.is_(True),
                    )
                    .order_by(AIFilterRule.created_at.asc())
                )
            )
        except SQLAlchemyError as exc:
            raise AppError("读取本地规则失败", code="filter_rules_unavailable", status_code=503) from exc
        rule_candidates = [
            RuleCandidate(
                id=r.id,
                rule_type=r.rule_type,
                pattern=r.pattern,
                is_enabled=r.is_enabled,
                description=r.description,
            )
            for r in db_rules
        ]

    # 本地前置安全拦截：命中规则禁止将敏感邮件正文外发给云端模型拟稿
    edited = compose.draft if compose else None
    match_res = evaluate_filter_rules(
        sender=snapshot.sender if snapshot else "",
        subject=snapshot.subject if snapshot else "",
        body_text=snapshot.body_text if snapshot else "",
        rules=rule_candidates,
        additional_keyword_texts=(instruction or "", edited.subject if edited else "", edited.body_text if edited else ""),
    )
    if match_res.blocked:
        logger.info(
            "AI reply draft blocked by local rule message_id=%s rule_id=%s",
            message_id,
            match_res.rule_id,
        )
        raise AppError(
            "该邮件命中本地安全拦截规则，禁止发送正文至云端生成草稿，请手动编写回复",
            code="draft_blocked_by_rule",
            status_code=403,
        )

    if llm_client is None:
        raise AppError(
            "服务端尚未配置云端 LLM API Key，暂无法使用 AI 拟稿，请手动编写回复",
            code="llm_not_configured",
            status_code=400,
        )

    if compose:
        source = {"sender": snapshot.sender, "subject": snapshot.subject, "body": snapshot.body_text} if snapshot else None
        return llm_client.compose_draft(instruction=compose.instruction, language=compose.language, source=source,
                                        edited=edited.model_dump() if edited else None)
    assert snapshot is not None
    return llm_client.generate_reply_draft(
        sender=snapshot.sender if snapshot else "",
        subject=snapshot.subject if snapshot else "",
        received_at_iso=snapshot.received_at_iso,
        body_text=snapshot.body_text if snapshot else "",
        instruction=instruction,
    )
