import os

from src.integrations.task_queue import TaskQueue

CLICK_QUEUE_NAME = os.getenv("CLICK_QUEUE_NAME", "clicks.write")
click_queue = TaskQueue.from_environment(
    queue_name=CLICK_QUEUE_NAME,
)
