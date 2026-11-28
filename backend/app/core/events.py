import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import threading
from typing import Literal
import uuid

logger = logging.getLogger(__name__)

EventType = Literal["mail.synced", "ai.analyzed", "sync.status"]


@dataclass(frozen=True)
class WorkspaceEvent:
    """工作区内用于通知客户端刷新的元数据事件。"""

    kind: EventType
    data: dict[str, object]


class WorkspaceEventBus:
    """进程内工作区事件总线，允许同步线程向异步订阅者发送事件。"""

    def __init__(self, *, queue_size: int = 64) -> None:
        if queue_size < 1:
            raise ValueError("queue_size must be positive")
        self._queue_size = queue_size
        self._lock = threading.Lock()
        self._subscribers: dict[
            uuid.UUID, dict[asyncio.Queue[WorkspaceEvent], asyncio.AbstractEventLoop]
        ] = {}

    @contextmanager
    def subscribe(self, workspace_id: uuid.UUID) -> Iterator[asyncio.Queue[WorkspaceEvent]]:
        """在当前事件循环注册有界队列，订阅任务退出时自动释放。"""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[WorkspaceEvent] = asyncio.Queue(maxsize=self._queue_size)
        with self._lock:
            self._subscribers.setdefault(workspace_id, {})[queue] = loop
        try:
            yield queue
        finally:
            with self._lock:
                subscribers = self._subscribers[workspace_id]
                del subscribers[queue]
                if not subscribers:
                    del self._subscribers[workspace_id]

    def publish(self, workspace_id: uuid.UUID, kind: EventType, data: dict[str, object]) -> None:
        """仅向目标工作区广播已提交的变更，发布者传入经筛选的元数据。"""
        with self._lock:
            subscribers = tuple(self._subscribers.get(workspace_id, {}).items())
        if not subscribers:
            return
        event = WorkspaceEvent(kind, {**data, "timestamp": datetime.now(UTC).isoformat()})
        for queue, loop in subscribers:
            try:
                loop.call_soon_threadsafe(self._deliver, queue, event)
            except RuntimeError:
                continue

    @staticmethod
    def _deliver(queue: asyncio.Queue[WorkspaceEvent], event: WorkspaceEvent) -> None:
        """在订阅者的循环交付，满队时保留最新通知。"""
        if queue.full():
            queue.get_nowait()
            queue.task_done()
        queue.put_nowait(event)


workspace_event_bus = WorkspaceEventBus()


def publish_workspace_event(
    workspace_id: uuid.UUID, kind: EventType, data: dict[str, object]
) -> None:
    """发送提交后的通知，广播失败与同步或 AI 的业务结果隔离。"""
    try:
        workspace_event_bus.publish(workspace_id, kind, data)
    except Exception as exc:
        logger.warning("Workspace event publish failed event=%s err=%s", kind, type(exc).__name__)
