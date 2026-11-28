from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
import logging
import threading
from typing import Any
import uuid

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.events import publish_workspace_event
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.mail.parser import ParsedEmail, parse_raw_email
from app.models.identity import AccountCredential, EmailAccount, utc_now
from app.models.mail import (
    Attachment,
    MailDeletionTombstone,
    MailFolder,
    MailMessage,
    MailThread,
)
from app.models.sync import SyncRun, SyncState
from app.providers.base import FetchBatchResult, FetchedRawMessage, FolderStatus
from app.providers.credentials import CredentialEnvelope
from app.providers.factory import MailProviderBuilder
from app.providers.gmail_api import GmailApiProvider, GmailPageTokenError
from app.providers.gmail_oauth import (
    GoogleOAuthClient,
    ensure_fresh_gmail_oauth_token,
)
from app.storage.base import StorageBackend
from app.storage.dependencies import get_workspace_storage_lock
from app.sync.schemas import SyncRunOut, SyncTriggerSkipOut, TriggerAllSyncOut

logger = logging.getLogger("app.sync")

MAX_MISSING_UID_RETRIES = 3

_locks_guard = threading.Lock()
_account_locks: dict[uuid.UUID, threading.Lock] = {}


def _get_account_lock(account_id: uuid.UUID) -> threading.Lock:
    with _locks_guard:
        lock = _account_locks.get(account_id)
        if lock is None:
            lock = threading.Lock()
            _account_locks[account_id] = lock
        return lock


@dataclass(frozen=True)
class _FolderTarget:
    folder_id: uuid.UUID
    remote_id: str


@dataclass(frozen=True)
class _PreparedItem:
    uid: int
    remote_key: str
    flags: tuple[str, ...]
    raw_bytes: bytes
    parsed: ParsedEmail
    raw_storage_key: str
    attachment_storage_keys: list[str]


@dataclass
class _GmailSyncCheckpoint:
    """保留一页的待处理邮件、下一页位置和同一次查询的时间窗口。"""

    mode: str
    cutoff_date: date
    remaining_ids: list[str]
    next_page_token: str | None = None
    target_cursor: str | None = None
    more_pages: bool = True
    reconcile_after_history: bool = False

    @classmethod
    def restore(
        cls, resume: dict[str, Any], cursor: str | None, requested_mode: str, cutoff_date: date
    ) -> "_GmailSyncCheckpoint":
        """继续分页或以旧游标为界执行一次对账，修复旧版截断可能遗漏的邮件。"""
        paginated = resume.get("gmail_paging_version") == 1
        saved_mode = resume.get("mode")
        remaining_ids = list(dict.fromkeys(resume.get("remaining_gmail_ids") or []))
        if paginated and saved_mode and (requested_mode != "initial" or saved_mode == "initial"):
            return cls(
                mode=saved_mode,
                cutoff_date=date.fromisoformat(resume["cutoff_date"]),
                remaining_ids=remaining_ids,
                next_page_token=resume.get("next_page_token"),
                target_cursor=resume.get("target_cursor"),
                more_pages=bool(resume.get("more_pages")),
                reconcile_after_history=bool(resume.get("reconcile_after_history")),
            )
        recover_legacy = not paginated and bool(cursor) and requested_mode != "initial"
        if recover_legacy or (cursor and requested_mode in {"auto", "incremental"}):
            mode = "incremental"
        elif requested_mode == "reconcile":
            mode = "reconcile"
        else:
            mode = "initial"
        return cls(
            mode=mode,
            cutoff_date=cutoff_date,
            remaining_ids=remaining_ids if not paginated and requested_mode != "initial" else [],
            reconcile_after_history=recover_legacy,
        )

    def save(
        self, db: Session, *, workspace_id: uuid.UUID, account_id: uuid.UUID, folder_id: uuid.UUID
    ) -> None:
        """与本批邮件同事务提交断点，仅在末页处理完后推进历史游标。"""
        state = db.scalar(
            select(SyncState).where(
                SyncState.workspace_id == workspace_id,
                SyncState.account_id == account_id,
                SyncState.folder_id == folder_id,
            )
        )
        if state is None:
            state = SyncState(
                workspace_id=workspace_id, account_id=account_id, folder_id=folder_id
            )
            db.add(state)
        resume: dict[str, Any] = {"gmail_paging_version": 1}
        if self.remaining_ids or self.more_pages:
            resume.update(
                mode=self.mode,
                cutoff_date=self.cutoff_date.isoformat(),
                remaining_gmail_ids=self.remaining_ids,
                next_page_token=self.next_page_token,
                target_cursor=self.target_cursor,
                more_pages=self.more_pages,
                reconcile_after_history=self.reconcile_after_history,
            )
        elif self.target_cursor:
            state.remote_cursor = self.target_cursor
        state.resume_state = resume


def _load_known_remote_keys(
    session_factory: sessionmaker[Session],
    *,
    account_id: uuid.UUID,
    candidate_keys: list[str],
) -> set[str]:
    """查询账号下已入库或已永久删除（命中墓碑）的 remote_key 集合。"""
    if not candidate_keys:
        return set()
    with session_factory() as db:
        known = set(
            db.scalars(
                select(MailMessage.remote_key).where(
                    MailMessage.account_id == account_id,
                    MailMessage.remote_key.in_(candidate_keys),
                )
            )
        )
        known.update(
            db.scalars(
                select(MailDeletionTombstone.remote_key).where(
                    MailDeletionTombstone.account_id == account_id,
                    MailDeletionTombstone.remote_key.in_(candidate_keys),
                )
            )
        )
        return known


def create_sync_run(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID,
    requested_mode: str = "auto",
) -> SyncRun:
    """校验账号归属与连接状态并创建待执行的 SyncRun 记录。"""
    run = _stage_sync_run(
        db, workspace_id=workspace_id, account_id=account_id, requested_mode=requested_mode
    )
    db.commit()
    return run


