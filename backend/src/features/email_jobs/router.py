import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from src.core.permissions import check_role
from src.db import EmailJob, User, get_db
from src.features.auth.security import get_curr_user
from src.integrations.email_queue import publish_email_job
from src.integrations.task_queue import QueueUnavailableError
from .schemas import EmailJobResponse

router = APIRouter(prefix="/email-jobs", tags=["email-jobs"])
logger = logging.getLogger(__name__)


def _email_job_response(job: EmailJob) -> EmailJobResponse:
    return EmailJobResponse(
        job_id=job.job_id,
        status=job.status,
        attempt_count=job.attempt_count,
        created_at=job.created_at,
        updated_at=job.updated_at,
        sent_at=job.sent_at,
        last_error=job.last_error,
    )


@router.get("/{job_id}", response_model=EmailJobResponse)
def get_email_job(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
) -> EmailJobResponse:
    check_role(current_user, db, "admin")
    job = db.get(EmailJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Email job not found")
    return _email_job_response(job)


@router.post("/{job_id}/retry", response_model=EmailJobResponse)
def retry_email_job(
    job_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
) -> EmailJobResponse:
    check_role(current_user, db, "admin")
    job = db.get(EmailJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Email job not found")
    if job.status in {"sent", "sending", "retrying"}:
        return _email_job_response(job)
    if job.status == "failed":
        job.status = "queued"
        job.retry_count = 0
        job.last_error = None
        job.sent_at = None
        db.commit()
        db.refresh(job)
    try:
        publish_email_job(job)
    except QueueUnavailableError as exc:
        logger.exception("Could not enqueue manual email retry job_id=%s", job_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Email queue is temporarily unavailable",
        ) from exc
    return _email_job_response(job)
