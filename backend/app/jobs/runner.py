"""任务执行层：定时任务与手动触发共用同一套流程，保证幂等与可观测（TaskRun）。"""
from __future__ import annotations

import logging
import os
import socket
import time
import uuid
from datetime import date

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..models import TaskRun, utcnow
from ..services.alerts import raise_alert, resolve_alert
from ..services.data_pipeline import (
    DataSourceError,
    NoDataError,
    app_now,
    app_today,
    expected_data_date,
    fetch_upstream,
    process_raw,
)
from ..services.monitoring import run_quality_check_flow
from ..services.report_service import generate_report, push_report
from ..settings_store import SETTING_WORKER_HEARTBEAT, get_demo_fault, set_setting

logger = logging.getLogger("app.jobs")

PUSH_ALERT_KEY = "pipeline:push_failed"


class PushError(Exception):
    """报表已生成但推送全部失败。"""


def write_heartbeat(db: Session) -> dict:
    payload = {"at": utcnow().isoformat(), "pid": os.getpid(), "host": socket.gethostname()}
    set_setting(db, SETTING_WORKER_HEARTBEAT, payload)
    return payload


def push_report_with_alerts(db: Session, report, *, trigger: str = "manual", channels: list[str] | None = None) -> dict:
    """推送报表，并根据结果触发 / 恢复“推送失败”告警。"""
    res = push_report(db, report, trigger=trigger, channels=channels)
    if res["status"] == "sent":
        resolve_alert(db, PUSH_ALERT_KEY)
    else:
        raise_alert(
            db,
            PUSH_ALERT_KEY,
            "warning",
            f"报表推送失败：{report.report_date.isoformat()}",
            f"推送结果：{res['status']}\n- 失败原因：{res['summary']}\n- 报表状态：{report.status}\n- 可在工作台“报表中心”手动重试推送",
        )
    return res


def run_daily_report(
    db: Session | None = None,
    *,
    target_date: date | None = None,
    trigger: str = "manual",
    push: bool = True,
    model: str | None = None,
    fetch: bool = True,
) -> dict:
    """每日流水线：拉取 → 清洗 → 指标/报表 → 推送。

    - 定时触发（schedule）且当日任务已成功 → 幂等跳过；
    - 手动触发允许重跑（覆盖当日报表）；
    - 无论成功失败，TaskRun / 告警 / 报表都会提交持久化。
    """
    own = db is None
    if own:
        db = SessionLocal()
    try:
        target_date = target_date or app_today()
        run_key = target_date.isoformat()
        existing = (
            db.query(TaskRun).filter(TaskRun.job_name == "daily_report", TaskRun.run_key == run_key).one_or_none()
        )
        if existing is not None and existing.status == "success" and trigger == "schedule":
            return {
                "skipped": True,
                "reason": "今日定时报表任务已成功执行，幂等跳过",
                "task_run_id": existing.id,
                "detail": existing.detail,
            }

        task = existing
        if task is None:
            task = TaskRun(job_name="daily_report", run_key=run_key, status="running", trigger=trigger)
            db.add(task)
            try:
                db.flush()
            except IntegrityError:
                # 并发场景：另一个实例刚插入了同一 run_key
                db.rollback()
                existing = (
                    db.query(TaskRun).filter(TaskRun.job_name == "daily_report", TaskRun.run_key == run_key).one_or_none()
                )
                if existing is not None and existing.status == "success" and trigger == "schedule":
                    return {"skipped": True, "reason": "并发任务已执行成功，幂等跳过", "task_run_id": existing.id, "detail": existing.detail}
                if existing is None:
                    raise
                task = existing
        task.status = "running"
        task.trigger = trigger
        task.started_at = utcnow()
        task.finished_at = None
        task.duration_ms = 0
        task.detail = None
        db.flush()

        started = time.perf_counter()
        detail: dict = {"report_date": target_date.isoformat(), "trigger": trigger}
        try:
            if fetch:
                fault = get_demo_fault(db)
                try:
                    fetch_upstream(target_date, fault=fault)
                    process_raw(target_date)
                except DataSourceError as exc:
                    raise_alert(
                        db,
                        "quality:data_missing",
                        "critical",
                        f"数据缺失：{target_date.isoformat()} 的数据未到达",
                        f"{exc}\n- 数据日期：{target_date.isoformat()}\n- 触发来源：每日报表任务（{trigger}）",
                    )
                    raise
                except NoDataError as exc:
                    raise_alert(
                        db,
                        "quality:data_missing",
                        "critical",
                        f"数据缺失：{target_date.isoformat()} 的数据未到达",
                        f"{exc}\n- 数据日期：{target_date.isoformat()}\n- 触发来源：每日报表任务（{trigger}）",
                    )
                    raise
            try:
                report = generate_report(db, target_date, trigger=trigger, model=model)
            except NoDataError as exc:
                raise_alert(
                    db,
                    "quality:data_missing",
                    "critical",
                    f"数据缺失：{target_date.isoformat()} 的数据未到达",
                    f"{exc}\n- 数据日期：{target_date.isoformat()}\n- 触发来源：每日报表任务（{trigger}）",
                )
                raise

            g = report.grounding_json or {}
            detail.update(
                {
                    "report_id": report.id,
                    "report_status": report.status,
                    "model": report.model,
                    "latency_ms": report.latency_ms,
                    "grounding": {"supported": g.get("supported"), "total": g.get("total"), "ratio": g.get("ratio"), "mode": g.get("mode")},
                }
            )

            if push:
                if report.pushed_at is not None and trigger == "schedule":
                    push_result = {"status": report.push_status or "sent", "summary": "已推送过，跳过重复推送", "skipped": True}
                else:
                    push_result = push_report_with_alerts(db, report, trigger=trigger)
                detail["push"] = {"status": push_result.get("status"), "summary": push_result.get("summary"), "skipped": push_result.get("skipped", False)}
                if push_result.get("status") == "failed":
                    raise PushError(f"报表已生成但推送失败：{push_result.get('summary')}")

            task.status = "success"
            task.detail = detail
            return {"skipped": False, "task_run_id": task.id, "report_id": report.id, "detail": detail}
        except Exception as exc:
            task.status = "failed"
            task.detail = {**detail, "error": (str(exc) or exc.__class__.__name__)[:300]}
            logger.exception("daily_report 执行失败: %s", exc)
            raise
        finally:
            task.finished_at = utcnow()
            task.duration_ms = int((time.perf_counter() - started) * 1000)
            try:
                db.commit()
            except Exception:  # pragma: no cover - 极端情况下的持久化兜底
                db.rollback()
                logger.exception("提交 TaskRun 失败")
    finally:
        if own:
            db.close()


