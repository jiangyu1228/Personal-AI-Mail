# Personal AI Mail OS 开发进度跟踪

> 参考基线：[`docs/engineering-design-v0.2.md`](./engineering-design-v0.2.md) ｜ 二阶段设计：[`docs/engineering-design-phase2-v0.3.md`](./engineering-design-phase2-v0.3.md) ｜ 工程约束：[`docs/architecture-constraints.md`](./architecture-constraints.md)

---

## 邮件助手浮窗结果布局优化 · 2026-12-02

- 修复桌面浮窗宽扁（`50vw × 50dvh`）且嵌套双重滚动导致搜索结果被底部截断、难以完整展示的问题。
- 在 Figma 新增布局优化 v2 画板：[桌面浮窗（搜索结果）](https://www.figma.com/design/qXiR95FRyjdbMGg07R8Uzi?node-id=19-842) · [桌面最大化（双栏结果）](https://www.figma.com/design/qXiR95FRyjdbMGg07R8Uzi?node-id=19-1038)。
- 浮窗按内容动态调整高度：待命态保持紧凑（`496px` 宽自适应高度），有搜索结果时桌面端自动舒展至 `min(44.5rem, calc(100dvh - 24px))`、移动端舒展至 `min(82dvh, 42rem)`；最大化时自动切换为桌面左右双栏（左栏控制/条件/图表，右栏全高结果列表）。
- 消除外层与内层双重滚动，收紧顶栏、模式栏、搜索态输入框及 `MatchChart` 摘录来源条（折叠态显示迷你色条预览，展开态采用紧凑单行图例），并在结果卡片补充紧凑收件时间与附件数提示。切换至写新信/回复模式时将上次搜索结果收纳为可展开提示条，避免干扰拟稿。
- 验证结果：前端 `npm.cmd test` 98/98 通过、`npm.cmd run typecheck` 通过、`npm.cmd run build` 通过、`docker compose config --quiet` 与 `git diff --check` 通过；本机 Docker 后端与前端服务均已更新为最新代码并确认 `GET /health` 与 `http://127.0.0.1:3000` 返回 200。未检查项：未在浏览器中执行真实账号登录后的交互截图复核与手机真机触屏验证。

## 邮件语义检索 · 2026-12-02

- 邮件助手的无引号查询使用本地语义检索，引号内保留关键词查询。收件箱高级搜索可以切换两种模式，语义结果默认按相关度排序，也可选时间排序。
- `GET /mail/messages` 新增 `search_mode=semantic` 与 `sort_by=relevance`，省略模式时仍按关键词查询。语义摘录通过 `match_excerpt.matched_term` 提供实际命中的文字。工作区、账户、字段、附件、日期和回收站筛选继续在计数和分页前生效。
- 语义扩展在本地使用常见邮件句式和精选同义词，保留专名与编号等限定条件。「查理的邮件」保留人名，「邀约 网易邮件」保留品牌词。「邀约邮件」可匹配含「邀请」的邮件。可召回的同义表达受词表与句式覆盖范围影响。[词表来源与复现方式](../backend/app/mail/lexicon_data/SOURCES.md)
- 后端全量 `pytest` 在独立短临时目录下通过 308 项，前端 `npm test` 通过 97 项。`npm run typecheck`、`npm run build`、`alembic upgrade head --sql` 与 `docker compose config --quiet` 均通过。回归覆盖同义与口语命中、专名保留、限定范围、分页排序和旧关键词行为。
- 隔离 PostgreSQL 合成邮箱通过 7 项 HTTP 检查和 8 项 Chrome 检查。「邀请」「邀约」和「有人问我愿不愿意参加」均找到《海棠项目交流会邀请》，页面实际高亮「邀请」。限定海棠项目后仅返回目标邮件，未知项目与不同人名均返回零封。引号查询只返回包含「邀约」的邮件，清除条件后助手和主列表均恢复 4 封。
- 本机正式服务仍在运行未提供语义检索参数的版本，原真实邮箱浏览器会话未能重新连接。修复后的实邮召回和大批量历史邮件检索耗时待测。

## 三期邮件助手 · 2026-12-01

快速检索、双语听写和快捷拟稿均已实现，已验与待验场景记录在 M7–M9 检查表。实施参考[三期开发设计评审稿](./engineering-design-phase3-v0.4.md)。

### 当前浮窗

- 收起时只显示随浅色与深色主题切换的圆形邮件图标，可用鼠标、触屏或方向键移动，按 Home 回右下角。图标位置在当前页面保留，视口变化后也会调整到可见范围。
- 点击图标后，桌面浮窗默认约占视口四分之一，可拖动标题区或固定为侧栏。手机以全宽底部面板打开。窗口支持最大化、还原、最小化和关闭，最小化后恢复上次布局，关闭后下次以默认尺寸打开。切换窗口尺寸保留已输入的指令。
- 找邮件、写新信和回复共用操作栏与输入区，结果可独立滚动。搜索有结果时默认展开当前页摘录来源图表，图例显示各来源数量及无摘录项。翻页保留折叠状态，新搜索恢复默认状态，零命中时隐藏图表。浮窗与图表动效遵循系统的减少动态效果设置。

### 实现阶段验证

- 前端测试初次实施时 86 项通过，交互优化后 89 项通过。TypeScript 检查、Next.js 生产构建、Alembic 离线迁移及 Compose 静态配置检查通过。后端全量 pytest 208 项通过，出现 1 条 Starlette 弃用提示。同步回归测试使用临时 SQLite 文件库隔离轮询后台任务与断言查询的事务。
- 本地浏览器使用合成邮件，验证了指针与键盘移动、边缘松手、拖动中视口缩放、最大化时的焦点、浅深主题、固定侧栏、减少动效及 390px 底部面板与触屏模拟。检索、拟稿及双语听写的验收范围见下方检查表。
- PostgreSQL 17.12 隔离库使用两万封合成邮件，交替测量 20 轮。开启摘录前后结果总数和当前页顺序一致，每页均为 3 条查询。两字查询“发票”的 P95 从 355.46 ms 到 294.98 ms，三字查询“报销单”从 344.34 ms 到 351.14 ms，增幅约 2%。两项均满足设计建议的 20% 上限。

### 历史交互迭代

- 交互初版增加了标题拖动、位置复位和默认折叠的摘录图表。
- 易用性迭代试用了深色入口与文字「拖动」按钮，并引入附件快捷搜索和默认展开的分布图。Figma 画板保留这一轮原型。[待命画板](https://www.figma.com/design/qXiR95FRyjdbMGg07R8Uzi?node-id=9-886) · [搜索结果画板](https://www.figma.com/design/qXiR95FRyjdbMGg07R8Uzi?node-id=3-307)

## 里程碑总览

| 阶段 | 目标 | 状态 | 完成日期 |
| :--- | :--- | :--- | :--- |
| **M0** | 工程底座与存储就绪（Compose、数据库迁移、JWT 鉴权、LocalDiskStorage、CLI） | **已完成** | 2026-11-25 |
| **M1** | QQ 邮箱同步引擎与纯文本收件箱（账号绑定、IMAP 倒序分批、MIME 解析、Next.js 收件箱） | **已完成** | 2026-11-26 |
| **M2** | 云端 AI 自动整理与敏感拦截（拦截规则、OpenAI 兼容接口结构化输出、自动流水线、Web AI 视图） | **已完成** | 2026-11-26 |
| **M3** | SMTP 发信与人工审批闭环（AI 拟稿、审批状态机幂等、QQ SMTP 执行、发送前二次确认弹窗） | **已完成** | 2026-11-26 |
| **M4** | 二阶段：高效查询、批量管理与永久删除审批闭环（`pg_trgm` 检索、回收站、墓碑防复活、`delete_mail` 审批） | **已完成** | 2026-11-27 |
| **M5** | 二阶段：多账户统一体验与准实时收信（多邮箱聚合、别名色标、全部同步、1 分钟轮询 + SSE、多用户工作区与改密令牌吊销） | **已完成** | 2026-11-28 |
| **M6** | 二阶段：Gmail 接入与多服务商协议层演进（协议基类、Gmail IMAP/SMTP、OAuth2 + Gmail API） | **已完成** | 2026-11-28 |
| **M7** | 三期浮窗邮件助手与快速检索 | **已实现**，手机真机布局待验 | 2026-12-01 |
| **M8** | 中文与英文设备端听写 | **已实现**，两种语言实录待验 | 2026-12-01 |
| **M9** | 快捷写信、回复与改稿 | **已实现**，真实服务联调待验 | 2026-12-01 |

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
- [x] 新增 Alembic 迁移 `0005_multi_account_metadata`，为 `email_accounts` 增加别名、色标与默认发件标记，并约束每工作区最多一个默认发件账号。`0003` 和 `0004` 已用于 M0–M4 审计整改，M5 迁移接续 `0004_storage_cleanup_queue`。
- [x] 新增 `PATCH /accounts/{account_id}` 和 `POST /sync/trigger-all`。账号与邮件列表追加展示字段，保留原有单账号同步、查询参数和发信审批契约。
- [x] 升级聚合收件箱，提供账号分组与未读计数、邮件色标、一键全部同步，以及优先当前账号或默认账号的写信选号和优先原账号的回复选号。
- [x] 默认每分钟增量轮询（秒级覆盖下限 30 秒），缺失 `UIDNEXT` 时回退为增量搜索。`WorkspaceEventBus` 按工作区发布提交后的通知，`GET /events/stream` 鉴权后释放连接、维持 25 秒心跳，在转发事件前用短会话复核成员权限。前端使用 `fetch` 读取事件流，静默刷新、读空闲超时后退避重连，并在标签页切回时兜底刷新。
- [x] M5.2 新增 `GET /auth/capabilities`、`POST /auth/register`、`POST /auth/change-password` 和管理员 CLI `create-user`。自注册默认关闭，开启后注册会原子创建用户、专属工作区、owner 成员关系与默认 AI 拦截规则。顶栏与全部业务子页面支持按成员权限切换工作区、修改密码和退出。
- [x] 完成 M5 代码审查全量整改：新增迁移 `0006_user_token_version`（改密原子递增 `token_version` 立即失效旧 Access/Refresh Token 与旧 SSE 连接，并返回新令牌对供当前会话无缝轮换）；手动/批量同步改为非阻塞直接提交专用线程池并补齐派发失败回写 `failed`；兼容历史混合大小写邮箱登录与歧义防护；补齐 `/accounts`、`/approvals`、`/settings/ai-rules` 顶栏 `UserMenu`；首页消费 `sync.status`、避免首屏 SSE 首次 `onOpen` 冗余刷新并消费清除 `aiRefreshTarget`；修复 `init_owner` 补建工作区 `slug` 去重与测试 `.env` 隔离。

### M6：二阶段——Gmail 接入与多服务商协议层演进
- [x] 抽象 `GenericImapProvider` / `GenericSmtpProvider` 与 `CredentialEnvelope`，新增 Alembic 迁移 `0007_gmail_provider_creds`（`credential_format`、`token_expires_at`、`sync_states.remote_cursor`；注：`0003`–`0006` 已用于 M0–M4 审计整改与 M5 交付）
- [x] M6.1：实现 `GmailImapProvider` / `GmailSmtpProvider`（465 SSL + 587 STARTTLS 安全升级），兼容扩展 `POST /accounts/imap` 支持 `imap_gmail`、`\Noselect` 跳过与 `[Gmail]/All Mail` 防重规则，前端支持 QQ/Gmail 分服务商引导绑定与标识展示
- [x] M6.2（按需演进）：实现 Google OAuth 2.0 PKCE/state 回调、加密令牌自动刷新、`OUTBOUND_HTTP_PROXY` 代理支持、`GmailApiProvider` / `GmailApiSender` 与 `reauth_required` 状态提示
- [x] M6 审查整改：Gmail 可恢复分页、OAuth 浏览器绑定与目标账号校验、凭据并发保护、回调日志脱敏、发信与远端移信结果核对

### M7 · 浮窗与快速检索

- [x] 接入桌面浮窗、固定侧栏和移动端底部面板。支持中英文检索、可编辑筛选条件和「找有附件的邮件」快捷操作，条件冲突时可确认是否替换。
- [x] 扩展 `GET /mail/messages`，支持按需返回正文、主题、发件人或 AI 摘要的纯文本命中摘录 `match_excerpt`，沿用工作区、账号与回收站范围并保留原 `snippet` 字段。
- [x] 浏览器合成邮件覆盖附件检索、分页、零命中和图表比例。后端回归覆盖摘录内容、结果排序、查询次数、工作区与回收站隔离。
- [ ] 在手机真机上验证触屏拖动、软键盘展开后的输入区和面板布局。

### M8 · 中英文设备端听写

- [x] 搜索框、助手指令、拟稿要求和邮件正文均可选择中文 `zh-CN` 或英文 `en-US`。分别检查设备端语言包状态，支持由用户发起安装。最终识别片段插入当前光标，听写语言与邮件成稿语言可独立选择。
- [x] 模拟识别覆盖光标插入、重复最终片段、停止与取消、麦克风拒绝、语言包状态及过期回调。测试浏览器对两种语言均返回不可用。
- [ ] 在目标桌面和手机浏览器分别验证中英文语言包、麦克风授权与真实录音，记录浏览器版本及短句、人名和数字的识别结果。

### M9 · 快捷写信、回复与改稿

- [x] 新增 `POST /ai/drafts/compose`，支持写新信、选定成稿语言和继续改稿。复用工作区鉴权、账号 AI 开关、本地拦截与模型客户端，兼容原回复拟稿入口。
- [x] 回复一直绑定原邮件和发件账号。候选稿由用户主动采用，收起后可在同一页面继续编辑，发送复用现有人工审批和幂等校验。
- [x] 用合成邮件验证了中文查找上周的带附件报价、选定原信、按中文要求拟出英文候选稿、手动改字与最终核对。模拟审批只创建一次，保留了收件地址、回复对象和最后的手改内容。SMTP 和模型均使用测试替身。
- [ ] 在真实邮箱与目标模型环境验收拟稿和人工审批发送。

---

## 更新记录

- **2026-12-02** 更新 [README.md](../README.md) 仓库主页说明，补充本地语义检索、三期浮窗邮件助手（自适应结果高度、最大化双栏、紧凑摘录分布条）、中英文设备端听写、快捷写信/回复/改稿、目录结构与三期设计文档链接，并将邮件助手浮窗布局优化与说明更新按 `--no-ff` 合入 `dev` 与 `main`。

- **2026-12-01** 补齐 M7–M9 的实施记录与验收清单，记录本轮浮窗的图标、拖动、窗口控制、主题与图表行为，以及剩余的设备和真实服务验收项。

- **2026-12-01** 完成三期设计评审稿，核对邮件检索、回复拟稿、编辑器及发送审批接口的复用范围，列出新增能力和双语验收场景。[三期浮窗邮件助手开发设计评审稿](./engineering-design-phase3-v0.4.md)

- **2026-11-30** 面向公开仓库更新 README，加入邮件整理流程图、首次体验路径，并调整建号示例。公开预检对本地各引用可达的 72 个提交及关联对象进行常见密钥格式检查，并在本机比对 3 项非模板配置值，未命中；历史文件名检查未发现真实 `.env` 或常见邮件归档、数据库备份文件。范围不含 GitHub 托管的构建产物、日志、议题和发布附件。公开前仍需维护者核对这些内容及团队资料授权。

- **2026-11-30** 调整邮箱账号管理与 AI 拦截规则布局。两个页面以现有列表为主，新增表单按需展开，接入说明和规则提示随相关字段展示。前端测试 57 项通过，类型检查、生产构建和 `git diff --check` 通过。在模拟会话及空列表下用浏览器验证 390px、1280px 两种宽度，两页表单均可展开和收起，展开时页面无横向溢出。本次未联调真实邮箱和规则写入；M6 的真实 Google OAuth、Gmail API 和生产代理验收仍待进行。

- **2026-11-29** 完成 M6 审查八项整改及独立复审。Gmail 首次同步、增量及 404 对账均保存续页令牌和未入库邮件。既有账号先读取仍可用的历史，再对配置日期窗口做一次对账，全部提交后推进游标。OAuth 启动绑定已鉴权浏览器和可信 Web 来源，回调复核用户、工作区和重授权目标。新增迁移 `0008_gmail_oauth_revision`，以数据库授权版本处理断开和重新授权的先后顺序，覆盖时钟回拨导致旧回调恢复连接的复审问题。令牌刷新仅回写发起时使用的凭据版本。Gmail 发信结果不明时转人工核对，删信逐封核验审批状态并保存已确认和迟到的远端回执。Uvicorn 回调访问日志去除查询串，代理日志约束见 [部署说明](../README.md#gmail-oauth-部署)。
  - 后端 `pytest -v` 172 项、前端 `npm test` 57 项通过。`npm run typecheck`、`npm run build`、`alembic upgrade head --sql`、`docker compose config --quiet` 和 `git diff --check` 均通过。
  - 一次性 PostgreSQL 17.12 上的 M6 专项 27 项通过。在线验证 `0007 → 0008 → 0007 → 0008`，既有账号及加密凭据记录保留。配合 Redis 7.4.12 和模拟 Google，浏览器跨站验证了首次绑定、缺少会话 Cookie 拒绝、选错账号拒绝和原账号重授权，确认四次 Uvicorn 回调访问日志均省略查询串。
  - 后续验收为真实 Google OAuth、Gmail API 和生产代理联调。升级前已打开的授权流程需重新发起，历史对账范围受账号配置的初始回填窗口约束。

- **2026-11-28**：完成 **M6.2 Google OAuth 2.0 + Gmail REST API 与出站代理支持**（M6 里程碑全量达成）。后端新增 `providers/gmail_oauth.py`（RFC 7636 PKCE S256、基于 Redis `SET EX` + `GETDEL` 的一次性防重放 `OAuthStateStore`、`OUTBOUND_HTTP_PROXY` 代理支持、按 `account_id` 细粒度锁的无事务令牌自动刷新及遇 `invalid_grant` 自动降级 `reauth_required`）与 `providers/gmail_api.py`（`GmailApiProvider` 支持 `format=raw` 拉信、`users.history.list` `historyId` 增量与 HTTP 404 时间窗口降级对账、`messages.trash` 远端移入垃圾箱；`GmailApiSender` 复用 `build_mime_email` 防头注入并发信）；新增 `GET /accounts/capabilities`、`GET /accounts/gmail/oauth/authorize`、`GET /accounts/gmail/oauth/callback`（重定向 URL 零 Token/密钥暴露，重授权时自动保留既有 `refresh_token` 并修复 SQLite/UTC `initial_cutoff_at` 比较）；同步与审批引擎无缝扩展支持 `gmail_oauth`（含墓碑防复活、`send_mail` / `delete_mail` 审批闭环与 `gmail_reauth_required` 跳过拦截）；前端 `/accounts` 升级支持 Gmail OAuth 2.0 授权引导、回调状态提示与 `reauth_required` 一键重新授权，首页侧边栏同步展示「需重授权」提醒。实测验证：后端 `pytest -v` 148/148 通过、`alembic upgrade head --sql` 通过、`docker compose config --quiet` 通过、前端 `npm.cmd test` 57/57、`npm.cmd run typecheck`、`npm.cmd run build` 均通过。未运行项：真实 PostgreSQL 17 / Redis 7 在线联调、外网真实 Google Cloud OAuth 2.0 / Gmail REST API（含代理）实测及浏览器手工 E2E 验收。二阶段 M4–M6 全部里程碑已达成。
- **2026-11-28**：完成 **M6 协议层演进与 M6.1 Gmail IMAP/SMTP 接入**。抽取 `GenericImapProvider`（保留 `BODY.PEEK[]`、`MOVE`/`UIDPLUS` 前置探测与不完整/缺失 UID 区分）、`GenericSmtpProvider`（支持 465 SSL 与 587 STARTTLS，均强制 TLS 证书链与主机名校验）与零回显 `CredentialEnvelope`（兼容 `raw_secret` 与 `oauth2_json`）；新增 Alembic 迁移 `0007_gmail_provider_creds`（为 `account_credentials` 追加 `credential_format`、`token_expires_at`，为 `sync_states` 追加 `remote_cursor`）；实现 `GmailImapProvider` / `GmailSmtpProvider` 并扩展服务商工厂与 `POST /accounts/imap`（默认 `"imap_qq"` 100% 向后兼容，`imap_gmail` 校验 16 位去空格应用专用密码、拦截同邮箱跨服务商误覆写、跳过 `\Noselect` 容器且仅对 `INBOX` 开启默认同步，防 `[Gmail]/All Mail` 重复拉信与重复 AI 消耗）；前端 `/accounts` 升级为 QQ/Gmail 分服务商引导绑定与服务商徽章展示并适配首页文案。实测验证：后端 `pytest -v` 144/144 通过、`alembic upgrade head --sql`（`0001 -> 0007_gmail_provider_creds`）通过、`docker compose config --quiet` 通过、前端 `npm.cmd test` 55/55、`npm.cmd run typecheck`、`npm.cmd run build` 均通过。未运行项：真实 PostgreSQL 17 在线迁移联调、外网真实 Gmail IMAP/SMTP 与云端 LLM 实测及浏览器手工交互验收。下一步按需推进 M6.2（Google OAuth 2.0 + Gmail REST API + 出站代理）。
- **2026-11-28** 完成 M5 代码审查全量整改（9 项：1 项 P1 + 3 项 P2 + 5 项 P3/测试隔离）。核心加固包括：手动与批量后台同步取消 `BackgroundTasks` 长等待改为非阻塞提交专用线程池并兜底派发失败回写 `failed`，消除 HTTP/1.1 Keep-Alive 队头阻塞；新增 Alembic 迁移 `0006_user_token_version` 实现改密后原子吊销全部旧 Access/Refresh Token 与旧 SSE 长连接，并由 `POST /auth/change-password` 返回新令牌对供前端无缝轮换（前端同时兼容 `204`）；修复历史混合大小写邮箱小写登录与多条冲突歧义防护；在 `/accounts`、`/approvals`、`/settings/ai-rules` 顶栏统一接入含当前工作区标识的 `UserMenu`；首页消费 `sync.status` 事件、消除首次 `onOpen` 冗余请求与 `aiRefreshTarget` 重复拉取；补齐未知色标展示兜底、CLI `init_owner` 补建工作区 `slug` 去重及 `backend/tests/conftest.py` 调度开关隔离。实测验证：后端 `pytest -v` 137/137（`backend/` 与仓库根目录双向均通过）、`alembic upgrade head --sql`（`0001 -> 0006`）、`docker compose config --quiet`、前端 `npm test` 53/53、`npm run typecheck`、`npm run build` 均通过。未运行项：真实 PostgreSQL 17/Redis 7 在线联调、外网 QQ IMAP/SMTP/云端 LLM 实测及浏览器实机多标签交互复测。下一步为 M6.1 Gmail 接入（迁移编号顺延为 `0007`）。
- **2026-11-28** 完成 [M5.2 多用户注册与工作区切换](./engineering-design-phase2-v0.3.md#2-m52-多系统用户登录与工作区切换兼容扩展)。复用既有身份表和工作区鉴权，保留历史账号登录。独立审查后修复跨标签页令牌串用、签发失败时的注册回滚、注册成功后自动登录失败提示、旧工作区的附件与延迟通知、管理员建号邮箱冲突和旧版会话存储兼容。后端 `pytest -v` 131 项、前端 `npm test` 52 项通过，`npm run typecheck`、`npm run build`、`alembic upgrade head --sql`、`docker compose config --quiet` 通过。一次性 PostgreSQL 17.12 验证在线迁移、关闭自注册时 CLI 建号、并发注册和并发改密。浏览器验证注册开关、新旧密码登录、双标签页切换后清除旧邮件与草稿、选择持久化、移动端暗色菜单及跨标签退出。改密后已签发 JWT 继续遵循现有有效期和刷新规则。生产环境和真实外部服务未联调，下一步为 M6.1 Gmail 接入。
- **2026-11-28** 完成 M5.1 多账户统一体验与 M5.3 准实时收信及独立审查。统一批量同步与默认发件人设置的加锁顺序，修复撤权后事件转发、缺失 `UIDNEXT` 漏收、同步中断或失败状态写入异常时已提交邮件漏分析、后台同步占用请求线程、令牌刷新竞态与临时失败、流静默和旧列表覆盖星标的问题。后端 `pytest -v` 115 项、前端 `npm test` 41 项通过，`npm run typecheck`、`npm run build`、`alembic upgrade head --sql`、`docker compose config --quiet` 均通过。一次性 PostgreSQL 17.12 验证了既有账号迁移、回滚重升、并发默认发件切换和同步入队，并强制交错验证了批量同步与默认发件设置。浏览器配合模拟 IMAP 和 LLM 验证了双账号同步、账号设置与智能选号、静默刷新、标签页切回及保留阅读和草稿，并用延迟的列表响应复验星标不会回退。真实 QQ IMAP/SMTP、云端 LLM、生产代理及负载尚未验证。事件总线为进程内实现。可选 M5.2 多用户扩展待排期，M6 Gmail 接入待开发。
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
