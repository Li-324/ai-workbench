"""调度器注册与描述（覆盖 worker 启动日志阶段的历史 bug）。"""
from __future__ import annotations

from app.jobs.scheduler import build_scheduler, describe_jobs


def test_build_scheduler_registers_expected_jobs():
    scheduler = build_scheduler()
    jobs = {j["id"]: j for j in describe_jobs(scheduler)}
    assert {"heartbeat", "data_quality", "daily_report"} <= set(jobs)
    assert all(job["next_run_time"] for job in jobs.values())


def test_heartbeat_job_writes_setting(client):
    from app.db import SessionLocal
    from app.jobs.scheduler import _job_heartbeat
    from app.settings_store import SETTING_WORKER_HEARTBEAT, get_setting

    _job_heartbeat()
    db = SessionLocal()
    try:
        hb = get_setting(db, SETTING_WORKER_HEARTBEAT)
        assert isinstance(hb, dict) and hb.get("at") and hb.get("pid")
    finally:
        db.close()
    r = client.get("/ready")
    assert r.status_code == 200
    assert r.json()["checks"]["worker"]["ok"] is True
