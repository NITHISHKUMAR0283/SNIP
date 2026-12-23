import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from src.db import (
    Role,
    Tenant,
    User,
    UserStatus,
    Workspace,
    WorkspaceMembership,
    get_db,
)
from src.features.auth.security import hash_pass
from .schemas import AdminCreate, AdminResponse

router = APIRouter(prefix="/admin", tags=["admin"])
logger = logging.getLogger(__name__)
PERSONAL_EMAIL_DOMAINS = {"gmail.com", "googlemail.com", "outlook.com", "yahoo.com"}


def _create_admin(admin_data: AdminCreate, db: Session) -> User:
    admin_email = admin_data.email.strip()
    email_parts = admin_email.rpartition("@")
    email_domain = email_parts[2].casefold()
    company_domain = admin_data.email_domain.strip().lstrip("@").casefold()
    if (
        not email_parts[1]
        or not email_parts[0]
        or "@" in email_parts[0]
        or not email_domain
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Enter a valid company email address",
        )
    if (
        email_domain in PERSONAL_EMAIL_DOMAINS
        or company_domain in PERSONAL_EMAIL_DOMAINS
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Use your company email address; personal email providers "
                "cannot create a workspace"
            ),
        )
    if email_domain != company_domain:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Company email domain must match your work email",
        )

    tenant_name = admin_data.tenant_name.strip()
    if not tenant_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Workspace name cannot be empty",
        )
    existing_domain = db.scalar(
        select(Tenant).where(func.lower(Tenant.email_domain) == company_domain)
    )
    if existing_domain is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "A workspace already exists for this company domain. "
                "Ask your company admin for an invitation."
            ),
        )

    existing_name = db.scalar(
        select(Tenant).where(func.lower(Tenant.tenant_name) == tenant_name.casefold())
    )
    if existing_name is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Workspace name already exists",
        )

    admin_email = admin_email.casefold()
    existing_user = db.scalar(
        select(User).where(func.lower(User.email) == admin_email)
    )
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already in use",
        )

    tenant = Tenant(
        tenant_name=tenant_name,
        email_domain=company_domain,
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
    db.flush()
    workspace = Workspace(
        tenant_id=tenant.tenant_id,
        name=tenant.tenant_name,
        description="",
        created_by_user_id=admin_user.user_id,
    )
    db.add(workspace)
    db.flush()
    db.add(
        WorkspaceMembership(
            workspace_id=workspace.workspace_id,
            user_id=admin_user.user_id,
            role="coordinator",
            added_by_user_id=admin_user.user_id,
        )
    )
    db.commit()
    db.refresh(admin_user)
    return admin_user


@router.post("", response_model=AdminResponse, status_code=status.HTTP_201_CREATED)
def create_admin(admin_data: AdminCreate, db: Session = Depends(get_db)):
    logger.info("Handling POST /admin")
    return _create_admin(admin_data, db)
