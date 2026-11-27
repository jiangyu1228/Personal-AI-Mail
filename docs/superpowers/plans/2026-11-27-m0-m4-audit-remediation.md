# M0–M4 工程审计整改 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 分两阶段彻底修复 M0–M4 工程审计及复核补充中确认的 1 项 P0 发布阻塞、7 项 P1 高危安全/可靠性问题与 3 项 P2 体验/性能问题，打通 PostgreSQL 17 冷启动与升级路径，为进入 M5 建立可靠基线。

**Architecture:** 坚持既有模块化单体与最小修改原则：先修复 M4 迁移 `0002` 版本号长度阻断及 Compose 冷启动/端口收口；随后在协议层（`QQSmtpProvider`、`QQImapProvider`）、业务服务层（`ai`、`sync`、`approvals`、`mail`）与前端列表/审批页做兼容性扩展；按阶段新增两次精简、可独立回滚的 Alembic 迁移（Phase A `0003_ai_rule_init_flag` 承载工作区默认规则一次性初始化标记；Phase B `0004_storage_cleanup_queue` 承载磁盘待清理重试队列），保证所有既有 API 与数据模型向后兼容。

**Tech Stack:** FastAPI, SQLAlchemy 2.0, Alembic, PostgreSQL 17 (`pg_trgm`), Docker Compose, `smtplib`/`ssl`, `imapclient`, Pytest, Next.js 15 (App Router), TypeScript, Node built-in test runner (`node --test`).

**Spec:** [`docs/engineering-audit-m0-m4-2026-11-27.md`](../../engineering-audit-m0-m4-2026-11-27.md)（含 2026-11-27 复核补充章节；基线参考 [`docs/architecture-constraints.md`](../../architecture-constraints.md)、[`docs/engineering-design-v0.2.md`](../../engineering-design-v0.2.md)、[`docs/engineering-design-phase2-v0.3.md`](../../engineering-design-phase2-v0.3.md)）

## Global Constraints

- 严格遵守 `AGENTS.md`：始终在原仓库目录任务分支（如 `fix/m0-m4-audit-phase-a`、`fix/m0-m4-audit-phase-b`）开发，**禁止创建或使用 Git worktree**；每个任务分支验证通过后 `--no-ff` 合并到 `dev` 并推送 `origin/dev`。
- 所有 Alembic 迁移的 `revision` 字符串长度严格 `<= 32` 字符（兼容默认 `alembic_version.version_num VARCHAR(32)`）；本计划新增的两次迁移分别为 `0003_ai_rule_init_flag`（22 字符）与 `0004_storage_cleanup_queue`（26 字符），后续 M5/M6 迁移编号顺延。
- 严格维持多租户 `workspace_id` 隔离、短事务原则（外部 IMAP/SMTP/LLM I/O 期间不持有 DB 事务）与日志零凭据/零正文泄露红线。
- 严禁突破审批闭环红线：远端删信仅作用于审批目标 UID；崩溃遗留的 `approved` 发信单**绝不自动重发**。
- 所有新增参数、数据结构与接口保持向后兼容，不破坏现有 Mock 与调用方；常规 `pytest` 禁止访问真实外网。
- 公共函数与非平凡内部函数编写中文文档字符串；完成后同步更新 [`docs/development-progress.md`](../../development-progress.md)。

## Phase 分期与准入门槛

- **Phase A（进入 M5 前必做，Task 1–7）**：解决 1 项 P0 + 7 项 P1 问题，并在隔离的真实 PostgreSQL 17 容器中验证空库迁移、`0001 -> head` 升级与 `compose` 首次冷启动。
- **Phase B（紧随 Phase A 或 M5 前置窗口，Task 8–10）**：解决 3 项 P2 问题（删盘回执与重试队列、前端异步回调旧闭包竞态、PG17 合成数据检索压测与按页附件统计优化）。

## Review Focus

以下 5 类高危边界条件在对应任务的测试中显式钉死：
1. **远端不支持安全删除时零副作用中止**：当 IMAP 服务端既不支持 `MOVE` 也不支持 `UIDPLUS` 时，`move_to_trash` 必须在调用 `copy` / `delete_messages` 之前直接报错退出，不得留下重复邮件或残留 `\Deleted` 标记（Task 4）。
2. **用户主动清空 AI 规则不被覆盖**：工作区首次初始化默认敏感规则后，若用户显式删除全部规则，后续再次绑定账号或同步分析**不得**自动重新灌入默认规则（Task 5）。
3. **远端已删邮件不卡死增量游标**：同步批次中某 UID 在 `FETCH` 响应中彻底缺失（已被其他客户端删除）时，经有限次核查/重试后应安全跳过并推进游标，避免无限重试死循环；而返回了 UID 但缺 `BODY[]` 的不完整响应必须保留重试，不推进游标（Task 6）。
4. **崩溃审批单防重复发信**：进程重启恢复遗留的 `approved` 发信审批单时，只能转为 `needs_reconciliation`，再次调用 `approve` 必须被拒绝，绝不二次触发 SMTP 发送（Task 7）。
5. **共享附件删盘重试前二次校验零引用**：磁盘待清理队列重试删除某 `storage_key` 前，必须在工作区存储协调锁内再次确认 `mail_messages` 与 `attachments` 均无新同步进来的引用，防止误删新入库邮件共享的同哈希附件（Task 8）。

---

## Phase A：发布阻塞与高危安全加固（P0 + P1）

