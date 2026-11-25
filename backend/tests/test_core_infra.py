import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import ExternalServiceError, register_exception_handlers
from app.core.logging import RedactingFilter, RequestIdFilter, redact_text
from app.core.middleware import RequestContextMiddleware


def test_redact_text_and_filter() -> None:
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
        msg="login failed token=%s",
        args=("secret_tok_999",),
        exc_info=None,
    )
    assert RedactingFilter().filter(record) is True
    assert RequestIdFilter().filter(record) is True
    assert record.args == ("secret_tok_999",)
    # When args contain key=value or Bearer, RedactingFilter masks them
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
    assert record2.args == ("Bearer ***REDACTED***",)
    assert hasattr(record, "request_id")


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
