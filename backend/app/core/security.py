from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings

BCRYPT_MAX_PASSWORD_BYTES = 72


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """校验密码哈希，将 bcrypt 无法处理的输入视为校验失败。"""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except ValueError:
        return False


def create_access_token(
    subject: str,
    extra_claims: dict[str, Any] | None = None,
    expires_delta: timedelta | None = None,
    *,
    token_version: int = 1,
) -> str:
    """签发带令牌版本号的 JWT Access Token。"""
    settings = get_settings()
    now = datetime.now(UTC)
    expire = now + (
        expires_delta or timedelta(minutes=settings.access_token_expire_minutes)
    )
    payload: dict[str, Any] = {
        "sub": subject,
        "type": "access",
        "ver": token_version,
        "iat": now,
        "exp": expire,
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_refresh_token(
    subject: str,
    expires_delta: timedelta | None = None,
    *,
    token_version: int = 1,
) -> str:
    """签发带令牌版本号的 JWT Refresh Token。"""
    settings = get_settings()
    now = datetime.now(UTC)
    expire = now + (
        expires_delta or timedelta(days=settings.refresh_token_expire_days)
    )
    payload: dict[str, Any] = {
        "sub": subject,
        "type": "refresh",
        "ver": token_version,
        "iat": now,
        "exp": expire,
    }
    return jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def extract_token_version(payload: dict[str, Any]) -> int | None:
    """提取 JWT 令牌版本号；升级前未携带 ver 的历史令牌按版本 1 兼容，改密后即失效。"""
    raw = payload.get("ver")
    if raw is None:
        return 1
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return None
    return raw


def decode_token(token: str, expected_type: str | None = None) -> dict[str, Any]:
    """Decode and validate a JWT token, optionally checking its token type."""
    settings = get_settings()
    payload = jwt.decode(
        token,
        settings.jwt_secret_key,
        algorithms=[settings.jwt_algorithm],
    )
    if expected_type is not None and payload.get("type") != expected_type:
        raise jwt.InvalidTokenError(f"Expected token type '{expected_type}'")
    return payload


def _get_fernet(key: str | None = None) -> Fernet:
    raw_key = key or get_settings().credentials_master_key
    return Fernet(raw_key.encode("utf-8"))


def encrypt_secret(plaintext: str) -> tuple[str, int]:
    """Encrypt a sensitive credential (e.g., QQ IMAP auth code) with Fernet."""
    settings = get_settings()
    fernet = _get_fernet(settings.credentials_master_key)
    ciphertext = fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")
    return ciphertext, settings.credentials_key_version


def decrypt_secret(ciphertext: str) -> str:
    """Decrypt a Fernet-encrypted credential."""
    try:
        fernet = _get_fernet()
        return fernet.decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt credential with current master key") from exc
