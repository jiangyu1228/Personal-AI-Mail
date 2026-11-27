# M4 高效查询、批量管理与永久删除审批闭环 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不破坏一阶段 M0~M3 契约与安全红线的前提下，完成二阶段 M4 全部前后端能力：PostgreSQL `pg_trgm` 检索索引与多条件高效查询、邮件统计与批量管理、本地回收站与墓碑防同步复活、以及接入 `approvals` 原子 CAS 状态机的永久删除审批闭环与磁盘零引用安全清理。

**Architecture:** 后端沿用 FastAPI + SQLAlchemy 2.0 + Alembic 模块化单体分层，通过增量迁移 `0002` 扩展 `mail_messages` 软删除字段并新增 `mail_deletion_tombstones` 墓碑表；在 `mail` 域兼容性扩展检索/统计/批量管理接口；在 `approvals` 域按 `action_type` 派发 `send_mail` / `delete_mail` 执行链并保持“短事务 CAS -> 无事务外部 I/O -> 短事务落库与事后零引用删盘”。前端在既有 Next.js Floating Glass 视觉体系内拆分独立的永久删除审批弹窗与高级筛选搜索条组件，避免 `page.tsx` 过度膨胀。

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Alembic, PostgreSQL 17 (`pg_trgm`), Pytest, Next.js 15 (App Router), TypeScript, Tailwind CSS, Node built-in test runner (`node --test`).

**Spec:** [`docs/engineering-design-phase2-v0.3.md`](../../engineering-design-phase2-v0.3.md)（参考基线：[`docs/engineering-design-v0.2.md`](../../engineering-design-v0.2.md)、[`docs/architecture-constraints.md`](../../architecture-constraints.md)）

## Global Constraints

- 严格遵守 `AGENTS.md`：始终在原仓库目录任务分支 `feat/m4-mail-management` 上工作，**禁止创建或使用 Git worktree**。
- 所有数据库读写严格落实 `workspace_id` 隔离，跨工作区请求必须 fail-closed（返回 `403`/`404` 或零影响，不泄露目标是否存在）。
- 永久删除（`delete_mail`）必须经 `approvals` 状态机（`pending -> approved -> executed`）+ `idempotency_key` 幂等防重与前端人工二次确认，未经 `approve` 绝不物理删库、删盘或调用远端删信。
- 外部网络调用（可选远端 `move_to_trash`）期间**严禁持有数据库事务**；日志与错误响应严禁泄露授权码、凭据或敏感正文。
- 所有新增 API 参数、模型字段与方法签名保持 100% 向后兼容；`0002` 迁移必须兼容 PostgreSQL 17 生产与 SQLite 单测方言；所有自动化测试禁止访问真实外网。
- 公共函数与非平凡内部函数编写中文文档字符串或等效注释。

## Review Focus

