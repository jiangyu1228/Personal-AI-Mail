from collections.abc import Generator
from datetime import UTC, datetime, timedelta
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.cli import init_owner
from app.core.database import Base, get_db
from app.core.security import hash_password
from app.main import app
from app.models.ai_approval import AIAnalysis
from app.models.identity import (
    EmailAccount,
    User,
    Workspace,
    WorkspaceMember,
    utc_now,
)
from app.models.mail import Attachment, MailFolder, MailMessage


@pytest.fixture
def mail_m4_env() -> Generator[
    tuple[TestClient, sessionmaker[Session], uuid.UUID, uuid.UUID, list[uuid.UUID]],
    None,
    None,
]:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_get_db() -> Generator[Session, None, None]:
        db = SF()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    base_time = datetime(2026, 11, 20, 8, 0, 0, tzinfo=UTC)
    with SF() as db:
        init_owner(db, "owner@example.com", "StrongPass123!")
        ws = db.scalar(select(Workspace))
        assert ws is not None
        acc = EmailAccount(
            workspace_id=ws.id,
            provider="imap_qq",
            email_address="owner@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=True,
        )
        db.add(acc)
        db.flush()
        folder = MailFolder(
            workspace_id=ws.id,
            account_id=acc.id,
            remote_id="INBOX",
            name="INBOX",
            is_sync_enabled=True,
        )
        db.add(folder)
        db.flush()

        m1 = MailMessage(
            workspace_id=ws.id,
            account_id=acc.id,
            folder_id=folder.id,
            remote_key="INBOX:100:1",
            subject="季度项目周报 100%_确认",
            sender="Alice Zhang <alice@corp.com>",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="本周推进 A 模块研发并完成预算核对。",
            raw_mime_storage_key="ws/raw/1.eml.zst",
            received_at=base_time,
            is_read=False,
            is_starred=False,
            content_hash="1" * 64,
        )
        m2 = MailMessage(
            workspace_id=ws.id,
            account_id=acc.id,
            folder_id=folder.id,
            remote_key="INBOX:100:2",
            subject="云服务账单通知",
            sender="Billing <billing@cloud.io>",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="请查收本月 PDF 电子发票与明细。",
            raw_mime_storage_key="ws/raw/2.eml.zst",
            received_at=base_time + timedelta(days=2),
            is_read=True,
            is_starred=True,
            content_hash="2" * 64,
        )
        m3 = MailMessage(
            workspace_id=ws.id,
            account_id=acc.id,
            folder_id=folder.id,
            remote_key="INBOX:100:3",
            subject="安全登录提醒",
            sender="Security <noreply@bank.com>",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="您的账号在新设备登录，验证码 654321。",
            raw_mime_storage_key="ws/raw/3.eml.zst",
            received_at=base_time + timedelta(days=4),
            is_read=False,
            is_starred=False,
            content_hash="3" * 64,
        )
        db.add_all([m1, m2, m3])
        db.flush()

        db.add(
            Attachment(
                workspace_id=ws.id,
                message_id=m2.id,
                filename="invoice_2026_11.pdf",
                content_type="application/pdf",
                size_bytes=1234,
                checksum_sha256="a" * 64,
                storage_key="ws/attachments/aaa.zst",
                is_inline=False,
            )
        )
        db.add_all(
            [
                AIAnalysis(
                    workspace_id=ws.id,
                    message_id=m1.id,
                    category="工作",
                    summary="需要确认Q4研发里程碑与交付排期",
                    action_items=[],
                    model_name="mock-llm",
                    status="completed",
                ),
                AIAnalysis(
                    workspace_id=ws.id,
                    message_id=m2.id,
                    category="账单",
                    summary="11月云服务器费用账单已出",
                    action_items=[],
                    model_name="mock-llm",
                    status="completed",
                ),
                AIAnalysis(
                    workspace_id=ws.id,
                    message_id=m3.id,
                    category=None,
                    summary=None,
                    action_items=[],
                    model_name=None,
                    status="blocked_by_rule",
                ),
            ]
        )
        db.commit()
        ws_id = ws.id
        acc_id = acc.id
        msg_ids = [m1.id, m2.id, m3.id]

    with TestClient(app) as client:
        yield client, SF, ws_id, acc_id, msg_ids

    app.dependency_overrides.clear()


