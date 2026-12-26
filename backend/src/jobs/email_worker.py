import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import TypedDict

from aio_pika.abc import AbstractIncomingMessage

from src.db import EmailJob, EmailLog, worker_session
from src.integrations.email import (
    EmailDeliveryError,
    decrypt_email_body,
    send_email_message,
)
from src.integrations.email_queue import (
    EMAIL_DLQ_NAME,
    EMAIL_MAX_PRIORITY,
    EMAIL_QUEUE_NAME,
    EMAIL_RETRY_DELAYS_SECONDS,
    email_queue,
    email_retry_queues,
)
from src.integrations.task_queue import QueueUnavailableError, TaskQueue
from src.jobs.failure_simulation import worker_failure_simulation_enabled

logger = logging.getLogger(__name__)
QUEUE_RETRY_SECONDS = 5


class EmailAttempt(TypedDict):
    job_id: str
    recipient: str
    subject: str
    body: str
    priority: int
    attempt_number: int
    retries_so_far: int


def _parse_email_message(message: AbstractIncomingMessage) -> tuple[str, int]:
    payload = json.loads(message.body)
    if not isinstance(payload, dict):
        raise ValueError("Email task must be an object")
    job_id = payload["job_id"]
    if not isinstance(job_id, str) or not job_id:
        raise ValueError("job_id must be a non-empty string")
    try:
        previous_attempts = int((message.headers or {}).get("x-attempt", 0))
    except (TypeError, ValueError) as exc:
        raise ValueError("x-attempt must be an integer") from exc
    if not 0 <= previous_attempts <= len(EMAIL_RETRY_DELAYS_SECONDS):
        raise ValueError("x-attempt is outside the configured retry range")
    return job_id, previous_attempts


def _begin_email_attempt(
    job_id: str,
    previous_attempts: int,
) -> EmailAttempt | None:
    with worker_session() as db:
        job = db.get(EmailJob, job_id)
        if job is None or job.status in {"sent", "failed"}:
            return None
        if previous_attempts < job.retry_count and job.status == "retrying":
            return None

        attempt_number = job.attempt_count + 1
        job.status = "sending"
        job.attempt_count = attempt_number
        db.commit()
        return {
            "job_id": job.job_id,
            "recipient": job.recipient,
            "subject": job.subject,
            "body": job.body,
            "priority": job.priority,
            "attempt_number": attempt_number,
            "retries_so_far": previous_attempts,
        }


def _record_email_success(attempt: EmailAttempt) -> None:
    with worker_session() as db:
        job = db.get(EmailJob, attempt["job_id"])
        if job is None:
            raise RuntimeError("Email job disappeared during delivery")
        now = datetime.now(timezone.utc)
        job.status = "sent"
        job.sent_at = now
        job.last_error = None
        db.add(
            EmailLog(
                job_id=job.job_id,
                attempt_number=attempt["attempt_number"],
                attempted_at=now,
                succeeded=True,
            )
        )
        db.commit()


def _record_email_failure(
    attempt: EmailAttempt,
    error: Exception,
) -> int | None:
    retry_number = attempt["retries_so_far"] + 1
    will_retry = retry_number <= len(EMAIL_RETRY_DELAYS_SECONDS)
    with worker_session() as db:
        job = db.get(EmailJob, attempt["job_id"])
        if job is None:
            raise RuntimeError("Email job disappeared during delivery")
        job.status = "retrying" if will_retry else "failed"
        if will_retry:
            job.retry_count = retry_number
        job.last_error = type(error).__name__
        db.add(
            EmailLog(
                job_id=job.job_id,
                attempt_number=attempt["attempt_number"],
                attempted_at=datetime.now(timezone.utc),
                succeeded=False,
                error=type(error).__name__,
            )
        )
        db.commit()
    return retry_number if will_retry else None


def _set_email_job_queued(job_id: str) -> None:
    with worker_session() as db:
        job = db.get(EmailJob, job_id)
        if job is not None and job.status == "retrying":
            job.status = "queued"
            db.commit()


async def process_email_message(message: AbstractIncomingMessage) -> None:
    try:
        job_id, previous_attempts = _parse_email_message(message)
    except (KeyError, TypeError, UnicodeDecodeError, ValueError) as exc:
        logger.warning(
            "Rejecting malformed email task message_id=%s error=%s",
            message.message_id,
            type(exc).__name__,
        )
        await message.reject(requeue=False)
        return

    attempt = await asyncio.to_thread(_begin_email_attempt, job_id, previous_attempts)
    if attempt is None:
        await message.ack()
        return

    try:
        if worker_failure_simulation_enabled():
            raise EmailDeliveryError("Simulated email worker failure")
        await asyncio.to_thread(
            send_email_message,
            attempt["recipient"],
            attempt["subject"],
            decrypt_email_body(attempt["body"]),
        )
    except EmailDeliveryError as exc:
        retry_number = await asyncio.to_thread(_record_email_failure, attempt, exc)
        will_retry = retry_number is not None
        logger.warning(
            "Email delivery failed job_id=%s attempt=%s retry=%s",
            job_id,
            attempt["attempt_number"],
            will_retry,
        )
        if not will_retry:
            await message.reject(requeue=False)
            return
        try:
            retry_queue = email_retry_queues[retry_number]
            await retry_queue.publish_payload(
                {"job_id": job_id},
                message_id=job_id,
                headers={"x-attempt": retry_number},
                priority=attempt["priority"],
            )
        except QueueUnavailableError:
            await asyncio.to_thread(_set_email_job_queued, job_id)
            logger.exception("Could not schedule email retry job_id=%s", job_id)
            await message.reject(requeue=True)
            return
    else:
        await asyncio.to_thread(_record_email_success, attempt)
    await message.ack()


async def run_worker(queue: TaskQueue) -> None:
    while True:
        try:
            await asyncio.gather(
                *(retry_queue.connect() for retry_queue in email_retry_queues.values())
            )
            await queue.consume(process_email_message)
            logger.info("Email worker is listening")
            await asyncio.Future()
        except asyncio.CancelledError:
            raise
        except QueueUnavailableError:
            logger.exception(
                "Email queue unavailable; retrying in %s seconds",
                QUEUE_RETRY_SECONDS,
            )
            await asyncio.sleep(QUEUE_RETRY_SECONDS)


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=True,
    )
    logger.info("Starting email worker queue=%s", EMAIL_QUEUE_NAME)
    queue = TaskQueue.from_environment(
        prefetch_count=1,
        queue_name=EMAIL_QUEUE_NAME,
        dead_letter_queue=EMAIL_DLQ_NAME,
        queue_arguments={"x-max-priority": EMAIL_MAX_PRIORITY},
        dead_letter_queue_arguments={"x-max-priority": EMAIL_MAX_PRIORITY},
    )
    try:
        await run_worker(queue)
    finally:
        await queue.close()
        await asyncio.gather(
            email_queue.close(),
            *(retry_queue.close() for retry_queue in email_retry_queues.values()),
        )


if __name__ == "__main__":
    asyncio.run(main())
