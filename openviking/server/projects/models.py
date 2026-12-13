# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Pydantic contracts shared by project control-plane stores and services."""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, SecretStr, field_validator

from openviking.core.uri_validation import validate_viking_uri
from openviking_cli.exceptions import InvalidArgumentError, InvalidURIError
from openviking_cli.session.user_id import validate_account_id, validate_user_id

PROJECT_ID_PATTERN = r"^[a-z0-9][a-z0-9_-]{0,63}$"
MODULE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$"
MAX_MODULE_PATH_LENGTH = 1024

ProjectStatus = Literal["active", "archived"]
ProjectRole = Literal["dev", "pm", "eng", "sales"]
ProjectProvisionMode = Literal["create", "adopt"]
ProjectArea = Literal["team", "tech", "public"]
GitStatus = Literal[
    "not_configured",
    "queued",
    "cloning",
    "ready",
    "pulling",
    "error",
]
ManifestSource = Literal["git", "local"]
ManifestSnapshotStatus = Literal["receiving", "ready", "failed"]
DistillStatus = Literal[
    "queued",
    "running",
    "draft_ready",
    "publishing",
    "succeeded",
    "failed",
    "cancelled",
    "discarded",
]

_PROJECT_ID_RE = re.compile(PROJECT_ID_PATTERN)
_MODULE_ID_RE = re.compile(MODULE_ID_PATTERN)
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


class ProjectValidationError(InvalidArgumentError, ValueError):
    """Argument error that Pydantic can also recognize as a field ValueError."""


def utc_now() -> datetime:
    """Return an aware UTC timestamp."""
    return datetime.now(timezone.utc)


def new_record_id(prefix: str) -> str:
    """Generate an opaque, collision-resistant record identifier."""
    return f"{prefix}_{uuid.uuid4().hex}"


def validate_project_id(value: str) -> str:
    """Validate a project ID that is safe in paths, labels and group names."""
    if not isinstance(value, str) or not _PROJECT_ID_RE.fullmatch(value):
        raise ProjectValidationError(
            "project_id must match ^[a-z0-9][a-z0-9_-]{0,63}$",
            details={"project_id": value},
        )
    return value


def validate_module_id(value: str) -> str:
    """Validate a generated or persisted module identifier."""
    if not isinstance(value, str) or not _MODULE_ID_RE.fullmatch(value):
        raise ProjectValidationError("Invalid module_id")
    return value


def validate_account_scope(account_id: str) -> str:
    """Validate an account ID before using it as a storage path component."""
    if error := validate_account_id(account_id):
        raise ProjectValidationError(error)
    if len(account_id.encode("utf-8")) > 64:
        raise ProjectValidationError("account_id must not exceed 64 UTF-8 bytes")
    return account_id


def validate_group_id(value: str) -> str:
    """Validate an existing account-store group identifier."""
    from openviking.core.identifiers import validate_identifier_length, validate_identifier_part

    if error := validate_identifier_part(value, "group_id"):
        raise ProjectValidationError(error)
    if error := validate_identifier_length(value, "group_id"):
        raise ProjectValidationError(error)
    return value


def validate_optional_user_id(value: str | None) -> str | None:
    """Validate a user identifier when one is present."""
    if value is None:
        return None
    if error := validate_user_id(value):
        raise ProjectValidationError(error)
    return value


def normalize_module_path(raw: str | None) -> str:
    """Normalize a repository-relative directory without touching the filesystem.

    Backslashes are accepted as client path separators. Empty and ``.`` segments
    are discarded; parent traversal, Windows drives, UNC paths and NUL are
    rejected. The returned path always uses ``/`` and has no leading slash.
    """
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise ProjectValidationError("Module path must be a string")
    if "\x00" in raw:
        raise ProjectValidationError("Module path must not contain NUL")
    if len(raw) > MAX_MODULE_PATH_LENGTH:
        raise ProjectValidationError(
            f"Module path must not exceed {MAX_MODULE_PATH_LENGTH} characters"
        )

    value = raw.replace("\\", "/")
    if value.startswith("//") or _DRIVE_RE.match(value):
        raise ProjectValidationError("Module path must be relative to the repository root")

    segments: list[str] = []
    for segment in value.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise ProjectValidationError("Module path must not escape the repository root")
        segments.append(segment)

    normalized = "/".join(segments)
    if _DRIVE_RE.match(normalized) or normalized.startswith("/"):
        raise ProjectValidationError("Module path must be relative to the repository root")
    if len(normalized) > MAX_MODULE_PATH_LENGTH:
        raise ProjectValidationError("Normalized module path is too long")
    return normalized


