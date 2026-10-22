from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from uuid import uuid4

from ..core.auth import require_admin
from ..core.db import get_db
from ..models.user import User
from ..models.microsoft_auth import MicrosoftIdentity
from ..schemas.users import AdminUserResponse, MicrosoftUserCreateRequest
from ..schemas.users import PasswordResetRequest, UserCreateRequest, UserResponse, UserUpdateRequest
from ..services.user_audit_service import record_user_event
from ..services.user_service import (
    InvalidUserRoleError,
    UserAlreadyExistsError,
    UserNotFoundError,
    UserService,
)


router = APIRouter(prefix="/api/admin/users", tags=["admin-users"])


@router.get("", response_model=list[AdminUserResponse])
def list_users(
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[AdminUserResponse]:
    identities = {identity.user_id: identity for identity in db.scalars(select(MicrosoftIdentity))}
    result = []
    for user in UserService(db).list_users():
        item = AdminUserResponse.model_validate(user)
        if identity := identities.get(user.id):
            item.tenant_id, item.object_id = identity.tenant_id, identity.object_id
        result.append(item)
    return result


@router.post("/microsoft", response_model=AdminUserResponse, status_code=201)
def create_microsoft_user(payload: MicrosoftUserCreateRequest, current_user: User = Depends(require_admin),
                          db: Session = Depends(get_db)):
    user = User(username="ms_" + uuid4().hex, display_name=payload.display_name.strip(),
                password_hash=None, auth_source="microsoft", role=payload.role, is_active=payload.is_active)
    try:
        db.add(user)
        db.flush()
        db.add(MicrosoftIdentity(user_id=user.id, tenant_id=str(payload.tenant_id), object_id=str(payload.object_id)))
        record_user_event(db, action="user_created", actor=current_user, target=user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="该 Microsoft 身份已存在。") from exc
    result = AdminUserResponse.model_validate(user)
    result.tenant_id, result.object_id = str(payload.tenant_id), str(payload.object_id)
    return result


@router.post("", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> User:
    try:
        return UserService(db).create_user(payload, actor=current_user)
    except UserAlreadyExistsError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except InvalidUserRoleError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.patch("/{user_id}", response_model=UserResponse)
def update_user(
    user_id: int,
    payload: UserUpdateRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> User:
    try:
        return UserService(db).update_user(user_id, payload)
    except UserNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidUserRoleError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/{user_id}/reset-password", response_model=UserResponse)
def reset_password(
    user_id: int,
    payload: PasswordResetRequest,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> User:
    try:
        return UserService(db).reset_password(user_id, payload.new_password, actor=current_user)
    except InvalidUserRoleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except UserNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: int,
    current_user: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> None:
    if current_user.id == user_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot delete your own user.")
    try:
        UserService(db).delete_user(user_id, actor=current_user)
    except UserNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
