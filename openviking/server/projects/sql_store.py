# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Relational implementation of the project control-plane store.

The authenticated ``account_id`` is resolved to the existing numeric
``account_pk`` inside every transaction.  No method trusts an account ID in a
record body, and every project predicate includes service, account and project
identity.  This module does not create engines or run migrations at startup.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from functools import partial, wraps
from typing import Any, AsyncGenerator, Callable, Mapping, Sequence

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from openviking.server.account_stores.sql_schema import Account
from openviking.server.projects.distill_service import (
    ACTIVE_STATUSES,
    DistillCandidate,
    DistillTask,
)
from openviking.server.projects.models import (
    KnowledgeAttributionRecord,
    ModuleRecord,
    ProjectRecord,
    ProjectRole,
    ProjectStatus,
    SessionBindingRecord,
    utc_now,
    validate_account_scope,
    validate_group_id,
    validate_module_id,
    validate_project_id,
)
from openviking.server.projects.sql_models import (
    OvProject,
    OvProjectDistillTask,
    OvProjectKnowledge,
    OvProjectManifestFile,
    OvProjectManifestSnapshot,
    OvProjectModule,
    OvProjectRoleBinding,
    OvProjectSessionBinding,
    OvProjectSharedRegistration,
)
from openviking.server.projects.store import (
    ProjectConflictError,
    ProjectNotFoundError,
    ProjectStore,
)
from openviking_cli.exceptions import (
    AlreadyExistsError,
    InvalidArgumentError,
    NotFoundError,
)

_PROJECT_COMPARE_FIELDS = (
    "name",
    "description",
    "provision_mode",
    "knowledge_root",
    "git_url",
    "git_branch",
)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _path_hash(path: str) -> bytes:
    return hashlib.sha256(path.encode("utf-8")).digest()


