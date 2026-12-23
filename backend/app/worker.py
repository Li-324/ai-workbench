"""定时任务 worker 入口：python -m app.worker"""
from __future__ import annotations

import logging
import time

from .config import get_settings
from .db import SessionLocal, init_db
from .jobs.runner import write_heartbeat
from .jobs.scheduler import build_scheduler, describe_jobs


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("apscheduler.executors.default").setLevel(logging.WARNING)


def wait_for_db(attempts: int = 30, delay: float = 2.0) -> None:
    last_exc: Exception | None = None
    for i in range(attempts):
        try:
            init_db()
            return
        except Exception as exc:  # pragma: no cover - 容器启动竞态
            last_exc = exc
            logging.getLogger("app.worker").warning("数据库尚未就绪（%s/%s）：%s", i + 1, attempts, exc)
            time.sleep(delay)
    raise RuntimeError(f"数据库连接失败：{last_exc}")


def main() -> None:  # pragma: no cover - 运行时入口
    _configure_logging()
    logger = logging.getLogger("app.worker")
    settings = get_settings()
    wait_for_db()
    db = SessionLocal()
    try:
        write_heartbeat(db)
        db.commit()
    finally:
        db.close()

    scheduler = build_scheduler()
    logger.info("Insight Workbench worker 启动，时区=%s，已注册任务：", settings.timezone)
    for job in describe_jobs(scheduler):
        logger.info("  - %s (%s) 下次运行：%s", job["id"], job["name"], job["next_run_time"])
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("worker 退出")


if __name__ == "__main__":  # pragma: no cover
    main()
