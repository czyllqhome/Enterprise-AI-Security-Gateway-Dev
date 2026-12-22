from datetime import UTC, datetime
from typing import get_args

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..core.security import hash_password
from ..models.user import User
from ..models.microsoft_auth import MicrosoftIdentity, MicrosoftAuthTransaction
from .user_audit_service import record_user_event
from ..schemas.users import UserCreateRequest, UserRole, UserUpdateRequest


class UserAlreadyExistsError(Exception):
    pass


class UserNotFoundError(Exception):
    pass


class InvalidUserRoleError(Exception):
    pass


class UserService:
    VALID_ROLES = frozenset(get_args(UserRole))

    def __init__(self, db: Session):
        self.db = db

    def list_users(self) -> list[User]:
        return list(self.db.scalars(select(User).where(User.deleted_at.is_(None)).order_by(User.username)).all())

    def get_user(self, user_id: int) -> User:
        user = self.db.scalar(select(User).where(User.id == user_id).with_for_update()
                              .execution_options(populate_existing=True))
        if user is None or user.deleted_at is not None:
            raise UserNotFoundError(f"User {user_id} was not found.")
        return user

    def get_by_username(self, username: str) -> User | None:
        return self.db.scalar(select(User).where(User.username == username.strip()))

    def create_user(self, payload: UserCreateRequest, actor: User | None = None) -> User:
        username = payload.username.strip()
        if username.lower().startswith("ms_"):
            raise InvalidUserRoleError("ms_ 是 Microsoft 账号保留前缀。")
        self._validate_role(payload.role)
        if self.get_by_username(username) is not None:
            raise UserAlreadyExistsError(f"User '{username}' already exists.")
        user = User(
            username=username,
            password_hash=hash_password(payload.password),
            display_name=(payload.display_name or username).strip(),
            role=payload.role,
            is_active=payload.is_active,
        )
        self.db.add(user)
        self.db.flush()
        record_user_event(self.db, action="user_created", actor=actor, target=user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def update_user(self, user_id: int, payload: UserUpdateRequest) -> User:
        user = self.get_user(user_id)
        if payload.role is not None:
            self._validate_role(payload.role)
            user.role = payload.role
        if payload.display_name is not None:
            user.display_name = payload.display_name.strip() or user.username
        if payload.is_active is not None:
            user.is_active = payload.is_active
        self.db.commit()
        self.db.refresh(user)
        return user

    def reset_password(self, user_id: int, new_password: str, actor: User | None = None) -> User:
        user = self.get_user(user_id)
        if user.auth_source != "local":
            raise InvalidUserRoleError("Microsoft 账号不能重置本地密码。")
        user.password_hash = hash_password(new_password)
        record_user_event(self.db, action="password_reset", actor=actor, target=user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def delete_user(self, user_id: int, actor: User | None = None) -> None:
        user = self.get_user(user_id)
        user.deleted_at = datetime.now(UTC)
        user.is_active = False
        user.password_hash = None
        self.db.execute(delete(MicrosoftIdentity).where(MicrosoftIdentity.user_id == user.id))
        self.db.execute(delete(MicrosoftAuthTransaction).where(MicrosoftAuthTransaction.user_id == user.id))
        record_user_event(self.db, action="user_deleted", actor=actor, target=user)
        self.db.commit()

    def mark_login(self, user: User) -> None:
        user.last_login_at = datetime.utcnow()
        self.db.commit()

    def _validate_role(self, role: str) -> None:
        if role not in self.VALID_ROLES:
            raise InvalidUserRoleError(f"Unsupported user role: {role}")
