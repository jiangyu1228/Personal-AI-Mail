from datetime import datetime
import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class BindImapAccountRequest(BaseModel):
    """绑定 QQ 邮箱 IMAP 账号请求体。"""

    email_address: EmailStr
    auth_code: str = Field(min_length=4, max_length=128)
    ai_enabled: bool = True
    sync_months: int = Field(default=3, ge=1, le=12)


class EmailAccountOut(BaseModel):
    """对外返回的邮箱账号信息（严禁包含密文或授权码字段）。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    provider: str
    email_address: EmailStr
    auth_type: str
    connection_status: str
    ai_enabled: bool
    initial_cutoff_at: datetime | None = None
    last_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class MailFolderOut(BaseModel):
    """对外返回的邮箱文件夹信息。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    remote_id: str
    name: str
    is_sync_enabled: bool
    created_at: datetime
