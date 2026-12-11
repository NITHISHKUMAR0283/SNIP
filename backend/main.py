from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from src.auth.database import Base, engine
from src.routes import admin, login, roles, tenants, user


Base.metadata.create_all(bind=engine)

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5500", "http://127.0.0.1:5500"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(tenants.router)
app.include_router(login.router)
app.include_router(roles.router)
app.include_router(user.router)
app.include_router(admin.router)


@app.get("/")
def home():
    return "Api is running successfully"

