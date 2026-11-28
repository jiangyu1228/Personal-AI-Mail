from collections.abc import Iterable
from datetime import UTC, date, datetime

import pytest
from imapclient.exceptions import IMAPClientError, LoginError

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
        capabilities: Iterable[str | bytes] = (b"IMAP4REV1",),
        fail_move: bool = False,
        initial_folder_messages: dict[str, dict[int, set[str]]] | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.use_uid = use_uid
        self.ssl = ssl
        self.timeout = timeout
        self.fail_login = fail_login
        self.fail_move = fail_move
        self._capabilities = {
            cap.decode("ascii").upper() if isinstance(cap, bytes) else str(cap).upper()
            for cap in capabilities
        }
        self.logged_in = False
        self.logged_out = False
        self.current_folder: str | None = None
        self.selected_readonly: list[tuple[str, bool]] = []
        self.last_search_criteria = None
        self.last_fetch_items = None
        self.uids_result = [100, 105, 102]
        self.folder_messages: dict[str, dict[int, set[str]]] = (
            {
                folder: {uid: set(flags) for uid, flags in msgs.items()}
                for folder, msgs in initial_folder_messages.items()
            }
            if initial_folder_messages is not None
            else {"INBOX": {}, "Deleted Messages": {}}
        )
        self.move_calls: list[tuple[list[int], str]] = []
        self.copy_calls: list[tuple[list[int], str]] = []
        self.delete_messages_calls: list[list[int]] = []
        self.uid_expunge_calls: list[list[int]] = []
        self.expunge_calls = 0

    def login(self, username: str, password: str) -> bytes:
        if self.fail_login:
            raise LoginError(f"Invalid credentials for {username}")
        self.logged_in = True
        return b"OK"

    def logout(self) -> bytes:
        self.logged_out = True
        return b"BYE"

    def has_capability(self, capability: str | bytes) -> bool:
        cap_name = (
            capability.decode("ascii").upper()
            if isinstance(capability, bytes)
            else str(capability).upper()
        )
        return cap_name in self._capabilities

    def list_folders(self):
        return [
            ((b"\\HasNoChildren",), b"/", "INBOX"),
            ((b"\\Sent",), b"/", "&XfJT0ZAB-"),
            ((b"\\Trash",), b"/", "Deleted Messages"),
        ]

    def folder_status(self, folder: str, what=None):
        return {b"UIDVALIDITY": 1700000001, b"UIDNEXT": 106}

    def select_folder(self, folder: str, readonly: bool = False):
        self.current_folder = folder
        self.selected_readonly.append((folder, readonly))
        self.folder_messages.setdefault(folder, {})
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

    def move(self, messages: list[int], folder: str) -> None:
        clean = [int(u) for u in messages]
        self.move_calls.append((clean, folder))
        if not self.has_capability("MOVE") or self.fail_move:
            raise IMAPClientError("MOVE command failed or unsupported")
        assert self.current_folder is not None
        src = self.folder_messages.setdefault(self.current_folder, {})
        dst = self.folder_messages.setdefault(folder, {})
        for uid in clean:
            if uid in src:
                dst[uid] = set(src.pop(uid))

    def copy(self, messages: list[int], folder: str) -> None:
        clean = [int(u) for u in messages]
        self.copy_calls.append((clean, folder))
        assert self.current_folder is not None
        src = self.folder_messages.setdefault(self.current_folder, {})
        dst = self.folder_messages.setdefault(folder, {})
        for uid in clean:
            if uid in src:
                dst[uid] = set(src[uid])

    def delete_messages(self, messages: list[int]) -> None:
        clean = [int(u) for u in messages]
        self.delete_messages_calls.append(clean)
        assert self.current_folder is not None
        src = self.folder_messages.setdefault(self.current_folder, {})
        for uid in clean:
            if uid in src:
                src[uid].add("\\Deleted")

    def uid_expunge(self, messages: list[int]) -> None:
        if not self.has_capability("UIDPLUS"):
            raise IMAPClientError("Server does not support UIDPLUS capability")
        clean = [int(u) for u in messages]
        self.uid_expunge_calls.append(clean)
        assert self.current_folder is not None
        src = self.folder_messages.setdefault(self.current_folder, {})
        for uid in clean:
            if uid in src and "\\Deleted" in src[uid]:
                src.pop(uid)

    def expunge(self) -> None:
        self.expunge_calls += 1
        assert self.current_folder is not None
        src = self.folder_messages.setdefault(self.current_folder, {})
        for uid in [u for u, flags in src.items() if "\\Deleted" in flags]:
            src.pop(uid)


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


def test_qq_imap_folders_search_and_peek_fetch(monkeypatch) -> None:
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
        assert status.uid_next_known

        monkeypatch.setattr(
            created_clients[0], "folder_status", lambda *_args: {b"UIDVALIDITY": 1700000001}
        )
        fallback_status = provider.get_folder_status("INBOX")
        assert fallback_status.uid_next == 1
        assert not fallback_status.uid_next_known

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


