"""时间协议 v2 迁移的顶层导入入口。

子系统实现位于 :mod:`app.timev2`；本模块仅做稳定的再导出，方便测试与外部脚本
以 ``from app.time_v2 import time_service, router`` 方式使用。
"""
from app.timev2.api import router
from app.timev2.service import (
    Conflict,
    NotFound,
    TimeMigrationError,
    TimeMigrationService,
    time_service,
)
from app.timev2.storage import TimeStore
from app.timev2 import timecore

__all__ = [
    "router",
    "TimeMigrationService",
    "TimeMigrationError",
    "NotFound",
    "Conflict",
    "TimeStore",
    "time_service",
    "timecore",
]
