"""工单 3052 验收用例：四个 AC 各一组，另加归一化与增量同步用例。

AC1 闭门会活动同步后不出现在 site_event_view 中
AC2 活动由 public 改为 closed_door 后，下一次同步将其软删除
AC3 读模型表结构中不存在报名人数与报名者信息字段
AC4 mock 连续失败 3 次时产生 1 条告警日志，且原有数据保留
"""
from __future__ import annotations

import dataclasses
import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DBAPIError, StatementError

from app.adapters.base import SourceEvent
from app.adapters.event_source_mock import MockEventSource, build_demo_events
from app.api.public_events import to_public_payload
from app.models import (
    FORBIDDEN_COLUMN_TOKENS,
    SITE_EVENT_VIEW_COLUMNS,
    SUMMARY_MAX_CHARS,
    CapacityStatus,
    SignupChannel,
    SiteEventSyncState,
    SiteEventView,
)
from app.sync.event_sync import EventSyncService, list_public_events
from app.sync.normalize import (
    as_utc,
    build_view_values,
    normalize_summary,
    normalize_tags,
    normalize_venue_label,
)
from tests.conftest import ORG_ID, SITE_ID, T0, Clock

PUBLIC_EVENT_ID = "evt-demo-public-001"
MEMBER_EVENT_ID = "evt-demo-member-002"
CLOSED_EVENT_ID = "evt-demo-closed-003"


def make_public_event(
    event_id: str = PUBLIC_EVENT_ID,
    *,
    event_type: str = "public",
    updated_at: datetime | None = None,
    **overrides: object,
) -> SourceEvent:
    base = SourceEvent(
        event_id=event_id,
        title="产业沙龙：智能制造专场",
        event_type=event_type,
        start_at=T0 + timedelta(days=10),
        end_at=T0 + timedelta(days=10, hours=3),
        venue_name="云顶厅",
        venue_address="示例市示例路 88 号 A 座 3 层",
        cover_url="https://cdn.example.com/covers/demo.jpg",
        summary="面向会员企业的智能制造主题沙龙。",
        industry_tags=["智能制造", "产业沙龙"],
        signup_channel="mini_program",
        capacity_status="few_left",
        mini_program_path="/pages/events/detail?id=" + event_id,
        updated_at=updated_at or T0,
        signup_count=37,
        registrant_ids=["demo-registrant-001"],
    )
    return dataclasses.replace(base, **overrides) if overrides else base


def build_service(session_factory, adapter, clock) -> EventSyncService:
    return EventSyncService(
        session_factory, adapter, ORG_ID, SITE_ID, now=clock, adapter_name="MockEventSource"
    )


def fetch_rows(session) -> list[SiteEventView]:
    return list(session.execute(select(SiteEventView).order_by(SiteEventView.event_id)).scalars())


def load_state(session) -> SiteEventSyncState:
    return session.execute(select(SiteEventSyncState)).scalar_one()


