# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Project control-plane use cases over AccountStore and ProjectStore."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from openviking.server.projects.models import (
    ModuleCreateRequest,
    ModuleRecord,
    ProjectCreateRequest,
    ProjectRecord,
    validate_project_id,
)
from openviking.server.projects.policy import (
    PROJECT_ROLES,
    default_role_groups,
    grants_for_role_groups,
    normalize_roles,
    roles_from_groups,
)
from openviking.server.projects.store import ProjectNotFoundError, ProjectStore
from openviking_cli.exceptions import (
    ConflictError,
    FailedPreconditionError,
    InvalidArgumentError,
    NotFoundError,
    PermissionDeniedError,
)

logger = logging.getLogger(__name__)


class AccountGroups(Protocol):
    async def create_group(self, account_id: str, group_id: str) -> Any: ...

    async def get_groups(self, account_id: str) -> list[Any]: ...

    async def get_group_members(self, account_id: str, group_id: str) -> list[str]: ...

    async def get_user_group_ids(self, account_id: str, user_id: str) -> tuple[str, ...]: ...

    async def add_group_members(self, account_id: str, group_id: str, user_ids: list[str]) -> bool: ...

    async def remove_group_members(self, account_id: str, group_id: str, user_ids: list[str]) -> bool: ...

    async def get_user(self, account_id: str, user_id: str) -> Any: ...


class AclProvisioner(Protocol):
    async def grant(self, uri: str, principal: str, level: str) -> None: ...

    async def can_read(self, uri: str, user_ctx: Any) -> bool: ...

    async def can_write(self, uri: str, user_ctx: Any) -> bool: ...

    async def resource_exists(self, uri: str) -> bool: ...

    async def create_area(self, uri: str) -> None: ...


@dataclass
class Actor:
    account_id: str
    user_id: str
    role: str = "user"
    group_ids: tuple[str, ...] = ()

    @property
    def is_admin(self) -> bool:
        return self.role in {"root", "admin"}


@dataclass
class ProjectAccess:
    project: ProjectRecord
    roles: list[str]
    is_admin: bool

    @property
    def is_member(self) -> bool:
        return self.is_admin or bool(self.roles)


