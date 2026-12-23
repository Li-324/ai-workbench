"""密码哈希、JWT 签发/校验、RBAC 依赖。"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import ROLE_RANK, RefreshToken, User, utcnow

_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)

_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (Argon2Error, ValueError):
        return False


def _encode(user: User, token_type: str, expires_delta: timedelta) -> tuple[str, str, datetime]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    expires_at = now + expires_delta
    jti = uuid.uuid4().hex
    payload = {
        "sub": str(user.id),
        "username": user.username,
        "role": user.role,
        "type": token_type,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.secret_key, algorithm=settings.jwt_algorithm)
    return token, jti, expires_at


def create_access_token(user: User) -> tuple[str, datetime]:
    settings = get_settings()
    token, _jti, exp = _encode(user, "access", timedelta(minutes=settings.access_token_expire_minutes))
    return token, exp


def issue_token_pair(db: Session, user: User) -> tuple[str, str, int]:
    """签发 access + refresh，并把 refresh 的 jti 落库（支持吊销/轮换）。"""
    settings = get_settings()
    access, _ = create_access_token(user)
    refresh, jti, exp = _encode(user, "refresh", timedelta(days=settings.refresh_token_expire_days))
    db.add(RefreshToken(jti=jti, user_id=user.id, expires_at=exp))
    return access, refresh, settings.access_token_expire_minutes * 60


def decode_token(token: str, expected_type: str) -> dict:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.secret_key, algorithms=[settings.jwt_algorithm])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登录已过期，请重新登录")
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "无效的身份凭证")
    if payload.get("type") != expected_type:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "无效的身份凭证类型")
    return payload


def _unauthorized(detail: str = "未登录或登录已失效") -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"}
    )


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or not credentials.credentials:
        raise _unauthorized()
    payload = decode_token(credentials.credentials, "access")
    try:
        user_id = int(payload["sub"])
    except (KeyError, ValueError, TypeError):
        raise _unauthorized()
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauthorized("账号不存在或已被停用")
    return user


def require_min_role(min_role: str):
    """RBAC 依赖工厂：admin > analyst > viewer。"""

    def dependency(user: User = Depends(get_current_user)) -> User:
        if ROLE_RANK.get(user.role, 0) < ROLE_RANK[min_role]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"权限不足：需要 {min_role} 及以上角色")
        return user

    return dependency


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.headers.get("x-real-ip"):
        return request.headers["x-real-ip"].strip()
    return request.client.host if request.client else "unknown"
