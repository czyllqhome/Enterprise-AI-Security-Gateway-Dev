from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .logs import AttachmentDecision, UserAuditAction


class AdminSearch(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    keyword: str = Field(min_length=1, max_length=128, pattern=r"^[^\x00]+$")
    auth_source: Literal["local", "microsoft"] | None = None
    limit: int = Field(default=20, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)


class PromptLogSearch(AdminSearch):
    decision: Literal["allowed", "review", "blocked"] | None = None
    session_id: int | None = Field(default=None, ge=1, le=2_147_483_647)


class AttachmentLogSearch(AdminSearch):
    limit: int = Field(default=20, ge=1, le=100)
    decision: AttachmentDecision | None = None


class UserManagementLogSearch(AdminSearch):
    action: UserAuditAction | None = None
    result: Literal["success", "failure"] | None = None
