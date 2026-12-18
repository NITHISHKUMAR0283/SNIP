from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db import User, Workspace, WorkspaceMembership


def check_role(
    user: User,
    db: Session,
    *allowed_roles: str,
    scope: str = "tenant",
    workspace_id: int | None = None,
) -> None:
    roles = {role.strip().casefold() for role in allowed_roles}
    if not roles or "" in roles:
        raise ValueError("At least one non-empty role must be specified")
    if scope not in {"tenant", "workspace"}:
        raise ValueError(f"Unsupported role scope: {scope}")

    if scope == "tenant":
        role = (
            user.role.role_name
            if user.role is not None and user.role.tenant_id == user.tenant_id
            else None
        )
    else:
        if workspace_id is None:
            raise ValueError("workspace_id is required for workspace role checks")
        workspace_exists = db.scalar(
            select(Workspace.workspace_id).where(
                Workspace.workspace_id == workspace_id,
                Workspace.tenant_id == user.tenant_id,
            )
        )
        if workspace_exists is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Workspace not found",
            )
        role = db.scalar(
            select(WorkspaceMembership.role).where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.user_id == user.user_id,
            )
        )
        if role is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Workspace membership required",
            )

    if role is None or role.casefold() not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Required role: " + ", ".join(sorted(roles)),
        )
