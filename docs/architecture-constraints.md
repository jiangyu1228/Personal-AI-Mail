# Personal AI Mail OS 工程约束与架构规范（v0.2 基线）

> 本文档在 [`engineering-design-v0.2.md`](./engineering-design-v0.2.md) 基础上，明确 M1~M3 正式开发前必须遵守的**技术选型、架构边界、安全红线与工程规范**。

---

## 一、 已确认的核心技术选型

| 决策项 | 选定方案 | 说明 |
| :--- | :--- | :--- |
| **云端 LLM 接入** | **统一 OpenAI 兼容接口** | 通过标准 OpenAI SDK / HTTP 客户端对接（支持 DeepSeek、通义千问、OpenAI 等兼容服务），通过 `base_url`、`api_key`、`model` 配置切换 |
| **后台任务调度** | **方案 A：轻量进程内调度** | `APScheduler` 定时轮询 + FastAPI 后台任务触发；同步游标与运行状态持久化在 PostgreSQL（`sync_states` / `sync_runs`），业务服务与调度器解耦，后续可平滑迁出为独立 Worker |
| **前端 UI 技术栈** | **Next.js (App Router) + TypeScript + Tailwind CSS + shadcn/ui** | 响应式布局，同时适配桌面与移动端浏览器 |
| **AI 分类体系** | **固定预设分类** | 预设 6 类：`工作`、`通知`、`账单`、`订阅推广`、`安全验证`、`其他`，要求模型以结构化 JSON 稳定输出 |

---

## 二、 安全与隐私红线（不可突破）

1. **凭据加密与零回显**
   - QQ 邮箱 16 位授权码必须使用 `app.core.security.encrypt_secret`（Fernet）加密后存入 `account_credentials`。
   - **任何 API 响应、错误堆栈、日志中严禁出现授权码明文、JWT 密钥或用户密码**；日志必须经过脱敏过滤。
2. **AI 出站前置拦截（Local-First Gate）**
   - 任何邮件在组装 Prompt 发往云端 LLM 之前，**必须先经过本地 `ai_filter_rules` 规则引擎**（发件人黑名单、域名黑名单、关键词拦截）。
   - 命中拦截规则的邮件标记为 `blocked_by_rule`，**严禁向云端发送任何正文或标题片段**。
   - 首期仅发送纯文本正文（`body_text`）与基础头信息（发件人、主题、时间），**不自动上传附件二进制给云端模型**。
3. **高危操作人工审批闭环**
   - **发信（`send_mail`）与永久删信（`delete_mail`）必须写入 `approvals` 表（`pending`）**，由用户在前端弹窗二次确认（`approve`）后才可执行。
   - 审批执行接口必须校验 `idempotency_key` 与当前状态（仅 `pending` -> `approved` -> `executed`），**防止重复点击导致重复发信**。
   - 未经确认的 AI 回复草稿仅作展示/编辑，绝不自动调用 SMTP。
4. **工作区数据隔离**
   - 所有业务表查询与写入必须显式带上 `workspace_id` 条件（来自 `get_current_workspace` 依赖），禁止跨工作区越权读写。

---

## 三、 后端工程约束（FastAPI + SQLAlchemy 2.0）

1. **目录与分层边界**
   - `router_registry.py`：集中注册各领域路由，保持 `main.py` 精简；`models/__init__.py` 集中导出全部 ORM 模型供 Alembic 扫描。
   - `core/`：横切基础设施，包含 `config.py`、`database.py`、`security.py`、`exceptions.py`（`AppError` 与统一全局异常处理器）、`middleware.py`（`X-Request-Id` 链路追踪与请求耗时）、`logging.py`（敏感键值与 `Bearer` 脱敏、`request_id` 注入及可选滚动文件输出）。
   - `shared/`：存放跨模块共享常量与枚举（如预设 6 个 AI 分类、审批状态），避免模块间循环引用。
   - `router.py`：仅处理参数校验、鉴权依赖与 HTTP 状态码映射，不直接写复杂业务逻辑或裸 SQL。
   - `service.py`：封装核心业务流程（同步状态机、AI 流水线、审批执行），便于单元测试与后续迁移到独立 Worker；仅当查询逻辑较复杂（如 `mail/`、`sync/`）时按需拆分 `repository.py`。
   - `ai/`：内部按 `rules/`（本地前置拦截）、`llm/`（统一 OpenAI 兼容客户端）、`prompts/`（集中管理分类/摘要/待办/拟稿模板）组织，不引入 LangGraph/RAG/NL2SQL 等重型编排。
   - `providers/`：所有邮箱协议操作必须通过 `MailProvider` 抽象接口，M1 实现 `QQImapProvider` 与 `QQSmtpProvider`，禁止在业务层直接硬编码 `imapclient` / `smtplib` 调用。
   - `storage/`：所有文件读写必须通过 `StorageBackend` 接口（M0 已提供 `LocalDiskStorage`），原始 `.eml` 默认开启 zstd 压缩落盘并校验 SHA-256。
