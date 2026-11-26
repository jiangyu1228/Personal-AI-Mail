import logging

from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from app.core.config import Settings
from app.core.exceptions import ExternalServiceError, register_exception_handlers
from app.core.logging import RedactingFilter, RequestIdFilter, redact_text
from app.core.middleware import RequestContextMiddleware


def test_redact_text_and_filter_with_percent_formatting() -> None:
    sample = "auth_code=abcd1234efgh5678, Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc"
    masked = redact_text(sample)
    assert "abcd1234efgh5678" not in masked
    assert "eyJhbGciOiJIUzI1NiJ9.abc" not in masked
    assert "***REDACTED***" in masked

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="login failed token=%s user=%s",
        args=("secret_tok_999", "alice@qq.com"),
        exc_info=None,
    )
    assert RedactingFilter().filter(record) is True
    assert RequestIdFilter().filter(record) is True
    rendered = record.getMessage()
    assert "secret_tok_999" not in rendered
    assert "token=***REDACTED***" in rendered
    assert "alice@qq.com" in rendered
    assert hasattr(record, "request_id")

    record2 = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="header: %s",
        args=("Bearer my.jwt.token",),
        exc_info=None,
    )
    RedactingFilter().filter(record2)
    rendered2 = record2.getMessage()
    assert "my.jwt.token" not in rendered2
    assert rendered2 == "header: Bearer ***REDACTED***"


def test_production_env_rejects_default_secrets() -> None:
    with pytest.raises(ValidationError):
        Settings(app_env="production")

    custom_fernet = Fernet.generate_key().decode("ascii")
    prod_settings = Settings(
        app_env="production",
        jwt_secret_key="prod-custom-jwt-secret-key-at-least-32-bytes!",
        credentials_master_key=custom_fernet,
    )
    assert prod_settings.app_env == "production"


def test_request_id_middleware_and_app_error_handler() -> None:
    test_app = FastAPI()
    test_app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(test_app)

    @test_app.get("/ok")
    def ok_route() -> dict[str, str]:
        return {"ok": "true"}

    @test_app.get("/fail")
    def fail_route() -> None:
        raise ExternalServiceError("QQ IMAP 连接超时", code="imap_timeout")

    with TestClient(test_app) as client:
        resp = client.get("/ok", headers={"X-Request-Id": "req-abc-123"})
        assert resp.status_code == 200
        assert resp.headers["X-Request-Id"] == "req-abc-123"

        err_resp = client.get("/fail", headers={"X-Request-Id": "req-err-999"})
        assert err_resp.status_code == 502
        body = err_resp.json()
        assert body["error"]["code"] == "imap_timeout"
        assert body["error"]["message"] == "QQ IMAP 连接超时"
        assert body["error"]["request_id"] == "req-err-999"
