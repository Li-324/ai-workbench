"""Pydantic 请求/响应模型。"""
from __future__ import annotations

import re
from datetime import date as DateType
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


def validate_password(v: str) -> str:
    if len(v) < 8:
        raise ValueError("密码至少 8 位")
    if not re.search(r"[A-Za-z]", v) or not re.search(r"\d", v):
        raise ValueError("密码需同时包含字母和数字")
    return v


# ---------- Auth ----------
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=10)


class LogoutRequest(BaseModel):
    refresh_token: str = Field(min_length=10)


class ChangePasswordRequest(BaseModel):
    old_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    _v = field_validator("new_password")(validate_password)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime | None = None
    last_login_at: datetime | None = None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_.-]+$")
    display_name: str = Field(default="", max_length=64)
    password: str = Field(min_length=8, max_length=128)
    role: Literal["viewer", "analyst", "admin"] = "viewer"

    _v = field_validator("password")(validate_password)


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=64)
    password: str | None = Field(default=None, min_length=8, max_length=128)
    role: Literal["viewer", "analyst", "admin"] | None = None
    is_active: bool | None = None

    @field_validator("password")
    @classmethod
    def _check_pw(cls, v):
        return validate_password(v) if v is not None else v


# ---------- Chat ----------
class ConversationCreate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=64)
    rag_enabled: bool | None = None


class ConversationUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=64)
    rag_enabled: bool | None = None


class ChatRequest(BaseModel):
    content: str = Field(min_length=1, max_length=8000)
    model: str | None = Field(default=None, max_length=64)
    rag_enabled: bool | None = None


# ---------- Knowledge ----------
class DocSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=20)


# ---------- Reports ----------
class ReportGenerateRequest(BaseModel):
    date: DateType | None = None
    model: str | None = Field(default=None, max_length=64)
    push: bool = False


# ---------- Admin / Monitor ----------
class SettingUpdate(BaseModel):
    demo_fault: Literal["none", "missing_data", "row_drop", "bad_values"]


class NotifyTestRequest(BaseModel):
    channel: Literal["all", "feishu", "wecom", "console"] = "all"
