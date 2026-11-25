import jwt
import pytest

from app.core.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    verify_password,
)


def test_password_hash_and_verify() -> None:
    hashed = hash_password("super-secret-pass")
    assert hashed != "super-secret-pass"
    assert verify_password("super-secret-pass", hashed) is True
    assert verify_password("wrong-pass", hashed) is False


def test_jwt_access_and_refresh_tokens() -> None:
    access = create_access_token(subject="user-123")
    refresh = create_refresh_token(subject="user-123")

    assert decode_token(access, expected_type="access")["sub"] == "user-123"
    assert decode_token(refresh, expected_type="refresh")["sub"] == "user-123"

    with pytest.raises(jwt.InvalidTokenError):
        decode_token(access, expected_type="refresh")


def test_credential_encryption_roundtrip() -> None:
    ciphertext, version = encrypt_secret("qq-16char-authcode")
    assert ciphertext != "qq-16char-authcode"
    assert version >= 1
    assert decrypt_secret(ciphertext) == "qq-16char-authcode"
