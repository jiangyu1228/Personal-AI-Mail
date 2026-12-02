# Personal AI Mail OS

把 QQ 邮箱和 Gmail 放进一个自托管收件箱。你可以用关键词或本地语义检索跨账号找邮件，通过浮窗邮件助手完成快速查信、中英文设备端听写与快捷拟稿/改稿，让 AI 提取摘要和待办，也可以给工资单、验证码等内容设置本地敏感拦截规则。发信与永久删信前，必须经你人工二次确认。

[快速开始](#快速开始) · [Gmail OAuth 部署](#gmail-oauth-部署) · [开发进度与实测范围](docs/development-progress.md)

## 一封邮件如何经过 AI 整理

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
    mail["QQ 邮箱 / Gmail"] --> inbox["同步到工作区收件箱"]
    inbox --> read["阅读、搜索、加星标"]
    inbox -->|账号开启自动整理| filter{"命中本地拦截规则？"}
    filter -->|是| blocked["记录拦截状态，跳过云端分析"]
    filter -->|否| model["发送待分析内容至配置的云端模型"]
    model --> result["在邮件旁展示分类、摘要和待办"]
```

例如，给发件人 `payroll@example.com` 添加拦截规则后，匹配的工资单仍可在本地收件箱阅读；后续分析会跳过这些邮件。规则变更不会撤回已经发给模型的内容。自动整理不上传附件文件。

首次体验可以先绑定一个邮箱，关闭该账号的 AI 自动整理，手动同步并搜索一封邮件。熟悉收件箱后，再设置拦截规则、配置模型并开启自动整理。

## 核心特性

- **多服务商接入与协议层演进（M1 / M6）**
  - **QQ 邮箱**：IMAP (`imap.qq.com:993` SSL) + SMTP (`smtp.qq.com:465` SSL)，16 位授权码经 Fernet 加密存储，全链路零明文回显；支持 Modified UTF-7 文件夹解码。
  - **Gmail 应用专用密码**：IMAP (`imap.gmail.com:993` SSL) + SMTP (`smtp.gmail.com:465` SSL / `587` STARTTLS)，自动跳过 `\Noselect` 容器目录且默认仅同步 `INBOX`（排除 `[Gmail]/All Mail`、`Spam`、`Trash` 防重复拉信与重复消耗 AI 额度）。
  - **Google OAuth 2.0 + Gmail REST API**：RFC 7636 PKCE S256、浏览器绑定与 Redis 一次性防重放 `state`、数据库授权版本号防并发回调竞态、`historyId` 可恢复分页增量同步与 HTTP 404 时间窗口对账、加密令牌自动刷新与 `reauth_required` 重新授权提示，支持 `OUTBOUND_HTTP_PROXY` 出站代理。
  - **邮件拉取与本地归档**：IMAP 使用 `BODY.PEEK[]`，拉取时保留服务器已读状态。Gmail API 通过 REST 接口读取邮件。原始 `.eml` 默认使用 zstd 压缩落盘，附件按 SHA-256 去重存储。

- **云端 AI 自动整理与本地敏感前置拦截（M2）**
  - 对接统一 **OpenAI 兼容接口**（OpenAI / DeepSeek / 通义千问等），自动输出固定 6 类标签（`工作`、`通知`、`账单`、`订阅推广`、`安全验证`、`其他`）、一句话摘要与待办清单，并支持结合上下文的 AI 辅助拟稿。
  - **Local-First 安全红线**：发送给云端模型前必须经过本地 `ai_filter_rules` 规则引擎（发件人黑名单、域名含子域名、敏感关键词）；命中规则的邮件标记为 `blocked_by_rule` 且**严禁发送正文或标题片段出站**，不自动上传附件二进制给模型。

- **高危操作人工审批闭环（M3 / M4）**
  - 发信（`send_mail`）与永久删信（`delete_mail`）均须经 `approvals` 原子 CAS 状态机（`pending -> approved -> executed / rejected / failed / needs_reconciliation`）并绑定工作区作用域 `idempotency_key` 防重，未经前端人工二次确认绝不触发外发或物理删除。
  - 外部网络结果不明时转入 `needs_reconciliation` 人工核对状态，严禁自动重发；永久删信支持可选远端移入垃圾箱（IMAP 前置探测 `MOVE` / `UIDPLUS`，Gmail API 调用 `messages.trash`），写入 `mail_deletion_tombstones` 墓碑防复活，并在零引用时安全清理本地磁盘文件（附 Outbox 延迟重试队列）。

- **高效检索、本地语义搜索与本地回收站（M4 / 语义检索）**
  - **关键词与高级筛选**：基于 PostgreSQL `pg_trgm` GIN 索引支持中英文联合检索、多关键词 AND、高级筛选（发件人、附件、日期区间、搜索范围、AI 分类/拦截状态）、`Ctrl+K` 快捷检索与搜索词高亮。
  - **本地邮件语义检索**：支持 `search_mode=semantic` 与相关度排序（`sort_by=relevance`），基于本地常见邮件句式与精选同义词词表扩展检索并保留专名、品牌与编号等限定条件；邮件助手无引号查询默认启用语义检索，引号内保留精确关键词查询，高级搜索支持两种模式自由切换并高亮实际命中词（`match_excerpt.matched_term`）。
  - **批量管理与回收站**：支持批量已读/未读、星标、本地软删除回收站（不影响远端）与一键恢复。

- **浮窗邮件助手、双语听写与快捷拟稿（M7–M9）**
  - **多形态浮窗与舒展结果布局**：可拖动及键盘移动的圆形悬浮入口，打开后支持桌面自适应浮窗（待命紧凑、有结果自动舒展）、固定侧栏、最大化左右双栏结果视图与移动端底部面板；结果区单层独立滚动，展示命中摘录（`match_excerpt`）、紧凑收件时间/附件数与紧凑型摘录来源分布条（折叠态显示迷你色条预览），切至写信/回复时自动收纳上次结果不干扰编辑。
  - **中英文设备端听写（M8）**：搜索框、助手指令、拟稿要求与邮件正文均支持中文（`zh-CN`）与英文（`en-US`）设备端识别、按需安装语言包与光标处插入，听写语言与邮件成稿语言相互独立。
  - **快捷写信、回复与改稿（M9）**：提供 `POST /ai/drafts/compose`，支持自然语言新写、绑定原信回复、指定成稿语言与多轮改稿；严格沿用工作区鉴权、账号 `ai_enabled` 开关与本地敏感拦截，候选稿由用户主动采用并复用既有人工二次确认审批发信流程。
  - > 当前自动化测试与隔离库/合成邮件验收已覆盖上述能力；手机真机布局、真实浏览器双语录音实测以及真实邮箱/代理联调等剩余验收项详见 [开发进度与实测范围](docs/development-progress.md)。

- **多账户聚合、准实时收信与多用户工作区（M5）**
  - **多账户统一体验**：单工作区绑定多个 QQ / Gmail 账号，支持自定义别名、色标徽章、工作区唯一默认发件账号、写信/回复智能选号与一键全部同步。
  - **准实时收信**：APScheduler 默认每 1 分钟轻量增量轮询（可选秒级下限 30 秒），后端按 `workspace_id` 隔离的 `GET /events/stream`（SSE + 25s 心跳，鉴权后释放 DB 连接）；前端通过 `fetch` 流式读取（Token 仅走请求头不入 URL）、500ms 防抖静默刷新、断线退避重连与标签页切回兜底刷新。
  - **多用户与工作区隔离**：所有业务表保留物理外键与 `workspace_id` 强隔离；默认关闭公网自注册（可通过 `AUTH_ALLOW_SELF_REGISTER=true` 开启或使用 CLI `create-user` 离线建号）；支持多工作区切换与改密原子递增 `token_version` 立即吊销旧 JWT 及旧 SSE 连接。

- **响应式光暗双模式 Web 界面**
  - Next.js App Router 悬浮玻璃拟态设计，适配桌面端与移动端浏览器，支持浅色 / 暗夜一键切换。

## 技术栈

- **后端**：Python 3.11+、FastAPI、SQLAlchemy 2.0、Alembic（`0001`–`0008`）、PostgreSQL 17（`pg_trgm`）、Redis 7、APScheduler、`imapclient`、`httpx`、`zstandard`、`cryptography`（Fernet）、`bcrypt`、`PyJWT`
- **前端**：Next.js 15（App Router）+ React 19 + TypeScript + Tailwind CSS + shadcn/ui + `lucide-react`
- **外部协议与模型**：QQ 邮箱 IMAP/SMTP、Gmail IMAP/SMTP、Google OAuth 2.0 + Gmail REST API、统一 OpenAI 兼容云端 LLM 接口

## 目录结构

```text
.
├── AGENTS.md                       # 项目协作与 Git 工作流规范
├── LICENSE                         # MIT License
├── compose.yaml                    # PostgreSQL 17 + Redis 7 + Migrate + FastAPI 编排
├── .env.example                    # 环境变量配置模板（真实 .env 不提交）
├── docs/
│   ├── engineering-design-v0.2.md  # 一阶段（M0–M3）基线工程设计
│   ├── engineering-design-phase2-v0.3.md # 二阶段（M4–M6）架构演进设计
│   ├── engineering-design-phase3-v0.4.md # 三期（M7–M9）浮窗助手、双语听写与快捷拟稿设计评审稿
│   ├── architecture-constraints.md # 技术选型、安全红线与工程约束
│   ├── development-progress.md     # M0–M9 与语义检索开发进度及验证记录
│   └── engineering-audit-m0-m4-2026-11-27.md # 工程安全与并发审计报告
├── backend/
│   ├── alembic/                    # 数据库迁移脚本（0001–0008）
│   ├── app/
│   │   ├── core/                   # 配置、Fernet/JWT 安全、DB 会话、事件总线、异常与日志脱敏
│   │   ├── auth/                   # JWT 登录/刷新、可选自注册、改密吊销令牌与工作区鉴权
│   │   ├── accounts/               # QQ/Gmail IMAP 绑定、Google OAuth 回调、别名色标与默认发件设置
│   │   ├── providers/              # GenericImap/Smtp、QQ/Gmail 协议实现、OAuth2 与 Gmail REST API、凭据信封
│   │   ├── sync/                   # 倒序分批同步、断点续传、墓碑防复活、historyId 增量与调度器
│   │   ├── mail/                   # MIME 解析、pg_trgm 与本地语义检索（lexicon_data/）、批量操作与附件下载
│   │   ├── ai/                     # 本地前置拦截（rules/）、OpenAI 兼容客户端（llm/）、提示词与快捷拟稿/改稿
│   │   ├── approvals/              # send_mail / delete_mail CAS 审批机、人工核对与零引用删盘
│   │   ├── events/                 # 按工作区隔离的 SSE 实时事件流接口
│   │   ├── models/                 # SQLAlchemy 2.0 业务模型集中定义
│   │   ├── storage/                # StorageBackend 抽象与 LocalDiskStorage（zstd + SHA-256）
│   │   ├── shared/                 # 跨模块共享常量与枚举
│   │   ├── router_registry.py      # 集中路由注册
│   │   ├── cli.py                  # init-owner / create-user 离线管理 CLI
│   │   └── main.py                 # FastAPI 应用入口
│   └── tests/                      # 离线单元测试与集成测试（IMAP/SMTP/OAuth/LLM 全 Mock）
└── frontend/
    └── apps/web/                   # Next.js 多账户收件箱、浮窗邮件助手、双语听写、AI 规则与高危审批 Web 应用
```

## 快速开始

### 1. 配置环境变量

```powershell
Copy-Item .env.example .env
```

> 请按需修改 `.env` 中的 `JWT_SECRET_KEY`、`CREDENTIALS_MASTER_KEY`（可用 `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` 生成）以及 `POSTGRES_PASSWORD` / `DATABASE_URL` 数据库口令（当 `APP_ENV=production` 时，服务启动会强制拒绝默认占位密钥与默认开发口令 `mailos_dev_password`）。
>
> 如需启用 AI 自动整理与拟稿，请填写 `LLM_BASE_URL`、`LLM_API_KEY` 与 `LLM_MODEL`；如需启用 Gmail OAuth 2.0 与代理，请填写 `GOOGLE_OAUTH_*` 与可选 `OUTBOUND_HTTP_PROXY`。

### 2. 启动容器服务（自动执行前置数据库迁移）

```powershell
docker compose up -d --build
```

`compose.yaml` 默认仅在容器内网互通 `postgres` 与 `redis`（不向宿主机公网暴露数据库与缓存端口），并按以下顺序冷启动：
1. 等待 `postgres` 与 `redis` 健康检查通过；
2. 运行一次性前置迁移服务 `migrate`（执行 `alembic upgrade head`）；
3. 待 `migrate` 成功退出（`service_completed_successfully`）后，再启动 `backend` API 与后台同步调度器。

> **本地调试端口说明**：如宿主机客户端确需直连容器内 PostgreSQL 或 Redis，请新建本地不提交的 `compose.override.yaml` 并显式绑定回环地址 `127.0.0.1`（避免暴露到 `0.0.0.0`）：
> ```yaml
> services:
>   postgres:
>     ports:
>       - "127.0.0.1:5432:5432"
>   redis:
>     ports:
>       - "127.0.0.1:6379:6379"
> ```

### 3. 初始化管理员账号（及可选添加用户）

待后端启动就绪后，初始化首个管理员账号与默认工作区（后续拉取新迁移时也可随时执行 `docker compose run --rm migrate`）：

```powershell
$ownerPassword = Read-Host "设置管理员密码" -AsSecureString
docker compose exec backend python -m app.cli init-owner --email your@example.com --password ([System.Net.NetworkCredential]::new('', $ownerPassword).Password)
```

在默认关闭公网自注册（`AUTH_ALLOW_SELF_REGISTER=false`）时，管理员可通过 CLI 为家人或成员创建独立账号与专属工作区：

```powershell
docker compose exec backend python -m app.cli create-user --email member@example.com --workspace-name "Member Workspace"
```

启动后可访问：
- 健康检查：`http://localhost:8000/health`
- Swagger 接口文档：`http://localhost:8000/docs`

### 4. 启动前端收件箱 Web 应用

```powershell
cd frontend/apps/web
npm.cmd install
npm.cmd run dev
```

浏览器打开 `http://localhost:3000` 即可登录、绑定 QQ 邮箱或 Gmail（应用专用密码 / Google OAuth 2.0）、触发同步、配置 AI 拦截规则、通过收件箱或右下角浮窗邮件助手进行语义/关键词检索、双语听写与快捷拟稿，并在人工二次确认后安全发信或永久删信。

### 5. 本地运行测试与构建检查

```powershell
# 后端单元测试与数据库迁移静态 SQL 检查
cd backend
.\.venv\Scripts\pytest.exe -v
.\.venv\Scripts\alembic.exe upgrade head --sql

# Compose 静态配置验证（仓库根目录）
docker compose config --quiet

# 前端单元测试、类型检查与生产构建
cd frontend/apps/web
npm.cmd test
npm.cmd run typecheck
npm.cmd run build
```

### Gmail OAuth 部署

将 `GOOGLE_OAUTH_REDIRECT_URI` 指向浏览器可访问的 API 回调，并提交到 Google OAuth 客户端配置。在同一 API 域名和路径前缀下代理 `POST /accounts/gmail/oauth/launch` 和 `GET /accounts/gmail/oauth/callback`，生产环境使用 HTTPS。前端与 API 分开部署时，将 Web 来源加入 `CORS_ORIGINS`。若前端设置了 `form-action` 内容安全策略，请允许向 API 域名提交授权启动表单。升级时若授权页面已打开，请从账号页重新发起授权。

OAuth 回调的反向代理、网关和 APM 访问日志只记录请求路径及状态码。Nginx 可对回调使用基于 `$uri` 的日志格式，省略包含查询串的 `$request_uri`、`$request` 和 `$args`。日志还应排除 OAuth 启动表单、`X-OAuth-Browser-Proof` 请求头和回调 Cookie。

## 相关文档

- 一阶段基线设计（M0–M3）：[`docs/engineering-design-v0.2.md`](docs/engineering-design-v0.2.md)
- 二阶段演进设计（M4–M6）：[`docs/engineering-design-phase2-v0.3.md`](docs/engineering-design-phase2-v0.3.md)
- 三期浮窗邮件助手设计评审稿（M7–M9）：[`docs/engineering-design-phase3-v0.4.md`](docs/engineering-design-phase3-v0.4.md)
- 工程约束与架构规范：[`docs/architecture-constraints.md`](docs/architecture-constraints.md)
- 开发进度与验证记录：[`docs/development-progress.md`](docs/development-progress.md)
- M0–M4 工程审计报告：[`docs/engineering-audit-m0-m4-2026-11-27.md`](docs/engineering-audit-m0-m4-2026-11-27.md)
- 项目协作规则：[`AGENTS.md`](AGENTS.md)

## License

本项目基于 [MIT License](LICENSE) 开源。
