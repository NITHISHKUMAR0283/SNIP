import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.db import (
    User,
    UserStatus,
    Workspace,
    WorkspaceMembership,
    get_db,
)
from src.core.permissions import check_role
from src.features.auth.security import get_curr_user
from .schemas import (
    WorkspaceCreate,
    WorkspaceMemberCreate,
    WorkspaceMemberResponse,
    WorkspaceMemberUpdate,
    WorkspaceRole,
    WorkspaceResponse,
    WorkspaceUpdate,
    WORKSPACE_ROLES,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])
logger = logging.getLogger(__name__)


@router.get("/roles", response_model=list[WorkspaceRole])
def list_workspace_roles(
    _current_user: User = Depends(get_curr_user),
) -> list[WorkspaceRole]:
    logger.info("Handling GET /workspaces/roles")
    return list(WORKSPACE_ROLES)


def _get_workspace(db: Session, workspace_id: int, tenant_id: int) -> Workspace:
    workspace = db.scalar(
        select(Workspace).where(
            Workspace.workspace_id == workspace_id,
            Workspace.tenant_id == tenant_id,
        )
    )
    if workspace is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    return workspace


def _get_membership(
    db: Session,
    workspace_id: int,
    user_id: int,
) -> WorkspaceMembership:
    membership = db.scalar(
        select(WorkspaceMembership).where(
            WorkspaceMembership.workspace_id == workspace_id,
            WorkspaceMembership.user_id == user_id,
        )
    )
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Workspace membership required",
        )
    return membership


def _workspace_response(
    db: Session,
    workspace: Workspace,
    role: str,
) -> dict:
    member_count = db.scalar(
        select(func.count(WorkspaceMembership.membership_id)).where(
            WorkspaceMembership.workspace_id == workspace.workspace_id
        )
    )
    return {
        "workspace_id": workspace.workspace_id,
        "tenant_id": workspace.tenant_id,
        "name": workspace.name,
        "description": workspace.description,
        "role": role,
        "member_count": member_count or 0,
    }


def _member_response(user: User, membership: WorkspaceMembership) -> dict:
    return {
        "user_id": user.user_id,
        "user_name": user.user_name,
        "email": user.email,
        "company_role": user.role.role_name,
        "workspace_role": membership.role,
        "status": user.status,
    }


