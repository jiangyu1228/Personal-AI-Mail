# Personal AI Mail OS M0–M4 工程审计报告

- 审计日期为 2026-11-27，代码基线为本地 `dev` 的 `a697c7d4a7b8724a2e8746f5baa36b232af0e5cf`。
- 审查范围覆盖部署与数据访问边界、IMAP 同步、AI 出站、SMTP 发信审批，以及 M4 的邮件检索、批量管理和永久删除。
- 评审依据为[一期工程设计](engineering-design-v0.2.md)、[二期工程设计](engineering-design-phase2-v0.3.md)和[开发进度](development-progress.md)。

## 审计结论

本轮发现 1 项发布阻塞（P0）、7 项高优先级问题（P1）和 3 项优化（P2）。建议先打通 PostgreSQL 17 的首次部署和升级路径，再验证远端删信范围、SMTP 服务器身份校验、AI 出站边界和审批恢复，作为进入 M5 的验收条件。

## 发布阻塞

### 1. P0 · M4 迁移版本号超出版本列长度

本轮生成的 PostgreSQL 离线 SQL 将 `alembic_version.version_num` 定义为 `VARCHAR(32)`，随后尝试写入长度为 39 的 `0002_mail_management_and_search_indexes`。采用默认版本表时，PostgreSQL 会拒绝写入，阻断迁移到 M4。 [迁移脚本](../backend/alembic/versions/0002_mail_management_and_search_indexes.py#L13) · [PostgreSQL 17 字符类型](https://www.postgresql.org/docs/17/datatype-character.html)

建议将版本标识缩短到列长度以内，并核对已有环境登记的版本。验收时在隔离的 PostgreSQL 17 中分别执行空库迁移和从 `0001` 升级，确认版本登记与 M4 表结构均正确。

## 高优先级问题

### 2. P1 · M0/M1 首次部署的启动顺序冲突

README 先启动后端，再进入后端容器执行迁移。默认启用的同步调度器会在应用启动时更新 `sync_runs`，因此空库启动可能在迁移命令可稳定执行之前反复退出。 [启动说明](../README.md#L59) · [应用启动](../backend/app/main.py#L20) · [调度器启动](../backend/app/sync/scheduler.py#L88)

建议独立执行迁移，成功后再启动应用和调度器。验收时使用隔离空卷按照部署说明启动，确认迁移、后端健康检查和调度器依次就绪。

### 3. P1 · M0 数据库端口发布与开发默认凭据

Compose 默认映射 PostgreSQL 的宿主机端口，并为初始化提供开发口令兜底。若新数据卷沿用默认口令且宿主机端口可从外部访问，数据库会暴露在 API 的 JWT 和工作区校验边界之外。本轮未测实际环境的端口可达性。 [Compose 配置](../compose.yaml#L6) · [生产配置校验](../backend/app/core/config.py#L62)

建议默认通过容器网络访问数据库，开发调试确有需要时显式绑定回环地址，生产配置要求提供数据库凭据。验收时检查部署配置的端口绑定和缺少生产凭据时的启动行为。

### 4. P1 · M4 远端删信回退可能超出审批范围

启用远端联动后，`MOVE` 失败会进入复制、标记删除和无 UID 参数的 `EXPUNGE` 回退路径。`EXPUNGE` 会永久清除当前文件夹中所有带 `\Deleted` 标记的邮件，因此可能波及审批单以外、已被其他客户端标记的邮件。 [IMAP 实现](../backend/app/providers/imap_qq.py#L272) · [RFC 9051 §6.4.3](https://www.rfc-editor.org/rfc/rfc9051.html#section-6.4.3)

建议只使用范围限定在审批目标 UID 内的操作。服务端缺少安全执行能力时，应中止远端联动并返回明确结果。验收时用模拟服务端覆盖 `MOVE` 失败、有其他已标记邮件以及缺少可用回退能力的路径。

### 5. P1 · M3 SMTP 缺少服务器身份校验

发送通道构造 `SMTP_SSL` 时省略了 TLS 上下文。项目镜像使用的 CPython 3.12 在该路径采用兼容性默认上下文，证书和主机名校验均未开启。连接到不可信对端时，邮箱授权码及已审批邮件内容存在泄露风险。 [SMTP 实现](../backend/app/providers/smtp_qq.py#L234) · [镜像版本](../backend/Dockerfile#L1) · [CPython SMTP 源码](https://github.com/python/cpython/blob/3.12/Lib/smtplib.py#L1020) · [CPython TLS 源码](https://github.com/python/cpython/blob/3.12/Lib/ssl.py#L720)

建议显式传入 `ssl.create_default_context()`。验收时检查客户端构造参数，并用本地测试确认无效证书和主机名不匹配均无法进入登录步骤。

### 6. P1 · M2/M4 AI 出站边界存在空窗

工作区在导入默认规则前启用云端 AI 时，空规则集会放行邮件，验证码等首批敏感邮件可能外发。批量待分析查询会排除回收站邮件，但单封分析和拟稿获取邮件快照时缺少对应限制。邮件在入队后、读取快照前被移入回收站，后台仍可能向模型提交标题和正文。 [默认规则入口](../backend/app/ai/router.py#L87) · [规则匹配](../backend/app/ai/rules/matcher.py#L143) · [待分析查询](../backend/app/ai/service.py#L151) · [分析快照](../backend/app/ai/service.py#L264) · [拟稿快照](../backend/app/ai/service.py#L436)

建议在工作区首次启用云端 AI 前初始化默认敏感规则，并在出站快照处统一校验邮件状态。验收时用模拟 LLM 客户端确认首次启用时的敏感邮件、入队后移入回收站的邮件，以及对回收站邮件直接发起分析或拟稿的请求均不会触发模型调用。

### 7. P1 · M1 不完整的拉信响应会推进增量游标

IMAP 返回某个 UID 却缺少可用正文时，Provider 会跳过该邮件。同步服务仍将整批 UID 从待处理队列移出，并在批次完成后更新游标。远端邮件仍存在时，常规增量同步可能漏掉该邮件。 [IMAP 批量拉取](../backend/app/providers/imap_qq.py#L202) · [批次推进](../backend/app/sync/service.py#L420) · [游标提交](../backend/app/sync/service.py#L602)

建议区分远端已确认不存在的邮件和拉取响应不完整的邮件，后者保留在断点中重试。验收时模拟首轮缺正文、后续返回正文，并确认邮件最终只入库一次。

### 8. P1 · M3/M4 审批执行中断后缺少恢复路径

审批先提交 `approved` 状态，再执行 SMTP 或远端移入垃圾箱，最后写回结果。进程在抢占提交和终态写回之间退出时，后续确认会返回 `approval_in_progress`。审计记录也无法区分外部操作未开始、部分成功或已经完成。 [审批状态机](../backend/app/approvals/service.py#L891) · [发信结果落库](../backend/app/approvals/service.py#L569) · [删信结果落库](../backend/app/approvals/service.py#L853)

建议持久化执行尝试、阶段和已确认结果，将超时未结案的记录标记为待核对，核对后再决定是否补做。验收时模拟外部调用前后中断和外部操作部分成功，确认记录可恢复，且已成功执行的操作不会被重复提交。

## 优化方向

### 9. P2 · 磁盘清理回执应反映实际结果

永久删除在执行删盘前将候选文件数量写入 `purged_files_count`。删除文件失败时只写告警，审批页仍将该文件计为已清理。建议持久化待清理项，为失败项提供重试，重试前再次确认文件零引用。验收时模拟磁盘删除异常，确认审批页区分已清理和待清理数量，共享附件仍可读取。 [磁盘清理](../backend/app/approvals/service.py#L853) · [审批页回执](../frontend/apps/web/src/app/approvals/page.tsx#L317)

### 10. P2 · 批量操作完成后应刷新当前筛选条件

批量请求执行期间切换视图或筛选，完成回调仍可用旧条件发出更新的请求，覆盖当前列表。建议按当前查询条件刷新并校验结果归属。验收时延迟批量操作响应，在响应前切换收件箱与回收站，确认列表和勾选项都属于当前视图。 [列表加载](../frontend/apps/web/src/app/page.tsx#L174) · [批量处理回调](../frontend/apps/web/src/app/page.tsx#L352)

### 11. P2 · 在代表性数据量上验证检索性能

列表查询同时计算精确总数并对工作区内的附件分组。建议在 PostgreSQL 17 中使用合成数据测量中文短词、多条件筛选、深分页和列表高频刷新，结合执行计划和端到端延迟判断是否改为按页统计附件或调整总数查询。 [邮件列表查询](../backend/app/mail/service.py#L137) · [PostgreSQL 17 pg_trgm](https://www.postgresql.org/docs/17/pgtrgm.html)

## 验证记录

- 检查了 `dev` 基线、M4 变更范围、相关调用方与现有测试。M4 的查询、墓碑和审批测试主要使用 SQLite 与模拟 Provider。 [检索与批量操作测试](../backend/tests/test_m4_mail_search_and_batch.py) · [墓碑测试](../backend/tests/test_m4_tombstone_and_migration.py) · [删除审批测试](../backend/tests/test_m4_delete_approval.py)
- 在本机以占位数据库地址调用 `alembic.command.upgrade(..., sql=True)`，成功生成 PostgreSQL 离线 SQL，确认版本列宽和实际写入值的长度冲突。
- 查阅了本机安装的 `IMAPClient.expunge` 接口说明，并在本机 Python 3.13 中检查 `SMTP_SSL` 默认上下文，得到 `check_hostname=False` 和 `verify_mode=CERT_NONE`。镜像使用的 CPython 3.12 行为由标准库源码核对。
- 未执行真实 PostgreSQL 迁移、完整测试套件、容器内 TLS 握手、浏览器交互或 QQ/LLM 联调。报告中涉及部署环境与外部服务的行为仍需按各项验收条件验证。