def run_quality_check(db: Session | None = None, *, trigger: str = "schedule", target_date: date | None = None) -> dict:
    """数据质量巡检（记录 TaskRun）。每轮都会真实执行，不做跨轮跳过。"""
    own = db is None
    if own:
        db = SessionLocal()
    try:
        started = time.perf_counter()
        now = app_now()
        td = target_date or expected_data_date(now)
        task = TaskRun(
            job_name="data_quality",
            run_key=f"{td.isoformat()}:{trigger}:{uuid.uuid4().hex[:8]}",
            status="running",
            trigger=trigger,
            started_at=utcnow(),
        )
        db.add(task)
        db.flush()
        try:
            result = run_quality_check_flow(db, trigger=trigger, target_date=td, now=now)
            task.status = "success"
            task.detail = {
                "date": result["date"],
                "passed": result["passed"],
                "issues": [i["title"] for i in result["issues"]],
                "alerted": [a["key"] for a in result["alerts"] if a["notified"]],
                "suppressed": [a["key"] for a in result["alerts"] if not a["notified"]],
                "resolved": result["resolved"],
                "stats": result["stats"],
            }
            return result
        except Exception as exc:
            task.status = "failed"
            task.detail = {"error": (str(exc) or exc.__class__.__name__)[:300]}
            logger.exception("data_quality 执行失败: %s", exc)
            raise
        finally:
            task.finished_at = utcnow()
            task.duration_ms = int((time.perf_counter() - started) * 1000)
            try:
                db.commit()
            except Exception:  # pragma: no cover
                db.rollback()
                logger.exception("提交 TaskRun 失败")
    finally:
        if own:
            db.close()


def run_fetch(target_date: date | None = None, db: Session | None = None) -> dict:
    """仅执行“拉取上游 + 清洗”，用于恢复演练或单独补数。"""
    own = db is None
    if own:
        db = SessionLocal()
    try:
        settings = get_settings()
        target_date = target_date or app_today()
        fault = get_demo_fault(db)
        started = time.perf_counter()
        fetch_upstream(target_date, fault=fault)
        df = process_raw(target_date)
        rows = int(len(df))
        if fault == "none":
            # 数据恢复后，若数据缺失告警处于打开状态则先不自动恢复（由巡检确认后恢复）
            pass
        logger.info("fetch 完成 date=%s fault=%s rows=%s cost=%sms", target_date, fault, rows, int((time.perf_counter() - started) * 1000))
        return {"date": target_date.isoformat(), "rows": rows, "fault": fault, "settings_ok": bool(settings)}
    finally:
        if own:
            db.close()
