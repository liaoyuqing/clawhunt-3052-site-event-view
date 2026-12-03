"""活动模块公开活动查询的 mock 适配器（真实接口未就绪时先行）。

用法：
    source = MockEventSource(build_demo_events())
    service = EventSyncService(session_factory, source, org_id, site_id)
    service.run_once()

模拟能力：
- fail_times：接下来 N 次调用抛 EventSourceError，用于验证失败保留数据与连续 3 次告警；
- replace()：改一条活动的字段（例如把 public 改成 closed_door），模拟运营改活动；
- cancel()：把活动置为 cancelled；
- updated_since：按 updated_at 做增量过滤。
"""
from __future__ import annotations

import dataclasses
import uuid
from datetime import datetime, timedelta, timezone

from app.adapters.base import EventSourceError, SourceEvent

DEMO_ORG_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000001")
DEMO_SITE_ID = uuid.UUID("0f0f0f0f-0000-4000-8000-000000000002")


class MockEventSource:
    """内存版活动模块；不依赖网络与数据库，可完整复现同步场景。"""

    def __init__(
        self,
        events: list[SourceEvent] | None = None,
        *,
        fail_times: int = 0,
        error_message: str = "mock event source unavailable",
    ) -> None:
        self._events: dict[str, SourceEvent] = {event.event_id: event for event in events or []}
        self._fail_times = fail_times
        self._error_message = error_message
        self.calls = 0

    # -- 测试/演示辅助 -----------------------------------------------------
    def add(self, event: SourceEvent) -> None:
        self._events[event.event_id] = event

    def replace(self, event_id: str, **changes: object) -> SourceEvent:
        """改一条活动的字段；未显式给 updated_at 时自动前移 1 分钟。"""
        current = self._events[event_id]
        changes.setdefault("updated_at", _plus_minutes(current.updated_at, 1))
        updated = dataclasses.replace(current, **changes)
        self._events[event_id] = updated
        return updated

    def cancel(self, event_id: str) -> SourceEvent:
        return self.replace(event_id, status="cancelled")

    def remove(self, event_id: str) -> None:
        self._events.pop(event_id, None)

    def fail_next(self, times: int) -> None:
        self._fail_times = times

    def set_failures(self, times: int) -> None:
        self._fail_times = times

    def event_ids(self) -> list[str]:
        return sorted(self._events)

    # -- EventSource 协议 --------------------------------------------------
    def fetch_public_events(
        self,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        updated_since: datetime | None = None,
    ) -> list[SourceEvent]:
        self.calls += 1
        if self._fail_times > 0:
            self._fail_times -= 1
            raise EventSourceError(self._error_message)

        events = [
            event
            for event in self._events.values()
            if event.status != "deleted_from_source"
        ]
        if updated_since is not None:
            # 契约要求「含等于」：上游把 updated_at 停在上一轮成功时间也必须返回，
            # 否则恰好落在边界上的新建/变更活动会被漏掉。
            events = [
                event
                for event in events
                if event.updated_at is not None and _as_utc(event.updated_at) >= _as_utc(updated_since)
            ]
        return sorted(events, key=lambda event: event.event_id)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _plus_minutes(value: datetime | None, minutes: int) -> datetime:
    base = _as_utc(value) if value is not None else datetime.now(timezone.utc)
    return base + timedelta(minutes=minutes)


def build_demo_events() -> list[SourceEvent]:
    """纯虚构的演示数据：没有真实企业、真实人名、真实联系方式。"""
    start = datetime(2027, 3, 12, 6, 0, tzinfo=timezone.utc)
    return [
        SourceEvent(
            event_id="evt-demo-public-001",
            title="产业沙龙：智能制造专场",
            event_type="public",
            start_at=start,
            end_at=start + timedelta(hours=3),
            venue_name="云顶厅",
            venue_address="示例市示例路 88 号 A 座 3 层",
            cover_url="https://cdn.example.com/covers/evt-demo-public-001.jpg",
            summary="面向会员企业的智能制造主题沙龙，含两家虚构工厂的产线改造复盘。",
            industry_tags=["智能制造", "产业沙龙"],
            signup_channel="mini_program",
            capacity_status="few_left",
            mini_program_path="/pages/events/detail?id=evt-demo-public-001",
            updated_at=start - timedelta(days=10),
            signup_count=37,
            registrant_ids=["demo-registrant-001", "demo-registrant-002"],
        ),
        SourceEvent(
            event_id="evt-demo-member-002",
            title="会员私享：跨境结算闭门交流",
            event_type="member_only",
            start_at=start + timedelta(days=3),
            end_at=start + timedelta(days=3, hours=2),
            venue_name="静水阁",
            venue_address="示例市示例路 88 号 B 座 5 层",
            cover_url="https://cdn.example.com/covers/evt-demo-member-002.jpg",
            summary="仅限会员企业财务负责人参加的闭门交流，讨论跨境结算合规要点。",
            industry_tags=["跨境贸易", "财税合规"],
            signup_channel="onsite",
            capacity_status="full",
            updated_at=start - timedelta(days=9),
            signup_count=12,
            registrant_ids=["demo-registrant-003"],
        ),
        SourceEvent(
            event_id="evt-demo-closed-003",
            title="闭门会：季度投资策略研讨",
            event_type="closed_door",
            start_at=start + timedelta(days=7),
            end_at=start + timedelta(days=7, hours=2),
            venue_name="云顶厅",
            venue_address="示例市示例路 88 号 A 座 3 层",
            summary="仅限受邀机构参加，不对外公开。",
            industry_tags=["投资策略"],
            signup_channel="none",
            capacity_status="open",
            updated_at=start - timedelta(days=8),
            signup_count=8,
            registrant_ids=["demo-registrant-004"],
        ),
    ]
