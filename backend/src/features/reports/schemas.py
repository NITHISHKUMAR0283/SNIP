from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class ReportCreate(BaseModel):
    workspace_id: int = Field(gt=0)
    days: Literal[7, 30, 90] = 30
    expiry_value: int = Field(default=7, ge=1)
    expiry_unit: Literal["seconds", "days"] = "days"
    simulate_worker_failure: bool = False

    @model_validator(mode="after")
    def validate_expiry(self) -> "ReportCreate":
        expiry_seconds = self.expiry_value * (86400 if self.expiry_unit == "days" else 1)
        if expiry_seconds > 604800:
            raise ValueError("Report download links can expire after at most 7 days")
        return self


class ReportResponse(BaseModel):
    report_id: str
    status: Literal["queued", "running", "ready", "failed"]
    created_at: datetime
    expires_at: datetime


class ReportDownloadResponse(BaseModel):
    download_url: str
    expires_at: datetime
