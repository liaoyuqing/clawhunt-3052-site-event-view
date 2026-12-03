"""源活动 → 读模型的字段归一化（白名单取值的唯一入口）。

三条硬规则：
1. summary 超过 120 字按「保留前 119 字 + 省略号」截断入库（不拒绝整条活动，官网宁可少字也不丢活动）；
2. venue_label 只保留空间名称，源系统给的地址、门牌、楼层、座号一律剥掉；
3. 只按白名单取值，源模型里的 signup_count / registrant_ids 永远不进返回值。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Iterable, TypeVar

from app.adapters.base import SourceEvent
from app.models.site_event_view import (
    INDUSTRY_TAG_MAX_CHARS,
    INDUSTRY_TAGS_MAX_ITEMS,
    SUMMARY_MAX_CHARS,
    VENUE_LABEL_MAX_CHARS,
    CapacityStatus,
    SignupChannel,
)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WHITESPACE = re.compile(r"\s+")
# 空间名称与地址/楼栋的常见分隔符：只取第一段。
_VENUE_SEPARATORS = re.compile(r"[·｜|，,（(\-—–]")
# 名称里混进来的地址尾巴：路/街/道+门牌、门牌、楼层、座栋。
_ADDRESS_TAIL = re.compile(
    r"(?:[\u4e00-\u9fff]{1,8}(?:路|街|道|巷|弄|大道)\s*\d+\s*号?"
    r"|\d+\s*号(?:楼|院|大厦)?"
    r"|[A-Za-z]?\d+\s*(?:层|楼|室|座|栋)"
    r"|[A-Za-z]\s*座)"
)
_URL_PREFIXES = ("https://", "http://")


def _clean_text(value: str | None) -> str:
    if value is None:
        return ""
    text = _CONTROL_CHARS.sub("", str(value))
    return _WHITESPACE.sub(" ", text).strip()


def as_utc(value: datetime | None) -> datetime | None:
    """统一成带时区的 UTC；SQLite 读回来可能是 naive，按 UTC 解释。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def normalize_title(value: str | None, *, max_chars: int = 200) -> str:
    title = _clean_text(value)
    if not title:
        return "未命名活动"
    return title[:max_chars]


def normalize_summary(value: str | None, *, max_chars: int = SUMMARY_MAX_CHARS) -> str | None:
    """按 Unicode 码点计长（中文 1 字算 1，不是字节数），**含省略号在内**总长 <= max_chars。

    - 长度 <= max_chars：原样返回；
    - 长度 > max_chars：取前 max_chars-1 个码点、去掉尾部空白后接「…」，
      因此总长恒为 max_chars（若尾部空白被去掉则略短，仍满足 <= max_chars）。
    """
    text = _clean_text(value)
    if not text:
        return None
    if len(text) <= max_chars:
        return text
    truncated = text[: max_chars - 1].rstrip() + "…"
    if len(truncated) > max_chars:  # 兜底：任何未来改动都不得越界
        truncated = truncated[:max_chars]
    assert len(truncated) <= max_chars, "summary 超过上限"
    return truncated


def normalize_venue_label(
    venue_name: str | None, venue_address: str | None = None
) -> str | None:
    """只保留空间名称：先去掉与地址完全相同的片段，再按分隔符/地址尾巴截断。"""
    label = _clean_text(venue_name)
    if not label:
        return None
    address = _clean_text(venue_address)
    if address:
        label = label.replace(address, " ")
    label = _VENUE_SEPARATORS.split(label)[0]
    label = _ADDRESS_TAIL.split(label)[0]
    label = _clean_text(label).strip("-—·,， ")
    if not label:
        return None
    return label[:VENUE_LABEL_MAX_CHARS]


def normalize_tags(tags: Iterable[str] | None) -> list[str]:
    """去空、去重、限制条数与单条长度；顺序保持源顺序。"""
    result: list[str] = []
    for raw in tags or []:
        tag = _clean_text(raw)[:INDUSTRY_TAG_MAX_CHARS]
        if tag and tag not in result:
            result.append(tag)
        if len(result) >= INDUSTRY_TAGS_MAX_ITEMS:
            break
    return result


def normalize_cover_url(value: str | None) -> str | None:
    """只接受 http(s) 绝对地址，避免 javascript:/data: 之类的注入面。"""
    url = _clean_text(value)
    if not url or not url.lower().startswith(_URL_PREFIXES):
        return None
    return url[:512]


def normalize_mini_program_path(value: str | None) -> str | None:
    path = _clean_text(value)
    if not path:
        return None
    if not path.startswith("/"):
        path = "/" + path
    return path[:255]


EnumT = TypeVar("EnumT", bound=Enum)


def coerce_enum(value: object, enum_cls: type[EnumT], default: EnumT) -> EnumT:
    """把源系统字符串收敛到枚举；无法识别时用安全默认值，绝不让脏值入库。"""
    try:
        return enum_cls(str(value).strip().lower())
    except (ValueError, AttributeError):
        return default


def build_view_values(event: SourceEvent, *, synced_at: datetime) -> dict[str, object]:
    """按字段白名单构造读模型取值；不包含任何报名人数/报名者字段。"""
    return {
        "title": normalize_title(event.title),
        "event_type": event.event_type,
        "start_at": as_utc(event.start_at),
        "end_at": as_utc(event.end_at),
        "venue_label": normalize_venue_label(event.venue_name, event.venue_address),
        "cover_url": normalize_cover_url(event.cover_url),
        "summary": normalize_summary(event.summary),
        "industry_tags": normalize_tags(event.industry_tags),
        "signup_channel": coerce_enum(event.signup_channel, SignupChannel, SignupChannel.NONE),
        "capacity_status": coerce_enum(event.capacity_status, CapacityStatus, CapacityStatus.OPEN),
        "mini_program_path": normalize_mini_program_path(event.mini_program_path),
        "synced_at": synced_at,
    }
