"""site_event_view 定时增量同步任务。

流程（每 10 分钟一次）：
1. 读同步状态（上次成功时间 = 增量水位）；
2. 调活动模块「公开活动查询」适配器，取水位之后有变化的活动；
3. 成功：public / member_only 的活动 upsert 进读模型；cancelled 或改为 closed_door 的活动软删除；
4. 失败：只累加连续失败计数并记 error 日志，**不碰读模型任何一行**（保留上次数据）；
   连续失败达到 3 次时写且仅写一条告警日志（同一轮故障不重复告警，成功后计数与告警标记一起清零）。

命令行：
    python -m app.sync.event_sync --once      # 跑一轮（cron / K8s CronJob 用这个）
    python -m app.sync.event_sync --loop      # 进程内每 600 秒循环
"""
from __future__ import annotations

import argparse
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.base import EventSource, SourceEvent
from app.models.base import utcnow
from app.models.site_event_view import (
    PUBLIC_EVENT_TYPES,
    CapacityStatus,
    SiteEventView,
)
from app.models.sync_state import SiteEventSyncState
from app.sync.normalize import as_utc, build_view_values

logger = logging.getLogger("site_event.sync")

# 连续失败多少次写一条告警日志。
FAILURE_ALERT_THRESHOLD = 3
# 同步写入 created_by 时使用的系统账号（非真实用户）。
SYSTEM_ACTOR_ID = uuid.UUID("00000000-0000-0000-0000-000000000000")
# 源系统里表示「活动已取消」的状态值。
CANCELLED_STATUS = "cancelled"
# 落库的 last_error 最大长度，避免异常堆栈把表撑大。
MAX_ERROR_CHARS = 500


@dataclass(slots=True)
class SyncResult:
    """一轮同步的结果（供日志、测试与运维观测使用）。"""

    status: str  # success | failed
    fetched: int = 0
    created: int = 0
    updated: int = 0
    soft_deleted: int = 0
    skipped: int = 0
    consecutive_failures: int = 0
    alert_raised: bool = False
    error: str | None = None


class EventSyncService:
    """把一个 EventSource 的公开活动同步进 site_event_view。

    每个 (org_id, site_id) 一个实例；状态行落在 site_event_sync_state。
    """

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        adapter: EventSource,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        *,
        now: Callable[[], datetime] = utcnow,
        alert_threshold: int = FAILURE_ALERT_THRESHOLD,
        adapter_name: str | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._adapter = adapter
        self._org_id = org_id
        self._site_id = site_id
        self._now = now
        self._alert_threshold = max(1, int(alert_threshold))
        self._adapter_name = adapter_name or type(adapter).__name__

    # -- 对外入口 ----------------------------------------------------------
    def run_once(self) -> SyncResult:
        """跑一轮同步；任何适配器异常都不会向外抛，转为 failed 结果。"""
        session = self._session_factory()
        attempted_at = self._now()
        try:
            state = self._get_state(session)
            state.last_attempt_at = attempted_at
            state.adapter_name = self._adapter_name
            try:
                events = list(
                    self._adapter.fetch_public_events(
                        org_id=self._org_id,
                        site_id=self._site_id,
                        # 按上游契约原样传入 last_success_at：包含性（>=）由适配器保证，
                        # 这里不做「减一秒 / 截断」之类的补偿——新建活动的 updated_at == created_at，
                        # 只要 >= 上一轮成功时间就一定会被拉到。
                        updated_since=as_utc(state.last_success_at),
                    )
                )
            except Exception as exc:  # 适配器边界：网络/鉴权/限流都按失败处理
                return self._record_failure(session, exc, attempted_at)

            result = self._apply(session, events, attempted_at)
            state = self._get_state(session)
            state.consecutive_failures = 0
            state.alerted_at = None
            state.last_error = None
            state.last_success_at = attempted_at
            state.last_attempt_at = attempted_at
            session.commit()
            logger.info(
                "site_event_sync_ok org_id=%s site_id=%s fetched=%s created=%s "
                "updated=%s soft_deleted=%s skipped=%s",
                self._org_id,
                self._site_id,
                result.fetched,
                result.created,
                result.updated,
                result.soft_deleted,
                result.skipped,
                extra={"event": "site_event.sync.ok", "org_id": str(self._org_id), "site_id": str(self._site_id)},
            )
            return result
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    # -- 失败路径 ----------------------------------------------------------
    def _record_failure(
        self, session: Session, exc: Exception, attempted_at: datetime
    ) -> SyncResult:
        """记录失败：只写状态表，读模型保持原样（保留上次数据）。"""
        session.rollback()
        state = self._get_state(session)
        state.last_attempt_at = attempted_at
        state.adapter_name = self._adapter_name
        state.consecutive_failures = (state.consecutive_failures or 0) + 1
        error_text = f"{type(exc).__name__}: {exc}"
        state.last_error = error_text[:MAX_ERROR_CHARS]

        alert_raised = False
        if state.consecutive_failures >= self._alert_threshold and state.alerted_at is None:
            # 同一轮故障只告警一次：达到阈值时打一条，后续失败不再重复。
            state.alerted_at = attempted_at
            alert_raised = True
            logger.warning(
                "ALERT site_event_sync_consecutive_failures org_id=%s site_id=%s "
                "consecutive_failures=%s last_error=%s",
                self._org_id,
                self._site_id,
                state.consecutive_failures,
                state.last_error,
                extra={
                    "alert": True,
                    "event": "site_event.sync.alert",
                    "org_id": str(self._org_id),
                    "site_id": str(self._site_id),
                    "consecutive_failures": state.consecutive_failures,
                    "last_error": state.last_error,
                },
            )
        else:
            logger.error(
                "site_event_sync_failed org_id=%s site_id=%s consecutive_failures=%s error=%s",
                self._org_id,
                self._site_id,
                state.consecutive_failures,
                state.last_error,
                extra={"event": "site_event.sync.failed", "org_id": str(self._org_id), "site_id": str(self._site_id)},
            )
        session.commit()
        return SyncResult(
            status="failed",
            consecutive_failures=state.consecutive_failures,
            alert_raised=alert_raised,
            error=state.last_error,
        )

    # -- 成功路径 ----------------------------------------------------------
    def _apply(self, session: Session, events: Sequence[SourceEvent], synced_at: datetime) -> SyncResult:
        created = updated = soft_deleted = skipped = 0
        for event in events:
            row = self._find_row(session, event.event_id)
            if self._should_soft_delete(event):
                if row is not None and row.deleted_at is None:
                    row.deleted_at = synced_at
                    row.updated_at = synced_at
                    row.synced_at = synced_at
                    soft_deleted += 1
                else:
                    # 本来就不在读模型里（例如闭门会）：不插入，也不产生删除动作。
                    skipped += 1
                continue

            values = build_view_values(event, synced_at=synced_at)
            if row is None:
                session.add(
                    SiteEventView(
                        org_id=self._org_id,
                        site_id=self._site_id,
                        event_id=event.event_id,
                        created_by=SYSTEM_ACTOR_ID,
                        **values,
                    )
                )
                created += 1
            else:
                for key, value in values.items():
                    setattr(row, key, value)
                if row.deleted_at is not None:
                    # 活动重新公开：复活同一行，保持 id 稳定。
                    row.deleted_at = None
                row.updated_at = synced_at
                updated += 1
        session.flush()
        return SyncResult(
            status="success",
            fetched=len(events),
            created=created,
            updated=updated,
            soft_deleted=soft_deleted,
            skipped=skipped,
        )

    def _should_soft_delete(self, event: SourceEvent) -> bool:
        event_type = (event.event_type or "").strip().lower()
        status = (event.status or "").strip().lower()
        return event_type not in PUBLIC_EVENT_TYPES or status == CANCELLED_STATUS

    def _find_row(self, session: Session, event_id: str) -> SiteEventView | None:
        stmt = select(SiteEventView).where(
            SiteEventView.org_id == self._org_id,
            SiteEventView.site_id == self._site_id,
            SiteEventView.event_id == event_id,
        )
        return session.execute(stmt).scalar_one_or_none()

    def _get_state(self, session: Session) -> SiteEventSyncState:
        stmt = (
            select(SiteEventSyncState)
            .where(
                SiteEventSyncState.org_id == self._org_id,
                SiteEventSyncState.site_id == self._site_id,
            )
            .with_for_update()
        )
        state = session.execute(stmt).scalar_one_or_none()
        if state is not None:
            return state
        state = SiteEventSyncState(org_id=self._org_id, site_id=self._site_id)
        session.add(state)
        try:
            session.flush()
        except IntegrityError:
            # 并发下另一个进程刚插入状态行：回滚后重新取。
            session.rollback()
            state = session.execute(stmt).scalar_one()
        return state