### Task 1（审计 #1 · P0）：修复 M4 迁移版本号超长与建立长度守卫

**Files:**
- Modify: `backend/alembic/versions/0002_mail_management_and_search_indexes.py:1-16`
- Test: `backend/tests/test_m4_tombstone_and_migration.py`

**Interfaces:**
- Produces:
  - Alembic revision `"0002_m4_mail_mgmt_search"`（长度 24 <= 32，`down_revision = "0001_initial_core_tables"`）
  - 静态迁移守卫单测：扫描 `backend/alembic/versions/*.py`，强制每个迁移的 `revision` 与 `down_revision` 长度均 `<= 32`

- [ ] **Step 1: Write failing test in `backend/tests/test_m4_tombstone_and_migration.py`**

新增 `test_all_alembic_revisions_fit_default_varchar32`：通过 `alembic.script.ScriptDirectory` 遍历全部迁移脚本，断言每个脚本的 `revision` 长度 `<= 32`（且若 `down_revision` 为字符串同样 `<= 32`）。

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_m4_tombstone_and_migration.py::test_all_alembic_revisions_fit_default_varchar32 -v`
Expected: FAIL（`0002_mail_management_and_search_indexes` 长度为 39 > 32）。

- [ ] **Step 3: Shorten `revision` in `0002_mail_management_and_search_indexes.py`**

将 `revision: str = "0002_mail_management_and_search_indexes"` 改为 `revision: str = "0002_m4_mail_mgmt_search"`，同步更新文件顶部 docstring 中的 `Revision ID`，并检查全仓是否还有对旧 revision 字符串的硬编码引用（注：不修改已只读归档的历史设计文档）。

- [ ] **Step 4: Run tests, offline SQL generation, and isolated PostgreSQL 17 online migration check**

Run:
```powershell
backend\.venv\Scripts\pytest.exe backend/tests/test_m4_tombstone_and_migration.py -v
Push-Location backend; .\.venv\Scripts\alembic.exe upgrade head --sql | Out-Null; $ec = $LASTEXITCODE; Pop-Location; exit $ec
```
如本机 Docker 可用，额外在隔离临时 PostgreSQL 17 容器中验证：
1. 空库执行 `alembic upgrade head`，确认 `alembic_version.version_num == '0002_m4_mail_mgmt_search'` 且 4 个 `pg_trgm` GIN 索引生效；
2. 另一空库先 `alembic upgrade 0001_initial_core_tables` 再 `alembic upgrade head`，确认升级路径无报错。

- [ ] **Step 5: Commit Task 1**

```powershell
git add backend/alembic/versions/0002_mail_management_and_search_indexes.py backend/tests/test_m4_tombstone_and_migration.py
git commit -m "fix(migration): 缩短 0002 迁移版本号至 32 字符以内并新增长度守卫测试"
```

---

### Task 2（审计 #2 & #3 · P1 + Redis 延伸）：修复冷启动迁移顺序、收口 Compose 端口与生产库凭据校验

**Files:**
- Modify: `compose.yaml`
- Modify: `backend/app/core/config.py:59-72`
- Modify: `README.md:50-75`
- Test: `backend/tests/test_core_infra.py`

**Interfaces:**
- Produces:
  - `compose.yaml`：
    - 移除 `postgres` 与 `redis` 的默认宿主机公开端口映射（仅通过 Compose 内网互通；如需本地调试可在文档中说明通过 `compose.override.yaml` 绑定 `127.0.0.1`）；
    - 新增一次性前置迁移服务 `migrate`（复用 `backend` 镜像与环境变量，`command: ["alembic", "upgrade", "head"]`，`restart: "no"`，`depends_on: postgres (service_healthy)`）；
    - `backend` 增设 `depends_on: migrate (condition: service_completed_successfully)`，确保建表完成后才启动应用与调度器。
  - `Settings._validate_production_secrets()`：在 `app_env == "production"` 时，除校验 JWT/Fernet 密钥外，额外拒绝 `database_url` 包含默认开发口令 `mailos_dev_password` 或为空口令。

- [ ] **Step 1: Write failing tests in `backend/tests/test_core_infra.py`**

新增：
- `test_production_rejects_default_database_password`: `Settings(app_env="production", jwt_secret_key="x"*40, credentials_master_key=<fresh_fernet>, database_url="postgresql+psycopg://mailos:mailos_dev_password@postgres:5432/mailos", _env_file=None)` 抛出 `ValidationError`；提供非默认强口令的 `database_url` 通过校验。
- `test_production_rejects_missing_database_password`: 无密码 `postgresql+psycopg://mailos@postgres:5432/mailos` 在 `production` 下抛出 `ValidationError`。

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_core_infra.py -k "database_password" -v`
Expected: FAIL（当前 `Settings` 接受默认开发库口令）。

- [ ] **Step 3: Update `backend/app/core/config.py`, `compose.yaml`, and `README.md`**

1. 在 `config.py` 中使用 `sqlalchemy.engine.url.make_url(self.database_url)` 解析密码，生产环境下若为 PostgreSQL 且密码为空或等于 `"mailos_dev_password"` 则抛出明确 `ValueError`。
2. 按上述接口更新 `compose.yaml`（移除 `postgres`/`redis` 公开 `ports`，引入 `migrate` 前置服务与 `service_completed_successfully` 依赖）。
3. 更新 `README.md` 快速开始第 2–3 步：明确 `docker compose up -d --build` 会先执行独立迁移再启动后端，并给出 `init-owner` 命令以及本地调试如需暴露端口时绑定 `127.0.0.1` 的提示。

- [ ] **Step 4: Run tests and Compose config check**

Run:
```powershell
backend\.venv\Scripts\pytest.exe backend/tests/test_core_infra.py -v
docker compose config --quiet
```
Expected: 单测全部 PASS，`docker compose config --quiet` 退出码 0（如 Docker 可用，按 README 在隔离空卷冷启动验证 `migrate -> backend /health -> scheduler` 顺序就绪）。

- [ ] **Step 5: Commit Task 2**

```powershell
git add compose.yaml backend/app/core/config.py README.md backend/tests/test_core_infra.py
git commit -m "fix(deploy): 增加前置迁移服务、收口数据库与 Redis 端口暴露并强化生产库口令校验"
```

---

### Task 3（审计 #5 · P1）：为 QQ SMTP 启用严格 TLS 证书与主机名校验

**Files:**
- Modify: `backend/app/providers/smtp_qq.py:1-15,192-262`
- Test: `backend/tests/test_qq_smtp_provider.py`

**Interfaces:**
- Produces:
  - `QQSmtpProvider.__init__(..., ssl_context: ssl.SSLContext | None = None)`（兼容新增可选参数，默认调用 `ssl.create_default_context()`，开启 `verify_mode=ssl.CERT_REQUIRED` 与 `check_hostname=True`）。
  - `QQSmtpProvider.connect()` 调用 `self._smtp_factory` 时显式传入 `context=self._ssl_context`（若自定义 `smtp_factory` 不接受 `context` 参数？不，统一要求或对默认 `smtplib.SMTP_SSL` 及测试 stub 显式传 `context`，确保测试能断言真实传参）。

- [ ] **Step 1: Write failing tests in `backend/tests/test_qq_smtp_provider.py`**

新增：
- `test_smtp_connect_passes_verified_ssl_context`: 捕获传入 `smtp_factory` 的 `context` 参数，断言 `isinstance(ctx, ssl.SSLContext)`、`ctx.check_hostname is True` 且 `ctx.verify_mode == ssl.CERT_REQUIRED`。
- `test_smtp_rejects_untrusted_certificate_and_hostname_mismatch`: 使用本地自签名临时 TLS socket 服务（线程内监听 `127.0.0.1:0`）调用真实 `QQSmtpProvider(host="127.0.0.1", port=port).connect()`，断言在进入 `login` 前即抛出 `ExternalServiceError(code="smtp_connection_failed")`（并验证授权码未在异常消息中出现）。

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_qq_smtp_provider.py -k "ssl_context or untrusted_certificate" -v`
Expected: FAIL（当前未传递 `context`，`SMTP_SSL` 接受自签名/错主机名证书）。

