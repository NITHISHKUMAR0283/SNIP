from fastapi import APIRouter , Depends , HTTPException
from ..schemas.tenants import TenantCreate , TenantResponse
from ..auth.database import Tenant , get_db
from sqlalchemy.orm import Session
from sqlalchemy import select

router = APIRouter(prefix = "/tenants",tags = ["tenants"])

@router.post("",response_model = TenantResponse,status_code = 200)

def createTenant(tenant:TenantCreate,db:Session=Depends(get_db)):
    
    existing = db.scalar(select(Tenant).where((Tenant.tenant_name==tenant.tenant_name)|(Tenant.email_domain==tenant.email_domain)))

    if existing:
        raise HTTPException(status_code=400, detail = "Tenant name or email adready exists")

    new_tenant = Tenant(tenant_name = tenant.tenant_name , email_domain = tenant.email_domain)

    db.add(new_tenant)
    db.commit()
    db.refresh(new_tenant)
    return new_tenant

@router.get("", response_model=list[TenantResponse], status_code=200)
def get_all_tenants(db: Session = Depends(get_db)):
    return db.scalars(select(Tenant)).all()


@router.get("/{tenant_id}", response_model = TenantResponse , status_code = 200)
def getTenant(tenant_id:int , db:Session=Depends(get_db)):
    tenants = db.scalar(select(Tenant).where(Tenant.tenant_id==tenant_id))
    if not tenants:
        raise HTTPException(status_code = 404 , detail = "tenant with respective tenant id not found")

    return tenants