def validate_resource_uri(value: str, *, field_name: str = "uri") -> str:
    """Validate a resource URI with a Pydantic-compatible project error."""
    try:
        return validate_viking_uri(
            value,
            field_name=field_name,
            allowed_scopes={"resources"},
        )
    except InvalidURIError as exc:
        raise ProjectValidationError(exc.message, details=exc.details) from exc


def validate_knowledge_root(value: str | None) -> str | None:
    """Validate an adopt/create knowledge root in the public resources scope."""
    if value is None:
        return None
    if "\x00" in value or "\\" in value:
        raise ProjectValidationError("knowledge_root must use canonical Viking URI separators")
    uri = validate_resource_uri(value, field_name="knowledge_root")
    path = uri[len("viking://resources/") :] if uri.startswith("viking://resources/") else ""
    if not path or any(part in (".", "..") for part in path.split("/")):
        raise ProjectValidationError("knowledge_root must name a resource directory")
    return uri


def validate_git_url(value: str | None) -> str | None:
    """Reject credentials embedded in a Git remote URL."""
    if value is None or value == "":
        return None
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise ProjectValidationError("Invalid git_url") from exc
    if parsed.username is not None or parsed.password is not None:
        raise ProjectValidationError("git_url must not contain userinfo or credentials")
    return value


