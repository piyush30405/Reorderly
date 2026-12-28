"""Request and response schemas for authentication (Phase 2 specification section 4)."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.security import PASSWORD_MAX_LENGTH
from app.modules.auth.models import UserRole
from app.shared.emails import EmailAddress


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailAddress
    # No minimum beyond "not empty": the policy applies when a password is set, not here.
    # The cap bounds the hashing work a request can cause.
    password: str = Field(min_length=1, max_length=PASSWORD_MAX_LENGTH, repr=False)


class UserPublic(BaseModel):
    """What the API ever shows about a user: never the password hash."""

    id: uuid.UUID
    full_name: str
    email: str
    role: UserRole
    is_active: bool


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserPublic
