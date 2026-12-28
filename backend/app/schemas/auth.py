"""Auth request and response bodies."""

import uuid
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from app.core.permissions import Role
from app.services.auth_service import CurrentUser

EMAIL_MAX_LENGTH = 254  # users.email and login_attempts.email


def _no_nul(value: str) -> str:
    # Postgres text refuses NUL: a 422 here instead of a 500 from the query.
    if "\x00" in value:
        raise ValueError("must not contain a NUL character")
    return value


# users.display_name
DisplayName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
    AfterValidator(_no_nul),
]


def _normalize_email(value: str) -> str:
    # Lowercasing can lengthen a string ("İ" → "i̇"), so the length is checked after it: a
    # longer key couldn't be stored in login_attempts (500 after argon2, never throttled).
    normalized = _no_nul(value).strip().lower()
    if not 3 <= len(normalized) <= EMAIL_MAX_LENGTH:
        raise ValueError(f"must be 3 to {EMAIL_MAX_LENGTH} characters")
    return normalized


class LoginRequest(BaseModel):
    """``email`` arrives trimmed and lowercased, the form it's stored and throttled in."""

    email: Annotated[str, Field(max_length=4 * EMAIL_MAX_LENGTH), AfterValidator(_normalize_email)]
    # Capped so a huge body can't make argon2 hash megabytes.
    password: str = Field(min_length=1, max_length=1024)


def _must_contain_at(value: str) -> str:
    if "@" not in value:
        raise ValueError("must be an email address")
    return value


class SetupRequest(BaseModel):
    """First-run setup (SCRUM-129). A missing token is accepted here and refused as 403 by the
    service, so "no token" and "wrong token" look the same and are throttled the same."""

    model_config = ConfigDict(extra="forbid")

    token: str | None = Field(default=None, max_length=128)
    workspace_name: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
    ]
    workspace_slug: str = Field(pattern=r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    admin_email: Annotated[
        str,
        Field(max_length=4 * EMAIL_MAX_LENGTH),
        AfterValidator(_normalize_email),
        AfterValidator(_must_contain_at),
    ]
    admin_display_name: DisplayName
    admin_password: str = Field(min_length=12, max_length=1024)


class SetupStatus(BaseModel):
    setup_required: Literal[True] = True


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str


class MeResponse(BaseModel):
    user: UserOut
    workspace: WorkspaceOut
    role: Role

    @classmethod
    def build(cls, current: CurrentUser) -> "MeResponse":
        return cls(
            user=UserOut.model_validate(current.user),
            workspace=WorkspaceOut.model_validate(current.workspace),
            role=current.role,
        )
