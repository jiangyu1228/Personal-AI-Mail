from datetime import UTC, date, datetime

import pytest
from imapclient.exceptions import LoginError

from app.core.exceptions import ExternalServiceError
from app.providers.imap_qq import QQImapProvider


class FakeIMAPClient:
    """模拟 imapclient.IMAPClient 行为的轻量测试桩。"""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        use_uid: bool = True,
        ssl: bool = True,
        timeout: float | None = None,
        *,
        fail_login: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.use_uid = use_uid
        self.ssl = ssl
        self.timeout = timeout
        self.fail_login = fail_login
        self.logged_in = False
        self.logged_out = False
        self.selected_readonly: list[tuple[str, bool]] = []
        self.last_search_criteria = None
        self.last_fetch_items = None
        self.uids_result = [100, 105, 102]

    def login(self, username: str, password: str) -> bytes:
        if self.fail_login:
            raise LoginError(f"Invalid credentials for {username}")
        self.logged_in = True
        return b"OK"

    def logout(self) -> bytes:
        self.logged_out = True
        return b"BYE"

    def list_folders(self):
        return [
            ((b"\\HasNoChildren",), b"/", "INBOX"),
            ((b"\\Sent",), b"/", "&XfJT0ZAB-"),
            ((b"\\Trash",), b"/", "Deleted Messages"),
        ]

    def folder_status(self, folder: str, what=None):
        return {b"UIDVALIDITY": 1700000001, b"UIDNEXT": 106}

    def select_folder(self, folder: str, readonly: bool = False):
        self.selected_readonly.append((folder, readonly))
        return {b"UIDVALIDITY": 1700000001, b"UIDNEXT": 106}

    def search(self, criteria="ALL", charset=None):
        self.last_search_criteria = criteria
        return list(self.uids_result)

    def fetch(self, messages, data):
        self.last_fetch_items = list(data)
        now = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
        return {
            uid: {
                b"BODY[]": f"Subject: Msg {uid}\r\n\r\nHello {uid}".encode("utf-8"),
                b"FLAGS": (b"\\Seen",) if uid == 100 else (),
                b"INTERNALDATE": now,
            }
            for uid in messages
        }


def test_qq_imap_login_failure_redacts_auth_code_and_closes() -> None:
    created_clients: list[FakeIMAPClient] = []

    def client_factory(**kwargs) -> FakeIMAPClient:
        cli = FakeIMAPClient(**kwargs, fail_login=True)
        created_clients.append(cli)
        return cli

    secret_code = "mysecret16chcode"
    provider = QQImapProvider(
        email_address="user@qq.com",
        auth_code=secret_code,
        client_factory=client_factory,
    )

    with pytest.raises(ExternalServiceError) as exc_info:
        with provider:
            provider.verify_login()

    assert exc_info.value.code == "imap_auth_failed"
    assert secret_code not in str(exc_info.value.message)
    assert created_clients[0].logged_out is True


def test_qq_imap_folders_search_and_peek_fetch() -> None:
    created_clients: list[FakeIMAPClient] = []

    def client_factory(**kwargs) -> FakeIMAPClient:
        cli = FakeIMAPClient(**kwargs)
        created_clients.append(cli)
        return cli

    provider = QQImapProvider(
        email_address="user@qq.com",
        auth_code="valid16charscode",
        timeout_seconds=15.0,
        client_factory=client_factory,
    )

    with provider:
        folders = provider.list_folders()
        assert [f.name for f in folders] == ["INBOX", "已发送", "Deleted Messages"]
        assert folders[1].remote_id == "&XfJT0ZAB-"

        status = provider.get_folder_status("INBOX")
        assert status.uid_validity == 1700000001
        assert status.uid_next == 106

        cutoff = date(2026, 8, 26)
        uids = provider.search_uids_since("INBOX", cutoff)
        assert uids == [100, 102, 105]
        assert created_clients[0].last_search_criteria == ["SINCE", cutoff]
        assert ("INBOX", True) in created_clients[0].selected_readonly

        # RFC 3501 边界：当请求 UID >= 106 而服务器最大 UID 为 105 时，IMAP 可能返回 [105]，必须过滤掉 < min_uid
        created_clients[0].uids_result = [105]
        inc_uids = provider.search_uids_after("INBOX", 106)
        assert inc_uids == []

        fetched = provider.fetch_messages_peek("INBOX", [105, 100])
        assert created_clients[0].last_fetch_items == [
            "BODY.PEEK[]",
            "FLAGS",
            "INTERNALDATE",
        ]
        assert [m.uid for m in fetched] == [105, 100]
        assert "\\Seen" not in fetched[0].flags
        assert "\\Seen" in fetched[1].flags

    assert created_clients[0].timeout == 15.0
    assert created_clients[0].logged_out is True
