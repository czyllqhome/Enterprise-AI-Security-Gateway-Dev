from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


UserRole = Literal["user", "admin", "admin_demo"]


class UserResponse(BaseModel):
    auth_source: str = "local"
    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime
    updated_at: datetime
    last_login_at: datetime | None

    model_config = {"from_attributes": True}


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=256)
    display_name: str | None = Field(default=None, max_length=128)
    role: str = "user"
    is_active: bool = True


class UserUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    role: str | None = None
    is_active: bool | None = None


class PasswordResetRequest(BaseModel):
    new_password: str = Field(min_length=1, max_length=256)


class MicrosoftUserCreateRequest(BaseModel):
    tenant_id: UUID
    object_id: UUID
    display_name: str = Field(min_length=1, max_length=128, pattern=r"\S")
    role: UserRole = "user"
    is_active: bool = True


class AdminUserResponse(UserResponse):
    tenant_id: str | None = None
    object_id: str | None = None


class AdminUserPage(BaseModel):
    items: list[AdminUserResponse]
    total: int