# ---------------------------------------------------------------------------
# AC1 闭门会活动同步后不出现在 site_event_view 中
# ---------------------------------------------------------------------------
class TestAC1ClosedDoorExcluded:
    def test_closed_door_event_is_not_written_to_view(self, session_factory, clock, session):
        adapter = MockEventSource(build_demo_events())
        result = build_service(session_factory, adapter, clock).run_once()

        assert result.status == "success"
        # 源里 3 条活动，只有 public 与 member_only 两条进入读模型。
        assert result.fetched == 3
        assert result.created == 2
        assert result.skipped == 1

        rows = fetch_rows(session)
        assert {row.event_id for row in rows} == {PUBLIC_EVENT_ID, MEMBER_EVENT_ID}
        assert CLOSED_EVENT_ID not in {row.event_id for row in rows}

    def test_closed_door_event_is_invisible_to_public_query(self, session_factory, clock, session):
        adapter = MockEventSource(build_demo_events())
        build_service(session_factory, adapter, clock).run_once()

        visible = list_public_events(session, org_id=ORG_ID, site_id=SITE_ID)
        assert [row.event_id for row in visible] == [PUBLIC_EVENT_ID, MEMBER_EVENT_ID]
        assert all(row.event_type in {"public", "member_only"} for row in visible)

    def test_closed_door_event_in_middle_of_payload_is_skipped(self, session_factory, clock, session):
        events = [
            make_public_event("evt-a"),
            make_public_event("evt-closed", event_type="closed_door"),
            make_public_event("evt-b", event_type="member_only"),
        ]
        result = build_service(session_factory, MockEventSource(events), clock).run_once()

        assert (result.created, result.skipped) == (2, 1)
        assert {row.event_id for row in fetch_rows(session)} == {"evt-a", "evt-b"}

    def test_database_rejects_closed_door_even_if_written_directly(self, session, clock):
        row = SiteEventView(
            org_id=ORG_ID,
            site_id=SITE_ID,
            event_id="evt-direct-closed",
            title="闭门会：不应入库",
            event_type="closed_door",
            start_at=T0,
            industry_tags=[],
            signup_channel=SignupChannel.NONE,
            capacity_status=CapacityStatus.OPEN,
            synced_at=T0,
        )
        session.add(row)
        with pytest.raises(StatementError):
            session.flush()
        session.rollback()


# ---------------------------------------------------------------------------
# AC2 活动由 public 改为 closed_door 后，下一次同步将其软删除
# ---------------------------------------------------------------------------
class TestAC2PublicToClosedDoorSoftDelete:
    def test_public_event_soft_deleted_after_switch_to_closed_door(
        self, session_factory, clock, session
    ):
        adapter = MockEventSource([make_public_event()])
        service = build_service(session_factory, adapter, clock)
        assert service.run_once().created == 1

        row = session.execute(select(SiteEventView)).scalar_one()
        row_id = row.id
        assert row.deleted_at is None

        # 运营把活动改成闭门会；下一次同步应软删除，而不是物理删除。
        adapter.replace(PUBLIC_EVENT_ID, event_type="closed_door")
        clock.advance(600)
        result = service.run_once()

        assert result.soft_deleted == 1
        assert result.created == 0
        session.expire_all()
        row = session.get(SiteEventView, row_id)
        assert row is not None, "软删除必须保留行，不能物理删除"
        assert row.deleted_at is not None
        assert as_utc(row.deleted_at) == clock.value
        assert as_utc(row.synced_at) == clock.value

    def test_soft_deleted_event_disappears_from_public_query(self, session_factory, clock, session):
        adapter = MockEventSource([make_public_event()])
        service = build_service(session_factory, adapter, clock)
        service.run_once()
        assert len(list_public_events(session, org_id=ORG_ID, site_id=SITE_ID)) == 1

        adapter.replace(PUBLIC_EVENT_ID, event_type="closed_door")
        clock.advance(600)
        service.run_once()

        session.expire_all()
        assert list_public_events(session, org_id=ORG_ID, site_id=SITE_ID) == []
        # 行还在，只是 deleted_at 非空。
        assert len(fetch_rows(session)) == 1

    def test_cancelled_event_is_soft_deleted_too(self, session_factory, clock, session):
        adapter = MockEventSource([make_public_event()])
        service = build_service(session_factory, adapter, clock)
        service.run_once()

        adapter.cancel(PUBLIC_EVENT_ID)
        clock.advance(600)
        result = service.run_once()

        assert result.soft_deleted == 1
        session.expire_all()
        row = session.execute(select(SiteEventView)).scalar_one()
        assert row.deleted_at is not None
        assert list_public_events(session, org_id=ORG_ID, site_id=SITE_ID) == []

    def test_event_revived_when_published_again(self, session_factory, clock, session):
        adapter = MockEventSource([make_public_event()])
        service = build_service(session_factory, adapter, clock)
        service.run_once()
        original_id = session.execute(select(SiteEventView.id)).scalar_one()

        adapter.replace(PUBLIC_EVENT_ID, event_type="closed_door")
        clock.advance(600)
        service.run_once()

        clock.advance(600)
        adapter.replace(PUBLIC_EVENT_ID, event_type="public", updated_at=clock.value)
        result = service.run_once()

        assert result.updated == 1
        session.expire_all()
        row = session.execute(select(SiteEventView)).scalar_one()
        assert row.id == original_id, "复活应复用同一行，id 保持稳定"
        assert row.deleted_at is None
        assert len(list_public_events(session, org_id=ORG_ID, site_id=SITE_ID)) == 1


