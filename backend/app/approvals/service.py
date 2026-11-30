"""高危操作（发信与永久删信）人工二次确认状态机与安全执行闭环。

安全红线与架构约束：
1. 未经人工二次确认（approve），任何接口绝不接触 MailSender / 远端删信或执行物理删库/删盘；
2. 幂等键按 workspace_id 作用域哈希绑定并比对请求指纹，防止重放或同键篡改载荷；
3. approve 执行严格采用「短事务原子 CAS (pending -> approved) -> 无事务外部 I/O -> 短事务落库终态」，
   从数据库层面杜绝并发双击重复执行，且等待外部网络响应期间绝不持有数据库事务；
4. 永久删信写入 mail_deletion_tombstones 墓碑防同步复活，并仅在零引用时安全删除磁盘文件。
"""

from collections.abc import Callable
from collections import defaultdict
from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
from typing import Any
import uuid

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.approvals.schemas import (
    CreateDeleteMailApprovalRequest,
    CreateSendMailApprovalRequest,
    ReconcileApprovalRequest,
)
from app.core.exceptions import (
    AppError,
    ConflictError,
    ExternalServiceError,
    NotFoundError,
)
from app.models.ai_approval import AIAnalysis, Approval
from app.models.identity import AccountCredential, EmailAccount, utc_now
from app.models.mail import (
    Attachment,
    MailDeletionTombstone,
    MailFolder,
    MailMessage,
    StorageCleanupTask,
)
from app.providers.base import OutboundEmailMessage
from app.providers.credentials import CredentialEnvelope
from app.providers.factory import MailProviderBuilder, MailSenderBuilder
from app.providers.gmail_api import GmailApiOutcomeUnknownError, GmailApiProvider
from app.providers.gmail_oauth import (
    GoogleOAuthClient,
    ensure_fresh_gmail_oauth_token,
)
from app.providers.smtp_base import build_mime_email
from app.storage.base import StorageBackend
from app.storage.dependencies import get_workspace_storage_lock

logger = logging.getLogger("app.approvals")


def _make_scoped_idempotency_key(workspace_id: uuid.UUID, raw_key: str) -> str:
    """将客户端幂等键按工作区隔离哈希，保证 <=128 字符且不跨工作区泄露键存在性。"""
    digest = hashlib.sha256(raw_key.strip().encode("utf-8")).hexdigest()
    return f"{workspace_id}:{digest}"


def _compute_payload_fingerprint(canonical: dict[str, Any]) -> str:
    serialized = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _parse_gmail_remote_key(remote_key: str) -> str | None:
    """从 `gmail:{message_id}` 解析 Gmail REST API 邮件 ID。"""
    raw = (remote_key or "").strip()
    if not raw.startswith("gmail:"):
        return None
    gmail_id = raw[len("gmail:") :].strip()
    return gmail_id or None


def _build_gmail_api_provider_for_approval(
    *,
    gmail_api_builder: Callable[..., GmailApiProvider] | None,
    email_address: str,
    access_token: str,
) -> GmailApiProvider:
    if gmail_api_builder is None:
        return GmailApiProvider(email_address=email_address, access_token=access_token)
    return gmail_api_builder(email_address, access_token)


def _parse_remote_key(remote_key: str) -> tuple[str, int, int] | None:
    """从 `{folder}:{uid_validity}:{uid}` 解析远端文件夹、UIDVALIDITY 与整数 UID。"""
    parts = (remote_key or "").rsplit(":", 2)
    if len(parts) != 3:
        return None
    folder_remote_id, raw_validity, raw_uid = parts
    try:
        uid_validity = int(raw_validity)
        uid = int(raw_uid)
    except ValueError:
        return None
    if not folder_remote_id or uid_validity < 0 or uid <= 0:
        return None
    return folder_remote_id, uid_validity, uid


def _insert_tombstone_idempotent(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    account_id: uuid.UUID,
    remote_key: str,
    internet_message_id: str | None,
    deleted_at: Any,
) -> None:
    """并发安全地写入永久删除墓碑（PostgreSQL / SQLite 均使用 ON CONFLICT DO NOTHING）。"""
    values = {
        "id": uuid.uuid4(),
        "workspace_id": workspace_id,
        "account_id": account_id,
        "remote_key": remote_key,
        "internet_message_id": internet_message_id,
        "deleted_at": deleted_at,
    }
    dialect_name = db.get_bind().dialect.name
    if dialect_name == "postgresql":
        stmt = (
            pg_insert(MailDeletionTombstone)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["account_id", "remote_key"])
        )
        db.execute(stmt)
        return
    if dialect_name == "sqlite":
        stmt = (
            sqlite_insert(MailDeletionTombstone)
            .values(**values)
            .on_conflict_do_nothing(index_elements=["account_id", "remote_key"])
        )
        db.execute(stmt)
        return

    try:
        with db.begin_nested():
            db.add(MailDeletionTombstone(**values))
            db.flush()
    except IntegrityError:
        pass


def _save_idempotent_approval(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    action_type: str,
    raw_idempotency_key: str,
    fingerprint: str,
    payload_data: dict[str, Any],
) -> tuple[Approval, bool]:
    """按工作区作用域幂等写入待确认审批单（返回 (approval, is_created)）。"""
    scoped_key = _make_scoped_idempotency_key(workspace_id, raw_idempotency_key)
    existing = db.scalar(
        select(Approval).where(
            Approval.workspace_id == workspace_id,
            Approval.idempotency_key == scoped_key,
        )
    )
    if existing is not None:
        if (
            existing.action_type != action_type
            or existing.payload.get("request_fingerprint") != fingerprint
        ):
            raise ConflictError(
                "幂等键已被不同内容的审批单占用，请重新生成审批请求",
                code="idempotency_payload_mismatch",
            )
        return existing, False

    approval = Approval(
        workspace_id=workspace_id,
        action_type=action_type,
        idempotency_key=scoped_key,
        payload=payload_data,
        status="pending",
    )
    db.add(approval)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raced = db.scalar(
            select(Approval).where(
                Approval.workspace_id == workspace_id,
                Approval.idempotency_key == scoped_key,
            )
        )
        if (
            raced is not None
            and raced.action_type == action_type
            and raced.payload.get("request_fingerprint") == fingerprint
        ):
            return raced, False
        raise ConflictError(
            "幂等键冲突，请勿使用相同幂等键提交不同内容",
            code="idempotency_payload_mismatch",
        ) from exc

    db.refresh(approval)
    return approval, True


def create_send_mail_approval(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    request: CreateSendMailApprovalRequest,
) -> tuple[Approval, bool]:
    """创建待人工确认的发信审批单（返回 (approval, is_created)）。

    在创建阶段提前调用 build_mime_email 做收件人格式与 CRLF 头注入校验，确保入库的待确认内容合法。
    """
    account = db.scalar(
        select(EmailAccount).where(
            EmailAccount.id == request.account_id,
            EmailAccount.workspace_id == workspace_id,
        )
    )
    if account is None:
        raise NotFoundError("发件邮箱账号不存在")
    if account.connection_status != "connected":
        raise AppError(
            "发件邮箱账号未连接或已断开，请重新绑定授权码",
            code="account_disconnected",
            status_code=400,
        )

    in_reply_to: str | None = None
    references: list[str] = []
    subject = (request.subject or "").strip()

    if request.reply_to_message_id is not None:
        orig_msg = db.scalar(
            select(MailMessage).where(
                MailMessage.id == request.reply_to_message_id,
                MailMessage.workspace_id == workspace_id,
            )
        )
        if orig_msg is None:
            raise NotFoundError("原回复邮件不存在")
        if orig_msg.internet_message_id:
            candidate_id = orig_msg.internet_message_id.strip()
            # 仅在原邮件 Message-ID 为合法单行 ASCII <...> 时才写入线程头，防止畸形外来头阻塞回复
            if (
                candidate_id.isascii()
                and candidate_id.startswith("<")
                and candidate_id.endswith(">")
                and not any(ch.isspace() for ch in candidate_id)
            ):
                in_reply_to = candidate_id
                references = [candidate_id]
        if not subject:
            orig_subj = (orig_msg.subject or "").strip()
            subject = (
                orig_subj
                if orig_subj.lower().startswith("re:")
                else f"Re: {orig_subj or '(无主题)'}"
            )

    clean_to = [item.strip() for item in request.to_recipients if item.strip()]
    clean_cc = [item.strip() for item in request.cc_recipients if item.strip()]

    # 预构建 MIME 验证收件人合法性与 CRLF 头注入（不发生任何网络连接）
    build_mime_email(
        OutboundEmailMessage(
            from_email=account.email_address,
            to_recipients=tuple(clean_to),
            cc_recipients=tuple(clean_cc),
            subject=subject,
            body_text=request.body_text,
            in_reply_to=in_reply_to,
            references=tuple(references),
        )
    )

    canonical_spec = {
        "account_id": str(account.id),
        "reply_to_message_id": (
            str(request.reply_to_message_id)
            if request.reply_to_message_id
            else None
        ),
        "to_recipients": clean_to,
        "cc_recipients": clean_cc,
        "subject": subject,
        "body_text": request.body_text,
    }
    fingerprint = _compute_payload_fingerprint(canonical_spec)
    payload_data: dict[str, Any] = {
        **canonical_spec,
        "account_email": account.email_address,
        "in_reply_to": in_reply_to,
        "references": references,
        "request_fingerprint": fingerprint,
    }
    return _save_idempotent_approval(
        db,
        workspace_id=workspace_id,
        action_type="send_mail",
        raw_idempotency_key=request.idempotency_key,
        fingerprint=fingerprint,
        payload_data=payload_data,
    )


