import logging
import os
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.db import Report, User, Workspace, get_db
from src.features.auth.security import get_curr_user
from src.features.workspaces.router import _get_membership, _get_workspace
from src.integrations.report_queue import (
    report_queue,
)
from src.integrations.task_queue import QueueUnavailableError
from .schemas import ReportCreate, ReportDownloadResponse, ReportResponse

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/reports", tags=["reports"])
REPORT_WORKER_FAILURE_SIMULATION_ENABLED = (
    os.getenv("REPORT_WORKER_FAILURE_SIMULATION_ENABLED", "false").casefold()
    == "true"
)


def _report_response(report: Report) -> ReportResponse:
    return ReportResponse(
        report_id=report.report_id,
        status=report.status,
        created_at=report.created_at,
        expires_at=report.expires_at,
    )


def _get_accessible_report(
    db: Session,
    report_id: str,
    current_user: User,
) -> Report:
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    workspace = db.scalar(
        select(Workspace).where(
            Workspace.workspace_id == report.workspace_id,
            Workspace.tenant_id == current_user.tenant_id,
        )
    )
    if workspace is None:
        raise HTTPException(status_code=404, detail="Report not found")
    membership = _get_membership(db, report.workspace_id, current_user.user_id)
    if membership.role == "viewer":
        raise HTTPException(
            status_code=403,
            detail="Viewers cannot access workspace reports",
        )
    return report


def _is_expired(expires_at: datetime, now: datetime | None = None) -> bool:
    current_time = now or datetime.now(timezone.utc)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    return current_time >= expires_at


@router.post("", response_model=ReportResponse, status_code=status.HTTP_202_ACCEPTED)
async def create_report(
    data: ReportCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
) -> ReportResponse:
    workspace = _get_workspace(db, data.workspace_id, current_user.tenant_id)
    membership = _get_membership(db, workspace.workspace_id, current_user.user_id)
    if membership.role == "viewer":
        raise HTTPException(
            status_code=403,
            detail="Viewers cannot create workspace reports",
        )
    if data.simulate_worker_failure and not REPORT_WORKER_FAILURE_SIMULATION_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Report worker failure simulation is disabled",
        )
    now = datetime.now(timezone.utc)
    report_id = str(uuid4())
    report = Report(
        report_id=report_id,
        workspace_id=workspace.workspace_id,
        requested_by_user_id=current_user.user_id,
        days=data.days,
        expiry_seconds=data.expiry_value * (86400 if data.expiry_unit == "days" else 1),
        status="queued",
        created_at=now,
        expires_at=now + timedelta(
            seconds=data.expiry_value * (86400 if data.expiry_unit == "days" else 1)
        ),
    )
    db.add(report)
    db.commit()
    try:
        await report_queue.publish_payload(
            {
                "report_id": report_id,
                "requested_by_user_id": current_user.user_id,
                "simulate_worker_failure": data.simulate_worker_failure,
            },
            message_id=report_id,
        )
    except QueueUnavailableError as exc:
        report.status = "failed"
        report.error = "Report queue unavailable"
        db.commit()
        logger.exception("Could not enqueue report report_id=%s", report_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Report queue is temporarily unavailable",
        ) from exc
    return _report_response(report)


@router.get("/{report_id}", response_model=ReportResponse)
def get_report(
    report_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
) -> ReportResponse:
    report = _get_accessible_report(db, report_id, current_user)
    return _report_response(report)


@router.get("/{report_id}/download", response_model=ReportDownloadResponse)
def download_report(
    report_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_curr_user),
) -> ReportDownloadResponse:
    report = _get_accessible_report(db, report_id, current_user)
    if _is_expired(report.expires_at):
        raise HTTPException(status_code=410, detail="Report download has expired")
    if report.status != "ready" or (
        report.storage_object_name is None and report.content is None
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Report is not ready for download",
        )
    from minio.error import S3Error
    from src.integrations.report_storage import (
        get_report_presign_client,
        get_report_storage,
    )

    if report.storage_object_name is None and report.content is not None:
        from src.integrations.report_storage import upload_report_csv

        report.storage_object_name = f"reports/{report.workspace_id}/{report.report_id}.csv"
        try:
            upload_report_csv(report.storage_object_name, report.content)
            report.content = None
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.exception("Could not migrate legacy report report_id=%s", report_id)
            raise HTTPException(status_code=503, detail="Report storage is unavailable") from exc

    seconds_remaining = int((report.expires_at - datetime.now(timezone.utc)).total_seconds())
    if seconds_remaining <= 0:
        raise HTTPException(status_code=410, detail="Report download has expired")
    try:
        storage_client, bucket_name = get_report_storage()
        storage_client.stat_object(bucket_name, report.storage_object_name)
        minio_client = get_report_presign_client()
        url = minio_client.presigned_get_object(
            bucket_name,
            report.storage_object_name,
            expires=timedelta(seconds=seconds_remaining),
            response_headers={
                "response-content-disposition": f'attachment; filename="workspace-{report.workspace_id}-report.csv"',
                "response-content-type": "text/csv; charset=utf-8",
            },
        )
    except S3Error as exc:
        logger.exception("Report object is missing from MinIO report_id=%s", report_id)
        raise HTTPException(
            status_code=503,
            detail="The report file is unavailable in MinIO. Generate the report again.",
        ) from exc
    except Exception as exc:
        logger.exception("Could not create report download URL report_id=%s", report_id)
        raise HTTPException(status_code=503, detail="Report storage is unavailable") from exc
    return ReportDownloadResponse(download_url=url, expires_at=report.expires_at)
