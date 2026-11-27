# Personal AI Mail OS 二阶段工程设计与架构演进文档（v0.3）

> **基线引用（只读）**：[`docs/engineering-design-v0.2.md`](./engineering-design-v0.2.md) ｜ **工程约束**：[`docs/architecture-constraints.md`](./architecture-constraints.md) ｜ **进度跟踪**：[`docs/development-progress.md`](./development-progress.md)
>
> **版本**：v0.3（Phase 2 / M4~M6）  
> **日期**：2026-11-27（追加准实时收信方案 1）  
> **定位**：在一阶段（M0~M3：QQ 邮箱同步、云端 AI 整理与敏感拦截、SMTP 审批发信）闭环基础上，演进为**高效邮件管理与检索 + 多账户统一收件箱与准实时收信 + Gmail 接入**的二阶段完整架构。

---

## 一、 二阶段目标、范围与核心决策

### 1. 业务目标
1. **高效邮件管理、快速查询与安全删除（M4）**：升级中英文联合检索性能与筛选能力，补齐批量管理、本地回收站（软删除防同步复活）以及符合安全红线的永久删除审批闭环（`delete_mail`）。
2. **多账户统一管理、准实时收信与多用户登录扩展（M5）**：以**单工作区绑定多邮箱账号（多 QQ + 多 Gmail 聚合收件箱）**为核心完善多账号体验；同步落地**准实时收信（1 分钟高频增量轮询 + 前端 SSE 实时推送）**；兼容扩展**多系统用户注册/登录与工作区切换**能力。
3. **谷歌邮箱（Gmail）接入与协议层演进（M6）**：在不破坏现有 QQ 邮箱协议与数据契约的前提下，演进 `MailProvider` / `MailSender` 与凭据体系，采用**渐进双轨架构**（优先落地 Gmail App Password IMAP/SMTP，同时完整预留 Google OAuth 2.0 + Gmail REST API 与出站代理支持）。

### 2. 非目标（二阶段暂不做）
- 不引入独立外部搜索引擎（Elasticsearch / Meilisearch）或向量检索（pgvector），避免增加运维复杂度与破坏 `workspace_id` 事务一致性。
- 不改变一阶段安全红线：敏感邮件本地前置拦截、发信与永久删信人工二次确认、附件二进制不自动上传云端 LLM。
- 暂不做 HTML 富文本邮件清洗渲染、IMAP IDLE 长连接与 Gmail Pub/Sub 公网 Webhook，以及桌面/移动端原生客户端（保持响应式 Next.js Web）。

### 3. 架构默认策略（开工前可按需微调）

| 决策项 | 本设计默认推荐策略 | 可切换/扩展项 |
| :--- | :--- | :--- |
| **多账户语义（M5）** | **优先 M5.1 单用户多邮箱聚合**（同一工作区绑定多个 QQ/Gmail 账号并统一收发）；**同步预留 M5.2 多用户注册与切换**（受 `AUTH_ALLOW_SELF_REGISTER` 开关控制，默认关闭防公网滥用） | 若需开放多人使用，仅需开启配置并启用 M5.2 路由与前端入口 |
| **收信实时性（M5，已定案）** | **方案 1：后端 1 分钟轻量增量轮询 + 前端 SSE 实时推送 + 标签页切回自动刷新**（新邮件入库与 AI 整理完成即推前端自动刷新，不挑 QQ/Gmail 且无需公网回调） | 后续若有秒级验证码收信强诉求，可在协议层按需追加 IMAP IDLE |
| **Gmail 接入路线（M6）** | **双轨渐进（先 M6.1 后 M6.2）**：M6.1 复用 IMAP/SMTP + 16 位应用专用密码快速落地；M6.2 按需启用 Google OAuth 2.0 + Gmail REST API（支持 HTTP 代理与 `historyId` 增量） | 若已备好 Google Cloud OAuth 凭据且需走 HTTP 代理，可直接实施 M6.2 |
| **删除远端联动（M4）** | **软删除仅本地回收站**（写 `deleted_at`，绝不动远端）；**永久删除走 `approvals` 二次确认**，默认彻底清理本地记录与无引用磁盘文件，支持在审批单中显式勾选 `sync_remote_trash=true` 联动移入远端垃圾箱 | 如坚持绝对只读远端，可保持默认 `sync_remote_trash=false` |

---

## 二、 二阶段目标架构演进

### 1. 整体架构图

