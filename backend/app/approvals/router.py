from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session, sessionmaker

from app.approvals.dependencies import (
    get_approvals_session_factory,
    get_mail_sender_builder,
)
from app.approvals.schemas import ApprovalOut, CreateSendMailApprovalRequest
from app.approvals.service import (
    approve_and_execute,
    create_send_mail_approval,
    get_approval_detail,
    list_approvals,
    reject_approval,
)
from app.auth.dependencies import get_current_workspace
from app.core.database import get_db
from app.models.identity import Workspace
from app.providers.factory import MailSenderBuilder

router = APIRouter(prefix="/approvals", tags=["approvals"])


@router.post(
    "/send-mail",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
def create_send_mail_approval_endpoint(
    body: CreateSendMailApprovalRequest,
    response: Response,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalOut:
    """创建待人工确认的发信审批单（pending），绝不直接触发 SMTP 发送。"""
    approval, is_created = create_send_mail_approval(
        db, workspace_id=workspace.id, request=body
    )
    if not is_created:
        response.status_code = status.HTTP_200_OK
    return ApprovalOut.model_validate(approval)


@router.get("", response_model=list[ApprovalOut])
def list_approvals_endpoint(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    status_filter: str | None = Query(default=None, alias="status", max_length=32),
    limit: int = Query(default=50, ge=1, le=100),
) -> list[ApprovalOut]:
    """查询当前工作区的发信/操作审批审计记录。"""
    items = list_approvals(
        db,
        workspace_id=workspace.id,
        status_filter=status_filter,
        limit=limit,
    )
    return [ApprovalOut.model_validate(item) for item in items]


@router.get("/{approval_id}", response_model=ApprovalOut)
def get_approval_endpoint(
    approval_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalOut:
    """获取单条审批记录详情。"""
    approval = get_approval_detail(
        db, workspace_id=workspace.id, approval_id=approval_id
    )
    return ApprovalOut.model_validate(approval)


@router.post("/{approval_id}/approve", response_model=ApprovalOut)
def approve_approval_endpoint(
    approval_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[
        sessionmaker[Session], Depends(get_approvals_session_factory)
    ],
    sender_builder: Annotated[MailSenderBuilder, Depends(get_mail_sender_builder)],
) -> ApprovalOut:
    """人工二次确认并执行发信（短事务原子抢占 + QQ SMTP SSL 发送）。"""
    workspace_id = workspace.id
    if db.in_transaction():
        db.commit()
    db.expunge_all()

    executed = approve_and_execute(
        session_factory,
        workspace_id=workspace_id,
        approval_id=approval_id,
        sender_builder=sender_builder,
    )
    return ApprovalOut.model_validate(executed)


@router.post("/{approval_id}/reject", response_model=ApprovalOut)
def reject_approval_endpoint(
    approval_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalOut:
    """人工取消或驳回待确认的发信审批单。"""
    rejected = reject_approval(
        db, workspace_id=workspace.id, approval_id=approval_id
    )
    return ApprovalOut.model_validate(rejected)
