from fastapi import APIRouter, Depends, HTTPException
from src.auth.login import create_access_token, verify_pass
from fastapi.security import OAuth2PasswordRequestForm
from src.auth.database import User, get_db
from sqlalchemy.orm import Session
from sqlalchemy import select

router = APIRouter(prefix="/login", tags=["login"])

@router.post("")
def login(
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: Session = Depends(get_db),
):
    user = db.scalar(select(User).where(User.email == form_data.username))
    authentication = user.authentication if user else None
    if (
        user is None
        or not user.is_active
        or authentication is None
        or not verify_pass(authentication.hashed_pass, form_data.password)
    ):
        raise HTTPException(
            status_code=401,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = create_access_token({"sub": str(user.user_id)})
    return {"access_token": access_token, "token_type": "bearer"}