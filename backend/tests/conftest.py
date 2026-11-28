"""Pytest 全局初始化：隔离仓库根目录 .env 中的定时轮询开关，避免测试 lifespan 连接外部数据库。"""

import os

# 在任何 app.core.config.get_settings() 被调用前固定关闭默认调度器，
# 防止从仓库根目录执行 pytest 时读取到 .env 中的 SYNC_SCHEDULER_ENABLED=true 并尝试连 postgres:5432。
os.environ.setdefault("SYNC_SCHEDULER_ENABLED", "false")
