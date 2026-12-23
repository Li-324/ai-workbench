"""APScheduler 调度器（独立 worker 进程运行，避免与多 worker API 进程重复触发）。"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from ..config import get_settings
from ..db import SessionLocal
from .runner import run_daily_report, run_quality_check, write_heartbeat

logger = logging.getLogger("app.scheduler")


def _job_daily_report() -> None:
    db = SessionLocal()
    try:
        res = run_daily_report(db, trigger="schedule", push=True)
        logger.info("daily_report 完成: %s", res)
    except Exception as exc:
        logger.error("daily_report 定时任务失败: %s", exc)
    finally:
        db.close()


def _job_quality_check() -> None:
    db = SessionLocal()
    try:
        res = run_quality_check(db, trigger="schedule")
        logger.info(
            "quality_check 完成: date=%s passed=%s issues=%d alerted=%d resolved=%d",
            res["date"],
            res["passed"],
            len(res["issues"]),
            sum(1 for a in res["alerts"] if a["notified"]),
            len(res["resolved"]),
        )
    except Exception as exc:
        logger.error("quality_check 定时任务失败: %s", exc)
    finally:
        db.close()


def _job_heartbeat() -> None:
    db = SessionLocal()
    try:
        write_heartbeat(db)
        db.commit()
    except Exception as exc:  # pragma: no cover
        db.rollback()
        logger.warning("heartbeat 写入失败: %s", exc)
    finally:
        db.close()


def build_scheduler() -> BlockingScheduler:
    settings = get_settings()
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz)
    scheduler = BlockingScheduler(
        timezone=tz,
        job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 3600},
    )
    scheduler.add_job(
        _job_heartbeat,
        IntervalTrigger(seconds=20, timezone=tz),
        id="heartbeat",
        name="worker 心跳",
        next_run_time=now + timedelta(seconds=1),
    )
    scheduler.add_job(
        _job_quality_check,
        IntervalTrigger(minutes=settings.quality_interval_minutes, timezone=tz),
        id="data_quality",
        name="数据质量巡检",
        next_run_time=now + timedelta(seconds=8),
    )
    scheduler.add_job(
        _job_daily_report,
        CronTrigger(hour=settings.report_cron_hour, minute=settings.report_cron_minute, timezone=tz),
        id="daily_report",
        name="每日经营简报",
    )
    return scheduler


def describe_jobs(scheduler: BlockingScheduler) -> list[dict]:
    """启动前也能打印各任务的下次运行时间。

    注意：APScheduler 3.11 中未启动的调度器里的 Job 还没有 next_run_time 属性，
    需要从 trigger 推算（否则 worker 启动日志阶段就会 AttributeError）。
    """
    now = datetime.now(scheduler.timezone)
    out = []
    for job in scheduler.get_jobs():
        next_run = getattr(job, "next_run_time", None)
        if next_run is None:
            try:
                next_run = job.trigger.get_next_fire_time(None, now)
            except Exception:  # pragma: no cover - 极端触发器异常
                next_run = None
        out.append({"id": job.id, "name": job.name, "next_run_time": next_run.isoformat() if next_run else None})
    return out
