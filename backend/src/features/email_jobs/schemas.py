from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class EmailJobResponse(BaseModel):
    job_id: str
    status: Literal["queued", "sending", "retrying", "failed", "sent"]
    attempt_count: int
    created_at: datetime
    updated_at: datetime
    sent_at: datetime | None
    last_error: str | None
