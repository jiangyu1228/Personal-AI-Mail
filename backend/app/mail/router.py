from datetime import datetime
from typing import Annotated
from urllib.parse import quote
import uuid

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_workspace
from app.core.database import get_db
from app.mail.schemas import (
    BatchMailActionOut,
    BatchMailActionRequest,
    MailMessageDetailOut,
    MailMessagePageOut,
    MailSearchMode,
    MailSearchScope,
    MailSortBy,
    MailStatsOut,
    UpdateMailFlagsRequest,
)
from app.mail.service import (
    batch_update_mail_messages,
    get_mail_message_detail,
    get_mail_stats,
    list_mail_messages,
    load_attachment_payload,
    update_mail_message_flags,
)
from app.models.identity import Workspace
from app.storage.base import StorageBackend
from app.storage.dependencies import get_storage

router = APIRouter(prefix="/mail", tags=["mail"])


@router.get("/stats", response_model=MailStatsOut)
def get_mail_stats_endpoint(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> MailStatsOut:
    """获取当前工作区的邮件数量、未读、星标、回收站与分组统计。"""
    return get_mail_stats(db, workspace_id=workspace.id)


@router.get("/messages", response_model=MailMessagePageOut)
def list_messages_endpoint(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    account_id: uuid.UUID | None = Query(default=None),
    folder_id: uuid.UUID | None = Query(default=None),
    is_read: bool | None = Query(default=None),
    is_starred: bool | None = Query(default=None),
    ai_category: str | None = Query(default=None, max_length=64),
    ai_status: str | None = Query(default=None, max_length=32),
    q: str | None = Query(default=None, max_length=200),
    only_deleted: bool = Query(default=False),
    include_deleted: bool = Query(default=False),
    sender: str | None = Query(default=None, max_length=200),
    has_attachment: bool | None = Query(default=None),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    search_scope: MailSearchScope = Query(default="all"),
    search_mode: MailSearchMode = Query(default="keyword", description="关键词或本地语义检索"),
    sort_by: MailSortBy | None = Query(default=None, description="默认按时间倒序，语义检索默认按相关度"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    include_match_excerpt: bool = Query(default=True, description="为当前页的搜索命中返回纯文本摘录"),
) -> MailMessagePageOut:
    """分页查询当前工作区的邮件，支持关键词、本地语义和结构化条件。"""
    return list_mail_messages(
        db,
        workspace_id=workspace.id,
        account_id=account_id,
        folder_id=folder_id,
        is_read=is_read,
        is_starred=is_starred,
        ai_category=ai_category,
        ai_status=ai_status,
        query=q,
        only_deleted=only_deleted,
        include_deleted=include_deleted,
        sender=sender,
        has_attachment=has_attachment,
        date_from=date_from,
        date_to=date_to,
        search_scope=search_scope,
        search_mode=search_mode,
        sort_by=sort_by,
        page=page,
        page_size=page_size,
        include_match_excerpt=include_match_excerpt,
    )


@router.post("/messages/batch", response_model=BatchMailActionOut)
def batch_mail_messages_endpoint(
    body: BatchMailActionRequest,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> BatchMailActionOut:
    """批量标记已读/未读、星标或移入/恢复回收站（严格限定当前工作区）。"""
    return batch_update_mail_messages(db, workspace_id=workspace.id, payload=body)


@router.get("/messages/{message_id}", response_model=MailMessageDetailOut)
def get_message_detail_endpoint(
    message_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> MailMessageDetailOut:
    """查询单封邮件纯文本详情及附件元数据。"""
    return get_mail_message_detail(
        db, workspace_id=workspace.id, message_id=message_id
    )


@router.patch("/messages/{message_id}", response_model=MailMessageDetailOut)
def patch_message_flags_endpoint(
    message_id: uuid.UUID,
    body: UpdateMailFlagsRequest,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> MailMessageDetailOut:
    """标记邮件本地已读/未读或星标状态。"""
    return update_mail_message_flags(
        db, workspace_id=workspace.id, message_id=message_id, payload=body
    )


@router.get("/messages/{message_id}/attachments/{attachment_id}/download")
def download_attachment_endpoint(
    message_id: uuid.UUID,
    attachment_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    storage: Annotated[StorageBackend, Depends(get_storage)],
) -> Response:
    """安全校验权限与 SHA-256 后下载邮件附件（支持 UTF-8 中文文件名）。"""
    att, raw_bytes = load_attachment_payload(
        db,
        workspace_id=workspace.id,
        message_id=message_id,
        attachment_id=attachment_id,
        storage=storage,
    )
    encoded_filename = quote(att.filename, safe="")
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{encoded_filename}",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(
        content=raw_bytes,
        media_type=att.content_type or "application/octet-stream",
        headers=headers,
    )
