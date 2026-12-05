"""采集时刻上报协议 v2 迁移子系统。

公开入口：

* :class:`app.timev2.service.TimeMigrationService` / ``time_service``：领域用例；
* :mod:`app.timev2.api`：``/api/v2`` HTTP 路由；
* :mod:`app.timev2.timecore`：纯时间口径函数，可独立测试。
"""
from app.timev2.service import (
    Conflict,
    NotFound,
    TimeMigrationService,
    TimeMigrationError,
    time_service,
)
from app.timev2.storage import TimeStore
from app.timev2 import timecore

__all__ = [
    "TimeMigrationService",
    "TimeMigrationError",
    "NotFound",
    "Conflict",
    "TimeStore",
    "time_service",
    "timecore",
]