- [ ] **Step 3: Implement strict TLS context in `backend/app/providers/smtp_qq.py`**

1. 导入 `ssl`，在 `QQSmtpProvider.__init__` 增加 `ssl_context: ssl.SSLContext | None = None`，默认 `self._ssl_context = ssl_context or ssl.create_default_context()`。
2. 在 `connect()` 调用 `self._smtp_factory(host=self.host, port=self.port, timeout=self.timeout_seconds, context=self._ssl_context)`，并确保捕获 `ssl.SSLError`（属 `OSError` 子类，会归入 `smtp_connection_failed` 且释放连接、不暴露凭据）。
3. 同步兼容 `test_qq_smtp_provider.py` 中已有的 Fake factory 签名（接受 `context=None` 或 `**kwargs`）。

- [ ] **Step 4: Run tests to verify pass**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_qq_smtp_provider.py backend/tests/test_approvals_and_send.py -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit Task 3**

```powershell
git add backend/app/providers/smtp_qq.py backend/tests/test_qq_smtp_provider.py
git commit -m "fix(smtp): 为 QQ SMTP_SSL 显式启用默认证书与主机名 TLS 校验"
```

---

### Task 4（审计 #4 · P1 + `UIDPLUS` 前置探测）：收紧 IMAP 远端删信范围，杜绝无参 `EXPUNGE`

**Files:**
- Modify: `backend/app/providers/imap_qq.py:272-301`
- Test: `backend/tests/test_qq_imap_provider.py`

**Interfaces:**
- Produces:
  - `QQImapProvider.move_to_trash(remote_folder: str, uids: list[int]) -> int` 安全执行策略：
    1. 若服务端支持 `MOVE`（`has_capability("MOVE")` 或 `move` 可调用且成功），直接调用 `client.move(clean_uids, trash_folder)`；
    2. 若 `MOVE` 不可用/报 `IMAPClientError`，**先检测** `UIDPLUS` 能力（`has_capability("UIDPLUS")` 且 `callable(getattr(client, "uid_expunge", None))`）；
    3. 仅在具备 `UIDPLUS` 时执行 `client.copy(clean_uids, trash_folder)` -> `client.delete_messages(clean_uids)` -> `client.uid_expunge(clean_uids)`；
    4. 若两者均不可用，**在任何写操作前中止**并抛出 `ExternalServiceError(..., code="imap_safe_move_not_supported", status_code=400)`；**永久移除无参 `client.expunge()` 调用**。

- [ ] **Step 1: Write failing tests in `backend/tests/test_qq_imap_provider.py`**

