"""管理员接口：用户管理、审计日志、系统设置（演示故障注入）、通知通道测试。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import get_db
from ..models import AuditLog, RefreshToken, User, utcnow
from ..schemas import NotifyTestRequest, SettingUpdate, UserCreate, UserOut, UserUpdate
from ..security import client_ip, hash_password, require_min_role
from ..services import notifier
from ..services.data_pipeline import DataSourceError, app_today, fetch_upstream, process_raw
from ..settings_store import (
    SETTING_DEMO_FAULT,
    SETTING_LAST_QUALITY_CHECK,
    SETTING_WORKER_HEARTBEAT,
    get_demo_fault,
    get_setting,
    heartbeat_age_seconds,
    set_setting,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

admin_only = require_min_role("admin")


# ---------------------------------------------------------------- 用户管理
@router.get("/users", response_model=list[UserOut])
def list_users(_admin: User = Depends(admin_only), db: Session = Depends(get_db)):
    return db.query(User).order_by(User.id).all()


@router.post("/users", response_model=UserOut, status_code=201)
def create_user(
    payload: UserCreate,
    request: Request,
    admin: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    exists = db.query(User).filter(User.username == payload.username).first()
    if exists is not None:
        raise HTTPException(409, "用户名已存在")
    user = User(
        username=payload.username,
        display_name=payload.display_name or payload.username,
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=True,
    )
    db.add(user)
    db.flush()
    audit(db, "user_create", user=admin, resource=f"user:{user.id}", detail={"username": user.username, "role": user.role}, ip=client_ip(request))
    db.commit()
    db.refresh(user)
    return user


@router.patch("/users/{user_id}", response_model=UserOut)
def update_user(
    user_id: int,
    payload: UserUpdate,
    request: Request,
    admin: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "用户不存在")
    if target.id == admin.id:
        if payload.is_active is False:
            raise HTTPException(400, "不能停用当前登录的管理员账号")
        if payload.role is not None and payload.role != target.role:
            raise HTTPException(400, "不能修改当前登录管理员自己的角色")
    changes: dict = {}
    if payload.display_name is not None:
        target.display_name = payload.display_name
        changes["display_name"] = payload.display_name
    if payload.role is not None:
        target.role = payload.role
        changes["role"] = payload.role
    if payload.is_active is not None:
        target.is_active = payload.is_active
        changes["is_active"] = payload.is_active
    if payload.password is not None:
        target.password_hash = hash_password(payload.password)
        changes["password"] = "***"
    if payload.password is not None or payload.is_active is False:
        db.query(RefreshToken).filter(RefreshToken.user_id == target.id, RefreshToken.revoked_at.is_(None)).update(
            {"revoked_at": utcnow()}, synchronize_session=False
        )
    audit(db, "user_update", user=admin, resource=f"user:{target.id}", detail=changes, ip=client_ip(request))
    db.commit()
    db.refresh(target)
    return target


# ---------------------------------------------------------------- 审计日志
@router.get("/audit-logs")
def audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    action: str | None = Query(default=None),
    username: str | None = Query(default=None),
    _admin: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    q = db.query(AuditLog).order_by(AuditLog.id.desc())
    if action:
        q = q.filter(AuditLog.action == action)
    if username:
        q = q.filter(AuditLog.username == username)
    rows = q.limit(limit).all()
    return {
        "logs": [
            {
                "id": r.id,
                "user_id": r.user_id,
                "username": r.username,
                "action": r.action,
                "resource": r.resource,
                "detail": r.detail,
                "ip": r.ip,
                "created_at": r.created_at.isoformat() + ("" if r.created_at.tzinfo else "+00:00") if r.created_at else None,
            }
            for r in rows
        ]
    }


# ---------------------------------------------------------------- 系统设置
def _settings_payload(db: Session) -> dict:
    settings = get_settings()
    return {
        "demo_fault": get_demo_fault(db),
        "last_quality_check": get_setting(db, SETTING_LAST_QUALITY_CHECK),
        "worker_heartbeat": get_setting(db, SETTING_WORKER_HEARTBEAT),
        "worker_heartbeat_age_seconds": heartbeat_age_seconds(db),
        "channels": settings.channels,
        "channels_configured": {
            "feishu": bool(settings.feishu_webhook_url),
            "wecom": bool(settings.wecom_webhook_url),
            "console": True,
        },
        "feishu_webhook_masked": notifier.mask_url(settings.feishu_webhook_url),
        "feishu_sign_enabled": bool(settings.feishu_secret),
        "schedule": {
            "timezone": settings.timezone,
            "report_cron": f"{settings.report_cron_hour:02d}:{settings.report_cron_minute:02d}",
            "data_deadline": f"{settings.data_deadline_hour:02d}:{settings.data_deadline_minute:02d}",
            "quality_interval_minutes": settings.quality_interval_minutes,
            "alert_cooldown_minutes": settings.alert_cooldown_minutes,
        },
        "llm": {"base_url": settings.llm_base_url, "default_model": settings.llm_default_model, "models": settings.model_ids, "key_configured": bool(settings.llm_api_key)},
        "embedding": {"provider": settings.embedding_provider, "dim": settings.embedding_dim},
    }


@router.get("/settings")
def get_admin_settings(_admin: User = Depends(admin_only), db: Session = Depends(get_db)):
    return _settings_payload(db)


@router.put("/settings")
def update_admin_settings(
    payload: SettingUpdate,
    request: Request,
    admin: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    previous = get_demo_fault(db)
    set_setting(db, SETTING_DEMO_FAULT, payload.demo_fault)
    # 注入故障时立即作用于“今天”的上游数据，使巡检/报表能马上反映故障；
    # 恢复为 none 时不自动补数，由“拉取今日数据”按钮或定时任务重新取数（更贴近真实演练流程）。
    applied = None
    if payload.demo_fault != "none":
        today = app_today()
        try:
            fetch_upstream(today, fault=payload.demo_fault)
            process_raw(today)
            applied = "applied"
        except DataSourceError:
            applied = "missing_data_simulated"
    audit(
        db,
        "settings_update",
        user=admin,
        resource=SETTING_DEMO_FAULT,
        detail={"from": previous, "to": payload.demo_fault, "applied": applied},
        ip=client_ip(request),
    )
    db.commit()
    payload_out = _settings_payload(db)
    payload_out["fault_applied"] = applied
    return payload_out


# ---------------------------------------------------------------- 通知测试
@router.post("/notify/test")
def notify_test(
    payload: NotifyTestRequest,
    request: Request,
    admin: User = Depends(admin_only),
    db: Session = Depends(get_db),
):
    result = notifier.send_test(payload.channel)
    audit(db, "notify_test", user=admin, resource=payload.channel, detail={"status": result["status"], "results": result["results"]}, ip=client_ip(request))
    db.commit()
    return result
