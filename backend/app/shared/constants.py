"""全项目共享常量与枚举定义，避免业务模块间循环依赖。"""

AI_CATEGORIES: tuple[str, ...] = (
    "工作",
    "通知",
    "账单",
    "订阅推广",
    "安全验证",
    "其他",
)

AI_RULE_TYPES: tuple[str, ...] = (
    "sender_blacklist",
    "domain_blacklist",
    "keyword_block",
)

AI_ANALYSIS_STATUSES: tuple[str, ...] = (
    "pending",
    "completed",
    "blocked_by_rule",
    "failed",
)

DEFAULT_AI_FILTER_RULES: tuple[dict[str, str], ...] = (
    {
        "rule_type": "keyword_block",
        "pattern": "验证码",
        "description": "拦截含验证码的敏感安全邮件",
    },
    {
        "rule_type": "keyword_block",
        "pattern": "动态密码",
        "description": "拦截含动态密码的敏感安全邮件",
    },
    {
        "rule_type": "keyword_block",
        "pattern": "工资单",
        "description": "拦截含薪资与工资单信息的邮件",
    },
    {
        "rule_type": "keyword_block",
        "pattern": "机密",
        "description": "拦截标记为机密的内部或隐私邮件",
    },
)

SYNC_MODES: tuple[str, ...] = ("initial", "incremental", "reconcile")

MAIL_PROVIDERS: tuple[str, ...] = ("imap_qq", "imap_gmail", "gmail_oauth")
IMAP_MAIL_PROVIDERS: tuple[str, ...] = ("imap_qq", "imap_gmail")
AUTH_TYPES: tuple[str, ...] = ("app_password", "oauth2")
CREDENTIAL_FORMATS: tuple[str, ...] = ("raw_secret", "oauth2_json")

APPROVAL_ACTION_TYPES: tuple[str, ...] = (
    "send_mail",
    "delete_mail",
)

APPROVAL_STATUSES: tuple[str, ...] = (
    "pending",
    "approved",
    "needs_reconciliation",
    "rejected",
    "executed",
    "failed",
)
