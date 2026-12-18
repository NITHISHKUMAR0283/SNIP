import asyncio
import logging
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.sessions import SessionMiddleware

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from minio import Minio
from minio.error import S3Error
from src.db import Base, SessionLocal, engine
from src.features.admin.router import router as admin_router
from src.features.auth.router import router as auth_router
from src.features.links.router import router as links_router
from src.features.roles.router import router as roles_router
from src.features.tenants.router import router as tenants_router
from src.features.users.router import router as users_router
from src.features.workspaces.router import router as workspaces_router
from src.jobs.link_cleanup import purge_expired_links

session_secret = os.environ.get("SESSION_SECRET")
if not session_secret:
    raise RuntimeError("SESSION_SECRET must be configured")

session_https_only = os.environ.get("SESSION_HTTPS_ONLY", "true").casefold()
if session_https_only not in {"true", "false"}:
    raise RuntimeError("SESSION_HTTPS_ONLY must be true or false")

Base.metadata.create_all(bind=engine)
logger = logging.getLogger(__name__)
LINK_CLEANUP_INTERVAL_SECONDS = 60 * 60
link_cleanup_task: asyncio.Task | None = None


def _purge_expired_links() -> int:
    db = SessionLocal()
    try:
        return purge_expired_links(db)
    finally:
        db.close()


async def _run_link_cleanup_job() -> None:
    while True:
        try:
            removed_count = await asyncio.to_thread(_purge_expired_links)
            if removed_count:
                logger.info("Permanently removed %s expired links", removed_count)
        except SQLAlchemyError:
            logger.exception("Expired link cleanup failed")
        await asyncio.sleep(LINK_CLEANUP_INTERVAL_SECONDS)


app = FastAPI()
minio_client = Minio(
    "127.0.0.1:9000",
    access_key="admin",
    secret_key="password123",
    secure=False
)
BUCKET_NAME = "images"
if not minio_client.bucket_exists(BUCKET_NAME):
    minio_client.make_bucket(BUCKET_NAME)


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
app.include_router(tenants_router)
app.include_router(auth_router)
app.include_router(roles_router)
app.include_router(users_router)
app.include_router(admin_router)
app.include_router(workspaces_router)
app.include_router(links_router)


@app.on_event("startup")
async def start_link_cleanup_job() -> None:
    global link_cleanup_task
    link_cleanup_task = asyncio.create_task(_run_link_cleanup_job())


@app.on_event("shutdown")
async def stop_link_cleanup_job() -> None:
    if link_cleanup_task is None:
        return
    link_cleanup_task.cancel()
    try:
        await link_cleanup_task
    except asyncio.CancelledError:
        pass


@app.get("/")
def home():
    return "Api is running successfully"
