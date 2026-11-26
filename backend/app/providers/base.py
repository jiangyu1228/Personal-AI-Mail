from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from types import TracebackType


@dataclass(frozen=True)
class FolderInfo:
    """邮箱文件夹基础信息。"""

    remote_id: str
    name: str
    flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class FolderStatus:
    """IMAP 文件夹同步游标状态（UIDVALIDITY 与 UIDNEXT）。"""

    uid_validity: int
    uid_next: int


@dataclass(frozen=True)
class FetchedRawMessage:
    """通过 BODY.PEEK[] 拉取到的单封原始邮件数据。"""

    uid: int
    raw_bytes: bytes
    flags: tuple[str, ...] = ()
    internal_date: datetime | None = None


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
