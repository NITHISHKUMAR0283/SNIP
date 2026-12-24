import csv
import hashlib
import io
import json
import logging
import os
import re
import secrets
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from threading import RLock
from anyio.from_thread import run as run_async
from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from fastapi.responses import RedirectResponse
from qrcode import QRCode
from qrcode.image.svg import SvgImage
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from minio.error import S3Error

minio_client = None
BUCKET_NAME = "images"


def _get_storage():
    global minio_client, BUCKET_NAME
    if minio_client is None:
        from main import BUCKET_NAME as main_bucket_name
        from main import minio_client as main_minio_client

        minio_client = main_minio_client
        BUCKET_NAME = main_bucket_name
    return minio_client, BUCKET_NAME

from src.db import (
    Link,
    LinkActivity,
    LinkShare,
    User,
    UserStatus,
    Workspace,
    WorkspaceMembership,
    get_db,
    get_redirect_db,
)
from src.features.auth.security import get_curr_user, get_optional_curr_user
from src.jobs.link_cleanup import is_link_retention_expired
from .schemas import (
    LinkActivityResponse,
    LinkCreate,
    LinkResponse,
    LinkShareCreate,
    LinkShareResponse,
    LinkUpdate,
)
from src.features.workspaces.router import _get_membership, _get_workspace
from src.features.links.events import record_share_event
from src.integrations.click_queue import click_queue
from src.integrations.email_queue import publish_email_job
from src.integrations.link_expiry_queue import link_expiry_delay_queue
from src.integrations.task_queue import QueueUnavailableError

router = APIRouter(tags=["links"])
logger = logging.getLogger(__name__)
ALIAS_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,50}$")
IDEMPOTENCY_KEY_TTL = timedelta(hours=24)
REDIRECT_LIMIT_PER_MINUTE = 300
REDIRECT_WINDOW_SECONDS = 60
REDIRECT_LINK_CACHE_CAPACITY = 1000
REDIRECT_RATE_LIMIT_SCRIPT = """
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]

local counts = {}
local max_count = 0
local retry_after = 0
local blocked = false

for i, key in ipairs(KEYS) do
    redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
    local count = redis.call('ZCARD', key)
    counts[i] = count
    if count > max_count then
        max_count = count
    end
    if count >= limit then
        local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
        local key_retry_after = math.ceil(
            (tonumber(oldest[2]) + window - now) / 1000
        )
        retry_after = math.max(retry_after, key_retry_after)
        blocked = true
    end
end

if blocked then
    return {max_count + 1, math.max(1, retry_after)}
end

for _, key in ipairs(KEYS) do
    redis.call('ZADD', key, now, member)
    redis.call('PEXPIRE', key, window)
end
return {max_count + 1, 0}
"""
_redirect_redis = None


@dataclass(frozen=True)
class RedirectLinkSnapshot:
    link_id: int
    destination_url: str
    rate_limit_requests: int
    rate_limit_window_seconds: int


_redirect_link_cache: OrderedDict[str, RedirectLinkSnapshot] = OrderedDict()
_redirect_link_cache_lock = RLock()


def _remember_redirect_link(
    alias: str,
    link: Link,
) -> RedirectLinkSnapshot:
    snapshot = RedirectLinkSnapshot(
        link_id=link.link_id,
        destination_url=link.destination_url,
        rate_limit_requests=link.rate_limit_requests,
        rate_limit_window_seconds=link.rate_limit_window_seconds,
    )
    with _redirect_link_cache_lock:
        _redirect_link_cache[alias] = snapshot
        _redirect_link_cache.move_to_end(alias)
        if len(_redirect_link_cache) > REDIRECT_LINK_CACHE_CAPACITY:
            _redirect_link_cache.popitem(last=False)
    return snapshot


def _cached_redirect_link(alias: str) -> RedirectLinkSnapshot | None:
    with _redirect_link_cache_lock:
        snapshot = _redirect_link_cache.get(alias)
        if snapshot is not None:
            _redirect_link_cache.move_to_end(alias)
        return snapshot


def _forget_redirect_link(alias: str) -> None:
    with _redirect_link_cache_lock:
        _redirect_link_cache.pop(alias, None)


