# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Persistence contract and optimistic-lock errors for project control plane."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Generic, TypeVar

from pydantic import BaseModel, Field

from openviking.server.projects.models import (
    ModuleRecord,
    ProjectRecord,
    ProjectRole,
    ProjectStatus,
)
from openviking_cli.exceptions import ConflictError, NotFoundError

T = TypeVar("T")


class ProjectNotFoundError(NotFoundError):
    """A project-scoped control-plane record does not exist in this account."""

    def __init__(
        self,
        project_id: str,
        *,
        resource_type: str = "project",
        module_id: str | None = None,
    ):
        resource = module_id or project_id
        super().__init__(resource, resource_type=resource_type)
        self.details["project_id"] = project_id
        if module_id is not None:
            self.details["module_id"] = module_id


class ProjectConflictError(ConflictError):
    """The supplied revision does not match the current persisted record."""

    def __init__(
        self,
        message: str,
        *,
        project_id: str | None = None,
        module_id: str | None = None,
        expected_revision: int | None = None,
        current_revision: int | None = None,
    ):
        details: dict[str, int | str] = {}
        if project_id is not None:
            details["project_id"] = project_id
        if module_id is not None:
            details["module_id"] = module_id
        if expected_revision is not None:
            details["expected_revision"] = expected_revision
        if current_revision is not None:
            details["current_revision"] = current_revision
        super().__init__(message, resource=project_id or module_id, details=details)
        if current_revision is not None:
            # The API maps this specifically to the current ETag/revision.
            self.current_revision = current_revision


class ProjectPage(BaseModel, Generic[T]):
    """Opaque-cursor page envelope used by later project list endpoints."""

    items: list[T]
    next_cursor: str | None = None
    total: int | None = Field(default=None, ge=0)


class ProjectStore(ABC):
    """Account-scoped project persistence.

    Implementations must never infer account scope from a record body. The
    ``account_id`` argument is authoritative and comes from authenticated
    request context. Revisions start at 1 and every successful mutation that
    changes a record increments the revision.
    """

    @abstractmethod
    async def create_project(self, account_id: str, project: ProjectRecord) -> ProjectRecord:
        """Create a project, or return the identical record on idempotent retry."""

    @abstractmethod
    async def get_project(self, account_id: str, project_id: str) -> ProjectRecord:
        """Return one active or archived project."""

    @abstractmethod
    async def list_projects(
        self,
        account_id: str,
        *,
        include_archived: bool = False,
    ) -> list[ProjectRecord]:
        """List projects in stable project-ID order."""

    @abstractmethod
    async def update_project(
        self,
        account_id: str,
        project_id: str,
        project: ProjectRecord,
        *,
        expected_revision: int,
    ) -> ProjectRecord:
        """Replace a project only when its current revision matches."""

    @abstractmethod
    async def set_project_status(
        self,
        account_id: str,
        project_id: str,
        status: ProjectStatus,
    ) -> ProjectRecord:
        """Archive or restore a project and update archive metadata."""

    @abstractmethod
    async def delete_project(self, account_id: str, project_id: str) -> None:
        """Permanently remove this project's control-plane-only records."""

    @abstractmethod
    async def set_role_binding(
        self,
        account_id: str,
        project_id: str,
        role: ProjectRole,
        group_id: str,
    ) -> None:
        """Create or replace one role-to-Group binding."""

    @abstractmethod
    async def get_role_bindings(
        self,
        account_id: str,
        project_id: str,
    ) -> dict[str, str]:
        """Return all configured role bindings for one project."""

    @abstractmethod
    async def delete_role_binding(
        self,
        account_id: str,
        project_id: str,
        role: ProjectRole,
    ) -> None:
        """Remove one role binding without touching Group membership."""

    @abstractmethod
    async def create_module(self, account_id: str, module: ModuleRecord) -> ModuleRecord:
        """Create a module whose ID is unique within the account."""

    @abstractmethod
    async def get_module(
        self,
        account_id: str,
        project_id: str,
        module_id: str,
    ) -> ModuleRecord:
        """Return one module after checking its project scope."""

    @abstractmethod
    async def list_modules(self, account_id: str, project_id: str) -> list[ModuleRecord]:
        """Return all modules for a project in display order."""

    @abstractmethod
    async def update_module(
        self,
        account_id: str,
        module: ModuleRecord,
        *,
        expected_revision: int,
    ) -> ModuleRecord:
        """Replace a module only when its current revision matches."""

    @abstractmethod
    async def delete_module(
        self,
        account_id: str,
        project_id: str,
        module_id: str,
    ) -> None:
        """Delete one module after checking its project scope."""
