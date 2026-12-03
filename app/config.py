"""运行配置：所有值只从环境变量读取，不落配置文件、不写默认口令。"""
from __future__ import annotations

import os
import uuid

# 演示用的租户/空间（虚构），可用环境变量覆盖。
DEFAULT_ORG_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000001")
DEFAULT_SITE_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000002")
DEFAULT_SYNC_INTERVAL_SECONDS = 600


def get_database_url() -> str:
    """读取数据库连接串；缺失时直接报错，绝不回退到任何硬编码地址。"""
    for key in ("SITE_EVENT_DATABASE_URL", "DATABASE_URL"):
        value = os.environ.get(key)
        if value:
            return value
    raise RuntimeError(
        "SITE_EVENT_DATABASE_URL is not set; "
        "the service refuses to start without an explicit database URL"
    )


def get_org_id() -> uuid.UUID:
    return uuid.UUID(os.environ.get("SITE_EVENT_ORG_ID") or str(DEFAULT_ORG_ID))


def get_site_id() -> uuid.UUID:
    return uuid.UUID(os.environ.get("SITE_EVENT_SITE_ID") or str(DEFAULT_SITE_ID))


def get_sync_interval_seconds() -> int:
    return int(
        os.environ.get("SITE_EVENT_SYNC_INTERVAL_SECONDS")
        or DEFAULT_SYNC_INTERVAL_SECONDS
    )


def is_scheduler_enabled() -> bool:
    """是否随 API 进程启动内置同步循环（生产更推荐外部 cron / CronJob）。"""
    return os.environ.get("SITE_EVENT_SYNC_ENABLED", "0").strip().lower() in {
        "1",
        "true",
        "yes",
    }
