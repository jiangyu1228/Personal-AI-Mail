# Personal AI Mail OS 工程设计与开发节点分工（v0.2 精简实战版）

**版本**：v0.2  
**日期**：2026-11-24  
**定位**：个人 MVP 落地版（优先聚焦 QQ 邮箱同步、云端 AI 自动整理与发信人工审批闭环）

---

## 一、 核心设计收敛与变更摘要

| 维度 | v0.1 原设计 | v0.2 优化后基线 |
| :--- | :--- | :--- |
| **邮箱接入** | Gmail + Microsoft Graph + IMAP | **首期仅接入 QQ 邮箱（IMAP + SMTP 授权码）**，保留 `MailProvider` 抽象接口 |
| **回填策略** | 最近 1 年 | **最近 3 个月**，按 UID **由近及远倒序分批（20~50 封/批）**拉取 |
| **邮件正文** | 清洗并渲染 HTML + 内联图 | **首期仅提取并展示纯文本（`body_text`）**，HTML 渲染延后；**默认 zstd 压缩保存原始 `.eml`** |
| **存储与搜索** | MinIO + pgvector | **本地磁盘（抽象 `StorageBackend` 接口）**，PostgreSQL 原生索引 / `ILIKE` 检索 |
| **端侧范围** | Web + Expo + Tauri 2 | **仅 Next.js Web（响应式适配移动端浏览器）** |
| **AI 授权边界** | 正文与附件逐项人工确认 | **默认允许自动发送给云端模型**；配置**敏感黑/白名单拦截**；**仅发送邮件与永久删除需人工确认** |
| **预估体量** | 万级以上高并发调优 | **百封量级（~100 封）**，去掉复杂并发调优，确保稳定与代码整洁 |

---

## 二、 精简技术架构

```text
[ Next.js Web ]
       │  HTTPS / Bearer JWT
       ▼
[ Nginx (可选/生产) ] ──▶ [ FastAPI 单体后端 ]
                             ├── Auth & Account (JWT + QQ 授权码加密)
                             ├── Sync Worker (APScheduler / Celery + imapclient)
                             ├── Mail Query (收件箱列表 / 纯文本正文 / 附件下载)
                             ├── AI Pipeline (黑/白名单过滤 -> 云端 LLM 分类/摘要)
                             └── Approval & SMTP (人工确认 -> QQ SMTP 发信)
                             │
          ┌──────────────────┴──────────────────┐
          ▼                                     ▼
  [ PostgreSQL 17 ]                     [ 本地存储目录 ]
  (业务数据 / 游标 / 审批)              (zstd 压缩 .eml / 附件)
```

### 项目目录结构草案

```text
compose.yaml
.env.example
backend/
  alembic/
  app/
    core/         # 配置、安全加密、数据库会话、日志脱敏
    auth/         # 登录、JWT、工作区
    accounts/     # QQ 邮箱绑定、授权码加密存储
    providers/    # MailProvider 抽象 + imap_qq 实现
    sync/         # 分批同步状态机、游标、对账
    mail/         # 邮件/附件查询、MIME 解析
    storage/      # StorageBackend 抽象 + LocalDisk 实现
    ai/           # 敏感拦截规则 + 云端 LLM 摘要/分类
    approvals/    # 发信/删信审批 + SMTP 执行
frontend/
  apps/web/       # Next.js 统一收件箱 + AI 视图 + 发信审批界面
```

---

## 三、 精简版数据库核心表（M0~M3）

沿用 UUID 主键、工作区隔离外键与 `timestamptz`（UTC）：

### 1. 身份与账号
- `users`：基础用户与密码哈希（首期命令行初始化 1 个 owner）。
- `workspaces` & `workspace_members`：保留工作区隔离字段，方便后续扩展。
- `email_accounts`：`provider='imap_qq'`、`email_address`、`auth_type='app_password'`、`connection_status`、`ai_enabled=true`、`initial_cutoff_at`、`last_synced_at`。
- `account_credentials`：加密存储 QQ 邮箱 16 位授权码（`ciphertext`、`key_version`）。