def _stage_sync_run(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID,
    requested_mode: str,
) -> SyncRun:
    """锁定账号直至入队提交，序列化单账号、批量和调度器的冲突检查。"""
    account = db.scalar(
        select(EmailAccount)
        .where(EmailAccount.id == account_id, EmailAccount.workspace_id == workspace_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    if account is None:
        raise NotFoundError("邮箱账号不存在")
    if account.connection_status == "reauth_required":
        raise AppError(
            "Gmail OAuth 授权已过期或被撤销，请前往账号管理页面重新授权后再同步",
            code="gmail_reauth_required",
            status_code=400,
        )
    if account.connection_status != "connected":
        raise AppError(
            "邮箱账号未连接或已断开，请重新绑定授权码后再同步",
            code="account_disconnected",
            status_code=400,
        )

    active_run = db.scalar(
        select(SyncRun.id).where(
            SyncRun.account_id == account_id,
            SyncRun.workspace_id == workspace_id,
            SyncRun.status.in_(("pending", "running")),
        ).limit(1)
    )
    if active_run is not None:
        raise ConflictError("该邮箱账号已有正在进行的同步任务", code="sync_already_running")

    initial_mode = "incremental" if requested_mode == "auto" else requested_mode
    sync_run = SyncRun(
        workspace_id=workspace_id,
        account_id=account_id,
        mode=initial_mode,
        status="pending",
        progress={"total": 0, "processed": 0, "saved": 0},
    )
    db.add(sync_run)
    return sync_run


def create_workspace_sync_runs(db: Session, *, workspace_id: uuid.UUID) -> TriggerAllSyncOut:
    """按固定顺序锁定本工作区的连接账号，并在一个短事务内入队。"""
    account_ids = db.scalars(
        select(EmailAccount.id)
        .where(EmailAccount.workspace_id == workspace_id, EmailAccount.connection_status == "connected")
        .order_by(EmailAccount.id)
    ).all()
    runs: list[SyncRun] = []
    skipped: list[SyncTriggerSkipOut] = []
    for account_id in account_ids:
        try:
            runs.append(
                _stage_sync_run(
                    db, workspace_id=workspace_id, account_id=account_id, requested_mode="auto"
                )
            )
        except AppError as exc:
            if exc.code not in (
                "sync_already_running",
                "account_disconnected",
                "gmail_reauth_required",
                "not_found",
            ):
                raise
            skipped.append(SyncTriggerSkipOut(account_id=account_id, reason=exc.code))
    db.flush()
    result = TriggerAllSyncOut(
        triggered=[SyncRunOut.model_validate(run) for run in runs], skipped=skipped
    )
    db.commit()
    return result


def fail_unfinished_sync_run(session_factory: sessionmaker[Session], run_id: uuid.UUID) -> None:
    """后台执行器异常退出时标记未完成任务，保留已完成的任务结果。"""
    with session_factory() as db:
        row = db.execute(
            update(SyncRun)
            .where(SyncRun.id == run_id, SyncRun.status.in_(("pending", "running")))
            .values(status="failed", error_code="sync_worker_failed", finished_at=utc_now())
            .returning(SyncRun.workspace_id, SyncRun.account_id, SyncRun.progress)
        ).one_or_none()
        if row is None:
            return
        workspace_id, account_id, progress = row
        db.commit()
    publish_workspace_event(
        workspace_id,
        "sync.status",
        {"account_id": str(account_id), "run_id": str(run_id), "status": "failed", "progress": progress},
    )


def list_sync_runs(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID | None = None,
    limit: int = 10,
) -> list[SyncRun]:
    """查询工作区内的最近同步运行记录。"""
    stmt = select(SyncRun).where(SyncRun.workspace_id == workspace_id)
    if account_id is not None:
        stmt = stmt.where(SyncRun.account_id == account_id)
    stmt = stmt.order_by(SyncRun.created_at.desc()).limit(max(1, min(limit, 50)))
    return list(db.scalars(stmt))


def get_sync_run(
    db: Session, *, workspace_id: uuid.UUID, run_id: uuid.UUID
) -> SyncRun:
    """查询单次同步运行状态（严格限定 workspace_id）。"""
    run = db.scalar(
        select(SyncRun).where(
            SyncRun.id == run_id,
            SyncRun.workspace_id == workspace_id,
        )
    )
    if run is None:
        raise NotFoundError("同步任务记录不存在")
    return run


def _build_gmail_api_provider_for_sync(
    *,
    gmail_api_builder: Callable[..., GmailApiProvider] | None,
    email_address: str,
    access_token: str,
    on_unauthorized: Callable[[], str],
) -> GmailApiProvider:
    """构造支持 401 强制刷新回调的 GmailApiProvider，同时兼容测试桩二参工厂。"""
    if gmail_api_builder is None:
        return GmailApiProvider(
            email_address=email_address,
            access_token=access_token,
            on_unauthorized=on_unauthorized,
        )
    try:
        return gmail_api_builder(
            email_address, access_token, on_unauthorized=on_unauthorized
        )
    except TypeError:
        return gmail_api_builder(email_address, access_token)


def execute_sync_run(
    *,
    run_id: uuid.UUID,
    requested_mode: str,
    session_factory: sessionmaker[Session],
    provider_builder: MailProviderBuilder,
    storage: StorageBackend,
    batch_size: int = 25,
    on_messages_saved: Callable[[uuid.UUID, list[uuid.UUID]], None] | None = None,
    oauth_client: GoogleOAuthClient | None = None,
    gmail_api_builder: Callable[..., GmailApiProvider] | None = None,
) -> None:
    """执行单次邮箱账号同步状态机（IMAP 倒序分批/UIDNEXT 增量 + Gmail REST API historyId 增量）。

    严格遵循短事务原则：外部网络请求、MIME 解析与磁盘压缩写入期间不持有数据库会话。
    """
    safe_batch_size = max(1, min(batch_size, 50))

    with session_factory() as db:
        run = db.get(SyncRun, run_id)
        if run is None:
            return
        account_id = run.account_id
        workspace_id = run.workspace_id

    committed_progress = {"total": 0, "processed": 0, "saved": 0}

    def publish_status(status: str) -> None:
        """仅广播已提交的状态计数，避免透出失败上下文。"""
        publish_workspace_event(
            workspace_id,
            "sync.status",
            {
                "account_id": str(account_id),
                "run_id": str(run_id),
                "status": status,
                "progress": committed_progress,
            },
        )

    account_lock = _get_account_lock(account_id)
    if not account_lock.acquire(blocking=False):
        marked_failed = False
        with session_factory() as db:
            run = db.get(SyncRun, run_id)
            if run is not None and run.status == "pending":
                run.status = "failed"
                run.error_code = "sync_lock_busy"
                run.finished_at = utc_now()
                db.commit()
                marked_failed = True
        if marked_failed:
            publish_status("failed")
        return

    post_sync_ai_ids: list[uuid.UUID] = []
    try:
        # 阶段 1：短事务读取凭据与启用同步的文件夹，并标记 running
        with session_factory() as db:
            run = db.get(SyncRun, run_id)
            if run is None or run.status != "pending":
                return
            account = db.scalar(
                select(EmailAccount).where(
                    EmailAccount.id == account_id, EmailAccount.workspace_id == workspace_id
                )
            )
            cred = (
                db.scalar(select(AccountCredential).where(AccountCredential.account_id == account_id))
                if account is not None
                else None
            )
            if account is None or cred is None:
                run.status = "failed"
                run.error_code = "missing_credentials"
                run.finished_at = utc_now()
                db.commit()
                publish_status("failed")
                return

            provider_type = account.provider
            email_address = account.email_address
            auth_code = ""
            if provider_type != "gmail_oauth":
                try:
                    auth_code = CredentialEnvelope.from_model(cred).require_raw_secret()
                except ValueError:
                    run.status = "failed"
                    run.error_code = "invalid_credentials"
                    run.finished_at = utc_now()
                    db.commit()
                    publish_status("failed")
                    return
            auto_analyze = (
                account.ai_enabled
                and on_messages_saved is not None
                and get_settings().ai_auto_analyze_after_sync
            )
            cutoff_dt = account.initial_cutoff_at or (
                utc_now() - timedelta(days=30 * get_settings().sync_default_months)
            )
            cutoff_date = cutoff_dt.date()

            folders = list(
                db.scalars(
                    select(MailFolder).where(
                        MailFolder.account_id == account_id,
                        MailFolder.workspace_id == workspace_id,
                        MailFolder.is_sync_enabled.is_(True),
                    )
                )
            )
            if not folders:
                inbox = MailFolder(
                    workspace_id=workspace_id,
                    account_id=account_id,
                    remote_id="INBOX",
                    name="INBOX",
                    is_sync_enabled=True,
                )
                db.add(inbox)
                db.flush()
                folders = [inbox]

            folder_targets = [
                _FolderTarget(folder_id=f.id, remote_id=f.remote_id) for f in folders
            ]
            run.status = "running"
            db.commit()

        publish_status("running")
        logger.info(
            "Starting sync run_id=%s account_id=%s folders=%d",
            run_id,
            account_id,
            len(folder_targets),
        )

        total_planned = 0
        total_processed = 0
        total_saved = 0
        resolved_run_mode: str | None = None

        # 阶段 2~4：按服务商协议分支执行分批拉取与落库
        if provider_type == "gmail_oauth":
            inbox_target = next(
                (t for t in folder_targets if t.remote_id.upper() == "INBOX"),
                folder_targets[0],
            )
            fresh_token, _ = ensure_fresh_gmail_oauth_token(
                session_factory,
                workspace_id=workspace_id,
                account_id=account_id,
                oauth_client=oauth_client,
            )

            def _force_refresh_token() -> str:
                token_str, _ = ensure_fresh_gmail_oauth_token(
                    session_factory,
                    workspace_id=workspace_id,
                    account_id=account_id,
                    oauth_client=oauth_client,
                    force_refresh=True,
                )
                return token_str

            gmail_provider = _build_gmail_api_provider_for_sync(
                gmail_api_builder=gmail_api_builder,
                email_address=email_address,
                access_token=fresh_token,
                on_unauthorized=_force_refresh_token,
            )
            with gmail_provider:
                with session_factory() as db:
                    sync_state = db.scalar(
                        select(SyncState).where(
                            SyncState.workspace_id == workspace_id,
                            SyncState.account_id == account_id,
                            SyncState.folder_id == inbox_target.folder_id,
                        )
                    )
                    existing_cursor = (
                        sync_state.remote_cursor.strip()
                        if sync_state is not None and sync_state.remote_cursor
                        else None
                    )
                    existing_resume = (
                        dict(sync_state.resume_state)
                        if sync_state is not None and sync_state.resume_state
                        else {}
                    )

                checkpoint = _GmailSyncCheckpoint.restore(
                    existing_resume, existing_cursor, requested_mode, cutoff_date
                )
                resolved_run_mode = checkpoint.mode
                total_planned = len(checkpoint.remaining_ids)
                requested_page_tokens: set[str] = set()
                restarted_pages = False

                while checkpoint.remaining_ids or checkpoint.more_pages:
                    if not checkpoint.remaining_ids:
                        page_token = checkpoint.next_page_token
                        if page_token:
                            requested_page_tokens.add(page_token)
                        try:
                            if checkpoint.mode == "incremental" and existing_cursor:
                                page = gmail_provider.list_history_added_message_ids_page(
                                    existing_cursor, page_token=page_token
                                )
                                if page is None:
                                    logger.info(
                                        "Gmail historyId expired, falling back to date window account_id=%s",
                                        account_id,
                                    )
                                    checkpoint.mode = "reconcile"
                                    checkpoint.next_page_token = checkpoint.target_cursor = None
                                    checkpoint.reconcile_after_history = False
                                    requested_page_tokens.clear()
                                    restarted_pages = False
                                    continue
                            else:
                                if not page_token and not checkpoint.target_cursor:
                                    _, checkpoint.target_cursor = gmail_provider.get_profile()
                                page = gmail_provider.list_inbox_message_ids_page(
                                    checkpoint.cutoff_date, page_token=page_token
                                )
                            if page.next_page_token in requested_page_tokens:
                                raise GmailPageTokenError()
                        except GmailPageTokenError:
                            if not page_token or restarted_pages:
                                raise
                            checkpoint.next_page_token = None
                            requested_page_tokens.clear()
                            restarted_pages = True
                            continue

                        checkpoint.remaining_ids = page.message_ids
                        checkpoint.next_page_token = page.next_page_token
                        checkpoint.more_pages = bool(page.next_page_token)
                        if checkpoint.mode == "incremental" and not checkpoint.more_pages:
                            checkpoint.target_cursor = page.history_id or existing_cursor
                            if checkpoint.reconcile_after_history:
                                checkpoint.mode = "reconcile"
                                checkpoint.more_pages = True
                                checkpoint.reconcile_after_history = False
                        resolved_run_mode = checkpoint.mode
                        total_planned += len(checkpoint.remaining_ids)
                        with session_factory() as db:
                            checkpoint.save(
                                db,
                                workspace_id=workspace_id,
                                account_id=account_id,
                                folder_id=inbox_target.folder_id,
                            )
                            run = db.get(SyncRun, run_id)
                            progress = {
                                "total": total_planned,
                                "processed": total_processed,
                                "saved": total_saved,
                            }
                            if run is not None:
                                run.mode = resolved_run_mode
                                run.progress = progress
                            db.commit()
                        committed_progress = progress
                        if not checkpoint.remaining_ids:
                            continue

                    batch_ids = checkpoint.remaining_ids[:safe_batch_size]
                    batch_key_map = {gid: f"gmail:{gid}" for gid in batch_ids}
                    pre_known = _load_known_remote_keys(
                        session_factory,
                        account_id=account_id,
                        candidate_keys=list(batch_key_map.values()),
                    )
                    ids_to_fetch = [
                        gid for gid in batch_ids if batch_key_map[gid] not in pre_known
                    ]

                    prepared_gmail_items: list[_PreparedItem] = []
                    for gid in ids_to_fetch:
                        raw_item = gmail_provider.fetch_raw_message(gid)
                        if raw_item is None:
                            continue
                        parsed = parse_raw_email(
                            raw_item.raw_bytes,
                            fallback_received_at=raw_item.internal_date,
                        )
                        raw_key = (
                            f"{workspace_id}/raw/{account_id}/"
                            f"{parsed.content_hash}.eml.zst"
                        )
                        att_keys = [
                            f"{workspace_id}/attachments/{att.checksum_sha256}.zst"
                            for att in parsed.attachments
                        ]
                        label_set = {lbl.upper() for lbl in raw_item.label_ids}
                        mapped_flags: list[str] = []
                        if "UNREAD" not in label_set:
                            mapped_flags.append("\\Seen")
                        if "STARRED" in label_set:
                            mapped_flags.append("\\Flagged")
                        prepared_gmail_items.append(
                            _PreparedItem(
                                uid=0,
                                remote_key=batch_key_map[gid],
                                flags=tuple(mapped_flags),
                                raw_bytes=raw_item.raw_bytes,
                                parsed=parsed,
                                raw_storage_key=raw_key,
                                attachment_storage_keys=att_keys,
                            )
                        )

                    with get_workspace_storage_lock(workspace_id):
                        with session_factory() as db:
                            batch_keys = [p.remote_key for p in prepared_gmail_items]
                            existing_keys: set[str] = set()
                            if batch_keys:
                                existing_keys.update(
                                    db.scalars(
                                        select(MailMessage.remote_key).where(
                                            MailMessage.account_id == account_id,
                                            MailMessage.remote_key.in_(batch_keys),
                                        )
                                    )
                                )
                                existing_keys.update(
                                    db.scalars(
                                        select(MailDeletionTombstone.remote_key).where(
                                            MailDeletionTombstone.account_id == account_id,
                                            MailDeletionTombstone.remote_key.in_(batch_keys),
                                        )
                                    )
                                )

                            batch_message_ids: list[uuid.UUID] = []
                            for prep in prepared_gmail_items:
                                if prep.remote_key in existing_keys:
                                    continue

                                if not storage.exists(prep.raw_storage_key):
                                    storage.put_bytes(
                                        prep.raw_storage_key,
                                        prep.raw_bytes,
                                        compress=True,
                                    )
                                for att_meta, att_key in zip(
                                    prep.parsed.attachments,
                                    prep.attachment_storage_keys,
                                    strict=True,
                                ):
                                    if not storage.exists(att_key):
                                        storage.put_bytes(
                                            att_key,
                                            att_meta.payload,
                                            compress=True,
                                        )

                                thread = db.scalar(
                                    select(MailThread).where(
                                        MailThread.workspace_id == workspace_id,
                                        MailThread.account_id == account_id,
                                        MailThread.normalized_subject
                                        == prep.parsed.normalized_subject,
                                    )
                                )
                                if thread is None:
                                    thread = MailThread(
                                        workspace_id=workspace_id,
                                        account_id=account_id,
                                        normalized_subject=prep.parsed.normalized_subject,
                                        last_message_at=prep.parsed.received_at,
                                    )
                                    db.add(thread)
                                    db.flush()
                                elif (
                                    thread.last_message_at is None
                                    or prep.parsed.received_at > thread.last_message_at
                                ):
                                    thread.last_message_at = prep.parsed.received_at

                                flag_set = {f.upper() for f in prep.flags}
                                mail_msg = MailMessage(
                                    workspace_id=workspace_id,
                                    account_id=account_id,
                                    folder_id=inbox_target.folder_id,
                                    thread_id=thread.id,
                                    remote_key=prep.remote_key,
                                    internet_message_id=prep.parsed.internet_message_id,
                                    subject=prep.parsed.subject,
                                    sender=prep.parsed.sender,
                                    to_recipients=prep.parsed.to_recipients,
                                    cc_recipients=prep.parsed.cc_recipients,
                                    body_text=prep.parsed.body_text,
                                    raw_mime_storage_key=prep.raw_storage_key,
                                    received_at=prep.parsed.received_at,
                                    is_read=("\\SEEN" in flag_set),
                                    is_starred=("\\FLAGGED" in flag_set),
                                    content_hash=prep.parsed.content_hash,
                                )
                                db.add(mail_msg)
                                db.flush()

                                for att_meta, att_key in zip(
                                    prep.parsed.attachments,
                                    prep.attachment_storage_keys,
                                    strict=True,
                                ):
                                    db.add(
                                        Attachment(
                                            workspace_id=workspace_id,
                                            message_id=mail_msg.id,
                                            filename=att_meta.filename,
                                            content_type=att_meta.content_type,
                                            size_bytes=att_meta.size_bytes,
                                            checksum_sha256=att_meta.checksum_sha256,
                                            storage_key=att_key,
                                            is_inline=att_meta.is_inline,
                                        )
                                    )
                                existing_keys.add(prep.remote_key)
                                batch_message_ids.append(mail_msg.id)

                            batch_saved = len(batch_message_ids)
                            total_processed += len(batch_ids)
                            total_saved += batch_saved

                            checkpoint.remaining_ids = checkpoint.remaining_ids[len(batch_ids) :]
                            checkpoint.save(
                                db,
                                workspace_id=workspace_id,
                                account_id=account_id,
                                folder_id=inbox_target.folder_id,
                            )
                            run = db.get(SyncRun, run_id)
                            progress = {
                                "total": total_planned,
                                "processed": total_processed,
                                "saved": total_saved,
                            }
                            if run is not None:
                                run.mode = resolved_run_mode
                                run.progress = progress
                            db.commit()

                    committed_progress = progress
                    if auto_analyze:
                        post_sync_ai_ids.extend(batch_message_ids)
                    if batch_saved:
                        publish_workspace_event(
                            workspace_id,
                            "mail.synced",
                            {
                                "account_id": str(account_id),
                                "run_id": str(run_id),
                                "saved_count": batch_saved,
                            },
                        )
                    publish_status("running")
        else:
            # 阶段 2~4：在 IMAP 会话内逐个文件夹确定游标并分批拉取
            provider = provider_builder(provider_type, email_address, auth_code)
            with provider:
                for target in folder_targets:
                    folder_status: FolderStatus = provider.get_folder_status(
                        target.remote_id
                    )

                    with session_factory() as db:
                        sync_state = db.scalar(
                            select(SyncState).where(
                                SyncState.account_id == account_id,
                                SyncState.folder_id == target.folder_id,
                            )
                        )
                        existing_validity = (
                            sync_state.uid_validity if sync_state is not None else None
                        )
                        existing_uid_next = (
                            sync_state.uid_next if sync_state is not None else None
                        )
                        existing_resume = (
                            dict(sync_state.resume_state)
                            if sync_state is not None and sync_state.resume_state
                            else {}
                        )

                    validity_changed = (
                        existing_validity is not None
                        and existing_validity != folder_status.uid_validity
                    )
                    resume_uids: list[int] = [
                        int(u) for u in existing_resume.get("remaining_uids", [])
                    ]
                    if (
                        requested_mode in {"auto", "incremental"}
                        and not validity_changed
                        and existing_validity == folder_status.uid_validity > 0
                        and folder_status.uid_next_known
                        and existing_uid_next == folder_status.uid_next
                        and not resume_uids
                    ):
                        continue

                    retry_counts: dict[str, int] = {}

                    if (
                        not validity_changed
                        and existing_validity == folder_status.uid_validity
                        and resume_uids
                        and requested_mode != "initial"
                    ):
                        saved_target_uid_next = int(
                            existing_resume.get("target_uid_next", folder_status.uid_next)
                        )
                        raw_retry_counts = existing_resume.get("retry_counts")
                        if isinstance(raw_retry_counts, dict):
                            for raw_uid, raw_cnt in raw_retry_counts.items():
                                try:
                                    parsed_cnt = int(raw_cnt)
                                    if parsed_cnt > 0:
                                        retry_counts[str(int(raw_uid))] = parsed_cnt
                                except (TypeError, ValueError):
                                    continue

                        # 防队头阻塞：当存在延后重试的滞留 UID 时，仍须合并显式对账或新到达（>= saved_target_uid_next）邮件并优先拉取
                        resume_uid_set = set(resume_uids)
                        if requested_mode == "reconcile":
                            folder_mode = "reconcile"
                            recent_uids = provider.search_uids_since(
                                target.remote_id, cutoff_date
                            )
                            candidate_keys = {
                                u: f"{target.remote_id}:{folder_status.uid_validity}:{u}"
                                for u in recent_uids
                            }
                            known_keys = _load_known_remote_keys(
                                session_factory,
                                account_id=account_id,
                                candidate_keys=list(candidate_keys.values()),
                            )
                            reconcile_new_uids = sorted(
                                (
                                    u
                                    for u, k in candidate_keys.items()
                                    if k not in known_keys and u not in resume_uid_set
                                ),
                                reverse=True,
                            )
                            pending_uids = list(
                                dict.fromkeys([*reconcile_new_uids, *resume_uids])
                            )
                            target_uid_next = max(
                                folder_status.uid_next,
                                saved_target_uid_next,
                                existing_uid_next or 1,
                                (max(recent_uids) + 1) if recent_uids else 1,
                            )
                        else:
                            saved_mode = str(existing_resume.get("mode") or "initial")
                            folder_mode = (
                                saved_mode
                                if saved_mode in {"initial", "incremental", "reconcile"}
                                else "initial"
                            )
                            if (
                                not folder_status.uid_next_known
                                or folder_status.uid_next > saved_target_uid_next
                            ):
                                min_new_uid = max(1, saved_target_uid_next)
                                new_arrived_uids = provider.search_uids_after(
                                    target.remote_id, min_new_uid
                                )
                                new_uids_desc = sorted(
                                    (
                                        int(u)
                                        for u in new_arrived_uids
                                        if int(u) >= min_new_uid
                                        and int(u) not in resume_uid_set
                                    ),
                                    reverse=True,
                                )
                                pending_uids = list(
                                    dict.fromkeys([*new_uids_desc, *resume_uids])
                                )
                                target_uid_next = max(
                                    folder_status.uid_next,
                                    saved_target_uid_next,
                                    (max(new_uids_desc) + 1)
                                    if new_uids_desc
                                    else saved_target_uid_next,
                                )
                            else:
                                pending_uids = list(dict.fromkeys(resume_uids))
                                target_uid_next = saved_target_uid_next
                    elif (
                        requested_mode == "initial"
                        or existing_validity is None
                        or validity_changed
                    ):
                        folder_mode = "initial"
                        found_uids = provider.search_uids_since(
                            target.remote_id, cutoff_date
                        )
                        candidate_keys = {
                            u: f"{target.remote_id}:{folder_status.uid_validity}:{u}"
                            for u in found_uids
                        }
                        known_keys = _load_known_remote_keys(
                            session_factory,
                            account_id=account_id,
                            candidate_keys=list(candidate_keys.values()),
                        )
                        pending_uids = sorted(
                            (u for u, k in candidate_keys.items() if k not in known_keys),
                            reverse=True,
                        )
                        target_uid_next = max(
                            folder_status.uid_next,
                            (max(found_uids) + 1) if found_uids else 1,
                        )
                    elif requested_mode == "reconcile":
                        folder_mode = "reconcile"
                        recent_uids = provider.search_uids_since(
                            target.remote_id, cutoff_date
                        )
                        candidate_keys = {
                            u: f"{target.remote_id}:{folder_status.uid_validity}:{u}"
                            for u in recent_uids
                        }
                        known_keys = _load_known_remote_keys(
                            session_factory,
                            account_id=account_id,
                            candidate_keys=list(candidate_keys.values()),
                        )
                        pending_uids = sorted(
                            (u for u, k in candidate_keys.items() if k not in known_keys),
                            reverse=True,
                        )
                        target_uid_next = max(
                            folder_status.uid_next,
                            existing_uid_next or 1,
                            (max(recent_uids) + 1) if recent_uids else 1,
                        )
                    else:
                        folder_mode = "incremental"
                        min_uid = max(1, int(existing_uid_next or 1))
                        inc_uids = provider.search_uids_after(target.remote_id, min_uid)
                        pending_uids = sorted(inc_uids, reverse=True)
                        target_uid_next = max(
                            folder_status.uid_next,
                            min_uid,
                            (max(inc_uids) + 1) if inc_uids else min_uid,
                        )

                    if resolved_run_mode is None or folder_mode == "initial":
                        resolved_run_mode = folder_mode

                    total_planned += len(pending_uids)

                    # 先持久化初始/续传游标计划，保证即使第一批就中断也可续传
                    with session_factory() as db:
                        sync_state = db.scalar(
                            select(SyncState).where(
                                SyncState.account_id == account_id,
                                SyncState.folder_id == target.folder_id,
                            )
                        )
                        if sync_state is None:
                            sync_state = SyncState(
                                workspace_id=workspace_id,
                                account_id=account_id,
                                folder_id=target.folder_id,
                            )
                            db.add(sync_state)

                        sync_state.uid_validity = folder_status.uid_validity
                        if validity_changed:
                            sync_state.uid_next = None
                        if pending_uids:
                            if sync_state.uid_next is not None:
                                sync_state.uid_next = min(
                                    sync_state.uid_next, min(pending_uids)
                                )
                            sync_state.resume_state = {
                                "mode": folder_mode,
                                "remaining_uids": pending_uids,
                                "target_uid_next": target_uid_next,
                                "retry_counts": {
                                    k: v
                                    for k, v in retry_counts.items()
                                    if int(k) in pending_uids
                                },
                            }
                        else:
                            sync_state.uid_next = target_uid_next
                            sync_state.resume_state = {}

                        run = db.get(SyncRun, run_id)
                        progress = {
                            "total": total_planned,
                            "processed": total_processed,
                            "saved": total_saved,
                        }
                        if run is not None:
                            run.mode = resolved_run_mode
                            run.progress = progress
                        db.commit()
                    committed_progress = progress

                    # 分批拉取并逐批短事务落库（先按已知记录与墓碑预过滤，绝不将已永久删除文件写回磁盘）
                    # 本轮出现的不完整或暂缺 UID 仅收集入 deferred_uids 留待下次触发重试，不在单次循环内热自旋
                    deferred_uids: list[int] = []
                    offset = 0
                    while offset < len(pending_uids):
                        batch_uids = pending_uids[offset : offset + safe_batch_size]
                        batch_key_map = {
                            u: f"{target.remote_id}:{folder_status.uid_validity}:{u}"
                            for u in batch_uids
                        }
                        pre_known = _load_known_remote_keys(
                            session_factory,
                            account_id=account_id,
                            candidate_keys=list(batch_key_map.values()),
                        )
                        for u in batch_uids:
                            if batch_key_map[u] in pre_known:
                                retry_counts.pop(str(int(u)), None)
                        uids_to_fetch = [
                            u for u in batch_uids if batch_key_map[u] not in pre_known
                        ]

                        batch_result: FetchBatchResult = (
                            provider.fetch_messages_peek_detailed(
                                target.remote_id, uids_to_fetch
                            )
                            if uids_to_fetch
                            else FetchBatchResult(messages=[])
                        )

                        returned_uid_set = {int(item.uid) for item in batch_result.messages}
                        incomplete_uid_list = list(
                            dict.fromkeys(
                                int(u)
                                for u in batch_result.incomplete_uids
                                if int(u) not in returned_uid_set
                            )
                        )
                        incomplete_uid_set = set(incomplete_uid_list)
                        missing_uid_list = list(
                            dict.fromkeys(
                                [
                                    *(
                                        int(u)
                                        for u in batch_result.missing_uids
                                        if int(u) not in returned_uid_set
                                        and int(u) not in incomplete_uid_set
                                    ),
                                    *(
                                        int(u)
                                        for u in uids_to_fetch
                                        if int(u) not in returned_uid_set
                                        and int(u) not in incomplete_uid_set
                                    ),
                                ]
                            )
                        )

                        for inc_uid in incomplete_uid_list:
                            logger.warning(
                                "Sync retaining incomplete fetch response account_id=%s folder=%s uid=%d",
                                account_id,
                                target.remote_id,
                                inc_uid,
                            )
                            deferred_uids.append(inc_uid)

                        for miss_uid in missing_uid_list:
                            uid_key = str(miss_uid)
                            attempts = retry_counts.get(uid_key, 0) + 1
                            if attempts < MAX_MISSING_UID_RETRIES:
                                retry_counts[uid_key] = attempts
                                deferred_uids.append(miss_uid)
                                logger.info(
                                    "Sync retaining missing uid=%d account_id=%s folder=%s attempt=%d/%d",
                                    miss_uid,
                                    account_id,
                                    target.remote_id,
                                    attempts,
                                    MAX_MISSING_UID_RETRIES,
                                )
                            else:
                                retry_counts.pop(uid_key, None)
                                logger.warning(
                                    "Sync dropping permanently missing uid=%d account_id=%s folder=%s after %d attempts",
                                    miss_uid,
                                    account_id,
                                    target.remote_id,
                                    attempts,
                                )

                        prepared_items: list[_PreparedItem] = []
                        for item in batch_result.messages:
                            retry_counts.pop(str(int(item.uid)), None)
                            parsed = parse_raw_email(
                                item.raw_bytes, fallback_received_at=item.internal_date
                            )
                            raw_key = (
                                f"{workspace_id}/raw/{account_id}/"
                                f"{parsed.content_hash}.eml.zst"
                            )
                            att_keys = [
                                f"{workspace_id}/attachments/{att.checksum_sha256}.zst"
                                for att in parsed.attachments
                            ]
                            remote_key = (
                                f"{target.remote_id}:{folder_status.uid_validity}:{item.uid}"
                            )
                            prepared_items.append(
                                _PreparedItem(
                                    uid=item.uid,
                                    remote_key=remote_key,
                                    flags=item.flags,
                                    raw_bytes=item.raw_bytes,
                                    parsed=parsed,
                                    raw_storage_key=raw_key,
                                    attachment_storage_keys=att_keys,
                                )
                            )

                        remaining_after_batch = pending_uids[offset + len(batch_uids) :]
                        remaining_uids_for_state = list(
                            dict.fromkeys([*deferred_uids, *remaining_after_batch])
                        )

                        # 使用按工作区隔离的存储协调锁，保证共享附件写盘与 DB 引用落库相对并发删盘原子一致
                        with get_workspace_storage_lock(workspace_id):
                            with session_factory() as db:
                                batch_keys = [p.remote_key for p in prepared_items]
                                existing_keys: set[str] = set()
                                if batch_keys:
                                    existing_keys.update(
                                        db.scalars(
                                            select(MailMessage.remote_key).where(
                                                MailMessage.account_id == account_id,
                                                MailMessage.remote_key.in_(batch_keys),
                                            )
                                        )
                                    )
                                    existing_keys.update(
                                        db.scalars(
                                            select(MailDeletionTombstone.remote_key).where(
                                                MailDeletionTombstone.account_id == account_id,
                                                MailDeletionTombstone.remote_key.in_(batch_keys),
                                            )
                                        )
                                    )

                                batch_message_ids: list[uuid.UUID] = []
                                for prep in prepared_items:
                                    if prep.remote_key in existing_keys:
                                        continue

                                    if not storage.exists(prep.raw_storage_key):
                                        storage.put_bytes(
                                            prep.raw_storage_key,
                                            prep.raw_bytes,
                                            compress=True,
                                        )
                                    for att_meta, att_key in zip(
                                        prep.parsed.attachments,
                                        prep.attachment_storage_keys,
                                        strict=True,
                                    ):
                                        if not storage.exists(att_key):
                                            storage.put_bytes(
                                                att_key,
                                                att_meta.payload,
                                                compress=True,
                                            )

                                    thread = db.scalar(
                                        select(MailThread).where(
                                            MailThread.workspace_id == workspace_id,
                                            MailThread.account_id == account_id,
                                            MailThread.normalized_subject
                                            == prep.parsed.normalized_subject,
                                        )
                                    )
                                    if thread is None:
                                        thread = MailThread(
                                            workspace_id=workspace_id,
                                            account_id=account_id,
                                            normalized_subject=prep.parsed.normalized_subject,
                                            last_message_at=prep.parsed.received_at,
                                        )
                                        db.add(thread)
                                        db.flush()
                                    elif (
                                        thread.last_message_at is None
                                        or prep.parsed.received_at > thread.last_message_at
                                    ):
                                        thread.last_message_at = prep.parsed.received_at

                                    flag_set = {f.upper() for f in prep.flags}
                                    mail_msg = MailMessage(
                                        workspace_id=workspace_id,
                                        account_id=account_id,
                                        folder_id=target.folder_id,
                                        thread_id=thread.id,
                                        remote_key=prep.remote_key,
                                        internet_message_id=prep.parsed.internet_message_id,
                                        subject=prep.parsed.subject,
                                        sender=prep.parsed.sender,
                                        to_recipients=prep.parsed.to_recipients,
                                        cc_recipients=prep.parsed.cc_recipients,
                                        body_text=prep.parsed.body_text,
                                        raw_mime_storage_key=prep.raw_storage_key,
                                        received_at=prep.parsed.received_at,
                                        is_read=("\\SEEN" in flag_set),
                                        is_starred=("\\FLAGGED" in flag_set),
                                        content_hash=prep.parsed.content_hash,
                                    )
                                    db.add(mail_msg)
                                    db.flush()

                                    for att_meta, att_key in zip(
                                        prep.parsed.attachments,
                                        prep.attachment_storage_keys,
                                        strict=True,
                                    ):
                                        db.add(
                                            Attachment(
                                                workspace_id=workspace_id,
                                                message_id=mail_msg.id,
                                                filename=att_meta.filename,
                                                content_type=att_meta.content_type,
                                                size_bytes=att_meta.size_bytes,
                                                checksum_sha256=att_meta.checksum_sha256,
                                                storage_key=att_key,
                                                is_inline=att_meta.is_inline,
                                            )
                                        )
                                    existing_keys.add(prep.remote_key)
                                    batch_message_ids.append(mail_msg.id)

                                batch_saved = len(batch_message_ids)
                                total_processed += len(batch_uids)
                                total_saved += batch_saved

                                sync_state = db.scalar(
                                    select(SyncState).where(
                                        SyncState.account_id == account_id,
                                        SyncState.folder_id == target.folder_id,
                                    )
                                )
                                if sync_state is not None:
                                    if remaining_uids_for_state:
                                        if sync_state.uid_next is not None:
                                            sync_state.uid_next = min(
                                                sync_state.uid_next,
                                                min(remaining_uids_for_state),
                                            )
                                        sync_state.resume_state = {
                                            "mode": folder_mode,
                                            "remaining_uids": remaining_uids_for_state,
                                            "target_uid_next": target_uid_next,
                                            "retry_counts": {
                                                k: v
                                                for k, v in retry_counts.items()
                                                if int(k) in remaining_uids_for_state
                                            },
                                        }
                                    else:
                                        sync_state.uid_next = target_uid_next
                                        sync_state.resume_state = {}

                                run = db.get(SyncRun, run_id)
                                progress = {
                                    "total": total_planned,
                                    "processed": total_processed,
                                    "saved": total_saved,
                                }
                                if run is not None:
                                    run.progress = progress
                                db.commit()

                        committed_progress = progress
                        if auto_analyze:
                            post_sync_ai_ids.extend(batch_message_ids)
                        if batch_saved:
                            publish_workspace_event(
                                workspace_id,
                                "mail.synced",
                                {
                                    "account_id": str(account_id),
                                    "run_id": str(run_id),
                                    "saved_count": batch_saved,
                                },
                            )
                        publish_status("running")
                        offset += len(batch_uids)

        # 阶段 5：同步完成收尾
        with session_factory() as db:
            now = utc_now()
            account = db.get(EmailAccount, account_id)
            if account is not None:
                account.last_synced_at = now
            run = db.get(SyncRun, run_id)
            if run is not None:
                run.status = "completed"
                run.finished_at = now
                run.progress = {
                    "total": total_planned,
                    "processed": total_processed,
                    "saved": total_saved,
                }
            db.commit()

        publish_status("completed")
        logger.info(
            "Completed sync run_id=%s account_id=%s saved=%d/%d",
            run_id,
            account_id,
            total_saved,
            total_planned,
        )

    except Exception as exc:
        err_code = getattr(exc, "code", "sync_unexpected_error")
        logger.warning(
            "Sync failed run_id=%s account_id=%s error_code=%s",
            run_id,
            account_id,
            err_code,
        )
        with session_factory() as db:
            run = db.get(SyncRun, run_id)
            if run is not None:
                run.status = "failed"
                run.error_code = str(err_code)[:128]
                run.finished_at = utc_now()
                db.commit()
        if run is not None:
            publish_status("failed")
    finally:
        account_lock.release()
        # 即使同步失败状态未能落库，也在解锁后分析已提交的邮件。
        if post_sync_ai_ids and on_messages_saved is not None:
            try:
                on_messages_saved(workspace_id, post_sync_ai_ids)
            except Exception as ai_exc:
                logger.warning(
                    "Post-sync AI analysis callback failed run_id=%s account_id=%s err=%s",
                    run_id,
                    account_id,
                    type(ai_exc).__name__,
                )