class ProjectGitCredentialWrite(BaseModel):
    """Write-only Git credential input; it must never be returned by the API."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["http_token"] = "http_token"
    username: str = Field(default="x-access-token", min_length=1, max_length=256)
    token: SecretStr

    @field_validator("token")
    @classmethod
    def _token_must_not_be_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("token must not be empty")
        return value


# The plan uses this shorter public name; keep it as an alias for service imports.
GitCredentialWrite = ProjectGitCredentialWrite


class ProjectCreateRequest(BaseModel):
    """Request body for creating or adopting a project."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=PROJECT_ID_PATTERN, min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=4000)
    provision_mode: ProjectProvisionMode = "create"
    knowledge_root: str | None = None
    role_groups: dict[ProjectRole, str] | None = None
    git_url: str | None = Field(default=None, max_length=8192)
    git_branch: str = Field(default="main", min_length=1, max_length=200)
    git_credentials: ProjectGitCredentialWrite | None = None

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("knowledge_root")
    @classmethod
    def _knowledge_root(cls, value: str | None) -> str | None:
        return validate_knowledge_root(value)

    @field_validator("role_groups")
    @classmethod
    def _role_groups(cls, value: dict[ProjectRole, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        return {role: validate_group_id(group_id) for role, group_id in value.items()}

    @field_validator("git_url")
    @classmethod
    def _git_url(cls, value: str | None) -> str | None:
        return validate_git_url(value)


class ModuleCreateRequest(BaseModel):
    """Request body for a project module."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    slug: str | None = Field(default=None, max_length=128)
    path: str = ""
    parent_id: str | None = None
    description: str = Field(default="", max_length=2000)
    sort_order: int = Field(default=0, ge=0, le=1_000_000)
    is_leaf: bool = True

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        return normalize_module_path(value)

    @field_validator("parent_id")
    @classmethod
    def _parent_id(cls, value: str | None) -> str | None:
        return validate_optional_module_id(value)


def validate_optional_module_id(value: str | None) -> str | None:
    """Validate an optional parent/module identifier."""
    if value is None:
        return None
    return validate_module_id(value)


class ProjectRecord(BaseModel):
    """Persisted project metadata; account scope is supplied by the store."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    project_id: str = Field(validation_alias=AliasChoices("project_id", "id"))
    account_id: str | None = None
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=4000)
    status: ProjectStatus = "active"
    provision_mode: ProjectProvisionMode = "create"
    knowledge_root: str | None = None
    role_groups: dict[ProjectRole, str] = Field(default_factory=dict)
    default_module_id: str | None = None
    git_url: str | None = None
    git_branch: str = Field(default="main", min_length=1, max_length=200)
    git_commit_sha: str | None = Field(default=None, max_length=64)
    git_status: GitStatus = "not_configured"
    git_last_synced_at: datetime | None = None
    git_last_error_sanitized: str | None = Field(
        default=None,
        validation_alias=AliasChoices("git_last_error_sanitized", "git_last_error"),
    )
    git_credential_ref: str | None = None
    created_by: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    archived_at: datetime | None = None
    revision: int = Field(default=1, ge=1)

    @field_validator("project_id")
    @classmethod
    def _project_id(cls, value: str) -> str:
        return validate_project_id(value)

    @field_validator("account_id")
    @classmethod
    def _account_id(cls, value: str | None) -> str | None:
        return None if value is None else validate_account_scope(value)

    @field_validator("created_by")
    @classmethod
    def _created_by(cls, value: str | None) -> str | None:
        return validate_optional_user_id(value)

    @field_validator("knowledge_root")
    @classmethod
    def _knowledge_root(cls, value: str | None) -> str | None:
        return validate_knowledge_root(value)

    @field_validator("role_groups")
    @classmethod
    def _role_groups(cls, value: dict[ProjectRole, str]) -> dict[str, str]:
        return {role: validate_group_id(group_id) for role, group_id in value.items()}

    @field_validator("git_url")
    @classmethod
    def _git_url(cls, value: str | None) -> str | None:
        return validate_git_url(value)

    @property
    def id(self) -> str:
        """Return the API-facing project identifier."""
        return self.project_id

    @property
    def git_last_error(self) -> str | None:
        """Compatibility name used by the persistence schema."""
        return self.git_last_error_sanitized


class ModuleRecord(BaseModel):
    """A module node in a project's repository-relative directory tree."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    module_id: str = Field(default_factory=lambda: new_record_id("mod"))
    project_id: str
    account_id: str | None = None
    parent_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("parent_id", "parent_module_id"),
    )
    name: str = Field(min_length=1, max_length=128)
    slug: str | None = Field(default=None, max_length=128)
    path: str = ""
    description: str = Field(default="", max_length=2000)
    sort_order: int = Field(default=0, ge=0, le=1_000_000)
    is_leaf: bool = True
    status: ProjectStatus = "active"
    archived_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    revision: int = Field(default=1, ge=1)

    @field_validator("module_id", "project_id", "parent_id")
    @classmethod
    def _identifiers(cls, value: str | None, info) -> str | None:
        if value is None:
            return None
        if info.field_name == "project_id":
            return validate_project_id(value)
        return validate_module_id(value)

    @field_validator("account_id")
    @classmethod
    def _account_id(cls, value: str | None) -> str | None:
        return None if value is None else validate_account_scope(value)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name must not be blank")
        return value

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        return normalize_module_path(value)

    @property
    def parent_module_id(self) -> str | None:
        """Return the SQL-facing parent identifier."""
        return self.parent_id


class RoleBindingRecord(BaseModel):
    """Mapping from one project role to an existing account Group."""

    model_config = ConfigDict(extra="ignore")

    project_id: str
    role: ProjectRole
    group_id: str
    account_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    revision: int = Field(default=1, ge=1)

    @field_validator("project_id")
    @classmethod
    def _project_id(cls, value: str) -> str:
        return validate_project_id(value)

    @field_validator("group_id")
    @classmethod
    def _group_id(cls, value: str) -> str:
        return validate_group_id(value)


class ManifestSnapshotRecord(BaseModel):
    """One Git or local workspace file-manifest snapshot."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    snapshot_id: str = Field(default_factory=lambda: new_record_id("mfs"))
    project_id: str
    account_id: str | None = None
    source: ManifestSource
    owner_user_id: str | None = None
    workspace_id: str | None = Field(default=None, max_length=128)
    git_root_relative: str | None = None
    branch: str | None = Field(default=None, max_length=200)
    commit_sha: str | None = Field(
        default=None,
        validation_alias=AliasChoices("commit_sha", "head_sha"),
        max_length=64,
    )
    head_sha: str | None = Field(default=None, max_length=64)
    dirty: bool = False
    manifest_hash: str | None = Field(default=None, max_length=128)
    status: ManifestSnapshotStatus = "receiving"
    file_count: int = Field(default=0, ge=0)
    error_message: str | None = Field(default=None, max_length=4000)
    created_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None
    revision: int = Field(default=1, ge=1)

    @field_validator("project_id")
    @classmethod
    def _project_id(cls, value: str) -> str:
        return validate_project_id(value)

    @field_validator("owner_user_id")
    @classmethod
    def _owner(cls, value: str | None) -> str | None:
        return validate_optional_user_id(value)

    @field_validator("git_root_relative")
    @classmethod
    def _git_root(cls, value: str | None) -> str | None:
        return normalize_module_path(value) if value is not None else None


class ManifestFileRecord(BaseModel):
    """Metadata for one path in a manifest; source contents are never stored."""

    model_config = ConfigDict(extra="ignore")

    file_id: str = Field(default_factory=lambda: new_record_id("mff"))
    snapshot_id: str
    project_id: str | None = None
    account_id: str | None = None
    path: str
    old_path: str | None = None
    type: Literal["file", "directory", "symlink"] = "file"
    size: int = Field(default=0, ge=0)
    blob_sha: str | None = Field(default=None, max_length=128)
    content_sha256: str | None = Field(default=None, max_length=128)
    status: str | None = Field(default=None, max_length=32)
    language: str | None = Field(default=None, max_length=64)
    revision: int = Field(default=1, ge=1)

    @field_validator("path", "old_path")
    @classmethod
    def _path(cls, value: str | None) -> str | None:
        return normalize_module_path(value) if value is not None else None

    @field_validator("project_id")
    @classmethod
    def _project_id(cls, value: str | None) -> str | None:
        return validate_project_id(value) if value is not None else None

    @field_validator("account_id")
    @classmethod
    def _account_id(cls, value: str | None) -> str | None:
        return None if value is None else validate_account_scope(value)


class SessionBindingRecord(BaseModel):
    """Query projection for the authoritative SessionMeta binding."""

    model_config = ConfigDict(extra="ignore")

    session_id: str = Field(min_length=1, max_length=255)
    project_id: str
    module_id: str
    account_id: str | None = None
    owner_user_id: str | None = None
    peer_id: str | None = Field(default=None, max_length=255)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    last_message_at: datetime | None = None
    revision: int = Field(default=1, ge=1)

    @field_validator("project_id")
    @classmethod
    def _project_id(cls, value: str) -> str:
        return validate_project_id(value)

    @field_validator("module_id")
    @classmethod
    def _module_id(cls, value: str) -> str:
        return validate_module_id(value)

    @field_validator("owner_user_id")
    @classmethod
    def _owner(cls, value: str | None) -> str | None:
        return validate_optional_user_id(value)


class KnowledgeAttributionRecord(BaseModel):
    """Ownership metadata for a Viking knowledge URI, not the ACL itself."""

    model_config = ConfigDict(extra="ignore")

    attribution_id: str = Field(default_factory=lambda: new_record_id("know"))
    uri: str = Field(min_length=1, max_length=8192)
    project_id: str | None = None
    owner_project_id: str | None = None
    module_id: str | None = None
    owner_module_id: str | None = None
    account_id: str | None = None
    scope: Literal["project", "shared"] = "project"
    area: ProjectArea = "team"
    source_session_id: str | None = Field(default=None, max_length=255)
    distill_task_id: str | None = Field(default=None, max_length=128)
    published_by: str | None = None
    tags: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    revision: int = Field(default=1, ge=1)

    @field_validator("uri")
    @classmethod
    def _uri(cls, value: str) -> str:
        return validate_resource_uri(value)

    @field_validator("project_id", "owner_project_id")
    @classmethod
    def _project_ids(cls, value: str | None) -> str | None:
        return validate_project_id(value) if value is not None else None

    @field_validator("module_id", "owner_module_id")
    @classmethod
    def _module_ids(cls, value: str | None) -> str | None:
        return validate_module_id(value) if value is not None else None

    @field_validator("published_by")
    @classmethod
    def _publisher(cls, value: str | None) -> str | None:
        return validate_optional_user_id(value)


class DistillTaskRecord(BaseModel):
    """Private manual-distill task state and encrypted input/draft references."""

    model_config = ConfigDict(extra="ignore")

    task_id: str = Field(default_factory=lambda: new_record_id("dst"))
    project_id: str
    module_id: str | None = None
    account_id: str | None = None
    requester_user_id: str
    kind: Literal["summarize", "distill"] = "distill"
    session_ids: list[str] = Field(default_factory=list)
    template_id: str | None = Field(default=None, max_length=128)
    area: ProjectArea = "team"
    instructions: str = Field(default="", max_length=20_000)
    idempotency_key: str | None = Field(default=None, max_length=255)
    status: DistillStatus = "queued"
    input_ciphertext: str | None = Field(default=None, repr=False)
    draft_ciphertext: str | None = Field(default=None, repr=False)
    candidates: list[dict[str, Any]] = Field(default_factory=list)
    result_uri: str | None = None
    error_code: str | None = Field(default=None, max_length=128)
    error_message: str | None = Field(default=None, max_length=4000)
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    revision: int = Field(default=1, ge=1)

    @field_validator("project_id")
    @classmethod
    def _project_id(cls, value: str) -> str:
        return validate_project_id(value)

    @field_validator("module_id")
    @classmethod
    def _module_id(cls, value: str | None) -> str | None:
        return validate_module_id(value) if value is not None else None

    @field_validator("requester_user_id")
    @classmethod
    def _requester(cls, value: str) -> str:
        if error := validate_user_id(value):
            raise ProjectValidationError(error)
        return value
