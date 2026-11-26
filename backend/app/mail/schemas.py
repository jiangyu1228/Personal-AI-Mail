from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, Field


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


class MailMessageListItemOut(BaseModel):
    """收件箱列表单封邮件摘要项。"""

    id: uuid.UUID
    account_id: uuid.UUID
    folder_id: uuid.UUID | None = None
    thread_id: uuid.UUID | None = None
    subject: str
    sender: str
    snippet: str
    received_at: datetime
    is_read: bool
    is_starred: bool
    attachment_count: int
    ai_category: str | None = None
    ai_summary: str | None = None
    ai_status: str | None = None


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


class UpdateMailFlagsRequest(BaseModel):
    """更新本地邮件已读/星标状态请求体。"""

    is_read: bool | None = None
    is_starred: bool | None = None
