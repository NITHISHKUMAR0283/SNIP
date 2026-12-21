import logging

from fastapi import APIRouter, Depends, HTTPException, status
from src.db import Tenant, User, get_db
from src.features.auth.security import get_curr_user
from .schemas import TenantCreate, TenantResponse
from sqlalchemy.orm import Session
from sqlalchemy import select

router = APIRouter(prefix="/tenants", tags=["tenants"])
logger = logging.getLogger(__name__)


@router.post("", response_model=TenantResponse, status_code=status.HTTP_201_CREATED)
def create_tenant(tenant: TenantCreate, db: Session = Depends(get_db)):
    logger.info("Handling POST /tenants")
    existing = db.scalar(
        select(Tenant).where(
            (Tenant.tenant_name == tenant.tenant_name)
            | (Tenant.email_domain == tenant.email_domain)
        )
    )

    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Tenant name or email domain already exists",
        )

    new_tenant = Tenant(
        tenant_name=tenant.tenant_name,
        email_domain=tenant.email_domain,
    )

    db.add(new_tenant)
    db.commit()
    db.refresh(new_tenant)
    return new_tenant


@router.get("", response_model=list[TenantResponse])
def get_all_tenants(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /tenants")
    return db.scalars(
        select(Tenant).where(Tenant.tenant_id == current_user.tenant_id)
    ).all()


@router.get("/{tenant_id}", response_model=TenantResponse)
def get_tenant(
    tenant_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /tenants/{tenant_id}")
    tenant = db.scalar(
        select(Tenant).where(
            Tenant.tenant_id == tenant_id,
            Tenant.tenant_id == current_user.tenant_id,
        )
    )
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tenant not found",
        )

    return tenant