def create_delete_mail_approval(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    request: CreateDeleteMailApprovalRequest,
) -> tuple[Approval, bool]:
    """创建待人工确认的永久删信审批单并固化待删邮件审计快照（绝不直接删库或删盘）。"""
    rows = list(
        db.scalars(
            select(MailMessage).where(
                MailMessage.workspace_id == workspace_id,
                MailMessage.id.in_(request.message_ids),
            )
        )
    )
    msg_by_id = {m.id: m for m in rows}
    if len(msg_by_id) != len(request.message_ids):
        raise NotFoundError("部分待删除邮件不存在或无权访问")

    account_ids = {m.account_id for m in rows}
    folder_ids = {m.folder_id for m in rows if m.folder_id is not None}
    accounts_map = {
        a.id: a
        for a in db.scalars(
            select(EmailAccount).where(
                EmailAccount.workspace_id == workspace_id,
                EmailAccount.id.in_(account_ids),
            )
        )
    }
    folders_map = (
        {
            f.id: f
            for f in db.scalars(
                select(MailFolder).where(
                    MailFolder.workspace_id == workspace_id,
                    MailFolder.id.in_(folder_ids),
                )
            )
        }
        if folder_ids
        else {}
    )

    ordered_messages: list[dict[str, Any]] = []
    for mid in request.message_ids:
        msg = msg_by_id[mid]
        acc = accounts_map.get(msg.account_id)
        folder = folders_map.get(msg.folder_id) if msg.folder_id else None
        ordered_messages.append(
            {
                "id": str(msg.id),
                "account_id": str(msg.account_id),
                "account_email": acc.email_address if acc else None,
                "folder_remote_id": folder.remote_id if folder else None,
                "remote_key": msg.remote_key,
                "subject": msg.subject,
                "sender": msg.sender,
                "received_at": msg.received_at.isoformat(),
                "was_in_trash": msg.deleted_at is not None,
            }
        )

    canonical_spec = {
        "action_type": "delete_mail",
        "message_ids": [str(mid) for mid in request.message_ids],
        "sync_remote_trash": bool(request.sync_remote_trash),
    }
    fingerprint = _compute_payload_fingerprint(canonical_spec)
    payload_data: dict[str, Any] = {
        "message_ids": [str(mid) for mid in request.message_ids],
        "messages": ordered_messages,
        "sync_remote_trash": bool(request.sync_remote_trash),
        "request_fingerprint": fingerprint,
    }
    return _save_idempotent_approval(
        db,
        workspace_id=workspace_id,
        action_type="delete_mail",
        raw_idempotency_key=request.idempotency_key,
        fingerprint=fingerprint,
        payload_data=payload_data,
    )


def _get_approval_detail_raw(
    db: Session, *, workspace_id: uuid.UUID, approval_id: uuid.UUID
) -> Approval:
    """仅执行数据库读取与工作区校验（不触发惰性恢复提交），供内部事务安全调用。"""
    approval = db.scalar(
        select(Approval).where(
            Approval.id == approval_id,
            Approval.workspace_id == workspace_id,
        )
    )
    if approval is None:
        raise NotFoundError("审批单不存在")
    return approval


def list_approvals(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    status_filter: str | None = None,
    limit: int = 50,
) -> list[Approval]:
    """查询工作区内的审批记录列表（查询前惰性恢复超时卡死的 approved 记录，无超时记录时零写入）。"""
    recovered = _recover_stalled_approvals_in_session(
        db, stale_after_seconds=300, workspace_id=workspace_id
    )
    if recovered > 0:
        db.commit()
        db.expire_all()
        logger.warning(
            "Lazily recovered stalled approvals on list workspace_id=%s count=%d",
            workspace_id,
            recovered,
        )

    safe_limit = max(1, min(limit, 100))
    stmt = select(Approval).where(Approval.workspace_id == workspace_id)
    if status_filter and status_filter.strip():
        stmt = stmt.where(Approval.status == status_filter.strip())
    stmt = stmt.order_by(Approval.created_at.desc()).limit(safe_limit)
    return list(db.scalars(stmt))