```mermaid
%%{init: {
  "flowchart": {
    "nodeSpacing": 14,
    "rankSpacing": 18,
    "padding": 5,
    "curve": "basis"
  }
}}%%
flowchart LR
    Web["Next.js Web（多账号聚合 / 回收站 / Ctrl+K 检索 / SSE 实时刷新 / 审批确认）"] -->|HTTPS + Bearer JWT + X-Workspace-Id| API["FastAPI 模块化单体"]
    Events -.->|"SSE 事件流（仅推送元数据，无正文）"| Web

    subgraph Core["FastAPI 业务域（backend/app/）"]
        Auth["auth（JWT / 多用户可选扩展 / 工作区校验）"]
        Accounts["accounts（多邮箱绑定 / 别名色标 / 凭据封装）"]
        Mail["mail（pg_trgm 快速检索 / 批量管理 / 回收站 / 统计）"]
        Approvals["approvals（send_mail & delete_mail CAS 审批机）"]
        Sync["sync（1 分钟高频轮询 / 墓碑防复活 / 断点续传）"]
        AI["ai（本地敏感拦截 / 云端 LLM / 拟稿）"]
        Events["events（按 workspace_id 隔离的 SSE 事件广播）"]
        Providers["providers（MailProvider & MailSender 抽象工厂）"]
    end

    API --> Auth
    API --> Accounts
    API --> Mail
    API --> Approvals
    API --> Sync
    API --> AI
    API --> Events
    Sync --> Events
    AI --> Events
    Accounts --> Providers
    Sync --> Providers
    Approvals --> Providers

    subgraph Ext["外部邮箱协议与网络"]
        QQ["QQ 邮箱（IMAP:993 / SMTP:465）"]
        GmailImap["Gmail IMAP/SMTP（App Password）"]
        GmailApi["Gmail REST API + OAuth2（支持 HTTP 代理）"]
    end

    Providers --> QQ
    Providers --> GmailImap
    Providers --> GmailApi

    subgraph Store["持久化层"]
        PG["PostgreSQL 17（业务表 + pg_trgm GIN 索引 + 墓碑表）"]
        Disk["LocalDiskStorage（zstd .eml + 引用计数安全清理附件）"]
        Redis["Redis 7（OAuth state / 短期缓存）"]
    end

    Core --> PG
    Core --> Disk
    Core --> Redis
```

### 2. 邮件删除与防复活状态机

```mermaid
%%{init: {
  "flowchart": {
    "nodeSpacing": 14,
    "rankSpacing": 18,
    "padding": 5,
    "curve": "basis"
  }
}}%%
flowchart TD
    Active["正常邮件（deleted_at IS NULL）"] -->|"单封/批量移入回收站（无远端副作用）"| Trash["回收站（deleted_at IS NOT NULL）"]
    Trash -->|"一键恢复"| Active
    Trash -->|"提交永久删除审批（POST /approvals/delete-mail）"| Pending["审批单 pending（含 idempotency_key 与指纹）"]
    Pending -->|"人工驳回（reject）"| Rejected["审批单 rejected（邮件仍保留在回收站）"]
    Pending -->|"人工二次确认（approve）"| Approved["原子 CAS：pending -> approved"]
    Approved -->|"可选：无事务调用远端 move_to_trash"| Remote{"是否勾选 sync_remote_trash?"}
    Remote -->|"是"| RemoteTrash["调用 Provider 移入远端垃圾箱"]
    Remote -->|"否"| LocalPurge["写入 mail_deletion_tombstones 墓碑 + 删除 DB 行"]
    RemoteTrash --> LocalPurge
    LocalPurge --> DiskClean["清理 .eml 并仅清理无引用附件文件"]
    DiskClean --> Executed["审批单 executed"]
    RemoteTrash -.->|"远端超时/失败"| Failed["审批单 failed（保留本地记录可重试）"]
```

---

## 三、 数据库增量迁移设计（Alembic）

保持严格遵循 PostgreSQL 17 物理外键、UUID 主键、`workspace_id` 隔离与 `timestamptz`（UTC）规范；所有新迁移均在 `0001_initial_core_tables` 之后按里程碑顺序线性演进，且在 SQLite 单元测试环境下通过方言判断安全跳过 PostgreSQL 专属扩展/GIN 语句。

### 1. M4 迁移：`0002_mail_management_and_search_indexes.py`
- **`mail_messages` 新增字段与索引**：
  - `deleted_at: Mapped[datetime | None]`（`DateTime(timezone=True)`, `nullable=True`, `index=True`）：软删除时间戳，`NULL` 表示正常邮件，非 `NULL` 表示位于回收站。
  - `deleted_reason: Mapped[str | None]`（`String(64)`, `nullable=True`）：软删除来源标记（如 `user_trash`）。
  - 复合索引：
    - `ix_mail_messages_ws_del_recv`：`(workspace_id, deleted_at, received_at DESC)`，加速默认收件箱与回收站分页查询。
    - `ix_mail_messages_ws_acc_del_recv`：`(workspace_id, account_id, deleted_at, received_at DESC)`，加速单账号筛选。
- **新增表 `mail_deletion_tombstones`（防永久删除后同步复活）**：
  - 字段：`id (UUID PK)`、`workspace_id (FK -> workspaces.id CASCADE)`、`account_id (FK -> email_accounts.id CASCADE)`、`remote_key (String(255))`、`internet_message_id (String(512), nullable=True)`、`deleted_at (timestamptz)`。
  - 唯一约束：`UniqueConstraint("account_id", "remote_key", name="uq_tombstone_account_remote_key")`。
  - 作用：当邮件被永久物理删除且未同步清除远端邮箱时，同步引擎入库前检查墓碑表，避免下次全量/对账同步把已删除邮件重新拉回。