### 2. 邮件与存储
- `mail_folders`：`remote_id`（IMAP 文件夹路径）、`name`、`is_sync_enabled`。
- `mail_threads`：按 `normalized_subject` / `References` 做轻量线程关联。
- `mail_messages`：`workspace_id`、`account_id`、`remote_key`（建议用 `folder + uid_validity + uid` 或结合 `Message-ID` 归并）、`internet_message_id`、`subject`、`sender`、`to/cc`、`body_text`、`raw_mime_storage_key`（**必填**，保存原始 `.eml`）、`received_at`、`is_read`、`is_starred`、`content_hash`。
- `attachments`：`message_id`、`filename`、`content_type`、`size_bytes`、`checksum_sha256`、`storage_key`、`is_inline`。

### 3. 同步状态
- `sync_states`：`account_id`、`folder_id`、`uid_validity`、`uid_next`（稳定游标）、`resume_state`（当前分批拉取进度）。
- `sync_runs`：`mode`（`initial|incremental|reconcile`）、`status`、`progress`、`error_code`、`created_at`、`finished_at`。

### 4. AI 与发信审批
- `ai_filter_rules`：敏感拦截规则（类型：`sender_blacklist | domain_blacklist | keyword_block`，命中则跳过云端 AI）。
- `ai_analyses`：`message_id`、`category`（分类标签）、`summary`（摘要）、`action_items`（提取的待办 JSONB）、`model_name`、`status`（`completed|blocked_by_rule|failed`）。
- `approvals`：`workspace_id`、`action_type`（`send_mail|delete_mail`）、`payload`（收件人、主题、正文等）、`status`（`pending|approved|rejected|executed|failed`）、`executed_at`。

---

## 四、 云端 AI 边界与拦截规则

1. **默认放行**：新邮件同步落库后，若账号开启 `ai_enabled=true`，自动进入 AI 分析队列。
2. **前置拦截网关（不依赖本地大模型）**：在组装 Prompt 发送给云端 LLM 前，先过本地规则引擎：
   - 命中**敏感发件人/域名**（如银行、税务、HR、账单域名）-> 标记 `blocked_by_rule`，仅保留纯本地规则打标。
   - 命中**敏感关键词**（如 `验证码`、`动态密码`、`工资单`、`机密`）-> 默认拦截不出站。
   - **附件策略**：首期仅提取邮件文本发送给云端，暂不自动上传附件二进制给模型（后续按需扩展）。
3. **发信人工审批**：AI 生成回复草稿或用户点击发送时，写入 `approvals`（`pending`），前端弹窗展示**收件人、主题、完整正文**，用户点击确认后才调用 QQ SMTP 发送并更新审计状态。

---

## 五、 QQ 邮箱实战注意事项

- **授权码认证**：QQ 邮箱不支持直接用登录密码连 IMAP，需在 QQ 邮箱网页版「设置 -> 账户」开启 IMAP/SMTP 服务并生成 **16 位授权码**。常用端口：`imap.qq.com:993`（SSL）、`smtp.qq.com:465`（SSL）。
- **收取范围限制**：QQ 邮箱网页版默认可能勾选“只允许客户端收取最近 30 天的邮件”，做 3 个月回填前务必先在网页版改为 **“全部”**。
- **协议降级**：QQ 邮箱对 `QRESYNC` 支持有限，M1 优先实现 **`UID` 扫描 + `UIDNEXT` 增量 + 定期 UID 对账** 这条最稳的保底路径。
- **中文文件夹编码**：IMAP 文件夹名称使用 Modified UTF-7 编码，建议使用 `imapclient` 库处理编解码。

---

## 六、 开发需求节点分工

### 节点 M0：工程底座与存储就绪（预计 2~3 天）
**目标**：跑通后端骨架、数据库迁移、登录鉴权与本地存储抽象。

| 模块 | 开发任务 | 交付与验收标准 |
| :--- | :--- | :--- |
| **基础设施** | 编写 `compose.yaml`（PostgreSQL 17 + Redis + FastAPI）；配置 `.env.example` 与加密主密钥 | `docker compose up` 一键启动健康 |
| **数据迁移** | 使用 SQLAlchemy + Alembic 创建核心业务表迁移；编写初始化 owner 账号的 CLI 命令 | 空库 `alembic upgrade head` 无报错，测试账号可登录 |
| **认证鉴权** | 实现 `POST /auth/token`、`/auth/refresh` 与工作区校验依赖项 | Swagger 可获取 JWT，未授权请求返回 `401` |
| **存储抽象** | 实现 `StorageBackend` 基类及 `LocalDiskStorage`（支持 zstd 压缩读写与 SHA-256 校验） | 单元测试能写入、读取并校验文件哈希 |