def list_public_events(
    session: Session,
    *,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    only_upcoming: bool = False,
    now: datetime | None = None,
    limit: int = 200,
) -> list[SiteEventView]:
    """官网公开查询：只返回未软删除、且类型为 public / member_only 的活动。"""
    stmt = (
        select(SiteEventView)
        .where(
            SiteEventView.org_id == org_id,
            SiteEventView.site_id == site_id,
            SiteEventView.deleted_at.is_(None),
            SiteEventView.event_type.in_(PUBLIC_EVENT_TYPES),
        )
        .order_by(SiteEventView.start_at.asc())
        .limit(limit)
    )
    if only_upcoming:
        cutoff = as_utc(now) or utcnow()
        stmt = stmt.where(SiteEventView.start_at >= cutoff)
    return list(session.execute(stmt).scalars().all())


def run_sync_loop(
    service: EventSyncService,
    *,
    interval_seconds: int = 600,
    max_runs: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> list[SyncResult]:
    """每 interval_seconds 跑一轮；max_runs 仅用于测试/一次性验证。"""
    results: list[SyncResult] = []
    while max_runs is None or len(results) < max_runs:
        results.append(service.run_once())
        if max_runs is not None and len(results) >= max_runs:
            break
        sleep(interval_seconds)
    return results


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：默认跑一轮，便于交给 cron / K8s CronJob。"""
    from app.adapters.event_source_mock import MockEventSource, build_demo_events
    from app.config import get_org_id, get_site_id, get_sync_interval_seconds
    from app.db import create_db_engine, create_session_factory

    parser = argparse.ArgumentParser(description="site_event_view 定时增量同步")
    parser.add_argument("--once", action="store_true", help="只跑一轮（默认）")
    parser.add_argument("--loop", action="store_true", help="进程内按间隔循环")
    parser.add_argument("--interval-seconds", type=int, default=None, help="循环间隔秒数")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    engine = create_db_engine()
    session_factory = create_session_factory(engine)
    adapter = MockEventSource(build_demo_events())
    service = EventSyncService(
        session_factory,
        adapter,
        get_org_id(),
        get_site_id(),
        adapter_name="MockEventSource",
    )
    interval = args.interval_seconds or get_sync_interval_seconds()
    if args.loop:
        run_sync_loop(service, interval_seconds=interval)
        return 0
    result = service.run_once()
    print(
        f"status={result.status} fetched={result.fetched} created={result.created} "
        f"updated={result.updated} soft_deleted={result.soft_deleted} "
        f"skipped={result.skipped} consecutive_failures={result.consecutive_failures}"
    )
    return 0 if result.status == "success" else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
