"""全项目共享常量与枚举定义，避免业务模块间循环依赖。"""

AI_CATEGORIES: tuple[str, ...] = (
    "工作",
    "通知",
    "账单",
    "订阅推广",
    "安全验证",
    "其他",
)

SYNC_MODES: tuple[str, ...] = ("initial", "incremental", "reconcile")

APPROVAL_STATUSES: tuple[str, ...] = (
    "pending",
    "approved",
    "rejected",
    "executed",
    "failed",
)
