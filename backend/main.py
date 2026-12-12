import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

load_dotenv(Path(__file__).with_name(".env"))

from src.auth.database import Base, engine
from src.routes import admin, login, roles, tenants, user


session_secret = os.environ.get("SESSION_SECRET")
if not session_secret:
    raise RuntimeError("SESSION_SECRET must be configured")

session_https_only = os.environ.get("SESSION_HTTPS_ONLY", "true").casefold()
if session_https_only not in {"true", "false"}:
    raise RuntimeError("SESSION_HTTPS_ONLY must be true or false")

Base.metadata.create_all(bind=engine)
app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5500", "http://127.0.0.1:5500"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(
    SessionMiddleware,
    secret_key=session_secret,
    max_age=600,
    same_site="lax",
    https_only=session_https_only == "true",
)
app.include_router(tenants.router)
app.include_router(login.router)
app.include_router(roles.router)
app.include_router(user.router)
app.include_router(admin.router)


@app.get("/")
def home():
    return "Api is running successfully"

