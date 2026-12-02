from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.accounts.schemas import AccountColorTag

MailSearchScope = Literal["all", "subject", "sender", "body", "ai"]
MailSearchMode = Literal["keyword", "semantic"]
MailMatchSource = Literal["subject", "sender", "body", "ai"]
MailSortBy = Literal["received_at_desc", "received_at_asc", "relevance"]
BatchMailActionType = Literal[
    "mark_read",
    "mark_unread",
    "star",
    "unstar",
    "move_to_trash",
    "restore_from_trash",
]


class AttachmentOut(BaseModel):
    """邮件附件元数据响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    message_id: uuid.UUID
    filename: str
    content_type: str
    size_bytes: int
    checksum_sha256: str
    is_inline: bool
    created_at: datetime


class MailMatchExcerptOut(BaseModel):
    """返回命中字段的原文及实际匹配词，供语义查询高亮同义表达。"""

    source: MailMatchSource
    text: str
    matched_term: str | None = None


class MailMessageListItemOut(BaseModel):
    """收件箱列表单封邮件摘要项。"""

    id: uuid.UUID
    account_id: uuid.UUID
    account_email: str | None = None
    account_display_name: str | None = None
    account_color_tag: AccountColorTag | None = None
    account_provider: str | None = None
    folder_id: uuid.UUID | None = None
    thread_id: uuid.UUID | None = None
    subject: str
    sender: str
    snippet: str
    match_excerpt: MailMatchExcerptOut | None = None
    received_at: datetime
    is_read: bool
    is_starred: bool
    attachment_count: int
    ai_category: str | None = None
    ai_summary: str | None = None
    ai_status: str | None = None
    deleted_at: datetime | None = None


class MailMessagePageOut(BaseModel):
    """分页收件箱列表响应模型。"""

    items: list[MailMessageListItemOut]
    total: int
    page: int
    page_size: int


class MailMessageDetailOut(BaseModel):
    """单封邮件完整纯文本详情响应模型。"""

    id: uuid.UUID
    account_id: uuid.UUID
    account_email: str | None = None
    folder_id: uuid.UUID | None = None
    folder_name: str | None = None
    thread_id: uuid.UUID | None = None
    internet_message_id: str | None = None
    subject: str
    sender: str
    to_recipients: list[str]
    cc_recipients: list[str]
    body_text: str
    received_at: datetime
    is_read: bool
    is_starred: bool
    attachments: list[AttachmentOut]
    ai_category: str | None = None
    ai_summary: str | None = None
    ai_status: str | None = None
    ai_action_items: list[dict[str, str | None]] = Field(default_factory=list)
    ai_model_name: str | None = None
    deleted_at: datetime | None = None


class UpdateMailFlagsRequest(BaseModel):
    """更新本地邮件已读/星标状态请求体。"""

    is_read: bool | None = None
    is_starred: bool | None = None


class BatchMailActionRequest(BaseModel):
    """批量邮件状态更新与回收站操作请求体。"""

    message_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    action: BatchMailActionType

    @field_validator("message_ids")
    @classmethod
    def _deduplicate_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        seen: set[uuid.UUID] = set()
        deduped: list[uuid.UUID] = []
        for item in value:
            if item not in seen:
                seen.add(item)
                deduped.append(item)
        return deduped


class BatchMailActionOut(BaseModel):
    """批量邮件操作响应模型。"""

    action: BatchMailActionType
    affected_count: int
    requested_count: int


class AccountMailStatOut(BaseModel):
    """单个邮箱账号的邮件与未读计数统计。"""

    account_id: uuid.UUID
    total: int
    unread: int


class MailStatsOut(BaseModel):
    """工作区级邮件统计响应模型（供左侧导航与角标使用）。"""

    total: int
    unread: int
    starred: int
    trash: int
    blocked_count: int
    by_account: list[AccountMailStatOut] = Field(default_factory=list)
    by_ai_category: dict[str, int] = Field(default_factory=dict)
