from typing import Literal

from sqlalchemy.orm import Session
from sqlalchemy import select, func, or_
from ..models.user_management_log import UserManagementLog
from ..schemas.logs import UserAuditAction, UserManagementLogPage

from fastapi import APIRouter, Depends, Query

from ..core.auth import require_admin
from ..core.db import get_db
from ..models.user import User
from ..schemas.logs import LogEntryResponse
from ..services.log_service import LogService


router = APIRouter(prefix="/api/logs", tags=["logs"])


@router.get("", response_model=list[LogEntryResponse])
def list_logs(
    decision: Literal["allowed", "review", "blocked"] | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[LogEntryResponse]:
    return LogService(db).list_logs(decision=decision, limit=limit, offset=offset)


@router.get("/user-management", response_model=UserManagementLogPage)
def list_user_management_logs(
    action: UserAuditAction | None = Query(default=None),
    result: Literal["success", "failure"] | None = Query(default=None),
    keyword: str = Query(default="", max_length=128),
    limit: int = Query(default=25, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stmt = select(UserManagementLog)
    if action:
        stmt = stmt.where(UserManagementLog.action == action)
    if result:
        stmt = stmt.where(UserManagementLog.result == result)
    if keyword.strip():
        fields = (UserManagementLog.actor_username, UserManagementLog.actor_display_name,
                  UserManagementLog.target_username, UserManagementLog.target_display_name)
        stmt = stmt.where(or_(*(field.icontains(keyword.strip(), autoescape=True) for field in fields)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    items = db.scalars(stmt.order_by(UserManagementLog.created_at.desc(), UserManagementLog.id.desc())
                       .offset(offset).limit(limit)).all()
    return {"items": items, "total": total}
