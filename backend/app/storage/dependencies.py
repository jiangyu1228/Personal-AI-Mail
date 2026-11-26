from functools import lru_cache

from app.core.config import get_settings
from app.storage.base import StorageBackend
from app.storage.local_disk import LocalDiskStorage


@lru_cache
def _default_storage() -> StorageBackend:
    settings = get_settings()
    return LocalDiskStorage(settings.storage_base_dir)


def get_storage() -> StorageBackend:
    """获取对象存储后端实例（支持测试通过 dependency_overrides 替换）。"""
    return _default_storage()
