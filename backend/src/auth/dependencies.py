from fastapi import Depends, HTTPException, status
from src.auth.database import User
from src.auth.login import get_curr_user


def require_admin(current_user: User = Depends(get_curr_user)) -> User:
    if (
        current_user.role is None
        or current_user.role.role_name.casefold() != "admin"
        or current_user.role.tenant_id != current_user.tenant_id
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tenant admin access required",
        )
    return current_user
