from datetime import datetime
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CreateSendMailApprovalRequest(BaseModel):
    """创建待人工二次确认的发信审批单请求体。"""

    idempotency_key: str = Field(min_length=1, max_length=128)
    account_id: uuid.UUID
    reply_to_message_id: uuid.UUID | None = None
    to_recipients: list[str] = Field(min_length=1, max_length=50)
    cc_recipients: list[str] = Field(default_factory=list, max_length=50)
    subject: str = Field(default="", max_length=500)
    body_text: str = Field(default="", max_length=50000)

    @field_validator("idempotency_key")
    @classmethod
    def _strip_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("idempotency_key 不能为空")
        return cleaned


class CreateDeleteMailApprovalRequest(BaseModel):
    """创建待人工二次确认的永久删除审批单请求体。"""

    idempotency_key: str = Field(min_length=1, max_length=128)
    message_ids: list[uuid.UUID] = Field(min_length=1, max_length=50)
    sync_remote_trash: bool = False

    @field_validator("idempotency_key")
    @classmethod
    def _strip_key(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("idempotency_key 不能为空")
        return cleaned

    @field_validator("message_ids")
    @classmethod
    def _deduplicate_ids(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        seen: set[uuid.UUID] = set()
        deduped: list[uuid.UUID] = []
        for item in value:
            if item not in seen:
                seen.add(item)
                deduped.append(item)
        return deduped


class ReconcileApprovalRequest(BaseModel):
    """人工核实外部执行结果后的中断审批单结案请求体。"""

    resolution: Literal["mark_executed", "mark_failed"]
    note: str | None = Field(default=None, max_length=500)
    expected_updated_at: datetime | None = None


class ApprovalOut(BaseModel):
    """高危操作（发信/删信）审批单响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    action_type: str
    status: str
    payload: dict[str, Any]
    executed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
