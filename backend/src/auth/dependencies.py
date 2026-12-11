from fastapi import Depends, HTTPException, status
from src.auth.login import get_curr_user as get_current_user


def require_permission(required_permission: str):
    def permission_checker(current_user=Depends(get_current_user)):
        
        user_permissions = [p.name for p in current_user.role.permissions]

        if required_permission not in user_permissions:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission: {required_permission}",
            )
        return current_user

    return permission_checker
