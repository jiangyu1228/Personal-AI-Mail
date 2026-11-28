import asyncio
from collections.abc import Generator
import json
from pathlib import Path
from threading import Event, current_thread
from time import time
import uuid

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.database import Base, get_db, get_session_factory
from app.core.security import create_access_token
from app.main import app
from app.models.identity import EmailAccount, User, Workspace, WorkspaceMember, utc_now
from app.models.sync import SyncRun
from app.sync import scheduler as scheduler_module
from app.sync.service import fail_unfinished_sync_run


@pytest.fixture
def stream_auth(tmp_path: Path):
    """使用可检查连接占用的独立连接池和真实工作区鉴权。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'events.db'}", pool_size=1, max_overflow=0)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    with factory.begin() as db:
        user = User(email="events@example.com", hashed_password="test")
        own = Workspace(name="事件测试", slug="events")
        other = Workspace(name="非成员工作区", slug="other")
        db.add_all([user, own, other])
        db.flush()
        db.add(WorkspaceMember(workspace_id=own.id, user_id=user.id))
        own_id, other_id = own.id, other.id
        token = create_access_token(str(user.id))

    def get_test_db() -> Generator[Session, None, None]:
        """为请求提供会话，结束时归还连接。"""
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = get_test_db
    app.dependency_overrides[get_session_factory] = lambda: factory
    try:
        yield engine, own_id, other_id, token
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_session_factory, None)
        engine.dispose()


def test_stream_requires_bearer_and_workspace_membership(stream_auth) -> None:
    """URL 中的令牌无法通过鉴权，有效令牌也无法订阅他人的工作区。"""
    _, _, other_id, token = stream_auth
    with TestClient(app) as client:
        assert client.get("/events/stream", params={"access_token": token}).status_code == 401
        forbidden = client.get(
            "/events/stream",
            headers={"Authorization": f"Bearer {token}", "X-Workspace-Id": str(other_id)},
        )
        assert forbidden.status_code == 403
        assert forbidden.json()["error"]["code"] == "workspace_access_denied"


@pytest.mark.parametrize("termination", ["disconnect", "expiry", "revoke", "password_changed"])
def test_stream_releases_connection_before_first_frame_and_cleans_up(
    stream_auth, monkeypatch, termination
):
    """实际 ASGI 流仅接收授权工作区事件，心跳和断开时都没有连接占用。"""
    from app.core.events import workspace_event_bus
    from app.events import router as events_module

    engine, own_id, other_id, token = stream_auth
    assert events_module.HEARTBEAT_SECONDS == 25
    monkeypatch.setattr(events_module, "HEARTBEAT_SECONDS", 0.05)
    clock = [time()]
    monkeypatch.setattr(events_module, "time", lambda: clock[0], raising=False)

    async def read_live_stream() -> None:
        incoming: asyncio.Queue = asyncio.Queue()
        outgoing: asyncio.Queue = asyncio.Queue()
        incoming.put_nowait({"type": "http.request", "body": b"", "more_body": False})
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/events/stream",
            "query_string": b"",
            "headers": [
                (b"authorization", f"Bearer {token}".encode()),
                (b"x-workspace-id", str(own_id).encode()),
            ],
        }
        stream = asyncio.create_task(app(scope, incoming.get, outgoing.put))
        try:
            start = await asyncio.wait_for(outgoing.get(), 3)
            assert start["status"] == 200
            headers = dict(start["headers"])
            assert headers[b"content-type"].startswith(b"text/event-stream")
            assert headers[b"x-accel-buffering"] == b"no"
            assert headers[b"cache-control"] == b"no-cache"
            ready = await asyncio.wait_for(outgoing.get(), 3)
            assert ready["body"].startswith(b":")
            assert engine.pool.checkedout() == 0

            first_heartbeat = await asyncio.wait_for(outgoing.get(), 3)
            assert first_heartbeat["body"] == b": ping\n\n"

            payload = {"account_id": str(uuid.uuid4()), "run_id": str(uuid.uuid4()), "saved_count": 2}
            await asyncio.to_thread(
                workspace_event_bus.publish, other_id, "mail.synced", {**payload, "saved_count": 99}
            )
            await asyncio.to_thread(workspace_event_bus.publish, own_id, "mail.synced", payload)
            async with asyncio.timeout(3):
                while (frame := (await outgoing.get())["body"]).startswith(b":"):
                    pass
            event, data, _ = frame.decode().split("\n", 2)
            assert event == "event: mail.synced"
            assert {key: value for key, value in json.loads(data[6:]).items() if key != "timestamp"} == payload
            assert engine.pool.checkedout() == 0
            if termination != "disconnect":
                if termination == "expiry":
                    clock[0] += 86_400
                elif termination == "password_changed":
                    from sqlalchemy import update

                    with sessionmaker(engine).begin() as db:
                        db.execute(update(User).values(token_version=User.token_version + 1))
                else:
                    with sessionmaker(engine).begin() as db:
                        db.execute(delete(WorkspaceMember).where(WorkspaceMember.workspace_id == own_id))
                await asyncio.to_thread(workspace_event_bus.publish, own_id, "mail.synced", payload)
                await asyncio.wait_for(asyncio.shield(stream), 1)
                assert engine.pool.checkedout() == 0
                assert all(
                    not outgoing.get_nowait().get("body", b"").startswith(b"event: ")
                    for _ in range(outgoing.qsize())
                )
        finally:
            incoming.put_nowait({"type": "http.disconnect"})
            await asyncio.wait_for(stream, 3)
        assert own_id not in workspace_event_bus._subscribers

    asyncio.run(read_live_stream())


def test_slow_subscribers_drop_oldest_and_are_unregistered() -> None:
    """慢连接只保留有界队列中的最近事件，退出后移除空工作区。"""
    from app.core.events import WorkspaceEventBus

    async def publish_burst() -> None:
        bus = WorkspaceEventBus(queue_size=2)
        own, other = uuid.uuid4(), uuid.uuid4()
        with bus.subscribe(own) as queue, bus.subscribe(other) as other_queue:
            for number in (1, 2, 3):
                await asyncio.to_thread(bus.publish, own, "mail.synced", {"saved_count": number})
            assert [queue.get_nowait().data["saved_count"] for _ in range(2)] == [2, 3]
            assert other_queue.empty()
        assert not bus._subscribers

    asyncio.run(publish_burst())


def test_stream_keeps_heartbeat_cadence_during_events(monkeypatch) -> None:
    """即使事件到来频率高于心跳间隔，流也按间隔发送心跳。"""
    from app.core.events import workspace_event_bus
    from app.events import router as events_module

    monkeypatch.setattr(events_module, "HEARTBEAT_SECONDS", 0.04)

    async def read_busy_stream() -> None:
        workspace_id = uuid.uuid4()
        frames = events_module._event_frames(workspace_id, int(time()) + 60, lambda: True)
        try:
            assert await anext(frames) == ": connected\n\n"
            for _ in range(12):
                workspace_event_bus.publish(workspace_id, "mail.synced", {"saved_count": 1})
                if await asyncio.wait_for(anext(frames), 1) == ": ping\n\n":
                    return
                await asyncio.sleep(0.01)
            pytest.fail("持续收到事件时仍应发送心跳")
        finally:
            await frames.aclose()

    asyncio.run(read_busy_stream())


def test_scheduler_default_interval_and_seconds_override(monkeypatch) -> None:
    """秒级配置优先，低于 30 秒的值在配置验证时拒绝。"""
    assert Settings(_env_file=None).sync_interval_minutes == 1
    assert Settings(_env_file=None).sync_scheduler_enabled is False
    with pytest.raises(ValidationError, match="sync_interval_seconds"):
        Settings(sync_interval_seconds=29, _env_file=None)

    manager = scheduler_module.SyncSchedulerManager()
    scheduler_settings = Settings(
        sync_scheduler_enabled=True, sync_interval_minutes=2, sync_interval_seconds=30, _env_file=None
    )
    monkeypatch.setattr(scheduler_module, "get_settings", lambda: scheduler_settings)
    monkeypatch.setattr(manager, "recover_interrupted_runs", lambda: None)
    try:
        manager.start()
        job = manager._scheduler.get_jobs()[0]
        assert job.trigger.interval.total_seconds() == 30
        assert job.max_instances == 1
        assert job.coalesce is True
    finally:
        manager.shutdown()


def test_scheduler_dispatches_accounts_independently_and_records_worker_failure(tmp_path, monkeypatch) -> None:
    """慢账号无需等到结束，专用线程池就能执行其他账号并记录异常。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'scheduled-sync.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory.begin() as db:
        workspace = Workspace(name="轮询测试", slug="scheduled-sync")
        db.add(workspace)
        db.flush()
        accounts = [
            EmailAccount(
                workspace_id=workspace.id, email_address=f"{name}@example.com",
                connection_status="connected",
            )
            for name in ("slow", "fast", "broken")
        ]
        db.add_all(accounts)
        db.flush()
        slow_id, fast_id, broken_id = [account.id for account in accounts]

    started_slow = Event()
    finished_fast = Event()
    recorded_failure = Event()
    release_slow = Event()
    manager = scheduler_module.SyncSchedulerManager()

    def execute_mock_sync(*, run_id, session_factory, **_options) -> None:
        """模拟慢 IMAP 请求与一个未被同步服务捕获的后台异常。"""
        assert current_thread().name.startswith("mail-sync")
        with session_factory() as db:
            account_id = db.get(SyncRun, run_id).account_id
        if account_id == slow_id:
            started_slow.set()
            assert release_slow.wait(timeout=5)
        if account_id == broken_id:
            raise RuntimeError("模拟同步工作线程异常")
        with session_factory.begin() as db:
            run = db.get(SyncRun, run_id)
            run.status = "completed"
            run.finished_at = utc_now()
        if account_id == fast_id:
            finished_fast.set()

    def record_failure(session_factory, run_id) -> None:
        """等待持久化完成后通知测试。"""
        fail_unfinished_sync_run(session_factory, run_id)
        recorded_failure.set()

    monkeypatch.setattr(scheduler_module, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(scheduler_module, "get_session_factory", lambda: factory)
    monkeypatch.setattr(scheduler_module, "get_storage", lambda: None)
    monkeypatch.setattr(scheduler_module, "build_default_llm_client", lambda: None)
    monkeypatch.setattr(scheduler_module, "execute_sync_run", execute_mock_sync)
    monkeypatch.setattr(scheduler_module, "fail_unfinished_sync_run", record_failure)
    manager.start()
    try:
        manager.poll_connected_accounts()
        assert started_slow.wait(timeout=3)
        assert finished_fast.wait(timeout=3)
        assert recorded_failure.wait(timeout=3)
        with factory() as db:
            runs = {run.account_id: run for run in db.scalars(select(SyncRun))}
            assert runs[slow_id].status == "pending"
            assert runs[fast_id].status == "completed"
            assert runs[broken_id].status == "failed"
            assert runs[broken_id].error_code == "sync_worker_failed"
    finally:
        release_slow.set()
        workers = manager._workers
        manager.shutdown()
        if workers is not None:
            workers.shutdown(wait=True)
        engine.dispose()


def test_scheduler_dispatch_failure_marks_sync_run_failed(tmp_path, monkeypatch) -> None:
    """定时轮询创建 SyncRun 后若线程池提交失败，应立即回写 failed 避免任务悬挂。"""
    engine = create_engine(f"sqlite:///{tmp_path / 'dispatch-fail.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    with factory.begin() as db:
        workspace = Workspace(name="派发失败测试", slug="dispatch-fail")
        db.add(workspace)
        db.flush()
        db.add(
            EmailAccount(
                workspace_id=workspace.id,
                email_address="fail@qq.com",
                connection_status="connected",
            )
        )

    manager = scheduler_module.SyncSchedulerManager()
    monkeypatch.setattr(scheduler_module, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(scheduler_module, "get_session_factory", lambda: factory)
    monkeypatch.setattr(scheduler_module, "get_storage", lambda: None)
    monkeypatch.setattr(scheduler_module, "build_default_llm_client", lambda: None)
    # 故意不调用 manager.start()，使 submit_sync 抛出 RuntimeError
    try:
        manager.poll_connected_accounts()
        with factory() as db:
            runs = list(db.scalars(select(SyncRun)))
            assert len(runs) == 1
            assert runs[0].status == "failed"
            assert runs[0].error_code == "sync_worker_failed"
    finally:
        engine.dispose()
