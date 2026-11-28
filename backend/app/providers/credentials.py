"""统一邮箱凭据封装（支持单密钥 raw_secret 与 OAuth2 JSON 令牌包）。

安全红线：
1. 所有敏感凭据统一通过 app.core.security.encrypt_secret / decrypt_secret 加解密；
2. __repr__ 与所有错误消息严禁回显授权码、应用专用密码、access_token 或 refresh_token 明文。
"""

from dataclasses import dataclass
from datetime import UTC, datetime
import json
from typing import TYPE_CHECKING, Any

from app.core.exceptions import AppError
from app.core.security import decrypt_secret, encrypt_secret
from app.shared.constants import CREDENTIAL_FORMATS

if TYPE_CHECKING:
    from app.models.identity import AccountCredential


def _parse_iso_utc(raw: Any) -> datetime | None:
    """将 ISO-8601 时间字符串规范解析为带 UTC 时区的 datetime。"""
    if raw is None or raw == "":
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=UTC)
    if not isinstance(raw, str):
        raise ValueError("expires_at must be an ISO-8601 string")
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


@dataclass(frozen=True)
class CredentialEnvelope:
    """加密凭据信封，兼容 raw_secret 与 oauth2_json 两种存储格式。"""

    credential_format: str
    secret: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    expires_at: datetime | None = None
    scope: str | None = None

    def __repr__(self) -> str:
        """零明文回显的字符串表示，防止日志或异常堆栈意外泄露密钥。"""
        return (
            f"CredentialEnvelope(credential_format={self.credential_format!r}, "
            f"has_secret={bool(self.secret)}, "
            f"has_access_token={bool(self.access_token)}, "
            f"has_refresh_token={bool(self.refresh_token)}, "
            f"expires_at={self.expires_at.isoformat() if self.expires_at else None!r})"
        )

    @classmethod
    def from_raw_secret(cls, secret: str) -> "CredentialEnvelope":
        """构造单密钥凭据信封（QQ 授权码 / Gmail 应用专用密码）。"""
        cleaned = (secret or "").strip()
        if not cleaned:
            raise AppError(
                "邮箱授权凭据不能为空",
                code="invalid_credential_payload",
                status_code=400,
            )
        return cls(credential_format="raw_secret", secret=cleaned)

    @classmethod
    def from_oauth2_tokens(
        cls,
        *,
        access_token: str,
        refresh_token: str | None = None,
        expires_at: datetime | None = None,
        scope: str | None = None,
    ) -> "CredentialEnvelope":
        """构造 OAuth 2.0 令牌包凭据信封，为 M6.2 Gmail OAuth2 预留统一编解码契约。"""
        clean_access = (access_token or "").strip()
        if not clean_access:
            raise AppError(
                "OAuth 访问令牌不能为空",
                code="invalid_credential_payload",
                status_code=400,
            )
        clean_refresh = refresh_token.strip() if isinstance(refresh_token, str) and refresh_token.strip() else None
        norm_expires = (
            expires_at.astimezone(UTC)
            if isinstance(expires_at, datetime) and expires_at.tzinfo is not None
            else (expires_at.replace(tzinfo=UTC) if isinstance(expires_at, datetime) else None)
        )
        return cls(
            credential_format="oauth2_json",
            access_token=clean_access,
            refresh_token=clean_refresh,
            expires_at=norm_expires,
            scope=scope.strip() if isinstance(scope, str) and scope.strip() else None,
        )

    def to_encrypted(self) -> tuple[str, int, str, datetime | None]:
        """将信封序列化并使用 Fernet 加密，返回 (ciphertext, key_version, credential_format, token_expires_at)。"""
        if self.credential_format == "raw_secret":
            if not self.secret:
                raise AppError(
                    "邮箱授权凭据缺失",
                    code="invalid_credential_payload",
                    status_code=400,
                )
            ciphertext, key_version = encrypt_secret(self.secret)
            return ciphertext, key_version, "raw_secret", None

        if self.credential_format == "oauth2_json":
            if not self.access_token:
                raise AppError(
                    "OAuth 访问令牌缺失",
                    code="invalid_credential_payload",
                    status_code=400,
                )
            payload: dict[str, Any] = {
                "access_token": self.access_token,
                "refresh_token": self.refresh_token,
                "expires_at": self.expires_at.isoformat() if self.expires_at else None,
                "scope": self.scope,
            }
            raw_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            ciphertext, key_version = encrypt_secret(raw_json)
            return ciphertext, key_version, "oauth2_json", self.expires_at

        raise AppError(
            f"不支持的凭据存储格式: {self.credential_format}",
            code="unsupported_credential_format",
            status_code=400,
        )

    @classmethod
    def from_encrypted(
        cls,
        ciphertext: str,
        *,
        credential_format: str = "raw_secret",
        token_expires_at: datetime | None = None,
    ) -> "CredentialEnvelope":
        """从 Fernet 密文解密还原凭据信封；解密失败抛出 ValueError 保持既有调用方异常契约。"""
        fmt = (credential_format or "raw_secret").strip()
        if fmt not in CREDENTIAL_FORMATS:
            raise ValueError(f"Unsupported credential format: {fmt}")

        plaintext = decrypt_secret(ciphertext)
        if fmt == "raw_secret":
            return cls(credential_format="raw_secret", secret=plaintext)

        try:
            data = json.loads(plaintext)
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid encrypted OAuth2 credential JSON") from exc

        if not isinstance(data, dict):
            raise ValueError("OAuth2 credential payload must be a JSON object")

        access_token = data.get("access_token")
        if not isinstance(access_token, str) or not access_token.strip():
            raise ValueError("OAuth2 credential missing access_token")

        refresh_raw = data.get("refresh_token")
        refresh_token = (
            refresh_raw.strip()
            if isinstance(refresh_raw, str) and refresh_raw.strip()
            else None
        )
        parsed_expires = _parse_iso_utc(data.get("expires_at"))
        if parsed_expires is None and token_expires_at is not None:
            parsed_expires = (
                token_expires_at.astimezone(UTC)
                if token_expires_at.tzinfo is not None
                else token_expires_at.replace(tzinfo=UTC)
            )
        scope_raw = data.get("scope")
        scope = scope_raw.strip() if isinstance(scope_raw, str) and scope_raw.strip() else None
        return cls(
            credential_format="oauth2_json",
            access_token=access_token.strip(),
            refresh_token=refresh_token,
            expires_at=parsed_expires,
            scope=scope,
        )

    @classmethod
    def from_model(cls, credential: "AccountCredential") -> "CredentialEnvelope":
        """从 AccountCredential ORM 实例解密还原凭据信封。"""
        return cls.from_encrypted(
            credential.ciphertext,
            credential_format=getattr(credential, "credential_format", "raw_secret"),
            token_expires_at=getattr(credential, "token_expires_at", None),
        )

    def require_raw_secret(self) -> str:
        """提取单密钥模式明文凭据；若当前为 OAuth 令牌包则拒绝以明文密码方式使用。"""
        if self.credential_format != "raw_secret" or not self.secret:
            raise ValueError("Credential is not in raw_secret format")
        return self.secret
