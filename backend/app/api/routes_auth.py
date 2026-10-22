from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.auth import get_current_user
from ..core.db import get_db
from ..core.security import hash_password, verify_password
from ..models.user import User
from ..schemas.auth import ChangePasswordRequest, LoginRequest, TokenResponse
from ..schemas.users import UserResponse
from ..services.user_audit_service import record_user_event
from ..services.auth_service import AuthService, AuthenticationError


router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    try:
        return AuthService(db).login(payload.username, payload.password)
    except AuthenticationError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc


@router.get("/me", response_model=UserResponse)
def get_me(current_user: User = Depends(get_current_user)) -> User:
    return current_user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout() -> None:
    return None


@router.post("/change-password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(
    payload: ChangePasswordRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    current_user = db.scalar(select(User).where(User.id == current_user.id).with_for_update()
                             .execution_options(populate_existing=True))
    if current_user is None or current_user.deleted_at is not None or not current_user.is_active:
        raise HTTPException(status_code=401, detail="Could not validate credentials.")
    if current_user.auth_source != "local" or not current_user.password_hash:
        raise HTTPException(status_code=400, detail="Microsoft 账号不能修改本地密码。")
    if not verify_password(payload.current_password, current_user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect.")
    current_user.password_hash = hash_password(payload.new_password)
    record_user_event(db, action="password_changed", actor=current_user, target=current_user)
    db.commit()
