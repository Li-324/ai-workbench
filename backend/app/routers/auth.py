"""认证：登录 / 刷新 / 登出 / 当前用户 / 修改密码。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..audit import audit
from ..db import get_db
from ..models import RefreshToken, User, as_utc, utcnow
from ..ratelimit import LOGIN_LIMIT, LOGIN_WINDOW_SECONDS, limiter
from ..schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LogoutRequest,
    RefreshRequest,
    TokenResponse,
    UserOut,
)
from ..security import (
    client_ip,
    decode_token,
    get_current_user,
    hash_password,
    issue_token_pair,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _token_response(db: Session, user: User) -> TokenResponse:
    access, refresh, expires_in = issue_token_pair(db, user)
    return TokenResponse(
        access_token=access,
        refresh_token=refresh,
        expires_in=expires_in,
        user=UserOut.model_validate(user),
    )


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, request: Request, db: Session = Depends(get_db)):
    ip = client_ip(request)
    key = f"login:{ip}:{payload.username.lower()}"
    allowed, retry_after = limiter.allow(key, LOGIN_LIMIT, LOGIN_WINDOW_SECONDS)
    if not allowed:
        raise HTTPException(
            429,
            f"登录尝试过于频繁，请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )
    user = db.query(User).filter(User.username == payload.username).one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        audit(db, "login_failed", username=payload.username, ip=ip, detail={"reason": "bad_credentials"})
        db.commit()
        raise HTTPException(401, "用户名或密码错误")
    if not user.is_active:
        audit(db, "login_failed", username=payload.username, ip=ip, detail={"reason": "disabled"})
        db.commit()
        raise HTTPException(403, "账号已被停用，请联系管理员")

    limiter.reset(key)
    user.last_login_at = utcnow()
    resp = _token_response(db, user)
    audit(db, "login", user=user, ip=ip)
    db.commit()
    return resp


@router.post("/refresh", response_model=TokenResponse)
def refresh(payload: RefreshRequest, request: Request, db: Session = Depends(get_db)):
    claims = decode_token(payload.refresh_token, "refresh")
    jti = claims.get("jti", "")
    row = db.get(RefreshToken, jti)
    now = utcnow()
    if row is None or row.revoked_at is not None or as_utc(row.expires_at) <= now:
        raise HTTPException(401, "刷新令牌已失效，请重新登录")
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        raise HTTPException(401, "账号不存在或已被停用")
    # 刷新令牌轮换：旧令牌立即作废
    row.revoked_at = now
    resp = _token_response(db, user)
    audit(db, "token_refresh", user=user, ip=client_ip(request))
    db.commit()
    return resp


@router.post("/logout")
def logout(payload: LogoutRequest, db: Session = Depends(get_db)):
    try:
        claims = decode_token(payload.refresh_token, "refresh")
        row = db.get(RefreshToken, claims.get("jti", ""))
        if row is not None and row.revoked_at is None:
            row.revoked_at = utcnow()
            db.commit()
    except HTTPException:
        pass  # 过期/非法令牌直接忽略，登出保持幂等
    return {"ok": True}


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(400, "原密码不正确")
    if payload.old_password == payload.new_password:
        raise HTTPException(400, "新密码不能与原密码相同")
    user.password_hash = hash_password(payload.new_password)
    # 修改密码后吊销该用户所有刷新令牌，强制重新登录
    db.query(RefreshToken).filter(RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None)).update(
        {"revoked_at": utcnow()}, synchronize_session=False
    )
    audit(db, "change_password", user=user, ip=client_ip(request))
    db.commit()
    return {"ok": True, "message": "密码已修改，请重新登录"}
