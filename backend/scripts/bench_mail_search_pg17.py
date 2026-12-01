"""PostgreSQL 17 邮件列表与检索基准压测脚本（仅限隔离测试库使用）。

用法示例：
    python backend/scripts/bench_mail_search_pg17.py \
        --database-url postgresql+psycopg://bench:benchpass@127.0.0.1:55433/benchdb \
        --count 20000 \
        --seed 42

安全约束：
- 必须通过 --database-url 显式指定目标 PostgreSQL 数据库，绝不读取 Settings.database_url 或 .env；
- 仅在独立的临时合成工作区内写入数据，默认压测结束后级联清理该工作区（可用 --keep-data 保留）。
"""

from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
import random
import statistics
import sys
import time
from typing import Any
import uuid

# 允许从仓库根目录或 backend/ 目录直接运行本脚本
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from sqlalchemy import create_engine, delete, event, insert, text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.mail.service import list_mail_messages
from app.models.ai_approval import AIAnalysis
from app.models.identity import EmailAccount, Workspace
from app.models.mail import Attachment, MailFolder, MailMessage

_SENDERS = [
    "Finance Team <finance@acme.cn>",
    "Cloud Billing <billing@cloud.io>",
    "HR Operations <hr@corp.com>",
    "Ops Alert <ops@service.net>",
    "Alice Zhang <alice@partner.org>",
    "Vendor Support <support@vendor.com>",
    "Bank Notice <notice@bank.cn>",
    "GitHub Notifications <dev@github.com>",
]

_SUBJECT_TEMPLATES = [
    "Q{q} 项目进度同步与里程碑确认 #{idx}",
    "Weekly Engineering Sync & Release Notes #{idx}",
    "系统巡检报告与容量评估 #{idx}",
    "合作伙伴对账明细确认 #{idx}",
    "Customer Feedback Digest #{idx}",
    "员工培训安排与考勤提醒 #{idx}",
    "服务器账单与续费通知 #{idx}",
    "Contract Review & Legal Sign-off #{idx}",
]

_BODY_FRAGMENTS = [
    "请于本周五前核对附件中的详细条目并回复确认意见。",
    "Please review the attached quarterly metrics and confirm next steps.",
    "本次更新覆盖数据库索引优化、异步任务监控与审批流日志完善。",
    "所有变更均已在预发环境完成回归测试，暂未发现阻塞性缺陷。",
    "Action required: verify billing cycle summary before the end of the month.",
    "如对费用明细有疑问，请直接联系财务对接同事处理。",
]

_AI_CATEGORIES = ["工作", "账单", "财务", "通知", "个人", "推广"]


@dataclass
class BenchScenario:
    """单个压测场景定义。"""

    key: str
    title: str
    kwargs: dict[str, Any]


def _validate_database_url(raw_url: str) -> str:
    """校验传入的数据库连接串必须为显式 PostgreSQL URL。"""
    if not raw_url or not raw_url.strip():
        raise ValueError("--database-url 不能为空")
    parsed = make_url(raw_url.strip())
    if parsed.get_backend_name() != "postgresql":
        raise ValueError(
            f"仅支持 PostgreSQL 数据库进行压测，当前方言为: {parsed.get_backend_name()}"
        )
    return raw_url.strip()


