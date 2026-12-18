from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class LinkCreate(BaseModel):
    workspace_id: int
    title: str = Field(default="", max_length=100)
    destination_url: HttpUrl
    alias: str | None = Field(default=None, min_length=1, max_length=50)
    rate_limit_requests: int = Field(default=300, ge=1, le=1_000_000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=86_400)


class LinkUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=100)
    destination_url: HttpUrl | None = None
    alias: str | None = Field(default=None, min_length=1, max_length=50)
    rate_limit_requests: int | None = Field(
        default=None,
        ge=1,
        le=1_000_000,
    )
    rate_limit_window_seconds: int | None = Field(
        default=None,
        ge=1,
        le=86_400,
    )


class LinkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    link_id: int
    workspace_id: int
    created_by_user_id: int
    title: str
    destination_url: str
    alias: str
    rate_limit_requests: int
    rate_limit_window_seconds: int
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None
    click_count: int | None = None
    workspace_name: str | None = None
    shared_by_name: str | None = None
    shared_at: datetime | None = None
    share_expires_at: datetime | None = None


class LinkShareCreate(BaseModel):
    viewer_user_id: int
    expires_in_days: Literal[7, 30] | None = None


class LinkShareResponse(BaseModel):
    share_id: int
    viewer_user_id: int
    viewer_name: str
    viewer_email: str
    expires_at: datetime | None
    created_at: datetime


class LinkActivityResponse(BaseModel):
    activity_id: int
    actor_user_id: int | None
    action: str
    created_at: datetime
