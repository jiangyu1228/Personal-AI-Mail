# 项目协作规则（Personal AI Mail OS）

## 工作边界

- 使用中文沟通；完成报告说明实际修改、检查结果、未检查项与风险。
- 只读取当前任务需要的内容，保留团队原始资料和所有无关的未提交改动。
- 原始需求与基线设计文档（如 [`docs/engineering-design-v0.2.md`](docs/engineering-design-v0.2.md)）作为参考基线保持只读；需求补充、纠错和设计调整记录在独立的衍生文档中，并保留对原文档的引用。
- 未收到用户明确的实施指令（如“开始”“执行”“行动”或明确要求修改具体内容）前，仅可讨论、分析、读取和提出方案，禁止修改代码或项目文件。
- 收到实施指令后，在已授权范围内自主推进；仅需求实质不明、破坏性操作或越权时询问。讨论方案、询问可行性或认可建议均不视为实施授权。
- 用户限定的文件、目录和操作范围优先；授权一个任务不等于授权顺手清理。
- 本文件只保存持久、可操作的规则；进度、现状和未实现状态不写入规则。
- `.env` 不纳入 Git 提交（保留在 `.gitignore`），仅提交不含真实凭据的 `.env.example` 模板。

## 修改与依据

- 先用 `rg`、`rg --files` 定位相关内容，再按需读取；避免全仓扫描输出。
- 修改前确认调用方、测试、配置和接口影响，按现有分层完成最小修改。
- 优先复用业务服务、现有组件、标准库和已安装依赖；不为少量代码新增抽象或依赖。
- 必要的新依赖、未知 API 和易变技术结论以官方文档核实，说明依据与限制。
- 保留原有校验、错误处理、安全和无障碍行为；修复共同根因。
- 公共函数及非平凡的内部函数编写中文文档字符串或等效文档注释，说明用途及代码本身无法表达的约束；关键逻辑按需注释原因和注意事项，避免重复描述代码。
- 不自行引入未约定的框架、库、目录体系、交付策略或分支约定。
- 代码和文档任务按下节流程提交、合并到本地 `dev` 并及时推送到远端 `origin/dev`；合并到 `main` 需另行授权，不添加虚构署名或未经授权的共同作者信息。
- 每次开发任务完成后，须及时将完成情况、验证结果与下一步状态同步更新至 [`docs/development-progress.md`](docs/development-progress.md)。

## 代码变更影响控制

- **核心原则：局部需求局部实现，公共能力谨慎修改；不得为了满足当前需求而无意破坏其他已有功能。**
- 修改函数、类、模块或接口前，先识别其调用方、依赖方及行为契约；不能仅凭“找到了定义”就判断修改范围。
- 优先使用 `rg` / `rg --files` 定位文本和文件；静态分析无法确认动态调用、依赖注入（如 FastAPI `Depends`）、运行时注册或定时任务调度关系时，应标记为潜在依赖，并结合配置、测试和运行时行为进一步核实；不得将“未发现静态引用”等同于“不存在依赖”。
- 私有代码且仅服务于当前功能时，可在任务范围内直接修改。
- 被多个功能依赖的公共代码（如 `app/core/`、`app/auth/`、`app/storage/`、`app/providers/`、`app/models/`），修改前必须评估影响范围，并检查相关调用方、测试、配置和接口。
- 公共函数、公共接口及核心业务逻辑默认保持既有行为契约和向后兼容性；不得擅自改变已有调用方依赖的输入、输出、异常、权限或副作用语义。
- 满足新需求时，优先考虑在原接口上进行兼容性扩展；必要时使用适配器或新增独立接口。新增参数应提供兼容旧调用方的默认行为。
- 未经用户明确授权，不得擅自引入破坏性变更；需求边界或迁移方式不明确时，标记冲突位置、依赖方、潜在影响及可选方案，并等待用户确认。
- 修改完成后，验证所有受影响的调用方及关键行为；按需补充单元测试、集成测试和回归测试，覆盖正常、异常及兼容路径。
- 完成报告说明：修改了哪些公共或私有接口、识别到哪些依赖方、采取了什么兼容措施、执行了哪些验证，以及仍未验证的风险。

## Git 工作流（dev 集成分支）

