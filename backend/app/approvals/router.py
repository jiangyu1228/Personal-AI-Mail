from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session, sessionmaker

from app.approvals.dependencies import (
    get_approvals_provider_builder,
    get_approvals_session_factory,
    get_mail_sender_builder,
)
from app.approvals.schemas import (
    ApprovalOut,
    CreateDeleteMailApprovalRequest,
    CreateSendMailApprovalRequest,
    ReconcileApprovalRequest,
)
from app.approvals.service import (
    approve_and_execute,
    create_delete_mail_approval,
    create_send_mail_approval,
    get_approval_detail,
    list_approvals,
    reconcile_approval,
    reject_approval,
)
from app.auth.dependencies import get_current_workspace
from app.core.database import get_db
from app.models.identity import Workspace
from app.providers.factory import MailProviderBuilder, MailSenderBuilder
from app.storage.base import StorageBackend
from app.storage.dependencies import get_storage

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


@router.post(
    "/delete-mail",
    response_model=ApprovalOut,
    status_code=status.HTTP_201_CREATED,
)
def create_delete_mail_approval_endpoint(
    body: CreateDeleteMailApprovalRequest,
    response: Response,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalOut:
    """创建待人工确认的永久删信审批单（pending），绝不直接执行删库或删盘。"""
    approval, is_created = create_delete_mail_approval(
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
    """查询当前工作区的发信/删信操作审批审计记录。"""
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
    provider_builder: Annotated[
        MailProviderBuilder, Depends(get_approvals_provider_builder)
    ],
    storage: Annotated[StorageBackend, Depends(get_storage)],
) -> ApprovalOut:
    """人工二次确认并执行高危审批（发信或永久删信）。"""
    workspace_id = workspace.id
    if db.in_transaction():
        db.commit()
    db.expunge_all()

    executed = approve_and_execute(
        session_factory,
        workspace_id=workspace_id,
        approval_id=approval_id,
        sender_builder=sender_builder,
        provider_builder=provider_builder,
        storage=storage,
    )
    return ApprovalOut.model_validate(executed)


@router.post("/{approval_id}/reject", response_model=ApprovalOut)
def reject_approval_endpoint(
    approval_id: uuid.UUID,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalOut:
    """人工取消或驳回待确认的高危操作审批单。"""
    rejected = reject_approval(
        db, workspace_id=workspace.id, approval_id=approval_id
    )
    return ApprovalOut.model_validate(rejected)


@router.post("/{approval_id}/reconcile", response_model=ApprovalOut)
def reconcile_approval_endpoint(
    approval_id: uuid.UUID,
    body: ReconcileApprovalRequest,
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    db: Annotated[Session, Depends(get_db)],
) -> ApprovalOut:
    """人工核实外部执行结果后结案处于 needs_reconciliation 状态的审批单。"""
    reconciled = reconcile_approval(
        db,
        workspace_id=workspace.id,
        approval_id=approval_id,
        request=body,
    )
    return ApprovalOut.model_validate(reconciled)
