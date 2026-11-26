from app.providers.factory import MailProviderBuilder, build_mail_provider


def get_provider_builder() -> MailProviderBuilder:
    """提供可注入的 MailProvider 工厂函数，便于测试替换外部 IMAP 连接。"""
    return build_mail_provider
