import logging

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from src.db import get_db
from src.features.admin.router import _create_admin
from src.features.admin.schemas import AdminCreate, AdminResponse

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)


@router.post(
    "/signup",
    response_model=AdminResponse,
    status_code=status.HTTP_201_CREATED,
)
def signup(admin_data: AdminCreate, db: Session = Depends(get_db)):
    logger.info("Handling POST /auth/signup")
    return _create_admin(admin_data, db)
