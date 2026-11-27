# Personal AI Mail OS 开发进度跟踪

> 参考基线：[`docs/engineering-design-v0.2.md`](./engineering-design-v0.2.md) ｜ 二阶段设计：[`docs/engineering-design-phase2-v0.3.md`](./engineering-design-phase2-v0.3.md) ｜ 工程约束：[`docs/architecture-constraints.md`](./architecture-constraints.md)

---

## 里程碑总览

| 阶段 | 目标 | 状态 | 完成日期 |
| :--- | :--- | :--- | :--- |
| **M0** | 工程底座与存储就绪（Compose、数据库迁移、JWT 鉴权、LocalDiskStorage、CLI） | **已完成** | 2026-11-25 |
| **M1** | QQ 邮箱同步引擎与纯文本收件箱（账号绑定、IMAP 倒序分批、MIME 解析、Next.js 收件箱） | **已完成** | 2026-11-26 |
| **M2** | 云端 AI 自动整理与敏感拦截（拦截规则、OpenAI 兼容接口结构化输出、自动流水线、Web AI 视图） | **已完成** | 2026-11-26 |
| **M3** | SMTP 发信与人工审批闭环（AI 拟稿、审批状态机幂等、QQ SMTP 执行、发送前二次确认弹窗） | **已完成** | 2026-11-26 |
| **M4** | 二阶段：高效查询、批量管理与永久删除审批闭环（`pg_trgm` 检索、回收站、墓碑防复活、`delete_mail` 审批） | **已完成** | 2026-11-27 |
| **M5** | 二阶段：多账户统一体验、准实时收信（1 分钟轮询 + SSE）与多用户登录扩展（多邮箱聚合、别名色标、全部同步、实时推送） | **待开发（设计已就绪）** | - |
| **M6** | 二阶段：Gmail 接入与多服务商协议层演进（协议基类抽象、Gmail IMAP/SMTP 优先落地、OAuth2 + Gmail API 预留） | **待开发（设计已就绪）** | - |

---

## 详细节点检查表

### M0：工程底座与存储就绪
- [x] 同步设计文档 [`docs/engineering-design-v0.2.md`](./engineering-design-v0.2.md) 与工程约束 [`docs/architecture-constraints.md`](./architecture-constraints.md)
- [x] 编写 [`compose.yaml`](../compose.yaml)（PostgreSQL 17 + Redis 7 + FastAPI）、[`.env.example`](../.env.example)、[`.gitignore`](../.gitignore)
- [x] 搭建 `backend/app/core/`（配置、bcrypt/JWT/Fernet 安全模块、SQLAlchemy 2.0 会话、统一异常 `AppError`、`X-Request-Id` 中间件、增强日志脱敏）
- [x] 优化模块结构：新增 `router_registry.py`、`shared/` 共享常量及 `ai/`（`rules/`、`llm/`、`prompts/`）子目录分层
- [x] 定义 M0~M3 核心数据模型（14 张表）与初始 Alembic 迁移 [`0001_initial_core_tables.py`](../backend/alembic/versions/0001_initial_core_tables.py)
- [x] 实现 JWT 鉴权与工作区隔离依赖（`POST /auth/token`、`/auth/refresh`、`GET /auth/me`、`GET /auth/workspace`）
- [x] 实现 `StorageBackend` 与 `LocalDiskStorage`（zstd 压缩、原子写、SHA-256 校验、路径穿越防护）
- [x] 实现 `init-owner` CLI 初始化命令
- [x] 通过单元测试（`pytest` 7/7）、`alembic upgrade head --sql` 与 `docker compose config --quiet`

