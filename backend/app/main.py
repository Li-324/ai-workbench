"""FastAPI 应用入口。

- /health  : 存活探针（给 Uptime Kuma / 负载均衡高频探测，不依赖外部组件）
- /ready   : 就绪探针（DB、数据目录、worker 心跳）
- /api/*   : 业务接口
"""
from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from .config import get_settings
from .db import SessionLocal, engine, init_db
from .models import utcnow
from .routers import admin, auth, chat, knowledge, monitor, reports
from .settings_store import heartbeat_age_seconds
from .utils import iso_utc

logger = logging.getLogger("app.main")


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)


def ensure_dirs() -> None:
    settings = get_settings()
    for sub in ("raw", "processed", "reports", "uploads"):
        settings.subdir(sub)


def wait_for_db(attempts: int = 30, delay: float = 1.0, create_tables: bool = True) -> None:
    last: Exception | None = None
    for i in range(attempts):
        try:
            if create_tables:
                init_db()
            else:
                with engine.connect() as conn:
                    conn.execute(text("SELECT 1"))
            return
        except Exception as exc:  # pragma: no cover - 启动竞态
            last = exc
            logger.warning("等待数据库就绪（%s/%s）：%s", i + 1, attempts, exc)
            time.sleep(delay)
    raise RuntimeError(f"数据库不可用：{last}")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging()
    settings = get_settings()
    ensure_dirs()
    wait_for_db()
    if settings.is_production and settings.secret_key.startswith("dev-only"):
        logger.warning("生产环境仍在使用默认 SECRET_KEY，请立即更换！")
    if not settings.llm_api_key:
        logger.warning("未配置 LLM_API_KEY：聊天与 LLM 报表不可用，报表将回退为确定性模板")
    logger.info(
        "%s API 启动 version=%s env=%s db=%s",
        settings.app_name,
        settings.app_version,
        settings.app_env,
        engine.dialect.name,
    )
    yield
    logger.info("API 已停止")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=f"{settings.app_name} API",
        version=settings.app_version,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    for module in (auth, chat, knowledge, reports, monitor, admin):
        app.include_router(module.router)

    # ------------------------------------------------------------------ ops
    @app.get("/health", tags=["ops"])
    def health():
        """存活探针：只反映进程存活，不做任何外部依赖检查。"""
        return {
            "status": "ok",
            "service": "insight-workbench-api",
            "version": settings.app_version,
            "env": settings.app_env,
            "time": iso_utc(utcnow()),
        }

    @app.get("/ready", tags=["ops"])
    def ready(response: Response):
        """就绪探针：数据库 / 数据目录可写 / worker 心跳。"""
        checks: dict = {}
        db_ok = False
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            db_ok = True
            checks["database"] = {"ok": True, "detail": engine.dialect.name}
        except Exception as exc:
            checks["database"] = {"ok": False, "detail": str(exc)[:160]}

        data_ok = False
        try:
            probe = settings.data_path / ".ready_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            data_ok = True
            checks["data_dir"] = {"ok": True, "detail": str(settings.data_path)}
        except Exception as exc:
            checks["data_dir"] = {"ok": False, "detail": str(exc)[:160]}

        hb_age = None
        if db_ok:
            db = SessionLocal()
            try:
                hb_age = heartbeat_age_seconds(db)
            finally:
                db.close()
        worker_fresh = hb_age is not None and hb_age <= settings.worker_heartbeat_timeout_seconds
        checks["worker"] = {
            "ok": worker_fresh,
            "age_seconds": round(hb_age, 1) if hb_age is not None else None,
            "required": settings.require_worker,
        }

        required_fail = (not db_ok) or (not data_ok) or (settings.require_worker and not worker_fresh)
        if required_fail:
            status_str = "not_ready"
            response.status_code = 503
        elif not worker_fresh:
            status_str = "degraded"
        else:
            status_str = "ready"
        return {
            "status": status_str,
            "checks": checks,
            "version": settings.app_version,
            "time": iso_utc(utcnow()),
        }

    @app.get("/", include_in_schema=False)
    def root():
        return {
            "name": settings.app_name,
            "version": settings.app_version,
            "docs": "/api/docs",
            "health": "/health",
            "ready": "/ready",
        }

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception("未处理异常 %s %s: %s", request.method, request.url.path, exc)
        return JSONResponse(status_code=500, content={"detail": "服务器内部错误，请稍后重试"})

    return app


app = create_app()
