from typing import Literal
from sqlalchemy.orm import Session
from ..models.user import User
from ..schemas.logs import UserAuditAction
from ..models.user_management_log import UserManagementLog


def record_user_event(db: Session, *, action: UserAuditAction, actor: User | None = None,
                      target: User | None = None, result: Literal["success", "failure"] = "success",
                      username: str = "未知用户", auth_source: str = "local",
                      reason: str = "completed") -> UserManagementLog:
    target_name = target.username if target is not None else username[:128]
    event = UserManagementLog(
        action=action, result=result, reason=reason, auth_source=target.auth_source if target else auth_source,
        actor_id=actor.id if actor else None,
        actor_username=actor.username if actor else target_name,
        actor_display_name=actor.display_name if actor else target_name,
        target_id=target.id if target else None, target_username=target_name,
        target_display_name=target.display_name if target else target_name,
    )
    db.add(event)
    db.flush()
    return event


def record_login_failure(db: Session, *, username: str = "未知用户", target_id: int | None = None,
                         auth_source: str = "microsoft", reason: str = "authentication_failed") -> None:
    # End any failed authentication transaction before persisting the failure.
    db.rollback()
    target = db.get(User, target_id) if target_id is not None else None
    record_user_event(db, action="login", result="failure", username=username, actor=target, target=target,
                      auth_source=auth_source, reason=reason)
    db.commit()