def _login_headers(client: TestClient, email: str, password: str) -> dict[str, str]:
    resp = client.post(
        "/auth/token", data={"username": email, "password": password}
    )
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_multi_keyword_and_scope_search_with_special_chars(
    mail_m4_env: tuple[
        TestClient, sessionmaker[Session], uuid.UUID, uuid.UUID, list[uuid.UUID]
    ],
) -> None:
    client, _sf, _ws_id, _acc_id, msg_ids = mail_m4_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 多词 AND（跨 subject 与 body_text）+ 特殊字符 % _ 转义
    r1 = client.get(
        "/mail/messages",
        params={"q": "100%_确认 预算核对"},
        headers=headers,
    )
    assert r1.status_code == 200
    assert [x["id"] for x in r1.json()["items"]] == [str(msg_ids[0])]

    # 单独搜 % 不得当作通配符匹配 m2/m3
    r_pct = client.get("/mail/messages", params={"q": "100%_"}, headers=headers)
    assert r_pct.status_code == 200
    assert [x["id"] for x in r_pct.json()["items"]] == [str(msg_ids[0])]

    # search_scope=ai 命中 AI 摘要关键词（正文和主题里均无“里程碑”）
    r_ai = client.get(
        "/mail/messages",
        params={"q": "里程碑", "search_scope": "ai"},
        headers=headers,
    )
    assert r_ai.status_code == 200
    assert [x["id"] for x in r_ai.json()["items"]] == [str(msg_ids[0])]

    # search_scope=subject 不应命中仅在正文/摘要出现的词
    r_subj = client.get(
        "/mail/messages",
        params={"q": "里程碑", "search_scope": "subject"},
        headers=headers,
    )
    assert r_subj.status_code == 200
    assert r_subj.json()["total"] == 0

    # 超过 5 个词时仅取前 5 词（第 6 词为不存在词，截断后仍可命中 m1）
    r_cap = client.get(
        "/mail/messages",
        params={"q": "季度 项目 周报 研发 预算 不存在的第六词"},
        headers=headers,
    )
    assert r_cap.status_code == 200
    assert [x["id"] for x in r_cap.json()["items"]] == [str(msg_ids[0])]


def test_advanced_filters_sender_attachment_date_range_and_sort(
    mail_m4_env: tuple[
        TestClient, sessionmaker[Session], uuid.UUID, uuid.UUID, list[uuid.UUID]
    ],
) -> None:
    client, _sf, _ws_id, _acc_id, msg_ids = mail_m4_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 有附件过滤
    r_att = client.get(
        "/mail/messages", params={"has_attachment": "true"}, headers=headers
    )
    assert r_att.status_code == 200
    assert [x["id"] for x in r_att.json()["items"]] == [str(msg_ids[1])]

    r_no_att = client.get(
        "/mail/messages", params={"has_attachment": "false"}, headers=headers
    )
    assert r_no_att.status_code == 200
    assert {x["id"] for x in r_no_att.json()["items"]} == {
        str(msg_ids[0]),
        str(msg_ids[2]),
    }

    # 发件人专项过滤
    r_sender = client.get(
        "/mail/messages", params={"sender": "billing@cloud.io"}, headers=headers
    )
    assert r_sender.status_code == 200
    assert [x["id"] for x in r_sender.json()["items"]] == [str(msg_ids[1])]

    # 时间范围 + 正序排序
    r_range = client.get(
        "/mail/messages",
        params={
            "date_from": "2026-11-20T00:00:00Z",
            "date_to": "2026-11-23T00:00:00Z",
            "sort_by": "received_at_asc",
        },
        headers=headers,
    )
    assert r_range.status_code == 200
    assert [x["id"] for x in r_range.json()["items"]] == [
        str(msg_ids[0]),
        str(msg_ids[1]),
    ]