新增 3 个测试：
- `test_move_to_trash_fallback_uses_uid_expunge_and_preserves_other_deleted_uids`: 模拟 `move` 抛出 `IMAPClientError`、服务端支持 `UIDPLUS` 且文件夹内存在另一封已被标记 `\Deleted` 的非审批邮件 UID 999；断言调用 `uid_expunge([审批UID])` 而**未调用**无参 `expunge()`，UID 999 未被清除。
- `test_move_to_trash_aborts_before_copy_when_neither_move_nor_uidplus_supported`: 模拟 `move` 不可用且无 `UIDPLUS`；断言抛出 `ExternalServiceError(code="imap_safe_move_not_supported")`，且 `copy`、`delete_messages`、`expunge` 调用次数均为 0。
- `test_move_to_trash_direct_move_succeeds_without_fallback`: 模拟 `move` 成功时不触发 `copy`/`uid_expunge`。

- [ ] **Step 2: Run test to verify it fails**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_qq_imap_provider.py -k "move_to_trash" -v`
Expected: FAIL（当前调用无参 `expunge()` 且无 `UIDPLUS` 前置拦截）。

- [ ] **Step 3: Refactor `QQImapProvider.move_to_trash` in `backend/app/providers/imap_qq.py`**

增加内部辅助 `_client_has_capability(client, cap_name: str) -> bool`（兼容 `client.has_capability(cap_name)` 与 Mock 对象），实现上述四步安全策略，彻底移除 `client.expunge()` 调用。

- [ ] **Step 4: Run tests to verify pass**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_qq_imap_provider.py backend/tests/test_m4_delete_approval.py -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit Task 4**

```powershell
git add backend/app/providers/imap_qq.py backend/tests/test_qq_imap_provider.py
git commit -m "fix(imap): 远端删信回退改用 UIDPLUS 前置探测与 uid_expunge，禁止无参 EXPUNGE"
```

---

### Task 5（审计 #6 · P1 + 一次性初始化语义）：封堵 AI 出站默认规则空窗与回收站邮件绕过

**Files:**
- Modify: `backend/app/models/identity.py:44-60`
- Create: `backend/alembic/versions/0003_ai_rule_init_flag.py`（revision `"0003_ai_rule_init_flag"`，长度 22 <= 32，`down_revision = "0002_m4_mail_mgmt_search"`）
- Modify: `backend/app/cli.py:18-70`
- Modify: `backend/app/accounts/service.py:28-122`
- Modify: `backend/app/ai/service.py:119-149,255-315,400-465`
- Test: `backend/tests/test_ai_pipeline.py`, `backend/tests/test_ai_draft.py`, `backend/tests/test_accounts.py`

**Interfaces:**
- Produces:
  - `Workspace.default_ai_rules_initialized: Mapped[bool]`（默认 `False`，迁移中 `server_default=sa.false()`）
  - `ensure_default_filter_rules_initialized(db: Session, *, workspace_id: uuid.UUID) -> int`（位于 `app/ai/service.py`）：若 `workspace.default_ai_rules_initialized` 为 `False`，幂等导入 `DEFAULT_AI_FILTER_RULES` 并将该标志置 `True`；若已为 `True`，直接返回 `0`（不覆盖用户主动清空规则的选择）。
  - `init_owner` 创建新工作区时、以及 `bind_qq_imap_account` 在 `payload.ai_enabled=True` 时调用 `ensure_default_filter_rules_initialized`。
  - `analyze_single_message` 与 `generate_message_reply_draft` 在短事务读取 `MailMessage` 快照时强制检查 `msg.deleted_at is not None`，命中即抛出 `AppError("回收站邮件不可进行云端 AI 分析或拟稿，请先恢复后再操作", code="message_in_trash", status_code=409)`，不触发 LLM；`analyze_messages_batch` 静默跳过 `code == "message_in_trash"`。

- [ ] **Step 1: Write failing tests**

1. `backend/tests/test_ai_pipeline.py`：
   - `test_init_owner_and_bind_account_seed_default_rules_once_without_overriding_user_clear`: 验证新工作区初始化或首次绑定 `ai_enabled=True` 账号后，验证码邮件自动被拦截且 Mock LLM 调用 0 次；若用户随后主动删除所有规则，再次绑定账号或触发分析时**不再**自动补灌默认规则。
   - `test_analyze_single_and_batch_block_trashed_message`: 验证对回收站邮件直接调用 `POST /ai/messages/{id}/analyze` 返回 `409 (message_in_trash)` 且不调用 LLM；批量入队后邮件在分析前被移入回收站时，`analyze_messages_batch` 跳过该邮件且不调用 LLM。
2. `backend/tests/test_ai_draft.py`：
   - `test_draft_reply_rejects_trashed_message`: 对回收站邮件调用 `POST /ai/messages/{id}/draft-reply` 返回 `409 (message_in_trash)` 且不调用 LLM。

- [ ] **Step 2: Run tests to verify they fail**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_ai_pipeline.py backend/tests/test_ai_draft.py -k "seed_default_rules or trashed" -v`
Expected: FAIL。

- [ ] **Step 3: Implement model, migration `0003_ai_rule_init_flag`, one-time seeding, and trash guard**

按上述接口实现，注意 `import_default_filter_rules` 成功执行后也应顺带将 `workspace.default_ai_rules_initialized = True` 落库，防止后续重复触发；确保不引入 `accounts -> ai -> accounts` 循环依赖（`ai/service.py` 仅依赖 `models`，`accounts/service.py` 和 `cli.py` 单向调用 `ensure_default_filter_rules_initialized`）。

- [ ] **Step 4: Run tests and Alembic SQL check**

