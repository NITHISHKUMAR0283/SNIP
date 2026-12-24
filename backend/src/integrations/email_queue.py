import os
from functools import partial
from uuid import uuid4

from anyio.from_thread import run as run_async
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db import EmailJob
from src.integrations.email import encrypt_email_body
from src.integrations.task_queue import TaskQueue


EMAIL_QUEUE_NAME = os.getenv("EMAIL_QUEUE_NAME", "email.send")
EMAIL_DLQ_NAME = os.getenv("EMAIL_DLQ_NAME", "email.dlq")
EMAIL_MAX_PRIORITY = 10
EMAIL_HIGH_PRIORITY = 9


def _retry_delays() -> tuple[int, int, int]:
    raw_delays = os.getenv("EMAIL_RETRY_DELAYS_SECONDS", "10,60,600")
    try:
        delays = tuple(int(value.strip()) for value in raw_delays.split(","))
    except ValueError as exc:
        raise RuntimeError("EMAIL_RETRY_DELAYS_SECONDS must contain integers") from exc
    if len(delays) != 3 or any(delay < 1 for delay in delays):
        raise RuntimeError(
            "EMAIL_RETRY_DELAYS_SECONDS must contain three positive integers"
        )
    return delays


EMAIL_RETRY_DELAYS_SECONDS = _retry_delays()
email_queue = TaskQueue.from_environment(
    queue_name=EMAIL_QUEUE_NAME,
    dead_letter_queue=EMAIL_DLQ_NAME,
    queue_arguments={"x-max-priority": EMAIL_MAX_PRIORITY},
    dead_letter_queue_arguments={"x-max-priority": EMAIL_MAX_PRIORITY},
)
email_retry_queues = {
    attempt: TaskQueue.from_environment(
        queue_name=f"email.retry.{delay}s",
        queue_arguments={
            "x-message-ttl": delay * 1000,
            "x-dead-letter-exchange": "",
            "x-dead-letter-routing-key": EMAIL_QUEUE_NAME,
            "x-max-priority": EMAIL_MAX_PRIORITY,
        },
    )
    for attempt, delay in enumerate(EMAIL_RETRY_DELAYS_SECONDS, start=1)
}


def create_email_job(
    db: Session,
    recipient: str,
    subject: str,
    body: str,
    *,
    priority: int = 5,
    dedupe_key: str | None = None,
) -> EmailJob:
    if not 0 <= priority <= 10:
        raise ValueError("Email priority must be between zero and ten")
    if dedupe_key is not None:
        existing = db.scalar(
            select(EmailJob).where(EmailJob.dedupe_key == dedupe_key)
        )
        if existing is not None:
            return existing
    job = EmailJob(
        job_id=str(uuid4()),
        dedupe_key=dedupe_key,
        recipient=recipient,
        subject=subject,
        body=encrypt_email_body(body),
        priority=priority,
    )
    db.add(job)
    db.flush()
    return job


def publish_email_job(job: EmailJob) -> None:
    run_async(
        partial(
            email_queue.publish_payload,
            {"job_id": job.job_id},
            message_id=job.job_id,
            priority=job.priority,
        )
    )


async def publish_email_retry(job: EmailJob, attempt: int) -> None:
    retry_queue = email_retry_queues[attempt]
    await retry_queue.publish_payload(
        {"job_id": job.job_id},
        message_id=job.job_id,
        headers={"x-attempt": attempt},
        priority=job.priority,
    )


async def close_email_queues() -> None:
    import asyncio

    await asyncio.gather(
        email_queue.close(),
        *(queue.close() for queue in email_retry_queues.values()),
    )