def test_batch_actions_trash_restore_and_stats(
    mail_m4_env: tuple[
        TestClient, sessionmaker[Session], uuid.UUID, uuid.UUID, list[uuid.UUID]
    ],
) -> None:
    client, sf, _ws_id, acc_id, msg_ids = mail_m4_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 初始统计
    s0 = client.get("/mail/stats", headers=headers)
    assert s0.status_code == 200
    data0 = s0.json()
    assert data0["total"] == 3
    assert data0["unread"] == 2
    assert data0["starred"] == 1
    assert data0["trash"] == 0
    assert data0["blocked_count"] == 1
    assert data0["by_ai_category"]["工作"] == 1
    assert data0["by_ai_category"]["账单"] == 1
    assert len(data0["by_account"]) == 1
    assert data0["by_account"][0]["account_id"] == str(acc_id)
    assert data0["by_account"][0]["unread"] == 2

    # 批量标已读与星标
    b_read = client.post(
        "/mail/messages/batch",
        json={"message_ids": [str(msg_ids[0]), str(msg_ids[2])], "action": "mark_read"},
        headers=headers,
    )
    assert b_read.status_code == 200
    assert b_read.json()["affected_count"] == 2

    b_star = client.post(
        "/mail/messages/batch",
        json={"message_ids": [str(msg_ids[0])], "action": "star"},
        headers=headers,
    )
    assert b_star.status_code == 200
    assert b_star.json()["affected_count"] == 1

    # 批量移入回收站
    b_trash = client.post(
        "/mail/messages/batch",
        json={"message_ids": [str(msg_ids[0])], "action": "move_to_trash"},
        headers=headers,
    )
    assert b_trash.status_code == 200
    assert b_trash.json()["affected_count"] == 1

    with sf() as db:
        first_deleted_at = db.get(MailMessage, msg_ids[0]).deleted_at  # type: ignore[union-attr]
        assert first_deleted_at is not None

    # 重复移入回收站应幂等（不覆盖首次 deleted_at，affected_count=0）
    b_trash_again = client.post(
        "/mail/messages/batch",
        json={"message_ids": [str(msg_ids[0])], "action": "move_to_trash"},
        headers=headers,
    )
    assert b_trash_again.status_code == 200
    assert b_trash_again.json()["affected_count"] == 0
    with sf() as db:
        assert db.get(MailMessage, msg_ids[0]).deleted_at == first_deleted_at  # type: ignore[union-attr]

    # 默认列表隐藏已软删除邮件，only_deleted=true 仅显示回收站邮件
    r_active = client.get("/mail/messages", headers=headers)
    assert r_active.json()["total"] == 2
    r_trash = client.get(
        "/mail/messages", params={"only_deleted": "true"}, headers=headers
    )
    assert [x["id"] for x in r_trash.json()["items"]] == [str(msg_ids[0])]
    assert r_trash.json()["items"][0]["deleted_at"] is not None

    # 统计同步反映回收站数量（回收站邮件不再计入正常 total/starred）
    s1 = client.get("/mail/stats", headers=headers).json()
    assert s1["total"] == 2
    assert s1["unread"] == 0
    assert s1["starred"] == 1
    assert s1["trash"] == 1

    # 恢复邮件
    b_restore = client.post(
        "/mail/messages/batch",
        json={"message_ids": [str(msg_ids[0])], "action": "restore_from_trash"},
        headers=headers,
    )
    assert b_restore.status_code == 200
    assert b_restore.json()["affected_count"] == 1
    assert client.get("/mail/messages", headers=headers).json()["total"] == 3


