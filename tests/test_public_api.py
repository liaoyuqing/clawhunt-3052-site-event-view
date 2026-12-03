"""公开读接口层测试：输出模型与读模型都不含人数、报名者、联系方式字段。"""
from __future__ import annotations

from datetime import datetime, timezone

from app.adapters.event_source_mock import MockEventSource, build_demo_events
from app.api.public_events import SiteEventOut, list_site_events
from app.models.site_event_view import FORBIDDEN_COLUMN_TOKENS
from app.sync.event_sync import EventSyncService
from tests.conftest import ORG_ID, SITE_ID


def _run_sync(session_factory) -> None:
    service = EventSyncService(
        session_factory,
        MockEventSource(build_demo_events()),
        ORG_ID,
        SITE_ID,
        now=lambda: datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc),
    )
    result = service.run_once()
    assert result.created == 2


def test_public_payload_excludes_closed_door(session_factory, session):
    _run_sync(session_factory)
    payload = list_site_events(
        org_id=ORG_ID,
        site_id=SITE_ID,
        only_upcoming=False,
        limit=200,
        session=session,
    )
    assert sorted(item.event_id for item in payload) == [
        "evt-demo-member-002",
        "evt-demo-public-001",
    ]
    for item in payload:
        dumped = item.model_dump()
        for token in FORBIDDEN_COLUMN_TOKENS:
            assert not any(token in key.lower() for key in dumped), token


def test_output_model_fields_are_whitelisted():
    field_names = {name.lower() for name in SiteEventOut.model_fields}
    for token in FORBIDDEN_COLUMN_TOKENS:
        assert not any(token in name for name in field_names), token