def test_move_to_trash_fallback_uses_uid_expunge_and_preserves_other_deleted_uids() -> None:
    """当 MOVE 抛出 IMAPClientError 且具备 UIDPLUS 时，仅对审批 UID 执行 uid_expunge，不得误删同夹其他 \\Deleted 邮件。"""
    created_clients: list[FakeIMAPClient] = []

    def client_factory(**kwargs) -> FakeIMAPClient:
        cli = FakeIMAPClient(
            **kwargs,
            capabilities=(b"MOVE", b"UIDPLUS"),
            fail_move=True,
            initial_folder_messages={
                "INBOX": {101: set(), 999: {"\\Deleted"}},
                "Deleted Messages": {},
            },
        )
        created_clients.append(cli)
        return cli

    provider = QQImapProvider(
        email_address="user@qq.com",
        auth_code="valid16charscode",
        client_factory=client_factory,
    )

    with provider:
        moved = provider.move_to_trash("INBOX", [101])

    cli = created_clients[0]
    assert moved == 1
    assert cli.move_calls == [([101], "Deleted Messages")]
    assert cli.copy_calls == [([101], "Deleted Messages")]
    assert cli.delete_messages_calls == [[101]]
    assert cli.uid_expunge_calls == [[101]]
    assert cli.expunge_calls == 0
    assert 101 not in cli.folder_messages["INBOX"]
    assert 101 in cli.folder_messages["Deleted Messages"]
    assert 999 in cli.folder_messages["INBOX"]


def test_move_to_trash_aborts_before_copy_when_neither_move_nor_uidplus_supported() -> None:
    """当服务端既不支持 MOVE 也不支持 UIDPLUS 时，必须在任何写操作前中止并抛出安全拦截异常。"""
    created_clients: list[FakeIMAPClient] = []

    def client_factory(**kwargs) -> FakeIMAPClient:
        cli = FakeIMAPClient(
            **kwargs,
            capabilities=(b"IMAP4REV1",),
            initial_folder_messages={
                "INBOX": {101: set(), 999: {"\\Deleted"}},
                "Deleted Messages": {},
            },
        )
        created_clients.append(cli)
        return cli

    provider = QQImapProvider(
        email_address="user@qq.com",
        auth_code="valid16charscode",
        client_factory=client_factory,
    )

    with pytest.raises(ExternalServiceError) as exc_info:
        with provider:
            provider.move_to_trash("INBOX", [101])

    assert exc_info.value.code == "imap_safe_move_not_supported"
    assert exc_info.value.status_code == 400
    cli = created_clients[0]
    assert len(cli.copy_calls) == 0
    assert len(cli.delete_messages_calls) == 0
    assert len(cli.uid_expunge_calls) == 0
    assert cli.expunge_calls == 0
    assert 101 in cli.folder_messages["INBOX"]
    assert 999 in cli.folder_messages["INBOX"]
    assert cli.folder_messages["Deleted Messages"] == {}


def test_move_to_trash_direct_move_succeeds_without_fallback() -> None:
    """当服务端支持 MOVE 且执行成功时，直接原子移动，不触发 copy/delete_messages/uid_expunge 回退。"""
    created_clients: list[FakeIMAPClient] = []

    def client_factory(**kwargs) -> FakeIMAPClient:
        cli = FakeIMAPClient(
            **kwargs,
            capabilities=(b"MOVE", b"UIDPLUS"),
            fail_move=False,
            initial_folder_messages={
                "INBOX": {101: set(), 999: {"\\Deleted"}},
                "Deleted Messages": {},
            },
        )
        created_clients.append(cli)
        return cli

    provider = QQImapProvider(
        email_address="user@qq.com",
        auth_code="valid16charscode",
        client_factory=client_factory,
    )

    with provider:
        moved = provider.move_to_trash("INBOX", [101])

    cli = created_clients[0]
    assert moved == 1
    assert cli.move_calls == [([101], "Deleted Messages")]
    assert cli.copy_calls == []
    assert cli.delete_messages_calls == []
    assert cli.uid_expunge_calls == []
    assert cli.expunge_calls == 0
    assert 101 not in cli.folder_messages["INBOX"]
    assert 101 in cli.folder_messages["Deleted Messages"]
    assert 999 in cli.folder_messages["INBOX"]


def test_fetch_messages_peek_detailed_separates_incomplete_and_missing_uids() -> None:
    """验证 fetch_messages_peek_detailed 严格区分完整邮件、缺 BODY[] 的不完整响应与完全缺失的 UID。"""
    now = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)

    class PartialFetchIMAPClient(FakeIMAPClient):
        def fetch(self, messages, data):
            self.last_fetch_items = list(data)
            return {
                101: {
                    b"BODY[]": b"Subject: Msg 101\r\n\r\nHello 101",
                    b"FLAGS": (b"\\Seen",),
                    b"INTERNALDATE": now,
                },
                102: {
                    b"FLAGS": (b"\\Seen",),
                    b"INTERNALDATE": now,
                },
                # UID 103 完全未出现在响应字典中
            }

    provider = QQImapProvider(
        email_address="user@qq.com",
        auth_code="valid16charscode",
        client_factory=lambda **kwargs: PartialFetchIMAPClient(**kwargs),
    )

    with provider:
        detailed = provider.fetch_messages_peek_detailed("INBOX", [101, 102, 103])

    assert [m.uid for m in detailed.messages] == [101]
    assert detailed.incomplete_uids == (102,)
    assert detailed.missing_uids == (103,)

