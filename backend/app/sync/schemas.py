from datetime import datetime
from typing import Any, Literal
import uuid

from pydantic import BaseModel, ConfigDict

SyncModeParam = Literal["auto", "initial", "incremental", "reconcile"]


class SyncRunOut(BaseModel):
    """同步运行任务状态响应模型。"""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    account_id: uuid.UUID
    mode: str
    status: str
    progress: dict[str, Any]
    error_code: str | None = None
    created_at: datetime
    finished_at: datetime | None = None


class SyncTriggerSkipOut(BaseModel):
    """本次未创建任务的工作区账号与原因。"""

    account_id: uuid.UUID
    reason: Literal["sync_already_running", "account_disconnected", "not_found"]


class TriggerAllSyncOut(BaseModel):
    """批量触发后已入队的任务与跳过的账号。"""

    triggered: list[SyncRunOut]
    skipped: list[SyncTriggerSkipOut]
