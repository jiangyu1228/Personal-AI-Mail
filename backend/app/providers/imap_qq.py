from collections.abc import Callable
from datetime import UTC, date, datetime
import re
from typing import Any

import imapclient
from imapclient import imap_utf7
from imapclient.exceptions import IMAPClientError, LoginError

from app.core.config import get_settings
from app.core.exceptions import ExternalServiceError
from app.providers.base import (
    FetchedRawMessage,
    FolderInfo,
    FolderStatus,
    MailProvider,
)

_MOD_UTF7_RE = re.compile(r"&[A-Za-z0-9+,]+-")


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


class QQImapProvider(MailProvider):
    """QQ 邮箱 IMAP 协议实现（imap.qq.com:993 SSL + 16 位授权码）。"""

    def __init__(
        self,
        email_address: str,
        auth_code: str,
        *,
        host: str | None = None,
        port: int | None = None,
        timeout_seconds: float | None = None,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        settings = get_settings()
        self.email_address = email_address.strip()
        self._auth_code = auth_code.strip()
        self.host = host or settings.qq_imap_host
        self.port = port or settings.qq_imap_port
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else settings.imap_timeout_seconds
        )
        self._client_factory = client_factory or imapclient.IMAPClient
        self._client: Any | None = None

    def connect(self) -> None:
        """连接 QQ IMAP 服务器并完成登录，失败时确保释放底层连接且不回显授权码。"""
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
                "QQ 邮箱认证失败，请确认已在网页端开启 IMAP/SMTP 服务并填写正确的 16 位授权码",
                code="imap_auth_failed",
                status_code=400,
            ) from exc
        except (IMAPClientError, OSError, TimeoutError) as exc:
            self._safe_close(client)
            raise ExternalServiceError(
                "连接 QQ 邮箱 IMAP 服务器失败或超时，请稍后重试",
                code="imap_connection_failed",
                status_code=502,
            ) from exc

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
                "读取 QQ 邮箱文件夹列表失败",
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
        uid_next = status.get(b"UIDNEXT") or status.get("UIDNEXT") or 1
        return FolderStatus(uid_validity=int(uid_validity), uid_next=int(uid_next))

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
            uids = client.search([f"UID", f"{safe_min}:*"])
        except (IMAPClientError, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                "检索增量邮件 UID 列表失败",
                code="imap_incremental_search_failed",
            ) from exc
        return sorted(int(u) for u in uids if int(u) >= safe_min)

    def fetch_messages_peek(
        self, remote_folder: str, uids: list[int]
    ) -> list[FetchedRawMessage]:
        """使用 BODY.PEEK[] 只读拉取原始邮件字节流，绝不修改服务器已读状态。"""
        if not uids:
            return []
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
        for uid in uids:
            item = response.get(uid) or response.get(int(uid))
            if not item:
                continue
            raw_bytes = (
                item.get(b"BODY[]")
                or item.get("BODY[]")
                or item.get(b"BODY.PEEK[]")
                or item.get(b"RFC822")
            )
            if not isinstance(raw_bytes, (bytes, bytearray)):
                continue
            raw_flags = item.get(b"FLAGS") or item.get("FLAGS") or ()
            flags = tuple(_decode_flag(f) for f in raw_flags)
            internal_dt = item.get(b"INTERNALDATE") or item.get("INTERNALDATE")
            if isinstance(internal_dt, datetime) and internal_dt.tzinfo is None:
                internal_dt = internal_dt.replace(tzinfo=UTC)
            results.append(
                FetchedRawMessage(
                    uid=int(uid),
                    raw_bytes=bytes(raw_bytes),
                    flags=flags,
                    internal_date=internal_dt,
                )
            )
        return results

    def _resolve_trash_folder(self) -> str:
        """查找远端邮箱的垃圾箱文件夹 remote_id（优先 \\Trash 标志，次选常见名称）。"""
        folders = self.list_folders()
        for folder in folders:
            if any(f.lower() == "\\trash" for f in folder.flags):
                return folder.remote_id

        fallback_names = {
            "deleted messages",
            "trash",
            "deleted items",
            "已删除",
            "[gmail]/trash",
        }
        for folder in folders:
            if (
                folder.remote_id.strip().lower() in fallback_names
                or folder.name.strip().lower() in fallback_names
            ):
                return folder.remote_id

        raise ExternalServiceError(
            "未在 QQ 邮箱中找到垃圾箱文件夹，无法同步移入远端垃圾箱",
            code="imap_trash_folder_not_found",
        )

    def move_to_trash(self, remote_folder: str, uids: list[int]) -> int:
        """将指定 UID 列表从 remote_folder 移入 QQ 邮箱远端垃圾箱。"""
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
            if callable(move_fn):
                try:
                    move_fn(clean_uids, trash_folder)
                    return len(clean_uids)
                except IMAPClientError:
                    # 部分 IMAP 服务器不支持 RFC 6851 MOVE，安全降级为 COPY + DELETE + EXPUNGE
                    pass
            client.copy(clean_uids, trash_folder)
            client.delete_messages(clean_uids)
            client.expunge()
        except (IMAPClientError, OSError, TimeoutError) as exc:
            raise ExternalServiceError(
                "移动远端邮件至 QQ 邮箱垃圾箱失败，请稍后重试",
                code="imap_move_trash_failed",
            ) from exc
        return len(clean_uids)
