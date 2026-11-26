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
