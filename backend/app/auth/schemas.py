import uuid
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
)

from app.core.security import BCRYPT_MAX_PASSWORD_BYTES


def _normalize_email(email: str) -> str:
    """统一新用户登录邮箱的大小写，并遵守数据库字段长度。"""
    normalized = email.lower()
    if len(normalized) > 255:
        raise ValueError("邮箱长度不能超过 255 个字符")
    return normalized


def _validate_password_bytes(password: SecretStr) -> SecretStr:
    """按 UTF-8 字节数检查 bcrypt 输入长度，避免拒绝或截断多字节密码。"""
    if len(password.get_secret_value().encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
        raise ValueError("密码的 UTF-8 编码不能超过 72 字节")
    return password


AccountEmail = Annotated[EmailStr, AfterValidator(_normalize_email)]
NewPassword = Annotated[
    SecretStr,
    Field(min_length=8, max_length=BCRYPT_MAX_PASSWORD_BYTES),
    AfterValidator(_validate_password_bytes),
]
WorkspaceName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=120, pattern=r"^[^\x00-\x1f\x7f]+$"),
]


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


class AuthCapabilities(BaseModel):
    self_register_enabled: bool


class RegisterRequest(BaseModel):
    email: AccountEmail
    password: NewPassword
    workspace_name: WorkspaceName = "Personal"


class ChangePasswordRequest(BaseModel):
    old_password: SecretStr
    new_password: NewPassword


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str | None = None
    is_active: bool
    is_superuser: bool
    workspaces: list[WorkspaceOut] = []
