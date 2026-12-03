"""活动模块「公开活动查询」适配器契约。

真实对接时只要实现 EventSource 协议（一个方法），把活动模块的返回值映射成 SourceEvent 即可；
同步任务、告警与软删除逻辑完全复用。字段映射见 README「字段映射表」。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol, runtime_checkable


class EventSourceError(RuntimeError):
    """活动模块不可用（网络、鉴权、限流、5xx 等）。同步任务据此累计失败次数。"""


@dataclass(frozen=True, slots=True)
class SourceEvent:
    """活动模块返回的单条活动（源系统模型）。

    注意：源模型里可以带 signup_count / registrant_ids 这类运营数据，
    但同步任务只按白名单取值，绝不把它们写进 site_event_view。
    """

    event_id: str
    title: str
    event_type: str
    start_at: datetime
    end_at: datetime | None = None
    # 源系统的场地：名称与地址分开给；读模型只取名称。
    venue_name: str | None = None
    venue_address: str | None = None
    cover_url: str | None = None
    summary: str | None = None
    industry_tags: list[str] = field(default_factory=list)
    signup_channel: str = "none"
    capacity_status: str = "open"
    mini_program_path: str | None = None
    # scheduled / ongoing / cancelled；cancelled 与 closed_door 一样触发软删除。
    status: str = "scheduled"
    updated_at: datetime | None = None
    # 上游契约：活动新建时 updated_at 必须等于 created_at，增量同步据此不漏新建活动。
    created_at: datetime | None = None
    # 以下两个字段刻意保留在源模型里，用来证明同步任务不会把它们复制进读模型。
    signup_count: int | None = None
    registrant_ids: list[str] = field(default_factory=list)


@runtime_checkable
class EventSource(Protocol):
    """活动模块公开活动查询接口（增量）。"""

    def fetch_public_events(
        self,
        *,
        org_id: uuid.UUID,
        site_id: uuid.UUID,
        updated_since: datetime | None = None,
    ) -> list[SourceEvent]:
        """返回 updated_since 之后（含等于）有变化的公开活动；None 表示全量。

        上游契约（实现必须满足，否则增量会漏活动）：
        - **包含性**：必须返回 `updated_at >= updated_since` 的所有活动（含恰好等于）；
        - **新建活动**：活动新建时 `updated_at` 必须等于其 `created_at`，因此只要
          `created_at >= updated_since`，新建活动必然落在本轮结果里，不需要额外的全表扫描；
        - **状态变更**：取消、改为 closed_door 等跨状态变化同样通过 `updated_at` 前移体现，
          不能只改 status 而不动 updated_at；
        - 只返回 event_type in (public, member_only, closed_door) 的活动；
        - 已被取消的活动也要返回（status=cancelled），同步任务负责软删除；
        - 任何失败抛 EventSourceError（或任意异常，同步任务按失败处理）。
        """
        ...