- **PostgreSQL `pg_trgm` 检索索引（仅 `postgresql` 方言执行）**：
  - `CREATE EXTENSION IF NOT EXISTS pg_trgm;`
  - 在 `mail_messages` 创建 GIN 索引：`subject`、`sender`、`body_text`（使用 `gin_trgm_ops`）。
  - 在 `ai_analyses` 创建 GIN 索引：`summary`（使用 `gin_trgm_ops`）。

### 2. M5 迁移：`0003_multi_account_metadata.py`
- **`email_accounts` 新增可选展示字段（全量向后兼容）**：
  - `display_name: Mapped[str | None]`（`String(120)`, `nullable=True`）：用户自定义账号别名（如“工作 QQ”“主力 Gmail”）。
  - `color_tag: Mapped[str | None]`（`String(32)`, `nullable=True`）：聚合收件箱中的账号徽章色标（预定义安全色值枚举）。
  - `is_default_sender: Mapped[bool]`（`Boolean`, `default=False`, `server_default=false`, `nullable=False`）：写信默认发件账号标记（服务层保证单工作区最多 1 个默认发件账号）。

### 3. M6 迁移：`0004_gmail_provider_and_credentials.py`
- **`account_credentials` 兼容性扩展**：
  - `credential_format: Mapped[str]`（`String(32)`, `default="raw_secret"`, `server_default="raw_secret"`, `nullable=False`）：区分单密钥字符串（`raw_secret`）与加密 JSON 令牌包（`oauth2_json`）。
  - `token_expires_at: Mapped[datetime | None]`（`DateTime(timezone=True)`, `nullable=True`）：仅 OAuth2 场景记录访问令牌过期时间，辅助提前刷新，不暴露任何敏感内容。
- **`sync_states` 兼容性扩展**：
  - `remote_cursor: Mapped[str | None]`（`String(255)`, `nullable=True`）：为 Gmail REST API 的 `historyId` 等非数字游标预留，不影响现有 IMAP `uid_validity` / `uid_next`。

---

## 四、 核心模块详细设计与接口契约

### 模块 M4：高效检索、批量管理与永久删除审批闭环

#### 1. 检索与筛选增强（兼容扩展 `GET /mail/messages`）
在保留所有既有查询参数（`account_id`、`folder_id`、`is_read`、`is_starred`、`ai_category`、`ai_status`、`q`、`page`、`page_size`）及其默认行为不变的前提下，新增以下可选参数：

| 参数 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `only_deleted` | `bool` | `false` | `true` 时仅查询回收站邮件（`deleted_at IS NOT NULL`）；默认仅查正常邮件（`deleted_at IS NULL`） |
| `include_deleted` | `bool` | `false` | 仅当 `only_deleted=false` 且需全局检索含回收站时生效 |
| `sender` | `str \| None` | `None` | 发件人专项模糊过滤（支持邮箱或展示名） |
| `has_attachment` | `bool \| None` | `None` | 按是否存在附件过滤（`EXISTS` 子查询，避免行数放大） |
| `date_from` / `date_to` | `datetime \| None` | `None` | 按 `received_at` UTC 区间筛选（前端传 ISO-8601 带时区） |
| `search_scope` | `Literal["all","subject","sender","body","ai"]` | `"all"` | 控制关键词 `q` 的匹配字段；`all` 覆盖 `subject`、`sender`、`body_text` 与 `ai_analyses.summary` |
| `sort_by` | `Literal["received_at_desc","received_at_asc"]` | `"received_at_desc"` | 排序方式 |

- **多词查询规则**：将 `q` 按空白拆分为最多 5 个关键词（防超长输入放大查询），词间采用 **AND** 逻辑，单词内按 `search_scope` 采用 **OR** + 转义 `ILIKE`（命中 PostgreSQL `pg_trgm` GIN 索引）。
- **单封详情兼容**：`GET /mail/messages/{message_id}` 返回体新增 `deleted_at: datetime | None`（兼容旧前端忽略未知字段），允许查看回收站中邮件详情以便核对后再决定恢复或永久删除。

#### 2. 批量管理与统计接口
- **`POST /mail/messages/batch`**：
  - 请求体：`{"message_ids": ["uuid", ...], "action": "mark_read | mark_unread | star | unstar | move_to_trash | restore_from_trash"}`
  - 校验：`1 <= len(message_ids) <= 100`；SQL 严格限定 `workspace_id == workspace.id` 且 `id IN (...)`，不存在或跨工作区的 ID 绝不报错泄露也不越权操作。
  - 返回：`{"action": "...", "affected_count": N, "requested_count": M}`。
  - 幂等性：重复 `move_to_trash` 不覆盖首次 `deleted_at`；重复 `restore_from_trash` 将 `deleted_at` 置 `NULL`。
- **`GET /mail/stats`**：
  - 返回当前工作区的轻量统计：正常邮件总数、未读数、星标数、回收站数量、按 `account_id` 分组的未读/总数，以及按 `ai_category` 分组计数，减少前端侧边栏多次列表请求。

