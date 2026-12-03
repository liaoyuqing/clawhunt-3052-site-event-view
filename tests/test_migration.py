"""Alembic 迁移真跑：upgrade head 建表、列与白名单一致，downgrade base 可回滚。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.models.site_event_view import SITE_EVENT_VIEW_COLUMNS

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _config(db_url: str) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "alembic"))
    # 等价于命令行 -x db_url=...
    config.cmd_opts = SimpleNamespace(x=[f"db_url={db_url}"])
    return config


def test_upgrade_head_creates_read_model(tmp_path):
    db_url = f"sqlite:///{(tmp_path / 'migration.db').as_posix()}"
    command.upgrade(_config(db_url), "head")

    engine = create_engine(db_url, future=True)
    try:
        inspector = inspect(engine)
        assert inspector.has_table("site_event_view")
        assert inspector.has_table("site_event_sync_state")

        columns = {column["name"] for column in inspector.get_columns("site_event_view")}
        assert columns == set(SITE_EVENT_VIEW_COLUMNS)
        assert len(columns) == len(SITE_EVENT_VIEW_COLUMNS)

        unique_names = {
            constraint["name"] for constraint in inspector.get_unique_constraints("site_event_view")
        }
        assert "uq_site_event_view_scope_event" in unique_names
    finally:
        engine.dispose()


def test_downgrade_base_removes_tables(tmp_path):
    db_url = f"sqlite:///{(tmp_path / 'migration-downgrade.db').as_posix()}"
    config = _config(db_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")

    engine = create_engine(db_url, future=True)
    try:
        inspector = inspect(engine)
        assert not inspector.has_table("site_event_view")
        assert not inspector.has_table("site_event_sync_state")
    finally:
        engine.dispose()