- 始终在原仓库目录工作，禁止创建、使用或切换额外的 Git 工作树（worktree）；不自动 stash、reset 或 clean，不强推或重写共享历史。

1. **检查和同步**：检查分支及工作区，保留无关改动。核实远端 `origin`（`https://github.com/jiangyu1228/Personal-AI-Mail.git`）；若尚未创建本地 `dev` 分支，可从当前基线初始化 `dev`。
2. **开发和提交**：从最新 `dev` 创建 `feat/<task>`、`fix/<task>` 等任务分支，不直接在 `dev` 或 `main` 开发。完成全部要求并通过适用检查后，只暂存本任务改动，审查暂存 diff 再提交；提交说明使用简洁准确的中文。
3. **合并准则**：分支合并使用 `git merge --no-ff`，合并信息包含任务分支名或任务名称；不使用 Squash Merge 或 Rebase Merge，不通过 rebase 改写任务分支。冲突语义明确且可验证时自行解决，禁止用 ours/theirs 全量覆盖或删除他人代码；业务含义、安全或数据兼容性无法判断时说明具体文件和备选方案。
4. **同步和合并**：切换到 `dev`，若远端 `origin/dev` 有新提交先 `git merge --no-ff origin/dev` 并入，再用 `git merge --no-ff` 合并任务分支并验证。
5. **推送**：每次开发任务合并到 `dev` 并验证通过后，**直接执行 `git push origin dev` 及时推送到远端**，无需等待用户额外指令。
6. **清理和报告**：`dev` 合并与推送验证后，确认任务分支的提交均已包含在本地 `dev` 中，再删除本次任务创建的本地任务分支。不得自动删除 `dev`、`main`、`master`。完成报告列出分支、提交 hash、检查、推送状态及分支清理结果。

- 合并 `dev` 到 `main` 需用户另行授权；获准合并时同样使用 `--no-ff`，合并后推送 `origin/main`。

## 架构与业务边界

- **技术栈**：Next.js（App Router + TypeScript + Tailwind CSS + shadcn/ui）、FastAPI、PostgreSQL 17、Redis、APScheduler、本地磁盘存储（`LocalDiskStorage` + zstd）、QQ 邮箱（IMAP/SMTP 16 位授权码）、统一 OpenAI 兼容接口（云端 LLM）。
- **模块化单体**：业务按领域组织在 `backend/app/` 下（`auth`、`accounts`、`providers`、`sync`、`mail`、`storage`、`ai`、`approvals`），避免按技术层拆成碎片服务。
- **分层边界**：路由（`router.py`）只负责协议适配与参数校验；业务规则集中在服务层（`service.py`）；所有邮箱协议操作通过 `MailProvider` 抽象，所有文件读写通过 `StorageBackend` 抽象。
- **数据库规范**：
  - 使用 PostgreSQL 17，**保留物理外键约束**以保证级联删除与引用完整性；所有业务表含 UUID 主键、`workspace_id` 隔离外键与 `timestamptz`（UTC）。
  - 数据表先用 SQLAlchemy 2.0 语法定义模型，再通过 Alembic 迁移脚本建表；日常增删改查使用 SQLAlchemy ORM/Core，禁止直接执行原生 SQL 建表或业务增删改查。
  - 仅在数据库初始化、迁移、锁及健康检查（如 `SELECT 1`）确实无法用 ORM 表达时才使用必要原生 SQL，且必须参数化输入。
- **外部输入校验**：云端 LLM 返回值（分类、摘要、待办、拟稿）与外部邮件 MIME 内容均按不可信输入校验与清洗，不能直接变成身份、权限或自动执行副作用。

## 身份、授权与数据范围

- 身份认证采用 JWT（`POST /auth/token`、`/auth/refresh`），权限与数据范围通过 FastAPI 依赖（`get_current_user`、`get_current_workspace`）在服务端构造与校验，不信任客户端自报权限。
- 无有效凭据返回 `401`，无权访问目标工作区返回 `403`；工作区校验失败时 fail closed，禁止降级放行。
- 邮件列表、详情、附件下载、同步状态、AI 规则、AI 分析结果与审批操作**全部必须在查询与访问前落实 `workspace_id` 范围限制**，不能先查出数据再由前端过滤。
- QQ 邮箱 16 位授权码必须经 Fernet 加密存储于 `account_credentials`，**任何 API、错误响应或日志中严禁回显明文凭据**。

