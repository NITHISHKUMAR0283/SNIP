from pydantic import BaseModel, Field


class DemoTaskRequest(BaseModel):
    description: str = Field(min_length=1, max_length=500)


class DemoTaskResponse(BaseModel):
    task_id: str
    status: str = "queued"