class ProjectService:
    """Authorization and consistency rules; no membership duplication in store."""

    def __init__(
        self,
        store: ProjectStore,
        accounts: AccountGroups,
        acl: AclProvisioner | None = None,
    ) -> None:
        self.store = store
        self.accounts = accounts
        self.acl = acl

    async def list_for_actor(self, actor: Actor, *, include_archived: bool = False) -> list[ProjectRecord]:
        projects = await self.store.list_projects(
            actor.account_id, include_archived=include_archived
        )
        if actor.is_admin:
            return projects
        visible: list[ProjectRecord] = []
        for project in projects:
            roles = roles_from_groups(actor.group_ids, project.role_groups)
            if roles:
                visible.append(project)
        return visible

    async def access(self, actor: Actor, project_id: str) -> ProjectAccess:
        validate_project_id(project_id)
        project = await self.store.get_project(actor.account_id, project_id)
        roles = roles_from_groups(actor.group_ids, project.role_groups)
        if not actor.is_admin and not roles:
            # Do not reveal existence to non-members.
            raise ProjectNotFoundError(project_id)
        return ProjectAccess(project=project, roles=roles, is_admin=actor.is_admin)

    async def require_admin(self, actor: Actor, project_id: str | None = None) -> None:
        if not actor.is_admin:
            if project_id:
                raise ProjectNotFoundError(project_id)
            raise PermissionDeniedError("ADMIN or ROOT role required")

    async def create_or_adopt(self, actor: Actor, request: ProjectCreateRequest) -> ProjectRecord:
        await self.require_admin(actor)
        existing = await self._existing_for_idempotent_create(actor.account_id, request.id)
        if existing is not None:
            if request.provision_mode == "adopt" or existing.status == "archived":
                raise ConflictError(f"Project {request.id} already exists")
            if request.name != existing.name:
                raise ConflictError(
                    f"Project {request.id} already exists with a different name"
                )
            return await self._ensure_default_module(actor.account_id, existing)

        role_groups = request.role_groups or default_role_groups(request.id)
        knowledge_root = request.knowledge_root or (
            f"viking://resources/projects/{request.id}"
        )

        if request.provision_mode == "adopt":
            await self._verify_adopt(actor.account_id, role_groups, knowledge_root)
        else:
            await self._provision_groups(actor.account_id, role_groups)
            if self.acl is not None:
                await self._provision_knowledge(knowledge_root, role_groups)

        now = datetime.now(timezone.utc)
        record = ProjectRecord(
            project_id=request.id,
            name=request.name,
            description=request.description,
            provision_mode=request.provision_mode,
            knowledge_root=knowledge_root,
            role_groups=role_groups,
            git_url=request.git_url,
            git_branch=request.git_branch,
            git_status="not_configured",
            created_by=actor.user_id,
            created_at=now,
            updated_at=now,
            revision=1,
        )
        try:
            record = await self.store.create_project(actor.account_id, record)
        except Exception:
            # A concurrent create may have completed the same idempotent setup.
            existing = await self._existing_for_idempotent_create(actor.account_id, request.id)
            if existing is None:
                raise
            return await self._ensure_default_module(actor.account_id, existing)

        return await self._ensure_default_module(actor.account_id, record)

    async def update(
        self, actor: Actor, project_id: str, changes: dict[str, Any], expected_revision: int
    ) -> ProjectRecord:
        access = await self.access(actor, project_id)
        if not access.is_admin:
            raise ProjectNotFoundError(project_id)
        project = access.project
        for field in ("name", "description", "git_branch"):
            if field in changes and changes[field] is not None:
                setattr(project, field, changes[field])
        project.updated_at = datetime.now(timezone.utc)
        return await self.store.update_project(
            actor.account_id, project_id, project, expected_revision=expected_revision
        )

    async def set_status(self, actor: Actor, project_id: str, status: str) -> ProjectRecord:
        await self.access(actor, project_id)
        if not actor.is_admin:
            raise ProjectNotFoundError(project_id)
        if status not in {"active", "archived"}:
            raise InvalidArgumentError("status must be active or archived")
        return await self.store.set_project_status(actor.account_id, project_id, status)

    async def purge(self, actor: Actor, project_id: str, confirm_id: str) -> None:
        if actor.role != "root":
            raise PermissionDeniedError("ROOT role required")
        if confirm_id != project_id:
            raise InvalidArgumentError("confirm_id must exactly match project_id")
        # Shared knowledge ownership survives the source project's membership
        # and ACL changes. Refuse to erase its management attribution while
        # shared records still point at this project.
        lister = getattr(self.store, "list_knowledge", None)
        if lister is None:
            raise FailedPreconditionError(
                "Shared-knowledge attribution store is unavailable; purge refused"
            )
        shared = await lister(
            actor.account_id,
            scope="shared",
            owner_project_id=project_id,
            limit=1,
        )
        items = shared.get("items", []) if isinstance(shared, dict) else getattr(shared, "items", shared)
        if items:
            raise ConflictError(
                "Project still owns shared knowledge; transfer ownership or delete it first",
                details={"code": "PROJECT_OWNS_SHARED_KNOWLEDGE"},
            )
        await self.store.delete_project(actor.account_id, project_id)

    async def list_members(self, actor: Actor, project_id: str) -> list[dict[str, Any]]:
        access = await self.access(actor, project_id)
        if not access.is_admin:
            return [{"user_id": actor.user_id, "roles": access.roles}]

        by_user: dict[str, set[str]] = {}
        for role in PROJECT_ROLES:
            group_id = access.project.role_groups.get(role)
            if not group_id:
                continue
            for user_id in await self.accounts.get_group_members(actor.account_id, group_id):
                by_user.setdefault(user_id, set()).add(role)
        return [
            {"user_id": user_id, "roles": normalize_roles(roles)}
            for user_id, roles in sorted(by_user.items())
        ]

    async def set_member_roles(
        self, actor: Actor, project_id: str, user_id: str, roles: list[str]
    ) -> dict[str, Any]:
        access = await self.access(actor, project_id)
        if not access.is_admin:
            raise ProjectNotFoundError(project_id)
        if await self.accounts.get_user(actor.account_id, user_id) is None:
            raise NotFoundAccountUser(user_id)
        desired = set(normalize_roles(roles))
        current_groups = set(
            await self.accounts.get_user_group_ids(actor.account_id, user_id)
        )
        for role in PROJECT_ROLES:
            group_id = access.project.role_groups.get(role)
            if not group_id:
                continue
            if role in desired and group_id not in current_groups:
                await self.accounts.add_group_members(actor.account_id, group_id, [user_id])
            elif role not in desired and group_id in current_groups:
                await self.accounts.remove_group_members(actor.account_id, group_id, [user_id])
        return {"user_id": user_id, "roles": normalize_roles(desired)}

    async def remove_member(self, actor: Actor, project_id: str, user_id: str) -> None:
        await self.set_member_roles(actor, project_id, user_id, [])

    async def modules(self, actor: Actor, project_id: str) -> list[ModuleRecord]:
        access = await self.access(actor, project_id)
        modules = await self.store.list_modules(actor.account_id, project_id)
        if access.is_admin or "dev" in access.roles or "pm" in access.roles or "eng" in access.roles:
            return modules
        # sales needs only general/default binding information, not the full
        # repository-relative technical tree.
        return [module for module in modules if module.path == "" or module.module_id == access.project.default_module_id]

    async def create_module(
        self, actor: Actor, project_id: str, request: ModuleCreateRequest
    ) -> ModuleRecord:
        access = await self.access(actor, project_id)
        if not access.is_admin:
            raise ProjectNotFoundError(project_id)
        parent: ModuleRecord | None = None
        if request.parent_id:
            parent = await self.store.get_module(actor.account_id, project_id, request.parent_id)
            if not parent.is_leaf:
                raise FailedPreconditionError("Parent module must be a leaf")
            if await self._has_direct_content(actor.account_id, parent):
                raise ConflictError("MODULE_HAS_DIRECT_CONTENT")
        record = ModuleRecord(project_id=project_id, **request.model_dump())
        if parent is not None and parent.is_leaf:
            parent.is_leaf = False
            parent.updated_at = datetime.now(timezone.utc)
            parent = await self.store.update_module(
                actor.account_id, parent, expected_revision=parent.revision
            )
        try:
            return await self.store.create_module(actor.account_id, record)
        except Exception:
            if parent is not None:
                # Best-effort compensation for non-transactional FileStore;
                # SQL callers get the same conservative rollback behavior.
                parent.is_leaf = True
                parent.updated_at = datetime.now(timezone.utc)
                try:
                    await self.store.update_module(
                        actor.account_id, parent, expected_revision=parent.revision
                    )
                except Exception:
                    logger.exception("Failed to roll back parent leaf state")
            raise

    async def update_module(
        self,
        actor: Actor,
        project_id: str,
        module_id: str,
        changes: dict[str, Any],
        expected_revision: int,
    ) -> ModuleRecord:
        access = await self.access(actor, project_id)
        if not access.is_admin:
            raise ProjectNotFoundError(project_id)
        module = await self.store.get_module(actor.account_id, project_id, module_id)
        for field in ("name", "description", "sort_order"):
            if field in changes and changes[field] is not None:
                setattr(module, field, changes[field])
        if changes.get("is_leaf") is False and module.is_leaf:
            if await self._has_direct_content(actor.account_id, module):
                raise ConflictError("MODULE_HAS_DIRECT_CONTENT")
            module.is_leaf = False
        module.updated_at = datetime.now(timezone.utc)
        return await self.store.update_module(
            actor.account_id, module, expected_revision=expected_revision
        )

    async def move_module(
        self,
        actor: Actor,
        project_id: str,
        module_id: str,
        *,
        parent_id: str | None,
        path: str | None,
        expected_revision: int,
    ) -> ModuleRecord:
        access = await self.access(actor, project_id)
        if not access.is_admin:
            raise ProjectNotFoundError(project_id)
        project = access.project
        if module_id == project.default_module_id:
            raise ConflictError("DEFAULT_MODULE_CANNOT_BE_MOVED")
        module = await self.store.get_module(actor.account_id, project_id, module_id)
        if parent_id == module_id:
            raise InvalidArgumentError("A module cannot be its own parent")
        if parent_id:
            parent = await self.store.get_module(actor.account_id, project_id, parent_id)
            if not parent.is_leaf:
                raise FailedPreconditionError("New parent must be a leaf module")
            if parent.module_id != module.module_id and await self._has_direct_content(
                actor.account_id, parent
            ):
                raise ConflictError("TARGET_PARENT_HAS_DIRECT_CONTENT")
            if await self._is_descendant(actor.account_id, parent, module):
                raise InvalidArgumentError("Cannot move a module below its descendant")
        if path is not None:
            from openviking.server.projects.models import normalize_module_path

            path = normalize_module_path(path)
            if path == "":
                raise InvalidArgumentError("Only the default module may use the root path")
            siblings = await self.store.list_modules(actor.account_id, project_id)
            if any(other.module_id != module_id and other.path == path for other in siblings):
                raise ConflictError("MODULE_PATH_ALREADY_EXISTS")
            module.path = path
        previous_parent_id = module.parent_id
        module.parent_id = parent_id
        module.updated_at = datetime.now(timezone.utc)
        moved = await self.store.update_module(
            actor.account_id, module, expected_revision=expected_revision
        )
        if parent_id:
            new_parent = await self.store.get_module(actor.account_id, project_id, parent_id)
            if new_parent.is_leaf:
                new_parent.is_leaf = False
                new_parent.updated_at = datetime.now(timezone.utc)
                await self.store.update_module(
                    actor.account_id, new_parent, expected_revision=new_parent.revision
                )
        if previous_parent_id and previous_parent_id != parent_id:
            siblings = [
                item
                for item in await self.store.list_modules(actor.account_id, project_id)
                if item.parent_id == previous_parent_id and item.module_id != module_id
            ]
            if not siblings:
                try:
                    old_parent = await self.store.get_module(
                        actor.account_id, project_id, previous_parent_id
                    )
                    if not old_parent.is_leaf and not await self._has_direct_content(
                        actor.account_id, old_parent
                    ):
                        old_parent.is_leaf = True
                        old_parent.updated_at = datetime.now(timezone.utc)
                        await self.store.update_module(
                            actor.account_id, old_parent, expected_revision=old_parent.revision
                        )
                except ProjectNotFoundError:
                    pass
        return moved

    async def delete_module(
        self, actor: Actor, project_id: str, module_id: str, expected_revision: int
    ) -> None:
        access = await self.access(actor, project_id)
        if not access.is_admin:
            raise ProjectNotFoundError(project_id)
        module = await self.store.get_module(actor.account_id, project_id, module_id)
        if module_id == access.project.default_module_id or module.slug == "general":
            raise ConflictError("DEFAULT_MODULE_CANNOT_BE_DELETED")
        if module.revision != expected_revision:
            raise ConflictError("MODULE_REVISION_CONFLICT")
        modules = await self.store.list_modules(actor.account_id, project_id)
        if any(other.parent_id == module_id for other in modules):
            raise ConflictError("MODULE_HAS_CHILDREN")
        if await self._has_direct_content(actor.account_id, module):
            raise ConflictError("MODULE_HAS_DIRECT_CONTENT")
        parent_id = module.parent_id
        await self.store.delete_module(actor.account_id, project_id, module_id)
        if parent_id:
            siblings = [
                item
                for item in await self.store.list_modules(actor.account_id, project_id)
                if item.parent_id == parent_id
            ]
            if not siblings:
                try:
                    parent = await self.store.get_module(
                        actor.account_id, project_id, parent_id
                    )
                    if not parent.is_leaf and not await self._has_direct_content(
                        actor.account_id, parent
                    ):
                        parent.is_leaf = True
                        parent.updated_at = datetime.now(timezone.utc)
                        await self.store.update_module(
                            actor.account_id, parent, expected_revision=parent.revision
                        )
                except ProjectNotFoundError:
                    pass

    async def resolve_module(self, actor: Actor, project_id: str, relative_path: str) -> ModuleRecord:
        from openviking.server.projects.models import normalize_module_path

        path = normalize_module_path(relative_path)
        access = await self.access(actor, project_id)
        modules = await self.store.list_modules(actor.account_id, project_id)
        candidates = [
            module for module in modules
            if module.is_leaf and (not module.path or path == module.path or path.startswith(module.path + "/"))
        ]
        if candidates:
            return max(candidates, key=lambda module: len(module.path))
        general = next(
            (module for module in modules if module.module_id == access.project.default_module_id),
            None,
        )
        if general is None:
            raise FailedPreconditionError("Project default module is missing")
        return general

    async def validate_binding(
        self, actor: Actor, project_id: str, module_id: str
    ) -> ProjectAccess:
        access = await self.access(actor, project_id)
        if access.project.status != "active":
            raise FailedPreconditionError("Project is archived")
        module = await self.store.get_module(actor.account_id, project_id, module_id)
        if not module.is_leaf or module.status != "active":
            raise InvalidArgumentError("module_id must identify an active leaf module")
        return access

    async def effective_permissions(self, actor: Actor, project: ProjectRecord) -> dict[str, Any]:
        writable: list[str] = []
        can_read_technical = actor.is_admin or bool(
            {"dev", "pm", "eng"}.intersection(
                roles_from_groups(actor.group_ids, project.role_groups)
            )
        )
        if self.acl is not None:
            for area in ("team", "tech", "public"):
                if await self.acl.can_write(f"{project.knowledge_root}/{area}", actor):
                    writable.append(area)
            can_read_technical = can_read_technical and await self.acl.can_read(
                f"{project.knowledge_root}/tech", actor
            )
        else:
            role_set = set(roles_from_groups(actor.group_ids, project.role_groups))
            if actor.is_admin:
                writable = ["team", "tech", "public"]
            else:
                if {"dev", "pm"} & role_set:
                    writable.append("team")
                if {"dev", "eng"} & role_set:
                    writable.append("tech")
                if {"pm"} & role_set:
                    writable.append("public")
        return {
            "can_manage": actor.is_admin,
            "can_read_technical": can_read_technical,
            "writable_areas": writable,
        }

    async def _provision_groups(self, account_id: str, role_groups: dict[str, str]) -> None:
        existing = {group.group_id for group in await self.accounts.get_groups(account_id)}
        for group_id in role_groups.values():
            if group_id not in existing:
                await self.accounts.create_group(account_id, group_id)

    async def _verify_adopt(
        self, account_id: str, role_groups: dict[str, str], knowledge_root: str
    ) -> None:
        missing: list[str] = []
        existing = {group.group_id for group in await self.accounts.get_groups(account_id)}
        for role in PROJECT_ROLES:
            group_id = role_groups.get(role)
            if not group_id or group_id not in existing:
                missing.append(f"group:{group_id or role}")
        if self.acl is not None and not await self.acl.resource_exists(knowledge_root):
            missing.append(f"resource:{knowledge_root}")
        if missing:
            raise FailedPreconditionError(
                "Project adoption prerequisites are missing",
                details={"missing": missing},
            )

    async def _provision_knowledge(self, root: str, role_groups: dict[str, str]) -> None:
        if self.acl is None:
            return
        for area in ("team", "tech", "public"):
            await self.acl.create_area(f"{root}/{area}")
        for uri, principal, level in grants_for_role_groups(root, role_groups):
            await self.acl.grant(uri, principal, level)

    async def _existing_for_idempotent_create(
        self, account_id: str, project_id: str
    ) -> ProjectRecord | None:
        try:
            return await self.store.get_project(account_id, project_id)
        except ProjectNotFoundError:
            return None

    async def _ensure_default_module(
        self, account_id: str, project: ProjectRecord
    ) -> ProjectRecord:
        if project.default_module_id:
            try:
                await self.store.get_module(
                    account_id, project.project_id, project.default_module_id
                )
                return project
            except ProjectNotFoundError:
                pass
        for module in await self.store.list_modules(account_id, project.project_id):
            if module.slug == "general" or module.path == "":
                project.default_module_id = module.module_id
                return await self.store.update_project(
                    account_id,
                    project.project_id,
                    project,
                    expected_revision=project.revision,
                )
        general = ModuleRecord(
            project_id=project.project_id,
            name="general",
            slug="general",
            path="",
            description="Default project module",
            is_leaf=True,
        )
        try:
            general = await self.store.create_module(account_id, general)
        except ConflictError:
            modules = await self.store.list_modules(account_id, project.project_id)
            general = next(
                module for module in modules if module.slug == "general" or module.path == ""
            )
        project.default_module_id = general.module_id
        return await self.store.update_project(
            account_id,
            project.project_id,
            project,
            expected_revision=project.revision,
        )

    async def _is_descendant(
        self, account_id: str, candidate_parent: ModuleRecord, module: ModuleRecord
    ) -> bool:
        modules = await self.store.list_modules(account_id, module.project_id)
        by_id = {item.module_id: item for item in modules}
        current = candidate_parent
        seen: set[str] = set()
        while True:
            if current.module_id == module.module_id:
                return True
            if current.module_id in seen:
                raise ConflictError("MODULE_TREE_CYCLE")
            seen.add(current.module_id)
            if not current.parent_id:
                return False
            parent = by_id.get(current.parent_id)
            if parent is None:
                return False
            current = parent

    async def _has_direct_content(self, account_id: str, module: ModuleRecord) -> bool:
        # Store implementations with attribution/session indexes override this
        # through ``has_module_content``.  The conservative default is false for
        # a newly created module; production wiring supplies the real check.
        checker = getattr(self.store, "has_module_content", None)
        if checker is None:
            return False
        return bool(await checker(account_id, module.project_id, module.module_id))


class NotFoundAccountUser(NotFoundError):
    def __init__(self, user_id: str):
        super().__init__(f"User not found: {user_id}", resource_type="user")
