from pydantic import BaseModel
from datetime import datetime


class UserCreate(BaseModel):
    user_name:str 
    email:str 
    tenant_id:int
    role_id:int


class UserResponse(BaseModel):
    user_name:str 
    email:str     
    tenant_id:int
    role_id:int
    is_active:bool 
    disabled_reason:str 
    created_at:datetime