def test_batch_and_stats_strict_workspace_isolation(
    mail_m4_env: tuple[
        TestClient, sessionmaker[Session], uuid.UUID, uuid.UUID, list[uuid.UUID]
    ],
) -> None:
    client, sf, _ws_id, _acc_id, msg_ids = mail_m4_env

    # 创建第二个独立工作区与用户
    with sf() as db:
        u2 = User(
            email="other@example.com",
            hashed_password=hash_password("OtherPass123!"),
            full_name="Other",
            is_active=True,
        )
        ws2 = Workspace(name="Other WS", slug="other-ws")
        db.add_all([u2, ws2])
        db.flush()
        db.add(WorkspaceMember(workspace_id=ws2.id, user_id=u2.id, role="owner"))
        db.commit()

    headers_b = _login_headers(client, "other@example.com", "OtherPass123!")

    # Workspace B 尝试批量软删 Workspace A 的邮件
    resp = client.post(
        "/mail/messages/batch",
        json={"message_ids": [str(msg_ids[0]), str(msg_ids[1])], "action": "move_to_trash"},
        headers=headers_b,
    )
    assert resp.status_code == 200
    assert resp.json()["affected_count"] == 0

    # Workspace B 统计必须全为 0
    stats_b = client.get("/mail/stats", headers=headers_b).json()
    assert stats_b["total"] == 0
    assert stats_b["trash"] == 0

    # Workspace A 邮件毫发无损
    with sf() as db:
        m0 = db.get(MailMessage, msg_ids[0])
        assert m0 is not None and m0.deleted_at is None


def test_ai_analyze_pending_skips_soft_deleted_messages(
    mail_m4_env: tuple[
        TestClient, sessionmaker[Session], uuid.UUID, uuid.UUID, list[uuid.UUID]
    ],
) -> None:
    from app.ai.service import list_pending_message_ids

    client, sf, ws_id, acc_id, _msg_ids = mail_m4_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")

    # 新增两封尚未做 AI 分析的邮件：一封保留在收件箱，一封移入回收站
    now = utc_now()
    with sf() as db:
        active_pending = MailMessage(
            workspace_id=ws_id,
            account_id=acc_id,
            remote_key="INBOX:100:901",
            subject="正常待分析邮件",
            sender="new@example.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="hello active",
            raw_mime_storage_key="ws/raw/901.eml.zst",
            received_at=now,
            content_hash="9" * 64,
        )
        trashed_pending = MailMessage(
            workspace_id=ws_id,
            account_id=acc_id,
            remote_key="INBOX:100:902",
            subject="回收站待分析邮件",
            sender="trash@example.com",
            to_recipients=["owner@qq.com"],
            cc_recipients=[],
            body_text="hello trash",
            raw_mime_storage_key="ws/raw/902.eml.zst",
            received_at=now,
            content_hash="8" * 64,
        )
        db.add_all([active_pending, trashed_pending])
        db.commit()
        active_id = active_pending.id
        trashed_id = trashed_pending.id

    client.post(
        "/mail/messages/batch",
        json={"message_ids": [str(trashed_id)], "action": "move_to_trash"},
        headers=headers,
    )

    with sf() as db:
        pending_ids = list_pending_message_ids(
            db, workspace_id=ws_id, include_failed=True, limit=50
        )
    assert active_id in pending_ids
    assert trashed_id not in pending_ids