# ---------------------------------------------------------------------------
# AC3 读模型表结构中不存在报名人数与报名者信息字段
# ---------------------------------------------------------------------------
class TestAC3NoSignupColumns:
    def test_table_columns_equal_whitelist(self, engine):
        columns = inspect(engine).get_columns("site_event_view")
        names = [column["name"] for column in columns]

        assert set(names) == set(SITE_EVENT_VIEW_COLUMNS)
        assert len(names) == len(SITE_EVENT_VIEW_COLUMNS)

    def test_forbidden_column_tokens_absent(self, engine):
        columns = inspect(engine).get_columns("site_event_view")
        joined = " ".join(column["name"] for column in columns).lower()

        # 清单本身必须覆盖「报名人数」与「报名者」两类概念。
        assert "报名人数" in FORBIDDEN_COLUMN_TOKENS
        assert "registrant" in FORBIDDEN_COLUMN_TOKENS
        for token in FORBIDDEN_COLUMN_TOKENS:
            assert token.lower() not in joined, f"禁用列名片段出现在读模型: {token}"

    def test_capacity_status_stores_enum_not_number(self, engine):
        columns = {column["name"]: column for column in inspect(engine).get_columns("site_event_view")}
        capacity_type = columns["capacity_status"]["type"]
        assert not isinstance(capacity_type, (sa.Integer, sa.BigInteger, sa.Numeric, sa.Float))
        # 表里没有任何数值列（id/org_id/site_id 是 UUID，其余为文本/时间/JSON）。
        for name, column in columns.items():
            assert not isinstance(
                column["type"], (sa.Integer, sa.BigInteger, sa.Numeric, sa.Float)
            ), f"读模型不应出现数值列: {name}"

    def test_database_rejects_numeric_capacity_status(self, engine):
        insert_sql = text(
            "INSERT INTO site_event_view ("
            "id, org_id, site_id, event_id, title, event_type, start_at, "
            "industry_tags, signup_channel, capacity_status, synced_at, created_at, updated_at"
            ") VALUES ("
            ":id, :org_id, :site_id, 'evt-bad-capacity', '容量用数字', 'public', "
            "'2027-01-01 00:00:00+00:00', '[]', 'none', '3', "
            "'2027-01-01 00:00:00+00:00', '2027-01-01 00:00:00+00:00', "
            "'2027-01-01 00:00:00+00:00')"
        )
        params = {
            "id": str(uuid.uuid4()),
            "org_id": str(ORG_ID),
            "site_id": str(SITE_ID),
        }
        with pytest.raises(DBAPIError):
            with engine.begin() as connection:
                connection.execute(insert_sql, params)

    def test_database_rejects_signup_count_column(self, engine):
        insert_sql = text(
            "INSERT INTO site_event_view ("
            "id, org_id, site_id, event_id, title, event_type, start_at, "
            "industry_tags, signup_channel, capacity_status, synced_at, "
            "created_at, updated_at, signup_count"
            ") VALUES ("
            ":id, :org_id, :site_id, 'evt-with-count', '带报名人数', 'public', "
            "'2027-01-01 00:00:00+00:00', '[]', 'none', 'open', "
            "'2027-01-01 00:00:00+00:00', '2027-01-01 00:00:00+00:00', "
            "'2027-01-01 00:00:00+00:00', 42)"
        )
        params = {
            "id": str(uuid.uuid4()),
            "org_id": str(ORG_ID),
            "site_id": str(SITE_ID),
        }
        with pytest.raises(DBAPIError):
            with engine.begin() as connection:
                connection.execute(insert_sql, params)

    def test_public_payload_has_no_signup_fields(self, session_factory, clock, session):
        adapter = MockEventSource(build_demo_events())
        build_service(session_factory, adapter, clock).run_once()

        rows = list_public_events(session, org_id=ORG_ID, site_id=SITE_ID)
        payload = [to_public_payload(row).model_dump() for row in rows]
        assert len(payload) == 2
        allowed = {
            "id", "event_id", "title", "event_type", "start_at", "end_at",
            "venue_label", "cover_url", "summary", "industry_tags",
            "signup_channel", "capacity_status", "mini_program_path", "synced_at",
        }
        for item in payload:
            assert set(item) == allowed
            assert not any(token in key for key in item for token in ("count", "registrant", "attendee"))

    def test_source_signup_count_is_not_copied(self, session_factory, clock, session):
        source_event = make_public_event()
        assert source_event.signup_count == 37
        assert source_event.registrant_ids == ["demo-registrant-001"]

        build_service(session_factory, MockEventSource([source_event]), clock).run_once()
        row = session.execute(select(SiteEventView)).scalar_one()
        stored = {column.name for column in inspect(SiteEventView).columns}
        assert not any("count" in name or "registrant" in name for name in stored)
        assert "37" not in str(row.summary)


