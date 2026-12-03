"""官网公开读接口：只暴露读模型白名单字段。"""
from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.db import get_session
from app.models.site_event_view import SiteEventView
from app.sync.event_sync import list_public_events

router = APIRouter(prefix="/api/v1/site/events", tags=["site-events"])


class SiteEventOut(BaseModel):
    """公开活动输出模型：没有报名人数、没有报名者、没有地址。"""

    id: uuid.UUID
    event_id: str
    title: str
    event_type: str
    start_at: datetime
    end_at: datetime | None
    venue_label: str | None
    cover_url: str | None
    summary: str | None
    industry_tags: list[str]
    signup_channel: str
    capacity_status: str
    mini_program_path: str | None
    synced_at: datetime


def _enum_value(value: object) -> str:
    return value.value if isinstance(value, Enum) else str(value)


def to_public_payload(row: SiteEventView) -> SiteEventOut:
    return SiteEventOut(
        id=row.id,
        event_id=row.event_id,
        title=row.title,
        event_type=_enum_value(row.event_type),
        start_at=row.start_at,
        end_at=row.end_at,
        venue_label=row.venue_label,
        cover_url=row.cover_url,
        summary=row.summary,
        industry_tags=list(row.industry_tags or []),
        signup_channel=_enum_value(row.signup_channel),
        capacity_status=_enum_value(row.capacity_status),
        mini_program_path=row.mini_program_path,
        synced_at=row.synced_at,
    )


@router.get("", response_model=list[SiteEventOut])
def list_site_events(
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    only_upcoming: bool = True,
    limit: int = Query(default=100, ge=1, le=200),
    session: Session = Depends(get_session),
) -> list[SiteEventOut]:
    """返回官网活动日历：只含 public / member_only 且未软删除的活动。"""
    rows = list_public_events(
        session,
        org_id=org_id,
        site_id=site_id,
        only_upcoming=only_upcoming,
        limit=limit,
    )
    return [to_public_payload(row) for row in rows]
