"""告警生命周期：触发 / 冷却期去重 / 恢复通知。

- 同一 key 的告警在冷却期（ALERT_COOLDOWN_MINUTES）内只推送一次，后续触发只累加 count；
- 巡检通过时由调用方调用 resolve_* 发送一次“已恢复”通知；
- 告警状态持久化在 alerts 表，供监控面板展示。
"""
from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Alert, as_utc, utcnow
from ..utils import fmt_local
from . import notifier

logger = logging.getLogger("app.alerts")

_LEVEL_CN = {"critical": "严重告警", "warning": "告警", "info": "通知"}
_LEVEL_EMOJI = {"critical": "🚨", "warning": "⚠️", "info": "ℹ️"}


def _cooldown_ok(alert: Alert, now) -> bool:
    if alert.last_notified_at is None:
        return True
    cooldown = timedelta(minutes=get_settings().alert_cooldown_minutes)
    return (now - as_utc(alert.last_notified_at)) >= cooldown


def raise_alert(db: Session, key: str, level: str, title: str, detail: str) -> dict:
    """上报一个告警。返回 {"alert": Alert, "notified": bool}。"""
    now = utcnow()
    alert = db.query(Alert).filter(Alert.key == key).one_or_none()
    reopened = False
    if alert is None:
        alert = Alert(key=key, level=level, title=title, detail=detail, status="open", count=1, first_seen_at=now, last_seen_at=now)
        db.add(alert)
        db.flush()
        should_notify = True
    else:
        if alert.status == "resolved":
            reopened = True
            alert.status = "open"
            alert.resolved_at = None
            alert.first_seen_at = now
            alert.count = 1
            should_notify = _cooldown_ok(alert, now)
        else:
            alert.count += 1
            should_notify = _cooldown_ok(alert, now)
        alert.level = level
        alert.title = title
        alert.detail = detail
        alert.last_seen_at = now
        db.flush()

    notified = False
    if should_notify:
        emoji = _LEVEL_EMOJI.get(level, "⚠️")
        level_cn = _LEVEL_CN.get(level, "告警")
        body = (
            f"{emoji} **{title}**\n\n"
            f"{detail}\n\n"
            f"- 级别：{level_cn}（{level}）\n"
            f"- 首次发现：{fmt_local(alert.first_seen_at)}\n"
            "- 处理入口：登录 Insight Workbench → 监控面板"
        )
        res = notifier.notify(f"{level_cn} · {title}", body, level=level, footer="Insight Workbench · 自动监控告警")
        alert.last_notified_at = now
        db.flush()
        notified = True
        logger.warning("ALERT raised key=%s level=%s count=%s reopened=%s notified=%s status=%s", key, level, alert.count, reopened, notified, res["status"])
    else:
        logger.info("ALERT suppressed by cooldown key=%s count=%s", key, alert.count)
    return {"alert": alert, "notified": notified}


def resolve_alert(db: Session, key: str, *, notify_recovery: bool = True) -> bool:
    """把 open 告警置为 resolved，并发送恢复通知。"""
    alert = db.query(Alert).filter(Alert.key == key).one_or_none()
    if alert is None or alert.status != "open":
        return False
    now = utcnow()
    alert.status = "resolved"
    alert.resolved_at = now
    db.flush()
    if notify_recovery:
        body = (
            f"✅ **{alert.title}** 已恢复\n\n"
            f"- 首次发现：{fmt_local(alert.first_seen_at)}\n"
            f"- 恢复时间：{fmt_local(now)}\n"
            f"- 影响期间共触发 {alert.count} 次巡检"
        )
        notifier.notify(f"已恢复 · {alert.title}", body, level="resolved", footer="Insight Workbench · 自动监控告警")
    logger.info("ALERT resolved key=%s", key)
    return True


def resolve_missing(db: Session, prefix: str, active_keys: set[str]) -> list[str]:
    """把以 prefix 开头、但本次巡检未再触发的 open 告警全部恢复。"""
    resolved: list[str] = []
    rows = db.query(Alert).filter(Alert.status == "open", Alert.key.like(f"{prefix}%")).all()
    for alert in rows:
        if alert.key not in active_keys:
            if resolve_alert(db, alert.key):
                resolved.append(alert.key)
    return resolved


def alert_to_dict(alert: Alert) -> dict:
    return {
        "id": alert.id,
        "key": alert.key,
        "level": alert.level,
        "title": alert.title,
        "detail": alert.detail,
        "status": alert.status,
        "count": alert.count,
        "first_seen_at": as_utc(alert.first_seen_at).isoformat().replace("+00:00", "Z") if alert.first_seen_at else None,
        "last_seen_at": as_utc(alert.last_seen_at).isoformat().replace("+00:00", "Z") if alert.last_seen_at else None,
        "last_notified_at": as_utc(alert.last_notified_at).isoformat().replace("+00:00", "Z") if alert.last_notified_at else None,
        "resolved_at": as_utc(alert.resolved_at).isoformat().replace("+00:00", "Z") if alert.resolved_at else None,
    }
