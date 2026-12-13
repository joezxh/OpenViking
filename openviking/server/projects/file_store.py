# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Atomic JSON file implementation of the project control-plane store."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict, is_dataclass
from pathlib import Path, PurePosixPath
from typing import Any, AsyncIterator, Mapping, Protocol, Sequence, TypeVar, get_args

from pydantic import BaseModel, ValidationError

from openviking.server.projects.models import (
    DistillTaskRecord,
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
from openviking.server.projects.store import (
    ProjectConflictError,
    ProjectNotFoundError,
    ProjectStore,
)
from openviking_cli.exceptions import (
    AlreadyExistsError,
    FailedPreconditionError,
    InvalidArgumentError,
)

PROJECT_CONTROL_PLANE_PREFIX = "project-control-plane"
PROJECTS_DOCUMENT = "projects"
MODULES_DOCUMENT = "modules"
ROLE_BINDINGS_DOCUMENT = "role-bindings"
KNOWLEDGE_DOCUMENT = "knowledge"
SHARED_REGISTRATIONS_DOCUMENT = "shared-registrations"
DISTILL_TASKS_DOCUMENT = "distill-tasks"
SESSION_BINDINGS_DOCUMENT = "session-bindings"
MANIFEST_SNAPSHOTS_DOCUMENT = "manifest-snapshots"
MANIFEST_FILES_DOCUMENT = "manifest-files"
GIT_CREDENTIALS_DOCUMENT = "git-credentials"
_DOCUMENT_ORDER = (
    PROJECTS_DOCUMENT,
    MODULES_DOCUMENT,
    ROLE_BINDINGS_DOCUMENT,
    KNOWLEDGE_DOCUMENT,
    SHARED_REGISTRATIONS_DOCUMENT,
    DISTILL_TASKS_DOCUMENT,
    SESSION_BINDINGS_DOCUMENT,
    MANIFEST_SNAPSHOTS_DOCUMENT,
    MANIFEST_FILES_DOCUMENT,
    GIT_CREDENTIALS_DOCUMENT,
)
_COLLECTION_KEYS = {
    PROJECTS_DOCUMENT: "projects",
    MODULES_DOCUMENT: "modules",
    ROLE_BINDINGS_DOCUMENT: "bindings",
    KNOWLEDGE_DOCUMENT: "knowledge",
    SHARED_REGISTRATIONS_DOCUMENT: "registrations",
    DISTILL_TASKS_DOCUMENT: "tasks",
    SESSION_BINDINGS_DOCUMENT: "bindings",
    MANIFEST_SNAPSHOTS_DOCUMENT: "snapshots",
    MANIFEST_FILES_DOCUMENT: "files",
    GIT_CREDENTIALS_DOCUMENT: "credentials",
}
_PROJECT_ROLES = frozenset(get_args(ProjectRole))
_RecordT = TypeVar("_RecordT", bound=BaseModel)


class JsonDocumentBackend(Protocol):
    """Minimal async JSON storage interface.

    Paths are slash-separated and relative to a service-controlled namespace.
    A later VikingFS/AGFS adapter only needs to implement these two methods;
    project ID validation and path construction stay in this module.
    """

    async def read_json(self, path: str) -> dict[str, Any] | None:
        """Return a decoded document, or None when it does not exist."""

    async def write_json(self, path: str, data: dict[str, Any]) -> None:
        """Atomically replace a complete JSON document."""


class ProjectPathLayout:
    """Build stable, account-scoped control-plane JSON paths."""

    def document_path(self, account_id: str, document: str) -> str:
        """Return ``project-control-plane/{account}/{document}.json``."""
        validate_account_scope(account_id)
        if document not in _COLLECTION_KEYS:
            raise InvalidArgumentError(f"Unknown project document: {document}")
        return f"{PROJECT_CONTROL_PLANE_PREFIX}/{account_id}/{document}.json"


class LocalJsonDocumentBackend:
    """Local-filesystem backend with unique temp files and atomic replacement."""

    def __init__(self, root: str | Path):
        self._root = Path(root).resolve()
        # Accept both a workspace/data root and an already-selected control
        # plane directory without duplicating the namespace on reopen.
        self._root_is_control_plane = self._root.name == PROJECT_CONTROL_PLANE_PREFIX

    def _local_path(self, relative_path: str) -> Path:
        pure = PurePosixPath(relative_path)
        if pure.is_absolute() or ".." in pure.parts or "." in pure.parts:
            raise InvalidArgumentError("Invalid project control-plane storage path")
        parts = pure.parts
        if self._root_is_control_plane and parts and parts[0] == PROJECT_CONTROL_PLANE_PREFIX:
            parts = parts[1:]
        candidate = self._root.joinpath(*parts).resolve()
        if candidate != self._root and self._root not in candidate.parents:
            raise InvalidArgumentError("Project control-plane path escapes its root")
        return candidate

    async def read_json(self, path: str) -> dict[str, Any] | None:
        local_path = self._local_path(path)
        try:
            raw = await asyncio.to_thread(local_path.read_bytes)
        except FileNotFoundError:
            return None
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise FailedPreconditionError(
                f"Project control-plane document is corrupt: {path}",
                details={"path": path},
            ) from exc
        if not isinstance(data, dict):
            raise FailedPreconditionError(
                f"Project control-plane document must be a JSON object: {path}"
            )
        return data

    async def write_json(self, path: str, data: dict[str, Any]) -> None:
        local_path = self._local_path(path)
        encoded = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        await asyncio.to_thread(self._atomic_write, local_path, encoded)

    @staticmethod
    def _atomic_write(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            descriptor = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass


class FileProjectStore(ProjectStore):
    """Account-sharded JSON store suitable for the file account provider.

    Each account has independent projects/modules/role-binding documents.
    Locks are per process and acquired in a fixed document order. The backend
    is responsible for atomic replacement; no account registry or user memory
    files are read or written.
    """

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        backend: JsonDocumentBackend | None = None,
        path_layout: ProjectPathLayout | None = None,
    ):
        if backend is None:
            if root is None:
                raise ValueError("root or backend is required")
            backend = LocalJsonDocumentBackend(root)
        elif root is not None:
            raise ValueError("root and backend are mutually exclusive")
        self._backend = backend
        self._paths = path_layout or ProjectPathLayout()
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    def _lock(self, account_id: str, document: str) -> asyncio.Lock:
        key = (account_id, document)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    @asynccontextmanager
    async def _document_locks(
        self,
        account_id: str,
        *documents: str,
    ) -> AsyncIterator[None]:
        ordered = [name for name in _DOCUMENT_ORDER if name in documents]
        locks = [self._lock(account_id, name) for name in ordered]
        for lock in locks:
            await lock.acquire()
        try:
            yield
        finally:
            for lock in reversed(locks):
                lock.release()

    async def _read_document(self, account_id: str, document: str) -> dict[str, Any]:
        path = self._paths.document_path(account_id, document)
        data = await self._backend.read_json(path)
        if data is None:
            return {}
        collection = data.get(_COLLECTION_KEYS[document], {})
        if not isinstance(collection, dict):
            raise FailedPreconditionError(
                f"Project control-plane collection is invalid: {path}",
                details={"path": path},
            )
        return collection

    async def _write_document(
        self,
        account_id: str,
        document: str,
        collection: dict[str, Any],
    ) -> None:
        path = self._paths.document_path(account_id, document)
        payload = {
            "version": 1,
            _COLLECTION_KEYS[document]: {key: collection[key] for key in sorted(collection)},
        }
        await self._backend.write_json(path, payload)

    async def _read_records(
        self,
        account_id: str,
        document: str,
        model: type[_RecordT],
    ) -> dict[str, _RecordT]:
        raw_records = await self._read_document(account_id, document)
        records: dict[str, _RecordT] = {}
        for key, value in raw_records.items():
            if not isinstance(value, dict):
                raise FailedPreconditionError(
                    f"Project control-plane record {key!r} must be an object"
                )
            try:
                record = model.model_validate(value)
            except ValidationError as exc:
                raise FailedPreconditionError(
                    f"Project control-plane record {key!r} is invalid",
                    details={"record_key": key},
                ) from exc
            records[key] = record
        return records

    async def _write_records(
        self,
        account_id: str,
        document: str,
        records: dict[str, _RecordT],
    ) -> None:
        serialized = {key: record.model_dump(mode="json") for key, record in records.items()}
        await self._write_document(account_id, document, serialized)

    @staticmethod
    def _as_mapping(value: Any, *, field_name: str = "record") -> dict[str, Any]:
        """Convert a domain model/dataclass/mapping to a JSON-safe dictionary."""
        if isinstance(value, BaseModel):
            data = value.model_dump(mode="json")
        elif is_dataclass(value) and not isinstance(value, type):
            data = asdict(value)
        elif isinstance(value, Mapping):
            data = dict(value)
        else:
            raise InvalidArgumentError(f"{field_name} must be a mapping or domain record")
        return json.loads(json.dumps(data, ensure_ascii=False, default=str))

    @staticmethod
    def _hash_key(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _required_scope(value: Any, field_name: str, validator) -> str:
        if not isinstance(value, str):
            raise InvalidArgumentError(f"{field_name} is required")
        return validator(value)

    @staticmethod
    def _ensure_account(record: dict[str, Any], account_id: str) -> dict[str, Any]:
        record_account = record.get("account_id")
        if record_account is not None and record_account != account_id:
            raise InvalidArgumentError("Record account_id does not match authenticated scope")
        record["account_id"] = account_id
        return record

    @staticmethod
    def _copy_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
        return json.loads(json.dumps(dict(value), ensure_ascii=False, default=str))

    async def _projects(self, account_id: str) -> dict[str, ProjectRecord]:
        return await self._read_records(account_id, PROJECTS_DOCUMENT, ProjectRecord)

    async def _modules(self, account_id: str) -> dict[str, ModuleRecord]:
        return await self._read_records(account_id, MODULES_DOCUMENT, ModuleRecord)

    async def _require_project(
        self,
        account_id: str,
        project_id: str,
        projects: dict[str, ProjectRecord] | None = None,
    ) -> ProjectRecord:
        validate_project_id(project_id)
        if projects is None:
            projects = await self._projects(account_id)
        project = projects.get(project_id)
        if project is None:
            raise ProjectNotFoundError(project_id)
        return project

    @staticmethod
    def _with_account(record: _RecordT, account_id: str) -> _RecordT:
        record_account = getattr(record, "account_id", None)
        if record_account is not None and record_account != account_id:
            raise InvalidArgumentError("Record account_id does not match authenticated scope")
        return record.model_copy(update={"account_id": account_id})

    @staticmethod
    def _same_desired_project(existing: ProjectRecord, incoming: ProjectRecord) -> bool:
        fields = (
            "name",
            "description",
            "provision_mode",
            "knowledge_root",
            "role_groups",
            "git_url",
            "git_branch",
        )
        return all(getattr(existing, field) == getattr(incoming, field) for field in fields)

    @staticmethod
    def _set_binding_document(
        bindings: dict[str, Any],
        project_id: str,
        role_groups: dict[str, str],
    ) -> None:
        if role_groups:
            bindings[project_id] = dict(role_groups)
        else:
            bindings.pop(project_id, None)

    @staticmethod
    def _sync_project_role_groups(
        projects: dict[str, ProjectRecord],
        project_id: str,
        role_groups: dict[str, Any],
    ) -> bool:
        """Update the project's role snapshot; return whether it changed."""
        project = projects[project_id]
        normalized = {str(role): str(group_id) for role, group_id in role_groups.items()}
        if project.role_groups == normalized:
            return False
        projects[project_id] = project.model_copy(
            update={
                "role_groups": normalized,
                "updated_at": utc_now(),
                "revision": project.revision + 1,
            }
        )
        return True

    async def create_project(self, account_id: str, project: ProjectRecord) -> ProjectRecord:
        validate_account_scope(account_id)
        project = self._with_account(project, account_id)
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            ROLE_BINDINGS_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            existing = projects.get(project.project_id)
            if existing is not None:
                if self._same_desired_project(existing, project):
                    return existing
                raise AlreadyExistsError(project.project_id, resource_type="project")
            bindings = await self._read_document(account_id, ROLE_BINDINGS_DOCUMENT)
            self._set_binding_document(bindings, project.project_id, project.role_groups)
            await self._write_document(account_id, ROLE_BINDINGS_DOCUMENT, bindings)
            projects[project.project_id] = project
            await self._write_records(account_id, PROJECTS_DOCUMENT, projects)
            return project

    async def get_project(self, account_id: str, project_id: str) -> ProjectRecord:
        validate_account_scope(account_id)
        async with self._document_locks(account_id, PROJECTS_DOCUMENT):
            return await self._require_project(account_id, project_id)

    async def list_projects(
        self,
        account_id: str,
        *,
        include_archived: bool = False,
    ) -> list[ProjectRecord]:
        validate_account_scope(account_id)
        async with self._document_locks(account_id, PROJECTS_DOCUMENT):
            projects = await self._projects(account_id)
        items = [
            project
            for project in projects.values()
            if include_archived or project.status == "active"
        ]
        return sorted(items, key=lambda project: project.project_id)

    async def update_project(
        self,
        account_id: str,
        project_id: str,
        project: ProjectRecord,
        *,
        expected_revision: int,
    ) -> ProjectRecord:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if project.project_id != project_id:
            raise InvalidArgumentError("project_id in the record does not match the URL")
        if expected_revision < 1:
            raise InvalidArgumentError("expected_revision must be positive")
        project = self._with_account(project, account_id)

        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            ROLE_BINDINGS_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            current = await self._require_project(account_id, project_id, projects)
            if current.revision != expected_revision:
                raise ProjectConflictError(
                    "Project revision does not match",
                    project_id=project_id,
                    expected_revision=expected_revision,
                    current_revision=current.revision,
                )
            bindings = await self._read_document(account_id, ROLE_BINDINGS_DOCUMENT)
            self._set_binding_document(bindings, project_id, project.role_groups)
            await self._write_document(account_id, ROLE_BINDINGS_DOCUMENT, bindings)
            updated = project.model_copy(
                update={
                    "created_at": current.created_at,
                    "created_by": current.created_by,
                    "updated_at": utc_now(),
                    "revision": current.revision + 1,
                }
            )
            projects[project_id] = updated
            await self._write_records(account_id, PROJECTS_DOCUMENT, projects)
            return updated

    async def set_project_status(
        self,
        account_id: str,
        project_id: str,
        status: ProjectStatus,
    ) -> ProjectRecord:
        validate_account_scope(account_id)
        if status not in ("active", "archived"):
            raise InvalidArgumentError(f"Unsupported project status: {status}")
        async with self._document_locks(account_id, PROJECTS_DOCUMENT):
            projects = await self._projects(account_id)
            current = await self._require_project(account_id, project_id, projects)
            if current.status == status:
                return current
            now = utc_now()
            updated = current.model_copy(
                update={
                    "status": status,
                    "archived_at": now if status == "archived" else None,
                    "updated_at": now,
                    "revision": current.revision + 1,
                }
            )
            projects[project_id] = updated
            await self._write_records(account_id, PROJECTS_DOCUMENT, projects)
            return updated

    async def delete_project(self, account_id: str, project_id: str) -> None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            MODULES_DOCUMENT,
            ROLE_BINDINGS_DOCUMENT,
            KNOWLEDGE_DOCUMENT,
            DISTILL_TASKS_DOCUMENT,
            SESSION_BINDINGS_DOCUMENT,
            MANIFEST_SNAPSHOTS_DOCUMENT,
            GIT_CREDENTIALS_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            await self._require_project(account_id, project_id, projects)
            modules = await self._modules(account_id)
            bindings = await self._read_document(account_id, ROLE_BINDINGS_DOCUMENT)

            for document, project_fields in (
                (KNOWLEDGE_DOCUMENT, ("project_id", "owner_project_id")),
                (DISTILL_TASKS_DOCUMENT, ("project_id",)),
                (SESSION_BINDINGS_DOCUMENT, ("project_id",)),
            ):
                records = await self._read_document(account_id, document)
                retained = {
                    key: value
                    for key, value in records.items()
                    if not isinstance(value, dict)
                    or not any(value.get(field) == project_id for field in project_fields)
                }
                if len(retained) != len(records):
                    await self._write_document(account_id, document, retained)

            snapshots = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
            retained_snapshots = {
                key: value
                for key, value in snapshots.items()
                if not key.startswith(f"{project_id}:")
                and not (isinstance(value, dict) and value.get("project_id") == project_id)
            }
            if len(retained_snapshots) != len(snapshots):
                await self._write_document(
                    account_id, MANIFEST_SNAPSHOTS_DOCUMENT, retained_snapshots
                )

            credentials = await self._read_document(account_id, GIT_CREDENTIALS_DOCUMENT)
            retained_credentials = {
                key: value
                for key, value in credentials.items()
                if not key.startswith(f"{project_id}:")
            }
            if len(retained_credentials) != len(credentials):
                await self._write_document(
                    account_id, GIT_CREDENTIALS_DOCUMENT, retained_credentials
                )

            remaining_modules = {
                module_id: module
                for module_id, module in modules.items()
                if module.project_id != project_id
            }
            remaining_bindings = {
                bound_project: roles
                for bound_project, roles in bindings.items()
                if bound_project != project_id
            }
            del projects[project_id]

            # Write dependent documents before the project marker. All locks
            # are held, so local readers cannot observe an intermediate commit.
            await self._write_records(account_id, MODULES_DOCUMENT, remaining_modules)
            await self._write_document(
                account_id,
                ROLE_BINDINGS_DOCUMENT,
                remaining_bindings,
            )
            await self._write_records(account_id, PROJECTS_DOCUMENT, projects)

    async def set_role_binding(
        self,
        account_id: str,
        project_id: str,
        role: ProjectRole,
        group_id: str,
    ) -> None:
        validate_account_scope(account_id)
        if role not in _PROJECT_ROLES:
            raise InvalidArgumentError(f"Unsupported project role: {role}")
        group_id = validate_group_id(group_id)
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            ROLE_BINDINGS_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            await self._require_project(account_id, project_id, projects)
            bindings = await self._read_document(account_id, ROLE_BINDINGS_DOCUMENT)
            project_bindings = bindings.get(project_id, {})
            if not isinstance(project_bindings, dict):
                raise FailedPreconditionError(
                    f"Role bindings for project {project_id!r} must be an object"
                )
            if project_bindings.get(role) == group_id:
                return
            project_bindings = dict(project_bindings)
            project_bindings[role] = group_id
            bindings[project_id] = project_bindings
            self._sync_project_role_groups(projects, project_id, project_bindings)
            await self._write_records(account_id, PROJECTS_DOCUMENT, projects)
            await self._write_document(account_id, ROLE_BINDINGS_DOCUMENT, bindings)

    async def get_role_bindings(
        self,
        account_id: str,
        project_id: str,
    ) -> dict[str, str]:
        validate_account_scope(account_id)
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            ROLE_BINDINGS_DOCUMENT,
        ):
            validate_project_id(project_id)
            projects = await self._projects(account_id)
            if project_id not in projects:
                return {}
            bindings = await self._read_document(account_id, ROLE_BINDINGS_DOCUMENT)
            project_bindings = bindings.get(project_id, {})
            if not isinstance(project_bindings, dict):
                raise FailedPreconditionError(
                    f"Role bindings for project {project_id!r} must be an object"
                )
            return {str(role): str(group_id) for role, group_id in project_bindings.items()}

    async def delete_role_binding(
        self,
        account_id: str,
        project_id: str,
        role: ProjectRole,
    ) -> None:
        validate_account_scope(account_id)
        if role not in _PROJECT_ROLES:
            raise InvalidArgumentError(f"Unsupported project role: {role}")
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            ROLE_BINDINGS_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            await self._require_project(account_id, project_id, projects)
            bindings = await self._read_document(account_id, ROLE_BINDINGS_DOCUMENT)
            project_bindings = bindings.get(project_id, {})
            if not isinstance(project_bindings, dict):
                raise FailedPreconditionError(
                    f"Role bindings for project {project_id!r} must be an object"
                )
            if role not in project_bindings:
                return
            project_bindings = dict(project_bindings)
            del project_bindings[role]
            if project_bindings:
                bindings[project_id] = project_bindings
            else:
                bindings.pop(project_id, None)
            self._sync_project_role_groups(projects, project_id, project_bindings)
            await self._write_records(account_id, PROJECTS_DOCUMENT, projects)
            await self._write_document(account_id, ROLE_BINDINGS_DOCUMENT, bindings)

    async def create_module(self, account_id: str, module: ModuleRecord) -> ModuleRecord:
        validate_account_scope(account_id)
        module = self._with_account(module, account_id)
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            MODULES_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            await self._require_project(account_id, module.project_id, projects)
            modules = await self._modules(account_id)
            existing = modules.get(module.module_id)
            if existing is not None:
                if existing == module:
                    return existing
                raise AlreadyExistsError(module.module_id, resource_type="module")
            await self._validate_parent(module, modules)
            modules[module.module_id] = module
            await self._write_records(account_id, MODULES_DOCUMENT, modules)
            return module

    async def get_module(
        self,
        account_id: str,
        project_id: str,
        module_id: str,
    ) -> ModuleRecord:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        validate_module_id(module_id)
        async with self._document_locks(account_id, MODULES_DOCUMENT):
            modules = await self._modules(account_id)
        module = modules.get(module_id)
        if module is None or module.project_id != project_id:
            raise ProjectNotFoundError(
                project_id,
                resource_type="module",
                module_id=module_id,
            )
        return module

    async def list_modules(self, account_id: str, project_id: str) -> list[ModuleRecord]:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            MODULES_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            if project_id not in projects:
                return []
            modules = await self._modules(account_id)
        items = [module for module in modules.values() if module.project_id == project_id]
        return sorted(
            items,
            key=lambda module: (module.sort_order, module.name, module.module_id),
        )

    async def update_module(
        self,
        account_id: str,
        module: ModuleRecord,
        *,
        expected_revision: int,
    ) -> ModuleRecord:
        validate_account_scope(account_id)
        validate_module_id(module.module_id)
        if expected_revision < 1:
            raise InvalidArgumentError("expected_revision must be positive")
        module = self._with_account(module, account_id)
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            MODULES_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            await self._require_project(account_id, module.project_id, projects)
            modules = await self._modules(account_id)
            current = modules.get(module.module_id)
            if current is None or current.project_id != module.project_id:
                raise ProjectNotFoundError(
                    module.project_id,
                    resource_type="module",
                    module_id=module.module_id,
                )
            if current.revision != expected_revision:
                raise ProjectConflictError(
                    "Module revision does not match",
                    project_id=module.project_id,
                    module_id=module.module_id,
                    expected_revision=expected_revision,
                    current_revision=current.revision,
                )
            await self._validate_parent(module, modules)
            updated = module.model_copy(
                update={
                    "created_at": current.created_at,
                    "updated_at": utc_now(),
                    "revision": current.revision + 1,
                }
            )
            modules[module.module_id] = updated
            await self._write_records(account_id, MODULES_DOCUMENT, modules)
            return updated

    async def delete_module(
        self,
        account_id: str,
        project_id: str,
        module_id: str,
    ) -> None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        validate_module_id(module_id)
        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            MODULES_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            await self._require_project(account_id, project_id, projects)
            modules = await self._modules(account_id)
            module = modules.get(module_id)
            if module is None or module.project_id != project_id:
                raise ProjectNotFoundError(
                    project_id,
                    resource_type="module",
                    module_id=module_id,
                )
            del modules[module_id]
            await self._write_records(account_id, MODULES_DOCUMENT, modules)

    @staticmethod
    async def _validate_parent(
        module: ModuleRecord,
        modules: dict[str, ModuleRecord],
    ) -> None:
        if module.parent_id is None:
            return
        parent = modules.get(module.parent_id)
        if parent is None or parent.project_id != module.project_id:
            raise InvalidArgumentError("parent_id must reference a module in the same project")
        if module.parent_id == module.module_id:
            raise InvalidArgumentError("A module cannot be its own parent")
        ancestor = parent
        visited = {module.module_id}
        while ancestor.parent_id is not None:
            if ancestor.module_id in visited:
                raise InvalidArgumentError("Module parent relationship would form a cycle")
            visited.add(ancestor.module_id)
            next_parent = modules.get(ancestor.parent_id)
            if next_parent is None or next_parent.project_id != module.project_id:
                raise InvalidArgumentError("Module parent tree is inconsistent")
            ancestor = next_parent

    # ------------------------------------------------------------------
    # Knowledge attribution and account-shared registration
    # ------------------------------------------------------------------

    async def upsert_knowledge(
        self,
        account_id: str,
        record: KnowledgeAttributionRecord | Mapping[str, Any],
    ) -> KnowledgeAttributionRecord:
        """Insert or update attribution keyed by account-local canonical URI."""
        validate_account_scope(account_id)
        data = self._as_mapping(record, field_name="knowledge record")
        self._ensure_account(data, account_id)
        try:
            validated = KnowledgeAttributionRecord.model_validate(data)
        except ValidationError as exc:
            raise InvalidArgumentError("Invalid knowledge attribution record") from exc
        data = validated.model_dump(mode="json")
        uri = data["uri"]
        key = self._hash_key(uri)

        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            KNOWLEDGE_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            for project_field in ("project_id", "owner_project_id"):
                project_id = data.get(project_field)
                if project_id is not None:
                    await self._require_project(account_id, project_id, projects)
            records = await self._read_document(account_id, KNOWLEDGE_DOCUMENT)
            existing = records.get(key)
            now = utc_now().isoformat()
            if isinstance(existing, dict):
                data["attribution_id"] = existing.get("attribution_id", data["attribution_id"])
                data["created_at"] = existing.get("created_at", data["created_at"])
                data["revision"] = int(existing.get("revision", 1)) + 1
            else:
                data["revision"] = 1
            data["updated_at"] = now
            records[key] = data
            await self._write_document(account_id, KNOWLEDGE_DOCUMENT, records)
        return KnowledgeAttributionRecord.model_validate(data)

    async def list_knowledge(
        self,
        account_id: str,
        **filters: Any,
    ) -> dict[str, Any]:
        """Return a filtered, stably ordered knowledge page.

        ``cursor`` is an opaque decimal offset and ``limit`` defaults to 100.
        Tag filters require every supplied ``k=v`` tag to be present.
        """
        validate_account_scope(account_id)
        limit = filters.pop("limit", 100)
        cursor = filters.pop("cursor", None)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise InvalidArgumentError("limit must be an integer in 1..1000")
        if cursor in (None, ""):
            offset = 0
        else:
            try:
                offset = int(cursor)
            except (TypeError, ValueError) as exc:
                raise InvalidArgumentError("Invalid knowledge list cursor") from exc
            if offset < 0:
                raise InvalidArgumentError("Invalid knowledge list cursor")

        tags = filters.pop("tags", None) or []
        if isinstance(tags, str):
            tags = [tags]
        required_tags = {str(tag) for tag in tags}
        filters = {field: expected for field, expected in filters.items() if expected is not None}

        async with self._document_locks(account_id, KNOWLEDGE_DOCUMENT):
            raw_records = await self._read_document(account_id, KNOWLEDGE_DOCUMENT)

        matched: list[dict[str, Any]] = []
        for raw in raw_records.values():
            if not isinstance(raw, dict):
                raise FailedPreconditionError("Knowledge attribution records must be objects")
            if any(raw.get(field) != expected for field, expected in filters.items()):
                continue
            if not required_tags.issubset({str(tag) for tag in raw.get("tags", [])}):
                continue
            matched.append(raw)
        matched.sort(
            key=lambda item: (
                str(item.get("created_at", "")),
                str(item.get("attribution_id", "")),
            )
        )
        total = len(matched)
        page = matched[offset : offset + limit]
        next_offset = offset + len(page)
        return {
            "items": [KnowledgeAttributionRecord.model_validate(item) for item in page],
            "next_cursor": str(next_offset) if next_offset < total else None,
            "total": total,
        }

    async def get_shared_registration(self, account_id: str) -> dict[str, Any] | None:
        """Return the account's shared-knowledge registration, if present."""
        validate_account_scope(account_id)
        async with self._document_locks(account_id, SHARED_REGISTRATIONS_DOCUMENT):
            records = await self._read_document(account_id, SHARED_REGISTRATIONS_DOCUMENT)
        registration = records.get("shared")
        return self._copy_mapping(registration) if isinstance(registration, dict) else None

    async def get_shared_provision(self, account_id: str) -> dict[str, Any] | None:
        """Compatibility name used by ProjectKnowledgeService."""
        return await self.get_shared_registration(account_id)

    async def upsert_shared_registration(
        self,
        account_id: str,
        record: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Create or update the account's shared-root registration."""
        validate_account_scope(account_id)
        data = self._ensure_account(self._as_mapping(record), account_id)
        uri = data.get("uri")
        if uri != "viking://resources/shared":
            raise InvalidArgumentError("Shared registration URI must be viking://resources/shared")

        async with self._document_locks(account_id, SHARED_REGISTRATIONS_DOCUMENT):
            records = await self._read_document(account_id, SHARED_REGISTRATIONS_DOCUMENT)
            existing = records.get("shared")
            if isinstance(existing, dict):
                data.setdefault("registered_at", existing.get("registered_at"))
                data["revision"] = int(existing.get("revision", 1)) + 1
            else:
                data.setdefault("registered_at", utc_now().isoformat())
                data["revision"] = 1
            records["shared"] = data
            await self._write_document(account_id, SHARED_REGISTRATIONS_DOCUMENT, records)
        return self._copy_mapping(data)

    async def register_shared_provision(
        self,
        account_id: str,
        record: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Register once; repeated provisioning returns the original record."""
        validate_account_scope(account_id)
        existing = await self.get_shared_registration(account_id)
        if existing is not None:
            return existing
        return await self.upsert_shared_registration(account_id, record)

    # ------------------------------------------------------------------
    # Manual distillation tasks
    # ------------------------------------------------------------------

    @staticmethod
    def _distill_task_from_dict(data: Mapping[str, Any]):
        from openviking.server.projects.distill_service import DistillCandidate, DistillTask

        values = dict(data)
        if "revision" in values and "error_message" in values:
            return DistillTaskRecord.model_validate(values)
        candidate_fields = {
            "title",
            "content",
            "area",
            "relative_path",
            "module_id",
            "tags",
            "source_message_ids",
            "selected",
        }
        values["candidates"] = [
            DistillCandidate(
                **{key: value for key, value in candidate.items() if key in candidate_fields}
            )
            if isinstance(candidate, Mapping)
            else candidate
            for candidate in values.get("candidates", [])
        ]
        return DistillTask(**values)

    async def create_distill_task(self, task: Any):
        """Create a task, enforcing task-id and requester idempotency keys."""
        validate_account_scope(
            task.account_id if not isinstance(task, Mapping) else task.get("account_id")
        )
        raw_account = task.account_id if not isinstance(task, Mapping) else task.get("account_id")
        data = self._ensure_account(self._as_mapping(task), raw_account)
        account_id = data["account_id"]
        task_id = self._required_scope(data.get("task_id"), "task_id", validate_module_id)
        project_id = self._required_scope(data.get("project_id"), "project_id", validate_project_id)
        requester = data.get("requester_user_id")
        if not isinstance(requester, str) or not requester:
            raise InvalidArgumentError("requester_user_id is required")
        key = data.get("idempotency_key") or ""
        sessions = data.get("session_ids") or []
        if not isinstance(sessions, list):
            raise InvalidArgumentError("session_ids must be a list")

        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            DISTILL_TASKS_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            await self._require_project(account_id, project_id, projects)
            records = await self._read_document(account_id, DISTILL_TASKS_DOCUMENT)
            existing = records.get(task_id)
            if existing is not None:
                if existing == data:
                    return self._distill_task_from_dict(existing)
                raise AlreadyExistsError(task_id, resource_type="distill_task")
            for current in records.values():
                if not isinstance(current, dict):
                    continue
                if (
                    key
                    and current.get("idempotency_key") == key
                    and current.get("requester_user_id") == requester
                    and current.get("project_id") == project_id
                ):
                    return self._distill_task_from_dict(current)
                if current.get("status") in {
                    "queued",
                    "running",
                    "draft_ready",
                    "publishing",
                } and set(current.get("session_ids") or []).intersection(sessions):
                    raise ProjectConflictError(
                        "An active distillation task already covers one or more sessions",
                        project_id=project_id,
                    )
            data["version"] = int(data.get("version", 1))
            records[task_id] = data
            await self._write_document(account_id, DISTILL_TASKS_DOCUMENT, records)
        return self._distill_task_from_dict(data)

    async def get_distill_task(self, account_id: str, task_id: str):
        """Return an account-scoped task, or None when absent/foreign."""
        validate_account_scope(account_id)
        validate_module_id(task_id)
        async with self._document_locks(account_id, DISTILL_TASKS_DOCUMENT):
            records = await self._read_document(account_id, DISTILL_TASKS_DOCUMENT)
        data = records.get(task_id)
        return self._distill_task_from_dict(data) if isinstance(data, dict) else None

    async def find_distill_by_idempotency(
        self,
        account_id: str,
        requester_user_id: str,
        project_id: str,
        key: str,
    ):
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if not key:
            return None
        async with self._document_locks(account_id, DISTILL_TASKS_DOCUMENT):
            records = await self._read_document(account_id, DISTILL_TASKS_DOCUMENT)
        for data in records.values():
            if not isinstance(data, dict):
                continue
            if (
                data.get("requester_user_id") == requester_user_id
                and data.get("project_id") == project_id
                and data.get("idempotency_key") == key
            ):
                return self._distill_task_from_dict(data)
        return None

    async def has_active_distill_for_sessions(
        self,
        account_id: str,
        session_ids: list[str],
    ) -> bool:
        wanted = set(session_ids)
        async with self._document_locks(account_id, DISTILL_TASKS_DOCUMENT):
            records = await self._read_document(account_id, DISTILL_TASKS_DOCUMENT)
        return any(
            isinstance(data, dict)
            and data.get("status") in {"queued", "running", "draft_ready", "publishing"}
            and wanted.intersection(data.get("session_ids") or [])
            for data in records.values()
        )

    async def list_active_for_session(
        self,
        account_id: str,
        session_id: str,
        *,
        requester_user_id: str | None = None,
    ) -> list[Any]:
        """List active tasks covering one session, optionally owner-filtered."""
        validate_account_scope(account_id)
        async with self._document_locks(account_id, DISTILL_TASKS_DOCUMENT):
            records = await self._read_document(account_id, DISTILL_TASKS_DOCUMENT)
        tasks = []
        for data in records.values():
            if not isinstance(data, dict):
                continue
            if data.get("status") not in {
                "queued",
                "running",
                "draft_ready",
                "publishing",
            }:
                continue
            if session_id not in (data.get("session_ids") or []):
                continue
            if requester_user_id is not None and data.get("requester_user_id") != requester_user_id:
                continue
            tasks.append(self._distill_task_from_dict(data))
        return sorted(tasks, key=lambda task: (task.created_at, task.task_id))

    async def update_distill_task(self, task: Any):
        """Update with compare-and-swap on the service-managed ``version``."""
        data = self._as_mapping(task)
        account_id = validate_account_scope(data.get("account_id"))
        task_id = self._required_scope(data.get("task_id"), "task_id", validate_module_id)
        async with self._document_locks(account_id, DISTILL_TASKS_DOCUMENT):
            records = await self._read_document(account_id, DISTILL_TASKS_DOCUMENT)
            current = records.get(task_id)
            if not isinstance(current, dict):
                raise ProjectNotFoundError(
                    str(data.get("project_id") or ""),
                    resource_type="distill_task",
                    module_id=task_id,
                )
            current_version = int(current.get("version", 1))
            incoming_version = int(data.get("version", current_version))
            if incoming_version not in {current_version, current_version + 1}:
                raise ProjectConflictError(
                    "Distill task version does not match",
                    expected_revision=current_version + 1,
                    current_revision=current_version,
                )
            if "revision" in current:
                current_revision = int(current.get("revision", 1))
                incoming_revision = int(data.get("revision", current_revision))
                if incoming_revision not in {current_revision, current_revision + 1}:
                    raise ProjectConflictError(
                        "Distill task revision does not match",
                        expected_revision=current_revision + 1,
                        current_revision=current_revision,
                    )
                if incoming_revision == current_revision and current != data:
                    raise ProjectConflictError(
                        "Distill task revision must be incremented before update",
                        expected_revision=current_revision + 1,
                        current_revision=current_revision,
                    )
                if incoming_revision == current_revision + 1:
                    data["revision"] = incoming_revision
                    records[task_id] = data
                    await self._write_document(account_id, DISTILL_TASKS_DOCUMENT, records)
            else:
                if incoming_version == current_version and current != data:
                    raise ProjectConflictError(
                        "Distill task version must be incremented before update",
                        expected_revision=current_version + 1,
                        current_revision=current_version,
                    )
                if incoming_version == current_version + 1:
                    data["version"] = incoming_version
                    records[task_id] = data
                    await self._write_document(account_id, DISTILL_TASKS_DOCUMENT, records)
        return self._distill_task_from_dict(data)

    # Short aliases requested by alternate store integrations.
    async def create_task(self, account_id: Any, task: Any | None = None):
        if task is None:
            task = account_id
        else:
            scoped_account = validate_account_scope(account_id)
            task = self._as_mapping(task)
            task["account_id"] = scoped_account
        return await self.create_distill_task(task)

    async def get_task(self, account_id: str, task_id: str):
        return await self.get_distill_task(account_id, task_id)

    async def get_task_by_idempotency(
        self,
        account_id: str,
        requester_user_id: str,
        project_id: str,
        key: str,
    ):
        return await self.find_distill_by_idempotency(
            account_id, requester_user_id, project_id, key
        )

    async def update_task(self, task: Any):
        return await self.update_distill_task(task)

    # ------------------------------------------------------------------
    # Session binding query projection
    # ------------------------------------------------------------------

    async def upsert_session_binding(
        self,
        account_id: str,
        record: SessionBindingRecord | Mapping[str, Any],
    ) -> SessionBindingRecord:
        validate_account_scope(account_id)
        data = self._as_mapping(record)
        self._ensure_account(data, account_id)
        try:
            validated = SessionBindingRecord.model_validate(data)
        except ValidationError as exc:
            raise InvalidArgumentError("Invalid session binding record") from exc
        data = validated.model_dump(mode="json")
        session_id = data["session_id"]
        key = self._hash_key(session_id)

        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            MODULES_DOCUMENT,
            SESSION_BINDINGS_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            project = await self._require_project(account_id, data["project_id"], projects)
            modules = await self._modules(account_id)
            module = modules.get(data["module_id"])
            if module is None or module.project_id != project.project_id:
                raise InvalidArgumentError("Session module must belong to its project")
            records = await self._read_document(account_id, SESSION_BINDINGS_DOCUMENT)
            existing = records.get(key)
            if isinstance(existing, dict):
                if existing.get("project_id") != data["project_id"]:
                    raise InvalidArgumentError("session project binding is immutable")
                data["created_at"] = existing.get("created_at", data["created_at"])
                data["owner_user_id"] = existing.get("owner_user_id", data["owner_user_id"])
                if data.get("last_message_at") is None:
                    data["last_message_at"] = existing.get("last_message_at")
                data["revision"] = int(existing.get("revision", 1)) + 1
            else:
                data["revision"] = 1
            data["updated_at"] = utc_now().isoformat()
            records[key] = data
            await self._write_document(account_id, SESSION_BINDINGS_DOCUMENT, records)
        return SessionBindingRecord.model_validate(data)

    async def get_session_binding(
        self,
        account_id: str,
        session_id: str,
    ) -> SessionBindingRecord | None:
        validate_account_scope(account_id)
        if not isinstance(session_id, str) or not session_id:
            raise InvalidArgumentError("session_id is required")
        async with self._document_locks(account_id, SESSION_BINDINGS_DOCUMENT):
            records = await self._read_document(account_id, SESSION_BINDINGS_DOCUMENT)
        data = records.get(self._hash_key(session_id))
        return SessionBindingRecord.model_validate(data) if isinstance(data, dict) else None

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
        async with self._document_locks(account_id, SESSION_BINDINGS_DOCUMENT):
            records = await self._read_document(account_id, SESSION_BINDINGS_DOCUMENT)
        items = [
            SessionBindingRecord.model_validate(value)
            for value in records.values()
            if isinstance(value, dict) and value.get("project_id") == project_id
        ]
        if module_id:
            items = [item for item in items if item.module_id == module_id]
        if owner_user_id:
            items = [item for item in items if item.owner_user_id == owner_user_id]
        items.sort(
            key=lambda item: item.last_message_at or item.updated_at or item.created_at,
            reverse=True,
        )
        # Cursor is the opaque offset emitted by the router.
        offset = int(cursor or "0")
        return items[offset : offset + max(1, min(limit, 200))]

    async def delete_session_binding(self, account_id: str, session_id: str) -> None:
        validate_account_scope(account_id)
        async with self._document_locks(account_id, SESSION_BINDINGS_DOCUMENT):
            records = await self._read_document(account_id, SESSION_BINDINGS_DOCUMENT)
            records.pop(self._hash_key(session_id), None)
            await self._write_document(account_id, SESSION_BINDINGS_DOCUMENT, records)

    # ------------------------------------------------------------------
    # Manifest snapshots and file rows
    # ------------------------------------------------------------------

    _SNAPSHOT_FILES_FIELD = "_files"

    @classmethod
    def _snapshot_view(cls, data: Mapping[str, Any] | None) -> dict[str, Any] | None:
        if data is None:
            return None
        view = {key: value for key, value in data.items() if key != cls._SNAPSHOT_FILES_FIELD}
        return json.loads(json.dumps(view, ensure_ascii=False, default=str))

    @staticmethod
    def _snapshot_key(project_id: str, snapshot_id: str) -> str:
        return f"{project_id}:{snapshot_id}"

    @staticmethod
    def _normalize_snapshot_sha(data: dict[str, Any]) -> None:
        head_sha = data.get("head_sha") or data.get("commit_sha")
        if head_sha is not None:
            data["head_sha"] = head_sha
            data["commit_sha"] = head_sha

    async def create_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot: Mapping[str, Any],
        files: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any] | None:
        """Create a snapshot and its file rows in one atomic document update."""
        validate_account_scope(account_id)
        validate_project_id(project_id)
        data = self._ensure_account(self._as_mapping(snapshot), account_id)
        if data.get("project_id") not in (None, project_id):
            raise InvalidArgumentError("snapshot project_id does not match URL scope")
        data["project_id"] = project_id
        self._normalize_snapshot_sha(data)
        snapshot_id = data.get("snapshot_id")
        if not isinstance(snapshot_id, str) or not snapshot_id:
            raise InvalidArgumentError("snapshot_id is required")
        key = self._snapshot_key(project_id, snapshot_id)
        file_rows = [self._copy_mapping(row) for row in files]

        async with self._document_locks(
            account_id,
            PROJECTS_DOCUMENT,
            MANIFEST_SNAPSHOTS_DOCUMENT,
        ):
            projects = await self._projects(account_id)
            await self._require_project(account_id, project_id, projects)
            records = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
            existing = records.get(key)
            if isinstance(existing, dict):
                return self._snapshot_view(existing)
            data.setdefault("revision", 1)
            data[self._SNAPSHOT_FILES_FIELD] = file_rows
            records[key] = data
            await self._write_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT, records)
        return self._snapshot_view(data)

    async def get_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
    ) -> dict[str, Any] | None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if not isinstance(snapshot_id, str) or not snapshot_id:
            return None
        key = self._snapshot_key(project_id, snapshot_id)
        async with self._document_locks(account_id, MANIFEST_SNAPSHOTS_DOCUMENT):
            records = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
        return self._snapshot_view(records.get(key))

    async def find_snapshot(
        self,
        account_id: str,
        project_id: str,
        **filters: Any,
    ) -> dict[str, Any] | None:
        """Find the newest snapshot matching every supplied identity filter."""
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._document_locks(account_id, MANIFEST_SNAPSHOTS_DOCUMENT):
            records = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
        matches = []
        for key, data in records.items():
            if not isinstance(data, dict) or not key.startswith(f"{project_id}:"):
                continue
            normalized_filters = {
                field: expected for field, expected in filters.items() if expected is not None
            }
            if "head_sha" in normalized_filters and "commit_sha" not in normalized_filters:
                normalized_filters["commit_sha"] = normalized_filters["head_sha"]
            if any(data.get(field) != expected for field, expected in normalized_filters.items()):
                continue
            matches.append(data)
        if not matches:
            return None
        matches.sort(
            key=lambda item: (
                str(item.get("created_at", "")),
                str(item.get("snapshot_id", "")),
            ),
            reverse=True,
        )
        return self._snapshot_view(matches[0])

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
        async with self._document_locks(account_id, MANIFEST_SNAPSHOTS_DOCUMENT):
            records = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
        expected = {
            "source": source,
            "owner_user_id": owner_user_id,
            "workspace_id": workspace_id,
            "status": status,
            **filters,
        }
        items = []
        for key, data in records.items():
            if not isinstance(data, dict) or not key.startswith(f"{project_id}:"):
                continue
            if any(
                value is not None and data.get(field) != value for field, value in expected.items()
            ):
                continue
            items.append(self._snapshot_view(data))
        items.sort(
            key=lambda item: (
                str(item.get("created_at", "")),
                str(item.get("snapshot_id", "")),
            ),
            reverse=True,
        )
        offset = int(cursor or "0")
        return items[offset : offset + max(1, min(limit, 200))]

    async def complete_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
        snapshot: Mapping[str, Any],
        files: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any] | None:
        """Replace a receiving snapshot's metadata and complete file list."""
        validate_account_scope(account_id)
        validate_project_id(project_id)
        key = self._snapshot_key(project_id, snapshot_id)
        data = self._ensure_account(self._as_mapping(snapshot), account_id)
        if data.get("project_id") not in (None, project_id):
            raise InvalidArgumentError("snapshot project_id does not match URL scope")
        data["project_id"] = project_id
        data["snapshot_id"] = snapshot_id
        self._normalize_snapshot_sha(data)

        async with self._document_locks(account_id, MANIFEST_SNAPSHOTS_DOCUMENT):
            records = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
            current = records.get(key)
            if not isinstance(current, dict):
                return None
            if current.get("status") == "ready":
                return self._snapshot_view(current)
            data.setdefault("created_at", current.get("created_at"))
            data["revision"] = int(current.get("revision", 1)) + 1
            data[self._SNAPSHOT_FILES_FIELD] = [self._copy_mapping(row) for row in files]
            records[key] = data
            await self._write_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT, records)
        return self._snapshot_view(data)

    async def fail_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
        error: str,
    ) -> None:
        """Mark a snapshot failed and retain a sanitized/truncated error."""
        validate_account_scope(account_id)
        validate_project_id(project_id)
        key = self._snapshot_key(project_id, snapshot_id)
        async with self._document_locks(account_id, MANIFEST_SNAPSHOTS_DOCUMENT):
            records = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
            current = records.get(key)
            if not isinstance(current, dict) or current.get("status") in {"ready", "failed"}:
                return
            current = dict(current)
            current["status"] = "failed"
            current["error_message"] = str(error)[:2000]
            current["updated_at"] = utc_now().isoformat()
            current["revision"] = int(current.get("revision", 1)) + 1
            records[key] = current
            await self._write_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT, records)

    async def list_manifest_files(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
    ) -> list[dict[str, Any]]:
        """Return a copy of the file rows attached to one snapshot."""
        validate_account_scope(account_id)
        validate_project_id(project_id)
        key = self._snapshot_key(project_id, snapshot_id)
        async with self._document_locks(account_id, MANIFEST_SNAPSHOTS_DOCUMENT):
            records = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
        data = records.get(key)
        if not isinstance(data, dict):
            return []
        rows = data.get(self._SNAPSHOT_FILES_FIELD, [])
        return [self._copy_mapping(row) for row in rows if isinstance(row, dict)]

    async def prune_snapshots(
        self,
        account_id: str,
        project_id: str,
        *,
        keep: int,
        **filters: Any,
    ) -> int:
        """Delete old terminal snapshots matching filters, retaining ``keep``."""
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if isinstance(keep, bool) or not isinstance(keep, int) or keep < 0:
            raise InvalidArgumentError("keep must be a non-negative integer")
        async with self._document_locks(account_id, MANIFEST_SNAPSHOTS_DOCUMENT):
            records = await self._read_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT)
            candidates = []
            for key, data in records.items():
                if not isinstance(data, dict) or not key.startswith(f"{project_id}:"):
                    continue
                if data.get("status") == "receiving":
                    continue
                if any(data.get(field) != expected for field, expected in filters.items()):
                    continue
                candidates.append((key, data))
            candidates.sort(
                key=lambda item: (
                    str(item[1].get("created_at", "")),
                    str(item[1].get("snapshot_id", "")),
                ),
                reverse=True,
            )
            removed = candidates[keep:]
            for key, _ in removed:
                del records[key]
            if removed:
                await self._write_document(account_id, MANIFEST_SNAPSHOTS_DOCUMENT, records)
        return len(removed)

    async def has_module_content(
        self, account_id: str, project_id: str, module_id: str
    ) -> bool:
        """Conservative ownership check used by module lifecycle protection."""
        validate_account_scope(account_id)
        validate_project_id(project_id)
        knowledge = await self.list_knowledge(
            account_id,
            owner_project_id=project_id,
            owner_module_id=module_id,
            limit=1,
        )
        if knowledge["items"]:
            return True
        knowledge = await self.list_knowledge(
            account_id,
            project_id=project_id,
            module_id=module_id,
            limit=1,
        )
        if knowledge["items"]:
            return True
        bindings = await self.list_session_bindings(
            account_id, project_id, module_id=module_id, limit=1
        )
        if bindings:
            return True
        async with self._document_locks(account_id, DISTILL_TASKS_DOCUMENT):
            tasks = await self._read_document(account_id, DISTILL_TASKS_DOCUMENT)
        return any(
            isinstance(value, dict)
            and value.get("project_id") == project_id
            and value.get("module_id") == module_id
            and value.get("status") not in {"cancelled", "discarded", "failed"}
            for value in tasks.values()
        )

    # ------------------------------------------------------------------
    # Git credentials (ciphertext only; never exposed through project models)
    # ------------------------------------------------------------------

    @staticmethod
    def _credential_key(project_id: str, credential_ref: str) -> str:
        return f"{project_id}:{credential_ref}"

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
        if not credential_ref or not isinstance(ciphertext, str) or not ciphertext:
            raise InvalidArgumentError("credential_ref and ciphertext are required")
        async with self._document_locks(account_id, PROJECTS_DOCUMENT, GIT_CREDENTIALS_DOCUMENT):
            projects = await self._projects(account_id)
            await self._require_project(account_id, project_id, projects)
            records = await self._read_document(account_id, GIT_CREDENTIALS_DOCUMENT)
            records[self._credential_key(project_id, credential_ref)] = {
                "account_id": account_id,
                "project_id": project_id,
                "credential_ref": credential_ref,
                "ciphertext": ciphertext,
                "updated_at": utc_now().isoformat(),
            }
            await self._write_document(account_id, GIT_CREDENTIALS_DOCUMENT, records)

    async def get_git_credentials(
        self, account_id: str, project_id: str, *, credential_ref: str | None = None
    ) -> dict[str, Any] | None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if credential_ref is None:
            async with self._document_locks(account_id, PROJECTS_DOCUMENT):
                projects = await self._projects(account_id)
                project = await self._require_project(account_id, project_id, projects)
            credential_ref = project.git_credential_ref
        if not credential_ref:
            return None
        async with self._document_locks(account_id, GIT_CREDENTIALS_DOCUMENT):
            records = await self._read_document(account_id, GIT_CREDENTIALS_DOCUMENT)
        value = records.get(self._credential_key(project_id, credential_ref))
        return dict(value) if isinstance(value, dict) else None

    async def delete_git_credentials(
        self,
        account_id: str,
        project_id: str,
        *,
        credential_ref: str | None = None,
    ) -> None:
        validate_account_scope(account_id)
        validate_project_id(project_id)
        async with self._document_locks(account_id, GIT_CREDENTIALS_DOCUMENT):
            records = await self._read_document(account_id, GIT_CREDENTIALS_DOCUMENT)
            if credential_ref:
                records.pop(self._credential_key(project_id, credential_ref), None)
            else:
                prefix = f"{project_id}:"
                records = {
                    key: value for key, value in records.items() if not key.startswith(prefix)
                }
            await self._write_document(account_id, GIT_CREDENTIALS_DOCUMENT, records)

    # ------------------------------------------------------------------
    # Git synchronization projection
    # ------------------------------------------------------------------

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
        """Update only Git status fields on the existing project record."""
        validate_account_scope(account_id)
        validate_project_id(project_id)
        if status not in {"not_configured", "queued", "cloning", "pulling", "ready", "error"}:
            raise InvalidArgumentError(f"Unsupported Git status: {status}")
        if not isinstance(branch, str) or not branch or len(branch) > 200:
            raise InvalidArgumentError("Invalid Git branch")
        if head_sha is not None and (not isinstance(head_sha, str) or len(head_sha) > 64):
            raise InvalidArgumentError("Invalid Git commit SHA")
        if error is not None and not isinstance(error, str):
            raise InvalidArgumentError("Git error must be a string or None")

        async with self._document_locks(account_id, PROJECTS_DOCUMENT):
            projects = await self._projects(account_id)
            current = await self._require_project(account_id, project_id, projects)
            updated = current.model_copy(
                update={
                    "git_status": status,
                    "git_branch": branch,
                    "git_commit_sha": head_sha or current.git_commit_sha,
                    "git_last_synced_at": utc_now(),
                    "git_last_error_sanitized": error[:2000] if error else None,
                    "updated_at": utc_now(),
                    "revision": current.revision + 1,
                }
            )
            projects[project_id] = updated
            await self._write_records(account_id, PROJECTS_DOCUMENT, projects)