# ---------------------------------------------------------------------------
# AC4 mock 连续失败 3 次时产生 1 条告警日志，且原有数据保留
# ---------------------------------------------------------------------------
class TestAC4FailureAlert:
    def test_three_consecutive_failures_emit_exactly_one_alert(
        self, session_factory, clock, session, caplog
    ):
        adapter = MockEventSource(build_demo_events())
        service = build_service(session_factory, adapter, clock)
        assert service.run_once().created == 2

        snapshot = [
            (row.event_id, row.title, row.synced_at, row.updated_at)
            for row in fetch_rows(session)
        ]

        adapter.set_failures(3)
        with caplog.at_level(logging.WARNING, logger="site_event.sync"):
            results = [service.run_once() for _ in range(3)]

        assert [result.status for result in results] == ["failed", "failed", "failed"]
        assert [result.consecutive_failures for result in results] == [1, 2, 3]
        alerts = [record for record in caplog.records if getattr(record, "alert", False)]
        assert len(alerts) == 1, f"连续 3 次失败应恰好 1 条告警，实际 {len(alerts)} 条"
        assert alerts[0].levelno == logging.WARNING
        assert alerts[0].consecutive_failures == 3

        session.expire_all()
        state = load_state(session)
        assert state.consecutive_failures == 3
        assert state.alerted_at is not None

        # 原有数据原样保留（行数、字段、同步时间都没变）。
        after = [
            (row.event_id, row.title, row.synced_at, row.updated_at)
            for row in fetch_rows(session)
        ]
        assert after == snapshot
        assert len(list_public_events(session, org_id=ORG_ID, site_id=SITE_ID)) == 2

    def test_fourth_and_fifth_failure_do_not_repeat_alert(
        self, session_factory, clock, caplog
    ):
        adapter = MockEventSource([make_public_event()])
        service = build_service(session_factory, adapter, clock)
        service.run_once()

        adapter.set_failures(5)
        with caplog.at_level(logging.WARNING, logger="site_event.sync"):
            results = [service.run_once() for _ in range(5)]

        alerts = [record for record in caplog.records if getattr(record, "alert", False)]
        assert len(alerts) == 1, "同一轮故障只告警一次，第 4、5 次不得重复"
        assert results[-1].consecutive_failures == 5

    def test_success_resets_counter_and_next_streak_alerts_again(
        self, session_factory, clock, session, caplog
    ):
        adapter = MockEventSource([make_public_event()])
        service = build_service(session_factory, adapter, clock)
        service.run_once()

        adapter.set_failures(3)
        with caplog.at_level(logging.WARNING, logger="site_event.sync"):
            for _ in range(3):
                service.run_once()
        assert len([r for r in caplog.records if getattr(r, "alert", False)]) == 1

        # 恢复一次成功：计数与告警标记清零。
        adapter.set_failures(0)
        clock.advance(600)
        assert service.run_once().status == "success"
        session.expire_all()
        state = load_state(session)
        assert state.consecutive_failures == 0
        assert state.alerted_at is None

        # 新的一轮故障重新计数，并在第 3 次再告警一次。
        adapter.set_failures(3)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="site_event.sync"):
            for _ in range(3):
                service.run_once()
        assert len([r for r in caplog.records if getattr(r, "alert", False)]) == 1

    def test_failure_does_not_create_rows(self, session_factory, clock, session):
        adapter = MockEventSource(build_demo_events(), fail_times=2)
        service = build_service(session_factory, adapter, clock)

        assert service.run_once().status == "failed"
        assert service.run_once().status == "failed"
        assert fetch_rows(session) == []

        assert service.run_once().status == "success"
        assert len(fetch_rows(session)) == 2


