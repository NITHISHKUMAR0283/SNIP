from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.auth.database import (
    Role,
    Tenant,
    User,
    UserStatus,
    get_db,
)
from src.auth.login import hash_pass
from src.schemas.admin import AdminCreate, AdminResponse

router = APIRouter(prefix="/admin", tags=["admin"])


@router.post("", response_model=AdminResponse, status_code=status.HTTP_201_CREATED)
def create_admin(admin_data: AdminCreate, db: Session = Depends(get_db)):
    admin_email = admin_data.email.strip()
    existing_tenant = db.scalar(
        select(Tenant).where(
            (Tenant.tenant_name == admin_data.tenant_name)
            | (Tenant.email_domain == admin_data.email_domain)
        )
    )
    if existing_tenant is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tenant name or email domain already exists",
        )

    existing_user = db.scalar(
        select(User).where(User.email == admin_email)
    )
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already in use",
        )

    tenant = Tenant(
        tenant_name=admin_data.tenant_name,
        email_domain=admin_data.email_domain,
    )
    db.add(tenant)
    db.flush()

    admin_role = Role(tenant_id=tenant.tenant_id, role_name="admin")
    db.add(admin_role)
    db.flush()

    admin_user = User(
        user_name=admin_data.user_name,
        email=admin_email,
        tenant_id=tenant.tenant_id,
        role_id=admin_role.role_id,
        hashed_pass=hash_pass(admin_data.password),
        status=UserStatus.ACTIVE.value,
    )
    db.add(admin_user)
    db.commit()
    db.refresh(admin_user)
    return admin_user