from typing import Literal, get_args

from pydantic import BaseModel, ConfigDict, Field


WorkspaceRole = Literal["coordinator", "member", "viewer"]
WORKSPACE_ROLES = get_args(WorkspaceRole)


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    member_ids: list[int] = Field(default_factory=list)
    viewer_ids: list[int] = Field(default_factory=list)


class WorkspaceUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)


class WorkspaceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    workspace_id: int
    tenant_id: int
    name: str
    description: str
    role: WorkspaceRole
    member_count: int


class WorkspaceMemberCreate(BaseModel):
    user_id: int
    role: WorkspaceRole


class WorkspaceMemberUpdate(BaseModel):
    role: WorkspaceRole


class WorkspaceMemberResponse(BaseModel):
    user_id: int
    user_name: str
    email: str
    company_role: str
    workspace_role: WorkspaceRole
    status: str


class WorkspaceContextResponse(BaseModel):
    user_id: int
    user_name: str
    email: str
    tenant_id: int
    company_role: str
    workspaces: list[WorkspaceResponse]