# ---------------------------------------------------------------------------
# 字段归一化：summary 截断、venue_label 去地址、枚举收敛
# ---------------------------------------------------------------------------
class TestFieldNormalization:
    def test_summary_longer_than_limit_is_truncated(self, session_factory, clock, session):
        long_summary = "产" * 200
        adapter = MockEventSource([make_public_event(summary=long_summary)])
        build_service(session_factory, adapter, clock).run_once()

        row = session.execute(select(SiteEventView)).scalar_one()
        assert row.summary is not None
        assert len(row.summary) == SUMMARY_MAX_CHARS
        assert row.summary.endswith("…")
        assert row.summary[:-1] == long_summary[: SUMMARY_MAX_CHARS - 1]

    def test_summary_exactly_at_limit_is_returned_unchanged(self):
        """恰好 120 码点：原样返回，长度精确 120。"""
        exact = "会" * SUMMARY_MAX_CHARS
        out = normalize_summary(exact)
        assert out == exact
        assert len(out) == SUMMARY_MAX_CHARS

    def test_summary_one_codepoint_over_limit_is_capped(self):
        """121 码点：截断到恰好 120，末位是省略号，前 119 字与原文逐字相同。"""
        source = "产" * (SUMMARY_MAX_CHARS + 1)
        out = normalize_summary(source)
        assert len(out) == SUMMARY_MAX_CHARS
        assert out.endswith("…")
        assert out[:-1] == source[: SUMMARY_MAX_CHARS - 1]

    def test_summary_far_over_limit_is_capped_at_limit(self):
        """300 码点：仍为 120；口径是 Unicode 码点而不是 UTF-8 字节。"""
        source = "讲" * 300
        out = normalize_summary(source)
        assert len(out) == SUMMARY_MAX_CHARS
        assert out.endswith("…")
        assert len(out.encode("utf-8")) > SUMMARY_MAX_CHARS

    def test_venue_label_strips_address_and_floor(self, session_factory, clock, session):
        adapter = MockEventSource([make_public_event()])
        build_service(session_factory, adapter, clock).run_once()

        row = session.execute(select(SiteEventView)).scalar_one()
        assert row.venue_label == "云顶厅"
        assert "示例路" not in (row.venue_label or "")
        assert "88" not in (row.venue_label or "")
        assert "3 层" not in (row.venue_label or "")

    def test_venue_label_keeps_only_space_name(self):
        assert normalize_venue_label("云顶厅·A 座 3 层", "示例市示例路 88 号") == "云顶厅"
        assert normalize_venue_label("静水阁 5 层", None) == "静水阁"
        assert normalize_venue_label("示例市示例路 88 号", "示例市示例路 88 号") is None
        assert normalize_venue_label(None) is None

    def test_unknown_enum_values_fall_back_to_safe_defaults(self, session_factory, clock, session):
        event = make_public_event(signup_channel="wechat_group", capacity_status="unknown")
        build_service(session_factory, MockEventSource([event]), clock).run_once()

        row = session.execute(select(SiteEventView)).scalar_one()
        assert row.signup_channel == SignupChannel.NONE
        assert row.capacity_status == CapacityStatus.OPEN

    def test_tags_are_deduplicated_and_capped(self):
        tags = normalize_tags([" 智能制造 ", "智能制造", "", "跨境贸易"] + [f"tag-{i}" for i in range(30)])
        assert tags[0] == "智能制造"
        assert tags.count("智能制造") == 1
        assert len(tags) == 20

    def test_non_http_cover_url_is_dropped(self):
        values = build_view_values(
            make_public_event(cover_url="javascript:alert(1)"), synced_at=T0
        )
        assert values["cover_url"] is None


