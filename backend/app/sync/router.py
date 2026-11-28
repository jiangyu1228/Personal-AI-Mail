from collections.abc import Callable
from functools import partial
import logging
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, Query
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
from app.sync.scheduler import sync_scheduler
from app.sync.schemas import SyncModeParam, SyncRunOut, TriggerAllSyncOut
from app.sync.service import (
    create_sync_run,
    create_workspace_sync_runs,
    execute_sync_run,
    fail_unfinished_sync_run,
    get_sync_run,
    list_sync_runs,
)

router = APIRouter(prefix="/sync", tags=["sync"])
logger = logging.getLogger(__name__)


def _get_sync_runner(
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_sync_session_factory)
    ],
    provider_builder: Annotated[MailProviderBuilder, Depends(get_provider_builder)],
    storage: Annotated[StorageBackend, Depends(get_storage)],
    batch_size: Annotated[int, Depends(get_sync_batch_size)],
    llm_client: Annotated[LLMClient | None, Depends(get_llm_client)],
) -> Callable[[uuid.UUID, str], None]:
    """为手动同步提供可在请求会话关闭后独立执行的入口。"""
    def post_sync_ai(workspace_id: uuid.UUID, saved_ids: list[uuid.UUID]) -> None:
        """同步完成后按原有规则分析新邮件。"""
        analyze_messages_batch(
            session_factory,
            workspace_id=workspace_id,
            message_ids=saved_ids,
            llm_client=llm_client,
        )

    def run_sync(run_id: uuid.UUID, mode: str) -> None:
        """执行已入队的同步任务。"""
        execute_sync_run(
            run_id=run_id,
            requested_mode=mode,
            session_factory=session_factory,
            provider_builder=provider_builder,
            storage=storage,
            batch_size=batch_size,
            on_messages_saved=post_sync_ai,
        )

    return run_sync


@router.post("/accounts/{account_id}/trigger", response_model=SyncRunOut)
def trigger_account_sync_endpoint(
    account_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_sync_session_factory)],
    run_sync: Annotated[Callable[[uuid.UUID, str], None], Depends(_get_sync_runner)],
    mode: SyncModeParam = Query(default="auto"),
    background: bool = Query(default=True),
) -> SyncRunOut:
    """触发指定邮箱账号的邮件同步（默认非阻塞提交至专用后台线程池，支持查询实时进度）。"""
    workspace_id = workspace.id
    sync_run = create_sync_run(
        db,
        workspace_id=workspace_id,
        account_id=account_id,
        requested_mode=mode,
    )
    run_id = sync_run.id
    initial_out = SyncRunOut.model_validate(sync_run)
    # 彻底结束请求级会话中的挂起事务并清空本地 Identity Map，避免 idle in transaction 与陈旧缓存
    if db.in_transaction():
        db.commit()
    db.expunge_all()

    if background:
        _dispatch_sync_batch(run_sync, [run_id], session_factory, mode)
        return initial_out

    run_sync(run_id, mode)
    updated_run = get_sync_run(db, workspace_id=workspace_id, run_id=run_id)
    return SyncRunOut.model_validate(updated_run)


def _dispatch_sync_batch(
    run_sync: Callable[[uuid.UUID, str], None],
    run_ids: list[uuid.UUID],
    session_factory: sessionmaker[Session],
    mode: str = "auto",
) -> None:
    """非阻塞将已入队任务提交至专用同步线程池，避免拖长 HTTP 请求与 Keep-Alive 连接。

    若提交阶段失败（如服务正在停机），立即回写对应 SyncRun 为 failed 防止任务悬挂。
    """
    for run_id in run_ids:
        try:
            sync_scheduler.submit_sync(
                partial(run_sync, run_id, mode), run_id=run_id, session_factory=session_factory
            )
        except Exception as exc:
            logger.warning("Background sync dispatch failed run_id=%s err=%s", run_id, type(exc).__name__)
            try:
                fail_unfinished_sync_run(session_factory, run_id)
            except Exception as record_exc:
                logger.warning(
                    "Failed to record sync dispatch failure run_id=%s err=%s",
                    run_id,
                    type(record_exc).__name__,
                )


@router.post("/trigger-all", response_model=TriggerAllSyncOut)
def trigger_all_sync_endpoint(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_sync_session_factory)],
    run_sync: Annotated[Callable[[uuid.UUID, str], None], Depends(_get_sync_runner)],
) -> TriggerAllSyncOut:
    """为本工作区的可用账号入队并立即提交后台线程池，已有待处理任务的账号返回跳过原因。"""
    result = create_workspace_sync_runs(db, workspace_id=workspace.id)
    if result.triggered:
        _dispatch_sync_batch(
            run_sync, [run.id for run in result.triggered], session_factory
        )
    return result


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
