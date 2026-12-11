from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.database import Role, Tenant, get_db
from ..schemas.roles import RoleCreate, RoleResponse, RoleUpdate

router = APIRouter(prefix="/roles", tags=["roles"])


def _get_role(db: Session, role_id: int) -> Role:
    role = db.scalar(select(Role).where(Role.role_id == role_id))
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not found",
        )
    return role


@router.post("", response_model=RoleResponse, status_code=status.HTTP_201_CREATED)
def create_role(role_data: RoleCreate, db: Session = Depends(get_db)):
    tenant = db.scalar(
        select(Tenant).where(Tenant.tenant_id == role_data.tenant_id)
    )
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    existing_role = db.scalar(
        select(Role).where(
            Role.tenant_id == role_data.tenant_id,
            Role.role_name == role_data.role_name,
        )
    )
    if existing_role is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Role name already exists for this tenant",
        )

    role = Role(tenant_id=role_data.tenant_id, role_name=role_data.role_name)
    db.add(role)
    db.commit()
    db.refresh(role)
    return role


@router.get("", response_model=list[RoleResponse])
def get_roles(db: Session = Depends(get_db)):
    return db.scalars(select(Role).order_by(Role.role_id)).all()


@router.get("/{role_id}", response_model=RoleResponse)
def get_role(role_id: int, db: Session = Depends(get_db)):
    return _get_role(db, role_id)


@router.put("/{role_id}", response_model=RoleResponse)
def update_role(role_id: int, role_data: RoleUpdate, db: Session = Depends(get_db)):
    role = _get_role(db, role_id)
    duplicate = db.scalar(
        select(Role).where(
            Role.tenant_id == role.tenant_id,
            Role.role_name == role_data.role_name,
            Role.role_id != role_id,
        )
    )
    if duplicate is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Role name already exists for this tenant",
        )

    role.role_name = role_data.role_name
    db.commit()
    db.refresh(role)
    return role


@router.delete("/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_role(role_id: int, db: Session = Depends(get_db)):
    role = _get_role(db, role_id)
    if role.users or role.role_permissions:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete a role that is assigned to users or permissions",
        )

    db.delete(role)
    db.commit()