Run:
```powershell
backend\.venv\Scripts\pytest.exe backend/tests/test_ai_pipeline.py backend/tests/test_ai_draft.py backend/tests/test_accounts.py backend/tests/test_m4_tombstone_and_migration.py -v
Push-Location backend; .\.venv\Scripts\alembic.exe upgrade head --sql | Out-Null; $ec = $LASTEXITCODE; Pop-Location; exit $ec
```
Expected: 全部 PASS。

- [ ] **Step 5: Commit Task 5**

```powershell
git add backend/app/models/identity.py backend/alembic/versions/0003_ai_rule_init_flag.py backend/app/cli.py backend/app/accounts/service.py backend/app/ai/service.py backend/tests/test_ai_pipeline.py backend/tests/test_ai_draft.py
git commit -m "fix(ai): 补齐工作区默认拦截规则一次性初始化与回收站邮件出站拦截"
```

---

### Task 6（审计 #7 · P1 + 防死循环边界）：保护同步增量游标免受不完整拉信响应污染

**Files:**
- Modify: `backend/app/providers/base.py:26-95`
- Modify: `backend/app/providers/imap_qq.py:202-245`
- Modify: `backend/app/sync/service.py:290-318,420-615`
- Test: `backend/tests/test_qq_imap_provider.py`, `backend/tests/test_sync_and_mail.py`

**Interfaces:**
- Produces:
  - `FetchBatchResult(messages: list[FetchedRawMessage], incomplete_uids: tuple[int, ...] = (), missing_uids: tuple[int, ...] = ())`（位于 `app/providers/base.py`）
  - `MailProvider.fetch_messages_peek_detailed(remote_folder: str, uids: list[int]) -> FetchBatchResult`（基类提供默认实现：调用 `self.fetch_messages_peek` 并将未返回的 UID 归入 `missing_uids`，100% 兼容现有子类与测试 Mock）
  - `QQImapProvider.fetch_messages_peek_detailed(...)`：
    - 响应中有该 UID 且正文为合法 `bytes`/`bytearray` -> `messages`
    - 响应中有该 UID 但缺少或非字节 `BODY[]` -> `incomplete_uids`
    - 响应中完全没有该 UID -> `missing_uids`
  - `sync/service.py` 断点续传策略（`resume_state` 兼容扩展 `retry_counts: dict[str, int]`，`MAX_MISSING_UID_RETRIES = 3`）：
    - `incomplete_uids`：不从 `remaining_uids` 丢弃，保留到下一轮重试，且本轮结束后**不推进 `sync_state.uid_next` 越过这些 UID**；
    - `missing_uids`：递增 `retry_counts[str(uid)]`，未达上限时保留重试；达到上限（3 次）后记 warning 并视为远端已删除予以跳过，防止死循环卡死游标。

- [ ] **Step 1: Write failing tests**

1. `backend/tests/test_qq_imap_provider.py`：
   - `test_fetch_messages_peek_detailed_separates_incomplete_and_missing_uids`: 模拟 `fetch` 返回 UID 101（完整）、UID 102（仅含 `FLAGS` 无 `BODY[]`）、UID 103（响应缺失），断言 `messages=[101]`、`incomplete_uids=(102,)`、`missing_uids=(103,)`。
2. `backend/tests/test_sync_and_mail.py`：
   - `test_sync_retains_incomplete_uid_and_recovers_on_next_run_without_duplication`: 首轮拉取 UID 102 返回不完整响应（缺正文），断言首轮结束后 `resume_state["remaining_uids"]` 仍包含 `102`、`uid_next` 未越过 `102`；第二轮返回完整正文后，UID 102 成功入库且整表无重复记录，随后 `uid_next` 正常推进且 `resume_state` 清空。
   - `test_sync_drops_permanently_missing_uid_after_retry_cap`: 模拟某 UID 连续缺失超过上限，断言最终跳过并正常推进 `uid_next`，不死循环。

- [ ] **Step 2: Run tests to verify they fail**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_qq_imap_provider.py backend/tests/test_sync_and_mail.py -k "incomplete or retry_cap" -v`
Expected: FAIL。

- [ ] **Step 3: Implement `FetchBatchResult`, `QQImapProvider.fetch_messages_peek_detailed`, and `sync/service.py` cursor guard**

实现上述区分与断点保留逻辑；注意当本轮存在需延后重试的 UID（保留在 `deferred_uids`）时，不在当前单次同步 `while` 循环里紧接着热自旋死等，而是写回 `sync_state.resume_state` 供下次触发/轮询重试（同时避免将 `sync_state.uid_next` 推过未完成 UID）。

- [ ] **Step 4: Run tests to verify pass**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_qq_imap_provider.py backend/tests/test_sync_and_mail.py backend/tests/test_m4_tombstone_and_migration.py -v`
Expected: 全部 PASS。

- [ ] **Step 5: Commit Task 6**

```powershell
git add backend/app/providers/base.py backend/app/providers/imap_qq.py backend/app/sync/service.py backend/tests/test_qq_imap_provider.py backend/tests/test_sync_and_mail.py
git commit -m "fix(sync): 区分不完整拉信响应与远端缺失邮件，防止漏信并保护增量游标"
```

---

### Task 7（审计 #8 · P1 + 严禁自动重发红线）：审批执行阶段持久化与中断人工核对恢复闭环

