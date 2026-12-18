from datetime import datetime, timezone
import hashlib
import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.core.permissions import check_role
from src.db import PasswordSetupLink, Role, User, UserStatus, get_db
from src.features.auth.security import (
    PASSWORD_SETUP_LINK_EXPIRY,
    generate_temporary_password,
    get_curr_user,
    hash_pass,
)
from src.features.users.schemas import UserCreate, UserCreateResponse, UserResponse, UserUpdate
from src.integrations.email import EmailDeliveryError, send_password_setup_link

router = APIRouter(prefix="/users", tags=["users"])
logger = logging.getLogger(__name__)


@router.post("", response_model=UserCreateResponse, status_code=status.HTTP_201_CREATED)
def create_user(
    user_data: UserCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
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
    setup_link_sent = user_data.delivery_method == "setup_link"
    setup_invitation = None
    now = datetime.now(timezone.utc)
    if setup_link_sent:
        db.flush()
        setup_token = secrets.token_urlsafe(32)
        setup_link = PasswordSetupLink(
            user_id=new_user.user_id,
            token_hash=hashlib.sha256(setup_token.encode("utf-8")).hexdigest(),
            expires_at=now + PASSWORD_SETUP_LINK_EXPIRY,
        )
        db.add(setup_link)
        setup_invitation = (setup_token, setup_link)
    db.commit()
    db.refresh(new_user)

    if setup_invitation is not None:
        setup_token, setup_link = setup_invitation
        try:
            send_password_setup_link(new_user.email, setup_token)
        except EmailDeliveryError as exc:
            logger.exception("Password setup email delivery failed")
            setup_link.consumed_at = now
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "The account was created, but the setup email could not be sent. "
                    "Use People to resend a setup link or generate a temporary password."
                ),
            ) from exc

    return {
        **UserResponse.model_validate(new_user).model_dump(),
        "temporary_password": (
            temporary_password
            if user_data.delivery_method == "temporary_password"
            else None
        ),
        "setup_link_sent": setup_link_sent,
    }


@router.post(
    "/{user_id}/resend-temporary-password",
    response_model=UserCreateResponse,
)
def resend_temporary_password(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
    user = _get_tenant_user(db, user_id, admin.tenant_id, lock=True)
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
    _consume_setup_links(db, user.user_id, datetime.now(timezone.utc))
    user.hashed_pass = hash_pass(temporary_password)
    db.commit()
    db.refresh(user)
    return {
        **UserResponse.model_validate(user).model_dump(),
        "temporary_password": temporary_password,
    }


@router.post("/{user_id}/resend-setup-link", status_code=status.HTTP_202_ACCEPTED)
def resend_setup_link(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
    user = _get_tenant_user(db, user_id, admin.tenant_id, lock=True)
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
            detail="Only pending invitations can receive a setup link",
        )

    now = datetime.now(timezone.utc)
    _consume_setup_links(db, user.user_id, now)
    user.hashed_pass = hash_pass(generate_temporary_password())
    token = secrets.token_urlsafe(32)
    setup_link = PasswordSetupLink(
        user_id=user.user_id,
        token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
        expires_at=now + PASSWORD_SETUP_LINK_EXPIRY,
    )
    db.add(setup_link)
    db.commit()

    try:
        send_password_setup_link(user.email, token)
    except EmailDeliveryError as exc:
        logger.exception("Password setup email delivery failed")
        setup_link.consumed_at = now
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Could not send the setup email. Try again later.",
        ) from exc

    return {"detail": "A new setup link was sent to the user."}


@router.post(
    "/{user_id}/revoke-invitation",
    status_code=status.HTTP_204_NO_CONTENT,
)
def revoke_invitation(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
    user = _get_tenant_user(db, user_id, admin.tenant_id)
    if user.role.role_name.casefold() == "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The tenant admin account cannot be revoked here",
        )
    if user.status != UserStatus.INVITED.value or not user.must_change_password:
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
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
    return db.scalars(
        select(User).where(User.tenant_id == admin.tenant_id).order_by(User.user_id)
    ).all()


def _get_tenant_user(
    db: Session,
    user_id: int,
    tenant_id: int,
    *,
    lock: bool = False,
) -> User:
    statement = select(User).where(
        User.user_id == user_id,
        User.tenant_id == tenant_id,
    )
    if lock:
        statement = statement.with_for_update()
    user = db.scalar(statement)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )
    return user


def _consume_setup_links(db: Session, user_id: int, now: datetime) -> None:
    links = db.scalars(
        select(PasswordSetupLink)
        .where(
            PasswordSetupLink.user_id == user_id,
            PasswordSetupLink.consumed_at.is_(None),
            PasswordSetupLink.replaced_at.is_(None),
        )
        .with_for_update()
    ).all()
    for link in links:
        link.replaced_at = now


@router.get("/{user_id}", response_model=UserResponse)
def find_user(
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
    return _get_tenant_user(db, user_id, admin.tenant_id)


@router.put("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: int,
    user_data: UserUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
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
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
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
    admin: User = Depends(get_curr_user),
):
    check_role(admin, db, "admin")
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
