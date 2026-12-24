from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ReportCreate(BaseModel):
    workspace_id: int = Field(gt=0)
    days: Literal[7, 30, 90] = 30
    simulate_worker_failure: bool = False


class ReportResponse(BaseModel):
    report_id: str
    status: Literal["queued", "running", "ready", "failed"]
    created_at: datetime
    expires_at: datetime
