from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field


class UserCreate(BaseModel):
    identifier: str = Field(..., min_length=1, max_length=128, description="Username (@user), phone (+7...), or numeric ID")
    display_name: Optional[str] = Field(None, max_length=128)


class UserToggle(BaseModel):
    is_active: bool


class UserOut(BaseModel):
    id: int
    identifier: str
    telegram_id: Optional[int] = None
    username: Optional[str] = None
    display_name: Optional[str] = None
    is_active: bool
    current_status: str
    last_seen_at: Optional[str] = None
    last_checked_at: Optional[str] = None
    error_message: Optional[str] = None
    created_at: str
    today_online_seconds: int = 0


class StatusLogOut(BaseModel):
    id: int
    user_id: int
    user_label: str
    username: Optional[str] = None
    status: str
    event_time: str
    recorded_at: str
    source: str
    note: Optional[str] = None


class OnlineSessionOut(BaseModel):
    id: int
    user_id: int
    user_label: str
    username: Optional[str] = None
    started_at: str
    ended_at: Optional[str] = None
    duration_seconds: int
    is_active: bool


class TelegramConfigIn(BaseModel):
    api_id: int = Field(..., gt=0)
    api_hash: str = Field(..., min_length=10, max_length=64)
    phone: str = Field(..., min_length=5, max_length=32)
    poll_interval_sec: int = Field(20, ge=5, le=300)


class TelegramCodeIn(BaseModel):
    code: str = Field(..., min_length=3, max_length=16)


class TelegramPasswordIn(BaseModel):
    password: str = Field(..., min_length=1, max_length=256)


class PollIntervalIn(BaseModel):
    poll_interval_sec: int = Field(..., ge=5, le=300)


class TelegramAuthStatusOut(BaseModel):
    state: Literal[
        "not_configured",
        "connecting",
        "awaiting_code",
        "awaiting_password",
        "connected",
        "error",
        "stopped",
    ]
    configured: bool
    account_name: Optional[str] = None
    account_username: Optional[str] = None
    phone: Optional[str] = None
    api_id: Optional[int] = None
    poll_interval_sec: int = 20
    last_error: Optional[str] = None
