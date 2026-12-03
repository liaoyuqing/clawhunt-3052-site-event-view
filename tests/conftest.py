"""测试夹具：默认 SQLite 内存库；设置 SITE_EVENT_TEST_DATABASE_URL 即切到 PostgreSQL 16。"""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models import Base

# 若设置，则整套用例跑在该 PostgreSQL 上（脚本会先建独立 schema，避免污染其他库表）。
TEST_DATABASE_URL = os.environ.get("SITE_EVENT_TEST_DATABASE_URL", "").strip()
TEST_SCHEMA = "site_event_test"

ORG_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000001")
SITE_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000002")
# 固定的基准时间，避免用例依赖真实时钟。
T0 = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)


class Clock:
    """可推进的假时钟，注入 EventSyncService。"""

    def __init__(self, value: datetime = T0) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value

    def advance(self, seconds: int) -> datetime:
        self.value = self.value + timedelta(seconds=seconds)
        return self.value


@pytest.fixture(scope="session")
def engine():
    if TEST_DATABASE_URL:
        admin = create_engine(TEST_DATABASE_URL, future=True)
        with admin.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {TEST_SCHEMA} CASCADE"))
            connection.execute(text(f"CREATE SCHEMA {TEST_SCHEMA}"))
        admin.dispose()
        eng = create_engine(
            TEST_DATABASE_URL,
            future=True,
            connect_args={"options": f"-csearch_path={TEST_SCHEMA}"},
        )
        Base.metadata.create_all(eng)
    else:
        eng = create_engine(
            "sqlite+pysqlite:///:memory:",
            future=True,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture()
def session_factory(engine):
    factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False, future=True)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM site_event_view"))
        connection.execute(text("DELETE FROM site_event_sync_state"))
    return factory


@pytest.fixture()
def session(session_factory):
    db = session_factory()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def clock() -> Clock:
    return Clock()
