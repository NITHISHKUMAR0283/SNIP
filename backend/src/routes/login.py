from fastapi import APIRouter, Depends, HTTPException, status
from src.auth.login import (
    create_access_token,
    create_password_change_token,
    get_password_change_user,
    hash_pass,
    verify_pass,
)
from fastapi.security import OAuth2PasswordRequestForm
from src.auth.database import User, get_db
from sqlalchemy.orm import Session
from sqlalchemy import select
from src.schemas.users import PasswordChangeRequest

router = APIRouter(prefix="/login", tags=["login"])


@router.post("")
def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    user = db.scalar(select(User).where(User.email == form_data.username))
    if (
        user is None
        or not user.is_active
        or not verify_pass(user.hashed_pass, form_data.password)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if user.must_change_password:
        return {
            "requires_password_change": True,
            "password_change_token": create_password_change_token(user.user_id),
            "token_type": "bearer",
        }

    access_token = create_access_token({"sub": str(user.user_id)})
    return {
        "access_token": access_token,
        "requires_password_change": False,
        "token_type": "bearer",
    }


@router.post("/change-password")
def change_password(
    password_data: PasswordChangeRequest,
    user: User = Depends(get_password_change_user),
    db: Session = Depends(get_db),
):
    if verify_pass(user.hashed_pass, password_data.new_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Choose a password different from your temporary password",
        )

    user.hashed_pass = hash_pass(password_data.new_password)
    user.must_change_password = False
    db.commit()
    return {
        "access_token": create_access_token({"sub": str(user.user_id)}),
        "token_type": "bearer",
    }