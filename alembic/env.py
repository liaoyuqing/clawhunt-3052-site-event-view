"""Alembic 环境：连接串只从环境变量或 -x db_url= 读取。"""
from __future__ import annotations

import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

# 让 alembic 在仓库根目录直接运行时也能 import app 包。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.models import Base  # noqa: E402  (必须先插入 sys.path)
from app.models import SiteEventSyncState, SiteEventView  # noqa: E402,F401  (注册表)

config = context.config

if config.config_file_name is not None:
    # disable_existing_loggers=False：迁移在应用进程内跑时，不能把业务 logger 关掉。
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata


def _database_url() -> str:
    """优先 -x db_url=...，其次 SITE_EVENT_DATABASE_URL / DATABASE_URL。"""
    override = context.get_x_argument(as_dictionary=True).get("db_url")
    if override:
        return override
    for key in ("SITE_EVENT_DATABASE_URL", "DATABASE_URL"):
        value = os.environ.get(key)
        if value:
            return value
    raise RuntimeError(
        "no database url: pass -x db_url=... or set SITE_EVENT_DATABASE_URL"
    )


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(_database_url(), poolclass=pool.NullPool, future=True)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
