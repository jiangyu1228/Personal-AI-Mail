import asyncio
from collections.abc import AsyncGenerator, Callable
from functools import partial
import json
from time import time
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from jwt import InvalidTokenError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.types import Send

from app.auth.dependencies import get_current_user, get_current_workspace, oauth2_scheme
from app.core.database import get_db, get_session_factory
from app.core.events import workspace_event_bus
from app.core.exceptions import AuthenticationError
from app.core.security import decode_token, extract_token_version
from app.models.identity import User, Workspace, WorkspaceMember

HEARTBEAT_SECONDS = 25

router = APIRouter(prefix="/events", tags=["events"])


def _can_receive_workspace_events(
    session_factory: sessionmaker[Session],
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    token_version: int,
) -> bool:
    """转发业务事件前短暂复核成员权限与令牌版本，遇数据库异常或改密后均停止转发。"""
    try:
        with session_factory() as db:
            return db.scalar(
                select(User.id)
                .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
                .where(
                    User.id == user_id,
                    User.is_active.is_(True),
                    User.token_version == token_version,
                    WorkspaceMember.workspace_id == workspace_id,
                )
            ) is not None
    except SQLAlchemyError:
        return False


async def _event_frames(
    workspace_id: uuid.UUID, expires_at: int, can_receive: Callable[[], bool]
) -> AsyncGenerator[str, None]:
    """保持 25 秒心跳，失去权限或令牌到期时停止交付业务事件。"""
    loop = asyncio.get_running_loop()
    next_heartbeat = loop.time() + HEARTBEAT_SECONDS
    with workspace_event_bus.subscribe(workspace_id) as queue:
        yield ": connected\n\n"
        while (remaining := expires_at - time()) > 0:
            until_heartbeat = next_heartbeat - loop.time()
            if until_heartbeat <= 0:
                next_heartbeat = loop.time() + HEARTBEAT_SECONDS
                yield ": ping\n\n"
                continue
            try:
                event = await asyncio.wait_for(
                    queue.get(), timeout=min(remaining, until_heartbeat)
                )
            except TimeoutError:
                continue
            queue.task_done()
            if time() >= expires_at or not await run_in_threadpool(can_receive):
                break
            if time() >= expires_at:
                break
            yield f"event: {event.kind}\ndata: {json.dumps(event.data, ensure_ascii=False)}\n\n"


class _EventStreamResponse(StreamingResponse):
    """在取消或发送失败时立即关闭生成器，释放订阅队列。"""

    def __init__(self, frames: AsyncGenerator[str, None]) -> None:
        super().__init__(
            frames,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self._frames = frames

    async def stream_response(self, send: Send) -> None:
        """确保发送中断时也执行生成器的订阅清理。"""
        try:
            await super().stream_response(send)
        finally:
            await self._frames.aclose()


@router.get("/stream", response_class=StreamingResponse)
def stream_workspace_events(
    workspace: Annotated[Workspace, Depends(get_current_workspace)],
    user: Annotated[User, Depends(get_current_user)],
    db: Annotated[Session, Depends(get_db)],
    session_factory: Annotated[sessionmaker[Session], Depends(get_session_factory)],
    token: Annotated[str, Depends(oauth2_scheme)],
) -> StreamingResponse:
    """在首帧前归还鉴权连接，事件发送与等待期间均不持有会话。"""
    workspace_id = workspace.id
    user_id = user.id
    user_token_version = user.token_version
    db.close()
    try:
        payload = decode_token(token, expected_type="access")
        expires_at = payload.get("exp")
        token_ver = extract_token_version(payload)
    except InvalidTokenError as exc:
        raise AuthenticationError("无效或已过期的访问令牌", code="unauthorized") from exc
    if (
        isinstance(expires_at, bool)
        or not isinstance(expires_at, int)
        or token_ver is None
        or token_ver != user_token_version
    ):
        raise AuthenticationError("无效或已失效的访问令牌", code="unauthorized")
    can_receive = partial(
        _can_receive_workspace_events, session_factory, user_id, workspace_id, token_ver
    )
    return _EventStreamResponse(_event_frames(workspace_id, expires_at, can_receive))
