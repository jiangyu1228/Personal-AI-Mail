from http import HTTPStatus
from io import StringIO
import logging

from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from uvicorn.logging import AccessFormatter

from app.core.config import Settings
from app.core.exceptions import ExternalServiceError, register_exception_handlers
from app.core.logging import RedactingFilter, RequestIdFilter, configure_logging, redact_text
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


@pytest.mark.parametrize(
    ("target", "status", "expected_path"),
    [
        ("/accounts/gmail/oauth/callback?code=one-time-code&state=mock-state", 302,
         "/accounts/gmail/oauth/callback"),
        ("/api/accounts/gmail/oauth/callback/?code=one-time-code&state=mock-state", 302,
         "/api/accounts/gmail/oauth/callback/"),
        ("/mail/messages?q=private+quote&sender=alex%40example.test", 200,
         "/mail/messages"),
        ("/api/mail/%6dessages/?sender=private&q=first&q=second&date_from=2026-11-23", 422,
         "/api/mail/%6dessages/"),
        ("/accounts?view=recent", 200, "/accounts?view=recent"),
        ("/mail/messages/detail?view=compact", 200, "/mail/messages/detail?view=compact"),
    ],
)
def test_uvicorn_access_logger_preserves_request_metadata(
    target: str, status: int, expected_path: str
) -> None:
    """独立 AccessFormatter 只移除敏感端点的查询串，并继续输出客户端与响应元数据。"""
    configure_logging()
    access_log = logging.getLogger("uvicorn.access")
    stream = StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        AccessFormatter("%(client_addr)s %(request_line)s %(status_code)s", use_colors=False)
    )
    access_log.addHandler(handler)
    try:
        access_log.warning(
            '%s - "%s %s HTTP/%s" %d', "127.0.0.1:12345", "GET", target, "1.1", status
        )
    finally:
        access_log.removeHandler(handler)
    assert stream.getvalue().splitlines() == [
        f"127.0.0.1:12345 GET {expected_path} HTTP/1.1 {status} {HTTPStatus(status).phrase}"
    ]


def test_httpx_log_omits_search_query(caplog: pytest.LogCaptureFixture) -> None:
    """内存 HTTP 请求实际生成的普通日志保留绝对 URL 和 HTTP 状态。"""
    configure_logging()
    with TestClient(FastAPI()) as client:
        client.get("/api/mail/messages/", params={"q": "private phrase", "sender": "alex@example.test"})

    assert 'GET http://testserver/api/mail/messages/ "HTTP/1.1 404 Not Found"' in caplog.text
    assert "private" not in caplog.text
    assert "alex" not in caplog.text


def test_application_log_omits_search_query_and_preserves_other_fields(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """普通日志中的相对请求目标、已插值文本和异常 URL 均沿用同一隐私边界。"""
    configure_logging()
    logger = logging.getLogger("app.http")
    target = "/api/ma%69l/messages?q=partner's+private+quote&sender=alex%40example.test"
    logger.warning("GET %s status=%d duration_ms=12", target, 422)
    try:
        raise ValueError(f"invalid request URL 'http://testserver{target}'")
    except ValueError:
        logger.exception(f"GET {target} failed with reference=/mail/messages/detail?view=compact")

    assert "GET /api/ma%69l/messages status=422 duration_ms=12" in caplog.text
    assert "GET /api/ma%69l/messages failed with reference=/mail/messages/detail?view=compact" in caplog.text
    assert "ValueError: invalid request URL 'http://testserver/api/ma%69l/messages'" in caplog.text
    assert "private" not in caplog.text
    assert "alex" not in caplog.text


def test_production_env_rejects_default_secrets() -> None:
    """验证生产环境拒绝默认占位 JWT 与主密钥配置。"""
    with pytest.raises(ValidationError):
        Settings(app_env="production", _env_file=None)

    custom_fernet = Fernet.generate_key().decode("ascii")
    prod_settings = Settings(
        app_env="production",
        jwt_secret_key="prod-custom-jwt-secret-key-at-least-32-bytes!",
        credentials_master_key=custom_fernet,
        database_url="postgresql+psycopg://mailos:prod_strong_db_password_9f8e7d@postgres:5432/mailos",
        _env_file=None,
    )
    assert prod_settings.app_env == "production"


def test_production_rejects_default_database_password() -> None:
    """验证生产环境拒绝使用默认开发数据库口令，并允许自定义强口令通过。"""
    fresh_fernet = Fernet.generate_key().decode("ascii")
    with pytest.raises(ValidationError):
        Settings(
            app_env="production",
            jwt_secret_key="x" * 40,
            credentials_master_key=fresh_fernet,
            database_url="postgresql+psycopg://mailos:mailos_dev_password@postgres:5432/mailos",
            _env_file=None,
        )

    valid_settings = Settings(
        app_env="production",
        jwt_secret_key="x" * 40,
        credentials_master_key=fresh_fernet,
        database_url="postgresql+psycopg://mailos:prod_strong_db_password_9f8e7d@postgres:5432/mailos",
        _env_file=None,
    )
    assert valid_settings.app_env == "production"


def test_production_rejects_missing_database_password() -> None:
    """验证生产环境拒绝无密码或空密码的 PostgreSQL 数据库连接串。"""
    fresh_fernet = Fernet.generate_key().decode("ascii")
    for insecure_url in (
        "postgresql+psycopg://mailos@postgres:5432/mailos",
        "postgresql+psycopg://mailos:@postgres:5432/mailos",
    ):
        with pytest.raises(ValidationError):
            Settings(
                app_env="production",
                jwt_secret_key="x" * 40,
                credentials_master_key=fresh_fernet,
                database_url=insecure_url,
                _env_file=None,
            )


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
