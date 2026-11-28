from datetime import datetime
from typing import Literal
from unicodedata import category
import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StrictBool, field_validator

AccountColorTag = Literal["blue", "violet", "emerald", "amber", "rose", "slate"]
ImapProviderType = Literal["imap_qq", "imap_gmail"]


class BindImapAccountRequest(BaseModel):
    """绑定 IMAP 邮箱账号请求体（默认 imap_qq，兼容扩展支持 imap_gmail）。"""

    provider: ImapProviderType = "imap_qq"
    email_address: EmailStr
    auth_code: str = Field(min_length=4, max_length=128)
    ai_enabled: bool = True
    sync_months: int = Field(default=3, ge=1, le=12)


class UpdateAccountRequest(BaseModel):
    """邮箱账号设置补丁，省略的字段保留原值，展示字段支持显式清空。"""

    display_name: str | None = Field(default=None, max_length=120)
    color_tag: AccountColorTag | None = None
    ai_enabled: StrictBool = True
    is_default_sender: StrictBool = False

    @field_validator("display_name", mode="before")
    @classmethod
    def _normalize_display_name(cls, value: object) -> object:
        """按去空白后的长度校验普通文本，禁止标签及控制、格式和换行字符。"""
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if any(
            char in "<>" or category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
            for char in cleaned
        ):
            raise ValueError("账号别名包含不允许的字符")
        return cleaned or None

    @field_validator("color_tag", mode="before")
    @classmethod
    def _normalize_color_tag(cls, value: object) -> object:
        """去除色标首尾空白后再按预定义色值校验。"""
        return value.strip() if isinstance(value, str) else value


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
    display_name: str | None = None
    color_tag: AccountColorTag | None = None
    is_default_sender: bool = False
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


class AccountCapabilitiesOut(BaseModel):
    """对外返回当前服务端已启用的账号接入能力开关。"""

    gmail_oauth_enabled: bool


class GmailOAuthAuthorizeOut(BaseModel):
    """Google OAuth 启动表单的提交地址、一次性凭证和有效期。"""

    authorize_url: str
    launch_ticket: str
    state_expires_in: int
