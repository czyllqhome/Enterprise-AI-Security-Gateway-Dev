from datetime import datetime

from pydantic import BaseModel, Field

from ..core.config import ATTACHMENT_REQUEST_MAX_BYTES
from .messages import AttachmentContext, MessageResponse


class SessionCreateRequest(BaseModel):
    title: str | None = None
    username: str | None = None
    provider: str | None = None
    model: str | None = None


class SessionSettingsUpdateRequest(BaseModel):
    provider: str
    model: str = ""


class SessionTitle(BaseModel):
    title: str


class SessionSummary(BaseModel):
    id: int
    title: str
    created_by: str
    provider: str
    model: str
    attachment_mime_types: list[str] = Field(default_factory=list)
    attachment_max_bytes: int = ATTACHMENT_REQUEST_MAX_BYTES
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class SessionDetail(SessionSummary):
    attachment_context: AttachmentContext = Field(default_factory=AttachmentContext)
    messages: list[MessageResponse]
