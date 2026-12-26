"""Republish one AC19 share email job to demonstrate idempotent processing.

Create a real share first, then pass its share_id here. Every queue message
uses the existing email job's job_id, so the email worker processes the job
once and acknowledges later copies after the job is sent.
"""

import argparse
import asyncio

from sqlalchemy import select, func

from src.db import EmailJob, LinkActivity, LinkShare, Notification, SessionLocal
from src.integrations.email_queue import EMAIL_QUEUE_NAME, email_queue


async def publish_duplicate_share_emails(share_id: int | None, count: int) -> int:
    with SessionLocal() as db:
        if share_id is None:
            share = db.scalar(
                select(LinkShare)
                .join(
                    EmailJob,
                    EmailJob.dedupe_key == "share:" + LinkShare.event_id,
                )
                .where(LinkShare.event_id.is_not(None))
                .order_by(LinkShare.created_at.desc(), LinkShare.share_id.desc())
                .limit(1)
            )
            if share is None:
                raise ValueError(
                    "No share with an email job was found. Create a share with "
                    "a Viewer whose share emails are enabled, then retry."
                )
            share_id = share.share_id
        else:
            share = db.get(LinkShare, share_id)
        if share is None:
            raise ValueError(f"Share {share_id} was not found")
        if not share.event_id:
            raise ValueError(f"Share {share_id} has no AC19 event_id")

        event_id = share.event_id
        job = db.scalar(
            select(EmailJob).where(EmailJob.dedupe_key == f"share:{event_id}")
        )
        if job is None:
            raise ValueError(
                "No email job exists for this share. Check that the Viewer has "
                "share emails enabled and that the initial share succeeded."
            )

        job_id = job.job_id
        priority = job.priority
        notification_count = db.scalar(
            select(func.count(Notification.notification_id)).where(
                Notification.event_id == event_id
            )
        ) or 0
        audit_count = db.scalar(
            select(func.count(LinkActivity.activity_id)).where(
                LinkActivity.event_id == event_id,
                LinkActivity.action == "shared",
            )
        ) or 0
        initial_status = job.status
        initial_attempts = job.attempt_count

    try:
        for sequence in range(count):
            await email_queue.publish_payload(
                {"job_id": job_id}, message_id=job_id, priority=priority
            )
            print(f"Published duplicate {sequence + 1}/{count}")
    finally:
        await email_queue.close()

    print(f"AC19 published_messages={count}")
    print(f"queue={EMAIL_QUEUE_NAME}")
    print(f"share_id={share_id}")
    print(f"shared_event_id={event_id}")
    print(f"email_job_id={job_id}")
    print(f"before: notifications={notification_count}, shared_audit_rows={audit_count}")
    print(f"before: email_status={initial_status}, attempt_count={initial_attempts}")
    print("After the email worker drains the queue, inspect this job in email_jobs and email_log.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Republish one existing AC19 share email job several times."
    )
    parser.add_argument(
        "--share-id", type=int, default=None,
        help="Specific share to replay; defaults to the newest share with an email job",
    )
    parser.add_argument(
        "--count", type=int, default=10,
        help="Number of copies of the same email job to publish (default: 10)",
    )
    args = parser.parse_args()
    if args.share_id is not None and args.share_id < 1:
        parser.error("--share-id must be positive")
    if args.count < 1:
        parser.error("--count must be positive")

    try:
        return asyncio.run(publish_duplicate_share_emails(args.share_id, args.count))
    except Exception as exc:
        print(f"AC19 replay failed: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