2. **时间与编码规范**
   - 数据库所有时间字段统一使用 `timestamptz`（UTC `datetime.now(UTC)`），前端按用户本地时区格式化展示。
   - MIME 解析必须兼容 `UTF-8`、`GBK`/`GB18030`、`Big5` 等中文常见编码及 Modified UTF-7 IMAP 文件夹名，解码失败时降级容错（`errors="replace"`），不得因单封乱码邮件中断整批同步。
3. **同步引擎约束（M1）**
   - 必须使用 `BODY.PEEK[]` 拉取邮件，**不得改变邮箱服务器上的未读/已读状态**。
   - 初始回填按近 3 个月范围、**UID 由近及远倒序分批（每批 20~50 封）**，每批提交数据库事务并更新 `sync_states.resume_state`，确保进程中断重启后可续传。
   - 统一使用 `remote_key`（如 `{folder}:{uid_validity}:{uid}`）做唯一约束去重，保证幂等入库。
4. **接口与错误规范**
   - 未认证请求统一返回 `401`；无权访问工作区返回 `403`；外部服务错误（QQ IMAP/SMTP 认证失败、LLM 超时）通过 `AppError` 及其子类（`ExternalServiceError`、`ConflictError` 等）返回统一结构 `{"error": {"code", "message", "request_id"}}`，不暴露内部堆栈。
   - 响应头统一透传或生成 `X-Request-Id`，与日志中的 `request_id` 一一对应。

---

## 四、 前端工程约束（Next.js + Tailwind + shadcn/ui）

1. **统一 API 客户端与鉴权**
   - 所有后端请求通过统一封装的 `apiClient` 发出，自动附带 `Authorization: Bearer <token>` 与 `X-Workspace-Id`；遇到 `401` 自动尝试 `/auth/refresh`，刷新失败跳转登录页。
2. **响应式与核心视图**
   - 布局需同时适配桌面端与移动端浏览器（侧边栏在移动端可折叠为抽屉）。
   - 收件箱列表优先展示发件人、主题、时间、AI 分类标签与一句话摘要（被拦截邮件展示“已由安全规则拦截”标识）。
   - **发信二次确认弹窗**必须清晰展示：收件人（To/Cc）、主题、完整正文内容，用户点击“确认发送”后才调用审批执行接口。

---

## 五、 测试与开发纪律

1. **自动化测试要求**
   - 新增核心模块必须附带 `pytest` 单元测试：
     - **M1**：MIME 中文/乱码解析测试、分批同步断点续传与幂等去重测试（Mock IMAP）。
     - **M2**：拦截规则匹配测试（确保命中规则时不触发 LLM 客户端）、LLM 结构化输出解析与容错测试（Mock LLM）。
     - **M3**：审批状态机流转与幂等防重测试（Mock SMTP，确保重复 confirm 不重发）。
   - `pytest` 测试套件**禁止依赖真实外网（QQ 邮箱或云端 LLM API）**。
2. **数据库变更纪律**
   - 任何表结构调整必须生成对应的 Alembic 迁移脚本，并验证 `alembic upgrade head --sql` 与实际建库无报错。
3. **代码质量与提交**
   - 保持函数职责单一、避免重复逻辑；按功能节点小步提交（例如：M1 账号绑定 -> M1 IMAP 同步引擎 -> M1 邮件查询 API -> M1 Web 收件箱）。
