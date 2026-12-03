"""FastAPI 应用入口：挂载官网公开读接口，可选内置同步循环。"""
from __future__ import annotations

import logging
import threading
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from fastapi import FastAPI

from app.api.public_events import router as public_events_router
from app.config import get_org_id, get_site_id, get_sync_interval_seconds, is_scheduler_enabled

logger = logging.getLogger("site_event.app")


def _start_background_sync() -> None:
    """进程内 10 分钟循环（默认关闭；生产更推荐外部调度）。"""
    from app.adapters.event_source_mock import MockEventSource, build_demo_events
    from app.db import get_session_factory
    from app.sync.event_sync import EventSyncService, run_sync_loop

    service = EventSyncService(
        get_session_factory(),
        MockEventSource(build_demo_events()),
        get_org_id(),
        get_site_id(),
    )
    thread = threading.Thread(
        target=run_sync_loop,
        kwargs={"service": service, "interval_seconds": get_sync_interval_seconds()},
        name="site-event-sync",
        daemon=True,
    )
    thread.start()
    logger.info("site_event_sync_scheduler_started interval=%ss", get_sync_interval_seconds())


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if is_scheduler_enabled():
        _start_background_sync()
    yield


app = FastAPI(title="会员空间平台 · 官网活动日历读模型", version="1.0.0", lifespan=lifespan)
app.include_router(public_events_router)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}
