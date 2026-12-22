from datetime import UTC, datetime
from sqlalchemy import select
from sqlalchemy.orm import Session
from .user_audit_service import record_user_event, record_login_failure

from ..core.config import get_settings
from ..core.security import create_access_token, hash_password, verify_password
from ..models.user import User
from ..schemas.auth import TokenResponse
from .user_service import UserService


class AuthenticationError(Exception):
    pass


class AuthService:
    def __init__(self, db: Session):
        self.db = db
        self.user_service = UserService(db)

    def login(self, username: str, password: str) -> TokenResponse:
        user = self.db.scalar(select(User).where(User.username == username.strip()).with_for_update())
        if user is None or user.deleted_at is not None or not user.is_active or user.auth_source != "local" or not user.password_hash or not verify_password(password, user.password_hash):
            record_login_failure(self.db, username=username.strip(), target_id=user.id if user else None, auth_source="local", reason="invalid_credentials")
            raise AuthenticationError("Invalid username or password.")

        user.last_login_at = datetime.now(UTC)
        record_user_event(self.db, action="login", actor=user, target=user)
        self.db.commit()
        return TokenResponse(
            access_token=create_access_token(
                user.username,
                claims={"role": user.role, "uid": user.id},
            ),
        )


def ensure_default_admin(db: Session) -> None:
    settings = get_settings()
    if not settings.default_admin_password:
        return

    service = UserService(db)
    username = settings.default_admin_username.strip()
    existing_admin = service.get_by_username(username)
    if existing_admin is not None:
        # A role assigned in user management must survive a server restart.
        if (existing_admin.deleted_at is not None or existing_admin.auth_source != "local"
                or existing_admin.role != "admin"):
            return
        existing_admin.password_hash = hash_password(settings.default_admin_password)
        existing_admin.display_name = settings.default_admin_display_name.strip() or username
        existing_admin.is_active = True
        db.commit()
        return

    admin = User(
        username=username,
        password_hash=hash_password(settings.default_admin_password),
        display_name=settings.default_admin_display_name.strip() or username,
        role="admin",
        is_active=True,
    )
    db.add(admin)
    db.commit()
