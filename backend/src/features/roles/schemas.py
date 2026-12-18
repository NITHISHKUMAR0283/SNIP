from pydantic import BaseModel, ConfigDict, Field


class RoleCreate(BaseModel):
    tenant_id: int
    role_name: str = Field(min_length=1, max_length=50)


class RoleUpdate(BaseModel):
    role_name: str = Field(min_length=1, max_length=50)


class RoleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    role_id: int
    tenant_id: int
    role_name: str
