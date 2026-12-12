from pydantic import BaseModel, ConfigDict, Field
from datetime import datetime


class UserCreate(BaseModel):
    user_name: str = Field(min_length=1, max_length=50)
    email: str = Field(min_length=3, max_length=150)
    tenant_id: int
    role_id: int


class UserUpdate(BaseModel):
    user_name: str = Field(min_length=1, max_length=50)
    email: str = Field(min_length=3, max_length=150)
    role_id: int


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: int
    user_name: str
    email: str
    tenant_id: int
    role_id: int
    is_active: bool
    status: str
    disabled_reason: str | None
    created_at: datetime


class UserCreateResponse(UserResponse):
    temporary_password: str


class PasswordChangeRequest(BaseModel):
    new_password: str = Field(min_length=8, max_length=128)


class PasswordResetRequest(BaseModel):
    email: str = Field(
        min_length=3,
        max_length=150,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    )


class PasswordResetConfirm(BaseModel):
    email: str = Field(
        min_length=3,
        max_length=150,
        pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
    )
    code: str = Field(pattern=r"^\d{6}$")
    new_password: str = Field(min_length=8, max_length=128)
