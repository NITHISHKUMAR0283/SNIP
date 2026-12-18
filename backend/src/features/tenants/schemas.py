from pydantic import BaseModel, ConfigDict
from datetime import datetime


class TenantCreate(BaseModel):
    email_domain: str
    tenant_name: str


class TenantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: int
    email_domain: str
    tenant_name: str
    is_active: bool
    created_at: datetime