#### 3. 永久删除人工审批闭环（`delete_mail`）
严格沿用 M3 的安全架构，复用 `approvals` 表与原子 CAS 流程：
- **创建删除审批单**：`POST /approvals/delete-mail`
  - 请求体：
    ```json
    {
      "message_ids": ["uuid-1", "uuid-2"],
      "sync_remote_trash": false,
      "idempotency_key": "client-uuid"
    }
    ```
  - 校验与摘要快照：
    - `1 <= len(message_ids) <= 50`；全部 `message_ids` 必须归属当前 `workspace_id`（建议要求已处于回收站，或允许显式单封直删并在审批快照中标明来源）。
    - 在 `approval.payload` 中固化待删邮件摘要清单（`id`、`account_id`、`account_email`、`subject`、`sender`、`received_at`、`remote_key`、`folder_remote_id`），用于前端二次确认弹窗与后续审计回溯（即使邮件已物理删除，审批审计页依然可见删了什么）。
    - 复用 `_make_scoped_idempotency_key` 与 `_compute_payload_fingerprint` 防止同键篡改载荷。
- **审批执行分发**：复用现有 `POST /approvals/{approval_id}/approve` 与 `POST /approvals/{approval_id}/reject`
  - 在 `approvals/service.py` 中根据 `approval.action_type` 路由到 `_execute_send_mail_approval` 或 `_execute_delete_mail_approval`（保持 `send_mail` 原有逻辑与返回结构 100% 不变）。
  - 执行顺序（严格遵循短事务原则）：
    1. 短事务原子 CAS：`pending -> approved`；读取所需账号凭据与待删邮件元数据后释放事务。
    2. 若 `sync_remote_trash=true`：在无数据库事务状态下，按 `account_id` 分组调用 `MailProvider.move_to_trash(...)`；若外部调用失败，短事务更新审批单为 `failed` 并保留本地数据，允许用户重试。
    3. 短事务数据库清理：写入 `mail_deletion_tombstones`（`ON CONFLICT DO NOTHING` 幂等）；收集待删邮件的 `raw_mime_storage_key` 与关联 `attachments.storage_key`；删除 `mail_messages` 行（级联删除 `attachments`、`ai_analyses`）；查询每个待删 `storage_key` 是否仍被其他 `attachments` 行引用，仅筛选出**零引用**的磁盘键列表；提交事务并将审批单标记为 `executed`。
    4. 事务提交后清理本地磁盘文件（`StorageBackend.delete(key)`，单文件删除失败记告警日志但不回滚已完成的逻辑删除）。
- **同步引擎防复活改造（`sync/service.py`）**：
  - 在写入新同步邮件前，除检查现有 `mail_messages(account_id, remote_key)`（注意：**不加 `deleted_at IS NULL` 过滤**，因此回收站中的邮件天然不会重复入库）外，额外批量查询 `mail_deletion_tombstones(account_id, remote_key)`，命中墓碑直接跳过。

---

### 模块 M5：多账户管理与登录体系升级

#### 1. M5.1 单工作区多邮箱聚合体验（核心必做）
- **后端接口**：
  - `PATCH /accounts/{account_id}`：更新 `display_name`、`color_tag`、`ai_enabled`、`is_default_sender`（若设为 `true`，同事务将当前工作区其他账号的 `is_default_sender` 置为 `false`）。
  - `POST /sync/trigger-all`：遍历当前工作区所有 `connection_status == "connected"` 的邮箱账号，跳过已有 `pending/running` 同步任务的账号，为其余账号创建 `SyncRun` 并后台提交同步，返回 `{"triggered": [...], "skipped": [...]}`。
  - `GET /mail/messages` 列表项 `MailMessageListItemOut` 新增可选展示字段 `account_email`、`account_display_name`、`account_color_tag`、`account_provider`、`deleted_at`（兼容扩展），方便聚合收件箱直接渲染账号徽章。
- **前端体验升级（沿用 Floating Glass 光暗双模式视觉）**：
  - 左侧导航岛清晰分层：**全局视图**（全部收件箱 / 未读 / 星标 / 回收站）+ **AI 分类筛选** + **我的邮箱账号列表**（带 QQ/Gmail 标识、色标圆点、未读计数、单账号同步图标与“全部同步”按钮）。
  - 聚合收件箱每封邮件卡片展示所属账号微型色标胶囊；点击“写信”默认选用 `is_default_sender` 账号（若当前处于单账号视角则优先该账号）；点击“回复”自动锁定原邮件所属账号并允许手动切换。

#### 2. M5.2 多系统用户登录与工作区切换（兼容扩展）
- **配置项（`core/config.py`）**：
  - `auth_allow_self_register: bool = False`（个人自部署默认关闭，防止公网任意注册；需要多人使用时在 `.env` 设为 `true`）。
