"""时间工具：数据库统一保存无时区的 UTC 时间。"""

from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    """返回当前 UTC 时间，去掉 tzinfo，便于 SQLite 排序和比较。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_naive_utc(value: datetime | None) -> datetime | None:
    """把带时区的时间转换成无时区的 UTC 时间；不带时区的时间视为 UTC。"""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value
