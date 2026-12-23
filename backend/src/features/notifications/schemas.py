from datetime import datetime

from pydantic import BaseModel


class NotificationResponse(BaseModel):
    notification_id: int
    event_id: str
    link_id: int
    message: str
    created_at: datetime
    read_at: datetime | None
