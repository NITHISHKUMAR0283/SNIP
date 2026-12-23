import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from src.db import Click, Link, LinkActivity, LinkShare

LINK_RETENTION_PERIOD = timedelta(
    seconds=int(os.getenv("LINK_RETENTION_SECONDS", str(30 * 24 * 60 * 60)))
)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def link_retention_cutoff(now: datetime | None = None) -> datetime:
    current_time = _as_utc(now or datetime.now(timezone.utc))
    return current_time - LINK_RETENTION_PERIOD


def is_link_retention_expired(
    deleted_at: datetime,
    now: datetime | None = None,
) -> bool:
    return _as_utc(deleted_at) <= link_retention_cutoff(now)


def purge_expired_links(db: Session, now: datetime | None = None) -> int:
    expired_link_ids = select(Link.link_id).where(
        Link.deleted_at.is_not(None),
        Link.deleted_at <= link_retention_cutoff(now),
    )
    try:
        for related_model in (LinkShare, LinkActivity, Click):
            db.execute(
                delete(related_model).where(
                    related_model.link_id.in_(expired_link_ids)
                )
            )
        result = db.execute(delete(Link).where(Link.link_id.in_(expired_link_ids)))
        db.commit()
    except Exception:
        db.rollback()
        raise
    return int(result.rowcount or 0)


def purge_expired_link_event(
    db: Session,
    link_id: int,
    scheduled_deleted_at: datetime,
    now: datetime | None = None,
) -> int:
    link = db.scalar(
        select(Link)
        .where(Link.link_id == link_id)
        .with_for_update()
    )
    if (
        link is None
        or link.deleted_at is None
        or _as_utc(link.deleted_at) != _as_utc(scheduled_deleted_at)
        or not is_link_retention_expired(link.deleted_at, now)
    ):
        return 0

    try:
        for related_model in (LinkShare, LinkActivity, Click):
            db.execute(
                delete(related_model).where(related_model.link_id == link_id)
            )
        result = db.execute(
            delete(Link).where(
                Link.link_id == link_id,
                Link.deleted_at == link.deleted_at,
            )
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return int(result.rowcount or 0)
