from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.database import get_session_factory


def get_sync_session_factory() -> sessionmaker[Session]:
    """获取同步引擎使用的短事务 Session 工厂。"""
    return get_session_factory()


def get_sync_batch_size() -> int:
    """获取单批拉取邮件数量（默认 25 封，处于 20~50 封区间）。"""
    return get_settings().sync_batch_size
