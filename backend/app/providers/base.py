from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from types import TracebackType

from app.core.exceptions import AppError


@dataclass(frozen=True)
class FolderInfo:
    """邮箱文件夹基础信息。"""

    remote_id: str
    name: str
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class FolderStatus:
    """IMAP 文件夹同步游标。服务端未提供 UIDNEXT 时，数值仅用于搜索兜底。"""

    uid_validity: int
    uid_next: int
    uid_next_known: bool = True


@dataclass(frozen=True)
class FetchedRawMessage:
    """通过 BODY.PEEK[] 拉取到的单封原始邮件数据。"""

    uid: int
    raw_bytes: bytes
    flags: tuple[str, ...] = ()
    internal_date: datetime | None = None


@dataclass(frozen=True)
class FetchBatchResult:
    """单批次只读拉取邮件的详细结果，区分完整邮件、缺正文的不完整响应与远端缺失 UID。"""

    messages: list[FetchedRawMessage]
    incomplete_uids: tuple[int, ...] = ()
    missing_uids: tuple[int, ...] = ()


class MailProvider(ABC):
    """邮箱协议抽象基类，隔离 IMAP/SMTP 具体服务商协议差异。"""

    def __enter__(self) -> "MailProvider":
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    @abstractmethod
    def connect(self) -> None:
        """建立底层网络连接并完成认证。"""

    @abstractmethod
    def close(self) -> None:
        """关闭底层网络连接并释放资源。"""

    @abstractmethod
    def verify_login(self) -> None:
        """校验邮箱账号与授权码是否有效。"""

    @abstractmethod
    def list_folders(self) -> list[FolderInfo]:
        """列出账号下全部邮箱文件夹（名称解码为可读 Unicode）。"""

    @abstractmethod
    def get_folder_status(self, remote_folder: str) -> FolderStatus:
        """获取指定文件夹当前的 UIDVALIDITY 与 UIDNEXT。"""

    @abstractmethod
    def search_uids_since(self, remote_folder: str, since_date: date) -> list[int]:
        """查询指定日期（含）以来的邮件 UID 升序列表。"""

    @abstractmethod
    def search_uids_after(self, remote_folder: str, min_uid: int) -> list[int]:
        """查询大于等于指定 min_uid 的增量邮件 UID 升序列表。"""

    @abstractmethod
    def fetch_messages_peek(
        self, remote_folder: str, uids: list[int]
    ) -> list[FetchedRawMessage]:
        """以只读不改状态方式（BODY.PEEK[]）批量拉取指定 UID 的原始邮件。"""

    def fetch_messages_peek_detailed(
        self, remote_folder: str, uids: list[int]
    ) -> FetchBatchResult:
        """以只读方式批量拉取原始邮件，并区分不完整响应与远端缺失 UID。

        默认实现调用 fetch_messages_peek 并将未返回的 UID 归入 missing_uids，
        确保所有既有 MailProvider 子类与测试桩无需修改即可保持 100% 兼容。
        """
        msgs = self.fetch_messages_peek(remote_folder, uids)
        returned_uids = {int(m.uid) for m in msgs}
        return FetchBatchResult(
            messages=msgs,
            incomplete_uids=(),
            missing_uids=tuple(
                dict.fromkeys(int(u) for u in uids if int(u) not in returned_uids)
            ),
        )

    def move_to_trash(self, remote_folder: str, uids: list[int]) -> int:
        """将指定 UID 邮件移入远端垃圾箱（仅在人工二次确认删信审批后显式调用）。

        默认抛出不支持错误以保持所有既有 MailProvider 子类向后兼容。
        """
        raise AppError(
            "当前邮箱服务商暂不支持远端移入垃圾箱",
            code="remote_trash_not_supported",
            status_code=400,
        )


@dataclass(frozen=True)
class OutboundEmailMessage:
    """待通过 SMTP 发送的标准纯文本外发邮件载荷。"""

    from_email: str
    to_recipients: tuple[str, ...]
    cc_recipients: tuple[str, ...] = ()
    subject: str = ""
    body_text: str = ""
    in_reply_to: str | None = None
    references: tuple[str, ...] = ()


@dataclass(frozen=True)
class SentMailReceipt:
    """SMTP 发送成功后的协议回执信息。"""

    internet_message_id: str


class MailSender(ABC):
    """邮箱外发协议抽象基类，隔离具体服务商 SMTP 细节。"""

    def __enter__(self) -> "MailSender":
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    @abstractmethod
    def connect(self) -> None:
        """建立 SMTP 安全连接并完成认证。"""

    @abstractmethod
    def close(self) -> None:
        """关闭 SMTP 连接并释放客户端资源。"""

    @abstractmethod
    def send_message(self, message: OutboundEmailMessage) -> SentMailReceipt:
        """发送单封外发邮件并返回生成的 Message-ID 回执。"""
