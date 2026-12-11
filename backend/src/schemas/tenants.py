from pydantic import BaseModel
from datetime import datetime

class TenantCreate(BaseModel):
    email_domain:str
    tenant_name:str


class TenantResponse(BaseModel):
    tenant_id:int
    email_domain:str
    tenant_name:str
    is_active:bool
    created_at:datetime

    class Config:
        form_attributes=True