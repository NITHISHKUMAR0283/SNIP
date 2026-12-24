from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db import EmailJob, Link, LinkActivity, LinkShare, Notification, User
from src.integrations.email_queue import create_email_job


def record_share_event(
    db: Session,
    link: Link,
    viewer: User,
    actor: User,
    event_id: str,
) -> EmailJob | None:
    if db.scalar(
        select(Notification).where(Notification.event_id == event_id)
    ) is not None:
        return db.scalar(
            select(EmailJob).where(EmailJob.dedupe_key == f"share:{event_id}")
        )

    db.flush()
    share = db.scalar(
        select(LinkShare).where(
            LinkShare.link_id == link.link_id,
            LinkShare.viewer_user_id == viewer.user_id,
            LinkShare.event_id == event_id,
        )
    )
    if share is None:
        raise ValueError("Share event does not match a persisted link share")

    db.add(
        LinkActivity(
            link_id=link.link_id,
            actor_user_id=actor.user_id,
            action="shared",
            event_id=event_id,
        )
    )
    db.add(
        Notification(
            event_id=event_id,
            user_id=viewer.user_id,
            link_id=link.link_id,
            message=f"{actor.user_name} shared a link with you",
        )
    )
    if not getattr(viewer, "link_share_email_enabled", True):
        return None
    return create_email_job(
        db,
        viewer.email,
        f"A short link was shared with you: {link.title or link.alias}",
        (
            f"{actor.user_name} shared the short link "
            f"{link.title or link.alias} with you.\n"
            f"Alias: {link.alias}\n"
        ),
        priority=5,
        dedupe_key=f"share:{event_id}",
    )
