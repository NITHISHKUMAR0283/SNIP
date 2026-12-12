from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..auth.database import Role, User, UserStatus, get_db
from ..auth.dependencies import require_admin
from ..auth.login import generate_temporary_password, hash_pass
from ..schemas.users import UserCreate, UserCreateResponse, UserResponse, UserUpdate

router = APIRouter(prefix="/users", tags=["users"])


@router.post("", response_model=UserCreateResponse, status_code=status.HTTP_201_CREATED)
def create_user(
    user_data: UserCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    if user_data.tenant_id != admin.tenant_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can only create users in your tenant",
        )

    role = db.scalar(
        select(Role).where(
            Role.role_id == user_data.role_id,
            Role.tenant_id == admin.tenant_id,
        )
    )
    if role is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Role not found for this tenant",
        )
    if role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The admin role is reserved for tenant setup",
        )

    user_email = user_data.email.strip()
    existing_user = db.scalar(select(User).where(User.email == user_email))
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already in use",
        )

    temporary_password = generate_temporary_password()
    new_user = User(
        user_name=user_data.user_name.strip(),
        email=user_email,
        tenant_id=admin.tenant_id,
        role_id=role.role_id,
        hashed_pass=hash_pass(temporary_password),
        must_change_password=True,
        status=UserStatus.INVITED.value,
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return {
        **UserResponse.model_validate(new_user).model_dump(),
        "temporary_password": temporary_password,
    }


@router.post(
    "/{user_id}/resend-temporary-password",
    response_model=UserCreateResponse,
)
def resend_temporary_password(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = _get_tenant_user(db, user_id, admin.tenant_id)
    if user.role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The tenant admin account cannot be re-invited here",
        )
    if (
        user.status != UserStatus.INVITED.value
        or not user.is_active
        or not user.must_change_password
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only pending invitations can receive a new temporary password",
        )

    temporary_password = generate_temporary_password()
    user.hashed_pass = hash_pass(temporary_password)
    db.commit()
    db.refresh(user)
    return {
        **UserResponse.model_validate(user).model_dump(),
        "temporary_password": temporary_password,
    }


@router.post(
    "/{user_id}/revoke-invitation",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_invitation(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = _get_tenant_user(db, user_id, admin.tenant_id)
    if user.role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The tenant admin account cannot be revoked here",
        )
    if (
        user.status != UserStatus.INVITED.value
        or not user.must_change_password
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only pending invitations can be revoked",
        )

    user.status = UserStatus.REVOKED.value
    user.is_active = False
    user.disabled_reason = "Invitation revoked by tenant admin"
    db.commit()


@router.get("", response_model=list[UserResponse])
def get_users(
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    return db.scalars(
        select(User)
        .where(User.tenant_id == admin.tenant_id)
        .order_by(User.user_id)
    ).all()


def _get_tenant_user(db: Session, user_id: int, tenant_id: int) -> User:
    user = db.scalar(
        select(User).where(
            User.user_id == user_id,
            User.tenant_id == tenant_id,
        )
    )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return user


@router.get("/{user_id}", response_model=UserResponse)
def find_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    return _get_tenant_user(db, user_id, admin.tenant_id)


@router.put("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: int,
    user_data: UserUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = _get_tenant_user(db, user_id, admin.tenant_id)
    if user.role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The tenant admin account cannot be changed here",
        )

    role = db.scalar(
        select(Role).where(
            Role.role_id == user_data.role_id,
            Role.tenant_id == admin.tenant_id,
        )
    )
    if role is None or role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Choose a non-admin role from your tenant",
        )

    user_email = user_data.email.strip()
    existing_user = db.scalar(
        select(User).where(
            User.email == user_email,
            User.user_id != user_id,
        )
    )
    if existing_user is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already in use",
        )

    user.user_name = user_data.user_name.strip()
    user.email = user_email
    user.role_id = role.role_id
    db.commit()
    db.refresh(user)
    return user


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = _get_tenant_user(db, user_id, admin.tenant_id)
    if user.role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The tenant admin account cannot be deactivated here",
        )

    user.is_active = False
    user.status = UserStatus.DISABLED.value
    user.disabled_reason = "Deactivated by tenant admin"
    db.commit()


@router.post("/{user_id}/enable", response_model=UserResponse)
def enable_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = _get_tenant_user(db, user_id, admin.tenant_id)
    if user.role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The tenant admin account cannot be changed here",
        )
    if user.status != UserStatus.DISABLED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only disabled users can be enabled",
        )

    user.status = UserStatus.ACTIVE.value
    user.is_active = True
    user.disabled_reason = None
    db.commit()
    db.refresh(user)
    return user