def _seed_synthetic_workspace(
    session_factory: sessionmaker[Session],
    *,
    count: int,
    seed: int,
) -> tuple[uuid.UUID, datetime]:
    """创建独立合成工作区并批量插入指定数量的邮件、附件与 AI 分析数据。"""
    rng = random.Random(seed)
    ws_id = uuid.uuid4()
    acc_id = uuid.uuid4()
    folder_id = uuid.uuid4()
    now = datetime(2026, 11, 27, 12, 0, 0, tzinfo=UTC)
    slug = f"bench-pg17-{ws_id.hex[:8]}"

    with session_factory() as db:
        db.add(
            Workspace(
                id=ws_id,
                name=f"PG17 Benchmark {ws_id.hex[:8]}",
                slug=slug,
                default_ai_rules_initialized=True,
                created_at=now,
                updated_at=now,
            )
        )
        db.flush()
        db.add(
            EmailAccount(
                id=acc_id,
                workspace_id=ws_id,
                provider="imap_qq",
                email_address=f"bench-{ws_id.hex[:6]}@qq.com",
                auth_type="app_password",
                connection_status="connected",
                ai_enabled=True,
                created_at=now,
                updated_at=now,
            )
        )
        db.flush()
        db.add(
            MailFolder(
                id=folder_id,
                workspace_id=ws_id,
                account_id=acc_id,
                remote_id="INBOX",
                name="INBOX",
                is_sync_enabled=True,
                created_at=now,
            )
        )
        db.commit()

    batch_size = 1000
    total_attachments = 0
    total_ai = 0
    total_deleted = 0

    for batch_start in range(0, count, batch_size):
        batch_end = min(batch_start + batch_size, count)
        msg_rows: list[dict[str, Any]] = []
        att_rows: list[dict[str, Any]] = []
        ai_rows: list[dict[str, Any]] = []

        for idx in range(batch_start, batch_end):
            msg_id = uuid.uuid4()
            offset_seconds = rng.randint(0, 365 * 24 * 3600)
            received_at = now - timedelta(seconds=offset_seconds)
            sender = _SENDERS[idx % len(_SENDERS)]
            subj_tpl = _SUBJECT_TEMPLATES[idx % len(_SUBJECT_TEMPLATES)]
            subject = subj_tpl.format(q=(idx % 4) + 1, idx=idx)

            body_parts = [
                _BODY_FRAGMENTS[idx % len(_BODY_FRAGMENTS)],
                _BODY_FRAGMENTS[(idx + 2) % len(_BODY_FRAGMENTS)],
            ]

            # 注入受控命中率的中文短词（~4% 含“发票”）与 3 字词（~3% 含“报销单”）
            has_fapiao = rng.random() < 0.04
            has_baoxiaodan = rng.random() < 0.03
            if has_fapiao:
                subject = f"[电子发票] {subject}"
                body_parts.append("随信附带本月增值税电子发票，请财务同事及时入账。")
            if has_baoxiaodan:
                subject = f"[差旅报销单] {subject}"
                body_parts.append("请审批本周期差旅报销单及对应行程凭证。")

            is_deleted = rng.random() < 0.05
            deleted_at = received_at + timedelta(hours=2) if is_deleted else None
            if is_deleted:
                total_deleted += 1

            msg_rows.append(
                {
                    "id": msg_id,
                    "workspace_id": ws_id,
                    "account_id": acc_id,
                    "folder_id": folder_id,
                    "thread_id": None,
                    "remote_key": f"INBOX:bench:{idx}",
                    "internet_message_id": f"<bench-{idx}@mailos.local>",
                    "subject": subject,
                    "sender": sender,
                    "to_recipients": [f"bench-{ws_id.hex[:6]}@qq.com"],
                    "cc_recipients": [],
                    "body_text": "\n".join(body_parts),
                    "raw_mime_storage_key": f"{ws_id}/raw/{idx}.eml.zst",
                    "received_at": received_at,
                    "is_read": rng.random() < 0.65,
                    "is_starred": rng.random() < 0.08,
                    "content_hash": f"{idx:064x}",
                    "deleted_at": deleted_at,
                    "deleted_reason": "user_trash" if is_deleted else None,
                    "created_at": received_at,
                }
            )

            # ~20% 的邮件携带 1-3 个附件
            if rng.random() < 0.20:
                n_att = rng.randint(1, 3)
                total_attachments += n_att
                for a_i in range(n_att):
                    att_rows.append(
                        {
                            "id": uuid.uuid4(),
                            "workspace_id": ws_id,
                            "message_id": msg_id,
                            "filename": f"attachment_{idx}_{a_i}.pdf",
                            "content_type": "application/pdf",
                            "size_bytes": rng.randint(1024, 2 * 1024 * 1024),
                            "checksum_sha256": f"{(idx * 10 + a_i):064x}",
                            "storage_key": f"{ws_id}/att/{idx}_{a_i}.zst",
                            "is_inline": False,
                            "created_at": received_at,
                        }
                    )

            # ~70% 的邮件具有 AI 分析记录
            if rng.random() < 0.70:
                total_ai += 1
                is_blocked = rng.random() < 0.08
                if is_blocked:
                    category = None
                    summary = None
                    status = "blocked_by_rule"
                else:
                    if sender.startswith("Finance Team"):
                        category = "财务"
                    else:
                        category = _AI_CATEGORIES[idx % len(_AI_CATEGORIES)]
                    summary_extra = ""
                    if has_fapiao:
                        summary_extra += " 涉及电子发票核验。"
                    if has_baoxiaodan:
                        summary_extra += " 需审批差旅报销单。"
                    summary = f"邮件摘要 #{idx}（分类：{category}）：请确认相关事项。{summary_extra}"
                    status = "completed"

                ai_rows.append(
                    {
                        "id": uuid.uuid4(),
                        "workspace_id": ws_id,
                        "message_id": msg_id,
                        "category": category,
                        "summary": summary,
                        "action_items": [],
                        "model_name": None if is_blocked else "bench-mock-llm",
                        "status": status,
                        "created_at": received_at,
                        "updated_at": received_at,
                    }
                )

        with session_factory() as db:
            db.execute(insert(MailMessage), msg_rows)
            if att_rows:
                db.execute(insert(Attachment), att_rows)
            if ai_rows:
                db.execute(insert(AIAnalysis), ai_rows)
            db.commit()

    print(
        f"[seed] workspace={ws_id} messages={count} attachments={total_attachments} "
        f"ai_analyses={total_ai} soft_deleted={total_deleted}"
    )
    return ws_id, now


