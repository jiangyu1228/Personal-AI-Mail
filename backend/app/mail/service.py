import hashlib
import re
import uuid

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError, NotFoundError
from app.mail.schemas import (
    AttachmentOut,
    MailMessageDetailOut,
    MailMessageListItemOut,
    MailMessagePageOut,
    UpdateMailFlagsRequest,
)
from app.models.ai_approval import AIAnalysis
from app.models.identity import EmailAccount
from app.models.mail import Attachment, MailFolder, MailMessage
from app.storage.base import StorageBackend


def _make_snippet(body_text: str, max_len: int = 140) -> str:
    compact = re.sub(r"\s+", " ", body_text or "").strip()
    if len(compact) <= max_len:
        return compact
    return compact[:max_len] + "…"


def _escape_like_pattern(raw: str) -> str:
    """转义 LIKE / ILIKE 模式中的反斜杠与通配符（% 和 _）。"""
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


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
    page: int = 1,
    page_size: int = 20,
) -> MailMessagePageOut:
    """分页查询工作区内的邮件列表，严格落实 workspace_id 数据隔离。"""
    safe_page = max(1, page)
    safe_size = max(1, min(page_size, 100))

    filters = [MailMessage.workspace_id == workspace_id]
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
    if query and query.strip():
        escaped = _escape_like_pattern(query.strip())
        kw = f"%{escaped}%"
        filters.append(
            or_(
                MailMessage.subject.ilike(kw, escape="\\"),
                MailMessage.sender.ilike(kw, escape="\\"),
                MailMessage.body_text.ilike(kw, escape="\\"),
            )
        )

    ai_join_cond = (AIAnalysis.message_id == MailMessage.id) & (
        AIAnalysis.workspace_id == workspace_id
    )
    count_stmt = select(func.count(MailMessage.id)).outerjoin(
        AIAnalysis, ai_join_cond
    ).where(*filters)
    total = int(db.scalar(count_stmt) or 0)

    att_count_subq = (
        select(
            Attachment.message_id,
            func.count(Attachment.id).label("att_count"),
        )
        .where(Attachment.workspace_id == workspace_id)
        .group_by(Attachment.message_id)
        .subquery()
    )

    stmt = (
        select(
            MailMessage,
            func.coalesce(att_count_subq.c.att_count, 0),
            AIAnalysis,
        )
        .outerjoin(att_count_subq, att_count_subq.c.message_id == MailMessage.id)
        .outerjoin(AIAnalysis, ai_join_cond)
        .where(*filters)
        .order_by(MailMessage.received_at.desc(), MailMessage.created_at.desc())
        .offset((safe_page - 1) * safe_size)
        .limit(safe_size)
    )

    rows = db.execute(stmt).all()
    items: list[MailMessageListItemOut] = []
    for msg, att_count, ai in rows:
        items.append(
            MailMessageListItemOut(
                id=msg.id,
                account_id=msg.account_id,
                folder_id=msg.folder_id,
                thread_id=msg.thread_id,
                subject=msg.subject,
                sender=msg.sender,
                snippet=_make_snippet(msg.body_text),
                received_at=msg.received_at,
                is_read=msg.is_read,
                is_starred=msg.is_starred,
                attachment_count=int(att_count or 0),
                ai_category=ai.category if ai is not None else None,
                ai_summary=ai.summary if ai is not None else None,
                ai_status=ai.status if ai is not None else None,
            )
        )

    return MailMessagePageOut(
        items=items,
        total=total,
        page=safe_page,
        page_size=safe_size,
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