**Files:**
- Modify: `backend/app/shared/constants.py:55-61`
- Modify: `backend/app/approvals/schemas.py`
- Modify: `backend/app/approvals/service.py:435-964`
- Modify: `backend/app/approvals/router.py`
- Modify: `backend/app/sync/scheduler.py:25-39`
- Modify: `frontend/apps/web/src/lib/api-client.ts`
- Modify: `frontend/apps/web/src/app/approvals/page.tsx`
- Test: `backend/tests/test_approvals_and_send.py`, `backend/tests/test_m4_delete_approval.py`

**Interfaces:**
- Produces:
  - `APPROVAL_STATUSES` 新增 `"needs_reconciliation"`（`pending`, `approved`, `needs_reconciliation`, `rejected`, `executed`, `failed`）。
  - `Approval.payload["execution"]` 结构化阶段审计：
    - `stage`: `"claimed" | "remote_io_started" | "remote_partial" | "local_cleanup" | "completed" | "failed"`
    - `started_at`: UTC ISO 时间
    - `completed_remote_batches`: `list[dict]`（记录多账号/多文件夹 `delete_mail` 已确认成功的远端批次与数量，部分失败时也落库保留）
  - `recover_stalled_approvals(session_factory, *, stale_after_seconds: int = 300) -> int`：将超时或应用启动时遗留的 `status == "approved"` 审批单原子转为 `status = "needs_reconciliation"`（写入 `error_code = "interrupted_during_execution"`）；在 `SyncSchedulerManager.recover_interrupted_runs()` 启动时以 `stale_after_seconds=0` 调用。**严禁回退为 `pending` 或自动重发。**
  - `POST /approvals/{approval_id}/reconcile`（请求体 `ReconcileApprovalRequest(resolution: Literal["mark_executed", "mark_failed"], note: str | None = None)`）：仅允许处于 `needs_reconciliation` 状态的审批单在人工核实后结案为 `executed` 或 `failed` 并记录 `reconciled_at` 与 `reconcile_note`。
  - 前端 `/approvals` 页：新增“待核对”筛选标签、状态徽章、阶段/部分成功详情展示，以及“确认已完成 / 标记失败”人工结案操作按钮。

- [ ] **Step 1: Write failing backend tests**

1. `backend/tests/test_approvals_and_send.py`：
   - `test_stalled_send_approval_recovers_to_needs_reconciliation_and_never_resends`: 构造卡在 `approved` 状态且阶段为 `remote_io_started` 的发信审批单，执行 `recover_stalled_approvals(..., stale_after_seconds=0)`，断言状态变为 `needs_reconciliation`；此时再次调用 `POST /approvals/{id}/approve` 返回 `409` 且 SMTP 调用次数为 0；随后调用 `POST /approvals/{id}/reconcile` 传入 `mark_executed` / `mark_failed` 可正确结案且严格遵守 `workspace_id` 隔离。
2. `backend/tests/test_m4_delete_approval.py`：
   - `test_delete_approval_records_partial_remote_progress_on_second_folder_failure`: 模拟两批远端文件夹中第一批成功、第二批失败，断言审批单 `failed` 且 `payload["execution"]["completed_remote_batches"]` 保留了第一批已移入数量与文件夹信息。

