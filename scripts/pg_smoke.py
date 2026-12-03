"""PostgreSQL 16 冒烟脚本：迁移 + 同步 + 闭门会过滤 + 回滚，全部真跑。

用法（连接串只从环境变量读取，脚本里不出现任何口令）：
    SITE_EVENT_DATABASE_URL=postgresql+psycopg://<user>:<secret>@<host>:<port>/<database> \
        python scripts/pg_smoke.py

步骤：
1. alembic upgrade head；
2. inspect 读模型列名，与字段白名单逐列比对；
3. 用 mock 适配器跑一轮同步（含一条闭门会活动），断言读模型只有 2 条公开活动；
4. 把其中一条改成 closed_door 再同步，断言被软删除；
5. alembic downgrade base，断言表已删除。
"""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.adapters.event_source_mock import MockEventSource, build_demo_events  # noqa: E402
from app.models import SITE_EVENT_VIEW_COLUMNS, SiteEventView  # noqa: E402
from app.sync.event_sync import EventSyncService, list_public_events  # noqa: E402

ORG_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000001")
SITE_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000002")
PUBLIC_EVENT_ID = "evt-demo-public-001"


def database_url() -> str:
    url = os.environ.get("SITE_EVENT_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("set SITE_EVENT_DATABASE_URL to a PostgreSQL connection string")
    return url


def run_alembic(url: str, *args: str) -> None:
    command = [sys.executable, "-m", "alembic", "-x", f"db_url={url}", *args]
    print(f"$ python -m alembic -x db_url=<redacted> {' '.join(args)}", flush=True)
    subprocess.run(command, cwd=ROOT, check=True)


def main() -> int:
    url = database_url()
    safe = make_url(url).render_as_string(hide_password=True)
    print(f"target database: {safe}", flush=True)

    run_alembic(url, "upgrade", "head")

    engine = create_engine(url, future=True)
    try:
        with engine.connect() as connection:
            version = connection.execute(text("select version()")).scalar_one()
        print(f"server: {version}", flush=True)

        columns = [column["name"] for column in inspect(engine).get_columns("site_event_view")]
        assert set(columns) == set(SITE_EVENT_VIEW_COLUMNS), (columns, SITE_EVENT_VIEW_COLUMNS)
        print(f"site_event_view columns ({len(columns)}): {', '.join(columns)}", flush=True)

        factory = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False, future=True)
        with factory() as session:
            session.execute(text("DELETE FROM site_event_view"))
            session.execute(text("DELETE FROM site_event_sync_state"))
            session.commit()

        clock = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)
        adapter = MockEventSource(build_demo_events())
        service = EventSyncService(
            factory, adapter, ORG_ID, SITE_ID, now=lambda: clock, adapter_name="MockEventSource"
        )

        first = service.run_once()
        print(f"sync #1: {first}", flush=True)
        assert first.status == "success"
        assert first.created == 2 and first.skipped == 1

        with factory() as session:
            visible = list_public_events(session, org_id=ORG_ID, site_id=SITE_ID)
            ids = sorted(row.event_id for row in visible)
            print(f"public query after sync #1: {ids}", flush=True)
            assert ids == ["evt-demo-member-002", "evt-demo-public-001"]
            assert "evt-demo-closed-003" not in ids

        adapter.replace(PUBLIC_EVENT_ID, event_type="closed_door")
        clock = clock + timedelta(minutes=10)
        second = service.run_once()
        print(f"sync #2: {second}", flush=True)
        assert second.soft_deleted == 1

        with factory() as session:
            row = session.execute(
                select(SiteEventView).where(SiteEventView.event_id == PUBLIC_EVENT_ID)
            ).scalar_one()
            print(f"soft deleted row kept: id={row.id} deleted_at={row.deleted_at}", flush=True)
            assert row.deleted_at is not None
            ids = [item.event_id for item in list_public_events(session, org_id=ORG_ID, site_id=SITE_ID)]
            print(f"public query after sync #2: {ids}", flush=True)
            assert ids == ["evt-demo-member-002"]
    finally:
        engine.dispose()

    run_alembic(url, "downgrade", "base")

    check_engine = create_engine(url, future=True)
    try:
        inspector = inspect(check_engine)
        remaining = [
            name for name in ("site_event_view", "site_event_sync_state") if inspector.has_table(name)
        ]
        assert remaining == [], remaining
        print("downgrade base: tables removed", flush=True)
    finally:
        check_engine.dispose()

    print("PG16 SMOKE: OK", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