def test_list_mail_messages_page_attachment_counts_accurate_across_pages(
    mail_m4_env: tuple[
        TestClient, sessionmaker[Session], uuid.UUID, uuid.UUID, list[uuid.UUID]
    ],
) -> None:
    """验证分页列表的附件计数采用按页聚合查询，在多页、空页及跨工作区隔离下准确无误。"""
    from app.mail.service import list_mail_messages

    _client, sf, ws_id, acc_id, existing_msg_ids = mail_m4_env
    base_time = datetime(2026, 11, 25, 10, 0, 0, tzinfo=UTC)

    with sf() as db:
        # 构造额外 3 封邮件（含 0 / 2 / 3 个附件），连同 fixture 的 3 封共 6 封
        # 倒序排列后：m_extra_3(3附件) -> m_extra_2(0附件) -> m_extra_1(2附件) -> m3(0) -> m2(1) -> m1(0)
        extra_msgs: list[MailMessage] = []
        att_plan = [2, 0, 3]
        for idx, att_cnt in enumerate(att_plan, start=1):
            msg = MailMessage(
                workspace_id=ws_id,
                account_id=acc_id,
                remote_key=f"INBOX:100:extra_{idx}",
                subject=f"分页附件测试邮件 #{idx}",
                sender=f"sender{idx}@corp.com",
                to_recipients=["owner@qq.com"],
                cc_recipients=[],
                body_text=f"正文 #{idx}",
                raw_mime_storage_key=f"ws/raw/extra_{idx}.eml.zst",
                received_at=base_time + timedelta(hours=idx),
                content_hash=f"{idx}" * 64,
            )
            db.add(msg)
            db.flush()
            extra_msgs.append(msg)
            for a_idx in range(att_cnt):
                db.add(
                    Attachment(
                        workspace_id=ws_id,
                        message_id=msg.id,
                        filename=f"doc_{idx}_{a_idx}.pdf",
                        content_type="application/pdf",
                        size_bytes=512 + a_idx,
                        checksum_sha256="b" * 64,
                        storage_key=f"ws/attachments/extra_{idx}_{a_idx}.zst",
                        is_inline=False,
                    )
                )

        # 构造另一个工作区（Workspace B）的邮件与附件，验证严格按 workspace_id 隔离
        ws_other = Workspace(name="Other Att WS", slug="other-att-ws")
        db.add(ws_other)
        db.flush()
        acc_other = EmailAccount(
            workspace_id=ws_other.id,
            provider="imap_qq",
            email_address="other@qq.com",
            auth_type="app_password",
            connection_status="connected",
            ai_enabled=True,
        )
        db.add(acc_other)
        db.flush()
        other_msg = MailMessage(
            workspace_id=ws_other.id,
            account_id=acc_other.id,
            remote_key="INBOX:200:1",
            subject="其他工作区带附件邮件",
            sender="other@corp.com",
            to_recipients=["other@qq.com"],
            cc_recipients=[],
            body_text="other ws body",
            raw_mime_storage_key="ws_other/raw/1.eml.zst",
            received_at=base_time + timedelta(hours=10),
            content_hash="f" * 64,
        )
        db.add(other_msg)
        db.flush()
        for a_idx in range(4):
            db.add(
                Attachment(
                    workspace_id=ws_other.id,
                    message_id=other_msg.id,
                    filename=f"other_{a_idx}.pdf",
                    content_type="application/pdf",
                    size_bytes=256,
                    checksum_sha256="c" * 64,
                    storage_key=f"ws_other/attachments/o_{a_idx}.zst",
                    is_inline=False,
                )
            )
        # 额外插入一条跨工作区 workspace_id 指向 ws_other、但 message_id 指向 ws_id 邮件的异常附件行，
        # 用于防御性验证附件聚合查询显式带 Attachment.workspace_id == workspace_id 过滤。
        db.add(
            Attachment(
                workspace_id=ws_other.id,
                message_id=extra_msgs[1].id,
                filename="cross_ws_leak.pdf",
                content_type="application/pdf",
                size_bytes=128,
                checksum_sha256="d" * 64,
                storage_key="ws_other/attachments/leak.zst",
                is_inline=False,
            )
        )
        db.commit()

        expected_order_and_counts = [
            (extra_msgs[2].id, 3),
            (extra_msgs[1].id, 0),
            (extra_msgs[0].id, 2),
            (existing_msg_ids[2], 0),
            (existing_msg_ids[1], 1),
            (existing_msg_ids[0], 0),
        ]
        ws_other_id = ws_other.id
        other_msg_id = other_msg.id

    with sf() as db:
        engine = db.get_bind()
        executed_sql: list[str] = []

        def _capture_sql(
            _conn, _cursor, statement: str, _parameters, _context, _executemany
        ) -> None:
            executed_sql.append(statement)

        event.listen(engine, "before_cursor_execute", _capture_sql)
        try:
            # 第 1 页（page_size=2）
            executed_sql.clear()
            page1 = list_mail_messages(db, workspace_id=ws_id, page=1, page_size=2)
            assert page1.total == 6
            assert [(it.id, it.attachment_count) for it in page1.items] == (
                expected_order_and_counts[0:2]
            )
            # 主分页查询不得包含对 attachments 的全工作区 GROUP BY 子查询
            main_mail_sqls = [
                s for s in executed_sql if "FROM mail_messages" in s and "LIMIT" in s
            ]
            assert len(main_mail_sqls) == 1
            assert "FROM attachments" not in main_mail_sqls[0]
            assert "GROUP BY" not in main_mail_sqls[0]
            # 应有且仅有一次按当前页 message_id IN (...) 限定的附件分组查询
            att_agg_sqls = [
                s
                for s in executed_sql
                if "FROM attachments" in s and "GROUP BY" in s
            ]
            assert len(att_agg_sqls) == 1
            assert "attachments.message_id IN" in att_agg_sqls[0]
            assert "attachments.workspace_id =" in att_agg_sqls[0]

            # 第 2 页与第 3 页
            page2 = list_mail_messages(db, workspace_id=ws_id, page=2, page_size=2)
            assert [(it.id, it.attachment_count) for it in page2.items] == (
                expected_order_and_counts[2:4]
            )

            page3 = list_mail_messages(db, workspace_id=ws_id, page=3, page_size=2)
            assert [(it.id, it.attachment_count) for it in page3.items] == (
                expected_order_and_counts[4:6]
            )

            # 空页（page=4）：items 为空且完全不发起附件聚合查询
            executed_sql.clear()
            page_empty = list_mail_messages(
                db, workspace_id=ws_id, page=4, page_size=2
            )
            assert page_empty.total == 6
            assert page_empty.items == []
            assert not any("FROM attachments" in s for s in executed_sql)

            # Workspace B 只看到自身 1 封邮件与 4 个附件，不混入 Workspace A 数据
            page_other = list_mail_messages(
                db, workspace_id=ws_other_id, page=1, page_size=10
            )
            assert page_other.total == 1
            assert [(it.id, it.attachment_count) for it in page_other.items] == [
                (other_msg_id, 4)
            ]
        finally:
            event.remove(engine, "before_cursor_execute", _capture_sql)


