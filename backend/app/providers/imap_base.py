"""通用 IMAP4 SSL 邮箱协议基类。

封装 imapclient 连接生命周期、Modified UTF-7 文件夹解码、BODY.PEEK[] 只读拉取、
不完整/缺失 UID 分类识别，以及受 MOVE / UIDPLUS 能力保护的安全移入远端垃圾箱逻辑。
"""

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
import re
from typing import Any

import imapclient
from imapclient import imap_utf7
from imapclient.exceptions import IMAPClientAbortError, IMAPClientError, LoginError

from app.core.config import get_settings
from app.core.exceptions import ExternalServiceError
from app.providers.base import (
    FetchBatchResult,
    FetchedRawMessage,
    FolderInfo,
    FolderStatus,
    MailProvider,
)

_MOD_UTF7_RE = re.compile(r"&[A-Za-z0-9+,]+-")

DEFAULT_TRASH_FOLDER_CANDIDATES: tuple[str, ...] = (
    "deleted messages",
    "trash",
    "deleted items",
    "已删除",
    "已删除邮件",
    "[gmail]/trash",
    "[gmail]/bin",
    "[google mail]/trash",
    "[google mail]/bin",
)


def decode_modified_utf7(raw_name: str | bytes) -> str:
    """将 IMAP Modified UTF-7 文件夹名安全解码为可读中文/Unicode。

    兼容 imapclient 已提前解码的字符串以及仍保留 &...- 编码的字符串或字节串。
    """
    if isinstance(raw_name, bytes):
        try:
            return imap_utf7.decode(raw_name)
        except Exception:
            return raw_name.decode("utf-8", errors="replace")

    if _MOD_UTF7_RE.search(raw_name):
        try:
            return imap_utf7.decode(raw_name.encode("ascii"))
        except Exception:
            return raw_name
    return raw_name


def _decode_flag(flag: str | bytes) -> str:
    if isinstance(flag, bytes):
        return flag.decode("ascii", errors="replace")
    return flag


def _client_has_capability(client: Any, cap_name: str) -> bool:
    """探测 IMAP 客户端是否声明支持指定扩展能力（大小写不敏感，兼容 bytes/str 与测试桩）。

    约束：仅接受 has_capability 返回明确的 bool，避免未配置的占位对象被误判为具备该能力。
    """
    normalized = cap_name.strip().upper()
    if not normalized:
        return False

    has_cap_fn = getattr(client, "has_capability", None)
    if callable(has_cap_fn):
        res = has_cap_fn(normalized)
        if not isinstance(res, bool):
            return False
        if res:
            return True
        res_bytes = has_cap_fn(normalized.encode("ascii"))
        return isinstance(res_bytes, bool) and res_bytes

    caps_attr = getattr(client, "capabilities", None)
    raw_caps = caps_attr() if callable(caps_attr) else caps_attr
    if isinstance(raw_caps, (set, frozenset, list, tuple)):
        for item in raw_caps:
            decoded = (
                item.decode("ascii", errors="ignore").upper()
                if isinstance(item, (bytes, bytearray))
                else str(item).upper()
            )
            if decoded == normalized:
                return True
    return False