---

### 节点 M1：QQ 邮箱同步引擎与纯文本收件箱（预计 4~6 天）
**目标**：绑定 QQ 邮箱，倒序分批拉取近 3 个月邮件，前端可看纯文本与下载附件。

| 模块 | 开发任务 | 交付与验收标准 |
| :--- | :--- | :--- |
| **账号管理** | 实现 `POST /accounts/imap`（加密保存 QQ 授权码，连接前先做登录验证）与 `disconnect` | 输入错误授权码能拦截报错；数据库中凭据为密文 |
| **QQ IMAP 适配** | 基于 `imapclient` 实现连接 `imap.qq.com:993`、Modified UTF-7 文件夹解码、3 个月时间过滤 | 能列出 INBOX 等文件夹，正确获取近 3 个月 UID 列表 |
| **分批同步引擎** | 实现**倒序分批拉取（每批 20~50 封）** + `BODY.PEEK[]` 不改已读状态 + 增量 `UIDNEXT` 轮询 | 100 封左右邮件几十秒内同步完毕；中途杀掉进程重启可续传 |
| **MIME 解析落库** | 完整 `.eml` 压缩存盘；解析发件人、时间、纯文本正文（处理 GBK/UTF-8 乱码）及附件分离 | 邮件列表不丢信，带中文名附件可完整落盘且哈希一致 |
| **Web 收件箱** | Next.js 实现登录页、账号绑定页、收件箱列表、纯文本详情页、附件下载按钮、手动同步按钮 | 浏览器打开能看全部已同步邮件并下载附件 |

---

### 节点 M2：云端 AI 自动整理与敏感拦截（预计 3~4 天）
**目标**：新邮件入库自动分类、摘要、提取待办，敏感邮件自动拦截不出站。

| 模块 | 开发任务 | 交付与验收标准 |
| :--- | :--- | :--- |
| **拦截规则引擎** | 实现 `ai_filter_rules` 增删改查接口及本地匹配器（域名、发件人、关键词） | 含“验证码”或黑名单域名的邮件被标记 `blocked_by_rule`，不发请求 |
| **云端 LLM 接入** | 封装模型客户端（如 Gemini / OpenAI），通过结构化输出一次性生成 `分类 + 摘要 + 待办` | 单封邮件调用稳定返回合法 JSON 并写入 `ai_analyses` |
| **后台自动流水线** | M1 同步入库每封新邮件后，自动投递 AI 分析任务；支持前端手动“重新分析” | 触发同步后，前端列表自动刷新出每封信的 AI 标签和一句话摘要 |
| **Web AI 视图** | 列表页展示分类标签与摘要；详情页展示待办清单；增加“AI 拦截规则设置”页面 | 可按分类筛选邮件，可直观看到哪些邮件被安全规则拦截 |

---

### 节点 M3：SMTP 发信与人工审批闭环（预计 2~3 天）
**目标**：支持 AI 辅助拟稿或手动回复，经过人工确认后通过 QQ SMTP 真实发出。

| 模块 | 开发任务 | 交付与验收标准 |
| :--- | :--- | :--- |
| **AI 拟稿** | 结合当前邮件上下文，调用云端模型生成回复草稿（不直接发送） | 点击“AI 拟稿”可在编辑框生成合理回复内容 |
| **审批状态机** | 实现 `approvals` 创建、确认（`approve`）、驳回（`reject`）接口，绑定操作幂等键 | 同一审批单重复点击确认不会发出两封重复邮件 |
| **QQ SMTP 执行** | 连接 `smtp.qq.com:465`（SSL），组装 MIME（支持 `In-Reply-To` 保持线程）并发送 | 真实邮箱能收到回复邮件，且审批记录更新为 `executed` |
| **Web 发信与审批** | 回复编辑器 + **发送前二次确认弹窗**（清晰展示收件人、主题、正文） | 全流程闭环跑通，无确认绝对不触发 SMTP 发送 |
