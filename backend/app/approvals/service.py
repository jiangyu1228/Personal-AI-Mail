"""高危操作（发信）人工二次确认状态机与 QQ SMTP 执行闭环。

安全红线与架构约束：
1. 未经人工二次确认（approve），任何接口绝不接触 MailSender / SMTP；
2. 幂等键按 workspace_id 作用域哈希绑定并比对请求指纹，防止重放或同键篡改载荷；
3. approve 执行严格采用「短事务原子 CAS (pending -> approved) -> 无事务外部 SMTP 发送 -> 短事务落库终态」，
   从数据库层面杜绝并发双击发出重复邮件，且等待 SMTP 响应期间绝不持有数据库事务。
"""

import hashlib
import json
import logging
from typing import Any
import uuid

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.approvals.schemas import CreateSendMailApprovalRequest
from app.core.exceptions import (
    AppError,
    ConflictError,
    ExternalServiceError,
    NotFoundError,
)
from app.core.security import decrypt_secret
from app.models.ai_approval import Approval
from app.models.identity import AccountCredential, EmailAccount, utc_now
from app.models.mail import MailMessage
from app.providers.base import OutboundEmailMessage
from app.providers.factory import MailSenderBuilder
from app.providers.smtp_qq import build_mime_email

logger = logging.getLogger("app.approvals")


def _make_scoped_idempotency_key(workspace_id: uuid.UUID, raw_key: str) -> str:
    """将客户端幂等键按工作区隔离哈希，保证 <=128 字符且不跨工作区泄露键存在性。"""
    digest = hashlib.sha256(raw_key.strip().encode("utf-8")).hexdigest()
    return f"{workspace_id}:{digest}"


def _compute_payload_fingerprint(canonical: dict[str, Any]) -> str:
    serialized = json.dumps(canonical, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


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
    scoped_key = _make_scoped_idempotency_key(
        workspace_id, request.idempotency_key
    )

    existing = db.scalar(
        select(Approval).where(
            Approval.workspace_id == workspace_id,
            Approval.idempotency_key == scoped_key,
        )
    )
    if existing is not None:
        if existing.payload.get("request_fingerprint") != fingerprint:
            raise ConflictError(
                "幂等键已被不同发信内容的审批单占用，请重新生成审批请求",
                code="idempotency_payload_mismatch",
            )
        return existing, False

    payload_data: dict[str, Any] = {
        **canonical_spec,
        "account_email": account.email_address,
        "in_reply_to": in_reply_to,
        "references": references,
        "request_fingerprint": fingerprint,
    }
    approval = Approval(
        workspace_id=workspace_id,
        action_type="send_mail",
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
        if raced is not None and raced.payload.get("request_fingerprint") == fingerprint:
            return raced, False
        raise ConflictError(
            "幂等键冲突，请勿使用相同幂等键提交不同内容",
            code="idempotency_payload_mismatch",
        ) from exc

    db.refresh(approval)
    return approval, True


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


def approve_and_execute(
    session_factory: sessionmaker[Session],
    *,
    workspace_id: uuid.UUID,
    approval_id: uuid.UUID,
    sender_builder: MailSenderBuilder,
) -> Approval:
    """人工确认并执行审批单：原子 CAS 抢占 -> 释放事务调 SMTP -> 短事务写回终态。"""
    # 短事务 1：原子抢占 pending -> approved，防止并发重复点击发出两封邮件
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
            if existing.status == "approved":
                raise ConflictError(
                    "该审批单正在执行发信中，请勿重复点击",
                    code="approval_in_progress",
                )
            raise ConflictError(
                f"当前审批单状态为 {existing.status}，不可执行发信",
                code="invalid_approval_transition",
            )

        approval = get_approval_detail(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        if approval.action_type != "send_mail":
            approval.status = "failed"
            approval.updated_at = utc_now()
            db.commit()
            raise AppError(
                f"当前版本暂未开放执行该审批类型: {approval.action_type}",
                code="unsupported_approval_action",
                status_code=400,
            )

        payload_snapshot = dict(approval.payload or {})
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
            approval.status = "failed"
            approval.payload = {
                **payload_snapshot,
                "error_code": "account_disconnected",
            }
            approval.updated_at = utc_now()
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
            approval.status = "failed"
            approval.payload = {
                **payload_snapshot,
                "error_code": "credential_decrypt_failed",
            }
            approval.updated_at = utc_now()
            db.commit()
            raise AppError(
                "邮箱授权凭据解密失败，请重新绑定 QQ 邮箱授权码",
                code="credential_decrypt_failed",
                status_code=400,
            ) from exc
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

    # 阶段 2：外部 SMTP 网络发送（严格不持有任何数据库会话与事务）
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
        with session_factory() as db:
            rec = get_approval_detail(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            rec.status = "failed"
            rec.payload = {**dict(rec.payload or {}), "error_code": exc.code}
            rec.updated_at = utc_now()
            db.commit()
        raise
    except Exception as exc:
        logger.warning(
            "Approval send_mail unexpected error approval_id=%s account_id=%s",
            approval_id,
            raw_acc_id,
        )
        with session_factory() as db:
            rec = get_approval_detail(
                db, workspace_id=workspace_id, approval_id=approval_id
            )
            rec.status = "failed"
            rec.payload = {
                **dict(rec.payload or {}),
                "error_code": "smtp_unexpected_error",
            }
            rec.updated_at = utc_now()
            db.commit()
        raise ExternalServiceError(
            "发送邮件时发生未知外部异常", code="smtp_unexpected_error"
        ) from exc

    # 短事务 2：记录发送成功状态与生成的 Message-ID
    with session_factory() as db:
        rec = get_approval_detail(
            db, workspace_id=workspace_id, approval_id=approval_id
        )
        rec.status = "executed"
        rec.executed_at = utc_now()
        rec.updated_at = rec.executed_at
        rec.payload = {
            **dict(rec.payload or {}),
            "sent_message_id": receipt.internet_message_id,
            "error_code": None,
        }
        db.commit()
        db.refresh(rec)
        logger.info(
            "Approval send_mail executed approval_id=%s account_id=%s",
            approval_id,
            raw_acc_id,
        )
        return rec
