from  fastapi import FastAPI  , Depends 
from src.auth.database import engine , get_db , Base , Role, Tenant , User , engine 
from sqlalchemy import select
from sqlalchemy.orm import Session
from src.routes import login, roles, tenants, user
from src.auth.dependencies import require_permission

Base.metadata.create_all(bind=engine)

app = FastAPI()
app.include_router(tenants.router)
app.include_router(login.router)
app.include_router(roles.router)
app.include_router(user.router)


@app.post("/tenants")
def create_tenants(tenant_name:str,email_domain:str,db:Session=Depends(get_db)):
    new_tenant = Tenant(tenant_name=tenant_name , email_domain = email_domain)
    db.add(new_tenant)
    db.commit()
    db.refresh(new_tenant)
    return new_tenant

@app.get("/tenants")
def get_tenants(db:Session=Depends(get_db)):
    return db.scalars(select(Tenant)).all()
@app.get("/")
def home():
    return "Api is running successfully"