### M1：QQ 邮箱同步引擎与纯文本收件箱
- [x] 实现 `POST /accounts/imap`（QQ 16 位授权码加密存储 + 登录连通性验证）与断开接口
- [x] 抽象 `MailProvider` 并实现 `QQImapProvider`（`imap.qq.com:993`、Modified UTF-7 文件夹解码、近 3 个月筛选）
- [x] 实现倒序分批同步引擎（`BODY.PEEK[]`、每批 20~50 封、断点续传 `resume_state`、`UIDNEXT` 增量轮询与 APScheduler 调度）
- [x] 实现 MIME 解析落盘（`.eml` zstd 存盘、`UTF-8/GBK` 乱码容错、附件分离与 SHA-256 去重）
- [x] 初始化 `frontend/apps/web`（Next.js + Tailwind + shadcn/ui），实现登录、账号绑定、收件箱列表、纯文本详情、附件下载与手动同步

### M2：云端 AI 自动整理与敏感拦截
- [x] 实现 `ai_filter_rules` CRUD 与本地前置拦截器（发件人、域名含子域名、关键词及推荐规则一键导入）
- [x] 封装统一 OpenAI 兼容接口客户端（`httpx`），结构化输出固定 6 类标签 + 一句话摘要 + 待办清单
- [x] 接入同步后自动分析流水线（释放同步锁后异步执行、短事务隔离）、“重新分析”与“批量补跑”接口
- [x] 前端增加固定 6 分类与安全拦截筛选、摘要/待办展示、拦截标识、重新分析与 AI 拦截规则配置页（`/settings/ai-rules`）

### M3：SMTP 发信与人工审批闭环
- [x] 实现 AI 辅助拟稿接口（结合上下文生成草稿，不直接发送，严格遵循本地敏感规则与账号 `ai_enabled` 前置拦截）
- [x] 实现 `approvals` 状态机（原子 CAS `pending -> approved -> executed` / `rejected` / `failed`）与工作区作用域 `idempotency_key` 防重
- [x] 抽象 `MailSender` 并实现 `QQSmtpProvider`（`smtp.qq.com:465` SSL、UTF-8 MIME 组装、CRLF/Unicode 头注入拦截与 `In-Reply-To`/`References` 线程保持）
- [x] 前端实现写信/回复编辑器、发送前人工二次确认弹窗与发信审批审计页（`/approvals`）

### M4：二阶段——高效查询、批量管理与永久删除审批闭环
- [x] 新增 Alembic 迁移 `0002`（`mail_messages.deleted_at`、`mail_deletion_tombstones` 墓碑表、复合索引与 PostgreSQL `pg_trgm` GIN 索引）
- [x] 扩展 `GET /mail/messages`（多关键词 AND、发件人/附件/日期范围/AI 摘要检索、回收站隔离）并新增 `GET /mail/stats`
- [x] 实现 `POST /mail/messages/batch`（批量已读/星标/移入回收站/恢复）与同步引擎墓碑防复活逻辑
- [x] 实现 `POST /approvals/delete-mail` 永久删除人工审批闭环、可选远端垃圾箱联动与磁盘零引用安全清理（`StorageBackend.delete`）
- [x] 前端新增列表多选工具栏、回收站视图、高级筛选条、`Ctrl+K` 快捷检索、搜索词高亮与永久删除二次确认弹窗

### M5：二阶段——多账户统一体验、准实时收信与多用户登录扩展
- [ ] 新增 Alembic 迁移 `0005`（`email_accounts` 别名 `display_name`、色标 `color_tag` 与 `is_default_sender`；注：`0003_ai_rule_init_flag` 与 `0004_storage_cleanup_queue` 已用于 M0–M4 审计整改）
- [ ] 实现 `PATCH /accounts/{account_id}`、`POST /sync/trigger-all` 与列表项账号展示信息兼容扩展
- [ ] 前端升级多账号聚合收件箱（侧边栏账号分组与未读计数、列表色标徽章、写信/回复智能选号、一键全部同步）
- [ ] 实现准实时收信方案 1：默认 1 分钟增量轮询、`WorkspaceEventBus` + `GET /events/stream`（无 DB 连接占用 + 25s 心跳）、前端 `fetch` SSE 自动静默刷新、断线退避重连与标签页切回兜底刷新
- [ ] （可选扩展）实现 `GET /auth/capabilities`、`POST /auth/register`（受 `AUTH_ALLOW_SELF_REGISTER` 控制）、`POST /auth/change-password`、CLI `create-user` 与前端工作区切换