- **后端接口（`auth/router.py`）**：
  - `GET /auth/capabilities`（公开只读）：返回 `{"self_register_enabled": bool}`，供登录页决定是否展示“注册新账号”标签。
  - `POST /auth/register`：仅当 `auth_allow_self_register=True` 时开放（否则返回 `403`）；校验邮箱唯一性与密码强度（>=8 位），原子创建 `User` + 专属 `Workspace` + `WorkspaceMember(role="owner")` 并签发 JWT。
  - `POST /auth/change-password`：校验当前登录用户旧密码后更新 bcrypt 哈希。
  - CLI 扩展：`python -m app.cli create-user --email ... --password ... --workspace-name ...`，便于管理员在关闭自注册时离线添加家人/团队成员账号。
- **前端多用户与工作区切换**：
  - `apiClient` 支持读取并持久化当前选中的 `workspaceId`，所有请求自动附带 `X-Workspace-Id`（后端 `get_current_workspace` 已完整支持 fail-closed 校验）；
  - 顶栏用户菜单展示当前用户邮箱、工作区切换器（若用户属于多个工作区）、修改密码弹窗与退出登录。

#### 3. M5.3 准实时收信与前端事件推送（方案 1：高频轮询 + SSE，已定案）
为解决当前“后端 5 分钟轮询 + 前端无自动推送”导致的收信延迟问题，采用低运维、跨服务商（QQ 邮箱 / Gmail 通用）且稳定性最高的**方案 1**：

```mermaid
%%{init: {
  "flowchart": {
    "nodeSpacing": 14,
    "rankSpacing": 18,
    "padding": 5,
    "curve": "basis"
  }
}}%%
flowchart LR
    Sched["APScheduler（每 1 分钟轻量增量探测）"] -->|"无新邮件：仅查 UIDNEXT/historyId 即返回"| SyncSvc["sync/service.py"]
    SyncSvc -->|"有新邮件：落盘入库后广播 mail.synced"| Bus["WorkspaceEventBus（按 workspace_id 隔离）"]
    AISvc["ai/service.py（分析完成后广播 ai.analyzed）"] --> Bus
    Bus -->|"SSE 文本流 + 25s 心跳"| SSE["GET /events/stream（无 DB 事务）"]
    SSE -->|"fetch ReadableStream（带 Bearer JWT + X-Workspace-Id）"| Web["Next.js 收件箱（500ms 防抖静默刷新 + 新邮件轻提示）"]
    Vis["标签页切回 visibilitychange"] -->|">30s 自动兜底刷新"| Web
```

- **后端高频轻量增量轮询（`core/config.py` & `sync/scheduler.py`）**：
  - 将 [`compose.yaml`](../compose.yaml) 与 [`.env.example`](../.env.example) 的默认轮询间隔调整为 `SYNC_INTERVAL_MINUTES=1`（同时支持可选配置 `SYNC_INTERVAL_SECONDS: int | None = None`，最小不低于 30 秒，防止过于频繁触发 QQ/Gmail 限流）；保留 `SYNC_SCHEDULER_ENABLED` 代码级默认 `False`（单元测试安全）与 Compose/生产默认 `true`。
  - 调度任务保持 `max_instances=1`、`coalesce=True` 与按 `account_id` 独立同步锁；无新邮件时仅执行轻量的 `UIDNEXT` / `historyId` 探测即迅速释放连接，避免资源浪费。
- **后端工作区隔离事件总线与 SSE 接口（`core/events.py` + `events` 路由）**：
  - **接口**：`GET /events/stream`（`text/event-stream`，需经过标准 `get_current_workspace` 鉴权）。
  - **关键鉴权安全设计**：浏览器原生 `EventSource` 不支持自定义 `Authorization` 请求头，**严禁将 JWT `access_token` 拼接到 URL 查询参数中**（防代理/访问日志泄露）。前端统一通过 `fetch` + `ReadableStream` 携带 `Authorization: Bearer <token>` 与 `X-Workspace-Id` 读取 SSE 流，无缝复用现有 `apiClient` 的 `401` 自动刷新令牌逻辑。
  - **严格生命周期与短事务约束**：
    - `get_current_workspace` 鉴权通过后，在进入长连接 `StreamingResponse` 异步生成器前**立即释放数据库会话**，SSE 挂起期间绝不占用任何数据库连接池槽位。
    - 每个客户端连接在内存中注册到 `workspace_id` 对应的有界 `asyncio.Queue`（如 `maxsize=64`，满队丢弃旧事件防慢消费者撑爆内存）；连接断开或取消时在 `finally` 中必然反注册清理。
    - 每 25 秒输出一次 SSE 心跳注释 `: ping\n\n`，防止浏览器或反向代理切断空闲长连接（响应头附带 `Cache-Control: no-cache`、`X-Accel-Buffering: no`）。
  - **事件契约（仅传元数据，零敏感内容）**：
    - `mail.synced`：`{"account_id": "...", "run_id": "...", "saved_count": 2, "timestamp": "..."}`
    - `ai.analyzed`：`{"message_id": "...", "status": "completed|blocked_by_rule|failed", "category": "工作", "timestamp": "..."}`
    - `sync.status`：`{"account_id": "...", "run_id": "...", "status": "running|completed|failed", "progress": {...}, "timestamp": "..."}`
    - 严禁在事件载荷中携带邮件正文、发件人敏感片段、主题敏感片段、授权码或 Token。
