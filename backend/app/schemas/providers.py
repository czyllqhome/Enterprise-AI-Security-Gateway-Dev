from datetime import datetime

from pydantic import BaseModel, Field

from ..core.config import ATTACHMENT_REQUEST_MAX_BYTES


class ProviderCredentialUpsertRequest(BaseModel):
    provider: str
    display_name: str | None = None
    is_custom: bool = False
    is_enterprise_local: bool | None = None
    create_only: bool = False
    api_key: str | None = Field(default=None, repr=False)
    clear_api_key: bool = False
    base_url: str | None = None
    default_model: str | None = None
    models: list[str] | None = None


class ProviderConnectionResult(BaseModel):
    success: bool
    message: str
    latency_ms: int


class ProviderCredentialResponse(BaseModel):
    provider: str
    display_name: str
    is_custom: bool = Field(default=False, exclude_if=lambda value: not value)
    is_enterprise_local: bool = Field(default=False, exclude_if=lambda value: not value)
    locked_models: dict[str, str] = Field(default_factory=dict, exclude_if=lambda value: not value)
    deletion_blocked_reason: str | None = Field(default=None, exclude_if=lambda value: value is None)
    configured: bool
    requires_api_key: bool
    masked_api_key: str | None
    base_url: str
    default_model: str
    models: list[str]
    attachment_mime_types_by_model: dict[str, list[str]] = Field(default_factory=dict)
    attachment_max_bytes: int = ATTACHMENT_REQUEST_MAX_BYTES
    updated_at: datetime | None = None


class ProviderCatalogResponse(BaseModel):
    providers: list[ProviderCredentialResponse]
    key_encryption_enabled: bool | None = Field(default=None, exclude_if=lambda value: value is None)