## 写入、AI 与敏感资料

- **同步与写入幂等**：IMAP 拉取必须使用 `BODY.PEEK[]`（不改服务器已读状态），基于 `remote_key` 做唯一约束去重；分批同步游标与 `resume_state` 每批事务落库，保证中断可续传。
- **AI 出站前置拦截**：在组装 Prompt 发送给云端 LLM 前，必须先过本地 `ai_filter_rules` 规则引擎；命中规则的邮件标记为 `blocked_by_rule`，**严禁发送正文或标题片段到云端**。首期不自动上传附件二进制给模型。
- **高危操作审批闭环**：发信（`send_mail`）与永久删信（`delete_mail`）必须经 `approvals` 状态机（`pending` -> `approved` -> `executed`）且绑定 `idempotency_key`，未经前端人工二次确认绝不执行 SMTP 发信或删信。
- **AI 推断与事实分离**：AI 分类/摘要/待办保存在 `ai_analyses`，不得覆盖 `mail_messages` 原始邮件事实；保留 `model_name` 与状态追溯。
- **日志最小化**：日志只记录必要元数据（如 `account_id`、`message_id`、`run_id`），禁止打印邮件正文、授权码、JWT 与 API Key。

## 数据与环境保护

- 本地存储目录（`STORAGE_BASE_DIR` / `data/`）及 PostgreSQL 数据卷视为持久资料；未经明确授权，禁止清空、重建持久数据或删除数据卷。
- 实际数据目录不放置 `.gitkeep`，避免干扰存储初始化。
- 真实 `.env` 文件保留在 `.gitignore` 中不提交；`.env.example` 仅保留安全占位值；命令输出、测试报告与聊天回复中不得暴露真实密钥、授权码或令牌。

## 异步与资源生命周期

- 外部网络调用（IMAP、SMTP、OpenAI 兼容 LLM API）必须配置明确超时，并在异常或取消时正确释放连接与客户端资源。
- 等待外部 IMAP/SMTP/LLM 响应期间**不得长时间持有数据库事务**；应采用短事务读取所需数据、释放连接后执行外部 I/O，再开启短事务提交结果。
- 后台调度器（APScheduler）任务需捕获异常并更新 `sync_runs` / `ai_analyses` 状态，避免静默失败或悬挂任务。

## 容器与验证

- Compose 服务间通信使用服务名及容器端口（如 `postgres:5432`、`redis:6379`），不在容器内把 `localhost` 当作其他服务。
- 后端测试命令（不依赖真实外网，IMAP/SMTP/LLM 均须 Mock）：
  - `backend\.venv\Scripts\pytest.exe -v`（在 `backend/` 目录下运行 `.\.venv\Scripts\pytest.exe -v`）
- 数据库迁移静态检查：
  - `backend\.venv\Scripts\alembic.exe upgrade head --sql`
- Compose 静态配置验证：
  - `docker compose config --quiet`（仅解析配置，不代表服务已运行）
- 前端命令在 M1 初始化 Next.js 后按 `frontend/apps/web/package.json` 实际脚本执行，不提前杜撰命令。
- 检查报告仅记录实际运行过的命令与真实结果；未运行、跳过或失败项不得报告为通过。

## Mermaid 图表规范

- 项目内所有 Mermaid 图均须在图定义之前加入以下初始化代码；新增或修改图表时保留此配置，已有初始化配置应合并这些参数，避免重复声明。

```text
%%{init: {
  "flowchart": {
    "nodeSpacing": 14,
    "rankSpacing": 18,
    "padding": 5,
    "curve": "basis"
  }
}}%%
```

## 技能按需读取

- 涉及具体工程流程时，按当前任务触发条件按需读取对应技能的 `SKILL.md`（避免整包加载）：
  - 新功能或方案探索：`brainstorming`；多步骤计划：`writing-plans`；执行计划：`executing-plans`。
  - 故障排查与异常定位：`systematic-debugging`。
  - 测试驱动开发：`test-driven-development`；声明完成或通过前：`verification-before-completion`。
  - 并行独立任务：`dispatching-parallel-agents`；计划内子任务分工：`subagent-driven-development`。
  - 完成分支整合：`finishing-a-development-branch`。
  - 代码审查：`requesting-code-review` / `receiving-code-review`。
