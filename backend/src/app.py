import asyncio
import logging
import os
import time
from collections.abc import Iterator
from fastapi_voyager import create_voyager
from fastapi_voyager.introspectors import RouteInfo
from fastapi_voyager.introspectors.fastapi import FastAPIIntrospector
from fastapi.routing import APIRoute
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.sessions import SessionMiddleware
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from minio import Minio
from minio.error import S3Error
from src.db import Base, SessionLocal, engine
from src.features.admin.router import router as admin_router
from src.features.auth.router import router as auth_router
from src.features.email_jobs.router import router as email_jobs_router
from src.features.links.router import router as links_router
from src.features.notifications.router import router as notifications_router
from src.features.reports.router import router as reports_router
from src.features.roles.router import router as roles_router
from src.features.tasks.router import router as tasks_router
from src.features.tenants.router import router as tenants_router
from src.features.users.router import router as users_router
from src.features.workspaces.router import router as workspaces_router
from src.integrations.task_queue import close_task_queues
from src.integrations.click_queue import click_queue
from src.integrations.email_queue import close_email_queues
from src.integrations.link_expiry_queue import close_link_expiry_queues
from src.integrations.report_queue import close_report_queues
from src.jobs.link_cleanup import purge_expired_links

session_secret = os.environ.get("SESSION_SECRET")
if not session_secret:
    raise RuntimeError("SESSION_SECRET must be configured")

session_https_only = os.environ.get("SESSION_HTTPS_ONLY", "true").casefold()
if session_https_only not in {"true", "false"}:
    raise RuntimeError("SESSION_HTTPS_ONLY must be true or false")

Base.metadata.create_all(bind=engine)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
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


class RequestLoggingMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self, scope: Scope, receive: Receive, send: Send
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started_at = time.perf_counter()
        status_code = 500

        async def send_with_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, send_with_status)
        except Exception:
            route = scope.get("route")
            route_path = getattr(route, "path", "<unmatched>")
            logger.exception(
                "API request failed method=%s route=%s status_code=%s duration_ms=%.2f",
                scope["method"],
                route_path,
                status_code,
                (time.perf_counter() - started_at) * 1000,
            )
            raise

        route = scope.get("route")
        route_path = getattr(route, "path", "<unmatched>")
        logger.log(
            logging.WARNING if status_code >= 400 else logging.INFO,
            "API request completed method=%s route=%s status_code=%s duration_ms=%.2f",
            scope["method"],
            route_path,
            status_code,
            (time.perf_counter() - started_at) * 1000,
        )


class LazyRouterFastAPIIntrospector(FastAPIIntrospector):
    def get_routes(self) -> Iterator[RouteInfo]:
        def walk(routes):
            for route in routes:
                if isinstance(route, APIRoute):
                    yield route
                original_router = getattr(route, "original_router", None)
                if original_router is not None:
                    yield from walk(original_router.routes)

        for route in walk(app.routes):
            yield RouteInfo(
                id=self._get_route_id(route),
                name=route.endpoint.__name__,
                module=route.endpoint.__module__,
                operation_id=route.operation_id,
                tags=getattr(route, "tags", None) or [],
                endpoint=route.endpoint,
                response_model=route.response_model,
                extra={
                    "unique_id": route.unique_id,
                    "methods": route.methods,
                    "path": route.path,
                },
            )


minio_endpoint = os.environ.get("MINIO_ENDPOINT", "127.0.0.1:9000")
minio_root_user = os.environ.get("MINIO_ROOT_USER")
minio_root_password = os.environ.get("MINIO_ROOT_PASSWORD")
if not minio_root_user or not minio_root_password:
    raise RuntimeError(
        "MINIO_ROOT_USER and MINIO_ROOT_PASSWORD must be configured in backend/.env"
    )

minio_client = Minio(
    minio_endpoint,
    access_key=minio_root_user,
    secret_key=minio_root_password,
    secure=False,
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
app.add_middleware(RequestLoggingMiddleware)
app.include_router(tenants_router)
app.include_router(auth_router)
app.include_router(roles_router)
app.include_router(users_router)
app.include_router(admin_router)
app.include_router(workspaces_router)
app.include_router(links_router)
app.include_router(reports_router)
app.include_router(notifications_router)
app.include_router(email_jobs_router)
app.include_router(tasks_router)


@app.on_event("startup")
async def start_link_cleanup_job() -> None:
    global link_cleanup_task
    await click_queue.start()
    link_cleanup_task = asyncio.create_task(_run_link_cleanup_job())


@app.on_event("shutdown")
async def stop_link_cleanup_job() -> None:
    try:
        if link_cleanup_task is not None:
            link_cleanup_task.cancel()
            try:
                await link_cleanup_task
            except asyncio.CancelledError:
                pass
    finally:
        await asyncio.gather(
            close_task_queues(),
            click_queue.close(),
            close_report_queues(),
            close_link_expiry_queues(),
            close_email_queues(),
        )


@app.get("/")
def home():
    logger.info("Handling GET /")
    return "Api is running successfully"

app.mount(
    "/voyager",
    create_voyager(
        LazyRouterFastAPIIntrospector(app),
        initial_page_policy="full",
    ),
)
