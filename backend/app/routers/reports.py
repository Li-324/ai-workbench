"""报表中心：列表 / 详情 / 生成 / 推送。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import get_db
from ..jobs.runner import push_report_with_alerts
from ..models import Report, User
from ..schemas import ReportGenerateRequest
from ..security import client_ip, get_current_user, require_min_role
from ..services.alerts import raise_alert
from ..services.data_pipeline import NoDataError, app_today
from ..services.report_service import generate_report, report_to_detail, report_to_summary

router = APIRouter(prefix="/api/reports", tags=["reports"])

analyst_only = require_min_role("analyst")


@router.get("")
def list_reports(
    limit: int = Query(default=30, ge=1, le=100),
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = db.query(Report).order_by(Report.report_date.desc()).limit(limit).all()
    return {"reports": [report_to_summary(r) for r in rows]}


@router.get("/{report_id}")
def get_report(report_id: int, _user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(404, "报表不存在")
    return report_to_detail(report)


@router.post("/generate")
def generate(
    payload: ReportGenerateRequest,
    request: Request,
    user: User = Depends(analyst_only),
    db: Session = Depends(get_db),
):
    target = payload.date or app_today()
    ip = client_ip(request)
    try:
        report = generate_report(db, target, trigger="manual", model=payload.model)
    except NoDataError as exc:
        raise_alert(
            db,
            "quality:data_missing",
            "critical",
            f"数据缺失：{target.isoformat()} 的数据未到达",
            f"{exc}\n- 数据日期：{target.isoformat()}\n- 触发来源：手动生成报表（{user.username}）",
        )
        audit(db, "report_generate_failed", user=user, resource=f"report:{target.isoformat()}", detail={"error": str(exc)}, ip=ip)
        db.commit()
        raise HTTPException(409, f"{target.isoformat()} 的数据尚未到达，无法生成报表，请先拉取数据或检查上游。")

    g = report.grounding_json or {}
    push_result = None
    if payload.push:
        push_result = push_report_with_alerts(db, report, trigger="manual")
    audit(
        db,
        "report_generate",
        user=user,
        resource=f"report:{report.id}",
        detail={
            "date": target.isoformat(),
            "status": report.status,
            "model": report.model,
            "latency_ms": report.latency_ms,
            "grounding": {"supported": g.get("supported"), "total": g.get("total"), "ratio": g.get("ratio"), "mode": g.get("mode")},
            "push": push_result["status"] if push_result else None,
        },
        ip=ip,
    )
    db.commit()
    data = report_to_detail(report)
    data["push_result"] = {"status": push_result["status"], "summary": push_result["summary"]} if push_result else None
    return data


@router.post("/{report_id}/push")
def push(
    report_id: int,
    request: Request,
    user: User = Depends(analyst_only),
    db: Session = Depends(get_db),
):
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(404, "报表不存在")
    res = push_report_with_alerts(db, report, trigger="manual")
    audit(db, "report_push", user=user, resource=f"report:{report.id}", detail={"status": res["status"], "summary": res["summary"]}, ip=client_ip(request))
    db.commit()
    db.refresh(report)
    return {
        "report": report_to_summary(report),
        "push": {"status": res["status"], "summary": res["summary"], "results": res["results"]},
    }
