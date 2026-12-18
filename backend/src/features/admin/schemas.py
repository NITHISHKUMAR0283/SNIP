from pydantic import BaseModel, ConfigDict, Field


class AdminCreate(BaseModel):
    tenant_name: str = Field(min_length=1, max_length=100)
    email_domain: str = Field(min_length=1, max_length=100)
    user_name: str = Field(min_length=1, max_length=50)
    email: str = Field(min_length=3, max_length=150)
    password: str = Field(min_length=8)


class AdminResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: int
    user_name: str
    email: str
    tenant_id: int
    role_id: int
