from fastapi import APIRouter, Depends, HTTPException
from ..auth.database import User,get_db
from ..schemas.users import UserCreate,UserResponse
from sqlalchemy.orm import Session
from sqlalchemy import select

router = APIRouter(prefix = "/quardinators",tags =["quardinators"])

@router.post("",response_model=UserResponse,status_code=200)
def create_user(user:UserCreate , db:Session=Depends(get_db)):

    new_user = User(user_name = user.user_name, email = user.user_email,tenant_id = user.tenant_id , role_id = user.role_id)

    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return new_user

@router.get("/{user_id}",response_model = UserResponse , status_code = 200)
def findUser(user_id:int , db:Session=Depends(get_db)):
    user = db.scalar(select(User).where(User.user_id == user_id))
    if not user:
        raise HTTPException(status_code = 404 , detail = "User not found ")

    return user

