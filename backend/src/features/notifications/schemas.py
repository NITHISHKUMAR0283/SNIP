from datetime import datetime

from pydantic import BaseModel, ConfigDict


class NotificationPreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    link_share_email_enabled: bool


class NotificationPreferencesResponse(BaseModel):
    link_share_email_enabled: bool


class NotificationResponse(BaseModel):
    notification_id: int
    event_id: str
    link_id: int
    message: str
    created_at: datetime
    read_at: datetime | None
