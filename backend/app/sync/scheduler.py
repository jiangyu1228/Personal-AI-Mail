from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
import logging
import uuid

from apscheduler.schedulers.background import BackgroundScheduler
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.ai.dependencies import build_default_llm_client
from app.ai.service import analyze_messages_batch
from app.approvals.service import (
    recover_stalled_approvals,
    retry_pending_storage_cleanups,
)
from app.core.config import get_settings
from app.core.database import get_session_factory
from app.models.identity import EmailAccount, utc_now
from app.models.sync import SyncRun
from app.providers.factory import build_mail_provider
from app.storage.dependencies import get_storage
from app.sync.service import create_sync_run, execute_sync_run, fail_unfinished_sync_run

logger = logging.getLogger("app.sync.scheduler")


class SyncSchedulerManager:
    """进程内 APScheduler 定时同步管理器（生命周期绑定至 FastAPI lifespan）。"""

    def __init__(self) -> None:
        self._scheduler: BackgroundScheduler | None = None
        self._workers: ThreadPoolExecutor | None = None

    def submit_sync(
        self, task: Callable[[], None], *, run_id: uuid.UUID, session_factory: sessionmaker[Session]
    ) -> Future[None]:
        """提交后台同步，共享专用并发额度并避开处理 API 请求的线程池。"""
        workers = self._workers
        if workers is None:
            raise RuntimeError("后台同步线程池尚未启动")

        def execute() -> None:
            """兜底记录同步服务未能处理的异常。"""
            try:
                task()
            except Exception as exc:
                logger.warning("Background sync failed run_id=%s err=%s", run_id, type(exc).__name__)
                try:
                    fail_unfinished_sync_run(session_factory, run_id)
                except Exception as record_exc:
                    logger.warning(
                        "Failed to record sync failure run_id=%s err=%s",
                        run_id, type(record_exc).__name__,
                    )

        return workers.submit(execute)

    def recover_interrupted_runs(self) -> None:
        """应用启动时清理上次异常退出遗留的 pending/running 同步记录与卡死的审批单。"""
        session_factory = get_session_factory()
        with session_factory() as db:
            db.execute(
                update(SyncRun)
                .where(SyncRun.status.in_(("pending", "running")))
                .values(
                    status="failed",
                    error_code="interrupted_on_restart",
                    finished_at=utc_now(),
                )
            )
            db.commit()
        recover_stalled_approvals(session_factory, stale_after_seconds=0)

    def poll_connected_accounts(self) -> None:
        """轮询所有处于 connected 状态的邮箱账号执行增量/断点续传同步，并巡检超时审批单与待清理磁盘队列。"""
        settings = get_settings()
        session_factory = get_session_factory()
        storage = get_storage()

        try:
            recover_stalled_approvals(session_factory, stale_after_seconds=300)
        except Exception as exc:
            logger.warning(
                "Scheduled approval stall recovery failed err=%s",
                type(exc).__name__,
            )

        try:
            cleanup_summary = retry_pending_storage_cleanups(
                session_factory, storage=storage
            )
            if (
                cleanup_summary["completed"]
                or cleanup_summary["skipped_referenced"]
                or cleanup_summary["failed"]
            ):
                logger.info(
                    "Scheduled storage cleanup retry completed=%d skipped_referenced=%d failed=%d",
                    cleanup_summary["completed"],
                    cleanup_summary["skipped_referenced"],
                    cleanup_summary["failed"],
                )
        except Exception as exc:
            logger.warning(
                "Scheduled storage cleanup retry failed err=%s",
                type(exc).__name__,
            )

        with session_factory() as db:
            accounts = list(
                db.scalars(
                    select(EmailAccount).where(
                        EmailAccount.connection_status == "connected"
                    )
                )
            )
            account_pairs = [(a.id, a.workspace_id) for a in accounts]

        llm_client = build_default_llm_client()
        for account_id, workspace_id in account_pairs:
            run_id: uuid.UUID | None = None
            try:
                with session_factory() as db:
                    run = create_sync_run(
                        db,
                        workspace_id=workspace_id,
                        account_id=account_id,
                        requested_mode="auto",
                    )
                    run_id = run.id
                self.submit_sync(
                    partial(
                        execute_sync_run,
                        run_id=run_id,
                        requested_mode="auto",
                        session_factory=session_factory,
                        provider_builder=build_mail_provider,
                        storage=storage,
                        batch_size=settings.sync_batch_size,
                        on_messages_saved=lambda ws_id, ids: analyze_messages_batch(
                            session_factory,
                            workspace_id=ws_id,
                            message_ids=ids,
                            llm_client=llm_client,
                        ),
                    ),
                    run_id=run_id,
                    session_factory=session_factory,
                )
            except Exception as exc:
                logger.warning(
                    "Scheduled sync skipped/failed account_id=%s code=%s",
                    account_id,
                    getattr(exc, "code", type(exc).__name__),
                )
                if run_id is not None:
                    try:
                        fail_unfinished_sync_run(session_factory, run_id)
                    except Exception as record_exc:
                        logger.warning(
                            "Failed to record scheduled sync dispatch failure run_id=%s err=%s",
                            run_id,
                            type(record_exc).__name__,
                        )

    def start(self) -> None:
        """启动手动与自动同步共用的执行器，并按配置启用轮询。"""
        if self._workers is None:
            self._workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mail-sync")
        settings = get_settings()
        if not settings.sync_scheduler_enabled or self._scheduler is not None:
            return
        self.recover_interrupted_runs()
        scheduler = BackgroundScheduler(timezone="UTC")
        interval = settings.sync_interval_seconds or max(1, settings.sync_interval_minutes) * 60
        scheduler.add_job(
            self.poll_connected_accounts,
            trigger="interval",
            seconds=interval,
            id="qq_imap_incremental_poll",
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
        scheduler.start()
        self._scheduler = scheduler
        logger.info("Sync scheduler started (interval=%ds)", interval)

    def shutdown(self) -> None:
        """停止接收轮询，允许已入队的任务完成并释放资源。"""
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=False)
            self._scheduler = None
            logger.info("Sync scheduler stopped")
        workers, self._workers = self._workers, None
        if workers is not None:
            workers.shutdown(wait=False)


sync_scheduler = SyncSchedulerManager()
