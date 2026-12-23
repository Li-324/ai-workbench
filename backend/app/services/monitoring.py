"""数据质量巡检流程：评估 → 持久化结果 → 触发/恢复告警。"""
from __future__ import annotations

import logging
from datetime import date, datetime

from sqlalchemy.orm import Session

from ..models import utcnow
from ..settings_store import SETTING_LAST_QUALITY_CHECK, set_setting
from .alerts import raise_alert, resolve_missing
from .data_pipeline import app_now, evaluate_quality, expected_data_date

logger = logging.getLogger("app.monitoring")

QUALITY_PREFIX = "quality:"


def run_quality_check_flow(
    db: Session,
    *,
    trigger: str = "schedule",
    target_date: date | None = None,
    now: datetime | None = None,
) -> dict:
    """对期望日期执行数据质量巡检，并驱动告警去重/恢复。"""
    now = now or app_now()
    td = target_date or expected_data_date(now)
    result = evaluate_quality(td)
    result["trigger"] = trigger
    set_setting(db, SETTING_LAST_QUALITY_CHECK, result)

    active_keys: set[str] = set()
    alerts_out: list[dict] = []
    for issue in result["issues"]:
        key = QUALITY_PREFIX + issue["key"]
        active_keys.add(key)
        detail = f"{issue['detail']}\n- 数据日期：{result['date']}\n- 巡检时间：{result['checked_at']}"
        outcome = raise_alert(db, key, issue["level"], issue["title"], detail)
        alerts_out.append({"key": key, "level": issue["level"], "notified": outcome["notified"], "count": outcome["alert"].count})

    resolved = resolve_missing(db, QUALITY_PREFIX, active_keys)
    db.flush()
    return {
        "passed": result["passed"],
        "date": result["date"],
        "checked_at": result["checked_at"],
        "issues": result["issues"],
        "stats": result["stats"],
        "trigger": trigger,
        "alerts": alerts_out,
        "resolved": resolved,
    }
