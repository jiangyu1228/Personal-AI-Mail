from typing import Annotated
import uuid

from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.orm import Session, sessionmaker

from app.accounts.dependencies import get_provider_builder
from app.ai.dependencies import get_llm_client
from app.ai.llm.client import LLMClient
from app.ai.service import analyze_messages_batch
from app.auth.dependencies import get_current_workspace
from app.core.database import get_db
from app.models.identity import Workspace
from app.providers.factory import MailProviderBuilder
from app.storage.base import StorageBackend
from app.storage.dependencies import get_storage
from app.sync.dependencies import get_sync_batch_size, get_sync_session_factory
from app.sync.schemas import SyncModeParam, SyncRunOut
from app.sync.service import (
    create_sync_run,
    execute_sync_run,
    get_sync_run,
    list_sync_runs,
)

router = APIRouter(prefix="/sync", tags=["sync"])


@router.post("/accounts/{account_id}/trigger", response_model=SyncRunOut)
def trigger_account_sync_endpoint(
    account_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_sync_session_factory)
    ],
    provider_builder: Annotated[MailProviderBuilder, Depends(get_provider_builder)],
    storage: Annotated[StorageBackend, Depends(get_storage)],
    batch_size: Annotated[int, Depends(get_sync_batch_size)],
    llm_client: Annotated[LLMClient | None, Depends(get_llm_client)],
    mode: SyncModeParam = Query(default="auto"),
    background: bool = Query(default=True),
) -> SyncRunOut:
    """触发指定邮箱账号的邮件同步（默认后台异步执行，支持查询实时进度）。"""
    sync_run = create_sync_run(
        db,
        workspace_id=workspace.id,
        account_id=account_id,
        requested_mode=mode,
    )
    run_id = sync_run.id
    initial_out = SyncRunOut.model_validate(sync_run)
    # 彻底结束请求级会话中的挂起事务并清空本地 Identity Map，避免 idle in transaction 与陈旧缓存
    if db.in_transaction():
        db.commit()
    db.expunge_all()

    def _post_sync_ai(ws_id: uuid.UUID, saved_ids: list[uuid.UUID]) -> None:
        analyze_messages_batch(
            session_factory,
            workspace_id=ws_id,
            message_ids=saved_ids,
            llm_client=llm_client,
        )

    if background:
        background_tasks.add_task(
            execute_sync_run,
            run_id=run_id,
            requested_mode=mode,
            session_factory=session_factory,
            provider_builder=provider_builder,
            storage=storage,
            batch_size=batch_size,
            on_messages_saved=_post_sync_ai,
        )
        return initial_out

    execute_sync_run(
        run_id=run_id,
        requested_mode=mode,
        session_factory=session_factory,
        provider_builder=provider_builder,
        storage=storage,
        batch_size=batch_size,
        on_messages_saved=_post_sync_ai,
    )
    updated_run = get_sync_run(db, workspace_id=workspace.id, run_id=run_id)
    return SyncRunOut.model_validate(updated_run)


@router.get("/runs", response_model=list[SyncRunOut])
def list_sync_runs_endpoint(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    account_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
) -> list[SyncRunOut]:
    """查询当前工作区的最近同步任务列表。"""
    runs = list_sync_runs(
        db, workspace_id=workspace.id, account_id=account_id, limit=limit
    )
    return [SyncRunOut.model_validate(r) for r in runs]


@router.get("/runs/{run_id}", response_model=SyncRunOut)
def get_sync_run_endpoint(
    run_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> SyncRunOut:
    """查询单次同步任务的最新状态与进度。"""
    run = get_sync_run(db, workspace_id=workspace.id, run_id=run_id)
    return SyncRunOut.model_validate(run)
