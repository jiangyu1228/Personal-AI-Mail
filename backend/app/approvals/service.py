"""高危操作（发信与永久删信）人工二次确认状态机与安全执行闭环。

安全红线与架构约束：
1. 未经人工二次确认（approve），任何接口绝不接触 MailSender / 远端删信或执行物理删库/删盘；
2. 幂等键按 workspace_id 作用域哈希绑定并比对请求指纹，防止重放或同键篡改载荷；
3. approve 执行严格采用「短事务原子 CAS (pending -> approved) -> 无事务外部 I/O -> 短事务落库终态」，
   从数据库层面杜绝并发双击重复执行，且等待外部网络响应期间绝不持有数据库事务；
4. 永久删信写入 mail_deletion_tombstones 墓碑防同步复活，并仅在零引用时安全删除磁盘文件。
"""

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
from app.core.security import decrypt_secret
from app.models.ai_approval import AIAnalysis, Approval
from app.models.identity import AccountCredential, EmailAccount, utc_now
from app.models.mail import (
    Attachment,
    MailDeletionTombstone,
    MailFolder,
    MailMessage,
)
from app.providers.base import OutboundEmailMessage
from app.providers.factory import MailProviderBuilder, MailSenderBuilder
from app.providers.smtp_qq import build_mime_email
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


def list_approvals(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    status_filter: str | None = None,
    limit: int = 50,
) -> list[Approval]:
    """查询工作区内的审批记录列表（按创建时间倒序）。"""
    safe_limit = max(1, min(limit, 100))
    stmt = select(Approval).where(Approval.workspace_id == workspace_id)
    if status_filter and status_filter.strip():
        stmt = stmt.where(Approval.status == status_filter.strip())
    stmt = stmt.order_by(Approval.created_at.desc()).limit(safe_limit)
    return list(db.scalars(stmt))


