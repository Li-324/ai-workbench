"""system_settings 表的读写助手。"""
from __future__ import annotations

from sqlalchemy.orm import Session

from .models import SystemSetting, as_utc, utcnow

SETTING_DEMO_FAULT = "demo_fault"
SETTING_LAST_QUALITY_CHECK = "last_quality_check"
SETTING_WORKER_HEARTBEAT = "worker_heartbeat"

VALID_FAULTS = ("none", "missing_data", "row_drop", "bad_values")


def get_setting(db: Session, key: str, default=None):
    row = db.get(SystemSetting, key)
    if row is None or row.value is None:
        return default
    return row.value


def set_setting(db: Session, key: str, value) -> None:
    row = db.get(SystemSetting, key)
    if row is None:
        db.add(SystemSetting(key=key, value=value, updated_at=utcnow()))
    else:
        row.value = value
        row.updated_at = utcnow()
    db.flush()


def get_demo_fault(db: Session) -> str:
    value = get_setting(db, SETTING_DEMO_FAULT, "none")
    return value if value in VALID_FAULTS else "none"


def heartbeat_age_seconds(db: Session):
    """返回 worker 心跳距今秒数；无心跳返回 None。"""
    hb = get_setting(db, SETTING_WORKER_HEARTBEAT)
    if not isinstance(hb, dict) or not hb.get("at"):
        return None
    from datetime import datetime, timezone

    try:
        at = datetime.fromisoformat(hb["at"])
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return max(0.0, (utcnow() - at).total_seconds())


def get_heartbeat_age(db: Session):
    return heartbeat_age_seconds(db)


__all__ = [
    "SETTING_DEMO_FAULT",
    "SETTING_LAST_QUALITY_CHECK",
    "SETTING_WORKER_HEARTBEAT",
    "VALID_FAULTS",
    "get_setting",
    "set_setting",
    "get_demo_fault",
    "heartbeat_age_seconds",
    "as_utc",
]