class GenericImapProvider(MailProvider):
    """通用 IMAP over SSL 协议基类，供 QQ 邮箱、Gmail 等标准 IMAP 服务商继承复用。"""

    def __init__(
        self,
        email_address: str,
        auth_code: str,
        *,
        host: str,
        port: int = 993,
        timeout_seconds: float | None = None,
        client_factory: Callable[..., Any] | None = None,
        provider_label: str = "IMAP 邮箱",
        auth_error_message: str | None = None,
        connection_error_message: str | None = None,
        trash_folder_candidates: Sequence[str] | None = None,
    ) -> None:
        settings = get_settings()
        self.email_address = email_address.strip()
        self._auth_code = auth_code.strip()
        self.host = host
        self.port = port
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.imap_timeout_seconds
        )
        self._client_factory = client_factory or imapclient.IMAPClient
        self._provider_label = provider_label
        self._auth_error_message = auth_error_message or (
            f"{provider_label}认证失败，请检查 IMAP 服务开关与授权凭据是否正确"
        )
        self._connection_error_message = connection_error_message or (
            f"连接 {provider_label} IMAP 服务器失败或超时，请稍后重试"
        )
        self._trash_folder_candidates = tuple(
            item.strip().lower()
            for item in (trash_folder_candidates or DEFAULT_TRASH_FOLDER_CANDIDATES)
        )
        self._client: Any | None = None

    def connect(self) -> None:
        """连接 IMAP 服务器并完成认证，失败时确保释放底层连接且绝不回显授权码。"""
        if self._client is not None:
            return
        client = None
        try:
            client = self._client_factory(
                host=self.host,
                port=self.port,
                use_uid=True,
                ssl=True,
                timeout=self.timeout_seconds,
            )
            client.login(self.email_address, self._auth_code)
            self._client = client
        except LoginError as exc:
            self._safe_close(client)
            raise ExternalServiceError(
                self._auth_error_message,
                code="imap_auth_failed",
                status_code=400,
            ) from exc
        except (IMAPClientError, OSError, TimeoutError) as exc:
            self._safe_close(client)
            raise ExternalServiceError(
                self._connection_error_message,
                code="imap_connection_failed",
                status_code=502,
            ) from exc
        except BaseException:
            self._safe_close(client)
            raise

    @staticmethod
    def _safe_close(client: Any | None) -> None:
        if client is None:
            return
        try:
            client.logout()
        except Exception:
            shutdown = getattr(client, "shutdown", None)
            if callable(shutdown):
                try:
                    shutdown()
                except Exception:
                    pass

    def close(self) -> None:
        """安全退出 IMAP 会话并释放连接。"""
        client, self._client = self._client, None
        self._safe_close(client)

    def _ensure_client(self) -> Any:
        if self._client is None:
            self.connect()
        return self._client

    def verify_login(self) -> None:
        """验证登录连通性。"""
        self._ensure_client()

    def list_folders(self) -> list[FolderInfo]:
        """获取全部文件夹并解码中文 Modified UTF-7 名称。"""
        client = self._ensure_client()
        try:
            raw_folders = client.list_folders()
        except (IMAPClientError, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                f"读取{self._provider_label}文件夹列表失败",
                code="imap_list_folders_failed",
            ) from exc

        results: list[FolderInfo] = []
        for flags, _delimiter, raw_name in raw_folders:
            remote_id = (
                raw_name.decode("ascii", errors="replace")
                if isinstance(raw_name, bytes)
                else str(raw_name)
            )
            decoded_name = decode_modified_utf7(raw_name)
            decoded_flags = tuple(_decode_flag(f) for f in (flags or ()))
            results.append(
                FolderInfo(remote_id=remote_id, name=decoded_name, flags=decoded_flags)
            )
        return results

    def get_folder_status(self, remote_folder: str) -> FolderStatus:
        """查询指定文件夹的 UIDVALIDITY 与 UIDNEXT。"""
        client = self._ensure_client()
        try:
            status = client.folder_status(remote_folder, ["UIDVALIDITY", "UIDNEXT"])
        except (IMAPClientError, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                "获取邮箱文件夹同步状态失败",
                code="imap_folder_status_failed",
            ) from exc

        uid_validity = status.get(b"UIDVALIDITY") or status.get("UIDVALIDITY") or 0
        uid_next = int(status.get(b"UIDNEXT") or status.get("UIDNEXT") or 0)
        return FolderStatus(
            uid_validity=int(uid_validity),
            uid_next=max(1, uid_next),
            uid_next_known=uid_next > 0,
        )

    def search_uids_since(self, remote_folder: str, since_date: date) -> list[int]:
        """以只读方式进入文件夹并检索 since_date 起的所有邮件 UID（升序）。"""
        client = self._ensure_client()
        try:
            client.select_folder(remote_folder, readonly=True)
            uids = client.search(["SINCE", since_date])
        except (IMAPClientError, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                "检索近期邮件 UID 列表失败",
                code="imap_search_failed",
            ) from exc
        return sorted(int(u) for u in uids)

    def search_uids_after(self, remote_folder: str, min_uid: int) -> list[int]:
        """以只读方式检索大于等于 min_uid 的增量邮件 UID（升序）。

        注意：根据 RFC 3501，当邮箱最大 UID 小于 min_uid 时，`UID <min_uid>:*`
        仍会返回最大那封邮件的 UID，因此必须在本地严格过滤 `uid >= min_uid`。
        """
        client = self._ensure_client()
        safe_min = max(1, int(min_uid))
        try:
            client.select_folder(remote_folder, readonly=True)
            uids = client.search(["UID", f"{safe_min}:*"])
        except (IMAPClientError, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                "检索增量邮件 UID 列表失败",
                code="imap_incremental_search_failed",
            ) from exc
        return sorted(int(u) for u in uids if int(u) >= safe_min)

    def fetch_messages_peek_detailed(
        self, remote_folder: str, uids: list[int]
    ) -> FetchBatchResult:
        """使用 BODY.PEEK[] 只读拉取原始邮件字节流，并区分完整响应、缺正文的不完整响应与远端缺失 UID。

        判定规则（审计 #7）：
        1. 响应中完全不含该 UID 键 -> missing_uids（如远端已物理清除）；
        2. 响应中存在该 UID 键但非字典或缺少合法 bytes/bytearray 正文（如仅返回 FLAGS） -> incomplete_uids；
        3. 正文为合法 bytes/bytearray -> messages。
        """
        if not uids:
            return FetchBatchResult(messages=[], incomplete_uids=(), missing_uids=())
        client = self._ensure_client()
        try:
            client.select_folder(remote_folder, readonly=True)
            response = client.fetch(uids, ["BODY.PEEK[]", "FLAGS", "INTERNALDATE"])
        except (IMAPClientError, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                "批量拉取邮件原文失败",
                code="imap_fetch_failed",
            ) from exc

        results: list[FetchedRawMessage] = []
        incomplete_uids: list[int] = []
        missing_uids: list[int] = []
        for uid in uids:
            uid_int = int(uid)
            if uid not in response and uid_int not in response:
                missing_uids.append(uid_int)
                continue
            item = response[uid] if uid in response else response[uid_int]
            if not isinstance(item, dict):
                incomplete_uids.append(uid_int)
                continue
            raw_bytes = None
            for body_key in (
                b"BODY[]",
                "BODY[]",
                b"BODY.PEEK[]",
                "BODY.PEEK[]",
                b"RFC822",
                "RFC822",
            ):
                val = item.get(body_key)
                if val is not None:
                    raw_bytes = val
                    break
            if not isinstance(raw_bytes, (bytes, bytearray)):
                incomplete_uids.append(uid_int)
                continue
            raw_flags = item.get(b"FLAGS") or item.get("FLAGS") or ()
            flags = tuple(_decode_flag(f) for f in raw_flags)
            internal_dt = item.get(b"INTERNALDATE") or item.get("INTERNALDATE")
            if isinstance(internal_dt, datetime) and internal_dt.tzinfo is None:
                internal_dt = internal_dt.replace(tzinfo=UTC)
            results.append(
                FetchedRawMessage(
                    uid=uid_int,
                    raw_bytes=bytes(raw_bytes),
                    flags=flags,
                    internal_date=internal_dt,
                )
            )
        return FetchBatchResult(
            messages=results,
            incomplete_uids=tuple(dict.fromkeys(incomplete_uids)),
            missing_uids=tuple(dict.fromkeys(missing_uids)),
        )

    def fetch_messages_peek(
        self, remote_folder: str, uids: list[int]
    ) -> list[FetchedRawMessage]:
        """使用 BODY.PEEK[] 只读拉取原始邮件字节流，绝不修改服务器已读状态。"""
        return self.fetch_messages_peek_detailed(remote_folder, uids).messages

    def _resolve_trash_folder(self) -> str:
        """查找远端邮箱的垃圾箱文件夹 remote_id（优先 \\Trash 标志，次选常见名称）。"""
        folders = self.list_folders()
        for folder in folders:
            if any(f.lower() == "\\trash" for f in folder.flags):
                return folder.remote_id

        fallback_names = set(self._trash_folder_candidates)
        for folder in folders:
            if (
                folder.remote_id.strip().lower() in fallback_names
                or folder.name.strip().lower() in fallback_names
            ):
                return folder.remote_id

        raise ExternalServiceError(
            f"未在{self._provider_label}中找到垃圾箱文件夹，无法同步移入远端垃圾箱",
            code="imap_trash_folder_not_found",
        )

    def move_to_trash(self, remote_folder: str, uids: list[int]) -> int:
        """将指定 UID 列表从 remote_folder 安全移入远端垃圾箱。

        安全约束（审计 #4）：
        1. 优先尝试 RFC 6851 MOVE 原子移动审批 UID；
        2. 若 MOVE 不可用或报 IMAPClientError，必须先前置确认具备 RFC 4315 UIDPLUS
           能力且提供可调用的 uid_expunge，仅对目标 UID 执行 COPY + DELETE + UID EXPUNGE；
        3. 若 MOVE 与 UIDPLUS 均不可用，在任何写操作前中止并抛出异常，严禁调用无参
           EXPUNGE，防止误清除同文件夹内其他已被预标 \\Deleted 的非审批邮件。
        """
        clean_uids = [int(u) for u in uids if int(u) > 0]
        if not clean_uids:
            return 0

        client = self._ensure_client()
        trash_folder = self._resolve_trash_folder()
        if remote_folder == trash_folder:
            return len(clean_uids)

        try:
            client.select_folder(remote_folder, readonly=False)
            move_fn = getattr(client, "move", None)
            has_cap_source = callable(getattr(client, "has_capability", None)) or (
                getattr(client, "capabilities", None) is not None
            )
            if callable(move_fn) and (
                not has_cap_source or _client_has_capability(client, "MOVE")
            ):
                try:
                    move_fn(clean_uids, trash_folder)
                    return len(clean_uids)
                except IMAPClientAbortError:
                    raise
                except IMAPClientError:
                    # 部分 IMAP 服务器不支持或拒绝 RFC 6851 MOVE，继续探测 UIDPLUS 安全降级
                    pass

            uid_expunge_fn = getattr(client, "uid_expunge", None)
            if not (
                _client_has_capability(client, "UIDPLUS") and callable(uid_expunge_fn)
            ):
                raise ExternalServiceError(
                    "当前邮箱服务器不支持按 UID 安全移入垃圾箱（缺少 MOVE 与 UIDPLUS 能力），已中止远端联动以防误删其他邮件",
                    code="imap_safe_move_not_supported",
                    status_code=400,
                )

            client.copy(clean_uids, trash_folder)
            client.delete_messages(clean_uids)
            uid_expunge_fn(clean_uids)
        except ExternalServiceError:
            raise
        except (IMAPClientError, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                f"移动远端邮件至{self._provider_label}垃圾箱失败，请稍后重试",
                code="imap_move_trash_failed",
            ) from exc
        return len(clean_uids)