以下 5 类高危边界条件已在各对应任务的测试中显式钉死：
1. **共享附件防误删**：两封不同邮件（同账号或同工作区）包含相同 SHA-256 附件指向同一 `attachments.storage_key` 时，永久删除其中一封后，磁盘上的附件文件**不得**被删除；仅当所有引用行均清除后才删除磁盘文件（Task 3）。
2. **墓碑与回收站双层防复活**：邮件移入本地回收站（`deleted_at IS NOT NULL`）或经审批永久删除写入 `mail_deletion_tombstones` 后，无论执行 `initial`、`incremental` 还是 `reconcile` 同步，该邮件都不得再次入库（Task 1）。
3. **跨工作区越权与批量静默隔离**：Workpace B 提交 Workspace A 的 `message_ids` 调用 `POST /mail/messages/batch` 或 `POST /approvals/delete-mail`，不得影响 Workspace A 任何邮件，且 `delete-mail` 审批创建必须直接拒绝（`404`），不泄露对方邮件标题（Task 2 & Task 3）。
4. **重复审批与远端失败可重试**：同一 `delete_mail` 审批单重复调用 `approve` 必须幂等返回 `executed` 且不重复调用远端；若 `sync_remote_trash=true` 且远端 IMAP 抛出异常，审批单标记 `failed` 且本地 `mail_messages` 与磁盘文件保持完好不丢失（Task 3）。
5. **超长/特殊字符多词搜索与空词处理**：搜索词含 `%`、`_`、`\`、连续空白或超过 5 个空格分词时，不得触发 LIKE 通配符注入、SQL 报错或全表灾难性放大，前端高亮逻辑对正则元字符（如 `[`、`+`、`?`、`(`）安全转义不崩溃（Task 2 & Task 4）。

---

### Task 1: 数据模型、`0002` 迁移与同步防复活

**Files:**
- Modify: `backend/app/models/mail.py`
- Modify: `backend/app/models/__init__.py`
- Create: `backend/alembic/versions/0002_mail_management_and_search_indexes.py`
- Modify: `backend/app/sync/service.py:295-320,420-445`
- Test: `backend/tests/test_m4_tombstone_and_migration.py`

**Interfaces:**
- Produces:
  - `MailMessage.deleted_at: Mapped[datetime | None]` 与 `MailMessage.deleted_reason: Mapped[str | None]`
  - `MailDeletionTombstone` ORM 模型（`__tablename__ = "mail_deletion_tombstones"`，`UniqueConstraint("account_id", "remote_key", name="uq_tombstone_account_remote_key")`）
  - Alembic revision `"0002_mail_management_and_search_indexes"` (`down_revision = "0001_initial_core_tables"`)
  - `sync/service.py` 在 `reconcile` 与批次落库阶段同时过滤 `MailDeletionTombstone.remote_key`

- [ ] **Step 1: Write failing tests in `backend/tests/test_m4_tombstone_and_migration.py`**

覆盖：
- `test_mail_message_has_soft_delete_columns_and_tombstone_model`: 断言 `MailMessage` 支持 `deleted_at`/`deleted_reason` 且 `MailDeletionTombstone` 强制 `(account_id, remote_key)` 唯一约束。
- `test_sync_skips_soft_deleted_and_tombstoned_messages_on_reconcile_and_initial`: 先同步 3 封邮件，将第 1 封软删除（`deleted_at=utc_now()`），将第 2 封物理删除并写入 `MailDeletionTombstone`；再分别执行 `reconcile` 与 `initial` 同步，断言第 1 封仍保持软删除不重复创建，第 2 封不会复活，且总有效邮件数与记录数符合预期。
- `test_storage_delete_is_idempotent_and_blocks_traversal`: 验证 `LocalDiskStorage.delete` 对不存在的 key 幂等不报错，且对 `../escape` 抛出 `ValueError`。

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_m4_tombstone_and_migration.py -v`
Expected: FAIL (`ImportError: cannot import name 'MailDeletionTombstone'` / `TypeError: 'deleted_at' is an invalid keyword argument`).

- [ ] **Step 3: Implement ORM models, `0002` Alembic migration, and `sync/service.py` tombstone filtering**

1. 在 `backend/app/models/mail.py` 中：
   - `MailMessage` 新增 `deleted_at: Mapped[datetime | None]`（`DateTime(timezone=True)`, `nullable=True`, `index=True`）与 `deleted_reason: Mapped[str | None]`（`String(64)`, `nullable=True`）。
   - 新增 `MailDeletionTombstone(Base)`，包含 `id`、`workspace_id`（CASCADE）、`account_id`（CASCADE）、`remote_key`（`String(255)`）、`internet_message_id`（`String(512), nullable=True`）、`deleted_at`（`DateTime(timezone=True)`），以及 `UniqueConstraint("account_id", "remote_key", name="uq_tombstone_account_remote_key")`。
2. 在 `backend/app/models/__init__.py` 导出 `MailDeletionTombstone`。
3. 创建 `backend/alembic/versions/0002_mail_management_and_search_indexes.py`：
   - `upgrade()`：添加 `deleted_at`、`deleted_reason`、`ix_mail_messages_deleted_at`、复合索引 `ix_mail_messages_ws_del_recv` `(workspace_id, deleted_at, received_at)` 与 `ix_mail_messages_ws_acc_del_recv` `(workspace_id, account_id, deleted_at, received_at)`，创建 `mail_deletion_tombstones` 表及索引；通过 `op.get_bind().dialect.name == "postgresql"`（且在 `--sql` 离线模式下默认输出 PostgreSQL DDL）创建 `CREATE EXTENSION IF NOT EXISTS pg_trgm` 与 `mail_messages(subject, sender, body_text)`、`ai_analyses(summary)` 四个 `gin_trgm_ops` GIN 索引。
   - `downgrade()`：按逆序安全回滚索引、表与列。
4. 在 `backend/app/sync/service.py` 中：
   - `reconcile` 阶段（查询 `known_keys` 时）合并查询 `MailDeletionTombstone.remote_key`。
   - 批次落库阶段（查询 `existing_keys` 时）合并查询 `MailDeletionTombstone.remote_key`，并在准备落盘前也可跳过已命中墓碑的 key。

- [ ] **Step 4: Run targeted tests, Alembic SQL check, and full backend test suite**

Run:
```powershell
backend\.venv\Scripts\pytest.exe backend/tests/test_m4_tombstone_and_migration.py -v
Push-Location backend; .\.venv\Scripts\alembic.exe upgrade head --sql | Out-Null; $ec = $LASTEXITCODE; Pop-Location; exit $ec
backend\.venv\Scripts\pytest.exe -v
```
Expected: 全部 PASS，无错误无回归。

- [ ] **Step 5: Commit Task 1**

```powershell
git add backend/app/models/mail.py backend/app/models/__init__.py backend/alembic/versions/0002_mail_management_and_search_indexes.py backend/app/sync/service.py backend/tests/test_m4_tombstone_and_migration.py
git commit -m "feat(mail): 新增软删除字段、墓碑防复活表与 0002 pg_trgm 检索迁移"
```

---

### Task 2: 高效检索、邮件统计与批量管理后端

**Files:**
- Modify: `backend/app/mail/schemas.py`
- Modify: `backend/app/mail/service.py`
- Modify: `backend/app/mail/router.py`
- Test: `backend/tests/test_m4_mail_search_and_batch.py`

**Interfaces:**
- Consumes: `MailMessage.deleted_at`、`MailMessage.deleted_reason`（Task 1）
- Produces:
  - `GET /mail/messages` 兼容新增查询参数：`only_deleted: bool = False`, `include_deleted: bool = False`, `sender: str | None = None`, `has_attachment: bool | None = None`, `date_from: datetime | None = None`, `date_to: datetime | None = None`, `search_scope: Literal["all", "subject", "sender", "body", "ai"] = "all"`, `sort_by: Literal["received_at_desc", "received_at_asc"] = "received_at_desc"`
  - `MailMessageListItemOut.deleted_at: datetime | None = None`、`MailMessageDetailOut.deleted_at: datetime | None = None`
  - `GET /mail/stats` -> `MailStatsOut(total, unread, starred, trash, by_account: list[AccountMailStatOut], by_ai_category: dict[str, int], blocked_count: int)`
  - `POST /mail/messages/batch` (`BatchMailActionRequest(message_ids, action)`) -> `BatchMailActionOut(action, affected_count, requested_count)`，其中 `action` 为 `Literal["mark_read", "mark_unread", "star", "unstar", "move_to_trash", "restore_from_trash"]`

- [ ] **Step 1: Write failing tests in `backend/tests/test_m4_mail_search_and_batch.py`**

覆盖：
- `test_multi_keyword_and_scope_search_with_special_chars`: 验证多关键词 AND 匹配、`search_scope`（`subject`/`sender`/`body`/`ai`/`all`）、特殊字符 `%`/`_`/`\` 转义、超过 5 词截断为前 5 词。
- `test_advanced_filters_sender_attachment_date_range_and_sort`: 验证 `sender`、`has_attachment=true/false`、`date_from`/`date_to` 与 `sort_by=received_at_asc/desc` 组合筛选正确。
- `test_batch_actions_trash_restore_and_stats`: 验证批量 `mark_read`、`mark_unread`、`star`、`unstar`、`move_to_trash`（默认列表隐藏，仅 `only_deleted=true` 可见；重复移入不覆盖首次 `deleted_at`）、`restore_from_trash`，以及 `GET /mail/stats` 各项统计准确。
- `test_batch_and_stats_strict_workspace_isolation`: Workspace B 对 Workspace A 的 `message_ids` 调用 `POST /mail/messages/batch` 返回 `affected_count == 0` 且不改任何 Workspace A 数据；`GET /mail/stats` 仅统计各自工作区。

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_m4_mail_search_and_batch.py -v`
Expected: FAIL (`404 Not Found` on `/mail/stats` and `/mail/messages/batch`, missing query params).

- [ ] **Step 3: Implement schemas, service logic, and router endpoints in `backend/app/mail/`**

1. `backend/app/mail/schemas.py`：
   - 在 `MailMessageListItemOut` 与 `MailMessageDetailOut` 新增 `deleted_at: datetime | None = None`。
   - 新增 `BatchMailActionType`、`BatchMailActionRequest`（校验 `1 <= len(message_ids) <= 100` 并去重保序）、`BatchMailActionOut`、`AccountMailStatOut`、`MailStatsOut`。
2. `backend/app/mail/service.py`：
   - 新增 `_split_search_terms(raw: str, max_terms: int = 5) -> list[str]`。
   - 扩展 `list_mail_messages`：默认过滤 `MailMessage.deleted_at.is_(None)`（`only_deleted=True` 时过滤 `is_not(None)`，`include_deleted=True` 时不过滤）；实现 `sender`、`has_attachment`（`exists()` 子查询）、`date_from`/`date_to`、多词 AND + `search_scope`（含 `AIAnalysis.summary`）、`sort_by`。
   - 新增 `batch_update_mail_messages(db, *, workspace_id, payload) -> BatchMailActionOut`：使用单条工作区限定 `UPDATE` 实现幂等批量更新（`move_to_trash` 仅更新 `deleted_at IS NULL` 的行保留首次删除时间，返回实际影响数或命中数按 spec：`move_to_trash` 若目标已在回收站，保留首次 `deleted_at` 并统计本次操作范围内属于工作区的受影响数——明确约束：仅更新状态发生变化的行，避免误报 `affected_count`）。
   - 新增 `get_mail_stats(db, *, workspace_id) -> MailStatsOut`：高效分组聚合查询正常邮件总数、未读、星标、回收站数、按账号分组总数/未读、按 AI 分类计数与被拦截数（统计范围排除回收站邮件，`trash` 单独计数）。
3. `backend/app/mail/router.py`：
   - 扩展 `list_messages_endpoint` 查询参数并透传至 `list_mail_messages`。
   - 新增 `GET /mail/stats` 与 `POST /mail/messages/batch` 路由。

- [ ] **Step 4: Run targeted tests and full backend test suite**

Run:
```powershell
backend\.venv\Scripts\pytest.exe backend/tests/test_m4_mail_search_and_batch.py -v
backend\.venv\Scripts\pytest.exe -v
```
Expected: 全部 PASS（含原 39 个测试全部绿色）。

- [ ] **Step 5: Commit Task 2**

```powershell
git add backend/app/mail/schemas.py backend/app/mail/service.py backend/app/mail/router.py backend/tests/test_m4_mail_search_and_batch.py
git commit -m "feat(mail): 实现多条件快速检索、邮件统计与批量回收站管理接口"
```

---

### Task 3: 永久删除审批闭环、可选远端垃圾箱联动与磁盘零引用清理

**Files:**
- Modify: `backend/app/providers/base.py`
- Modify: `backend/app/providers/imap_qq.py`
- Modify: `backend/app/approvals/schemas.py`
- Modify: `backend/app/approvals/dependencies.py`
- Modify: `backend/app/approvals/service.py`
- Modify: `backend/app/approvals/router.py`
- Test: `backend/tests/test_m4_delete_approval.py`

**Interfaces:**
- Consumes: `MailDeletionTombstone`（Task 1）、`StorageBackend.delete(key)`、`MailProviderBuilder`
- Produces:
  - `MailProvider.move_to_trash(self, remote_folder: str, uids: list[int]) -> int`（默认抛 `AppError(code="remote_trash_not_supported", status_code=400)`，保持所有既有子类兼容；`QQImapProvider` 实现自动探测 `\Trash` / `Deleted Messages` / `已删除` 文件夹并执行移动）
  - `POST /approvals/delete-mail` (`CreateDeleteMailApprovalRequest(idempotency_key, message_ids, sync_remote_trash=False)`) -> `ApprovalOut`（`201` 新建 / `200` 同键同载荷幂等 / `409` 同键异载荷）
  - `approve_and_execute(..., storage: StorageBackend | None = None, provider_builder: MailProviderBuilder | None = None)` 支持按 `action_type` 派发 `send_mail` / `delete_mail`

- [ ] **Step 1: Write failing tests in `backend/tests/test_m4_delete_approval.py`**

覆盖：
- `test_create_delete_approval_requires_confirm_and_idempotency`: 创建 `delete_mail` 审批单仅落 `pending` 且固化待删邮件摘要快照，不删库不删盘；同 `idempotency_key` 同载荷返回 `200`；同键异载荷返回 `409`；驳回（`reject`）后邮件完好保留。
- `test_approve_delete_mail_purges_db_writes_tombstone_and_preserves_shared_attachment`: 构造两封邮件（含各自 `.eml` 与共享同一 SHA-256 `storage_key` 的附件 + 一份独享附件），审批永久删除第一封后：
  - 审批单状态变为 `executed`，`mail_messages` 行删除、`mail_deletion_tombstones` 写入对应 `remote_key`；
  - 第一封的 `.eml` 与独享附件磁盘文件已删除，**共享附件磁盘文件仍存在**；
  - 重复调用 `approve` 幂等返回 `executed` 不报错；
  - 再次审批删除第二封后，共享附件因零引用被安全删除。
- `test_approve_delete_mail_sync_remote_trash_success_and_failure_preserves_local`: 注入 Spy `MailProvider` 验证 `sync_remote_trash=True` 时先在无事务下调用 `move_to_trash(folder, [uid])` 再清本地；当 Spy 抛 `ExternalServiceError` 时，审批单状态变为 `failed`，本地 `mail_messages`、磁盘文件均完好保留且不写墓碑。
- `test_delete_approval_blocks_cross_workspace_messages`: Workspace B 传入 Workspace A 的 `message_ids` 调用 `POST /approvals/delete-mail` 返回 `404` 且不泄露邮件信息。
- `test_qq_imap_provider_move_to_trash`: 单元测试 `QQImapProvider.move_to_trash` 通过 Mock `imapclient` 识别 `\Trash` / `Deleted Messages` 并调用 `move`（或在不支持 `move` 时降级 `copy + delete_messages + expunge`）。

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_m4_delete_approval.py -v`
Expected: FAIL (`404 Not Found` on `/approvals/delete-mail`, missing `move_to_trash`).

- [ ] **Step 3: Implement `MailProvider.move_to_trash`, `QQImapProvider.move_to_trash`, and `delete_mail` approval flow**

1. `backend/app/providers/base.py`：在 `MailProvider` 上新增具体默认方法 `move_to_trash(self, remote_folder: str, uids: list[int]) -> int`（默认抛出 `AppError` `remote_trash_not_supported`）。
2. `backend/app/providers/imap_qq.py`：实现 `move_to_trash`，通过 `list_folders()` 查找带 `\Trash` 标志或常见垃圾箱名称（`Deleted Messages` / `Trash` / `已删除`）的目标文件夹，以读写模式选择 `remote_folder`，执行 `client.move(uids, trash_remote_id)`（兼容降级 `copy` + `delete_messages` + `expunge`），捕获异常转为 `ExternalServiceError(code="imap_move_trash_failed")`。
3. `backend/app/approvals/schemas.py`：新增 `CreateDeleteMailApprovalRequest`（`idempotency_key`、`message_ids: list[uuid.UUID]` 长度 `1..50` 去重、`sync_remote_trash: bool = False`）。
4. `backend/app/approvals/dependencies.py`：新增 `get_approvals_provider_builder() -> MailProviderBuilder`（返回 `build_mail_provider`）。
5. `backend/app/approvals/service.py`：
   - 新增 `create_delete_mail_approval(db, *, workspace_id, request) -> tuple[Approval, bool]`：校验全部 `message_ids` 均属于当前 `workspace_id`（少一个即抛 `NotFoundError`），查询关联 `EmailAccount` 与 `MailFolder`，解析 `remote_key`（`folder:uid_validity:uid`），固化审批快照清单 `messages: [...]`、`message_ids`、`sync_remote_trash` 与 `request_fingerprint`，按工作区作用域幂等入库（`action_type="delete_mail"`, `status="pending"`）。
   - 重构 `approve_and_execute`（新增可选参数 `storage: StorageBackend | None = None`、`provider_builder: MailProviderBuilder | None = None` 保持向后兼容）：原子 CAS `pending -> approved` 后按 `approval.action_type` 派发至 `_execute_send_mail_approval` 或 `_execute_delete_mail_approval`。
   - `_execute_delete_mail_approval` 严格按 4 阶段执行：
     1. 短事务 1：读取待删邮件当前记录与关联账号凭据（仅 `sync_remote_trash=True` 时解密凭据并按 `(account_id, remote_folder)` 分组待移 UID）后释放事务。
     2. 外部阶段（仅 `sync_remote_trash=True` 且存在可解析 UID）：无事务状态下调用 `provider.move_to_trash`；失败则短事务标 `failed` 并抛错，绝不删本地。
     3. 短事务 2：对实际存在的待删邮件写入 `MailDeletionTombstone`（查询已存在 tombstones 跳过，兼容 SQLite/PG 幂等）；收集待删 `raw_mime_storage_key` 与 `Attachment.storage_key`；删除 `MailMessage`（级联清 `Attachment`/`AIAnalysis`）；查询剩余 `MailMessage.raw_mime_storage_key` 与 `Attachment.storage_key` 排除仍有引用的键，得到安全可删列表；更新审批单为 `executed` + `executed_at` + `deleted_count` 并提交。
     4. 事后磁盘清理：调用 `storage.delete(key)`（容错记录告警日志不回滚）。
6. `backend/app/approvals/router.py`：
   - 新增 `POST /approvals/delete-mail` 端点。
   - 更新 `POST /approvals/{approval_id}/approve` 注入 `storage`（`Depends(get_storage)`）与 `provider_builder`（`Depends(get_approvals_provider_builder)`）并传给 `approve_and_execute`。

- [ ] **Step 4: Run targeted tests and full backend test suite**

Run:
```powershell
backend\.venv\Scripts\pytest.exe backend/tests/test_m4_delete_approval.py -v
backend\.venv\Scripts\pytest.exe -v
```
Expected: 全部 PASS（含原 M3 `test_approvals_and_send.py` 100% 绿色）。

- [ ] **Step 5: Commit Task 3**

```powershell
git add backend/app/providers/base.py backend/app/providers/imap_qq.py backend/app/approvals/schemas.py backend/app/approvals/dependencies.py backend/app/approvals/service.py backend/app/approvals/router.py backend/tests/test_m4_delete_approval.py
git commit -m "feat(approvals): 实现永久删除审批闭环、可选远端垃圾箱联动与零引用磁盘清理"
```

---

### Task 4: 前端 API 客户端、搜索高亮工具、删除确认弹窗与审批审计双类型支持

**Files:**
- Modify: `frontend/apps/web/src/lib/format.ts`
- Modify: `frontend/apps/web/src/lib/api-client.ts`
- Create: `frontend/apps/web/src/components/mail/delete-approval-modal.tsx`
- Modify: `frontend/apps/web/src/app/approvals/page.tsx`
- Modify: `frontend/apps/web/tests/api-client.test.ts`

**Interfaces:**
- Consumes: Task 2 & Task 3 后端接口（`/mail/messages` 扩展、`/mail/stats`、`/mail/messages/batch`、`/approvals/delete-mail`）
- Produces:
  - `splitSearchTerms(raw: string, maxTerms?: number): string[]`
  - `buildHighlightSegments(text: string, terms: string[]): Array<{ text: string; matched: boolean }>`
  - `apiClient.getMailStats()`, `apiClient.batchMailAction(...)`, `apiClient.createDeleteMailApproval(...)`, 扩展 `apiClient.listMessages(...)`
  - `DeleteApprovalConfirmModal` 组件（复用于收件箱回收站与 `/approvals` 审批审计页）

- [ ] **Step 1: Write failing unit tests in `frontend/apps/web/tests/api-client.test.ts`**

覆盖：
- `test('listMessages encodes M4 advanced query params')`: 验证 `onlyDeleted`、`sender`、`hasAttachment`、`dateFrom`、`dateTo`、`searchScope`、`sortBy` 正确序列化到查询串。
- `test('batchMailAction, getMailStats and createDeleteMailApproval call expected endpoints')`: 验证请求路径、方法、JSON 体与鉴权头。
- `test('splitSearchTerms and buildHighlightSegments handle regex meta chars and max terms safely')`: 验证多词拆分上限（5 词）、正则特殊字符（`[a+b]? (test)`）安全转义、大小写不敏感匹配与无匹配原文返回。

- [ ] **Step 2: Run frontend test to verify it fails**

Run: `Push-Location frontend/apps/web; npm test; Pop-Location`
Expected: FAIL (missing exported functions and `apiClient` methods).

- [ ] **Step 3: Implement `format.ts`, `api-client.ts`, `delete-approval-modal.tsx`, and update `approvals/page.tsx`**

1. `frontend/apps/web/src/lib/format.ts`：新增 `splitSearchTerms` 与 `buildHighlightSegments`（对正则特殊字符 `.*+?^${}()|[\]\\` 严格转义，支持多词按长度降序匹配，零 ReDoS 风险）。
2. `frontend/apps/web/src/lib/api-client.ts`：
   - 新增类型：`MailSearchScope`、`MailSortBy`、`BatchMailAction`、`BatchMailActionResult`、`AccountMailStat`、`MailStats`、`DeleteMailApprovalMessageSummary`、`DeleteMailApprovalPayload`、`ApprovalPayload`（联合兼容 `SendMailApprovalPayload & DeleteMailApprovalPayload`）。
   - `MailMessageListItem` 与 `MailMessageDetail` 新增 `deleted_at?: string | null`。
   - 扩展 `listMessages` 支持 `onlyDeleted`、`includeDeleted`、`sender`、`hasAttachment`、`dateFrom`、`dateTo`、`searchScope`、`sortBy`。
   - 新增 `getMailStats()`、`batchMailAction(payload)`、`createDeleteMailApproval(payload)`。
3. `frontend/apps/web/src/components/mail/delete-approval-modal.tsx`：
   - 实现 `DeleteApprovalConfirmModal`（支持从选中的邮件列表发起创建 `delete_mail` 审批单 -> 展示完整待删清单 + 可选“同时移入远端邮箱垃圾箱”开关 -> 二次确认调用 `approveApproval` / 取消调用 `rejectApproval`；也支持在 `/approvals` 页直接接管已有 `pending` 的 `delete_mail` 审批单）。
   - 遵循 M3 防死锁经验：若 `approve` 失败进入 `failed` 终态，立即更新本地弹窗状态提示失败并允许关闭或新建审批单，避免重复点击触发 409 死锁。
4. `frontend/apps/web/src/app/approvals/page.tsx`：
   - 区分渲染 `send_mail`（发信审批）与 `delete_mail`（永久删除审批）的动作徽章、状态文案（“已执行”兼容发信与删信）、待删邮件摘要列表、远端同步标识，并对 `pending` 的 `delete_mail` 记录弹出 `DeleteApprovalConfirmModal`。

- [ ] **Step 4: Run frontend tests & typecheck**

Run: `Push-Location frontend/apps/web; npm test; if ($LASTEXITCODE -eq 0) { npm run typecheck }; Pop-Location`
Expected: 全部 PASS。

- [ ] **Step 5: Commit Task 4**

```powershell
git add frontend/apps/web/src/lib/format.ts frontend/apps/web/src/lib/api-client.ts frontend/apps/web/src/components/mail/delete-approval-modal.tsx frontend/apps/web/src/app/approvals/page.tsx frontend/apps/web/tests/api-client.test.ts
git commit -m "feat(web): 新增 M4 API 客户端、搜索高亮工具与永久删除审批弹窗"
```

---

### Task 5: 前端收件箱高效检索、多选批量工具栏与回收站视图集成

**Files:**
- Create: `frontend/apps/web/src/components/mail/advanced-search-panel.tsx`
- Modify: `frontend/apps/web/src/app/page.tsx`

**Interfaces:**
- Consumes: `apiClient.listMessages`（扩展）、`apiClient.getMailStats`、`apiClient.batchMailAction`、`DeleteApprovalConfirmModal`、`splitSearchTerms`、`buildHighlightSegments`（Task 4）
- Produces: 完整的 M4 收件箱交互（`Ctrl+K` / `/` 快捷键聚焦搜索、高级筛选折叠面板、搜索词高亮、回收站视图与统计角标、列表多选与浮动批量工具栏、单封与批量软删/恢复/永久删除审批闭环）

- [ ] **Step 1: Implement `frontend/apps/web/src/components/mail/advanced-search-panel.tsx`**

职责单一的高级检索与筛选面板组件：
- 接收受控筛选状态（`searchInput`、`searchScope`、`senderFilter`、`hasAttachment`、`dateFrom`、`dateTo`、`sortBy`、`activeFilterCount`）与回调。
- 支持 `Ctrl+K` / `Cmd+K` 与非输入态 `/` 快捷键聚焦搜索输入框，展示快捷键提示徽章（`Ctrl K`）。
- 可折叠展开高级筛选抽屉（检索范围、发件人、有无附件、起止日期、排序方式、一键清空筛选），遵循 Floating Glass 光暗双模式样式。

- [ ] **Step 2: Integrate multi-select batch toolbar, Trash view, stats badges, search highlights, and delete approval modal into `frontend/apps/web/src/app/page.tsx`**

- 左侧栏：
  - `QuickFilter` 扩展为 `"all" | "unread" | "starred" | "trash"`，新增「回收站」导航项并展示来自 `GET /mail/stats` 的未读/星标/回收站角标计数。
- 邮件列表栏：
  - 集成 `AdvancedSearchPanel`；
  - 新增全选当前页复选框与每封邮件复选框（切换视图/页码时清空过期勾选）；
  - 当选中数 > 0 时展示紧凑浮动批量操作条：
    - 正常视图：`标已读`、`标未读`、`星标`、`移入回收站`、`取消选择`；
    - 回收站视图：`恢复至收件箱`、`永久删除（需审批）`、`取消选择`；
  - 使用 `buildHighlightSegments` 对列表项的主题、发件人、摘要渲染高亮 `<mark>`（兼顾光暗模式对比度）。
- 邮件详情栏：
  - 正常邮件增加「移入回收站」按钮；回收站邮件展示回收站提示条与「恢复」「永久删除」按钮。
  - 点击「永久删除」打开 `DeleteApprovalConfirmModal`，执行成功后自动刷新列表、统计与清空当前已删详情。

- [ ] **Step 3: Run full frontend and backend verification suite**

Run:
```powershell
backend\.venv\Scripts\pytest.exe -v
Push-Location backend; .\.venv\Scripts\alembic.exe upgrade head --sql | Out-Null; $ec1 = $LASTEXITCODE; Pop-Location
docker compose config --quiet; $ec2 = $LASTEXITCODE
Push-Location frontend/apps/web; npm test; $ec3 = $LASTEXITCODE; npm run typecheck; $ec4 = $LASTEXITCODE; npm run build; $ec5 = $LASTEXITCODE; Pop-Location
Write-Host "alembic=$ec1 compose=$ec2 web_test=$ec3 typecheck=$ec4 build=$ec5"
```
Expected: 所有后端测试、Alembic 静态 SQL、Compose 配置、前端单测、TypeScript 类型检查与 Next.js 生产构建全部通过（退出码均为 0）。

- [ ] **Step 4: Commit Task 5 & perform whole-branch code review**

```powershell
git add frontend/apps/web/src/components/mail/advanced-search-panel.tsx frontend/apps/web/src/app/page.tsx
git commit -m "feat(web): 集成收件箱高效检索、多选批量工具栏与回收站删除审批流程"
```
随后按 `requesting-code-review` 对整条 `feat/m4-mail-management` 分支进行独立代码审查、修复审查发现项、更新 `docs/development-progress.md`，再执行 `--no-ff` 合并到 `dev`、推送 `origin/dev` 并清理本地任务分支。