- [ ] **Step 2: Run tests to verify they fail**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_approvals_and_send.py backend/tests/test_m4_delete_approval.py -k "needs_reconciliation or partial_remote" -v`
Expected: FAIL。

- [ ] **Step 3: Implement backend stage persistence, recovery, reconcile endpoint, and frontend UI**

1. 后端在 `approve_and_execute`、`_execute_send_mail_approval`、`_execute_delete_mail_approval` 中用短事务在外部 I/O 前写入 `stage = "remote_io_started"`，多批次远端移入后实时记录 `completed_remote_batches`，异常时保留该审计数据。
2. 实现 `recover_stalled_approvals` 与 `reconcile_approval` 并在 `scheduler.py` 启动恢复与 `approvals/router.py` 接入。
3. 前端在 `api-client.ts` 新增 `reconcileApproval(approvalId, payload)`，在 `approvals/page.tsx` 增加“待人工核对” Tab、阶段提示与人工结案按钮（带二次确认提示，提醒先查证发件箱/远端垃圾箱）。

- [ ] **Step 4: Run full backend & frontend verification**

Run:
```powershell
backend\.venv\Scripts\pytest.exe -v
Push-Location frontend/apps/web; npm.cmd test; npm.cmd run typecheck; npm.cmd run build; Pop-Location
```
Expected: 全部 PASS。

- [ ] **Step 5: Commit Task 7 & Phase A Gate**

```powershell
git add backend/app/shared/constants.py backend/app/approvals/ backend/app/sync/scheduler.py backend/tests/test_approvals_and_send.py backend/tests/test_m4_delete_approval.py frontend/apps/web/src/lib/api-client.ts frontend/apps/web/src/app/approvals/page.tsx
git commit -m "fix(approvals): 持久化审批执行阶段并补齐中断人工核对恢复闭环"
```

---

## Phase B：体验一致性与性能优化（P2）

### Task 8（审计 #9 · P2）：磁盘清理回执如实反映删盘结果并持久化待清理重试队列

**Files:**
- Modify: `backend/app/models/mail.py`（新增 `StorageCleanupTask` 模型）
- Modify: `backend/app/models/__init__.py`
- Create: `backend/alembic/versions/0004_storage_cleanup_queue.py`（revision `"0004_storage_cleanup_queue"`，长度 26 <= 32，`down_revision = "0003_ai_rule_init_flag"`）
- Modify: `backend/app/approvals/service.py:850-888`
- Modify: `backend/app/sync/scheduler.py`（可选定时重试或暴露 `retry_pending_storage_cleanups`）
- Modify: `frontend/apps/web/src/lib/api-client.ts`, `frontend/apps/web/src/app/approvals/page.tsx:315-325`
- Test: `backend/tests/test_m4_delete_approval.py`

**Interfaces:**
- Produces:
  - `StorageCleanupTask` 表（`storage_cleanup_tasks`：`id`, `workspace_id` CASCADE, `approval_id` nullable SET NULL, `storage_key` String(512), `status` `pending|completed|skipped_referenced`, `attempts`, `last_error`, `created_at`, `updated_at`）。
  - `_execute_delete_mail_approval` 流程调整：
    1. 事务提交删库并写入 `status="executed"`, `purged_files_count=0`, `pending_purge_files_count=len(safe_delete_keys)`；
    2. 在工作区存储锁内逐个执行 `storage.delete(key)`，统计实际成功数 `actually_purged` 与失败键 `failed_keys`；
    3. 补写一次短事务：更新 `Approval.payload["purged_files_count"] = actually_purged`、`pending_purge_files_count = len(failed_keys)`，并为 `failed_keys` 写入 `StorageCleanupTask(status="pending")`；
  - `retry_pending_storage_cleanups(session_factory, *, storage, workspace_id=None, limit=100) -> dict[str, int]`：按工作区加存储协调锁，**重新查询** `MailMessage.raw_mime_storage_key` 与 `Attachment.storage_key` 确认仍为零引用后再删盘；若已被新邮件引用则标记 `skipped_referenced` 绝不删盘。
  - 前端 `approvals/page.tsx` 区分展示：`清理无引用文件 X 个` +（若 `pending_purge_files_count > 0`）`待重试清理 Y 个`。

- [ ] **Step 1: Write failing tests in `backend/tests/test_m4_delete_approval.py`**

新增：
- `test_delete_approval_reports_actual_purged_and_queues_failed_disk_deletes`: 注入对特定 key 抛 `OSError` 的 `StorageBackend`，断言 `purged_files_count` 仅计入实际删除成功数，`pending_purge_files_count` 为失败数，且 `storage_cleanup_tasks` 存在对应 `pending` 记录；修复故障后调用 `retry_pending_storage_cleanups` 成功清理并标记 `completed`。
- `test_retry_cleanup_skips_key_re_referenced_by_new_message`: 若待清理队列中的共享附件 `storage_key` 在重试前被另一封新邮件再次引用，断言重试将其标记为 `skipped_referenced` 且磁盘文件仍可读。

- [ ] **Step 2: Run tests to verify they fail**

Run: `backend\.venv\Scripts\pytest.exe backend/tests/test_m4_delete_approval.py -k "failed_disk_deletes or re_referenced" -v`
Expected: FAIL。

- [ ] **Step 3: Implement `StorageCleanupTask`, migration `0004`, actual receipt update, retry service, and frontend display**

按上述接口实现并保证迁移通过 `test_all_alembic_revisions_fit_default_varchar32` 与 `alembic upgrade head --sql`。

- [ ] **Step 4: Run backend & frontend checks**

Run:
```powershell
backend\.venv\Scripts\pytest.exe backend/tests/test_m4_delete_approval.py backend/tests/test_m4_tombstone_and_migration.py -v
Push-Location backend; .\.venv\Scripts\alembic.exe upgrade head --sql | Out-Null; $ec = $LASTEXITCODE; Pop-Location; exit $ec
Push-Location frontend/apps/web; npm.cmd run typecheck; Pop-Location
```
Expected: 全部 PASS。

- [ ] **Step 5: Commit Task 8**

```powershell
git add backend/app/models/ backend/alembic/versions/0004_storage_cleanup_queue.py backend/app/approvals/service.py backend/app/sync/scheduler.py backend/tests/test_m4_delete_approval.py frontend/apps/web/src/lib/api-client.ts frontend/apps/web/src/app/approvals/page.tsx
git commit -m "fix(approvals): 如实回写删盘清理回执并持久化零引用重试清理队列"
```

---

### Task 9（审计 #10 · P2 + `handleReanalyze` 同类竞态）：消除前端异步回调旧闭包覆盖当前视图

**Files:**
- Modify: `frontend/apps/web/src/app/page.tsx:157-260,352-392,450-492`
- Modify: `frontend/apps/web/src/lib/format.ts`（如需抽离可测的视图刷新归属辅助函数）
- Test: `frontend/apps/web/src/lib/__tests__/format.test.ts`（或现有测试文件目录，按 `package.json` `npm test` 实际脚本放置）

**Interfaces:**
- Produces:
  - `InboxHomePage` 新增 `listRefreshNonce` 状态（或 `loadMessagesRef` 始终指向最新 `loadMessages` + `activeViewKeyRef` 记录当前视图筛选签名）：
    - `handleBatchAction`、`handleReanalyze`、同步完成轮询回调、删除审批完成回调不再直接调用闭包捕获的旧 `loadMessages()`，而是触发 `requestLatestListRefresh()`（递增 `listRefreshNonce` 让依赖当前全部筛选状态的 `useEffect` 按最新条件刷新）；
    - `handleBatchAction` 完成后仅在当前视图仍与发起时一致（或目标仍在当前展示中）时执行本地状态清理，绝不将旧视图列表覆盖到新视图。

- [ ] **Step 1: Write failing frontend unit test**

为刷新归属判定逻辑 / `LatestRequestGate` 结合延迟回调场景编写单元测试：模拟视图 A 发起异步批量请求 -> 期间切换到视图 B 并加载完成 -> 视图 A 批量回调返回时，仅允许触发按视图 B 参数的刷新，且旧视图响应被丢弃。

- [ ] **Step 2: Run frontend test to verify it fails**

Run: `Push-Location frontend/apps/web; npm.cmd test; Pop-Location`
Expected: 新增用例 FAIL。

- [ ] **Step 3: Refactor `frontend/apps/web/src/app/page.tsx` refresh callbacks**

1. 引入 `listRefreshNonce`（纳入列表加载 `useEffect` 依赖）与 `viewSignatureRef`（由 `selectedAccountId | quickFilter | aiFilter | appliedQuery | advancedFilters | page` 组合）。
2. 将 `handleBatchAction`、`handleReanalyze`（`aiFilter !== "all"` 分支）、同步轮询结束及删除审批回调全部改为调用 `setListRefreshNonce((n) => n + 1)`；并保护 `handleBatchAction` 中 `setSelectedIds([])` 仅在视图未切换时清空，避免误清空用户已在新视图勾选的邮件。

- [ ] **Step 4: Run frontend test, typecheck, and build**

Run:
```powershell
Push-Location frontend/apps/web; npm.cmd test; npm.cmd run typecheck; npm.cmd run build; Pop-Location
```
Expected: 全部 PASS。

- [ ] **Step 5: Commit Task 9**

```powershell
git add frontend/apps/web/src/
git commit -m "fix(web): 批量操作与重分析回调改按当前筛选条件刷新，消除旧闭包覆盖视图竞态"
```

---

### Task 10（审计 #11 · P2）：按页统计附件优化与 PostgreSQL 17 代表性数据量检索压测

**Files:**
- Modify: `backend/app/mail/service.py:137-205`
- Create: `backend/scripts/bench_mail_search_pg17.py`
- Test: `backend/tests/test_m4_mail_search_and_batch.py`

**Interfaces:**
- Produces:
  - `list_mail_messages()` 改为两步查询避免全工作区附件全量 `GROUP BY`：
    1. 先分页查出当前页的 `(MailMessage, AIAnalysis)`（至多 `page_size <= 100` 行）；
    2. 仅在当前页非空时，执行一次按当前页 `message_id IN (...)` 限定的附件计数分组查询（`WHERE Attachment.workspace_id == workspace_id AND Attachment.message_id.in_(page_msg_ids) GROUP BY Attachment.message_id`）并回填 `attachment_count`。
  - `backend/scripts/bench_mail_search_pg17.py`：面向隔离 PostgreSQL 17 数据库的合成数据压测脚本（支持配置 `--count 20000`），输出常规分页、中文 2 字短词（如 `发票`）、中文 3 字以上词（如 `报销单`）、多条件组合筛选、深分页的 `EXPLAIN (ANALYZE, BUFFERS)` 与耗时摘要。

- [ ] **Step 1: Write regression test in `backend/tests/test_m4_mail_search_and_batch.py`**

新增 `test_list_mail_messages_page_attachment_counts_accurate_across_pages`：验证含多封带附件/无附件邮件、多页分页与空页场景下，`attachment_count` 返回准确且严格按 `workspace_id` 隔离（不混入其他工作区附件计数）。

- [ ] **Step 2: Implement page-scoped attachment counting in `backend/app/mail/service.py` and add PG17 benchmark script**

按上述接口改造 `list_mail_messages()`，编写 `backend/scripts/bench_mail_search_pg17.py`（仅操作命令行显式传入的隔离测试数据库 URL，不默认触碰生产库）。

- [ ] **Step 3: Run backend tests and (when PG17 container is available) record benchmark report**

Run:
```powershell
backend\.venv\Scripts\pytest.exe backend/tests/test_m4_mail_search_and_batch.py -v
backend\.venv\Scripts\pytest.exe -v
```
如本机 Docker/PG17 可用，在隔离测试库运行 `bench_mail_search_pg17.py`，根据实测 `EXPLAIN ANALYZE` 决定是否需要在 M5 阶段进一步调整精确 `COUNT(*)` 策略或中文短词索引方案，并将结论补充到进度文档。

- [ ] **Step 4: Commit Task 10**

```powershell
git add backend/app/mail/service.py backend/scripts/bench_mail_search_pg17.py backend/tests/test_m4_mail_search_and_batch.py
git commit -m "perf(mail): 列表附件计数改为按页聚合查询并新增 PG17 检索基准压测脚本"
```

---

## 收尾与整体验收清单

- [ ] 全量后端单测：`backend\.venv\Scripts\pytest.exe -v`
- [ ] 全量迁移静态检查：`Push-Location backend; .\.venv\Scripts\alembic.exe upgrade head --sql | Out-Null; Pop-Location`
- [ ] Compose 静态配置检查：`docker compose config --quiet`
- [ ] 全量前端验证：`npm.cmd test`、`npm.cmd run typecheck`、`npm.cmd run build`
- [ ] 隔离 PostgreSQL 17 实测验证：空库迁移、`0001 -> head` 升级、冷启动顺序、`pg_trgm` 检索压测
- [ ] 同步更新 [`docs/development-progress.md`](../../development-progress.md) 与 [`docs/engineering-audit-m0-m4-2026-11-27.md`](../../engineering-audit-m0-m4-2026-11-27.md) 整改状态