def _resolve_redirect_link(
    alias: str,
    db: Session | None,
) -> RedirectLinkSnapshot:
    if db is not None:
        try:
            _allow_public_link_lookup(db, include_deleted=True)
            link = db.scalar(select(Link).where(Link.alias == alias))
        except SQLAlchemyError as exc:
            db.invalidate()
            cached_link = _cached_redirect_link(alias)
            if cached_link is None:
                logger.exception(
                    "Redirect lookup failed and no cached link exists alias=%s",
                    alias,
                )
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Redirect lookup is temporarily unavailable",
                ) from exc
            logger.warning(
                "Using cached redirect while database is unavailable alias=%s",
                alias,
            )
            return cached_link

        if link is None:
            _forget_redirect_link(alias)
            raise HTTPException(status_code=404, detail="Short link not found")
        if link.deleted_at is not None:
            _forget_redirect_link(alias)
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail="Short link has been deleted",
            )
        return _remember_redirect_link(alias, link)

    cached_link = _cached_redirect_link(alias)
    if cached_link is None:
        logger.error("Redirect database unavailable and no cache entry exists alias=%s", alias)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Redirect lookup is temporarily unavailable",
        )
    logger.warning(
        "Using cached redirect while database is unavailable alias=%s",
        alias,
    )
    return cached_link


def _redirect_client_ip(request: Request) -> str:
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        return forwarded_for.split(",", 1)[0].strip()[:45]
    return request.client.host if request.client else "unknown"


def _get_redirect_redis():
    global _redirect_redis
    if _redirect_redis is None:
        import redis

        _redirect_redis = redis.Redis.from_url(
            os.environ.get("REDIS_URL", "redis://127.0.0.1:6379/0"),
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
    return _redirect_redis


def _increment_redirect_counter(
    client_ip: str,
    now: datetime,
    user_id: int | None = None,
    *,
    link_id: int = 0,
    limit: int = REDIRECT_LIMIT_PER_MINUTE,
    window_seconds: int = REDIRECT_WINDOW_SECONDS,
) -> tuple[int, int]:
    keys = [f"snip:redirect-limit:link:{link_id}:ip:{client_ip}"]
    if user_id is not None:
        keys.append(f"snip:redirect-limit:link:{link_id}:user:{user_id}")

    now_ms = int(now.timestamp() * 1000)
    window_ms = window_seconds * 1000
    count, retry_after = _get_redirect_redis().eval(
        REDIRECT_RATE_LIMIT_SCRIPT,
        len(keys),
        *keys,
        now_ms,
        window_ms,
        limit,
        uuid.uuid4().hex,
    )
    return int(count), int(retry_after)


def _is_nonhuman_redirect(request: Request) -> bool:
    if request.headers.get("x-test-run", "").casefold() in {"1", "true", "yes"}:
        return True
    user_agent = request.headers.get("user-agent", "").casefold()
    return any(
        marker in user_agent
        for marker in ("bot", "crawler", "spider", "slurp", "headless")
    )


def _record_activity(
    db: Session,
    link: Link,
    actor_user_id: int | None,
    action: str,
    event_id: str | None = None,
) -> None:
    db.add(
        LinkActivity(
            link_id=link.link_id,
            actor_user_id=actor_user_id,
            action=action,
            event_id=event_id,
        )
    )


def _allow_public_link_lookup(db: Session, *, include_deleted: bool = False) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            select(
                func.set_config(
                    "snip.allow_public_link_lookup",
                    "true",
                    True,
                )
            )
        )
        if include_deleted:
            db.execute(
                select(
                    func.set_config(
                        "snip.allow_deleted_link_lookup",
                        "true",
                        True,
                    )
                )
            )


def _is_expired(expires_at: datetime | None, now: datetime) -> bool:
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at <= now


def _link_by_id(db: Session, link_id: int) -> Link:
    link = db.get(Link, link_id)
    if link is None:
        raise HTTPException(status_code=404, detail="Link not found")
    return link


def _can_manage(link: Link, membership: WorkspaceMembership, user: User) -> bool:
    return membership.role == "coordinator" or (
        membership.role == "member" and link.created_by_user_id == user.user_id
    )