@router.get("/context")
def get_workspace_context(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/context")
    memberships = db.execute(
        select(Workspace, WorkspaceMembership.role)
        .join(
            WorkspaceMembership,
            WorkspaceMembership.workspace_id == Workspace.workspace_id,
        )
        .where(WorkspaceMembership.user_id == current_user.user_id)
        .order_by(Workspace.workspace_id)
    ).all()
    return {
        "user_id": current_user.user_id,
        "user_name": current_user.user_name,
        "email": current_user.email,
        "tenant_id": current_user.tenant_id,
        "company_role": current_user.role.role_name,
        "workspaces": [
            _workspace_response(db, workspace, role)
            for workspace, role in memberships
        ],
    }


@router.get("", response_model=list[WorkspaceResponse])
def list_workspaces(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces")
    memberships = db.execute(
        select(Workspace, WorkspaceMembership.role)
        .join(
            WorkspaceMembership,
            WorkspaceMembership.workspace_id == Workspace.workspace_id,
        )
        .where(WorkspaceMembership.user_id == current_user.user_id)
        .order_by(Workspace.workspace_id)
    ).all()
    return [
        _workspace_response(db, workspace, role)
        for workspace, role in memberships
    ]


@router.get("/selectable-users")
def list_selectable_users(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/selectable-users")
    users = db.execute(
        select(User.user_id, User.user_name, User.email)
        .where(
            User.tenant_id == current_user.tenant_id,
            User.user_id != current_user.user_id,
            User.is_active.is_(True),
            User.status == UserStatus.ACTIVE.value,
        )
        .order_by(User.user_name)
    ).all()
    return [
        {"user_id": user_id, "user_name": user_name, "email": email}
        for user_id, user_name, email in users
    ]


@router.post("", response_model=WorkspaceResponse, status_code=status.HTTP_201_CREATED)
def create_workspace(
    data: WorkspaceCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling POST /workspaces")
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Workspace name cannot be empty")
    duplicate = db.scalar(
        select(Workspace).where(
            Workspace.tenant_id == current_user.tenant_id,
            func.lower(Workspace.name) == name.casefold(),
        )
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="Workspace name already exists")

    member_ids = set(data.member_ids)
    viewer_ids = set(data.viewer_ids)
    if current_user.user_id in viewer_ids:
        raise HTTPException(
            status_code=400,
            detail="The workspace creator is automatically assigned Coordinator",
        )
    if not viewer_ids.issubset(member_ids):
        raise HTTPException(
            status_code=400,
            detail="Viewers must also be selected as workspace members",
        )
    member_ids.add(current_user.user_id)
    active_users = db.scalars(
        select(User).where(
            User.tenant_id == current_user.tenant_id,
            User.user_id.in_(member_ids),
            User.is_active.is_(True),
            User.status == UserStatus.ACTIVE.value,
        )
    ).all()
    if {user.user_id for user in active_users} != member_ids:
        raise HTTPException(
            status_code=400,
            detail="Selected members must be active accounts in your company",
        )

    workspace = Workspace(
        tenant_id=current_user.tenant_id,
        name=name,
        description=data.description.strip(),
        created_by_user_id=current_user.user_id,
    )
    db.add(workspace)
    db.flush()
    for user in active_users:
        db.add(
            WorkspaceMembership(
                workspace_id=workspace.workspace_id,
                user_id=user.user_id,
                role=(
                    "coordinator"
                    if user.user_id == current_user.user_id
                    else "viewer" if user.user_id in viewer_ids else "member"
                ),
                added_by_user_id=current_user.user_id,
            )
        )
    db.commit()
    db.refresh(workspace)
    return _workspace_response(db, workspace, "coordinator")


@router.patch("/{workspace_id}", response_model=WorkspaceResponse)
def update_workspace(
    workspace_id: int,
    data: WorkspaceUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/{workspace_id}/available-users")
    check_role(
        current_user,
        db,
        "coordinator",
        scope="workspace",
        workspace_id=workspace_id,
    )
    workspace = _get_workspace(db, workspace_id, current_user.tenant_id)
    name = data.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Workspace name cannot be empty")
    duplicate = db.scalar(
        select(Workspace).where(
            Workspace.tenant_id == current_user.tenant_id,
            func.lower(Workspace.name) == name.casefold(),
            Workspace.workspace_id != workspace_id,
        )
    )
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="Workspace name already exists")
    workspace.name = name
    workspace.description = data.description.strip()
    db.commit()
    db.refresh(workspace)
    membership = _get_membership(db, workspace_id, current_user.user_id)
    return _workspace_response(db, workspace, membership.role)


@router.get("/{workspace_id}/available-users")
def list_available_workspace_users(
    workspace_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/{workspace_id}/members")
    check_role(
        current_user,
        db,
        "coordinator",
        scope="workspace",
        workspace_id=workspace_id,
    )
    workspace = _get_workspace(db, workspace_id, current_user.tenant_id)
    existing_ids = select(WorkspaceMembership.user_id).where(
        WorkspaceMembership.workspace_id == workspace_id
    )
    users = db.execute(
        select(User.user_id, User.user_name, User.email)
        .where(
            User.tenant_id == workspace.tenant_id,
            User.is_active.is_(True),
            User.status == UserStatus.ACTIVE.value,
            User.user_id.not_in(existing_ids),
        )
        .order_by(User.user_name)
    ).all()
    return [
        {"user_id": user_id, "user_name": user_name, "email": email}
        for user_id, user_name, email in users
    ]


@router.get("/{workspace_id}/members", response_model=list[WorkspaceMemberResponse])
def list_workspace_members(
    workspace_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/{workspace_id}/members")
    check_role(
        current_user,
        db,
        "coordinator",
        "member",
        "viewer",
        scope="workspace",
        workspace_id=workspace_id,
    )
    rows = db.execute(
        select(User, WorkspaceMembership)
        .join(
            WorkspaceMembership,
            WorkspaceMembership.user_id == User.user_id,
        )
        .where(WorkspaceMembership.workspace_id == workspace_id)
        .order_by(WorkspaceMembership.created_at, User.user_name)
    ).all()
    return [_member_response(user, membership) for user, membership in rows]


@router.post(
    "/{workspace_id}/members",
    response_model=WorkspaceMemberResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_workspace_member(
    workspace_id: int,
    data: WorkspaceMemberCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling POST /workspaces/{workspace_id}/members")
    check_role(
        current_user,
        db,
        "coordinator",
        scope="workspace",
        workspace_id=workspace_id,
    )
    workspace = _get_workspace(db, workspace_id, current_user.tenant_id)
    user = db.scalar(
        select(User).where(
            User.user_id == data.user_id,
            User.tenant_id == workspace.tenant_id,
            User.is_active.is_(True),
            User.status == UserStatus.ACTIVE.value,
        )
    )
    if user is None:
        raise HTTPException(
            status_code=400,
            detail="Only active company accounts can be added to a workspace",
        )
    existing = db.scalar(
        select(WorkspaceMembership).where(
            WorkspaceMembership.workspace_id == workspace_id,
            WorkspaceMembership.user_id == user.user_id,
        )
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail="User is already in this workspace")
    membership = WorkspaceMembership(
        workspace_id=workspace_id,
        user_id=user.user_id,
        role=data.role,
        added_by_user_id=current_user.user_id,
    )
    db.add(membership)
    db.commit()
    db.refresh(membership)
    return _member_response(user, membership)


@router.patch("/{workspace_id}/members/{user_id}", response_model=WorkspaceMemberResponse)
def update_workspace_member(
    workspace_id: int,
    user_id: int,
    data: WorkspaceMemberUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    check_role(
        current_user,
        db,
        "coordinator",
        scope="workspace",
        workspace_id=workspace_id,
    )
    if user_id == current_user.user_id and data.role != "coordinator":
        raise HTTPException(
            status_code=403,
            detail="A coordinator cannot change their own workspace role",
        )
    membership = _get_membership(db, workspace_id, user_id)
    if membership.role == "coordinator" and data.role != "coordinator":
        coordinators = db.scalar(
            select(func.count(WorkspaceMembership.membership_id)).where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.role == "coordinator",
            )
        )
        if coordinators == 1:
            raise HTTPException(
                status_code=409,
                detail="A workspace must keep at least one coordinator",
            )
    user = db.get(User, user_id)
    membership.role = data.role
    db.commit()
    db.refresh(membership)
    return _member_response(user, membership)


@router.delete("/{workspace_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_workspace_member(
    workspace_id: int,
    user_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    check_role(
        current_user,
        db,
        "coordinator",
        scope="workspace",
        workspace_id=workspace_id,
    )
    if user_id == current_user.user_id:
        raise HTTPException(
            status_code=403,
            detail="A coordinator cannot remove themselves from the workspace",
        )
    membership = _get_membership(db, workspace_id, user_id)
    if membership.role == "coordinator":
        coordinators = db.scalar(
            select(func.count(WorkspaceMembership.membership_id)).where(
                WorkspaceMembership.workspace_id == workspace_id,
                WorkspaceMembership.role == "coordinator",
            )
        )
        if coordinators == 1:
            raise HTTPException(
                status_code=409,
                detail="A workspace must keep at least one coordinator",
            )
    db.delete(membership)
    db.commit()