# ---------------------------------------------------------------------------
# 增量同步与幂等
# ---------------------------------------------------------------------------
class TestIncrementalSync:
    def test_second_run_is_idempotent(self, session_factory, clock, session):
        adapter = MockEventSource(build_demo_events())
        service = build_service(session_factory, adapter, clock)
        first = service.run_once()
        assert first.created == 2

        clock.advance(600)
        second = service.run_once()
        assert second.created == 0
        assert len(fetch_rows(session)) == 2

    def test_only_changed_events_are_fetched(self, session_factory, clock, session):
        adapter = MockEventSource([make_public_event("evt-old", updated_at=T0 - timedelta(hours=1))])
        service = build_service(session_factory, adapter, clock)
        assert service.run_once().fetched == 1

        clock.advance(600)
        adapter.add(make_public_event("evt-new", updated_at=clock.value))
        second = service.run_once()
        assert second.fetched == 1
        assert second.created == 1
        assert {row.event_id for row in fetch_rows(session)} == {"evt-old", "evt-new"}

    def test_new_event_created_after_last_sync_is_picked_up(self, session_factory, clock, session):
        """上游契约：新建活动 updated_at == created_at，增量轮次必须能拉到它。"""
        adapter = MockEventSource(
            [make_public_event("evt-existing", updated_at=T0 - timedelta(hours=2))]
        )
        service = build_service(session_factory, adapter, clock)
        assert service.run_once().created == 1

        clock.advance(600)
        created_at = clock.value
        adapter.add(
            make_public_event(
                "evt-brand-new",
                updated_at=created_at,
                created_at=created_at,
            )
        )
        second = service.run_once()
        assert second.fetched == 1
        assert second.created == 1
        assert {row.event_id for row in fetch_rows(session)} == {
            "evt-existing",
            "evt-brand-new",
        }

    def test_event_updated_exactly_at_last_sync_is_picked_up(
        self, session_factory, clock, session
    ):
        """边界：updated_at 恰好等于上一轮 last_success_at 也必须被拉到（>= 而非 >）。"""
        adapter = MockEventSource([make_public_event("evt-edge", updated_at=T0)])
        service = build_service(session_factory, adapter, clock)
        assert service.run_once().created == 1

        adapter.replace("evt-edge", title="产业沙龙：智能制造专场（边界轮）", updated_at=T0)
        clock.advance(600)
        second = service.run_once()
        assert second.fetched == 1
        assert second.updated == 1

        session.expire_all()
        row = session.execute(select(SiteEventView)).scalar_one()
        assert row.title.endswith("（边界轮）")

    def test_updated_fields_are_overwritten(self, session_factory, clock, session):
        adapter = MockEventSource([make_public_event()])
        service = build_service(session_factory, adapter, clock)
        service.run_once()

        adapter.replace(PUBLIC_EVENT_ID, title="产业沙龙：智能制造专场（改期）", venue_name="静水阁")
        clock.advance(600)
        assert service.run_once().updated == 1

        session.expire_all()
        row = session.execute(select(SiteEventView)).scalar_one()
        assert row.title.endswith("（改期）")
        assert row.venue_label == "静水阁"
        assert row.deleted_at is None
