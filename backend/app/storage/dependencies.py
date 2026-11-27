from functools import lru_cache
import threading
import uuid

from app.core.config import get_settings
from app.storage.base import StorageBackend
from app.storage.local_disk import LocalDiskStorage

_storage_locks_guard = threading.Lock()
_workspace_storage_locks: dict[uuid.UUID, threading.Lock] = {}


@lru_cache
def _default_storage() -> StorageBackend:
    settings = get_settings()
    return LocalDiskStorage(settings.storage_base_dir)


def get_storage() -> StorageBackend:
    """获取对象存储后端实例（支持测试通过 dependency_overrides 替换）。"""
    return _default_storage()


def get_workspace_storage_lock(workspace_id: uuid.UUID) -> threading.Lock:
    """获取按 workspace_id 隔离的存储引用协调锁，防止并发同步与删盘在共享附件上产生竞态。"""
    with _storage_locks_guard:
        lock = _workspace_storage_locks.get(workspace_id)
        if lock is None:
            lock = threading.Lock()
            _workspace_storage_locks[workspace_id] = lock
        return lock