- **前端准实时接收与容错（`frontend/apps/web`）**：
  - 封装统一 `subscribeWorkspaceEvents` 客户端（基于 `fetch` 流式解析 SSE `event:` / `data:` 帧），支持 `AbortController` 页面卸载即断连、遇 `401` 刷新令牌后重连、网络异常按指数退避重连（`1s -> 2s -> 5s -> 最大 30s`）。
  - 收到 `mail.synced`（`saved_count > 0`）时，以 500ms 防抖静默刷新邮件列表与 `GET /mail/stats` 未读计数，并在顶部展示可关闭轻提示（如“刚刚收到 2 封新邮件”），**不打断用户当前正在阅读的详情或写信草稿**。
  - 收到 `ai.analyzed` 时局部刷新列表与详情中对应邮件的 AI 分类/摘要/待办。
  - 监听 `document.visibilitychange`：当用户切回标签页且距离上次刷新超过 30 秒时自动静默刷新一次，兜底电脑休眠唤醒或短时断网场景。

---

### 模块 M6：Gmail 接入与多服务商协议层演进

#### 1. 协议抽象与工厂演进（向后兼容）
- **提取通用协议基类**：
  - `backend/app/providers/imap_base.py`：`GenericImapProvider(MailProvider)`，封装 `imapclient` 连接、SSL/超时、Modified UTF-7 解码、`BODY.PEEK[]` 分批拉取、以及新增可选能力 `move_to_trash(remote_folder, uids, trash_folder)`。
  - `backend/app/providers/smtp_base.py`：`GenericSmtpProvider(MailSender)`，复用现有的严格 RFC 5322 地址校验、CRLF/Unicode 头注入防护与 MIME 组装函数（`build_mime_email` 抽至公共模块或 `smtp_base.py`，并在 `smtp_qq.py` 保留 re-export 以兼容现有导入与测试）。
  - `QQImapProvider` / `QQSmtpProvider` 与新增的 `GmailImapProvider` / `GmailSmtpProvider` 均继承基类，仅配置各自默认主机、端口、文件夹识别策略与友好错误文案。
- **凭据抽象封装（`providers/credentials.py`）**：
  - `CredentialEnvelope`：兼容解码 `credential_format="raw_secret"`（纯授权码字符串）与 `credential_format="oauth2_json"`（包含 `access_token`、`refresh_token`、`expires_at`、`scope` 的 JSON 字符串），统一经 `core.security.encrypt_secret` / `decrypt_secret` 加解密，日志零回显。
- **常量扩展（`shared/constants.py`）**：
  - 新增 `MAIL_PROVIDERS = ("imap_qq", "imap_gmail", "gmail_oauth")` 与 `AUTH_TYPES = ("app_password", "oauth2")`。

#### 2. M6.1 路线 A：Gmail 应用专用密码接入（优先落地）
- **连接参数（`core/config.py`）**：
  - `gmail_imap_host = "imap.gmail.com"`、`gmail_imap_port = 993`（SSL）
  - `gmail_smtp_host = "smtp.gmail.com"`、`gmail_smtp_port = 465`（SSL，同时支持 587 STARTTLS 回退配置）
- **账号绑定接口兼容性扩展**：
  - `POST /accounts/imap` 请求体 `BindImapAccountRequest` 新增 `provider: Literal["imap_qq", "imap_gmail"] = "imap_qq"`（默认 `imap_qq`，100% 兼容既有调用方与 M1 测试）。
  - 校验规则按 `provider` 区分提示文案（QQ 提示 16 位授权码；Gmail 提示开启 Google 两步验证后的 16 位应用专用密码，并自动去除空格）。
- **Gmail 特殊文件夹策略（避免重复拉信）**：
  - Gmail IMAP 会同时暴露 `INBOX`、`[Gmail]/All Mail`（所有邮件）、`[Gmail]/Sent Mail`、`[Gmail]/Trash`、`[Gmail]/Spam`、`[Gmail]/Drafts`。
  - **关键防重规则**：首次绑定时**仅对 `INBOX` 默认开启 `is_sync_enabled=True`**，`[Gmail]/All Mail`、`[Gmail]/Spam`、`[Gmail]/Trash` 默认 `is_sync_enabled=False`，防止同一封邮件因同时出现在 `INBOX` 和 `All Mail` 下被重复拉取与重复扣费 AI 分析；同时识别带有 `\Trash` IMAP 属性的文件夹用于可选远端删信目标。

#### 3. M6.2 路线 B：Google OAuth 2.0 + Gmail REST API（架构完整预留）
- **配置项（`.env.example` 与 `core/config.py`）**：
  - `google_oauth_client_id: str = ""`
  - `google_oauth_client_secret: str = ""`
  - `google_oauth_redirect_uri: str = "http://localhost:8000/accounts/gmail/oauth/callback"`
  - `google_oauth_frontend_redirect: str = "http://localhost:3000/accounts"`
  - `outbound_http_proxy: str | None = None`（供 `httpx` 客户端访问 `oauth2.googleapis.com` 与 `gmail.googleapis.com` 使用，解决国内网络环境直连超时问题）。
