from datetime import UTC, datetime
import hashlib
import re
import uuid

from sqlalchemy import and_, case, exists, func, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.core.exceptions import AppError, NotFoundError
from app.mail.schemas import (
    AccountMailStatOut,
    AttachmentOut,
    BatchMailActionOut,
    BatchMailActionRequest,
    MailMatchExcerptOut,
    MailMatchSource,
    MailMessageDetailOut,
    MailMessageListItemOut,
    MailMessagePageOut,
    MailSearchMode,
    MailSearchScope,
    MailSortBy,
    MailStatsOut,
    UpdateMailFlagsRequest,
)
from app.mail.semantic import semantic_term_groups
from app.models.ai_approval import AIAnalysis
from app.models.identity import EmailAccount, utc_now
from app.models.mail import Attachment, MailFolder, MailMessage
from app.storage.base import StorageBackend

_MAX_SEARCH_TERMS = 5


def _make_snippet(body_text: str, max_len: int = 140) -> str:
    compact = re.sub(r"\s+", " ", body_text or "").strip()
    if len(compact) <= max_len:
        return compact
    return compact[:max_len] + "…"


def _escape_like_pattern(raw: str) -> str:
    """转义 LIKE / ILIKE 模式中的反斜杠与通配符（% 和 _）。"""
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _split_search_terms(raw: str, max_terms: int = _MAX_SEARCH_TERMS) -> list[str]:
    """按空白拆分为最多 max_terms 个检索词，避免超长输入放大查询。"""
    parts = [token for token in raw.strip().split() if token]
    return parts[:max_terms]


