"""create site_event_view and site_event_sync_state

Revision ID: 20261203_0001
Revises:
Create Date: 2026-12-03

读模型 site_event_view 只存官网展示需要的字段：
event_type 的库级枚举只有 public / member_only，闭门会在数据库层就写不进来；
capacity_status 只存枚举，不存任何报名人数；
没有任何报名者信息列（见 app/models/site_event_view.py 的禁用列名清单）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261203_0001"
down_revision = None
branch_labels = None
depends_on = None

EVENT_TYPE_ENUM = "site_event_type"
SIGNUP_CHANNEL_ENUM = "site_event_signup_channel"
CAPACITY_STATUS_ENUM = "site_event_capacity_status"


def upgrade() -> None:
    event_type = sa.Enum("public", "member_only", name=EVENT_TYPE_ENUM)
    signup_channel = sa.Enum(
        "mini_program", "onsite", "none", name=SIGNUP_CHANNEL_ENUM
    )
    capacity_status = sa.Enum(
        "open", "few_left", "full", "ended", name=CAPACITY_STATUS_ENUM
    )

    op.create_table(
        "site_event_view",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("event_id", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("event_type", event_type, nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("venue_label", sa.String(length=120), nullable=True),
        sa.Column("cover_url", sa.String(length=512), nullable=True),
        sa.Column("summary", sa.String(length=120), nullable=True),
        sa.Column(
            "industry_tags",
            sa.JSON().with_variant(postgresql.JSONB, "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "signup_channel",
            signup_channel,
            nullable=False,
            server_default="none",
        ),
        sa.Column(
            "capacity_status",
            capacity_status,
            nullable=False,
            server_default="open",
        ),
        sa.Column("mini_program_path", sa.String(length=255), nullable=True),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("created_by", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_site_event_view"),
        sa.UniqueConstraint(
            "org_id",
            "site_id",
            "event_id",
            name="uq_site_event_view_scope_event",
        ),
    )
    op.create_index(
        "ix_site_event_view_org_id", "site_event_view", ["org_id"], unique=False
    )
    op.create_index(
        "ix_site_event_view_site_id", "site_event_view", ["site_id"], unique=False
    )
    op.create_index(
        "ix_site_event_view_public_list",
        "site_event_view",
        ["org_id", "site_id", "deleted_at", "start_at"],
        unique=False,
    )

    op.create_table(
        "site_event_sync_state",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("org_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("site_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "consecutive_failures",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("adapter_name", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_site_event_sync_state"),
        sa.UniqueConstraint(
            "org_id",
            "site_id",
            name="uq_site_event_sync_state_scope",
        ),
    )


def downgrade() -> None:
    op.drop_table("site_event_sync_state")
    op.drop_index("ix_site_event_view_public_list", table_name="site_event_view")
    op.drop_index("ix_site_event_view_site_id", table_name="site_event_view")
    op.drop_index("ix_site_event_view_org_id", table_name="site_event_view")
    op.drop_table("site_event_view")
    if op.get_bind().dialect.name == "postgresql":
        # PostgreSQL 原生枚举类型不随表删除，需显式清理。
        for enum_name in (
            CAPACITY_STATUS_ENUM,
            SIGNUP_CHANNEL_ENUM,
            EVENT_TYPE_ENUM,
        ):
            op.execute(sa.text(f"DROP TYPE IF EXISTS {enum_name}"))
