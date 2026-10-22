from datetime import datetime
from sqlalchemy import DateTime, String, Index, func
from sqlalchemy.orm import Mapped, mapped_column
from ..core.db import Base


class UserManagementLog(Base):
    __tablename__ = "user_management_logs"
    __table_args__ = (Index("ix_user_management_logs_created", "created_at", "id"),
                      Index("ix_user_management_logs_action_result", "action", "result"))
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    action: Mapped[str] = mapped_column(String(32))
    result: Mapped[str] = mapped_column(String(16))
    actor_id: Mapped[int | None] = mapped_column(nullable=True)
    actor_username: Mapped[str] = mapped_column(String(128))
    actor_display_name: Mapped[str] = mapped_column(String(128))
    target_id: Mapped[int | None] = mapped_column(nullable=True)
    target_username: Mapped[str] = mapped_column(String(128))
    target_display_name: Mapped[str] = mapped_column(String(128))
    auth_source: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(64))
