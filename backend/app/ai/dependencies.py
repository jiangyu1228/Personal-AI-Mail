from sqlalchemy.orm import Session, sessionmaker

from app.ai.llm.client import LLMClient, OpenAICompatibleLLMClient
from app.core.config import get_settings
from app.core.database import get_session_factory


def get_ai_session_factory() -> sessionmaker[Session]:
    """返回 AI 分析短事务使用的独立会话工厂（测试可通过 dependency_overrides 替换）。"""
    return get_session_factory()


def build_default_llm_client() -> LLMClient | None:
    """根据当前环境配置构造 OpenAI 兼容 LLM 客户端；未配置 API Key 时返回 None。"""
    settings = get_settings()
    if not settings.llm_api_key.strip():
        return None
    return OpenAICompatibleLLMClient(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key.strip(),
        model=settings.llm_model,
        timeout_seconds=settings.llm_timeout_seconds,
        max_input_chars=settings.llm_max_input_chars,
    )


def get_llm_client() -> LLMClient | None:
    """FastAPI 依赖项：提供当前可用的云端 LLM 客户端（未配置时为 None）。"""
    return build_default_llm_client()