def _run_analyze(engine: Engine) -> None:
    """刷新 PostgreSQL 统计信息，确保查询计划基于真实数据分布生成。"""
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.execute(text("ANALYZE mail_messages"))
        conn.execute(text("ANALYZE attachments"))
        conn.execute(text("ANALYZE ai_analyses"))


def _classify_sql(statement: str) -> str:
    """识别 list_mail_messages 发出的三类 SQL 语句以便分类展示。"""
    normalized = " ".join(statement.split())
    if "FROM attachments" in normalized and "GROUP BY" in normalized:
        return "attachments_page_agg_sql"
    if "count(mail_messages.id)" in normalized.lower():
        return "count_sql"
    if "FROM mail_messages" in normalized and "LIMIT" in normalized:
        return "page_select_sql"
    return "other_sql"


def _benchmark_scenario(
    engine: Engine,
    session_factory: sessionmaker[Session],
    workspace_id: uuid.UUID,
    scenario: BenchScenario,
    *,
    repeats: int = 3,
) -> None:
    """执行单个场景的耗时统计与全语句 EXPLAIN (ANALYZE, BUFFERS)。"""
    # 1) 预热 1 次，同时捕获 list_mail_messages 实际发出的参数化 SQL
    captured: list[tuple[str, Any]] = []

    def _on_before_execute(
        _conn: Any,
        _cursor: Any,
        statement: str,
        parameters: Any,
        _context: Any,
        _executemany: bool,
    ) -> None:
        captured.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", _on_before_execute)
    try:
        with session_factory() as db:
            warmup_res = list_mail_messages(
                db, workspace_id=workspace_id, **scenario.kwargs
            )
    finally:
        event.remove(engine, "before_cursor_execute", _on_before_execute)

    # 2) 连续实测 repeats 次端到端壁钟耗时
    latencies_ms: list[float] = []
    for _ in range(repeats):
        with session_factory() as db:
            t0 = time.perf_counter()
            list_mail_messages(db, workspace_id=workspace_id, **scenario.kwargs)
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    print("=" * 80)
    print(f"场景 [{scenario.key}] {scenario.title}")
    print(
        f"结果: total={warmup_res.total}, returned={len(warmup_res.items)}, "
        f"sql_count={len(captured)}, "
        f"wall_ms(min/median/max)={min(latencies_ms):.2f} / "
        f"{statistics.median(latencies_ms):.2f} / {max(latencies_ms):.2f} ms"
    )

    # 3) 对捕获的每条参数化 SQL 执行 PostgreSQL EXPLAIN (ANALYZE, BUFFERS)
    with engine.connect() as conn:
        for idx, (stmt, params) in enumerate(captured, start=1):
            label = _classify_sql(stmt)
            plan_rows = conn.exec_driver_sql(
                f"EXPLAIN (ANALYZE, BUFFERS)\n{stmt}", params
            ).all()
            print(f"  -- Query #{idx} ({label}) --")
            for (line,) in plan_rows:
                print(f"    {line}")


def _compare_excerpts(engine, session_factory, workspace_id, scenario, repeats=20):
    """交替运行相同分页查询，对比有无摘录的结果顺序、语句数和最近秩 P95。"""
    latencies = {False: [], True: []}
    counts = {False: set(), True: set()}
    reference = None
    statements = 0

    def count_statement(*_args):
        nonlocal statements
        statements += 1

    event.listen(engine, "before_cursor_execute", count_statement)
    try:
        for index in range(repeats + 1):
            for enabled in ((False, True) if index % 2 == 0 else (True, False)):
                statements = 0
                start = time.perf_counter()
                with session_factory() as db:
                    result = list_mail_messages(db, workspace_id=workspace_id,
                                                include_match_excerpt=enabled, **scenario.kwargs)
                elapsed = (time.perf_counter() - start) * 1000
                identity = (result.total, tuple(item.id for item in result.items))
                if reference is None:
                    reference = identity
                if identity != reference:
                    raise RuntimeError("开关摘录后结果数量或顺序发生变化")
                if index:
                    latencies[enabled].append(elapsed)
                    counts[enabled].add(statements)
    finally:
        event.remove(engine, "before_cursor_execute", count_statement)
    p95 = [sorted(latencies[enabled])[math.ceil(repeats * .95) - 1] for enabled in (False, True)]
    print(f"[excerpt] {scenario.key} total={reference[0]} sql_off/on={counts[False]}/{counts[True]} "
          f"p95_ms_off/on={p95[0]:.2f}/{p95[1]:.2f} change={100*(p95[1]/p95[0]-1):.1f}%")


