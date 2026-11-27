from sqlalchemy.orm import Session, sessionmaker

from app.core.database import get_session_factory
from app.providers.factory import (
    MailProviderBuilder,
    MailSenderBuilder,
    build_mail_provider,
    build_mail_sender,
)


def get_approvals_session_factory() -> sessionmaker[Session]:
    """获取审批执行短事务使用的独立 Session 工厂。"""
    return get_session_factory()


def get_mail_sender_builder() -> MailSenderBuilder:
    """获取 SMTP 邮件发送器构造工厂（测试可通过 dependency_overrides 注入 Mock）。"""
    return build_mail_sender


def get_approvals_provider_builder() -> MailProviderBuilder:
    """获取用于可选远端垃圾箱联动的 MailProvider 构造工厂（支持测试 Mock）。"""
    return build_mail_provider
