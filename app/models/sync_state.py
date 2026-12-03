"""同步任务状态表：增量水位与连续失败计数（告警去重依据）。"""
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class SiteEventSyncState(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """每个 (org_id, site_id) 一行，记录上次成功时间与连续失败次数。

    这是同步任务的运维状态表，不是对官网开放的读模型，因此不参与字段白名单，
    也不含任何报名数据；保留计数是为了让「连续 3 次失败」可落库、可断言、可跨进程。
    """

    __tablename__ = "site_event_sync_state"

    org_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    # 上次成功同步完成时间，作为下一次增量同步的 updated_since 水位。
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 本轮连续失败已经告过警的时间；非空表示同一轮故障不再重复告警，成功后清空。
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 预留：适配器实现名，便于多数据源排查。
    adapter_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint("org_id", "site_id", name="uq_site_event_sync_state_scope"),
    )

    def __repr__(self) -> str:  # pragma: no cover - 调试输出
        return (
            f"<SiteEventSyncState {self.org_id}/{self.site_id} "
            f"failures={self.consecutive_failures}>"
        )
