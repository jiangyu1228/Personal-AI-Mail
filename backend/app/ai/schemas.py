from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator

RuleTypeLiteral = Literal[
    "sender_blacklist", "domain_blacklist", "keyword_block"
]


class AIFilterRuleCreate(BaseModel):
    """创建本地敏感拦截规则请求体。"""

    rule_type: RuleTypeLiteral
    pattern: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=255)
    is_enabled: bool = True

    @field_validator("pattern")
    @classmethod
    def _strip_pattern(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("规则匹配内容不能为空")
        return cleaned


class AIFilterRuleUpdate(BaseModel):
    """更新本地敏感拦截规则请求体。"""

    rule_type: RuleTypeLiteral | None = None
    pattern: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=255)
    is_enabled: bool | None = None

    @field_validator("pattern")
    @classmethod
    def _strip_optional_pattern(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("规则匹配内容不能为空")
        return cleaned


class AIFilterRuleOut(BaseModel):
    """敏感拦截规则响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    rule_type: str
    pattern: str
    is_enabled: bool
    description: str | None = None
    created_at: datetime


class ImportDefaultRulesOut(BaseModel):
    """一键导入推荐默认拦截规则响应模型。"""

    created_count: int
    total_rules: int


class AIActionItemOut(BaseModel):
    """单条 AI 提取待办事项。"""

    title: str
    due_hint: str | None = None


class AIAnalysisOut(BaseModel):
    """单封邮件 AI 分析结果响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    message_id: uuid.UUID
    category: str | None = None
    summary: str | None = None
    action_items: list[dict[str, str | None]] = Field(default_factory=list)
    model_name: str | None = None
    status: str
    created_at: datetime
    updated_at: datetime


class AnalyzePendingOut(BaseModel):
    """批量补跑未分析邮件响应模型。"""

    queued_count: int
    background: bool


class DraftReplyRequest(BaseModel):
    """AI 辅助回复拟稿请求体。"""

    instruction: str | None = Field(default=None, max_length=500)


class DraftReplyOut(BaseModel):
    """AI 辅助回复拟稿响应模型（仅作编辑器草稿，不直接发送）。"""

    subject: str
    body_text: str
    model_name: str