def test_search_excerpt_shows_original_hit_in_scope_and_preserves_snippet(mail_m4_env) -> None:
    client, session_factory, _workspace_id, _account_id, message_ids = mail_m4_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")
    prefix = "旧预览内容" * 60
    with session_factory() as db:
        message = db.get(MailMessage, message_ids[0])
        message.body_text = prefix + "\n结尾的 FaLcOn [100%_报价] 请核对。"
        db.commit()

    for scope, query, source, original in [
        ("all", "季度 falcon", "body", "FaLcOn"),
        ("body", "[100%_报价]", "body", "[100%_报价]"),
        ("subject", "100%_", "subject", "100%_确认"),
        ("sender", "alice", "sender", "Alice Zhang <alice@corp.com>"),
        ("ai", "里程碑", "ai", "研发里程碑"),
        ("all", "里程碑", "ai", "研发里程碑"),
    ]:
        response = client.get(
            "/mail/messages", params={"q": query, "search_scope": scope}, headers=headers
        )
        assert response.status_code == 200
        [item] = response.json()["items"]
        assert item["id"] == str(message_ids[0])
        assert item["snippet"] == prefix[:140] + "…"
        excerpt = item["match_excerpt"]
        assert excerpt["source"] == source
        assert original in excerpt["text"]
        assert len(excerpt["text"]) <= 142
        assert "\n" not in excerpt["text"]

    for params in [{"sender": "alice"}, {"q": "  "}, {"q": "季度", "include_match_excerpt": "false"}]:
        response = client.get("/mail/messages", params=params, headers=headers)
        assert response.status_code == 200
        assert response.json()["items"]
        assert all(item["match_excerpt"] is None for item in response.json()["items"])