- **OAuth 授权与安全回调闭环**：
  1. `GET /accounts/gmail/oauth/authorize`（需 JWT + 工作区鉴权）：生成随机高熵 `state` 存入 Redis（TTL 10 分钟，绑定 `user_id`、`workspace_id`、`code_verifier` PKCE），返回 Google 授权跳转 URL（申请最小必要 Scope：`https://www.googleapis.com/auth/gmail.modify` + `openid email`；若需更保守可按配置收敛）。
  2. `GET /accounts/gmail/oauth/callback`：校验并一次性消费 Redis 中的 `state`（防 CSRF 与重放）-> 无 DB 事务下使用 `httpx`（带可选代理与超时）向 Google 换取 `access_token` + `refresh_token` + 用户邮箱 -> Fernet 加密写入 `account_credentials`（`credential_format="oauth2_json"`）-> 重定向回前端 `/accounts?oauth=success`（URL 中绝不携带 Token 或密钥）。
- **令牌刷新与增量同步**：
  - `GmailApiProvider` / `GmailApiSender` 每次外部调用前检查 `token_expires_at`（提前 120 秒视为需刷新），通过按 `account_id` 细粒度锁 + 无 DB 事务刷新 Token + 短事务回写密文，避免并发刷新覆盖；若遇 `invalid_grant`（如 Testing 应用 7 天过期或用户撤销授权），自动将账号标记为 `reauth_required` 并在前端提示一键重新授权。
  - 首次同步拉取近 N 个月 `INBOX` 原始 RFC 2822 邮件（`format=raw`，完美复用现有 `parse_raw_email`、`.eml` zstd 落盘与附件 SHA-256 去重），并将当前 `historyId` 持久化到 `sync_states.remote_cursor`；增量同步优先调用 `users.history.list`，若 `historyId` 失效（HTTP 404）则安全降级回时间窗口对账。

---

## 五、 公共模块影响评估与向后兼容性约束

| 受影响模块 | 既有调用方 / 依赖 | 兼容性保护措施 |
| :--- | :--- | :--- |
| `app/models/mail.py`、`identity.py`、`sync.py` | 全部服务层、Alembic、全部 39 个后端测试 | 所有新增列均为 `nullable=True` 或带安全默认值（`server_default`），不删除或重命名任何既有列 |
| `app/mail/service.py`、`router.py` | 前端收件箱、`ai/service.py`、邮件单测 | `GET /mail/messages` 默认过滤 `deleted_at IS NULL`；新增查询参数全部可选；新增响应字段均为追加 |
| `app/approvals/service.py`、`router.py` | M3 发信弹窗、审批页、M3 审批单测 | 保留 `POST /approvals/send-mail` 与 `approve/reject` 既有契约；按 `action_type` 内部派发，不改 `send_mail` 执行路径 |
| `app/providers/smtp_qq.py`、`imap_qq.py`、`factory.py` | `accounts`、`sync`、`approvals`、M1/M3 单测 | 抽基类后保留 `QQImapProvider`、`QQSmtpProvider`、`build_mime_email` 原名与构造签名；`factory` 默认兼容原有 3 参数调用 |
| `app/accounts/router.py`、`schemas.py` | 前端账号页、M1 账号单测 | `BindImapAccountRequest.provider` 默认 `"imap_qq"`，不传时行为与一阶段完全一致 |
| `app/sync/service.py`、`scheduler.py` | APScheduler、手动同步、M1/M2 单测 | 新增墓碑过滤与事件广播为纯增量逻辑；现有 `remote_key` 去重与 `resume_state` 断点续传格式保持不变；事件发布失败绝不中断同步主流程 |
| `app/core/events.py`（新增） | `sync`、`ai`、SSE 路由 | 独立轻量模块，无订阅者时 `publish` 为 O(1) 空操作，不引入第三方 MQ 依赖（预留后续切 Redis Pub/Sub 接口） |
| `app/storage/base.py`、`local_disk.py` | `sync`、`mail`、M0 存储单测 | 新增 `delete(key)` 方法并做好路径穿越校验与文件不存在幂等返回 |

---

## 六、 二阶段里程碑任务拆分与验收标准

### 节点 M4：高效查询、批量管理与永久删除审批（预计 3~4 天）