def get_approval_detail(
    db: Session, *, workspace_id: uuid.UUID, approval_id: uuid.UUID
) -> Approval:
    """获取单条审批记录详情（严格校验 workspace_id）。"""
    approval = db.scalar(
        select(Approval).where(
            Approval.id == approval_id,
            Approval.workspace_id == workspace_id,
        )
    )
    if approval is None:
        raise NotFoundError("审批单不存在")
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
        return get_approval_detail(
            db, workspace_id=workspace_id, approval_id=approval_id
        )

    db.rollback()
    existing = get_approval_detail(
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


def _mark_approval_failed(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    error_code: str,
) -> None:
    """开启短事务将审批单更新为 failed，保留已有阶段与已完成批次信息并记录错误码。"""
    with session_factory() as db:
        rec = get_approval_detail(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        rec.status = "failed"
        rec.payload = _merge_execution_stage(
            rec.payload,
            stage="failed",
            extra_payload={"error_code": error_code},
        )
        rec.updated_at = utc_now()
        db.commit()


def recover_stalled_approvals(
    session_factory: sessionmaker[Session],
    *,
    stale_after_seconds: int = 300,
    workspace_id: uuid.UUID | None = None,
) -> int:
    """将进程重启遗留或执行超时的 approved 审批单原子转为 needs_reconciliation。

    安全红线：严禁回退为 pending，严禁自动重发 SMTP 邮件或自动重试 IMAP 远端移入垃圾箱；
    完整保留 payload['execution'] 阶段与已完成远端批次明细，交由人工核实后结案。
    """
    recovered_count = 0
    with session_factory() as db:
        now = utc_now()
        stmt = select(Approval).where(Approval.status == "approved")
        if workspace_id is not None:
            stmt = stmt.where(Approval.workspace_id == workspace_id)
        candidates = list(db.scalars(stmt))

        for row in candidates:
            if stale_after_seconds > 0:
                updated_utc = _normalize_utc(row.updated_at)
                cutoff = now - timedelta(seconds=stale_after_seconds)
                if updated_utc is not None and updated_utc > cutoff:
                    continue

            next_payload = {
                **dict(row.payload or {}),
                "error_code": "interrupted_during_execution",
            }
            res = db.execute(
                update(Approval)
                .where(
                    Approval.id == row.id,
                    Approval.status == "approved",
                )
                .values(
                    status="needs_reconciliation",
                    payload=next_payload,
                    updated_at=now,
                )
            )
            if res.rowcount == 1:
                recovered_count += 1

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
    existing = get_approval_detail(
        db, workspace_id=workspace_id, approval_id=approval_id
    )
    if existing.status != "needs_reconciliation":
        raise ConflictError(
            f"当前审批单状态为 {existing.status}，仅待人工核对记录允许执行人工结案",
            code="invalid_approval_transition",
        )

    now = utc_now()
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
        latest = get_approval_detail(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        raise ConflictError(
            f"当前审批单状态已变更为 {latest.status}，无法执行人工结案",
            code="invalid_approval_transition",
        )

    db.commit()
    db.expire_all()
    return get_approval_detail(
        db, workspace_id=workspace_id, approval_id=approval_id
    )


def _execute_send_mail_approval(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    payload_snapshot: dict[str, Any],
    sender_builder: MailSenderBuilder,
) -> Approval:
    """执行已抢占的 send_mail 审批单（短事务读取凭据并记 remote_io_started -> 无事务 SMTP -> 短事务终态）。"""
    with session_factory() as db:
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
            rec = get_approval_detail(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            rec.status = "failed"
            rec.payload = _merge_execution_stage(
                rec.payload,
                stage="failed",
                extra_payload={"error_code": "account_disconnected"},
            )
            rec.updated_at = utc_now()
            db.commit()
            raise AppError(
                "发件邮箱账号未连接或授权凭据缺失，无法发送邮件",
                code="account_disconnected",
                status_code=400,
            )

        provider_type = account.provider
        sender_email = account.email_address
        try:
            auth_code = decrypt_secret(cred.ciphertext)
        except ValueError as exc:
            rec = get_approval_detail(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            rec.status = "failed"
            rec.payload = _merge_execution_stage(
                rec.payload,
                stage="failed",
                extra_payload={"error_code": "credential_decrypt_failed"},
            )
            rec.updated_at = utc_now()
            db.commit()
            raise AppError(
                "邮箱授权凭据解密失败，请重新绑定 QQ 邮箱授权码",
                code="credential_decrypt_failed",
                status_code=400,
            ) from exc

        rec = get_approval_detail(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        rec.payload = _merge_execution_stage(rec.payload, stage="remote_io_started")
        rec.updated_at = utc_now()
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
        sender = sender_builder(provider_type, sender_email, auth_code)
        with sender:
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
        )
        raise
    except Exception as exc:
        logger.warning(
            "Approval send_mail unexpected error approval_id=%s account_id=%s",
            approval_id,
            raw_acc_id,
        )
        _mark_approval_failed(
            session_factory,
            workspace_id=workspace_id,
            approval_id=approval_id,
            error_code="smtp_unexpected_error",
        )
        raise ExternalServiceError(
            "发送邮件时发生未知外部异常", code="smtp_unexpected_error"
        ) from exc

    with session_factory() as db:
        rec = get_approval_detail(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        rec.status = "executed"
        rec.executed_at = utc_now()
        rec.updated_at = rec.executed_at
        rec.payload = _merge_execution_stage(
            rec.payload,
            stage="completed",
            extra_payload={
                "sent_message_id": receipt.internet_message_id,
                "error_code": None,
            },
        )
        db.commit()
        db.refresh(rec)
        logger.info(
            "Approval send_mail executed approval_id=%s account_id=%s",
            approval_id,
            raw_acc_id,
        )
        return rec


def _execute_delete_mail_approval(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    payload_snapshot: dict[str, Any],
    storage: StorageBackend | None,
    provider_builder: MailProviderBuilder | None,
) -> Approval:
    """执行已抢占的 delete_mail 审批单：可选远端移入垃圾箱 -> 墓碑+删库 -> 零引用删盘。"""
    target_ids = [
        uuid.UUID(str(mid)) for mid in (payload_snapshot.get("message_ids") or [])
    ]
    sync_remote_trash = bool(payload_snapshot.get("sync_remote_trash", False))

    # 阶段 1（仅在 sync_remote_trash=True 时）：短事务准备远端凭据与按账号/文件夹/UIDVALIDITY 分组的 UID
    remote_plan: list[
        tuple[uuid.UUID, str, str, str, dict[tuple[str, int], list[int]]]
    ] = []
    if sync_remote_trash:
        if provider_builder is None:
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
            for msg in existing_msgs:
                parsed_rk = _parse_remote_key(msg.remote_key)
                if parsed_rk is not None:
                    folder_remote_id, expected_validity, uid = parsed_rk
                    grouped_uids[msg.account_id][(folder_remote_id, expected_validity)].append(
                        uid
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
                    rec = get_approval_detail(
                        db, workspace_id=workspace_id, approval_id=approval_id
                    )
                    rec.status = "failed"
                    rec.payload = _merge_execution_stage(
                        rec.payload,
                        stage="failed",
                        extra_payload={"error_code": "account_disconnected"},
                    )
                    rec.updated_at = utc_now()
                    db.commit()
                    raise AppError(
                        "邮箱账号未连接或授权凭据缺失，无法同步移入远端垃圾箱",
                        code="account_disconnected",
                        status_code=400,
                    )
                try:
                    auth_code = decrypt_secret(cred.ciphertext)
                except ValueError as exc:
                    rec = get_approval_detail(
                        db, workspace_id=workspace_id, approval_id=approval_id
                    )
                    rec.status = "failed"
                    rec.payload = _merge_execution_stage(
                        rec.payload,
                        stage="failed",
                        extra_payload={"error_code": "credential_decrypt_failed"},
                    )
                    rec.updated_at = utc_now()
                    db.commit()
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

            rec = get_approval_detail(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            rec.payload = _merge_execution_stage(rec.payload, stage="remote_io_started")
            rec.updated_at = utc_now()
            db.commit()

    # 阶段 2（无长事务）：校验远端 UIDVALIDITY 并按文件夹分批移入垃圾箱；每批成功后立即短事务记录进度
    remote_trashed_count = 0
    completed_remote_batches: list[dict[str, Any]] = []
    if sync_remote_trash and remote_plan and provider_builder is not None:
        try:
            for _acc_id, prov_type, acc_email, secret, folder_map in remote_plan:
                provider = provider_builder(prov_type, acc_email, secret)
                with provider:
                    folder_status_cache: dict[str, int] = {}
                    for (folder_remote_id, expected_validity), uids in folder_map.items():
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
                            rec_prog = get_approval_detail(
                                progress_db,
                                workspace_id=workspace_id,
                                approval_id=approval_id,
                            )
                            rec_prog.payload = _merge_execution_stage(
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
                            rec_prog.updated_at = utc_now()
                            progress_db.commit()
        except AppError as exc:
            logger.warning(
                "Approval delete_mail remote trash failed approval_id=%s code=%s",
                approval_id,
                exc.code,
            )
            _mark_approval_failed(
                session_factory,
                workspace_id=workspace_id,
                approval_id=approval_id,
                error_code=exc.code,
            )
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
            )
            raise ExternalServiceError(
                "同步移入远端垃圾箱时发生未知外部异常",
                code="remote_trash_unexpected_error",
            ) from exc

    # 阶段 3 & 4（按工作区加存储协调锁）：原子写墓碑 -> 删库 -> 筛选零引用磁盘键 -> 提交 -> 删盘
    safe_delete_keys: list[str] = []
    with get_workspace_storage_lock(workspace_id):
        with session_factory() as db:
            now = utc_now()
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
                    safe_delete_keys.extend(sorted(candidate_raw_keys - still_used_raw))

                if candidate_att_keys:
                    still_used_att = set(
                        db.scalars(
                            select(Attachment.storage_key).where(
                                Attachment.storage_key.in_(list(candidate_att_keys))
                            )
                        )
                    )
                    safe_delete_keys.extend(sorted(candidate_att_keys - still_used_att))

            rec = get_approval_detail(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            rec.status = "executed"
            rec.executed_at = now
            rec.updated_at = now
            rec.payload = _merge_execution_stage(
                rec.payload,
                stage="completed",
                extra_payload={
                    "deleted_count": deleted_count,
                    "remote_trashed_count": remote_trashed_count,
                    "purged_files_count": (
                        len(safe_delete_keys) if storage is not None else 0
                    ),
                    "error_code": None,
                },
            )
            db.commit()
            db.refresh(rec)

        # 事务提交后仍在工作区存储锁内快速清理零引用本地磁盘文件，防止与并发同步发生竞态
        if storage is not None and safe_delete_keys:
            for key in safe_delete_keys:
                try:
                    storage.delete(key)
                except Exception as exc:
                    logger.warning(
                        "Post-delete disk cleanup failed approval_id=%s err=%s",
                        approval_id,
                        type(exc).__name__,
                    )

    logger.info(
        "Approval delete_mail executed approval_id=%s deleted=%d remote_trashed=%d purged_files=%d",
        approval_id,
        rec.payload.get("deleted_count", 0),
        remote_trashed_count,
        len(safe_delete_keys),
    )
    return rec


def approve_and_execute(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    sender_builder: MailSenderBuilder,
    storage: StorageBackend | None = None,
    provider_builder: MailProviderBuilder | None = None,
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
            existing = get_approval_detail(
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
            approval = get_approval_detail(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            cur_payload = dict(approval.payload or {})
            prev_exec = (
                dict(cur_payload["execution"])
                if isinstance(cur_payload.get("execution"), dict)
                else {}
            )
            prev_attempt = int(prev_exec.get("attempt") or 0)
            approval.payload = {
                **cur_payload,
                "execution": {
                    "attempt": prev_attempt + 1,
                    "stage": "claimed",
                    "started_at": now.isoformat(),
                    "completed_remote_batches": [],
                },
            }
            approval.updated_at = now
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
            refreshed = get_approval_detail(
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
        )
    if action_type == "delete_mail":
        return _execute_delete_mail_approval(
            session_factory,
            workspace_id=workspace_id,
            approval_id=approval_id,
            payload_snapshot=payload_snapshot,
            storage=storage,
            provider_builder=provider_builder,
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
