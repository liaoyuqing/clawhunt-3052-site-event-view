"""官网活动日历公开读模型 site_event_view。

官网（以及小程序分享页）不直接读活动模块的业务表，只读这张由同步任务维护的只读读模型。
本文件同时定义字段白名单、枚举与禁用列名清单：

- 字段白名单：SITE_EVENT_VIEW_COLUMNS，测试用 inspect(engine).get_columns() 逐列比对；
- 禁用列名清单：FORBIDDEN_COLUMN_TOKENS，报名人数与报名者信息一律不得进入读模型；
- 报名容量只用 capacity_status 枚举表达，不存任何数字。
"""
from __future__ import annotations

import enum
from datetime import datetime

from sqlalchemy import DateTime, Enum, Index, JSON, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import UnifiedBusinessFieldsMixin, Base

# 活动类型：官网只收公开（public）与会员专享（member_only）两类。
# closed_door（闭门会）不在数据库枚举里，任何写入都会在绑定参数阶段被拒绝。
EVENT_TYPE_PUBLIC = "public"
EVENT_TYPE_MEMBER_ONLY = "member_only"
EVENT_TYPE_CLOSED_DOOR = "closed_door"
PUBLIC_EVENT_TYPES: tuple[str, ...] = (EVENT_TYPE_PUBLIC, EVENT_TYPE_MEMBER_ONLY)

# summary 长度上限（按 Unicode 码点计，与 PostgreSQL varchar(120) 的字符语义一致）。
SUMMARY_MAX_CHARS = 120
VENUE_LABEL_MAX_CHARS = 120
INDUSTRY_TAGS_MAX_ITEMS = 20
INDUSTRY_TAG_MAX_CHARS = 32


class EventType(str, enum.Enum):
    """活动类型（源系统取值）；closed_door 仅用于同步侧判断，永不入库。"""

    PUBLIC = EVENT_TYPE_PUBLIC
    MEMBER_ONLY = EVENT_TYPE_MEMBER_ONLY
    CLOSED_DOOR = EVENT_TYPE_CLOSED_DOOR


class SignupChannel(str, enum.Enum):
    """报名入口：小程序 / 现场 / 不开放报名。"""

    MINI_PROGRAM = "mini_program"
    ONSITE = "onsite"
    NONE = "none"


class CapacityStatus(str, enum.Enum):
    """报名容量状态：只给状态，不给具体人数。"""

    OPEN = "open"
    FEW_LEFT = "few_left"
    FULL = "full"
    ENDED = "ended"


# ---------------------------------------------------------------------------
# 字段白名单（读模型允许存在的全部列，含统一业务字段）
# ---------------------------------------------------------------------------
SITE_EVENT_VIEW_COLUMNS: tuple[str, ...] = (
    "id",
    "org_id",
    "site_id",
    "event_id",
    "title",
    "event_type",
    "start_at",
    "end_at",
    "venue_label",
    "cover_url",
    "summary",
    "industry_tags",
    "signup_channel",
    "capacity_status",
    "mini_program_path",
    "synced_at",
    "created_at",
    "created_by",
    "updated_at",
    "deleted_at",
)

# ---------------------------------------------------------------------------
# 禁用列名清单：报名人数、报名者信息、联系方式一律不得出现在读模型里。
# 测试会遍历该清单，断言每个片段都不出现在 site_event_view 的实际列名中。
# ---------------------------------------------------------------------------
FORBIDDEN_COLUMN_TOKENS: tuple[str, ...] = (
    "signup_count",
    "signup_total",
    "signup_num",
    "signup_number",
    "registered_count",
    "registrant",
    "registration",
    "attendee",
    "participant",
    "applicant",
    "报名人数",
    "报名者",
    "报名数",
    "人数",
    "手机号",
    "phone",
    "mobile",
    "email",
    "contact",
    "id_card",
    "identity_no",
)


class SiteEventView(UnifiedBusinessFieldsMixin, Base):
    """官网活动日历的只读读模型（同步任务唯一写入方）。"""

    __tablename__ = "site_event_view"

    # 源活动模块的活动 ID；同一租户同一空间内唯一，用于增量 upsert。
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    # 数据库层枚举只有 public / member_only：闭门会即使被误写也会被拒绝。
    event_type: Mapped[str] = mapped_column(
        Enum(
            EVENT_TYPE_PUBLIC,
            EVENT_TYPE_MEMBER_ONLY,
            name="site_event_type",
            native_enum=True,
            create_constraint=True,
            validate_strings=True,
        ),
        nullable=False,
    )
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 只到空间名称，不含门牌、楼层、街道等任何地址信息。
    venue_label: Mapped[str | None] = mapped_column(String(VENUE_LABEL_MAX_CHARS), nullable=True)
    cover_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    summary: Mapped[str | None] = mapped_column(String(SUMMARY_MAX_CHARS), nullable=True)
    industry_tags: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=list
    )
    signup_channel: Mapped[SignupChannel] = mapped_column(
        Enum(
            SignupChannel,
            name="site_event_signup_channel",
            native_enum=True,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=SignupChannel.NONE,
        server_default="none",
    )
    capacity_status: Mapped[CapacityStatus] = mapped_column(
        Enum(
            CapacityStatus,
            name="site_event_capacity_status",
            native_enum=True,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
        ),
        nullable=False,
        default=CapacityStatus.OPEN,
        server_default="open",
    )
    mini_program_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 本行最后一次由同步任务写入的时间（失败时不更新，保证可观测）。
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "org_id", "site_id", "event_id", name="uq_site_event_view_scope_event"
        ),
        Index(
            "ix_site_event_view_public_list",
            "org_id",
            "site_id",
            "deleted_at",
            "start_at",
        ),
    )

    def __repr__(self) -> str:  # pragma: no cover - 调试输出
        return f"<SiteEventView {self.event_id} {self.title!r} {self.event_type}>"