def _sha256(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _mapping(record: Any) -> dict[str, Any]:
    if isinstance(record, Mapping):
        return deepcopy(dict(record))
    if hasattr(record, "model_dump"):
        return record.model_dump(mode="json")
    if is_dataclass(record) and not isinstance(record, type):
        return asdict(record)
    raise InvalidArgumentError("Expected a mapping or project record")


def _iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return _utc(parsed).isoformat()
    return _utc(value).isoformat()


def _json_value(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _account_data(data: Mapping[str, Any], account_id: str) -> None:
    raw = data.get("account_id")
    if raw is not None and raw != account_id:
        raise InvalidArgumentError("Record account_id does not match authenticated scope")


def _optional_datetime(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return _utc(value)
    return _utc(datetime.fromisoformat(str(value).replace("Z", "+00:00")))


def _runtime_bound(method: Callable[..., Any]) -> Callable[..., Any]:
    """Run public operations on a supplied SQLRuntime's private loop."""

    @wraps(method)
    async def wrapper(self: "SQLProjectStore", *args, **kwargs):
        runtime = self._runtime
        if runtime is not None and not runtime.in_runtime_loop():
            return await runtime.run(partial(method, self, *args, **kwargs))
        return await method(self, *args, **kwargs)

    return wrapper


class SQLProjectStore(ProjectStore):
    """Project/module/role persistence using the account store's pool."""

    def __init__(
        self,
        *,
        service_name: str,
        session_factory: async_sessionmaker[AsyncSession] | Any | None = None,
        runtime: Any | None = None,
    ) -> None:
        self._service_name = service_name
        self._runtime = runtime
        if session_factory is None and runtime is not None:
            session_factory = getattr(runtime, "session_factory", None)
            if session_factory is None:
                session_factory = getattr(runtime, "_session_factory", None)
            if session_factory is None:
                sessions = getattr(runtime, "_sessions", None)
                # SQLAccountStore exposes _sessions; SQLRuntime intentionally
                # does not own an engine.  Accept either compatible owner.
                session_factory = sessions
        if isinstance(session_factory, AsyncSession):
            # The current dependencies module passes one freshly opened
            # AsyncSession (account_store._session_factory()), not the maker.
            # Derive a maker from its engine so each operation gets its own
            # transaction and request sessions are never shared.
            bind = session_factory.bind or session_factory.get_bind()
            session_factory = async_sessionmaker(bind=bind, expire_on_commit=False)
        if session_factory is None or not callable(session_factory):
            raise ValueError(
                "session_factory is required; runtime must expose an initialized "
                "session_factory/_session_factory or an AsyncSession with a bind"
            )
        self._session_factory = session_factory

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[AsyncSession, None]:
        async with self._session_factory() as session:
            async with session.begin():
                yield session

    async def _account_pk(self, session: AsyncSession, account_id: str) -> int:
        account_pk = await session.scalar(
            select(Account.account_pk).where(
                Account.service_name == self._service_name,
                Account.account_id == account_id,
            )
        )
        if account_pk is None:
            raise NotFoundError(f"Account {account_id} was not found")
        return int(account_pk)

    async def _require_project_row(
        self,
        session: AsyncSession,
        account_pk: int,
        project_id: str,
        *,
        for_update: bool = False,
    ) -> OvProject:
        validate_project_id(project_id)
        statement = select(OvProject).where(
            OvProject.service_name == self._service_name,
            OvProject.account_pk == account_pk,
            OvProject.project_id == project_id,
        )
        if for_update:
            statement = statement.with_for_update()
        row = await session.scalar(statement)
        if row is None:
            raise ProjectNotFoundError(project_id)
        return row

    async def _role_map(
        self,
        session: AsyncSession,
        account_pk: int,
        project_id: str | None = None,
    ) -> dict[str, dict[str, str]] | dict[str, str]:
        predicates = [
            OvProjectRoleBinding.service_name == self._service_name,
            OvProjectRoleBinding.account_pk == account_pk,
        ]
        if project_id is not None:
            predicates.append(OvProjectRoleBinding.project_id == project_id)
        rows = (
            await session.scalars(
                select(OvProjectRoleBinding)
                .where(*predicates)
                .order_by(OvProjectRoleBinding.project_id, OvProjectRoleBinding.role)
            )
        ).all()
        if project_id is not None:
            return {row.role: row.group_id for row in rows}
        result: dict[str, dict[str, str]] = {}
        for row in rows:
            result.setdefault(row.project_id, {})[row.role] = row.group_id
        return result

    def _project_record(
        self,
        row: OvProject,
        role_groups: dict[str, str] | None = None,
        account_id: str | None = None,
    ) -> ProjectRecord:
        return ProjectRecord(
            project_id=row.project_id,
            account_id=account_id,
            name=row.name,
            description=row.description,
            status=row.status,
            provision_mode=row.provision_mode,
            knowledge_root=row.knowledge_root,
            role_groups=role_groups or {},
            default_module_id=row.default_module_id,
            git_url=row.git_url,
            git_branch=row.git_branch,
            git_commit_sha=row.git_commit_sha,
            git_status=row.git_status,
            git_last_synced_at=_utc(row.git_last_synced_at),
            git_last_error_sanitized=row.git_last_error,
            git_credential_ref=row.git_credential_ref,
            created_by=row.created_by,
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
            archived_at=_utc(row.archived_at),
            revision=row.revision,
        )

    @staticmethod
    def _same_desired_project(existing: OvProject, incoming: ProjectRecord) -> bool:
        return all(
            getattr(existing, field) == getattr(incoming, field)
            for field in _PROJECT_COMPARE_FIELDS
        )

    @staticmethod
    def _apply_project(record: ProjectRecord, row: OvProject) -> None:
        row.name = record.name
        row.description = record.description
        row.provision_mode = record.provision_mode
        row.knowledge_root = record.knowledge_root
        row.default_module_id = record.default_module_id
        row.git_url = record.git_url
        row.git_branch = record.git_branch
        row.git_commit_sha = record.git_commit_sha
        row.git_status = record.git_status
        row.git_last_synced_at = _utc(record.git_last_synced_at)
        row.git_last_error = record.git_last_error_sanitized
        if record.git_credential_ref is not None:
            row.git_credential_ref = record.git_credential_ref
        row.archived_at = _utc(record.archived_at)

    async def _replace_roles(
        self,
        session: AsyncSession,
        account_pk: int,
        project_id: str,
        role_groups: dict[str, str],
    ) -> None:
        existing = await self._role_map(session, account_pk, project_id)
        assert isinstance(existing, dict)
        for role, group_id in role_groups.items():
            validate_group_id(group_id)
            row = await session.scalar(
                select(OvProjectRoleBinding).where(
                    OvProjectRoleBinding.service_name == self._service_name,
                    OvProjectRoleBinding.account_pk == account_pk,
                    OvProjectRoleBinding.project_id == project_id,
                    OvProjectRoleBinding.role == role,
                )
            )
            if row is None:
                session.add(
                    OvProjectRoleBinding(
                        service_name=self._service_name,
                        account_pk=account_pk,
                        project_id=project_id,
                        role=role,
                        group_id=group_id,
                        revision=1,
                    )
                )
            elif row.group_id != group_id:
                row.group_id = group_id
                row.revision += 1
                row.updated_at = utc_now()
        for row in (
            await session.scalars(
                select(OvProjectRoleBinding).where(
                    OvProjectRoleBinding.service_name == self._service_name,
                    OvProjectRoleBinding.account_pk == account_pk,
                    OvProjectRoleBinding.project_id == project_id,
                )
            )
        ).all():
            if row.role not in role_groups:
                await session.delete(row)

    @_runtime_bound
    async def create_project(self, account_id: str, project: ProjectRecord) -> ProjectRecord:
        validate_account_scope(account_id)
        if project.account_id is not None and project.account_id != account_id:
            raise InvalidArgumentError("Record account_id does not match authenticated scope")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            existing = await session.scalar(
                select(OvProject).where(
                    OvProject.service_name == self._service_name,
                    OvProject.account_pk == account_pk,
                    OvProject.project_id == project.project_id,
                )
            )
            if existing is not None:
                if self._same_desired_project(existing, project):
                    roles = await self._role_map(session, account_pk, project.project_id)
                    return self._project_record(existing, roles, account_id)  # type: ignore[arg-type]
                raise AlreadyExistsError(project.project_id, resource_type="project")

            now = utc_now()
            row = OvProject(
                service_name=self._service_name,
                account_pk=account_pk,
                project_id=project.project_id,
                name=project.name,
                description=project.description,
                status=project.status,
                provision_mode=project.provision_mode,
                revision=project.revision,
                knowledge_root=project.knowledge_root,
                default_module_id=project.default_module_id,
                git_url=project.git_url,
                git_branch=project.git_branch,
                git_commit_sha=project.git_commit_sha,
                git_status=project.git_status,
                git_last_synced_at=_utc(project.git_last_synced_at),
                git_last_error=project.git_last_error_sanitized,
                git_credential_ref=project.git_credential_ref,
                created_by=project.created_by,
                created_at=_utc(project.created_at) or now,
                updated_at=_utc(project.updated_at) or now,
                archived_at=_utc(project.archived_at),
            )
            session.add(row)
            try:
                await session.flush()
                await self._replace_roles(
                    session, account_pk, project.project_id, project.role_groups
                )
                await session.flush()
            except IntegrityError as exc:
                if "fk_ov_project_role_bindings_group" in str(exc):
                    raise InvalidArgumentError("role group does not exist in this account") from exc
                raise AlreadyExistsError(project.project_id, resource_type="project") from exc
            return self._project_record(row, project.role_groups, account_id)

    @_runtime_bound
    async def get_project(self, account_id: str, project_id: str) -> ProjectRecord:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_project_row(session, account_pk, project_id)
            roles = await self._role_map(session, account_pk, project_id)
            return self._project_record(row, roles, account_id)  # type: ignore[arg-type]

    @_runtime_bound
    async def list_projects(
        self,
        account_id: str,
        *,
        include_archived: bool = False,
    ) -> list[ProjectRecord]:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            predicates = [
                OvProject.service_name == self._service_name,
                OvProject.account_pk == account_pk,
            ]
            if not include_archived:
                predicates.append(OvProject.status == "active")
            rows = (
                await session.scalars(
                    select(OvProject).where(*predicates).order_by(OvProject.project_id)
                )
            ).all()
            roles = await self._role_map(session, account_pk)
            return [
                self._project_record(row, roles.get(row.project_id, {}), account_id)  # type: ignore[union-attr]
                for row in rows
            ]

    @_runtime_bound
    async def update_project(
        self,
        account_id: str,
        project_id: str,
        project: ProjectRecord,
        *,
        expected_revision: int,
    ) -> ProjectRecord:
        validate_account_scope(account_id)
        if project.project_id != project_id:
            raise InvalidArgumentError("project_id in the record does not match the URL")
        if expected_revision < 1:
            raise InvalidArgumentError("expected_revision must be positive")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_project_row(session, account_pk, project_id, for_update=True)
            if row.revision != expected_revision:
                raise ProjectConflictError(
                    "Project revision does not match",
                    project_id=project_id,
                    expected_revision=expected_revision,
                    current_revision=row.revision,
                )
            self._apply_project(project, row)
            row.updated_at = utc_now()
            row.revision += 1
            try:
                await self._replace_roles(session, account_pk, project_id, project.role_groups)
                await session.flush()
            except IntegrityError as exc:
                if "fk_ov_project_role_bindings_group" in str(exc):
                    raise InvalidArgumentError("role group does not exist in this account") from exc
                raise
            return self._project_record(row, project.role_groups, account_id)

    @_runtime_bound
    async def set_project_status(
        self,
        account_id: str,
        project_id: str,
        status: ProjectStatus,
    ) -> ProjectRecord:
        validate_account_scope(account_id)
        if status not in ("active", "archived"):
            raise InvalidArgumentError(f"Unsupported project status: {status}")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_project_row(session, account_pk, project_id, for_update=True)
            if row.status != status:
                now = utc_now()
                row.status = status
                row.archived_at = now if status == "archived" else None
                row.updated_at = now
                row.revision += 1
                await session.flush()
            roles = await self._role_map(session, account_pk, project_id)
            return self._project_record(row, roles, account_id)  # type: ignore[arg-type]

    @_runtime_bound
    async def delete_project(self, account_id: str, project_id: str) -> None:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_project_row(session, account_pk, project_id, for_update=True)
            await session.delete(row)
            await session.flush()

    async def _require_role_project(
        self, session: AsyncSession, account_pk: int, project_id: str
    ) -> OvProject:
        return await self._require_project_row(session, account_pk, project_id)

    @_runtime_bound
    async def set_role_binding(
        self,
        account_id: str,
        project_id: str,
        role: ProjectRole,
        group_id: str,
    ) -> None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        validate_group_id(group_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            project = await self._require_role_project(session, account_pk, project_id)
            row = await session.scalar(
                select(OvProjectRoleBinding).where(
                    OvProjectRoleBinding.service_name == self._service_name,
                    OvProjectRoleBinding.account_pk == account_pk,
                    OvProjectRoleBinding.project_id == project_id,
                    OvProjectRoleBinding.role == role,
                )
            )
            if row is not None and row.group_id == group_id:
                return
            if row is None:
                session.add(
                    OvProjectRoleBinding(
                        service_name=self._service_name,
                        account_pk=account_pk,
                        project_id=project_id,
                        role=role,
                        group_id=group_id,
                        revision=1,
                    )
                )
            else:
                row.group_id = group_id
                row.revision += 1
                row.updated_at = utc_now()
            project.updated_at = utc_now()
            project.revision += 1
            try:
                await session.flush()
            except IntegrityError as exc:
                if "fk_ov_project_role_bindings_group" in str(exc):
                    raise InvalidArgumentError("role group does not exist in this account") from exc
                raise

    @_runtime_bound
    async def get_role_bindings(
        self,
        account_id: str,
        project_id: str,
    ) -> dict[str, str]:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            await self._require_project_row(session, account_pk, project_id)
            roles = await self._role_map(session, account_pk, project_id)
            return roles  # type: ignore[return-value]

    @_runtime_bound
    async def delete_role_binding(
        self,
        account_id: str,
        project_id: str,
        role: ProjectRole,
    ) -> None:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            project = await self._require_role_project(session, account_pk, project_id)
            row = await session.scalar(
                select(OvProjectRoleBinding).where(
                    OvProjectRoleBinding.service_name == self._service_name,
                    OvProjectRoleBinding.account_pk == account_pk,
                    OvProjectRoleBinding.project_id == project_id,
                    OvProjectRoleBinding.role == role,
                )
            )
            if row is None:
                return
            await session.delete(row)
            project.updated_at = utc_now()
            project.revision += 1
            await session.flush()

    async def _validate_parent(
        self,
        session: AsyncSession,
        account_pk: int,
        module: ModuleRecord,
    ) -> None:
        if module.parent_id is None:
            return
        if module.parent_id == module.module_id:
            raise InvalidArgumentError("A module cannot be its own parent")
        parent = await session.scalar(
            select(OvProjectModule).where(
                OvProjectModule.service_name == self._service_name,
                OvProjectModule.account_pk == account_pk,
                OvProjectModule.project_id == module.project_id,
                OvProjectModule.module_id == module.parent_id,
            )
        )
        if parent is None:
            raise InvalidArgumentError("parent_id must reference a module in the same project")
        visited = {module.module_id}
        current = parent
        while current.parent_module_id is not None:
            if current.module_id in visited:
                raise InvalidArgumentError("Module parent relationship would form a cycle")
            visited.add(current.module_id)
            current = await session.scalar(
                select(OvProjectModule).where(
                    OvProjectModule.service_name == self._service_name,
                    OvProjectModule.account_pk == account_pk,
                    OvProjectModule.project_id == module.project_id,
                    OvProjectModule.module_id == current.parent_module_id,
                )
            )
            if current is None:
                raise InvalidArgumentError("Module parent tree is inconsistent")

    def _module_record(self, row: OvProjectModule, account_id: str | None = None) -> ModuleRecord:
        return ModuleRecord(
            module_id=row.module_id,
            project_id=row.project_id,
            account_id=account_id,
            parent_id=row.parent_module_id,
            name=row.name,
            slug=row.slug,
            path=row.path,
            description=row.description,
            sort_order=row.sort_order,
            is_leaf=row.is_leaf,
            status=row.status,
            archived_at=_utc(row.archived_at),
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
            revision=row.revision,
        )

    @staticmethod
    def _apply_module(record: ModuleRecord, row: OvProjectModule) -> None:
        row.parent_module_id = record.parent_id
        row.name = record.name
        row.slug = record.slug
        row.path = record.path
        row.path_hash = _path_hash(record.path)
        row.description = record.description
        row.sort_order = record.sort_order
        row.is_leaf = record.is_leaf
        row.status = record.status
        row.archived_at = _utc(record.archived_at)

    @_runtime_bound
    async def create_module(self, account_id: str, module: ModuleRecord) -> ModuleRecord:
        validate_account_scope(account_id)
        if module.account_id is not None and module.account_id != account_id:
            raise InvalidArgumentError("Record account_id does not match authenticated scope")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            await self._require_project_row(session, account_pk, module.project_id)
            existing = await session.scalar(
                select(OvProjectModule).where(
                    OvProjectModule.service_name == self._service_name,
                    OvProjectModule.account_pk == account_pk,
                    OvProjectModule.project_id == module.project_id,
                    OvProjectModule.module_id == module.module_id,
                )
            )
            if existing is not None:
                if self._module_record(existing) == module:
                    return self._module_record(existing)
                raise AlreadyExistsError(module.module_id, resource_type="module")
            await self._validate_parent(session, account_pk, module)
            now = utc_now()
            row = OvProjectModule(
                service_name=self._service_name,
                account_pk=account_pk,
                project_id=module.project_id,
                module_id=module.module_id,
                parent_module_id=module.parent_id,
                name=module.name,
                slug=module.slug,
                path=module.path,
                path_hash=_path_hash(module.path),
                description=module.description,
                sort_order=module.sort_order,
                is_leaf=module.is_leaf,
                status=module.status,
                revision=module.revision,
                created_at=_utc(module.created_at) or now,
                updated_at=_utc(module.updated_at) or now,
                archived_at=_utc(module.archived_at),
            )
            session.add(row)
            try:
                await session.flush()
            except IntegrityError as exc:
                if "parent_module" in str(exc):
                    raise InvalidArgumentError(
                        "parent_id must reference a module in the same project"
                    ) from exc
                raise AlreadyExistsError(module.module_id, resource_type="module") from exc
            return self._module_record(row, account_id)

    async def _require_module_row(
        self,
        session: AsyncSession,
        account_pk: int,
        project_id: str,
        module_id: str,
        *,
        for_update: bool = False,
    ) -> OvProjectModule:
        validate_project_id(project_id)
        validate_module_id(module_id)
        statement = select(OvProjectModule).where(
            OvProjectModule.service_name == self._service_name,
            OvProjectModule.account_pk == account_pk,
            OvProjectModule.project_id == project_id,
            OvProjectModule.module_id == module_id,
        )
        if for_update:
            statement = statement.with_for_update()
        row = await session.scalar(statement)
        if row is None:
            raise ProjectNotFoundError(project_id, resource_type="module", module_id=module_id)
        return row

    @_runtime_bound
    async def get_module(
        self,
        account_id: str,
        project_id: str,
        module_id: str,
    ) -> ModuleRecord:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_module_row(session, account_pk, project_id, module_id)
            return self._module_record(row, account_id)

    @_runtime_bound
    async def list_modules(self, account_id: str, project_id: str) -> list[ModuleRecord]:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            rows = (
                await session.scalars(
                    select(OvProjectModule)
                    .where(
                        OvProjectModule.service_name == self._service_name,
                        OvProjectModule.account_pk == account_pk,
                        OvProjectModule.project_id == project_id,
                    )
                    .order_by(
                        OvProjectModule.sort_order,
                        OvProjectModule.name,
                        OvProjectModule.module_id,
                    )
                )
            ).all()
            return [self._module_record(row, account_id) for row in rows]

    @_runtime_bound
    async def update_module(
        self,
        account_id: str,
        module: ModuleRecord,
        *,
        expected_revision: int,
    ) -> ModuleRecord:
        validate_account_scope(account_id)
        if expected_revision < 1:
            raise InvalidArgumentError("expected_revision must be positive")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_module_row(
                session,
                account_pk,
                module.project_id,
                module.module_id,
                for_update=True,
            )
            if row.revision != expected_revision:
                raise ProjectConflictError(
                    "Module revision does not match",
                    project_id=module.project_id,
                    module_id=module.module_id,
                    expected_revision=expected_revision,
                    current_revision=row.revision,
                )
            await self._validate_parent(session, account_pk, module)
            self._apply_module(module, row)
            row.updated_at = utc_now()
            row.revision += 1
            await session.flush()
            return self._module_record(row, account_id)

    @_runtime_bound
    async def delete_module(
        self,
        account_id: str,
        project_id: str,
        module_id: str,
    ) -> None:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_module_row(
                session, account_pk, project_id, module_id, for_update=True
            )
            child_count = await session.scalar(
                select(func.count())
                .select_from(OvProjectModule)
                .where(
                    OvProjectModule.service_name == self._service_name,
                    OvProjectModule.account_pk == account_pk,
                    OvProjectModule.project_id == project_id,
                    OvProjectModule.parent_module_id == module_id,
                )
            )
            if child_count:
                raise ProjectConflictError(
                    "Move or delete child modules before deleting this module",
                    project_id=project_id,
                    module_id=module_id,
                )
            await session.delete(row)
            await session.flush()

    # ------------------------------------------------------------------
    # Knowledge attribution and account-shared registration
    # ------------------------------------------------------------------

    @staticmethod
    def _knowledge_record(row: OvProjectKnowledge, account_id: str) -> KnowledgeAttributionRecord:
        return KnowledgeAttributionRecord(
            attribution_id=row.attribution_id,
            uri=row.uri,
            project_id=row.project_id,
            owner_project_id=row.owner_project_id,
            module_id=row.module_id,
            owner_module_id=row.owner_module_id,
            account_id=account_id,
            scope=row.scope,
            area=row.area,
            source_session_id=row.source_session_id,
            distill_task_id=row.distill_task_id,
            published_by=row.published_by,
            tags=list(row.tags or []),
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
            revision=row.revision,
        )

    @_runtime_bound
    async def upsert_knowledge(
        self,
        account_id: str,
        record: KnowledgeAttributionRecord | Mapping[str, Any],
    ) -> KnowledgeAttributionRecord:
        validate_account_scope(account_id)
        data = _mapping(record)
        _account_data(data, account_id)
        data["account_id"] = account_id
        try:
            validated = KnowledgeAttributionRecord.model_validate(data)
        except Exception as exc:
            if isinstance(exc, InvalidArgumentError):
                raise
            raise InvalidArgumentError("Invalid knowledge attribution record") from exc
        incoming = validated.model_dump(mode="json")
        incoming["title"] = data.get("title")
        incoming["published_at"] = data.get("published_at")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            for field in ("project_id", "owner_project_id"):
                project_id = incoming.get(field)
                if project_id is not None:
                    await self._require_project_row(session, account_pk, project_id)
            for project_field, module_field in (
                ("project_id", "module_id"),
                ("owner_project_id", "owner_module_id"),
            ):
                if incoming.get(project_field) is not None and incoming.get(module_field):
                    await self._require_module_row(
                        session,
                        account_pk,
                        incoming[project_field],
                        incoming[module_field],
                    )
            row = await session.scalar(
                select(OvProjectKnowledge)
                .where(
                    OvProjectKnowledge.service_name == self._service_name,
                    OvProjectKnowledge.account_pk == account_pk,
                    OvProjectKnowledge.uri_hash == _sha256(incoming["uri"]),
                )
                .with_for_update()
            )
            now = utc_now()
            if row is None:
                row = OvProjectKnowledge(
                    service_name=self._service_name,
                    account_pk=account_pk,
                    attribution_id=incoming["attribution_id"],
                    uri=incoming["uri"],
                    uri_hash=_sha256(incoming["uri"]),
                    revision=1,
                    created_at=_optional_datetime(incoming["created_at"]) or now,
                )
                session.add(row)
            else:
                incoming["attribution_id"] = row.attribution_id
                row.revision += 1
            row.attribution_id = incoming["attribution_id"]
            row.scope = incoming["scope"]
            row.project_id = incoming["project_id"]
            row.module_id = incoming["module_id"]
            row.owner_project_id = incoming["owner_project_id"]
            row.owner_module_id = incoming["owner_module_id"]
            row.area = incoming["area"]
            row.tags = list(incoming["tags"])
            row.source_session_id = incoming["source_session_id"]
            row.distill_task_id = incoming["distill_task_id"]
            row.published_by = incoming["published_by"]
            if incoming.get("title") is not None:
                row.title = incoming["title"]
            row.updated_at = now
            row.published_at = _optional_datetime(incoming.get("published_at")) or now
            await session.flush()
            return self._knowledge_record(row, account_id)

    @_runtime_bound
    async def list_knowledge(self, account_id: str, **filters: Any) -> dict[str, Any]:
        validate_account_scope(account_id)
        limit = filters.pop("limit", 100)
        cursor = filters.pop("cursor", None)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise InvalidArgumentError("limit must be an integer in 1..1000")
        try:
            offset = 0 if cursor in (None, "") else int(cursor)
        except (TypeError, ValueError) as exc:
            raise InvalidArgumentError("Invalid knowledge list cursor") from exc
        if offset < 0:
            raise InvalidArgumentError("Invalid knowledge list cursor")
        tags = filters.pop("tags", None) or []
        if isinstance(tags, str):
            tags = [tags]
        required_tags = {str(tag) for tag in tags}
        exact = {key: value for key, value in filters.items() if value is not None}
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return {"items": [], "next_cursor": None, "total": 0}
            rows = (
                await session.scalars(
                    select(OvProjectKnowledge)
                    .where(
                        OvProjectKnowledge.service_name == self._service_name,
                        OvProjectKnowledge.account_pk == account_pk,
                    )
                    .order_by(OvProjectKnowledge.created_at, OvProjectKnowledge.attribution_id)
                )
            ).all()
            matched = []
            for row in rows:
                record = self._knowledge_record(row, account_id)
                raw = record.model_dump(mode="json")
                if any(raw.get(key) != value for key, value in exact.items()):
                    continue
                if not required_tags.issubset({str(tag) for tag in row.tags or []}):
                    continue
                matched.append(row)
            total = len(matched)
            page = matched[offset : offset + limit]
            next_offset = offset + len(page)
            return {
                "items": [self._knowledge_record(row, account_id) for row in page],
                "next_cursor": str(next_offset) if next_offset < total else None,
                "total": total,
            }

    async def _optional_account_pk(self, session: AsyncSession, account_id: str) -> int | None:
        return await session.scalar(
            select(Account.account_pk).where(
                Account.service_name == self._service_name,
                Account.account_id == account_id,
            )
        )

    def _shared_registration_view(self, row: OvProjectSharedRegistration) -> dict[str, Any]:
        data = deepcopy(row.registration_json or {})
        data["revision"] = row.revision
        data.setdefault("registered_at", _iso(row.registered_at))
        data.pop("account_pk", None)
        return _json_value(data)

    @_runtime_bound
    async def get_shared_registration(self, account_id: str) -> dict[str, Any] | None:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return None
            row = await session.scalar(
                select(OvProjectSharedRegistration).where(
                    OvProjectSharedRegistration.service_name == self._service_name,
                    OvProjectSharedRegistration.account_pk == account_pk,
                )
            )
            return self._shared_registration_view(row) if row is not None else None

    @_runtime_bound
    async def get_shared_provision(self, account_id: str) -> dict[str, Any] | None:
        return await self.get_shared_registration(account_id)

    @_runtime_bound
    async def upsert_shared_registration(
        self, account_id: str, record: Mapping[str, Any]
    ) -> dict[str, Any]:
        validate_account_scope(account_id)
        data = _mapping(record)
        _account_data(data, account_id)
        if data.get("uri") != "viking://resources/shared":
            raise InvalidArgumentError("Shared registration URI must be viking://resources/shared")
        data["account_id"] = account_id
        data.pop("account_pk", None)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await session.scalar(
                select(OvProjectSharedRegistration)
                .where(
                    OvProjectSharedRegistration.service_name == self._service_name,
                    OvProjectSharedRegistration.account_pk == account_pk,
                )
                .with_for_update()
            )
            now = utc_now()
            if row is None:
                row = OvProjectSharedRegistration(
                    service_name=self._service_name,
                    account_pk=account_pk,
                    uri=data["uri"],
                    adopted=bool(data.get("adopted", False)),
                    registered_by=data.get("registered_by"),
                    registration_json=data,
                    revision=1,
                    registered_at=_optional_datetime(data.get("registered_at")) or now,
                    created_at=now,
                    updated_at=now,
                )
                session.add(row)
            else:
                row.uri = data["uri"]
                row.adopted = bool(data.get("adopted", row.adopted))
                row.registered_by = data.get("registered_by", row.registered_by)
                row.revision += 1
                row.updated_at = now
                if data.get("registered_at") is None:
                    data["registered_at"] = _iso(row.registered_at)
            data["revision"] = row.revision
            data.setdefault("registered_at", _iso(row.registered_at))
            row.registration_json = data
            await session.flush()
            return self._shared_registration_view(row)

    @_runtime_bound
    async def register_shared_provision(
        self, account_id: str, record: Mapping[str, Any]
    ) -> dict[str, Any]:
        existing = await self.get_shared_registration(account_id)
        if existing is not None:
            return existing
        return await self.upsert_shared_registration(account_id, record)

    # ------------------------------------------------------------------
    # Distillation tasks
    # ------------------------------------------------------------------

    def _distill_task(self, row: OvProjectDistillTask) -> DistillTask | Any:
        data = deepcopy(row.task_json or {})
        if "revision" in data and "published_uris" not in data:
            from openviking.server.projects.models import DistillTaskRecord

            data.update(
                {
                    "task_id": row.task_id,
                    "project_id": row.project_id,
                    "module_id": row.module_id,
                    "requester_user_id": row.requester_user_id,
                    "kind": row.kind,
                    "status": row.status,
                    "session_ids": row.session_ids or [],
                    "template_id": row.template_id,
                    "area": row.area,
                    "instructions": row.instructions,
                    "idempotency_key": row.idempotency_key,
                    "revision": row.revision,
                    "created_at": _iso(row.created_at),
                    "updated_at": _iso(row.updated_at),
                }
            )
            return DistillTaskRecord.model_validate(data)
        candidates = [
            DistillCandidate(**candidate) if isinstance(candidate, Mapping) else candidate
            for candidate in (row.candidates or [])
        ]
        return DistillTask(
            task_id=row.task_id,
            account_id=data.get("account_id", ""),
            project_id=row.project_id,
            requester_user_id=row.requester_user_id,
            session_ids=list(row.session_ids or []),
            module_id=row.module_id or "",
            kind=row.kind,
            area=row.area,
            status=row.status,
            idempotency_key=row.idempotency_key or "",
            instructions=row.instructions,
            template_id=row.template_id,
            candidates=candidates,
            published_uris=list(row.result_uris or []),
            error=row.error_message,
            created_at=_iso(row.created_at),
            updated_at=_iso(row.updated_at),
            version=row.revision,
        )

    def _apply_distill_task(self, row: OvProjectDistillTask, data: dict[str, Any]) -> None:
        row.project_id = data["project_id"]
        row.module_id = data.get("module_id")
        row.requester_user_id = data["requester_user_id"]
        row.kind = data.get("kind", "distill")
        row.status = data.get("status", "queued")
        row.session_ids = list(data.get("session_ids") or [])
        row.template_id = data.get("template_id")
        row.area = data.get("area", "team")
        row.instructions = data.get("instructions") or ""
        row.input_ciphertext = data.get("input_ciphertext")
        row.draft_ciphertext = data.get("draft_ciphertext")
        row.candidates = _json_value(data.get("candidates") or [])
        row.progress = _json_value(data.get("progress") or {})
        row.result_uri = data.get("result_uri")
        row.result_uris = list(data.get("published_uris") or data.get("result_uris") or [])
        row.error_code = data.get("error_code")
        row.error_message = data.get("error_message") or data.get("error")
        row.idempotency_key = data.get("idempotency_key") or None
        row.idempotency_hash = _sha256(row.idempotency_key) if row.idempotency_key else None
        row.started_at = _optional_datetime(data.get("started_at"))
        row.finished_at = _optional_datetime(data.get("finished_at"))
        row.cancelled_at = _optional_datetime(data.get("cancelled_at"))
        row.published_at = _optional_datetime(data.get("published_at"))
        data["version"] = row.revision
        data["revision"] = row.revision
        row.task_json = _json_value(data)

    @_runtime_bound
    async def create_distill_task(self, task: Any) -> DistillTask:
        data = _mapping(task)
        account_id = validate_account_scope(data.get("account_id"))
        _account_data(data, account_id)
        validate_project_id(data["project_id"])
        task_id = data["task_id"]
        requester = data["requester_user_id"]
        key = data.get("idempotency_key") or ""
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            await self._require_project_row(session, account_pk, data["project_id"])
            if data.get("module_id"):
                await self._require_module_row(
                    session, account_pk, data["project_id"], data["module_id"]
                )
            existing = await session.scalar(
                select(OvProjectDistillTask).where(
                    OvProjectDistillTask.service_name == self._service_name,
                    OvProjectDistillTask.account_pk == account_pk,
                    OvProjectDistillTask.task_id == task_id,
                )
            )
            if existing is not None:
                stored = deepcopy(existing.task_json or {})
                stored.pop("revision", None)
                stored.pop("version", None)
                incoming = deepcopy(data)
                incoming.pop("revision", None)
                incoming.pop("version", None)
                if stored != incoming:
                    raise AlreadyExistsError(task_id, resource_type="distill_task")
                return self._distill_task(existing)
            if key:
                duplicate = await session.scalar(
                    select(OvProjectDistillTask).where(
                        OvProjectDistillTask.service_name == self._service_name,
                        OvProjectDistillTask.account_pk == account_pk,
                        OvProjectDistillTask.requester_user_id == requester,
                        OvProjectDistillTask.project_id == data["project_id"],
                        OvProjectDistillTask.idempotency_hash == _sha256(key),
                    )
                )
                if duplicate is not None:
                    return self._distill_task(duplicate)
            active = (
                await session.scalars(
                    select(OvProjectDistillTask).where(
                        OvProjectDistillTask.service_name == self._service_name,
                        OvProjectDistillTask.account_pk == account_pk,
                        OvProjectDistillTask.status.in_(ACTIVE_STATUSES),
                    )
                )
            ).all()
            requested_sessions = set(data.get("session_ids") or [])
            if any(requested_sessions.intersection(row.session_ids or []) for row in active):
                raise ProjectConflictError(
                    "An active distillation task already covers one or more sessions",
                    project_id=data["project_id"],
                )
            now = utc_now()
            row = OvProjectDistillTask(
                service_name=self._service_name,
                account_pk=account_pk,
                task_id=task_id,
                revision=1,
                created_at=_optional_datetime(data.get("created_at")) or now,
                updated_at=_optional_datetime(data.get("updated_at")) or now,
            )
            session.add(row)
            self._apply_distill_task(row, data)
            try:
                await session.flush()
            except IntegrityError as exc:
                raise AlreadyExistsError(task_id, resource_type="distill_task") from exc
            return self._distill_task(row)

    @_runtime_bound
    async def get_distill_task(self, account_id: str, task_id: str) -> DistillTask | None:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return None
            row = await session.scalar(
                select(OvProjectDistillTask).where(
                    OvProjectDistillTask.service_name == self._service_name,
                    OvProjectDistillTask.account_pk == account_pk,
                    OvProjectDistillTask.task_id == task_id,
                )
            )
            return self._distill_task(row) if row is not None else None

    @_runtime_bound
    async def find_distill_by_idempotency(
        self,
        account_id: str,
        requester_user_id: str,
        project_id: str,
        key: str,
    ) -> DistillTask | None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if not key:
            return None
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return None
            row = await session.scalar(
                select(OvProjectDistillTask).where(
                    OvProjectDistillTask.service_name == self._service_name,
                    OvProjectDistillTask.account_pk == account_pk,
                    OvProjectDistillTask.requester_user_id == requester_user_id,
                    OvProjectDistillTask.project_id == project_id,
                    OvProjectDistillTask.idempotency_hash == _sha256(key),
                )
            )
            return self._distill_task(row) if row is not None else None

    @_runtime_bound
    async def has_active_distill_for_sessions(
        self, account_id: str, session_ids: list[str]
    ) -> bool:
        wanted = set(session_ids)
        if not wanted:
            return False
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return False
            rows = (
                await session.scalars(
                    select(OvProjectDistillTask).where(
                        OvProjectDistillTask.service_name == self._service_name,
                        OvProjectDistillTask.account_pk == account_pk,
                        OvProjectDistillTask.status.in_(ACTIVE_STATUSES),
                    )
                )
            ).all()
            return any(wanted.intersection(row.session_ids or []) for row in rows)

    @_runtime_bound
    async def list_active_for_session(
        self,
        account_id: str,
        session_id: str,
        *,
        requester_user_id: str | None = None,
    ) -> list[Any]:
        validate_account_scope(account_id)
        if not session_id:
            return []
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return []
            predicates = [
                OvProjectDistillTask.service_name == self._service_name,
                OvProjectDistillTask.account_pk == account_pk,
                OvProjectDistillTask.status.in_(ACTIVE_STATUSES),
            ]
            if requester_user_id is not None:
                predicates.append(OvProjectDistillTask.requester_user_id == requester_user_id)
            rows = (
                await session.scalars(
                    select(OvProjectDistillTask)
                    .where(*predicates)
                    .order_by(OvProjectDistillTask.created_at, OvProjectDistillTask.task_id)
                )
            ).all()
            return [
                self._distill_task(row) for row in rows if session_id in (row.session_ids or [])
            ]

    @_runtime_bound
    async def update_distill_task(self, task: Any) -> DistillTask:
        data = _mapping(task)
        account_id = validate_account_scope(data.get("account_id"))
        _account_data(data, account_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            await self._require_project_row(session, account_pk, data["project_id"])
            if data.get("module_id"):
                await self._require_module_row(
                    session, account_pk, data["project_id"], data["module_id"]
                )
            row = await session.scalar(
                select(OvProjectDistillTask)
                .where(
                    OvProjectDistillTask.service_name == self._service_name,
                    OvProjectDistillTask.account_pk == account_pk,
                    OvProjectDistillTask.task_id == data["task_id"],
                )
                .with_for_update()
            )
            if row is None:
                raise ProjectNotFoundError(
                    data.get("project_id") or "",
                    resource_type="distill_task",
                    module_id=data["task_id"],
                )
            if row.project_id != data["project_id"]:
                raise InvalidArgumentError("distill task project binding is immutable")
            incoming_version = int(data.get("version") or data.get("revision") or row.revision)
            if incoming_version not in {row.revision, row.revision + 1}:
                raise ProjectConflictError(
                    "Distill task version does not match",
                    expected_revision=row.revision + 1,
                    current_revision=row.revision,
                )
            if incoming_version == row.revision:
                stored_data = deepcopy(row.task_json or {})
                stored_data.pop("revision", None)
                stored_data.pop("version", None)
                incoming_data = deepcopy(data)
                incoming_data.pop("revision", None)
                incoming_data.pop("version", None)
                if stored_data != incoming_data:
                    raise ProjectConflictError(
                        "Distill task version must be incremented before update",
                        expected_revision=row.revision + 1,
                        current_revision=row.revision,
                    )
            if incoming_version == row.revision + 1:
                row.revision = incoming_version
            row.updated_at = _optional_datetime(data.get("updated_at")) or utc_now()
            self._apply_distill_task(row, data)
            await session.flush()
            return self._distill_task(row)

    async def create_task(self, account_id: Any, task: Any | None = None):
        if task is None:
            task_data = _mapping(account_id)
        else:
            task_data = _mapping(task)
            task_data["account_id"] = validate_account_scope(account_id)
        return await self.create_distill_task(task_data)

    async def get_task(self, account_id: str, task_id: str):
        return await self.get_distill_task(account_id, task_id)

    async def get_task_by_idempotency(
        self, account_id: str, requester_user_id: str, project_id: str, key: str
    ):
        return await self.find_distill_by_idempotency(
            account_id, requester_user_id, project_id, key
        )

    async def update_task(self, task: Any):
        return await self.update_distill_task(task)

    # ------------------------------------------------------------------
    # Session bindings and module-content projection
    # ------------------------------------------------------------------

    @staticmethod
    def _session_record(row: OvProjectSessionBinding, account_id: str) -> SessionBindingRecord:
        return SessionBindingRecord(
            session_id=row.session_id,
            project_id=row.project_id,
            module_id=row.module_id,
            account_id=account_id,
            owner_user_id=row.owner_user_id,
            peer_id=row.peer_id,
            created_at=_utc(row.created_at),
            updated_at=_utc(row.updated_at),
            last_message_at=_utc(row.last_message_at),
            revision=row.revision,
        )

    @_runtime_bound
    async def upsert_session_binding(
        self,
        account_id: str,
        record: SessionBindingRecord | Mapping[str, Any],
    ) -> SessionBindingRecord:
        validate_account_scope(account_id)
        data = _mapping(record)
        _account_data(data, account_id)
        data["account_id"] = account_id
        try:
            validated = SessionBindingRecord.model_validate(data)
        except Exception as exc:
            if isinstance(exc, InvalidArgumentError):
                raise
            raise InvalidArgumentError("Invalid session binding record") from exc
        incoming = validated.model_dump(mode="json")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            await self._require_project_row(session, account_pk, incoming["project_id"])
            module = await self._require_module_row(
                session, account_pk, incoming["project_id"], incoming["module_id"]
            )
            row = await session.scalar(
                select(OvProjectSessionBinding)
                .where(
                    OvProjectSessionBinding.service_name == self._service_name,
                    OvProjectSessionBinding.account_pk == account_pk,
                    OvProjectSessionBinding.session_id == incoming["session_id"],
                )
                .with_for_update()
            )
            now = utc_now()
            if row is None:
                row = OvProjectSessionBinding(
                    service_name=self._service_name,
                    account_pk=account_pk,
                    session_id=incoming["session_id"],
                    project_id=module.project_id,
                    revision=1,
                    created_at=_optional_datetime(incoming["created_at"]) or now,
                )
                session.add(row)
            else:
                if row.project_id != incoming["project_id"]:
                    raise InvalidArgumentError("session project binding is immutable")
                if not incoming.get("owner_user_id"):
                    incoming["owner_user_id"] = row.owner_user_id
                if incoming.get("last_message_at") is None:
                    incoming["last_message_at"] = _iso(row.last_message_at)
                row.revision += 1
            row.module_id = incoming["module_id"]
            row.owner_user_id = incoming.get("owner_user_id")
            row.peer_id = incoming.get("peer_id")
            row.updated_at = now
            row.last_message_at = _optional_datetime(incoming.get("last_message_at"))
            await session.flush()
            return self._session_record(row, account_id)

    @_runtime_bound
    async def get_session_binding(
        self, account_id: str, session_id: str
    ) -> SessionBindingRecord | None:
        validate_account_scope(account_id)
        if not session_id:
            raise InvalidArgumentError("session_id is required")
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return None
            row = await session.scalar(
                select(OvProjectSessionBinding).where(
                    OvProjectSessionBinding.service_name == self._service_name,
                    OvProjectSessionBinding.account_pk == account_pk,
                    OvProjectSessionBinding.session_id == session_id,
                )
            )
            return self._session_record(row, account_id) if row is not None else None

    @_runtime_bound
    async def list_session_bindings(
        self,
        account_id: str,
        project_id: str,
        *,
        module_id: str | None = None,
        owner_user_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> list[SessionBindingRecord]:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        try:
            offset = int(cursor or "0")
        except (TypeError, ValueError) as exc:
            raise InvalidArgumentError("cursor must be a numeric row offset") from exc
        if offset < 0:
            raise InvalidArgumentError("cursor must be a non-negative row offset")
        page_size = max(1, min(limit, 200))
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return []
            predicates = [
                OvProjectSessionBinding.service_name == self._service_name,
                OvProjectSessionBinding.account_pk == account_pk,
                OvProjectSessionBinding.project_id == project_id,
            ]
            if module_id:
                predicates.append(OvProjectSessionBinding.module_id == module_id)
            if owner_user_id:
                predicates.append(OvProjectSessionBinding.owner_user_id == owner_user_id)
            rows = (
                await session.scalars(
                    select(OvProjectSessionBinding)
                    .where(*predicates)
                    .order_by(
                        func.coalesce(
                            OvProjectSessionBinding.last_message_at,
                            OvProjectSessionBinding.updated_at,
                            OvProjectSessionBinding.created_at,
                        ).desc(),
                        OvProjectSessionBinding.session_id.desc(),
                    )
                    .offset(offset)
                    .limit(page_size)
                )
            ).all()
            return [self._session_record(row, account_id) for row in rows]

    @_runtime_bound
    async def delete_session_binding(self, account_id: str, session_id: str) -> None:
        validate_account_scope(account_id)
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return
            row = await session.scalar(
                select(OvProjectSessionBinding).where(
                    OvProjectSessionBinding.service_name == self._service_name,
                    OvProjectSessionBinding.account_pk == account_pk,
                    OvProjectSessionBinding.session_id == session_id,
                )
            )
            if row is not None:
                await session.delete(row)
                await session.flush()

    @_runtime_bound
    async def has_module_content(self, account_id: str, project_id: str, module_id: str) -> bool:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        validate_module_id(module_id)
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return False
            scope = (
                OvProjectSessionBinding.service_name == self._service_name,
                OvProjectSessionBinding.account_pk == account_pk,
                OvProjectSessionBinding.project_id == project_id,
                OvProjectSessionBinding.module_id == module_id,
            )
            if await session.scalar(select(OvProjectSessionBinding.id).where(*scope)):
                return True
            knowledge = await session.scalar(
                select(OvProjectKnowledge.id).where(
                    OvProjectKnowledge.service_name == self._service_name,
                    OvProjectKnowledge.account_pk == account_pk,
                    OvProjectKnowledge.project_id == project_id,
                    OvProjectKnowledge.module_id == module_id,
                )
            )
            if knowledge is not None:
                return True
            owned_knowledge = await session.scalar(
                select(OvProjectKnowledge.id).where(
                    OvProjectKnowledge.service_name == self._service_name,
                    OvProjectKnowledge.account_pk == account_pk,
                    OvProjectKnowledge.owner_project_id == project_id,
                    OvProjectKnowledge.owner_module_id == module_id,
                )
            )
            if owned_knowledge is not None:
                return True
            distilled = await session.scalar(
                select(OvProjectDistillTask.id).where(
                    OvProjectDistillTask.service_name == self._service_name,
                    OvProjectDistillTask.account_pk == account_pk,
                    OvProjectDistillTask.project_id == project_id,
                    OvProjectDistillTask.module_id == module_id,
                )
            )
            if distilled is not None:
                return True
            child = await session.scalar(
                select(OvProjectModule.id).where(
                    OvProjectModule.service_name == self._service_name,
                    OvProjectModule.account_pk == account_pk,
                    OvProjectModule.project_id == project_id,
                    OvProjectModule.parent_module_id == module_id,
                )
            )
            return child is not None

    # ------------------------------------------------------------------
    # Manifest snapshots and files
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_snapshot(data: dict[str, Any]) -> None:
        head_sha = data.get("head_sha") or data.get("commit_sha")
        if head_sha is not None:
            data["head_sha"] = head_sha
            data["commit_sha"] = head_sha

    def _snapshot_view(self, row: OvProjectManifestSnapshot, account_id: str) -> dict[str, Any]:
        data = deepcopy(row.snapshot_json or {})
        data.update(
            {
                "snapshot_id": row.snapshot_id,
                "project_id": row.project_id,
                "source": row.source,
                "owner_user_id": row.owner_user_id,
                "workspace_id": row.workspace_id,
                "head_sha": row.head_sha,
                "commit_sha": row.commit_sha,
                "manifest_hash": row.manifest_hash,
                "status": row.status,
                "file_count": row.file_count,
                "reported_file_count": row.reported_file_count,
                "ignored_file_count": row.ignored_file_count,
                "error_message": row.error_message,
                "revision": row.revision,
                "created_at": _iso(row.created_at),
            }
        )
        if row.completed_at is not None:
            data["completed_at"] = _iso(row.completed_at)
        return _json_value(data)

    def _apply_snapshot(self, row: OvProjectManifestSnapshot, data: dict[str, Any]) -> None:
        self._normalize_snapshot(data)
        row.source = data.get("source") or row.source or "local"
        row.owner_user_id = data.get("owner_user_id")
        row.workspace_id = data.get("workspace_id")
        row.git_root_relative = data.get("git_root_relative")
        row.branch = data.get("branch")
        row.head_sha = data.get("head_sha")
        row.commit_sha = data.get("commit_sha")
        row.manifest_hash = data.get("manifest_hash")
        row.dirty = bool(data.get("dirty", False))
        row.status = data.get("status") or "receiving"
        row.file_count = int(data.get("file_count") or 0)
        row.reported_file_count = int(data.get("reported_file_count") or 0)
        row.ignored_file_count = int(data.get("ignored_file_count") or 0)
        row.error_message = data.get("error_message")
        row.completed_at = _optional_datetime(data.get("completed_at"))
        row.snapshot_json = _json_value(data)

    async def _snapshot_row(
        self,
        session: AsyncSession,
        account_pk: int,
        project_id: str,
        snapshot_id: str,
        *,
        for_update: bool = False,
    ) -> OvProjectManifestSnapshot | None:
        statement = select(OvProjectManifestSnapshot).where(
            OvProjectManifestSnapshot.service_name == self._service_name,
            OvProjectManifestSnapshot.account_pk == account_pk,
            OvProjectManifestSnapshot.project_id == project_id,
            OvProjectManifestSnapshot.snapshot_id == snapshot_id,
        )
        if for_update:
            statement = statement.with_for_update()
        return await session.scalar(statement)

    async def _replace_files(
        self,
        session: AsyncSession,
        account_pk: int,
        project_id: str,
        snapshot_id: str,
        files: Sequence[Mapping[str, Any]],
    ) -> int:
        existing = (
            await session.scalars(
                select(OvProjectManifestFile).where(
                    OvProjectManifestFile.service_name == self._service_name,
                    OvProjectManifestFile.account_pk == account_pk,
                    OvProjectManifestFile.project_id == project_id,
                    OvProjectManifestFile.snapshot_id == snapshot_id,
                )
            )
        ).all()
        for row in existing:
            await session.delete(row)
        await session.flush()
        for index, raw in enumerate(files):
            data = _mapping(raw)
            path = data.get("path")
            if not isinstance(path, str) or not path:
                raise InvalidArgumentError("Manifest file path is required")
            session.add(
                OvProjectManifestFile(
                    service_name=self._service_name,
                    account_pk=account_pk,
                    file_id=str(data.get("file_id") or f"{snapshot_id}:{index}"),
                    project_id=project_id,
                    snapshot_id=snapshot_id,
                    path=path,
                    path_hash=_path_hash(path),
                    old_path=data.get("old_path"),
                    file_type=data.get("type") or data.get("file_type") or "file",
                    size_bytes=int(data.get("size", data.get("size_bytes")) or 0),
                    blob_sha=data.get("blob_sha"),
                    content_sha256=data.get("content_sha256"),
                    change_status=data.get("change_status"),
                    language=data.get("language"),
                    row_json=_json_value(data),
                    revision=1,
                    created_at=utc_now(),
                )
            )
        await session.flush()
        return len(files)

    @_runtime_bound
    async def create_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot: Mapping[str, Any],
        files: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any] | None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        data = _mapping(snapshot)
        _account_data(data, account_id)
        if data.get("project_id") not in (None, project_id):
            raise InvalidArgumentError("snapshot project_id does not match URL scope")
        data["project_id"] = project_id
        data["account_id"] = account_id
        snapshot_id = data.get("snapshot_id")
        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise InvalidArgumentError("snapshot_id is required")
        self._normalize_snapshot(data)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            await self._require_project_row(session, account_pk, project_id)
            row = await self._snapshot_row(
                session, account_pk, project_id, snapshot_id, for_update=True
            )
            if row is not None:
                return self._snapshot_view(row, account_id)
            now = utc_now()
            row = OvProjectManifestSnapshot(
                service_name=self._service_name,
                account_pk=account_pk,
                project_id=project_id,
                snapshot_id=snapshot_id,
                source=data.get("source") or "local",
                revision=1,
                created_at=_optional_datetime(data.get("created_at")) or now,
            )
            session.add(row)
            self._apply_snapshot(row, data)
            await session.flush()
            await self._replace_files(session, account_pk, project_id, snapshot_id, files)
            return self._snapshot_view(row, account_id)

    @_runtime_bound
    async def get_snapshot(
        self, account_id: str, project_id: str, snapshot_id: str
    ) -> dict[str, Any] | None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None or not snapshot_id:
                return None
            row = await self._snapshot_row(session, account_pk, project_id, snapshot_id)
            return self._snapshot_view(row, account_id) if row is not None else None

    @_runtime_bound
    async def find_snapshot(
        self, account_id: str, project_id: str, **filters: Any
    ) -> dict[str, Any] | None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        normalized = {key: value for key, value in filters.items() if value is not None}
        if "head_sha" in normalized and "commit_sha" not in normalized:
            normalized["commit_sha"] = normalized["head_sha"]
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return None
            predicates = [
                OvProjectManifestSnapshot.service_name == self._service_name,
                OvProjectManifestSnapshot.account_pk == account_pk,
                OvProjectManifestSnapshot.project_id == project_id,
            ]
            rows = (
                await session.scalars(
                    select(OvProjectManifestSnapshot)
                    .where(*predicates)
                    .order_by(
                        OvProjectManifestSnapshot.created_at.desc(),
                        OvProjectManifestSnapshot.snapshot_id.desc(),
                    )
                )
            ).all()
            for row in rows:
                view = self._snapshot_view(row, account_id)
                if all(view.get(key) == value for key, value in normalized.items()):
                    return view
            return None

    @_runtime_bound
    async def list_snapshots(
        self,
        account_id: str,
        project_id: str,
        *,
        source: str | None = None,
        owner_user_id: str | None = None,
        workspace_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
        **filters: Any,
    ) -> list[dict[str, Any]]:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        try:
            offset = int(cursor or "0")
        except (TypeError, ValueError) as exc:
            raise InvalidArgumentError("cursor must be a numeric row offset") from exc
        if offset < 0:
            raise InvalidArgumentError("cursor must be a non-negative row offset")
        expected = {
            "source": source,
            "owner_user_id": owner_user_id,
            "workspace_id": workspace_id,
            "status": status,
            **filters,
        }
        expected = {key: value for key, value in expected.items() if value is not None}
        page_size = max(1, min(limit, 200))
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return []
            rows = (
                await session.scalars(
                    select(OvProjectManifestSnapshot)
                    .where(
                        OvProjectManifestSnapshot.service_name == self._service_name,
                        OvProjectManifestSnapshot.account_pk == account_pk,
                        OvProjectManifestSnapshot.project_id == project_id,
                    )
                    .order_by(
                        OvProjectManifestSnapshot.created_at.desc(),
                        OvProjectManifestSnapshot.snapshot_id.desc(),
                    )
                )
            ).all()
            items = []
            for row in rows:
                view = self._snapshot_view(row, account_id)
                if all(view.get(key) == value for key, value in expected.items()):
                    items.append(view)
            return items[offset : offset + page_size]

    @_runtime_bound
    async def complete_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
        snapshot: Mapping[str, Any],
        files: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any] | None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        data = _mapping(snapshot)
        _account_data(data, account_id)
        if data.get("project_id") not in (None, project_id):
            raise InvalidArgumentError("snapshot project_id does not match URL scope")
        data["project_id"] = project_id
        data["account_id"] = account_id
        data["snapshot_id"] = snapshot_id
        self._normalize_snapshot(data)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._snapshot_row(
                session, account_pk, project_id, snapshot_id, for_update=True
            )
            if row is None:
                return None
            if row.status == "ready":
                return self._snapshot_view(row, account_id)
            row.revision += 1
            self._apply_snapshot(row, data)
            await session.flush()
            await self._replace_files(session, account_pk, project_id, snapshot_id, files)
            return self._snapshot_view(row, account_id)

    @_runtime_bound
    async def fail_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
        error: str,
    ) -> None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._snapshot_row(
                session, account_pk, project_id, snapshot_id, for_update=True
            )
            if row is None or row.status in {"ready", "failed"}:
                return
            row.status = "failed"
            row.error_message = str(error)[:2000]
            row.revision += 1
            data = deepcopy(row.snapshot_json or {})
            now = utc_now()
            data.update(
                {
                    "status": "failed",
                    "error_message": row.error_message,
                    "updated_at": now.isoformat(),
                    "revision": row.revision,
                }
            )
            row.snapshot_json = data
            await session.flush()

    @_runtime_bound
    async def list_manifest_files(
        self, account_id: str, project_id: str, snapshot_id: str
    ) -> list[dict[str, Any]]:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return []
            snapshot = await self._snapshot_row(session, account_pk, project_id, snapshot_id)
            if snapshot is None:
                return []
            rows = (
                await session.scalars(
                    select(OvProjectManifestFile)
                    .where(
                        OvProjectManifestFile.service_name == self._service_name,
                        OvProjectManifestFile.account_pk == account_pk,
                        OvProjectManifestFile.project_id == project_id,
                        OvProjectManifestFile.snapshot_id == snapshot_id,
                    )
                    .order_by(OvProjectManifestFile.id)
                )
            ).all()
            return [deepcopy(row.row_json) for row in rows]

    @_runtime_bound
    async def replace_manifest_files(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
        files: Sequence[Mapping[str, Any]],
    ) -> int:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._snapshot_row(
                session, account_pk, project_id, snapshot_id, for_update=True
            )
            if row is None:
                return 0
            count = await self._replace_files(session, account_pk, project_id, snapshot_id, files)
            row.revision += 1
            await session.flush()
            return count

    @_runtime_bound
    async def prune_snapshots(
        self,
        account_id: str,
        project_id: str,
        *,
        keep: int,
        **filters: Any,
    ) -> int:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 0:
            raise InvalidArgumentError("keep must be a non-negative integer")
        normalized = {key: value for key, value in filters.items() if value is not None}
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return 0
            predicates = [
                OvProjectManifestSnapshot.service_name == self._service_name,
                OvProjectManifestSnapshot.account_pk == account_pk,
                OvProjectManifestSnapshot.project_id == project_id,
                OvProjectManifestSnapshot.status != "receiving",
            ]
            rows = (
                await session.scalars(
                    select(OvProjectManifestSnapshot)
                    .where(*predicates)
                    .order_by(
                        OvProjectManifestSnapshot.created_at.desc(),
                        OvProjectManifestSnapshot.snapshot_id.desc(),
                    )
                )
            ).all()
            matched = [
                row
                for row in rows
                if all(
                    self._snapshot_view(row, account_id).get(key) == value
                    for key, value in normalized.items()
                )
            ]
            removed = matched[keep:]
            for row in removed:
                await session.delete(row)
            await session.flush()
            return len(removed)

    # ------------------------------------------------------------------
    # Git credential ciphertext and synchronization projection
    # ------------------------------------------------------------------

    @_runtime_bound
    async def save_git_credentials(
        self,
        account_id: str,
        project_id: str,
        *,
        credential_ref: str,
        ciphertext: str,
    ) -> None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if not credential_ref or not ciphertext:
            raise InvalidArgumentError("credential_ref and ciphertext are required")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_project_row(session, account_pk, project_id, for_update=True)
            if row.git_credential_ref != credential_ref:
                raise ProjectConflictError(
                    "Credential reference is no longer current",
                    project_id=project_id,
                )
            row.git_credential_ciphertext = ciphertext
            await session.flush()

    @_runtime_bound
    async def get_git_credentials(
        self, account_id: str, project_id: str, *, credential_ref: str | None = None
    ) -> dict[str, Any] | None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._transaction() as session:
            account_pk = await self._optional_account_pk(session, account_id)
            if account_pk is None:
                return None
            row = await self._require_project_row(session, account_pk, project_id)
            expected_ref = credential_ref or row.git_credential_ref
            if not expected_ref or row.git_credential_ref != expected_ref:
                return None
            if not row.git_credential_ciphertext:
                return None
            return {
                "project_id": project_id,
                "credential_ref": expected_ref,
                "ciphertext": row.git_credential_ciphertext,
            }

    @_runtime_bound
    async def delete_git_credentials(
        self,
        account_id: str,
        project_id: str,
        *,
        credential_ref: str | None = None,
    ) -> None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_project_row(session, account_pk, project_id, for_update=True)
            if credential_ref and row.git_credential_ref not in (None, credential_ref):
                return
            row.git_credential_ciphertext = None
            if credential_ref is None:
                row.git_credential_ref = None
            await session.flush()

    @_runtime_bound
    async def record_git_sync(
        self,
        account_id: str,
        project_id: str,
        *,
        status: str,
        branch: str,
        head_sha: str | None,
        previous_head_sha: str | None,
        error: str | None,
    ) -> None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if status not in {"not_configured", "queued", "cloning", "pulling", "ready", "error"}:
            raise InvalidArgumentError(f"Unsupported Git status: {status}")
        if not branch or len(branch) > 200:
            raise InvalidArgumentError("Invalid Git branch")
        if head_sha is not None and (not isinstance(head_sha, str) or len(head_sha) > 64):
            raise InvalidArgumentError("Invalid Git commit SHA")
        async with self._transaction() as session:
            account_pk = await self._account_pk(session, account_id)
            row = await self._require_project_row(session, account_pk, project_id, for_update=True)
            row.git_status = status
            row.git_branch = branch
            row.git_commit_sha = head_sha or row.git_commit_sha
            row.git_last_synced_at = utc_now()
            row.git_last_error_sanitized = error[:2000] if error else None
            row.updated_at = utc_now()
            row.revision += 1
            await session.flush()