def _make_match_excerpt(
    message: MailMessage,
    ai_summary: str | None,
    scope: MailSearchScope,
    pattern: re.Pattern[str],
    *,
    show_matched_term: bool,
) -> MailMatchExcerptOut | None:
    """截取指定字段的命中原文，语义检索额外标出实际命中的措辞。"""
    sources: tuple[tuple[MailMatchSource, str | None], ...] = (
        ("body", message.body_text), ("subject", message.subject),
        ("sender", message.sender), ("ai", ai_summary),
    )
    for source, text in sources:
        if not text or scope not in ("all", source):
            continue
        match = pattern.search(text)
        if match is None:
            continue
        hit_length = match.end() - match.start()
        width = max(140, hit_length)
        start = max(0, min(match.start() - (width - hit_length) // 2, len(text) - width))
        stop = start + width
        excerpt = " ".join(text[start:stop].split())
        if start > 0:
            excerpt = "…" + excerpt
        if stop < len(text):
            excerpt += "…"
        return MailMatchExcerptOut(
            source=source,
            text=excerpt,
            matched_term=" ".join(match.group().split()) if show_matched_term else None,
        )
    return None


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _build_term_filter(term: str, search_scope: MailSearchScope) -> ColumnElement[bool]:
    """以普通文本匹配指定字段，用户输入与扩展词都不能充当 SQL 通配符。"""
    escaped = _escape_like_pattern(term)
    kw = f"%{escaped}%"
    if search_scope == "subject":
        return MailMessage.subject.ilike(kw, escape="\\")
    if search_scope == "sender":
        return MailMessage.sender.ilike(kw, escape="\\")
    if search_scope == "body":
        return MailMessage.body_text.ilike(kw, escape="\\")
    if search_scope == "ai":
        return AIAnalysis.summary.ilike(kw, escape="\\")
    return or_(
        MailMessage.subject.ilike(kw, escape="\\"),
        MailMessage.sender.ilike(kw, escape="\\"),
        MailMessage.body_text.ilike(kw, escape="\\"),
        AIAnalysis.summary.ilike(kw, escape="\\"),
    )


def _match_term_groups(groups: list[list[str]], scope: MailSearchScope) -> ColumnElement[bool]:
    """每个查询概念都要命中，同一概念的不同表达可以匹配该范围内的任一字段。"""
    return and_(*(
        or_(*(_build_term_filter(term, scope) for term in group))
        for group in groups
    ))


def _relevance_score(query: str, groups: list[list[str]], scope: MailSearchScope) -> ColumnElement[int]:
    """优先完整原词，其次优先主题同义命中；指定字段时只从该字段计算相关度。"""
    literal = _build_term_filter(query, scope)
    if scope == "all":
        return case(
            (_build_term_filter(query, "subject"), 3),
            (literal, 2),
            (_match_term_groups(groups, "subject"), 1),
            else_=0,
        )
    return case((literal, 1), else_=0)


def list_mail_messages(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID | None = None,
    folder_id: uuid.UUID | None = None,
    is_read: bool | None = None,
    is_starred: bool | None = None,
    ai_category: str | None = None,
    ai_status: str | None = None,
    query: str | None = None,
    only_deleted: bool = False,
    include_deleted: bool = False,
    sender: str | None = None,
    has_attachment: bool | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    search_scope: MailSearchScope = "all",
    search_mode: MailSearchMode = "keyword",
    sort_by: MailSortBy | None = None,
    page: int = 1,
    page_size: int = 20,
    include_match_excerpt: bool = True,
) -> MailMessagePageOut:
    """在工作区和结构化筛选内检索、排序和分页；默认保留关键词与时间倒序契约。"""
    safe_page = max(1, page)
    safe_size = max(1, min(page_size, 100))

    filters = [MailMessage.workspace_id == workspace_id]
    if only_deleted:
        filters.append(MailMessage.deleted_at.is_not(None))
    elif not include_deleted:
        filters.append(MailMessage.deleted_at.is_(None))

    if account_id is not None:
        filters.append(MailMessage.account_id == account_id)
    if folder_id is not None:
        filters.append(MailMessage.folder_id == folder_id)
    if is_read is not None:
        filters.append(MailMessage.is_read.is_(is_read))
    if is_starred is not None:
        filters.append(MailMessage.is_starred.is_(is_starred))
    if ai_category and ai_category.strip():
        filters.append(AIAnalysis.category == ai_category.strip())
    if ai_status and ai_status.strip():
        filters.append(AIAnalysis.status == ai_status.strip())
    if sender and sender.strip():
        sender_kw = f"%{_escape_like_pattern(sender.strip())}%"
        filters.append(MailMessage.sender.ilike(sender_kw, escape="\\"))
    if has_attachment is not None:
        att_exists = exists(
            select(Attachment.id).where(
                Attachment.message_id == MailMessage.id,
                Attachment.workspace_id == workspace_id,
            )
        )
        filters.append(att_exists if has_attachment else ~att_exists)
    if date_from is not None:
        filters.append(MailMessage.received_at >= _normalize_utc(date_from))
    if date_to is not None:
        filters.append(MailMessage.received_at <= _normalize_utc(date_to))
    raw_query = (query or "").strip()
    if search_mode == "semantic" and raw_query:
        groups = semantic_term_groups(raw_query) or [[raw_query]]
        expanded = _match_term_groups(groups, search_scope)
        if len(groups) == 1 and raw_query in groups[0]:
            filters.append(expanded)
        else:
            filters.append(or_(_build_term_filter(raw_query, search_scope), expanded))
    else:
        groups = [[term] for term in _split_search_terms(raw_query)]
        if groups:
            filters.append(_match_term_groups(groups, search_scope))

    ai_join_cond = (AIAnalysis.message_id == MailMessage.id) & (
        AIAnalysis.workspace_id == workspace_id
    )
    count_stmt = (
        select(func.count(MailMessage.id))
        .outerjoin(AIAnalysis, ai_join_cond)
        .where(*filters)
    )
    total = int(db.scalar(count_stmt) or 0)

    order_clauses = (
        (MailMessage.received_at.asc(), MailMessage.created_at.asc(), MailMessage.id.asc())
        if sort_by == "received_at_asc"
        else (MailMessage.received_at.desc(), MailMessage.created_at.desc(), MailMessage.id.desc())
    )
    if groups and (sort_by == "relevance" or (sort_by is None and search_mode == "semantic")):
        order_clauses = (_relevance_score(raw_query, groups, search_scope).desc(), *order_clauses)

    stmt = (
        select(
            MailMessage,
            AIAnalysis,
            EmailAccount.email_address,
            EmailAccount.display_name,
            EmailAccount.color_tag,
            EmailAccount.provider,
        )
        .outerjoin(AIAnalysis, ai_join_cond)
        .outerjoin(
            EmailAccount,
            (EmailAccount.id == MailMessage.account_id)
            & (EmailAccount.workspace_id == workspace_id),
        )
        .where(*filters)
        .order_by(*order_clauses)
        .offset((safe_page - 1) * safe_size)
        .limit(safe_size)
    )

    rows = db.execute(stmt).all()

    # 仅对当前页命中的邮件执行一次按 workspace_id 与 message_id IN 限定的附件聚合查询，
    # 避免在大邮件量场景下对全工作区 attachments 表做全量 GROUP BY。
    att_counts: dict[uuid.UUID, int] = {}
    if rows:
        page_msg_ids = [row.MailMessage.id for row in rows]
        att_rows = db.execute(
            select(Attachment.message_id, func.count(Attachment.id))
            .where(
                Attachment.workspace_id == workspace_id,
                Attachment.message_id.in_(page_msg_ids),
            )
            .group_by(Attachment.message_id)
        ).all()
        att_counts = {msg_id: int(cnt or 0) for msg_id, cnt in att_rows}

    excerpt_pattern = None
    if rows and groups and include_match_excerpt:
        terms = dict.fromkeys(term for group in groups for term in group)
        if search_mode == "semantic":
            terms[raw_query] = None
        excerpt_pattern = re.compile(
            "|".join(map(re.escape, sorted(terms, key=len, reverse=True))),
            re.IGNORECASE,
        )
    items: list[MailMessageListItemOut] = []
    for msg, ai, account_email, account_display_name, account_color_tag, account_provider in rows:
        ai_summary = ai.summary if ai is not None else None
        items.append(
            MailMessageListItemOut(
                id=msg.id,
                account_id=msg.account_id,
                account_email=account_email,
                account_display_name=account_display_name,
                account_color_tag=account_color_tag,
                account_provider=account_provider,
                folder_id=msg.folder_id,
                thread_id=msg.thread_id,
                subject=msg.subject,
                sender=msg.sender,
                snippet=_make_snippet(msg.body_text),
                match_excerpt=(
                    _make_match_excerpt(
                        msg, ai_summary, search_scope, excerpt_pattern,
                        show_matched_term=search_mode == "semantic",
                    )
                    if excerpt_pattern is not None else None
                ),
                received_at=msg.received_at,
                is_read=msg.is_read,
                is_starred=msg.is_starred,
                attachment_count=att_counts.get(msg.id, 0),
                ai_category=ai.category if ai is not None else None,
                ai_summary=ai_summary,
                ai_status=ai.status if ai is not None else None,
                deleted_at=msg.deleted_at,
            )
        )

    return MailMessagePageOut(
        items=items,
        total=total,
        page=safe_page,
        page_size=safe_size,
    )


def get_mail_stats(db: Session, *, workspace_id: uuid.UUID) -> MailStatsOut:
    """聚合统计当前工作区的正常邮件、未读、星标、回收站、按账号与 AI 分类计数。"""
    summary_row = db.execute(
        select(
            func.count(
                case((MailMessage.deleted_at.is_(None), MailMessage.id))
            ).label("total"),
            func.count(
                case(
                    (
                        (MailMessage.deleted_at.is_(None))
                        & (MailMessage.is_read.is_(False)),
                        MailMessage.id,
                    )
                )
            ).label("unread"),
            func.count(
                case(
                    (
                        (MailMessage.deleted_at.is_(None))
                        & (MailMessage.is_starred.is_(True)),
                        MailMessage.id,
                    )
                )
            ).label("starred"),
            func.count(
                case((MailMessage.deleted_at.is_not(None), MailMessage.id))
            ).label("trash"),
        ).where(MailMessage.workspace_id == workspace_id)
    ).one()

    account_rows = db.execute(
        select(
            EmailAccount.id,
            func.count(MailMessage.id).label("total"),
            func.count(
                case((MailMessage.is_read.is_(False), MailMessage.id))
            ).label("unread"),
        )
        .outerjoin(
            MailMessage,
            (MailMessage.account_id == EmailAccount.id)
            & (MailMessage.workspace_id == workspace_id)
            & (MailMessage.deleted_at.is_(None)),
        )
        .where(EmailAccount.workspace_id == workspace_id)
        .group_by(EmailAccount.id)
        .order_by(EmailAccount.created_at.asc())
    ).all()

    by_account = [
        AccountMailStatOut(
            account_id=acc_id,
            total=int(acc_total or 0),
            unread=int(acc_unread or 0),
        )
        for acc_id, acc_total, acc_unread in account_rows
    ]

    ai_cat_rows = db.execute(
        select(AIAnalysis.category, func.count(MailMessage.id))
        .join(
            MailMessage,
            (MailMessage.id == AIAnalysis.message_id)
            & (MailMessage.workspace_id == workspace_id)
            & (MailMessage.deleted_at.is_(None)),
        )
        .where(
            AIAnalysis.workspace_id == workspace_id,
            AIAnalysis.category.is_not(None),
        )
        .group_by(AIAnalysis.category)
    ).all()
    by_ai_category = {
        str(cat): int(cnt or 0) for cat, cnt in ai_cat_rows if cat is not None
    }

    blocked_count = int(
        db.scalar(
            select(func.count(MailMessage.id))
            .join(
                AIAnalysis,
                (AIAnalysis.message_id == MailMessage.id)
                & (AIAnalysis.workspace_id == workspace_id),
            )
            .where(
                MailMessage.workspace_id == workspace_id,
                MailMessage.deleted_at.is_(None),
                AIAnalysis.status == "blocked_by_rule",
            )
        )
        or 0
    )

    return MailStatsOut(
        total=int(summary_row.total or 0),
        unread=int(summary_row.unread or 0),
        starred=int(summary_row.starred or 0),
        trash=int(summary_row.trash or 0),
        blocked_count=blocked_count,
        by_account=by_account,
        by_ai_category=by_ai_category,
    )


def batch_update_mail_messages(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    payload: BatchMailActionRequest,
) -> BatchMailActionOut:
    """在工作区范围内执行幂等的批量邮件状态更新或软删除/恢复操作。"""
    base_where = [
        MailMessage.workspace_id == workspace_id,
        MailMessage.id.in_(payload.message_ids),
    ]

    if payload.action == "mark_read":
        stmt = (
            update(MailMessage)
            .where(*base_where, MailMessage.is_read.is_(False))
            .values(is_read=True)
        )
    elif payload.action == "mark_unread":
        stmt = (
            update(MailMessage)
            .where(*base_where, MailMessage.is_read.is_(True))
            .values(is_read=False)
        )
    elif payload.action == "star":
        stmt = (
            update(MailMessage)
            .where(*base_where, MailMessage.is_starred.is_(False))
            .values(is_starred=True)
        )
    elif payload.action == "unstar":
        stmt = (
            update(MailMessage)
            .where(*base_where, MailMessage.is_starred.is_(True))
            .values(is_starred=False)
        )
    elif payload.action == "move_to_trash":
        stmt = (
            update(MailMessage)
            .where(*base_where, MailMessage.deleted_at.is_(None))
            .values(deleted_at=utc_now(), deleted_reason="user_trash")
        )
    else:  # restore_from_trash
        stmt = (
            update(MailMessage)
            .where(*base_where, MailMessage.deleted_at.is_not(None))
            .values(deleted_at=None, deleted_reason=None)
        )

    res = db.execute(stmt)
    db.commit()
    return BatchMailActionOut(
        action=payload.action,
        affected_count=int(res.rowcount or 0),
        requested_count=len(payload.message_ids),
    )


def get_mail_message_detail(
    db: Session, *, workspace_id: uuid.UUID, message_id: uuid.UUID
) -> MailMessageDetailOut:
    """获取单封邮件的纯文本详情与附件列表（严格校验 workspace_id）。"""
    msg = db.scalar(
        select(MailMessage).where(
            MailMessage.id == message_id,
            MailMessage.workspace_id == workspace_id,
        )
    )
    if msg is None:
        raise NotFoundError("邮件不存在")

    account = db.get(EmailAccount, msg.account_id)
    folder = db.get(MailFolder, msg.folder_id) if msg.folder_id else None
    attachments = list(
        db.scalars(
            select(Attachment)
            .where(
                Attachment.message_id == msg.id,
                Attachment.workspace_id == workspace_id,
            )
            .order_by(Attachment.created_at.asc())
        )
    )
    ai = db.scalar(
        select(AIAnalysis).where(
            AIAnalysis.message_id == msg.id,
            AIAnalysis.workspace_id == workspace_id,
        )
    )

    return MailMessageDetailOut(
        id=msg.id,
        account_id=msg.account_id,
        account_email=account.email_address if account else None,
        folder_id=msg.folder_id,
        folder_name=folder.name if folder else None,
        thread_id=msg.thread_id,
        internet_message_id=msg.internet_message_id,
        subject=msg.subject,
        sender=msg.sender,
        to_recipients=[str(x) for x in (msg.to_recipients or [])],
        cc_recipients=[str(x) for x in (msg.cc_recipients or [])],
        body_text=msg.body_text,
        received_at=msg.received_at,
        is_read=msg.is_read,
        is_starred=msg.is_starred,
        attachments=[AttachmentOut.model_validate(a) for a in attachments],
        ai_category=ai.category if ai is not None else None,
        ai_summary=ai.summary if ai is not None else None,
        ai_status=ai.status if ai is not None else None,
        ai_action_items=(
            list(ai.action_items)
            if ai is not None and isinstance(ai.action_items, list)
            else []
        ),
        ai_model_name=ai.model_name if ai is not None else None,
        deleted_at=msg.deleted_at,
    )


def update_mail_message_flags(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    message_id: uuid.UUID,
    payload: UpdateMailFlagsRequest,
) -> MailMessageDetailOut:
    """更新工作区内单封邮件的本地已读/星标状态。"""
    msg = db.scalar(
        select(MailMessage).where(
            MailMessage.id == message_id,
            MailMessage.workspace_id == workspace_id,
        )
    )
    if msg is None:
        raise NotFoundError("邮件不存在")

    if payload.is_read is not None:
        msg.is_read = payload.is_read
    if payload.is_starred is not None:
        msg.is_starred = payload.is_starred
    db.commit()
    return get_mail_message_detail(
        db, workspace_id=workspace_id, message_id=message_id
    )


def load_attachment_payload(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    message_id: uuid.UUID,
    attachment_id: uuid.UUID,
    storage: StorageBackend,
) -> tuple[Attachment, bytes]:
    """校验工作区与邮件归属后读取附件内容并验证 SHA-256 完整性。"""
    att = db.scalar(
        select(Attachment).where(
            Attachment.id == attachment_id,
            Attachment.message_id == message_id,
            Attachment.workspace_id == workspace_id,
        )
    )
    if att is None:
        raise NotFoundError("附件不存在")

    try:
        raw_bytes = storage.get_bytes(att.storage_key, decompress=True)
    except FileNotFoundError as exc:
        raise NotFoundError("附件存储文件丢失") from exc

    actual_hash = hashlib.sha256(raw_bytes).hexdigest()
    if actual_hash != att.checksum_sha256.lower():
        raise AppError(
            "附件完整性校验失败（SHA-256 不匹配）",
            code="attachment_checksum_mismatch",
            status_code=500,
        )
    return att, raw_bytes