def test_search_excerpt_preserves_pagination_order_and_query_count(mail_m4_env) -> None:
    """同一关键词开启或关闭摘录时，非空页只执行原有的三条查询。"""
    from app.mail.service import list_mail_messages

    _client, session_factory, workspace_id, _account_id, message_ids = mail_m4_env
    with session_factory() as db:
        engine = db.get_bind()
        statements = []

        def record_sql(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record_sql)
        try:
            for page, size, expected_order in [(1, 1, message_ids[:1]), (1, 3, message_ids),
                                               (2, 2, message_ids[2:]), (4, 1, [])]:
                results = []
                for enabled in (False, True):
                    statements.clear()
                    result = list_mail_messages(
                        db, workspace_id=workspace_id, query="@", page=page, page_size=size,
                        sort_by="received_at_asc", include_match_excerpt=enabled,
                    )
                    assert len(statements) == (3 if expected_order else 2)
                    assert result.total == 3
                    assert [item.id for item in result.items] == expected_order
                    for item in result.items:
                        if enabled:
                            assert item.match_excerpt.source == "sender"
                            assert item.match_excerpt.text == item.sender
                        else:
                            assert item.match_excerpt is None
                    results.append([item.model_dump(exclude={"match_excerpt"}) for item in result.items])
                assert results[0] == results[1]
        finally:
            event.remove(engine, "before_cursor_execute", record_sql)


def test_search_excerpt_respects_trash_and_workspace_for_ai_only_hits(mail_m4_env) -> None:
    """同一关键词只可解释当前工作区、当前回收站范围内的 AI 摘要。"""
    from app.mail.service import list_mail_messages

    _client, session_factory, workspace_id, _account_id, message_ids = mail_m4_env
    with session_factory() as db:
        other = Workspace(name="Other search", slug="other-search")
        db.add(other)
        db.flush()
        db.get(MailMessage, message_ids[0]).deleted_at = utc_now()
        foreign_analysis = db.scalar(select(AIAnalysis).where(AIAnalysis.message_id == message_ids[1]))
        foreign_analysis.workspace_id = other.id
        foreign_analysis.summary = "工作区外的里程碑"
        db.commit()

        assert list_mail_messages(db, workspace_id=workspace_id, query="里程碑").total == 0
        assert list_mail_messages(db, workspace_id=other.id, query="里程碑", include_deleted=True).total == 0
        trash = list_mail_messages(db, workspace_id=workspace_id, query="里程碑", only_deleted=True)
        assert trash.total == 1
        [item] = trash.items
        assert item.id == message_ids[0]
        assert item.match_excerpt.source == "ai"
        assert item.match_excerpt.text == "需要确认Q4研发里程碑与交付排期"


