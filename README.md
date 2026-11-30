# Personal AI Mail OS

面向个人的智能邮箱助手（MVP v0.2）：优先聚焦 **QQ 邮箱（IMAP / SMTP 16 位授权码）** 增量同步、**云端 LLM 自动整理（分类 / 摘要 / 待办）与敏感前置拦截**，以及 **发信/删信人工审批闭环**。

## 核心特性（规划与基线）

- **QQ 邮箱同步引擎**：基于 `imapclient`（993 SSL）使用 `BODY.PEEK[]` 倒序分批拉取近 3 个月邮件（不改服务器已读状态），支持断点续传与 `UIDNEXT` 增量同步；原始 `.eml` 默认以 zstd 压缩保存至本地存储并校验 SHA-256。
- **AI 出站前置拦截**：在组装 Prompt 发往云端 OpenAI 兼容模型（DeepSeek / 通义千问 / OpenAI 等）前，先经过本地规则引擎（发件人、域名黑名单、敏感关键词），命中规则的邮件标记为 `blocked_by_rule` 且不出站；首期不自动上传附件二进制给模型。
- **高危操作人工审批闭环**：AI 拟稿或手动回复仅写入 `approvals` 待审批状态，前端弹窗二次确认后才通过 QQ SMTP（465 SSL）真实发送，并绑定幂等键防重。
- **多租户隔离底座**：所有业务数据表均包含 `workspace_id` 隔离外键与 UTC `timestamptz`，后端通过 JWT 与服务端工作区依赖强校验。

## 技术栈

- **后端**：Python 3.11+、FastAPI、SQLAlchemy 2.0、Alembic、PostgreSQL 17、Redis 7、APScheduler、`zstandard`、`cryptography`（Fernet）
- **前端**：Next.js（App Router）+ TypeScript + Tailwind CSS + shadcn/ui
- **外部协议与模型**：QQ 邮箱 IMAP/SMTP（16 位授权码）、统一 OpenAI 兼容接口

## 目录结构

```text
.
├── AGENTS.md                       # 项目协作与 Git 工作流规范
├── compose.yaml                    # PostgreSQL 17 + Redis 7 + FastAPI 编排
├── .env.example                    # 环境变量配置模板（真实 .env 不提交）
├── docs/
│   ├── engineering-design-v0.2.md  # 基线工程设计与节点分工
│   ├── architecture-constraints.md # 技术选型、安全红线与工程约束
│   └── development-progress.md     # 开发进度与检查表
├── backend/
│   ├── alembic/                    # 数据库迁移脚本
│   ├── app/
│   │   ├── core/                   # 配置、安全加密、数据库、统一异常、中间件、日志脱敏
│   │   ├── auth/                   # JWT 登录、刷新与工作区鉴权依赖
│   │   ├── accounts/               # QQ 邮箱绑定、16 位授权码加密与断开连接
│   │   ├── providers/              # MailProvider 抽象与 QQImapProvider 实现
│   │   ├── sync/                   # 倒序分批同步引擎、断点续传与 APScheduler 调度
│   │   ├── mail/                   # MIME 解析器、收件箱查询与附件安全下载
│   │   ├── models/                 # SQLAlchemy 2.0 核心业务模型（集中导出）
│   │   ├── storage/                # StorageBackend 抽象与 LocalDiskStorage
│   │   ├── shared/                 # 跨模块共享常量与枚举
│   │   ├── ai/                     # AI 领域（rules / llm / prompts，M2 实现）
│   │   ├── router_registry.py      # 集中路由注册
│   │   ├── cli.py                  # 初始化 owner 账号 CLI
│   │   └── main.py                 # FastAPI 应用入口
│   └── tests/                      # 单元测试（Mock 外部网络）
└── frontend/
    └── apps/web/                   # Next.js 统一收件箱与 QQ 账号管理 Web 应用
```

## 快速开始（M0 后端底座）

### 1. 配置环境变量

```powershell
Copy-Item .env.example .env
```

> 请按需修改 `.env` 中的 `JWT_SECRET_KEY`、`CREDENTIALS_MASTER_KEY`（可用 `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` 生成）以及 `POSTGRES_PASSWORD` / `DATABASE_URL` 数据库口令（当 `APP_ENV=production` 时，服务启动会强制拒绝默认占位密钥与默认开发口令 `mailos_dev_password`）。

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

### 3. 初始化 Owner 账号

待后端启动就绪后，初始化首个管理员账号与默认工作区（后续拉取新迁移时也可随时执行 `docker compose run --rm migrate`）：

```powershell
docker compose exec backend python -m app.cli init-owner --email your@qq.com --password YourPassword123!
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

浏览器打开 `http://localhost:3000` 即可登录、绑定 QQ 邮箱授权码、触发同步并浏览纯文本邮件与下载附件。

### 5. 本地运行测试与构建检查

```powershell
# 后端单元测试
backend\.venv\Scripts\pytest.exe -v

# 前端单元测试、类型检查与构建
cd frontend/apps/web
npm.cmd test
npm.cmd run typecheck
npm.cmd run build
```

### Gmail OAuth 部署

将 `GOOGLE_OAUTH_REDIRECT_URI` 指向浏览器可访问的 API 回调，并提交到 Google OAuth 客户端配置。在同一 API 域名和路径前缀下代理 `POST /accounts/gmail/oauth/launch` 和 `GET /accounts/gmail/oauth/callback`，生产环境使用 HTTPS。前端与 API 分开部署时，将 Web 来源加入 `CORS_ORIGINS`。若前端设置了 `form-action` 内容安全策略，请允许向 API 域名提交授权启动表单。升级时若授权页面已打开，请从账号页重新发起授权。

OAuth 回调的反向代理、网关和 APM 访问日志只记录请求路径及状态码。Nginx 可对回调使用基于 `$uri` 的日志格式，省略包含查询串的 `$request_uri`、`$request` 和 `$args`。日志还应排除 OAuth 启动表单、`X-OAuth-Browser-Proof` 请求头和回调 Cookie。

## 相关文档

- 工程设计基线：[`docs/engineering-design-v0.2.md`](docs/engineering-design-v0.2.md)
- 工程约束与架构规范：[`docs/architecture-constraints.md`](docs/architecture-constraints.md)
- 开发进度跟踪：[`docs/development-progress.md`](docs/development-progress.md)
- 项目协作规则：[`AGENTS.md`](AGENTS.md)

## License

本项目基于 [MIT License](LICENSE) 开源。
