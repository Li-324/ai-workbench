"""监控面板数据与运维操作：状态聚合、手动巡检、手动拉取数据。"""
from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import get_db
from ..jobs.runner import run_fetch, run_quality_check
from ..models import Alert, Report, TaskRun, User
from ..security import client_ip, get_current_user, require_min_role
from ..services import notifier
from ..services.alerts import alert_to_dict
from ..services.data_pipeline import (
    DataSourceError,
    app_now,
    app_today,
    data_deadline,
    expected_data_date,
    processed_path,
    raw_path,
    trend_totals,
)
from ..services.report_service import report_to_summary
from ..settings_store import (
    SETTING_LAST_QUALITY_CHECK,
    SETTING_WORKER_HEARTBEAT,
    get_demo_fault,
    get_setting,
    heartbeat_age_seconds,
)
from ..utils import iso_utc

router = APIRouter(prefix="/api/monitor", tags=["monitor"])

analyst_only = require_min_role("analyst")


def _task_dict(t: TaskRun) -> dict:
    return {
        "id": t.id,
        "job_name": t.job_name,
        "run_key": t.run_key,
        "status": t.status,
        "trigger": t.trigger,
        "started_at": iso_utc(t.started_at),
        "finished_at": iso_utc(t.finished_at),
        "duration_ms": t.duration_ms,
        "detail": t.detail,
    }


def _latest_processed_date(today, max_back: int = 14):
    for i in range(0, max_back + 1):
        d = today - timedelta(days=i)
        if processed_path(d).exists():
            return d
    return None


@router.get("/status")
def status(_user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    settings = get_settings()
    now = app_now()
    today = now.date()
    hb_age = heartbeat_age_seconds(db)
    latest_processed = _latest_processed_date(today)

    open_alerts = db.query(Alert).filter(Alert.status == "open").order_by(Alert.last_seen_at.desc()).all()
    recent_alerts = db.query(Alert).order_by(Alert.last_seen_at.desc(), Alert.id.desc()).limit(12).all()
    runs = db.query(TaskRun).order_by(TaskRun.id.desc()).limit(20).all()
    latest_report = db.query(Report).order_by(Report.report_date.desc()).first()

    return {
        "server_time": now.isoformat(),
        "timezone": settings.timezone,
        "data": {
            "today": today.isoformat(),
            "expected_date": expected_data_date(now).isoformat(),
            "deadline": data_deadline(today).isoformat(),
            "today_raw_exists": raw_path(today).exists(),
            "today_processed_exists": processed_path(today).exists(),
            "latest_processed_date": latest_processed.isoformat() if latest_processed else None,
            "demo_fault": get_demo_fault(db),
        },
        "heartbeat": {
            "raw": get_setting(db, SETTING_WORKER_HEARTBEAT),
            "age_seconds": round(hb_age, 1) if hb_age is not None else None,
            "healthy": hb_age is not None and hb_age <= settings.worker_heartbeat_timeout_seconds,
            "timeout_seconds": settings.worker_heartbeat_timeout_seconds,
            "required": settings.require_worker,
        },
        "quality": get_setting(db, SETTING_LAST_QUALITY_CHECK),
        "alerts_open": [alert_to_dict(a) for a in open_alerts],
        "alerts_recent": [alert_to_dict(a) for a in recent_alerts],
        "task_runs": [_task_dict(t) for t in runs],
        "latest_report": report_to_summary(latest_report) if latest_report else None,
        "revenue_trend": trend_totals(14, end_date=latest_processed or today),
        "channels": {
            "enabled": settings.channels,
            "configured": {
                "feishu": bool(settings.feishu_webhook_url),
                "wecom": bool(settings.wecom_webhook_url),
                "console": True,
            },
            "feishu_webhook_masked": notifier.mask_url(settings.feishu_webhook_url),
        },
        "schedule": {
            "report_cron": f"{settings.report_cron_hour:02d}:{settings.report_cron_minute:02d}",
            "data_deadline": f"{settings.data_deadline_hour:02d}:{settings.data_deadline_minute:02d}",
            "quality_interval_minutes": settings.quality_interval_minutes,
            "alert_cooldown_minutes": settings.alert_cooldown_minutes,
        },
    }


@router.post("/check")
def manual_check(
    request: Request,
    user: User = Depends(analyst_only),
    db: Session = Depends(get_db),
):
    """立即对“今天”执行一次数据质量巡检（用于演练与故障排查）。"""
    target = app_today()
    result = run_quality_check(db, trigger="manual", target_date=target)
    audit(
        db,
        "monitor_check",
        user=user,
        resource=f"quality:{target.isoformat()}",
        detail={"passed": result["passed"], "issues": [i["key"] for i in result["issues"]], "alerts": result["alerts"], "resolved": result["resolved"]},
        ip=client_ip(request),
    )
    db.commit()
    return result


@router.post("/fetch")
def manual_fetch(
    request: Request,
    user: User = Depends(analyst_only),
    db: Session = Depends(get_db),
):
    """手动执行“拉取上游数据 + 清洗”（模拟故障恢复后重新取数）。"""
    target = app_today()
    try:
        result = run_fetch(target, db=db)
    except DataSourceError as exc:
        audit(db, "monitor_fetch_failed", user=user, resource=f"data:{target.isoformat()}", detail={"error": str(exc)}, ip=client_ip(request))
        db.commit()
        raise HTTPException(409, f"上游数据源拉取失败：{exc}")
    audit(db, "monitor_fetch", user=user, resource=f"data:{target.isoformat()}", detail=result, ip=client_ip(request))
    db.commit()
    return result


__all__ = ["router", "iso_utc"]