def _cleanup_workspace(
    session_factory: sessionmaker[Session], workspace_id: uuid.UUID
) -> None:
    """按级联外键清理本次压测创建的隔离工作区。"""
    with session_factory() as db:
        db.execute(delete(Workspace).where(Workspace.id == workspace_id))
        db.commit()


def main() -> int:
    """压测脚本主入口：解析参数、造数、ANALYZE、执行 5 类检索场景并输出报告。"""
    parser = argparse.ArgumentParser(
        description="PostgreSQL 17 邮件分页与多条件检索基准压测脚本（仅限隔离测试库）"
    )
    parser.add_argument(
        "--database-url",
        required=True,
        help="显式指定隔离 PostgreSQL 数据库连接串（如 postgresql+psycopg://...）",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=20000,
        help="合成邮件数量（最小 100，默认 20000）",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="随机数种子（默认 42）",
    )
    parser.add_argument(
        "--keep-data",
        action="store_true",
        help="压测完成后保留合成工作区数据（默认自动级联清理）",
    )
    parser.add_argument("--compare-excerpts", action="store_true", help="在同一批数据上交替比较命中摘录开关")
    args = parser.parse_args()

    if args.count < 100:
        parser.error("--count 必须 >= 100")

    try:
        db_url = _validate_database_url(args.database_url)
    except ValueError as exc:
        parser.error(str(exc))

    engine = create_engine(db_url, pool_pre_ping=True)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    ws_id: uuid.UUID | None = None
    try:
        with engine.connect() as conn:
            pg_version = conn.execute(text("SELECT version()")).scalar_one()
            print(f"[env] {pg_version}")

        t_seed = time.perf_counter()
        ws_id, anchor_now = _seed_synthetic_workspace(
            session_factory, count=args.count, seed=args.seed
        )
        print(f"[seed] completed in {time.perf_counter() - t_seed:.2f}s")

        t_analyze = time.perf_counter()
        _run_analyze(engine)
        print(f"[analyze] completed in {time.perf_counter() - t_analyze:.2f}s")

        deep_page = 250 if args.count >= 6000 else max(1, args.count // 40)
        scenarios = [
            BenchScenario(
                key="normal_inbox_page1",
                title="常规收件箱分页（page=1, page_size=20）",
                kwargs={"page": 1, "page_size": 20},
            ),
            BenchScenario(
                key="cn_2char_fapiao",
                title="中文 2 字短词检索（query='发票', scope='all'）",
                kwargs={"query": "发票", "search_scope": "all", "page": 1, "page_size": 20},
            ),
            BenchScenario(
                key="cn_3char_baoxiaodan",
                title="中文 3 字词检索（query='报销单', scope='all'）",
                kwargs={"query": "报销单", "search_scope": "all", "page": 1, "page_size": 20},
            ),
            BenchScenario(
                key="multi_filter",
                title="多条件组合筛选（sender + has_attachment + date_from/date_to + ai_category）",
                kwargs={
                    "sender": "finance@acme.cn",
                    "has_attachment": True,
                    "date_from": anchor_now - timedelta(days=180),
                    "date_to": anchor_now,
                    "ai_category": "财务",
                    "page": 1,
                    "page_size": 20,
                },
            ),
            BenchScenario(
                key="deep_pagination",
                title=f"深分页（page={deep_page}, offset={(deep_page - 1) * 20}, page_size=20）",
                kwargs={"page": deep_page, "page_size": 20},
            ),
        ]

        for scenario in scenarios:
            if args.compare_excerpts:
                if "query" in scenario.kwargs:
                    _compare_excerpts(engine, session_factory, ws_id, scenario)
            else:
                _benchmark_scenario(engine, session_factory, ws_id, scenario)

        print("=" * 80)
        print("[done] 所有 PG17 基准压测场景执行完成。")
        return 0
    finally:
        if ws_id is not None and not args.keep_data:
            _cleanup_workspace(session_factory, ws_id)
            print(f"[cleanup] 已清理合成压测工作区 {ws_id}")
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