def test_semantic_search_finds_same_invitation_preserving_literal_and_other_constraints(mail_m4_env) -> None:
    """同义和口语能找回旧邮件，同时保留专名、编号、通配字符与关键词模式。"""
    client, sessions, _workspace_id, _account_id, ids = mail_m4_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")
    with sessions.begin() as db:
        db.get(MailMessage, ids[0]).subject = "海棠项目经理 100%_交流会邀请"

    for query in ("邀约", "有人问我愿不愿意参加", "海棠项目的邀约", "100%_ 邀约"):
        response = client.get("/mail/messages", params={"search_mode": "semantic", "q": query}, headers=headers)
        assert response.status_code == 200
        assert response.json()["total"] == 1
        [item] = response.json()["items"]
        assert item["id"] == str(ids[0])
        assert item["match_excerpt"]["source"] == "subject"
        assert item["match_excerpt"]["matched_term"] in item["match_excerpt"]["text"]
        if query == "有人问我愿不愿意参加":
            assert item["match_excerpt"]["matched_term"] == "邀请"

    for params in ({"q": "邀约"}, {"q": "邀约", "search_mode": "keyword"},
                   {"q": "未有的项目 邀约", "search_mode": "semantic"},
                   {"q": "查理 邀约", "search_mode": "semantic"},
                   {"q": "100Z_ 邀约", "search_mode": "semantic"},
                   {"q": "邀约", "search_mode": "semantic", "has_attachment": "true"}):
        response = client.get("/mail/messages", params=params, headers=headers)
        assert response.status_code == 200 and response.json()["total"] == 0

    assert client.get("/mail/messages", params={"search_mode": "bogus"}, headers=headers).status_code == 422


def test_semantic_relevance_date_sort_and_pages(mail_m4_env) -> None:
    """原词在主题的旧邮件排在较新的正文同义命中前，显式日期排序继续有效。"""
    client, sessions, _workspace_id, _account_id, ids = mail_m4_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")
    with sessions.begin() as db:
        db.get(MailMessage, ids[0]).subject = "讨论会邀约"
        db.get(MailMessage, ids[1]).body_text = "邀请您到场。"
    params = {"q": "邀约", "search_mode": "semantic", "page_size": 1}
    for extra, expected in (({}, ids[0]), ({"sort_by": "relevance", "page": 2}, ids[1]),
                            ({"sort_by": "received_at_desc"}, ids[1]), ({"sort_by": "received_at_asc"}, ids[0])):
        response = client.get("/mail/messages", params=params | extra, headers=headers)
        assert response.status_code == 200 and response.json()["total"] == 2
        assert [item["id"] for item in response.json()["items"]] == [str(expected)]


def test_semantic_search_applies_scope_and_workspace_before_counting(mail_m4_env) -> None:
    """扩展词不能带回其他工作区的摘要、回收站或所选字段以外的文本。"""
    client, sessions, _workspace_id, _account_id, ids = mail_m4_env
    headers = _login_headers(client, "owner@example.com", "StrongPass123!")
    with sessions.begin() as db:
        other = Workspace(name="Semantic isolation", slug="semantic-isolation")
        db.add(other)
        db.flush()
        other_id = other.id
        db.get(MailMessage, ids[0]).deleted_at = utc_now()
        for message_id in ids[:2]:
            analysis = db.scalar(select(AIAnalysis).where(AIAnalysis.message_id == message_id))
            analysis.summary = "这是一封邀请"
            if message_id == ids[1]:
                analysis.workspace_id = other_id
    params = {"search_mode": "semantic", "q": "邀约", "search_scope": "ai"}
    assert client.get("/mail/messages", params=params | {"only_deleted": True}, headers=headers | {
        "X-Workspace-Id": str(other_id)}).status_code == 403
    assert client.get("/mail/messages", params=params).status_code == 401
    assert client.get("/mail/messages", params=params, headers=headers).json()["total"] == 0
    trash = client.get("/mail/messages", params=params | {"only_deleted": True}, headers=headers)
    assert trash.json()["total"] == 1
    [item] = trash.json()["items"]
    assert item["id"] == str(ids[0]) and item["match_excerpt"]["source"] == "ai"
    wrong_scope = client.get("/mail/messages", params=params | {"include_deleted": True, "search_scope": "body"}, headers=headers)
    assert wrong_scope.json()["total"] == 0
