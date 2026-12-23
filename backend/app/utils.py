"""通用小工具。"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .config import get_settings
from .models import as_utc


def iso_utc(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return as_utc(dt).isoformat().replace("+00:00", "Z")


def fmt_local(dt: datetime | None, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    if dt is None:
        return "-"
    return as_utc(dt).astimezone(ZoneInfo(get_settings().timezone)).strftime(fmt)


def now_local_str(fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    return datetime.now(ZoneInfo(get_settings().timezone)).strftime(fmt)
