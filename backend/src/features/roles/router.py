import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.permissions import check_role
from src.db import Role, User, get_db
from src.features.auth.security import get_curr_user
from .schemas import RoleCreate, RoleResponse, RoleUpdate

router = APIRouter(prefix="/roles", tags=["roles"])
logger = logging.getLogger(__name__)


@router.post("", response_model=RoleResponse, status_code=status.HTTP_201_CREATED)
def create_role(
    role_data: RoleCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    logger.info("Handling POST /roles")
    check_role(admin, db, "admin")
    if role_data.tenant_id != admin.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only create roles in your tenant",
        )

    role_name = role_data.role_name.strip()
    if not role_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Role name cannot be empty",
        )
    if role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The admin role is reserved",
        )

    existing_role = db.scalar(
        select(Role).where(
            Role.tenant_id == admin.tenant_id,
            Role.role_name == role_name,
        )
    )
    if existing_role is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Role already exists for this tenant",
        )

    role = Role(tenant_id=admin.tenant_id, role_name=role_name)
    db.add(role)
    db.commit()
    db.refresh(role)
    return role


@router.get("", response_model=list[RoleResponse])
def get_roles(
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    logger.info("Handling GET /roles")
    check_role(admin, db, "admin")
    return db.scalars(
        select(Role).where(Role.tenant_id == admin.tenant_id).order_by(Role.role_id)
    ).all()


@router.put("/{role_id}", response_model=RoleResponse)
def update_role(
    role_id: int,
    role_data: RoleUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
    role = db.scalar(
        select(Role).where(
            Role.role_id == role_id,
            Role.tenant_id == admin.tenant_id,
        )
    )
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not found",
        )
    if role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The admin role is reserved",
        )

    role_name = role_data.role_name.strip()
    if not role_name or role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Choose a non-admin role name",
        )
    duplicate = db.scalar(
        select(Role).where(
            Role.tenant_id == admin.tenant_id,
            Role.role_name == role_name,
            Role.role_id != role_id,
        )
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Role already exists for this tenant",
        )

    role.role_name = role_name
    db.commit()
    db.refresh(role)
    return role


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role(
    role_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
    role = db.scalar(
        select(Role).where(
            Role.role_id == role_id,
            Role.tenant_id == admin.tenant_id,
        )
    )
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not found",
        )
    if role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The admin role cannot be deleted",
        )
    if role.users:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete a role assigned to users",
        )

    db.delete(role)
    db.commit()
