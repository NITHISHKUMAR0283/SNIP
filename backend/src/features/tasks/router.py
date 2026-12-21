import logging

from fastapi import APIRouter, Depends, HTTPException, status

from src.features.auth.security import get_curr_user
from src.integrations.task_queue import QueueUnavailableError, task_queue
from .schemas import DemoTaskRequest, DemoTaskResponse

router = APIRouter(
    prefix="/tasks",
    tags=["tasks"],
    dependencies=[Depends(get_curr_user)],
)
logger = logging.getLogger(__name__)


@router.post(
    "/demo",
    response_model=DemoTaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def enqueue_demo_task(
    task: DemoTaskRequest,
) -> DemoTaskResponse:
    logger.info("Handling POST /tasks/demo")
    try:
        task_id = await task_queue.publish(task.description)
    except QueueUnavailableError as exc:
        logger.exception("Could not enqueue demo task")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Task queue is temporarily unavailable",
        ) from exc

    logger.info("Enqueued demo task task_id=%s", task_id)
    return DemoTaskResponse(task_id=task_id)
