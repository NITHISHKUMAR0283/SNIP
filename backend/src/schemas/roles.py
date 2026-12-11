from pydantic import BaseModel, Field


class RoleCreate(BaseModel):
    tenant_id: int
    role_name: str = Field(min_length=1, max_length=50)


class RoleUpdate(BaseModel):
    role_name: str = Field(min_length=1, max_length=50)


class RoleResponse(BaseModel):
    role_id: int
    tenant_id: int
    role_name: str

    class Config:
        orm_mode = True
        from_attributes = True
