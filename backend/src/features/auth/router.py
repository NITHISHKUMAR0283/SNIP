from fastapi import APIRouter

from .login_router import router as login_router
from .signup_router import router as signup_router

router = APIRouter()
router.include_router(login_router)
router.include_router(signup_router)