### M6：二阶段——Gmail 接入与多服务商协议层演进
- [ ] 抽象 `GenericImapProvider` / `GenericSmtpProvider` 与 `CredentialEnvelope`，新增 Alembic 迁移 `0006`（`credential_format`、`token_expires_at`、`sync_states.remote_cursor`；注：`0003_ai_rule_init_flag` 与 `0004_storage_cleanup_queue` 已用于 M0–M4 审计整改）
- [ ] M6.1：实现 `GmailImapProvider` / `GmailSmtpProvider`，兼容扩展 `POST /accounts/imap` 支持 `imap_gmail` 与 `[Gmail]/All Mail` 防重规则，前端支持分服务商引导绑定
- [ ] M6.2（按需演进）：实现 Google OAuth 2.0 PKCE/state 回调、加密令牌自动刷新、`OUTBOUND_HTTP_PROXY` 代理支持、`GmailApiProvider` / `GmailApiSender` 与 `reauth_required` 状态提示

---

## 更新记录
- **2026-11-27**：完成 [M0–M4 工程审计报告](./engineering-audit-m0-m4-2026-11-27.md) 全部整改（Task 1–10：1 项 P0 + 7 项 P1 + 3 项 P2 + 7 项复核补充约束，含终审阶段 `StorageCleanupTask` 原子 Outbox 预写与工作区默认规则原子 CAS 加固、`0003_ai_rule_init_flag` 与 `0004_storage_cleanup_queue` 迁移、`SMTP_SSL` 证书校验、`MOVE`/`UIDPLUS` 前置能力探测、崩溃审批单 `needs_reconciliation` 人工核对状态机、前端视图防竞态与邮件列表按页附件聚合优化）。验证结果：后端 `pytest` 83/83 通过、`alembic upgrade head --sql` 通过、`docker compose config --quiet` 通过、前端 `npm test` 15/15、`typecheck` 与 `next build` 通过；独立 PostgreSQL 17.12 在线迁移（`0001 -> 0004`）、冷启动冒烟测试与 20,000 封合成邮件检索基准全部通过（按页附件聚合 0.13–0.26 ms；收件箱列表 18.3 ms、中文 2 字检索 93.1 ms、中文 3 字检索 107.6 ms、多条件组合筛选 71.7 ms、第 250 页深分页 87.7 ms）。未运行项：真实外网 QQ IMAP/SMTP/云端 LLM 联调与手工浏览器 E2E 交互验收。
- **2026-11-27**：完成 [M0–M4 工程审计报告](./engineering-audit-m0-m4-2026-11-27.md) 二次源码复核并追加 7 项延伸风险与整改边界约束（含 Redis 端口收口、`UIDPLUS` 前置探测、默认规则一次性初始化语义、防拉信死循环、崩溃审批单严禁自动重发、`handleReanalyze` 同类前端闭包竞态等），同步制定分阶段整改计划 [M0–M4 审计整改实施计划](./superpowers/plans/2026-11-27-m0-m4-audit-remediation.md)（Phase A 覆盖 P0+P1 作为 M5 准入门槛，Phase B 覆盖 P2 体验与性能优化）。
- **2026-11-27**：新增 [M0–M4 工程审计报告](./engineering-audit-m0-m4-2026-11-27.md)，记录 1 项发布阻塞、7 项高优先级问题和 3 项优化。已核对离线迁移 SQL 与相关依赖行为，后续按报告补齐修复与验收。
- **2026-11-27**：完成二阶段 **M4 高效查询、批量管理与永久删除审批闭环** 全部前后端开发、独立代码审查及 7 项审查加固（含同步写盘前墓碑/已存在预过滤防敏感文件磁盘复活、并发删信 `ON CONFLICT DO NOTHING` 墓碑幂等、工作区级存储引用协调锁防共享附件删盘竞态、`sync_remote_trash` 远端 `UIDVALIDITY` 校验、`/ai/analyze-pending` 排除回收站邮件、前端回收站预览不误标已读与切视图同步清空勾选；后端 `pytest` 54/54 通过、前端 `npm test` 8/8、`typecheck`、`next build` 通过，`alembic upgrade head --sql` 与 `docker compose config --quiet` 通过）。
- **2026-11-27**：在 [`docs/engineering-design-phase2-v0.3.md`](./engineering-design-phase2-v0.3.md) 中追加二阶段准实时收信方案 1（M5.3：后端 1 分钟轻量增量轮询 + 按 `workspace_id` 隔离的 `GET /events/stream` SSE 推送 + 前端 `fetch` 流式鉴权接入、防抖静默刷新与 `visibilitychange` 兜底），并同步更新 M5 里程碑检查表。
- **2026-11-26**：完成二阶段（M4~M6）工程设计与架构演进文档 [`docs/engineering-design-phase2-v0.3.md`](./engineering-design-phase2-v0.3.md)（保留 `engineering-design-v0.2.md` 只读基线），明确高效 `pg_trgm` 检索、回收站与墓碑防复活、`delete_mail` 永久删除审批闭环、多邮箱聚合与多用户扩展、以及 Gmail IMAP/SMTP + OAuth2 双轨架构，并同步规划节点至本进度文档。
- **2026-11-26**：完成 Web 前端 **悬浮玻璃拟态 v2（Floating Glass）光暗双模式** 全局视觉升级（全局动态弥散极光背景、1px 边缘折射内高光、悬浮岛式三栏收件箱、首字渐变头像、AI 微光整理卡、全站一键切换晨雾浅色/极光暗夜及防闪烁初始化；前端 `npm test` 6/6、`typecheck`、`next build` 通过）。
- **2026-11-26**：完成 M3 SMTP 发信与人工审批闭环全部前后端模块开发、独立代码审查与全部 Important 项加固（含逗号展示名 MIME 兼容、Unicode 行分隔符与畸形域名拦截、末尾真实回复地址提取防欺骗、二次确认失败状态同步防 409 死锁、账号 `ai_enabled` 拟稿校验与 `connect` 异常连接释放；后端 `pytest` 39/39 通过，前端 `npm test` 6/6、`typecheck`、`next build` 通过，`alembic upgrade head --sql` 与 `docker compose config --quiet` 通过，M0~M3 全里程碑达成）。
- **2026-11-26**：完成 M2 云端 AI 自动整理与敏感拦截全部前后端模块开发、独立代码审查及 7 项审查加固（含逗号显示名黑名单绕过修复、同步锁在 AI 回调前释放、`analyze-pending` 遵循账号 `ai_enabled`、并发 upsert 冲突回滚转更新、前端列表竞态保护与按邮件隔离重分析状态；后端 `pytest` 29/29 通过，前端 `npm test` 4/4、`typecheck`、`next build` 通过，`alembic upgrade head --sql` 与 `docker compose config --quiet` 通过）。
- **2026-11-26**：完成 M0 + M1 代码审查 8 项加固（日志占位符脱敏修复、生产环境默认密钥防护、`auth` 错误响应统一、外部 IMAP 调用前释放挂起事务、搜索通配符转义、增量断点模式保留、`Dockerfile` 构建顺序、前端中断刷新与详情防竞态；后端 `pytest` 16/16 通过，前端 `npm test` 3/3、`typecheck`、`next build` 通过）。
- **2026-11-26**：完成 M1 QQ 邮箱同步引擎与纯文本收件箱全部前后端模块开发与验证（后端 `pytest` 15/15 通过，前端 `npm test`、`typecheck`、`next build` 通过）。
- **2026-11-25**：完成 M0 工程底座搭建与验证，创建开发进度文档。