def _get_access(
    db: Session,
    link_id: int,
    user: User,
    *,
    allow_deleted: bool = False,
) -> tuple[Link, WorkspaceMembership | None, bool]:
    link = _link_by_id(db, link_id)
    if link.deleted_at is not None and not allow_deleted:
        raise HTTPException(status_code=404, detail="Link not found")
    membership = db.scalar(
        select(WorkspaceMembership).where(
            WorkspaceMembership.workspace_id == link.workspace_id,
            WorkspaceMembership.user_id == user.user_id,
        )
    )
    if membership is not None:
        return link, membership, False
    now = datetime.now(timezone.utc)
    viewer_membership = (
        select(WorkspaceMembership.membership_id)
        .join(Workspace, Workspace.workspace_id == WorkspaceMembership.workspace_id)
        .where(
            WorkspaceMembership.user_id == user.user_id,
            WorkspaceMembership.role == "viewer",
            Workspace.tenant_id == user.tenant_id,
        )
        .exists()
    )
    share = db.scalar(
        select(LinkShare).where(
            LinkShare.link_id == link_id,
            LinkShare.viewer_user_id == user.user_id,
            (LinkShare.expires_at.is_(None)) | (LinkShare.expires_at > now),
            viewer_membership,
        )
    )
    if share is None:
        expired_share = db.scalar(
            select(LinkShare.share_id).where(
                LinkShare.link_id == link_id,
                LinkShare.viewer_user_id == user.user_id,
                LinkShare.expires_at.is_not(None),
                LinkShare.expires_at <= now,
            )
        )
        if expired_share is not None:
            raise HTTPException(status_code=404, detail="Link not found")
        raise HTTPException(status_code=403, detail="You do not have access to this link")
    return link, None, True


def _link_response(db: Session, link: Link, *, show_stats: bool = True) -> dict:
    click_count = (
        db.scalar(
            select(func.count(LinkActivity.activity_id)).where(
                LinkActivity.link_id == link.link_id,
                LinkActivity.action == "visit",
            )
        )
        if show_stats
        else None
    )
    return {
        "link_id": link.link_id,
        "workspace_id": link.workspace_id,
        "created_by_user_id": link.created_by_user_id,
        "title": link.title,
        "destination_url": link.destination_url,
        "alias": link.alias,
        "rate_limit_requests": link.rate_limit_requests,
        "rate_limit_window_seconds": link.rate_limit_window_seconds,
        "created_at": link.created_at,
        "updated_at": link.updated_at,
        "deleted_at": link.deleted_at,
        "click_count": (click_count or 0) if show_stats else None,
    }


def _validate_alias(alias: str) -> str:
    alias = alias.strip()
    if not ALIAS_PATTERN.fullmatch(alias):
        raise HTTPException(
            status_code=400,
            detail="Alias must be 1–50 characters using letters, numbers, hyphens, or underscores",
        )
    return alias


def _ensure_manage_access(
    db: Session,
    link_id: int,
    user: User,
    *,
    allow_deleted: bool = False,
) -> Link:
    link, membership, shared = _get_access(
        db,
        link_id,
        user,
        allow_deleted=allow_deleted,
    )
    if (
        shared
        or membership is None
        or not _can_manage(link, membership, user)
    ):
        raise HTTPException(status_code=403, detail="You cannot manage this link")
    return link