| 模块 | 开发任务 | 验收标准 |
| :--- | :--- | :--- |
| **数据迁移与索引** | 编写 `0002` 迁移：`deleted_at`、`mail_deletion_tombstones`、复合索引与 PostgreSQL `pg_trgm` GIN 索引 | `alembic upgrade head --sql` 通过；SQLite 单测与 PostgreSQL 建库均无报错 |
| **快速检索 API** | 扩展 `GET /mail/messages` 多关键词 AND、`sender`/`has_attachment`/`date_from`/`date_to`/`search_scope`/`only_deleted` 与 `GET /mail/stats` | 组合筛选、中文搜索、回收站隔离与 `workspace_id` 跨租户隔离测试全部通过 |
| **批量管理与回收站** | 实现 `POST /mail/messages/batch`；更新 `sync/service.py` 防回收站与墓碑复活 | 批量已读/星标/移入回收站/恢复正常；已删邮件再次同步不会复活 |
| **永久删除审批** | 实现 `POST /approvals/delete-mail`、`approve` 派发与磁盘零引用安全清理；补充 `StorageBackend.delete` | 未确认绝不物理删库或删盘；重复 `approve` 幂等；共享 SHA-256 附件不被误删 |
| **Web 管理与搜索 UI** | 列表多选工具栏、回收站视图、高级筛选条、`Ctrl+K` 快捷检索、搜索词高亮、永久删除二次确认弹窗 | `npm test`、`typecheck`、`next build` 通过，移动端与暗夜模式显示正常 |

### 节点 M5：多账户体验、准实时收信与多用户扩展（预计 3~4 天）

| 模块 | 开发任务 | 验收标准 |
| :--- | :--- | :--- |
| **多邮箱元数据** | 编写 `0003` 迁移；实现 `PATCH /accounts/{id}` 与 `POST /sync/trigger-all` | 账号别名/色标/默认发件人持久化正确；全部同步跳过运行中账号且不互锁 |
| **Web 聚合收件箱** | 侧边栏多账号分组与未读计数、列表账号色标徽章、发信/回复智能选号、一键全部同步 | 多邮箱切换与聚合展示无竞态错乱，发信审批明确展示所选发件账号 |
| **准实时收信（方案 1）** | 调整默认增量轮询为 1 分钟（可选秒级下限 30s）；实现 `WorkspaceEventBus` 与 `GET /events/stream`（无 DB 连接占用 + 25s 心跳）；前端接入 `fetch` SSE 流、防抖刷新、断线退避重连与 `visibilitychange` 兜底 | 新邮件入库与 AI 整理完成后前端自动刷新并提示；跨工作区事件严格隔离；断连清理订阅无泄漏 |
| **多用户扩展（可选）** | 实现 `GET /auth/capabilities`、`POST /auth/register`（开关控制）、`POST /auth/change-password`、CLI `create-user` 与前端切换器 | 关闭开关时注册返回 `403`；开启后不同用户工作区数据 100% 隔离 |

### 节点 M6：Gmail 接入与协议层演进（M6.1 预计 2~3 天；M6.2 预计 3~4 天）

| 模块 | 开发任务 | 验收标准 |
| :--- | :--- | :--- |
| **协议层重构** | 抽出 `GenericImapProvider` / `GenericSmtpProvider` 与 `CredentialEnvelope`；编写 `0004` 迁移 | 原有 QQ IMAP/SMTP 及全部 M1~M3 回归测试 100% 通过 |
| **M6.1 Gmail IMAP/SMTP** | 实现 `GmailImapProvider` / `GmailSmtpProvider`，扩展 `POST /accounts/imap` 支持 `imap_gmail` 与 `[Gmail]/All Mail` 防重规则，前端支持分服务商引导绑定 | Mock Gmail IMAP/SMTP 绑定、同步、发信与选定删信单测全通过；前端可按服务商引导绑定 |
| **M6.2 Gmail OAuth2（按需）** | 实现 OAuth PKCE/state 授权回调、加密令牌自动刷新、`OUTBOUND_HTTP_PROXY` 代理支持、`GmailApiProvider` / `GmailApiSender` 与 `reauth_required` 状态 | Mock Google OAuth/Gmail REST API 完整覆盖授权、刷新、7 天失效降级与 `historyId` 增量同步 |

---

## 七、 测试与验证纪律（沿用并扩展）

1. **禁止依赖真实外网**：所有新增 `pytest` 单元测试与集成测试必须对 IMAP、SMTP、Google OAuth Token Endpoint、Gmail REST API 与 LLM 进行本地 Mock。
2. **安全回归必测项**：
   - 跨工作区批量操作、查询统计、提交/审批 `delete_mail`、修改他人账号元数据及 SSE 事件订阅必须严格隔离（`403`/`404` 或不接收其他工作区事件，fail-closed）。
   - 任何错误响应、SSE 事件载荷与日志均不得回显邮件敏感正文、QQ 授权码、Gmail 应用专用密码、OAuth `access_token`/`refresh_token` 或 `client_secret`；禁止通过 URL Query 传递 JWT。
   - 外部网络调用（远端 `move_to_trash`、OAuth 换票/刷新、Gmail API 拉信）与 SSE 长连接挂起期间不得持有数据库事务或连接。
3. **每次里程碑交付必跑检查**：
   - 后端：`backend\.venv\Scripts\pytest.exe -v`
   - 迁移静态 SQL 检查：`backend\.venv\Scripts\alembic.exe upgrade head --sql`
   - 容器配置检查：`docker compose config --quiet`
   - 前端：`npm test`、`npm run typecheck`、`npm run build`
