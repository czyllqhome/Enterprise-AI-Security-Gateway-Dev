from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class LogEntryResponse(BaseModel):
    pii_engine: str | None = None
    id: int
    session_id: int | None
    message_id: int | None
    scan_event_id: int | None
    username: str
    display_name: str | None = None
    auth_source: Literal["local", "microsoft"] | None = None
    decision: Literal["allowed", "review", "blocked"]
    sanitized_content: str
    detected_entity_types: list[str] | None
    created_at: datetime

    model_config = {"from_attributes": True}


class PromptLogPage(BaseModel):
    items: list[LogEntryResponse]
    total: int


AttachmentDecision = Literal["allow", "needs_confirmation", "block", "unknown"]


class AttachmentAuditFinding(BaseModel):
    type: str
    location: str


class AttachmentLogResponse(BaseModel):
    id: int
    extension: str
    uploaded_by: str
    display_name: str | None
    created_at: datetime
    status: str
    decision: AttachmentDecision
    duration_ms: float | None
    findings: list[AttachmentAuditFinding]


class AttachmentLogPage(BaseModel):
    items: list[AttachmentLogResponse]
    total: int


UserAuditAction = Literal["login", "user_created", "user_deleted", "password_reset", "password_changed"]


class UserManagementLogResponse(BaseModel):
    id: int
    created_at: datetime
    action: UserAuditAction
    result: Literal["success", "failure"]
    actor_id: int | None
    actor_username: str
    actor_display_name: str
    target_id: int | None
    target_username: str
    target_display_name: str
    auth_source: str
    reason: str
    model_config = {"from_attributes": True}


class UserManagementLogPage(BaseModel):
    items: list[UserManagementLogResponse]
    total: int