def get_approval_detail(
    db: Session, *, workspace_id: uuid.UUID, approval_id: uuid.UUID
) -> Approval:
    """获取单条审批记录详情（严格校验 workspace_id，并对超时卡死的 approved 记录执行惰性恢复）。"""
    approval = _get_approval_detail_raw(
        db, workspace_id=workspace_id, approval_id=approval_id
    )
    if approval.status == "approved":
        recovered = _recover_stalled_approvals_in_session(
            db, stale_after_seconds=300, workspace_id=workspace_id
        )
        if recovered > 0:
            db.commit()
            db.expire_all()
            logger.warning(
                "Lazily recovered stalled approval on detail approval_id=%s",
                approval_id,
            )
            approval = _get_approval_detail_raw(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
    return approval


def reject_approval(
    db: Session, *, workspace_id: uuid.UUID, approval_id: uuid.UUID
) -> Approval:
    """人工驳回或取消处于 pending 状态的审批单（不触发任何外部副作用）。"""
    now = utc_now()
    res = db.execute(
        update(Approval)
        .where(
            Approval.id == approval_id,
            Approval.workspace_id == workspace_id,
            Approval.status == "pending",
        )
        .values(status="rejected", updated_at=now)
    )
    if res.rowcount == 1:
        db.commit()
        return _get_approval_detail_raw(
            db, workspace_id=workspace_id, approval_id=approval_id
        )

    db.rollback()
    existing = _get_approval_detail_raw(
        db, workspace_id=workspace_id, approval_id=approval_id
    )
    if existing.status == "rejected":
        return existing
    raise ConflictError(
        f"当前审批单状态为 {existing.status}，无法驳回",
        code="invalid_approval_transition",
    )


def _normalize_utc(dt: datetime | None) -> datetime | None:
    """将可能无时区信息（如 SQLite 读出）的时间统一归一化为 UTC aware datetime。"""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _next_monotonic_utc(prev: datetime | None = None) -> datetime:
    """生成严格单调递增的 UTC 时间戳，避免高频更新同微秒碰撞影响 updated_at 乐观锁。"""
    now = utc_now()
    prev_utc = _normalize_utc(prev)
    if prev_utc is not None and now <= prev_utc:
        return prev_utc + timedelta(microseconds=1)
    return now


def _merge_execution_stage(
    payload: dict[str, Any] | None,
    *,
    stage: str,
    extra_execution: dict[str, Any] | None = None,
    extra_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在不覆盖已有 payload 其他键的前提下，合并更新 execution 阶段与附加字段。"""
    base_payload = dict(payload or {})
    raw_exec = base_payload.get("execution")
    exec_dict: dict[str, Any] = dict(raw_exec) if isinstance(raw_exec, dict) else {}
    prev_stage = exec_dict.get("stage")
    if stage == "failed" and isinstance(prev_stage, str) and prev_stage != "failed":
        exec_dict["failed_at_stage"] = prev_stage
    exec_dict["stage"] = stage
    if extra_execution:
        exec_dict.update(extra_execution)
    merged: dict[str, Any] = {
        **base_payload,
        "execution": exec_dict,
    }
    if extra_payload:
        merged.update(extra_payload)
    return merged


def _cas_update_approved_approval(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    values: dict[str, Any],
) -> bool:
    """仅当审批单仍处于 approved 所有权状态时原子更新记录，防止僵尸工作线程覆盖已恢复或已结案记录。"""
    res = db.execute(
        update(Approval)
        .where(
            Approval.id == approval_id,
            Approval.workspace_id == workspace_id,
            Approval.status == "approved",
        )
        .values(**values)
    )
    return res.rowcount == 1


def _mark_approval_failed(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    error_code: str,
    needs_reconciliation: bool = False,
) -> bool:
    """记录已确认失败或交由人工核对，保留已经提交的进度及人工结案结果。"""
    with session_factory() as db:
        rec = _get_approval_detail_raw(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        if rec.status != "approved":
            db.rollback()
            logger.warning(
                "Skip marking approval failed because status changed approval_id=%s status=%s",
                approval_id,
                rec.status,
            )
            return False

        next_now = _next_monotonic_utc(rec.updated_at)
        next_payload = {**rec.payload, "error_code": error_code}
        if not needs_reconciliation:
            next_payload = _merge_execution_stage(next_payload, stage="failed")
        updated = _cas_update_approved_approval(
            db,
            workspace_id=workspace_id,
            approval_id=approval_id,
            values={
                "status": "needs_reconciliation" if needs_reconciliation else "failed",
                "payload": next_payload,
                "updated_at": next_now,
            },
        )
        if not updated:
            db.rollback()
            logger.warning(
                "Skip marking approval failed due to concurrent state transition approval_id=%s",
                approval_id,
            )
            return False

        db.commit()
        return True


def _begin_gmail_approval_request(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    trash_target: dict[str, str] | None = None,
) -> None:
    """紧邻 Gmail 写请求续租审批，移信时先记下这次在途的邮件。"""
    with session_factory() as db:
        rec = _get_approval_detail_raw(db, workspace_id=workspace_id, approval_id=approval_id)
        values: dict[str, Any] = {"updated_at": _next_monotonic_utc(rec.updated_at)}
        if trash_target is not None:
            values["payload"] = {
                **rec.payload,
                "execution": {**rec.payload["execution"], "gmail_trash_in_flight": trash_target},
            }
        if rec.status == "approved" and _cas_update_approved_approval(
            db,
            workspace_id=workspace_id,
            approval_id=approval_id,
            values=values,
        ):
            db.commit()
            return
    raise ConflictError("审批单已被挂起或人工结案，已中止后续操作", code="approval_state_changed")


def _record_gmail_trash_receipt(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    batches: list[dict[str, Any]],
    moved_count: int,
    trash_target: dict[str, str],
    rejection_code: str | None = None,
) -> None:
    """录入已确认的移信或拒绝回执，挂起或结案后保留原决定。"""
    for _ in range(3):
        with session_factory() as db:
            rec = _get_approval_detail_raw(db, workspace_id=workspace_id, approval_id=approval_id)
            status = rec.status
            execution = rec.payload.get("execution") or {}
            if (
                status not in {"approved", "needs_reconciliation", "executed", "failed"}
                or execution.get("gmail_trash_in_flight") != trash_target
            ):
                break
            resolved = status in {"executed", "failed"}
            stage = execution["stage"]
            extra_execution: dict[str, Any] = {"gmail_trash_in_flight": None}
            extra_payload: dict[str, Any] = {}
            if rejection_code is not None:
                extra_execution["gmail_trash_rejected"] = {
                    **trash_target, "error_code": rejection_code
                }
            else:
                extra_execution["completed_remote_batches"] = batches
                extra_payload["remote_trashed_count"] = moved_count
                if not resolved:
                    stage = "remote_partial"
            if resolved:
                extra_execution["gmail_receipt_after_resolution"] = True
            payload = _merge_execution_stage(
                rec.payload,
                stage=stage,
                extra_execution=extra_execution,
                extra_payload=extra_payload,
            )
            result = db.execute(
                update(Approval)
                .where(
                    Approval.id == approval_id,
                    Approval.workspace_id == workspace_id,
                    Approval.status == status,
                    Approval.updated_at == rec.updated_at,
                )
                .values(payload=payload, updated_at=_next_monotonic_utc(rec.updated_at))
            )
            if result.rowcount == 1:
                db.commit()
                if status == "approved":
                    return
                break
    raise ConflictError("审批单已被挂起或人工结案，已中止后续操作", code="approval_state_changed")


def _recover_stalled_approvals_in_session(
    db: Session,
    *,
    stale_after_seconds: int = 300,
    workspace_id: uuid.UUID | None = None,
) -> int:
    """在当前数据库会话中基于 status=='approved' 与 updated_at 乐观锁原子恢复超时审批单。

    当不存在超时的 approved 记录时保持纯只读（零 UPDATE / 零事务写入）。
    """
    now = utc_now()
    stmt = select(Approval).where(Approval.status == "approved")
    if workspace_id is not None:
        stmt = stmt.where(Approval.workspace_id == workspace_id)
    candidates = list(db.scalars(stmt))
    if not candidates:
        return 0

    recovered_count = 0
    cutoff = (
        now - timedelta(seconds=stale_after_seconds)
        if stale_after_seconds > 0
        else None
    )
    for row in candidates:
        observed_updated_at = row.updated_at
        if cutoff is not None:
            updated_utc = _normalize_utc(observed_updated_at)
            if updated_utc is not None and updated_utc > cutoff:
                continue

        next_payload = {
            **dict(row.payload or {}),
            "error_code": "interrupted_during_execution",
        }
        next_now = _next_monotonic_utc(observed_updated_at)
        upd_stmt = update(Approval).where(
            Approval.id == row.id,
            Approval.status == "approved",
        )
        if observed_updated_at is not None:
            upd_stmt = upd_stmt.where(Approval.updated_at == observed_updated_at)

        res = db.execute(
            upd_stmt.values(
                status="needs_reconciliation",
                payload=next_payload,
                updated_at=next_now,
            )
        )
        if res.rowcount == 1:
            recovered_count += 1

    return recovered_count


def recover_stalled_approvals(
    session_factory: sessionmaker[Session],
    *,
    stale_after_seconds: int = 300,
    workspace_id: uuid.UUID | None = None,
) -> int:
    """将进程重启遗留或执行超时的 approved 审批单原子转为 needs_reconciliation。

    安全红线：严禁回退为 pending，严禁自动重发 SMTP 邮件或自动重试 IMAP 远端移入垃圾箱；
    通过 updated_at 乐观锁防止覆盖活跃工作线程刚提交的进度批次，交由人工核实后结案。
    """
    with session_factory() as db:
        recovered_count = _recover_stalled_approvals_in_session(
            db,
            stale_after_seconds=stale_after_seconds,
            workspace_id=workspace_id,
        )
        if recovered_count > 0:
            db.commit()
            logger.warning(
                "Recovered stalled approvals count=%d stale_after_seconds=%d",
                recovered_count,
                stale_after_seconds,
            )
        else:
            db.rollback()
        return recovered_count


def reconcile_approval(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    request: ReconcileApprovalRequest,
) -> Approval:
    """人工核实外部执行结果后，将 needs_reconciliation 审批单结案为 executed 或 failed。

    绝不触发任何 SMTP 发信、IMAP 远端移入垃圾箱或本地删库/删盘副作用。
    """
    existing = _get_approval_detail_raw(
        db, workspace_id=workspace_id, approval_id=approval_id
    )
    if existing.status != "needs_reconciliation":
        raise ConflictError(
            f"当前审批单状态为 {existing.status}，仅待人工核对记录允许执行人工结案",
            code="invalid_approval_transition",
        )
    if request.expected_updated_at is not None and (
        _normalize_utc(existing.updated_at) != _normalize_utc(request.expected_updated_at)
    ):
        raise ConflictError(
            "审批记录已更新，请查看最新进度后再结案", code="approval_state_changed"
        )

    now = _next_monotonic_utc(existing.updated_at)
    clean_note = (request.note or "").strip() or None
    cur_payload = dict(existing.payload or {})

    if request.resolution == "mark_executed":
        target_status = "executed"
        executed_at = existing.executed_at or now
        error_code = None
    else:
        target_status = "failed"
        executed_at = existing.executed_at
        error_code = cur_payload.get("error_code") or "reconciled_failed"

    next_payload = {
        **cur_payload,
        "error_code": error_code,
        "reconciled_at": now.isoformat(),
        "reconcile_resolution": request.resolution,
        "reconcile_note": clean_note,
    }

    res = db.execute(
        update(Approval)
        .where(
            Approval.id == approval_id,
            Approval.workspace_id == workspace_id,
            Approval.status == "needs_reconciliation",
            Approval.updated_at == existing.updated_at,
        )
        .values(
            status=target_status,
            executed_at=executed_at,
            payload=next_payload,
            updated_at=now,
        )
    )
    if res.rowcount == 0:
        db.rollback()
        latest = _get_approval_detail_raw(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        raise ConflictError(
            f"当前审批单状态已变更为 {latest.status}，无法执行人工结案",
            code="invalid_approval_transition",
        )

    db.commit()
    db.expire_all()
    return _get_approval_detail_raw(
        db, workspace_id=workspace_id, approval_id=approval_id
    )


def _execute_send_mail_approval(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    payload_snapshot: dict[str, Any],
    sender_builder: MailSenderBuilder,
    oauth_client: GoogleOAuthClient | None = None,
) -> Approval:
    """执行已抢占的 send_mail 审批单（短事务读取凭据并记 remote_io_started -> 无事务 SMTP -> 短事务 CAS 终态）。"""
    with session_factory() as db:
        rec = _get_approval_detail_raw(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        if rec.status != "approved":
            db.rollback()
            logger.warning(
                "Abort send_mail before SMTP because status changed approval_id=%s status=%s",
                approval_id,
                rec.status,
            )
            raise ConflictError(
                "审批单状态已变更，已中止发信执行",
                code="approval_state_changed",
            )

        raw_acc_id = uuid.UUID(str(payload_snapshot["account_id"]))
        account = db.scalar(
            select(EmailAccount).where(
                EmailAccount.id == raw_acc_id,
                EmailAccount.workspace_id == workspace_id,
            )
        )
        cred = (
            db.scalar(
                select(AccountCredential).where(
                    AccountCredential.account_id == account.id
                )
            )
            if account is not None
            else None
        )
        if (
            account is None
            or account.connection_status != "connected"
            or cred is None
        ):
            next_now = _next_monotonic_utc(rec.updated_at)
            next_payload = _merge_execution_stage(
                rec.payload,
                stage="failed",
                extra_payload={"error_code": "account_disconnected"},
            )
            if _cas_update_approved_approval(
                db,
                workspace_id=workspace_id,
                approval_id=approval_id,
                values={
                    "status": "failed",
                    "payload": next_payload,
                    "updated_at": next_now,
                },
            ):
                db.commit()
            else:
                db.rollback()
            raise AppError(
                "发件邮箱账号未连接或授权凭据缺失，无法发送邮件",
                code="account_disconnected",
                status_code=400,
            )

        provider_type = account.provider
        sender_email = account.email_address
        auth_code = ""
        try:
            envelope = CredentialEnvelope.from_model(cred)
            if provider_type == "gmail_oauth":
                if envelope.credential_format != "oauth2_json" or not envelope.access_token:
                    raise ValueError("Invalid OAuth2 credential")
            else:
                auth_code = envelope.require_raw_secret()
        except ValueError as exc:
            next_now = _next_monotonic_utc(rec.updated_at)
            next_payload = _merge_execution_stage(
                rec.payload,
                stage="failed",
                extra_payload={"error_code": "credential_decrypt_failed"},
            )
            if _cas_update_approved_approval(
                db,
                workspace_id=workspace_id,
                approval_id=approval_id,
                values={
                    "status": "failed",
                    "payload": next_payload,
                    "updated_at": next_now,
                },
            ):
                db.commit()
            else:
                db.rollback()
            raise AppError(
                "邮箱授权凭据解密失败，请重新绑定邮箱授权码或应用专用密码",
                code="credential_decrypt_failed",
                status_code=400,
            ) from exc

        io_now = _next_monotonic_utc(rec.updated_at)
        io_payload = _merge_execution_stage(rec.payload, stage="remote_io_started")
        if not _cas_update_approved_approval(
            db,
            workspace_id=workspace_id,
            approval_id=approval_id,
            values={"payload": io_payload, "updated_at": io_now},
        ):
            db.rollback()
            logger.warning(
                "Abort send_mail before SMTP due to concurrent state transition approval_id=%s",
                approval_id,
            )
            raise ConflictError(
                "审批单状态已变更，已中止发信执行",
                code="approval_state_changed",
            )
        db.commit()

    outbound = OutboundEmailMessage(
        from_email=sender_email,
        to_recipients=tuple(str(x) for x in payload_snapshot.get("to_recipients", [])),
        cc_recipients=tuple(str(x) for x in payload_snapshot.get("cc_recipients", [])),
        subject=str(payload_snapshot.get("subject") or ""),
        body_text=str(payload_snapshot.get("body_text") or ""),
        in_reply_to=(
            str(payload_snapshot["in_reply_to"])
            if payload_snapshot.get("in_reply_to")
            else None
        ),
        references=tuple(str(x) for x in payload_snapshot.get("references", [])),
    )

    try:
        send_secret = auth_code
        if provider_type == "gmail_oauth":
            send_secret, _ = ensure_fresh_gmail_oauth_token(
                session_factory,
                workspace_id=workspace_id,
                account_id=raw_acc_id,
                oauth_client=oauth_client,
            )
        sender = sender_builder(provider_type, sender_email, send_secret)
        with sender:
            if provider_type == "gmail_oauth":
                _begin_gmail_approval_request(
                    session_factory, workspace_id=workspace_id, approval_id=approval_id
                )
            receipt = sender.send_message(outbound)
    except AppError as exc:
        logger.warning(
            "Approval send_mail failed approval_id=%s account_id=%s code=%s",
            approval_id,
            raw_acc_id,
            exc.code,
        )
        _mark_approval_failed(
            session_factory,
            workspace_id=workspace_id,
            approval_id=approval_id,
            error_code=exc.code,
            needs_reconciliation=isinstance(exc, GmailApiOutcomeUnknownError),
        )
        raise
    except Exception as exc:
        logger.warning(
            "Approval send_mail unexpected error approval_id=%s account_id=%s",
            approval_id,
            raw_acc_id,
        )
        error_code = "gmail_send_unexpected_error" if provider_type == "gmail_oauth" else "smtp_unexpected_error"
        _mark_approval_failed(
            session_factory,
            workspace_id=workspace_id,
            approval_id=approval_id,
            error_code=error_code,
        )
        raise ExternalServiceError(
            "发送邮件时发生未知外部异常", code=error_code
        ) from exc

    with session_factory() as db:
        rec = _get_approval_detail_raw(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        if rec.status != "approved":
            db.rollback()
            logger.warning(
                "Skip send_mail executed commit because status changed approval_id=%s status=%s",
                approval_id,
                rec.status,
            )
            raise ConflictError(
                "该审批单已被挂起或人工结案，未覆盖当前状态",
                code="approval_state_changed",
            )

        done_now = _next_monotonic_utc(rec.updated_at)
        done_payload = _merge_execution_stage(
            rec.payload,
            stage="completed",
            extra_payload={
                "sent_message_id": receipt.internet_message_id,
                "error_code": None,
            },
        )
        if not _cas_update_approved_approval(
            db,
            workspace_id=workspace_id,
            approval_id=approval_id,
            values={
                "status": "executed",
                "executed_at": done_now,
                "updated_at": done_now,
                "payload": done_payload,
            },
        ):
            db.rollback()
            logger.warning(
                "Skip send_mail executed commit due to concurrent state transition approval_id=%s",
                approval_id,
            )
            raise ConflictError(
                "该审批单已被挂起或人工结案，未覆盖当前状态",
                code="approval_state_changed",
            )

        db.commit()
        db.expire_all()
        final_rec = _get_approval_detail_raw(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        logger.info(
            "Approval send_mail executed approval_id=%s account_id=%s",
            approval_id,
            raw_acc_id,
        )
        return final_rec


def _execute_delete_mail_approval(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    payload_snapshot: dict[str, Any],
    storage: StorageBackend | None,
    provider_builder: MailProviderBuilder | None,
    oauth_client: GoogleOAuthClient | None = None,
    gmail_api_builder: Callable[..., GmailApiProvider] | None = None,
) -> Approval:
    """执行已抢占的 delete_mail 审批单：可选远端移入垃圾箱 -> local_cleanup -> 墓碑+删库 -> 零引用删盘。"""
    target_ids = [
        uuid.UUID(str(mid)) for mid in (payload_snapshot.get("message_ids") or [])
    ]
    sync_remote_trash = bool(payload_snapshot.get("sync_remote_trash", False))

    # 阶段 1（仅在 sync_remote_trash=True 时）：短事务准备远端凭据与按账号分组的 IMAP UID / Gmail ID
    remote_plan: list[
        tuple[uuid.UUID, str, str, str, dict[tuple[str, int], list[int]]]
    ] = []
    gmail_remote_plan: list[tuple[uuid.UUID, str, list[str]]] = []
    if sync_remote_trash:
        if provider_builder is None and gmail_api_builder is None:
            _mark_approval_failed(
                session_factory,
                workspace_id=workspace_id,
                approval_id=approval_id,
                error_code="remote_provider_unavailable",
            )
            raise AppError(
                "远端邮箱协议构建器未配置，无法同步移入远端垃圾箱",
                code="remote_provider_unavailable",
                status_code=500,
            )

        with session_factory() as db:
            rec = _get_approval_detail_raw(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            if rec.status != "approved":
                db.rollback()
                logger.warning(
                    "Abort delete_mail stage 1 because status changed approval_id=%s status=%s",
                    approval_id,
                    rec.status,
                )
                raise ConflictError(
                    "审批单已被挂起或人工结案，已中止删除执行",
                    code="approval_state_changed",
                )

            existing_msgs = list(
                db.scalars(
                    select(MailMessage).where(
                        MailMessage.workspace_id == workspace_id,
                        MailMessage.id.in_(target_ids),
                    )
                )
            )
            order_index = {mid: idx for idx, mid in enumerate(target_ids)}
            existing_msgs.sort(key=lambda m: order_index.get(m.id, len(target_ids)))

            grouped_uids: dict[uuid.UUID, dict[tuple[str, int], list[int]]] = defaultdict(
                lambda: defaultdict(list)
            )
            grouped_gmail_ids: dict[uuid.UUID, list[str]] = defaultdict(list)
            for msg in existing_msgs:
                parsed_rk = _parse_remote_key(msg.remote_key)
                if parsed_rk is not None:
                    folder_remote_id, expected_validity, uid = parsed_rk
                    grouped_uids[msg.account_id][(folder_remote_id, expected_validity)].append(
                        uid
                    )
                    continue
                gmail_id = _parse_gmail_remote_key(msg.remote_key)
                if gmail_id is not None:
                    grouped_gmail_ids[msg.account_id].append(gmail_id)

            for acc_id, gmail_ids in grouped_gmail_ids.items():
                account = db.scalar(
                    select(EmailAccount).where(
                        EmailAccount.id == acc_id,
                        EmailAccount.workspace_id == workspace_id,
                    )
                )
                cred = (
                    db.scalar(
                        select(AccountCredential).where(
                            AccountCredential.account_id == account.id
                        )
                    )
                    if account is not None
                    else None
                )
                if (
                    account is None
                    or account.connection_status != "connected"
                    or cred is None
                ):
                    next_now = _next_monotonic_utc(rec.updated_at)
                    next_payload = _merge_execution_stage(
                        rec.payload,
                        stage="failed",
                        extra_payload={"error_code": "account_disconnected"},
                    )
                    if _cas_update_approved_approval(
                        db,
                        workspace_id=workspace_id,
                        approval_id=approval_id,
                        values={
                            "status": "failed",
                            "payload": next_payload,
                            "updated_at": next_now,
                        },
                    ):
                        db.commit()
                    else:
                        db.rollback()
                    raise AppError(
                        "邮箱账号未连接或授权凭据缺失，无法同步移入远端垃圾箱",
                        code="account_disconnected",
                        status_code=400,
                    )
                gmail_remote_plan.append(
                    (account.id, account.email_address, list(dict.fromkeys(gmail_ids)))
                )

            for acc_id, folder_map in grouped_uids.items():
                account = db.scalar(
                    select(EmailAccount).where(
                        EmailAccount.id == acc_id,
                        EmailAccount.workspace_id == workspace_id,
                    )
                )
                cred = (
                    db.scalar(
                        select(AccountCredential).where(
                            AccountCredential.account_id == account.id
                        )
                    )
                    if account is not None
                    else None
                )
                if (
                    account is None
                    or account.connection_status != "connected"
                    or cred is None
                ):
                    next_now = _next_monotonic_utc(rec.updated_at)
                    next_payload = _merge_execution_stage(
                        rec.payload,
                        stage="failed",
                        extra_payload={"error_code": "account_disconnected"},
                    )
                    if _cas_update_approved_approval(
                        db,
                        workspace_id=workspace_id,
                        approval_id=approval_id,
                        values={
                            "status": "failed",
                            "payload": next_payload,
                            "updated_at": next_now,
                        },
                    ):
                        db.commit()
                    else:
                        db.rollback()
                    raise AppError(
                        "邮箱账号未连接或授权凭据缺失，无法同步移入远端垃圾箱",
                        code="account_disconnected",
                        status_code=400,
                    )
                try:
                    auth_code = CredentialEnvelope.from_model(cred).require_raw_secret()
                except ValueError as exc:
                    next_now = _next_monotonic_utc(rec.updated_at)
                    next_payload = _merge_execution_stage(
                        rec.payload,
                        stage="failed",
                        extra_payload={"error_code": "credential_decrypt_failed"},
                    )
                    if _cas_update_approved_approval(
                        db,
                        workspace_id=workspace_id,
                        approval_id=approval_id,
                        values={
                            "status": "failed",
                            "payload": next_payload,
                            "updated_at": next_now,
                        },
                    ):
                        db.commit()
                    else:
                        db.rollback()
                    raise AppError(
                        "邮箱授权凭据解密失败，请重新绑定授权码",
                        code="credential_decrypt_failed",
                        status_code=400,
                    ) from exc

                remote_plan.append(
                    (
                        account.id,
                        account.provider,
                        account.email_address,
                        auth_code,
                        {k: list(v) for k, v in folder_map.items()},
                    )
                )

            io_now = _next_monotonic_utc(rec.updated_at)
            io_payload = _merge_execution_stage(rec.payload, stage="remote_io_started")
            if not _cas_update_approved_approval(
                db,
                workspace_id=workspace_id,
                approval_id=approval_id,
                values={"payload": io_payload, "updated_at": io_now},
            ):
                db.rollback()
                logger.warning(
                    "Abort delete_mail before remote I/O due to state transition approval_id=%s",
                    approval_id,
                )
                raise ConflictError(
                    "审批单已被挂起或人工结案，已中止删除执行",
                    code="approval_state_changed",
                )
            db.commit()

    # 阶段 2（无长事务）：校验所有权与远端 UIDVALIDITY 并按文件夹分批移入垃圾箱；每批后 CAS 记录进度
    remote_trashed_count = 0
    completed_remote_batches: list[dict[str, Any]] = []
    confirmed_gmail_move = False
    gmail_request_in_flight = False
    if sync_remote_trash and (
        (remote_plan and provider_builder is not None) or gmail_remote_plan
    ):
        try:
            for acc_id, acc_email, gmail_ids in gmail_remote_plan:
                fresh_token, _ = ensure_fresh_gmail_oauth_token(
                    session_factory,
                    workspace_id=workspace_id,
                    account_id=acc_id,
                    oauth_client=oauth_client,
                )
                api_provider = _build_gmail_api_provider_for_approval(
                    gmail_api_builder=gmail_api_builder,
                    email_address=acc_email,
                    access_token=fresh_token,
                )
                with api_provider:
                    gmail_batch: dict[str, Any] = {
                        "account_id": str(acc_id),
                        "folder_remote_id": "INBOX",
                        "uid_validity": 0,
                        "uids": [],
                        "gmail_ids": [],
                        "moved_count": 0,
                    }
                    completed_remote_batches.append(gmail_batch)
                    for gid in gmail_ids:
                        trash_target = {"account_id": str(acc_id), "gmail_id": gid}
                        _begin_gmail_approval_request(
                            session_factory,
                            workspace_id=workspace_id,
                            approval_id=approval_id,
                            trash_target=trash_target,
                        )
                        gmail_request_in_flight = True
                        try:
                            moved = api_provider.trash_message(gid)
                        except AppError as exc:
                            if not isinstance(exc, GmailApiOutcomeUnknownError):
                                _record_gmail_trash_receipt(
                                    session_factory,
                                    workspace_id=workspace_id,
                                    approval_id=approval_id,
                                    batches=completed_remote_batches,
                                    moved_count=remote_trashed_count,
                                    trash_target=trash_target,
                                    rejection_code=exc.code,
                                )
                                gmail_request_in_flight = False
                            raise
                        gmail_batch["gmail_ids"].append(gid)
                        gmail_batch["moved_count"] += int(moved)
                        remote_trashed_count += int(moved)
                        confirmed_gmail_move = confirmed_gmail_move or moved
                        _record_gmail_trash_receipt(
                            session_factory,
                            workspace_id=workspace_id,
                            approval_id=approval_id,
                            batches=completed_remote_batches,
                            moved_count=remote_trashed_count,
                            trash_target=trash_target,
                        )
                        gmail_request_in_flight = False

            for _acc_id, prov_type, acc_email, secret, folder_map in (
                remote_plan if provider_builder is not None else []
            ):
                provider = provider_builder(prov_type, acc_email, secret)
                with provider:
                    folder_status_cache: dict[str, int] = {}
                    for (folder_remote_id, expected_validity), uids in folder_map.items():
                        with session_factory() as guard_db:
                            cur_status = guard_db.scalar(
                                select(Approval.status).where(
                                    Approval.id == approval_id,
                                    Approval.workspace_id == workspace_id,
                                )
                            )
                        if cur_status != "approved":
                            logger.warning(
                                "Abort delete_mail remote batch before move because status changed approval_id=%s status=%s",
                                approval_id,
                                cur_status,
                            )
                            raise ConflictError(
                                "审批单已被挂起或人工结案，已中止后续远端与本地删除",
                                code="approval_state_changed",
                            )

                        if folder_remote_id not in folder_status_cache:
                            status_info = provider.get_folder_status(folder_remote_id)
                            folder_status_cache[folder_remote_id] = (
                                status_info.uid_validity
                            )
                        actual_validity = folder_status_cache[folder_remote_id]
                        if (
                            expected_validity > 0
                            and actual_validity != expected_validity
                        ):
                            raise ConflictError(
                                "远端邮箱文件夹 UIDVALIDITY 已变更，为防误删其他邮件已中止远端移入垃圾箱",
                                code="imap_uid_validity_mismatch",
                            )
                        moved = provider.move_to_trash(folder_remote_id, uids)
                        remote_trashed_count += moved
                        completed_remote_batches.append(
                            {
                                "account_id": str(_acc_id),
                                "folder_remote_id": folder_remote_id,
                                "uid_validity": actual_validity,
                                "uids": list(uids),
                                "moved_count": moved,
                            }
                        )
                        with session_factory() as progress_db:
                            rec_prog = _get_approval_detail_raw(
                                progress_db,
                                workspace_id=workspace_id,
                                approval_id=approval_id,
                            )
                            if rec_prog.status != "approved":
                                progress_db.rollback()
                                logger.warning(
                                    "Abort delete_mail after batch because status changed approval_id=%s status=%s",
                                    approval_id,
                                    rec_prog.status,
                                )
                                raise ConflictError(
                                    "审批单已被挂起或人工结案，已中止后续远端与本地删除",
                                    code="approval_state_changed",
                                )
                            prog_now = _next_monotonic_utc(rec_prog.updated_at)
                            prog_payload = _merge_execution_stage(
                                rec_prog.payload,
                                stage="remote_partial",
                                extra_execution={
                                    "completed_remote_batches": list(
                                        completed_remote_batches
                                    )
                                },
                                extra_payload={
                                    "remote_trashed_count": remote_trashed_count
                                },
                            )
                            if not _cas_update_approved_approval(
                                progress_db,
                                workspace_id=workspace_id,
                                approval_id=approval_id,
                                values={
                                    "payload": prog_payload,
                                    "updated_at": prog_now,
                                },
                            ):
                                progress_db.rollback()
                                logger.warning(
                                    "Abort delete_mail progress commit due to concurrent transition approval_id=%s",
                                    approval_id,
                                )
                                raise ConflictError(
                                    "审批单已被挂起或人工结案，已中止后续远端与本地删除",
                                    code="approval_state_changed",
                                )
                            progress_db.commit()
        except AppError as exc:
            logger.warning(
                "Approval delete_mail remote trash aborted/failed approval_id=%s code=%s",
                approval_id,
                exc.code,
            )
            uncertain = isinstance(exc, GmailApiOutcomeUnknownError)
            _mark_approval_failed(
                session_factory,
                workspace_id=workspace_id,
                approval_id=approval_id,
                error_code=exc.code,
                needs_reconciliation=confirmed_gmail_move or uncertain,
            )
            if confirmed_gmail_move and exc.code != "approval_state_changed":
                raise ExternalServiceError(
                    "已有 Gmail 邮件移入垃圾箱，请先核对远端与本地状态", code=exc.code
                ) from exc
            raise
        except Exception as exc:
            logger.warning(
                "Approval delete_mail remote trash unexpected error approval_id=%s",
                approval_id,
            )
            _mark_approval_failed(
                session_factory,
                workspace_id=workspace_id,
                approval_id=approval_id,
                error_code="remote_trash_unexpected_error",
                needs_reconciliation=confirmed_gmail_move or gmail_request_in_flight,
            )
            raise ExternalServiceError(
                "同步移入远端垃圾箱时发生未知外部异常",
                code="remote_trash_unexpected_error",
            ) from exc

    # 进入本地物理清理前先短事务持久化 stage="local_cleanup" 并校验所有权
    with session_factory() as stage_db:
        rec_stage = _get_approval_detail_raw(
            stage_db, workspace_id=workspace_id, approval_id=approval_id
        )
        if rec_stage.status != "approved":
            stage_db.rollback()
            logger.warning(
                "Abort delete_mail before local_cleanup because status changed approval_id=%s status=%s",
                approval_id,
                rec_stage.status,
            )
            raise ConflictError(
                "审批单已被挂起或人工结案，已中止本地邮件清理",
                code="approval_state_changed",
            )
        stage_now = _next_monotonic_utc(rec_stage.updated_at)
        stage_payload = _merge_execution_stage(rec_stage.payload, stage="local_cleanup")
        if not _cas_update_approved_approval(
            stage_db,
            workspace_id=workspace_id,
            approval_id=approval_id,
            values={"payload": stage_payload, "updated_at": stage_now},
        ):
            stage_db.rollback()
            logger.warning(
                "Abort delete_mail local_cleanup transition due to concurrent state change approval_id=%s",
                approval_id,
            )
            raise ConflictError(
                "审批单已被挂起或人工结案，已中止本地邮件清理",
                code="approval_state_changed",
            )
        stage_db.commit()

    # 阶段 3 & 4（按工作区加存储协调锁）：校验所有权 -> 原子写墓碑 -> 删库 -> 零引用筛选 -> Outbox 预写与 CAS 提交 -> 删盘
    safe_delete_keys: list[str] = []
    created_task_ids: dict[str, uuid.UUID] = {}
    with get_workspace_storage_lock(workspace_id):
        try:
            with session_factory() as db:
                rec = _get_approval_detail_raw(
                    db, workspace_id=workspace_id, approval_id=approval_id
                )
                if rec.status != "approved":
                    db.rollback()
                    logger.warning(
                        "Abort delete_mail stage 3 before DB mutation because status changed approval_id=%s status=%s",
                        approval_id,
                        rec.status,
                    )
                    raise ConflictError(
                        "审批单已被挂起或人工结案，已中止本地邮件清理",
                        code="approval_state_changed",
                    )

                now = _next_monotonic_utc(rec.updated_at)
                msgs = list(
                    db.scalars(
                        select(MailMessage).where(
                            MailMessage.workspace_id == workspace_id,
                            MailMessage.id.in_(target_ids),
                        )
                    )
                )
                existing_ids = [m.id for m in msgs]
                deleted_count = len(msgs)

                candidate_raw_keys: set[str] = set()
                candidate_att_keys: set[str] = set()

                if existing_ids:
                    # 1) 原子幂等写入墓碑（ON CONFLICT DO NOTHING，杜绝并发删信触发 IntegrityError）
                    for msg in msgs:
                        _insert_tombstone_idempotent(
                            db,
                            workspace_id=workspace_id,
                            account_id=msg.account_id,
                            remote_key=msg.remote_key,
                            internet_message_id=msg.internet_message_id,
                            deleted_at=now,
                        )
                        if msg.raw_mime_storage_key:
                            candidate_raw_keys.add(msg.raw_mime_storage_key)

                    # 2) 收集待删附件磁盘键并显式清理子表（确保 SQLite/PostgreSQL 行为一致）
                    att_rows = list(
                        db.scalars(
                            select(Attachment).where(
                                Attachment.workspace_id == workspace_id,
                                Attachment.message_id.in_(existing_ids),
                            )
                        )
                    )
                    for att in att_rows:
                        if att.storage_key:
                            candidate_att_keys.add(att.storage_key)

                    db.execute(
                        delete(AIAnalysis).where(
                            AIAnalysis.workspace_id == workspace_id,
                            AIAnalysis.message_id.in_(existing_ids),
                        )
                    )
                    db.execute(
                        delete(Attachment).where(
                            Attachment.workspace_id == workspace_id,
                            Attachment.message_id.in_(existing_ids),
                        )
                    )
                    db.execute(
                        delete(MailMessage).where(
                            MailMessage.workspace_id == workspace_id,
                            MailMessage.id.in_(existing_ids),
                        )
                    )
                    db.flush()

                    # 3) 仅筛选零引用磁盘键，防止误删被其他邮件共享的 SHA-256 附件或同哈希原文
                    if candidate_raw_keys:
                        still_used_raw = set(
                            db.scalars(
                                select(MailMessage.raw_mime_storage_key).where(
                                    MailMessage.raw_mime_storage_key.in_(
                                        list(candidate_raw_keys)
                                    )
                                )
                            )
                        )
                        safe_delete_keys.extend(
                            sorted(candidate_raw_keys - still_used_raw)
                        )

                    if candidate_att_keys:
                        still_used_att = set(
                            db.scalars(
                                select(Attachment.storage_key).where(
                                    Attachment.storage_key.in_(
                                        list(candidate_att_keys)
                                    )
                                )
                            )
                        )
                        safe_delete_keys.extend(
                            sorted(candidate_att_keys - still_used_att)
                        )

                safe_delete_keys = list(dict.fromkeys(safe_delete_keys))
                pending_initial = len(safe_delete_keys) if storage is not None else 0
                done_payload = _merge_execution_stage(
                    rec.payload,
                    stage="completed",
                    extra_payload={
                        "deleted_count": deleted_count,
                        "remote_trashed_count": remote_trashed_count,
                        "purged_files_count": 0,
                        "pending_purge_files_count": pending_initial,
                        "error_code": None,
                    },
                )
                if not _cas_update_approved_approval(
                    db,
                    workspace_id=workspace_id,
                    approval_id=approval_id,
                    values={
                        "status": "executed",
                        "executed_at": now,
                        "updated_at": now,
                        "payload": done_payload,
                    },
                ):
                    db.rollback()
                    safe_delete_keys.clear()
                    created_task_ids.clear()
                    logger.warning(
                        "Rollback delete_mail stage 3 because status changed before commit approval_id=%s",
                        approval_id,
                    )
                    raise ConflictError(
                        "审批单已被挂起或人工结案，已回滚本地邮件清理",
                        code="approval_state_changed",
                    )

                if storage is not None and safe_delete_keys:
                    for key in safe_delete_keys:
                        task_id = uuid.uuid4()
                        db.add(
                            StorageCleanupTask(
                                id=task_id,
                                workspace_id=workspace_id,
                                approval_id=approval_id,
                                storage_key=key,
                                status="pending",
                                attempts=0,
                                last_error=None,
                                created_at=now,
                                updated_at=now,
                            )
                        )
                        created_task_ids[key] = task_id

                db.commit()
                db.expire_all()
                final_rec = _get_approval_detail_raw(
                    db, workspace_id=workspace_id, approval_id=approval_id
                )
        except AppError as exc:
            safe_delete_keys.clear()
            created_task_ids.clear()
            _mark_approval_failed(
                session_factory,
                workspace_id=workspace_id,
                approval_id=approval_id,
                error_code=exc.code,
            )
            raise
        except Exception as exc:
            safe_delete_keys.clear()
            created_task_ids.clear()
            logger.warning(
                "Approval delete_mail local cleanup unexpected error approval_id=%s err=%s",
                approval_id,
                type(exc).__name__,
            )
            _mark_approval_failed(
                session_factory,
                workspace_id=workspace_id,
                approval_id=approval_id,
                error_code="local_cleanup_failed",
            )
            raise ExternalServiceError(
                "本地邮件清理阶段发生异常，已回滚本地删除操作",
                code="local_cleanup_failed",
            ) from exc

        # 事务提交后仍在工作区存储锁内逐个删盘，并开启短事务更新预写 Outbox 任务状态与回执计数
        succeeded_keys: list[str] = []
        failed_errors: dict[str, str] = {}
        if storage is not None and safe_delete_keys:
            for key in safe_delete_keys:
                try:
                    storage.delete(key)
                    succeeded_keys.append(key)
                except Exception as exc:
                    err_name = type(exc).__name__[:255]
                    failed_errors[key] = err_name
                    logger.warning(
                        "Post-delete disk cleanup failed approval_id=%s err=%s",
                        approval_id,
                        err_name,
                    )

            try:
                with session_factory() as receipt_db:
                    rec_receipt = _get_approval_detail_raw(
                        receipt_db, workspace_id=workspace_id, approval_id=approval_id
                    )
                    receipt_now = _next_monotonic_utc(rec_receipt.updated_at)
                    rec_receipt.payload = {
                        **dict(rec_receipt.payload or {}),
                        "purged_files_count": len(succeeded_keys),
                        "pending_purge_files_count": len(failed_errors),
                    }
                    rec_receipt.updated_at = receipt_now

                    task_ids = list(created_task_ids.values())
                    tasks_by_id = {
                        row.id: row
                        for row in receipt_db.scalars(
                            select(StorageCleanupTask).where(
                                StorageCleanupTask.workspace_id == workspace_id,
                                StorageCleanupTask.id.in_(task_ids),
                            )
                        )
                    }
                    for key in succeeded_keys:
                        task_row = tasks_by_id.get(created_task_ids[key])
                        if task_row is not None:
                            task_row.status = "completed"
                            task_row.attempts = 1
                            task_row.last_error = None
                            task_row.updated_at = receipt_now
                    for key, err_name in failed_errors.items():
                        task_row = tasks_by_id.get(created_task_ids[key])
                        if task_row is not None:
                            task_row.status = "pending"
                            task_row.attempts = 1
                            task_row.last_error = err_name[:255]
                            task_row.updated_at = receipt_now

                    receipt_db.commit()
                    receipt_db.refresh(rec_receipt)
                    final_rec = rec_receipt
            except Exception as exc:
                logger.warning(
                    "Post-delete receipt update failed approval_id=%s err=%s",
                    approval_id,
                    type(exc).__name__,
                )

    logger.info(
        "Approval delete_mail executed approval_id=%s deleted=%d remote_trashed=%d purged_files=%d pending_purge_files=%d",
        approval_id,
        final_rec.payload.get("deleted_count", 0),
        remote_trashed_count,
        final_rec.payload.get("purged_files_count", 0),
        final_rec.payload.get("pending_purge_files_count", 0),
    )
    return final_rec


def retry_pending_storage_cleanups(
    session_factory: sessionmaker[Session],
    *,
    storage: StorageBackend,
    workspace_id: uuid.UUID | None = None,
    limit: int = 100,
) -> dict[str, int]:
    """按工作区加存储协调锁重试待清理磁盘对象；删盘前必须重新核对零引用以防误删新邮件共享文件。

    若对象已被新同步邮件的原始 MIME 或附件重新引用，则直接标记为 skipped_referenced 绝不删盘；
    删盘成功时同步回写对应审批单的 purged_files_count 与 pending_purge_files_count。
    """
    safe_limit = max(1, min(limit, 500))
    with session_factory() as db:
        stmt = select(StorageCleanupTask.id, StorageCleanupTask.workspace_id).where(
            StorageCleanupTask.status == "pending"
        )
        if workspace_id is not None:
            stmt = stmt.where(StorageCleanupTask.workspace_id == workspace_id)
        stmt = stmt.order_by(StorageCleanupTask.created_at.asc()).limit(safe_limit)
        rows = list(db.execute(stmt).all())

    if not rows:
        return {"completed": 0, "skipped_referenced": 0, "failed": 0}

    ws_task_ids: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for task_id, ws_id in rows:
        ws_task_ids[ws_id].append(task_id)

    completed = 0
    skipped_referenced = 0
    failed = 0

    for ws_id, task_ids in ws_task_ids.items():
        with get_workspace_storage_lock(ws_id):
            with session_factory() as db:
                pending_tasks = list(
                    db.scalars(
                        select(StorageCleanupTask)
                        .where(
                            StorageCleanupTask.workspace_id == ws_id,
                            StorageCleanupTask.id.in_(task_ids),
                            StorageCleanupTask.status == "pending",
                        )
                        .order_by(StorageCleanupTask.created_at.asc())
                    )
                )
                if not pending_tasks:
                    continue

                candidate_keys = list({t.storage_key for t in pending_tasks})
                used_raw = set(
                    db.scalars(
                        select(MailMessage.raw_mime_storage_key).where(
                            MailMessage.raw_mime_storage_key.in_(candidate_keys)
                        )
                    )
                )
                used_att = set(
                    db.scalars(
                        select(Attachment.storage_key).where(
                            Attachment.storage_key.in_(candidate_keys)
                        )
                    )
                )
                still_referenced = used_raw | used_att
                work_items = [
                    (t.id, t.approval_id, t.storage_key) for t in pending_tasks
                ]

            outcomes: list[tuple[uuid.UUID, uuid.UUID | None, str, str | None]] = []
            for task_id, approval_id, storage_key in work_items:
                if storage_key in still_referenced:
                    outcomes.append((task_id, approval_id, "skipped_referenced", None))
                    continue
                try:
                    storage.delete(storage_key)
                except Exception as exc:
                    err_name = type(exc).__name__[:255]
                    logger.warning(
                        "Retry storage cleanup failed task_id=%s workspace_id=%s err=%s",
                        task_id,
                        ws_id,
                        err_name,
                    )
                    outcomes.append((task_id, approval_id, "failed", err_name))
                else:
                    outcomes.append((task_id, approval_id, "completed", None))

            with session_factory() as db:
                approval_purged_delta: dict[uuid.UUID, int] = defaultdict(int)
                approval_resolved_delta: dict[uuid.UUID, int] = defaultdict(int)
                for task_id, approval_id, outcome, err_name in outcomes:
                    task_row = db.scalar(
                        select(StorageCleanupTask).where(
                            StorageCleanupTask.id == task_id,
                            StorageCleanupTask.workspace_id == ws_id,
                            StorageCleanupTask.status == "pending",
                        )
                    )
                    if task_row is None:
                        continue
                    task_row.attempts = int(task_row.attempts or 0) + 1
                    task_row.updated_at = _next_monotonic_utc(task_row.updated_at)
                    if outcome == "completed":
                        task_row.status = "completed"
                        task_row.last_error = None
                        completed += 1
                        if approval_id is not None:
                            approval_purged_delta[approval_id] += 1
                            approval_resolved_delta[approval_id] += 1
                    elif outcome == "skipped_referenced":
                        task_row.status = "skipped_referenced"
                        task_row.last_error = None
                        skipped_referenced += 1
                        if approval_id is not None:
                            approval_resolved_delta[approval_id] += 1
                    else:
                        task_row.status = "pending"
                        task_row.last_error = err_name
                        failed += 1

                for app_id, resolved_cnt in approval_resolved_delta.items():
                    app_rec = db.scalar(
                        select(Approval).where(
                            Approval.id == app_id,
                            Approval.workspace_id == ws_id,
                        )
                    )
                    if app_rec is None:
                        continue
                    cur_payload = dict(app_rec.payload or {})
                    prev_purged = int(cur_payload.get("purged_files_count") or 0)
                    prev_pending = int(
                        cur_payload.get("pending_purge_files_count") or 0
                    )
                    app_rec.payload = {
                        **cur_payload,
                        "purged_files_count": (
                            prev_purged + approval_purged_delta[app_id]
                        ),
                        "pending_purge_files_count": max(
                            0, prev_pending - resolved_cnt
                        ),
                    }
                    app_rec.updated_at = _next_monotonic_utc(app_rec.updated_at)

                db.commit()

    return {
        "completed": completed,
        "skipped_referenced": skipped_referenced,
        "failed": failed,
    }


def approve_and_execute(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    sender_builder: MailSenderBuilder,
    storage: StorageBackend | None = None,
    provider_builder: MailProviderBuilder | None = None,
    oauth_client: GoogleOAuthClient | None = None,
    gmail_api_builder: Callable[..., GmailApiProvider] | None = None,
) -> Approval:
    """人工确认并执行审批单：原子 CAS 抢占 -> 按 action_type 派发执行 -> 短事务写回终态。"""
    stalled_in_approved = False
    with session_factory() as db:
        now = utc_now()
        claim = db.execute(
            update(Approval)
            .where(
                Approval.id == approval_id,
                Approval.workspace_id == workspace_id,
                Approval.status == "pending",
            )
            .values(status="approved", updated_at=now)
        )
        if claim.rowcount == 0:
            db.rollback()
            existing = _get_approval_detail_raw(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            if existing.status == "executed":
                return existing
            if existing.status == "needs_reconciliation":
                raise ConflictError(
                    "该审批单执行中断，请先核实外部执行结果并人工结案，切勿直接重复执行",
                    code="approval_needs_reconciliation",
                )
            if existing.status == "approved":
                existing_updated = _normalize_utc(existing.updated_at)
                if (
                    existing_updated is not None
                    and existing_updated <= now - timedelta(seconds=300)
                ):
                    stalled_in_approved = True
                else:
                    raise ConflictError(
                        "该审批单正在执行中，请勿重复点击",
                        code="approval_in_progress",
                    )
            else:
                raise ConflictError(
                    f"当前审批单状态为 {existing.status}，不可执行",
                    code="invalid_approval_transition",
                )
        else:
            approval = _get_approval_detail_raw(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            cur_payload = dict(approval.payload or {})
            prev_exec = (
                dict(cur_payload["execution"])
                if isinstance(cur_payload.get("execution"), dict)
                else {}
            )
            prev_attempt = int(prev_exec.get("attempt") or 0)
            claim_now = _next_monotonic_utc(approval.updated_at)
            approval.payload = {
                **cur_payload,
                "execution": {
                    "attempt": prev_attempt + 1,
                    "stage": "claimed",
                    "started_at": claim_now.isoformat(),
                    "completed_remote_batches": [],
                },
            }
            approval.updated_at = claim_now
            action_type = approval.action_type
            payload_snapshot = dict(approval.payload)
            db.commit()

    if stalled_in_approved:
        recover_stalled_approvals(
            session_factory,
            stale_after_seconds=300,
            workspace_id=workspace_id,
        )
        with session_factory() as check_db:
            refreshed = _get_approval_detail_raw(
                check_db, workspace_id=workspace_id, approval_id=approval_id
            )
            if refreshed.status == "executed":
                return refreshed
            if refreshed.status == "needs_reconciliation":
                raise ConflictError(
                    "该审批单执行中断，请先核实外部执行结果并人工结案，切勿直接重复执行",
                    code="approval_needs_reconciliation",
                )
        raise ConflictError(
            "该审批单正在执行中，请勿重复点击",
            code="approval_in_progress",
        )

    if action_type == "send_mail":
        return _execute_send_mail_approval(
            session_factory,
            workspace_id=workspace_id,
            approval_id=approval_id,
            payload_snapshot=payload_snapshot,
            sender_builder=sender_builder,
            oauth_client=oauth_client,
        )
    if action_type == "delete_mail":
        return _execute_delete_mail_approval(
            session_factory,
            workspace_id=workspace_id,
            approval_id=approval_id,
            payload_snapshot=payload_snapshot,
            storage=storage,
            provider_builder=provider_builder,
            oauth_client=oauth_client,
            gmail_api_builder=gmail_api_builder,
        )

    _mark_approval_failed(
        session_factory,
        workspace_id=workspace_id,
        approval_id=approval_id,
        error_code="unsupported_approval_action",
    )
    raise AppError(
        f"当前版本暂未开放执行该审批类型: {action_type}",
        code="unsupported_approval_action",
        status_code=400,
    )