@router.post("/links", response_model=LinkResponse, status_code=status.HTTP_201_CREATED)
def create_link(
    data: LinkCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    logger.info("Handling POST /links")
    workspace = _get_workspace(db, data.workspace_id, current_user.tenant_id)
    membership = _get_membership(db, workspace.workspace_id, current_user.user_id)
    if membership.role == "viewer":
        raise HTTPException(status_code=403, detail="Viewers cannot create links")
    if idempotency_key is not None:
        idempotency_key = idempotency_key.strip()
        if not 1 <= len(idempotency_key) <= 255:
            raise HTTPException(
                status_code=400,
                detail="Idempotency-Key must contain 1 to 255 characters",
            )
        request_hash = hashlib.sha256(
            json.dumps(
                data.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        existing = db.scalar(
            select(Link).where(
                Link.created_by_user_id == current_user.user_id,
                Link.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            created_at = existing.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            if datetime.now(timezone.utc) - created_at >= IDEMPOTENCY_KEY_TTL:
                existing.idempotency_key = None
                existing.idempotency_hash = None
                db.commit()
                existing = None
        if existing is not None:
            if existing.idempotency_hash != request_hash:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Idempotency-Key reused with a different request",
                )
            return _link_response(db, existing)
    else:
        request_hash = None

    alias = _validate_alias(data.alias) if data.alias else secrets.token_urlsafe(6)
    link = Link(
        workspace_id=workspace.workspace_id,
        created_by_user_id=current_user.user_id,
        title=data.title.strip(),
        destination_url=str(data.destination_url),
        alias=alias,
        rate_limit_requests=data.rate_limit_requests,
        rate_limit_window_seconds=data.rate_limit_window_seconds,
        idempotency_key=idempotency_key,
        idempotency_hash=request_hash,
    )
    db.add(link)
    try:
        db.flush()
        response = _link_response(db, link)
        _record_activity(db, link, current_user.user_id, "created")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if idempotency_key is not None:
            existing = db.scalar(
                select(Link).where(
                    Link.created_by_user_id == current_user.user_id,
                    Link.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if existing.idempotency_hash != request_hash:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail="Idempotency-Key reused with a different request",
                    ) from exc
                return _link_response(db, existing)
        raise HTTPException(status_code=409, detail="Alias is already in use") from exc
    return response


@router.get("/workspaces/{workspace_id}/links", response_model=list[LinkResponse])
def list_workspace_links(
    workspace_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/{workspace_id}/links")
    _get_workspace(db, workspace_id, current_user.tenant_id)
    membership = _get_membership(db, workspace_id, current_user.user_id)
    links = db.scalars(
        select(Link)
        .where(Link.workspace_id == workspace_id, Link.deleted_at.is_(None))
        .order_by(Link.created_at.desc())
    ).all()
    return [
        _link_response(
            db,
            link,
            show_stats=(
                membership.role == "coordinator"
                or link.created_by_user_id == current_user.user_id
            ),
        )
        for link in links
    ]


@router.get("/links/shared-with-me", response_model=list[LinkResponse])
def list_shared_links(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /links/shared-with-me")
    now = datetime.now(timezone.utc)
    viewer_membership = (
        select(WorkspaceMembership.membership_id)
        .join(Workspace, Workspace.workspace_id == WorkspaceMembership.workspace_id)
        .where(
            WorkspaceMembership.user_id == current_user.user_id,
            WorkspaceMembership.role == "viewer",
            Workspace.tenant_id == current_user.tenant_id,
        )
        .exists()
    )
    rows = db.execute(
        select(Link, LinkShare, User.user_name, Workspace.name)
        .join(LinkShare, LinkShare.link_id == Link.link_id)
        .join(User, User.user_id == LinkShare.shared_by_user_id)
        .join(Workspace, Workspace.workspace_id == Link.workspace_id)
        .where(
            LinkShare.viewer_user_id == current_user.user_id,
            (LinkShare.expires_at.is_(None)) | (LinkShare.expires_at > now),
            Link.deleted_at.is_(None),
            viewer_membership,
            ~select(WorkspaceMembership.membership_id)
            .where(
                WorkspaceMembership.workspace_id == Link.workspace_id,
                WorkspaceMembership.user_id == current_user.user_id,
            )
            .exists(),
        )
        .order_by(LinkShare.created_at.desc())
    ).all()
    return [
        {
            **_link_response(db, link, show_stats=False),
            "workspace_name": workspace_name,
            "shared_by_name": shared_by_name,
            "shared_at": share.created_at,
            "share_expires_at": share.expires_at,
        }
        for link, share, shared_by_name, workspace_name in rows
    ]


@router.get("/workspaces/{workspace_id}/links/trash", response_model=list[LinkResponse])
def list_trashed_links(
    workspace_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/{workspace_id}/links/trash")
    _get_workspace(db, workspace_id, current_user.tenant_id)
    membership = _get_membership(db, workspace_id, current_user.user_id)
    if membership.role == "viewer":
        raise HTTPException(status_code=403, detail="Viewers cannot access workspace trash")
    statement = select(Link).where(
        Link.workspace_id == workspace_id,
        Link.deleted_at.is_not(None),
    )
    if membership.role != "coordinator":
        statement = statement.where(Link.created_by_user_id == current_user.user_id)
    links = db.scalars(statement.order_by(Link.deleted_at.desc())).all()
    return [
        _link_response(
            db,
            link,
            show_stats=(
                membership.role == "coordinator"
                or link.created_by_user_id == current_user.user_id
            ),
        )
        for link in links
    ]


@router.get("/workspaces/{workspace_id}/analytics")
def get_workspace_analytics(
    workspace_id: int,
    days: int = Query(default=30),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/{workspace_id}/analytics")
    if days not in {7, 30, 90}:
        raise HTTPException(
            status_code=422,
            detail="days must be one of 7, 30, or 90",
        )
    _get_workspace(db, workspace_id, current_user.tenant_id)
    membership = _get_membership(db, workspace_id, current_user.user_id)
    links_statement = select(Link).where(
        Link.workspace_id == workspace_id,
        Link.deleted_at.is_(None),
    )

    links = db.scalars(links_statement).all()
    link_by_id = {link.link_id: link for link in links}
    start = datetime.now(timezone.utc) - timedelta(days=days - 1)
    visits = db.execute(
        select(LinkActivity.link_id, LinkActivity.created_at).where(
            LinkActivity.link_id.in_(link_by_id or {-1}),
            LinkActivity.action == "visit",
            LinkActivity.created_at >= start,
        )
    ).all()
    daily_counts: dict[str, int] = {}
    link_counts: dict[int, int] = {}
    for link_id, created_at in visits:
        day = created_at.date().isoformat()
        daily_counts[day] = daily_counts.get(day, 0) + 1
        link_counts[link_id] = link_counts.get(link_id, 0) + 1

    today = datetime.now(timezone.utc).date()
    clicks_by_day = [
        {
            "date": (today - timedelta(days=offset)).isoformat(),
            "clicks": daily_counts.get(
                (today - timedelta(days=offset)).isoformat(),
                0,
            ),
        }
        for offset in range(days - 1, -1, -1)
    ]
    top_links = sorted(
        (
            {
                "link_id": link_id,
                "title": link.title,
                "alias": link.alias,
                "clicks": link_counts.get(link_id, 0),
            }
            for link_id, link in link_by_id.items()
            if link_counts.get(link_id, 0) > 0
        ),
        key=lambda item: (-item["clicks"], item["title"].casefold()),
    )[:10]
    return {
        "days": days,
        "total_clicks": sum(item["clicks"] for item in clicks_by_day),
        "clicks_by_day": clicks_by_day,
        "top_links": top_links,
        "scope": "workspace",
    }


@router.get("/workspaces/{workspace_id}/links/export.csv")
def export_workspace_links(
    workspace_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /workspaces/{workspace_id}/links/export.csv")
    _get_workspace(db, workspace_id, current_user.tenant_id)
    membership = _get_membership(db, workspace_id, current_user.user_id)
    if membership.role == "viewer":
        raise HTTPException(status_code=403, detail="Viewers cannot export workspace links")
    links = db.scalars(
        select(Link)
        .where(Link.workspace_id == workspace_id, Link.deleted_at.is_(None))
        .order_by(Link.created_at.desc())
    ).all()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Title", "Alias", "Destination URL", "Clicks", "Created"])
    for link in links:
        click_count = db.scalar(
            select(func.count(LinkActivity.activity_id)).where(
                LinkActivity.link_id == link.link_id,
                LinkActivity.action == "visit",
            )
        )
        writer.writerow(
            [
                link.title,
                link.alias,
                link.destination_url,
                click_count or 0,
                link.created_at.isoformat(),
            ]
        )
    return Response(
        content=output.getvalue(),
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="workspace-{workspace_id}-links.csv"'
        },
    )


@router.get("/links/{link_id}", response_model=LinkResponse)
def get_link(
    link_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /links/{link_id}")
    link, membership, shared = _get_access(db, link_id, current_user)
    return _link_response(
        db,
        link,
        show_stats=(
            not shared
            and membership is not None
            and _can_manage(link, membership, current_user)
        ),
    )


@router.get("/links/{link_id}/qr.svg", include_in_schema=True)
def get_link_qr(
    link_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /links/{link_id}/qr.svg")
    link, _, _ = _get_access(db, link_id, current_user)
    return _qr_svg_response(db, link)

def _qr_svg_response(db: Session, link: Link) -> Response:
    object_name = f"qr-codes/{link.alias}--qr.svg"
    client, bucket_name = _get_storage()

    try:
        client.stat_object(bucket_name, object_name)
        stored_object = client.get_object(bucket_name, object_name)
        try:
            svg = stored_object.read()
        finally:
            stored_object.close()
            stored_object.release_conn()
    except S3Error as err:
        if err.code not in {"NoSuchKey", "NoSuchObject", "NotFound"}:
            raise HTTPException(status_code=500, detail=f"MinIO error: {str(err)}")

        public_base_url = (
            os.environ.get("PUBLIC_BACKEND_URL")
            or os.environ.get("BACKEND_BASE_URL")
            or "http://127.0.0.1:8000"
        ).rstrip("/")
        short_url = f"{public_base_url}/r/{link.alias}"

        qr = QRCode(error_correction=1, border=4)
        qr.add_data(short_url)
        qr.make(fit=True)

        output = io.BytesIO()
        qr.make_image(image_factory=SvgImage).save(output)
        svg = output.getvalue()
        try:
            client.put_object(
                bucket_name=bucket_name,
                object_name=object_name,
                data=io.BytesIO(svg),
                length=len(svg),
                content_type="image/svg+xml",
            )
        except S3Error as put_err:
            raise HTTPException(
                status_code=500,
                detail=f"MinIO error: {str(put_err)}",
            )

    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={
            "Content-Disposition": f'inline; filename="{link.alias}-qr.svg"',
            "Cache-Control": "private, max-age=300",
        },
    )

@router.get("/r/{alias}/qr.svg", include_in_schema=False)
def get_public_link_qr(alias: str, db: Session = Depends(get_db)):
    logger.info("Handling GET /r/{alias}/qr.svg")
    _allow_public_link_lookup(db)
    link = db.scalar(
        select(Link).where(Link.alias == alias, Link.deleted_at.is_(None))
    )
    if link is None:
        raise HTTPException(status_code=404, detail="Short link not found")
    return _qr_svg_response(db, link)


@router.get("/links/{link_id}/shareable-viewers")
def list_shareable_viewers(
    link_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /links/{link_id}/shareable-viewers")
    link = _ensure_manage_access(db, link_id, current_user)
    workspace = _get_workspace(db, link.workspace_id, current_user.tenant_id)
    already_shared = select(LinkShare.viewer_user_id).where(
        LinkShare.link_id == link_id,
        (LinkShare.expires_at.is_(None)) | (LinkShare.expires_at > datetime.now(timezone.utc)),
    )
    viewers = db.execute(
        select(User.user_id, User.user_name, User.email)
        .join(
            WorkspaceMembership,
            WorkspaceMembership.user_id == User.user_id,
        )
        .join(
            Workspace,
            Workspace.workspace_id == WorkspaceMembership.workspace_id,
        )
        .where(
            User.tenant_id == workspace.tenant_id,
            User.is_active.is_(True),
            User.status == UserStatus.ACTIVE.value,
            Workspace.tenant_id == workspace.tenant_id,
            WorkspaceMembership.role == "viewer",
            User.user_id.not_in(already_shared),
            ~select(WorkspaceMembership.membership_id)
            .where(
                WorkspaceMembership.workspace_id == link.workspace_id,
                WorkspaceMembership.user_id == User.user_id,
            )
            .correlate(User)
            .exists(),
        )
        .distinct()
        .order_by(User.user_name)
    ).all()
    return [
        {"user_id": user_id, "user_name": user_name, "email": email}
        for user_id, user_name, email in viewers
    ]


@router.patch("/links/{link_id}", response_model=LinkResponse)
def update_link(
    link_id: int,
    data: LinkUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    link = _ensure_manage_access(db, link_id, current_user)
    changes = data.model_dump(exclude_unset=True)
    if "title" in changes and changes["title"] is not None:
        link.title = changes["title"].strip()
    if "destination_url" in changes and changes["destination_url"] is not None:
        link.destination_url = str(changes["destination_url"])
    if "alias" in changes and changes["alias"] is not None:
        link.alias = _validate_alias(changes["alias"])
    if "rate_limit_requests" in changes and changes["rate_limit_requests"] is not None:
        link.rate_limit_requests = changes["rate_limit_requests"]
    if (
        "rate_limit_window_seconds" in changes
        and changes["rate_limit_window_seconds"] is not None
    ):
        link.rate_limit_window_seconds = changes["rate_limit_window_seconds"]
    _record_activity(db, link, current_user.user_id, "updated")
    try:
        # Materialize the response while the instance is still attached to the
        # session. This also picks up server-side values such as updated_at.
        db.flush()
        response = _link_response(db, link)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Alias is already in use") from exc
    return response


@router.delete("/links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
def move_link_to_trash(
    link_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    link = _ensure_manage_access(db, link_id, current_user)
    link.deleted_at = datetime.now(timezone.utc)
    deleted_at = link.deleted_at
    db.query(LinkShare).filter(LinkShare.link_id == link_id).delete()
    _record_activity(db, link, current_user.user_id, "trashed")
    db.commit()
    try:
        run_async(
            partial(
                link_expiry_delay_queue.publish_payload,
                {
                    "link_id": link_id,
                    "deleted_at": deleted_at.isoformat(),
                },
                message_id=str(uuid.uuid4()),
            )
        )
    except QueueUnavailableError:
        logger.exception(
            "Could not schedule delayed trash cleanup link_id=%s; periodic cleanup remains enabled",
            link_id,
        )


@router.post("/links/{link_id}/restore", response_model=LinkResponse)
def restore_link(
    link_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling POST /links/{link_id}/restore")
    link = _ensure_manage_access(db, link_id, current_user, allow_deleted=True)
    if link.deleted_at is None:
        raise HTTPException(status_code=409, detail="Link is not in trash")
    if is_link_retention_expired(link.deleted_at):
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="The link's 30-day restore period has expired",
        )
    link.deleted_at = None
    _record_activity(db, link, current_user.user_id, "restored")
    db.flush()
    response = _link_response(db, link)
    db.commit()
    return response


@router.get("/links/{link_id}/shares", response_model=list[LinkShareResponse])
def list_link_shares(
    link_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /links/{link_id}/shares")
    link = _ensure_manage_access(db, link_id, current_user)
    rows = db.execute(
        select(LinkShare, User)
        .join(User, User.user_id == LinkShare.viewer_user_id)
        .where(LinkShare.link_id == link.link_id)
        .order_by(LinkShare.created_at)
    ).all()
    return [
        {
            "share_id": share.share_id,
            "viewer_user_id": viewer.user_id,
            "viewer_name": viewer.user_name,
            "viewer_email": viewer.email,
            "expires_at": share.expires_at,
            "created_at": share.created_at,
        }
        for share, viewer in rows
    ]


@router.post(
    "/links/{link_id}/shares",
    response_model=LinkShareResponse,
    status_code=status.HTTP_201_CREATED,
)
def share_link(
    link_id: int,
    data: LinkShareCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling POST /links/{link_id}/shares")
    link = _ensure_manage_access(db, link_id, current_user)
    workspace = _get_workspace(db, link.workspace_id, current_user.tenant_id)
    viewer = db.scalars(
        select(User)
        .join(
            WorkspaceMembership,
            WorkspaceMembership.user_id == User.user_id,
        )
        .join(
            Workspace,
            Workspace.workspace_id == WorkspaceMembership.workspace_id,
        )
        .where(
            User.user_id == data.viewer_user_id,
            User.tenant_id == workspace.tenant_id,
            User.is_active.is_(True),
            User.status == UserStatus.ACTIVE.value,
            Workspace.tenant_id == workspace.tenant_id,
            WorkspaceMembership.role == "viewer",
            ~select(WorkspaceMembership.membership_id)
            .where(
                WorkspaceMembership.workspace_id == link.workspace_id,
                WorkspaceMembership.user_id == User.user_id,
            )
            .correlate(User)
            .exists(),
        )
        .limit(1)
    ).first()
    if viewer is None:
        raise HTTPException(
            status_code=422,
            detail=(
                "Only active Viewers from another workspace can receive a direct share. "
                "Add Members to the workspace instead."
            ),
        )
    existing = db.scalar(
        select(LinkShare).where(
            LinkShare.link_id == link_id,
            LinkShare.viewer_user_id == viewer.user_id,
        )
    )
    now = datetime.now(timezone.utc)
    if existing is not None and not _is_expired(existing.expires_at, now):
        raise HTTPException(status_code=409, detail="Link is already shared with this viewer")
    expires_at = (
        now + timedelta(days=data.expires_in_days)
        if data.expires_in_days is not None
        else None
    )
    event_id = str(uuid.uuid4())
    if existing is not None:
        share = existing
        share.event_id = event_id
        share.shared_by_user_id = current_user.user_id
        share.expires_at = expires_at
        share.created_at = now
    else:
        share = LinkShare(
            event_id=event_id,
            link_id=link_id,
            viewer_user_id=viewer.user_id,
            shared_by_user_id=current_user.user_id,
            expires_at=expires_at,
        )
        db.add(share)
    email_job = record_share_event(db, link, viewer, current_user, event_id)
    db.commit()
    db.refresh(share)
    if email_job is not None and email_job.status == "queued":
        try:
            publish_email_job(email_job)
        except QueueUnavailableError as exc:
            logger.exception(
                "Could not enqueue share email event_id=%s",
                event_id,
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The share was saved, but its email could not be queued",
            ) from exc
    return {
        "share_id": share.share_id,
        "viewer_user_id": viewer.user_id,
        "viewer_name": viewer.user_name,
        "viewer_email": viewer.email,
        "expires_at": share.expires_at,
        "created_at": share.created_at,
    }


@router.delete(
    "/links/{link_id}/shares/{share_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_link_share(
    link_id: int,
    share_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    link = _ensure_manage_access(db, link_id, current_user)
    share = db.scalar(
        select(LinkShare).where(
            LinkShare.share_id == share_id,
            LinkShare.link_id == link_id,
        )
    )
    if share is None:
        raise HTTPException(status_code=404, detail="Share not found")
    db.delete(share)
    _record_activity(db, link, current_user.user_id, "unshared")
    db.commit()


@router.get("/links/{link_id}/activity", response_model=list[LinkActivityResponse])
def get_link_activity(
    link_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
):
    logger.info("Handling GET /links/{link_id}/activity")
    link, membership, shared = _get_access(db, link_id, current_user)
    if shared or membership is None or not _can_manage(link, membership, current_user):
        raise HTTPException(status_code=403, detail="You cannot view link activity")
    return db.scalars(
        select(LinkActivity)
        .where(LinkActivity.link_id == link_id)
        .order_by(LinkActivity.created_at.desc())
        .limit(100)
    ).all()


@router.get("/r/{alias}", include_in_schema=False)
def redirect_short_link(
    alias: str,
    request: Request,
    db: Session | None = Depends(get_redirect_db),
    current_user: User | None = Depends(get_optional_curr_user),
):
    logger.info("Handling GET /r/{alias}")
    link = _resolve_redirect_link(alias, db)
    now = datetime.now(timezone.utc)
    client_ip = _redirect_client_ip(request)
    user_id = current_user.user_id if isinstance(current_user, User) else None
    request_count, retry_after = _increment_redirect_counter(
        client_ip,
        now,
        user_id,
        link_id=link.link_id,
        limit=link.rate_limit_requests,
        window_seconds=link.rate_limit_window_seconds,
    )

    if request_count > link.rate_limit_requests:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Redirect rate limit exceeded. Try again shortly.",
            headers={"Retry-After": str(retry_after)},
        )

    if not _is_nonhuman_redirect(request):
        event_id = str(uuid.uuid4())
        run_async(
            partial(
                click_queue.publish_payload,
                {
                    "event_id": event_id,
                    "link_id": link.link_id,
                    "ip_address": client_ip,
                    "user_agent": request.headers.get("user-agent"),
                    "clicked_at": now.isoformat(),
                },
                message_id=event_id,
            )
        )
    return RedirectResponse(link.destination_url, status_code=302)
