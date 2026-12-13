# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Project control-plane API: projects, membership and module ownership."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from openviking.server.auth import get_request_context
from openviking.server.identity import RequestContext
from openviking.server.models import Response
from openviking.server.projects.dependencies import (
    get_project_actor,
    get_project_service,
)
from openviking.server.projects.models import (
    ModuleCreateRequest,
    ProjectCreateRequest,
)
from openviking.server.projects.service import Actor, ProjectService
from openviking_cli.exceptions import InvalidArgumentError

router = APIRouter(prefix="/api/v1", tags=["projects"])


class ProjectUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=4000)
    git_branch: str | None = Field(default=None, min_length=1, max_length=200)
    revision: int = Field(ge=1)


class MemberRolesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roles: list[str] = Field(default_factory=list, max_length=4)


class PurgeProjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm_id: str
    delete_knowledge: bool = False


class ModuleResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = ""


class ModuleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    sort_order: int | None = Field(default=None, ge=0, le=1_000_000)
    is_leaf: bool | None = None
    revision: int = Field(ge=1)


class ModuleMoveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent_id: str | None = Field(default=None, max_length=128)
    path: str | None = Field(default=None, max_length=512)
    revision: int = Field(ge=1)


def _project_result(project: Any, permissions: dict[str, Any]) -> dict[str, Any]:
    data = project.model_dump(mode="json")
    data["id"] = project.project_id
    data["permissions"] = permissions
    data["git"] = {
        "status": project.git_status,
        "branch": project.git_branch,
        "commit_sha": project.git_commit_sha,
        "last_synced_at": project.git_last_synced_at,
        "last_error": project.git_last_error_sanitized,
        "credential_configured": bool(project.git_credential_ref),
    }
    # Never expose encrypted/internal references or creator account internals.
    data.pop("git_credential_ref", None)
    return data


@router.get("/projects/capabilities")
async def project_capabilities(
    ctx: RequestContext = Depends(get_request_context),
) -> Response:
    from openviking.server.dependencies import get_server_config

    config = get_server_config()
    enabled = bool(getattr(getattr(config, "project_management", None), "enabled", False))
    return Response(
        status="ok",
        result={
            "enabled": enabled,
            "api_version": "1",
            "features": ["projects", "roles", "modules", "sessions", "knowledge", "distill", "git"],
        },
    )


@router.get("/projects")
async def list_projects(
    include_archived: bool = Query(default=False),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    projects = await service.list_for_actor(actor, include_archived=include_archived)
    items = []
    for project in projects:
        permissions = await service.effective_permissions(actor, project)
        items.append(_project_result(project, permissions))
    return Response(status="ok", result={"items": items, "next_cursor": None})


@router.post("/projects")
async def create_project(
    request: ProjectCreateRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    project = await service.create_or_adopt(actor, request)
    permissions = await service.effective_permissions(actor, project)
    return Response(status="ok", result=_project_result(project, permissions))


@router.get("/projects/{project_id}")
async def get_project(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    access = await service.access(actor, project_id)
    permissions = await service.effective_permissions(actor, access.project)
    result = _project_result(access.project, permissions)
    result["roles"] = access.roles
    return Response(status="ok", result=result)


@router.patch("/projects/{project_id}")
async def update_project(
    project_id: str,
    request: ProjectUpdateRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    changes = request.model_dump(exclude={"revision"}, exclude_none=True)
    project = await service.update(actor, project_id, changes, request.revision)
    permissions = await service.effective_permissions(actor, project)
    return Response(status="ok", result=_project_result(project, permissions))


@router.delete("/projects/{project_id}")
async def archive_project(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    project = await service.set_status(actor, project_id, "archived")
    return Response(
        status="ok",
        result=_project_result(project, await service.effective_permissions(actor, project)),
    )


@router.post("/projects/{project_id}/restore")
async def restore_project(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    project = await service.set_status(actor, project_id, "active")
    return Response(
        status="ok",
        result=_project_result(project, await service.effective_permissions(actor, project)),
    )


@router.post("/projects/{project_id}/purge")
async def purge_project(
    project_id: str,
    request: PurgeProjectRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    if request.delete_knowledge:
        raise InvalidArgumentError("delete_knowledge purge is not enabled in this build")
    await service.purge(actor, project_id, request.confirm_id)
    return Response(status="ok", result={"id": project_id, "purged": True})


@router.get("/projects/{project_id}/context")
async def project_context(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    access = await service.access(actor, project_id)
    modules = await service.modules(actor, project_id)
    return Response(
        status="ok",
        result={
            "project_id": project_id,
            "revision": access.project.revision,
            "status": access.project.status,
            "roles": access.roles,
            "role_groups": access.project.role_groups,
            "knowledge_root": access.project.knowledge_root,
            "default_module_id": access.project.default_module_id,
            "permissions": await service.effective_permissions(actor, access.project),
            "modules": [module.model_dump(mode="json") for module in modules],
        },
    )


@router.get("/projects/{project_id}/sessions")
async def list_project_sessions(
    project_id: str,
    module_id: str | None = None,
    owner_user_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    """Return attribution only; this endpoint never reads message bodies."""
    access = await service.access(actor, project_id)
    if module_id:
        await service.store.get_module(actor.account_id, project_id, module_id)
        if not access.is_admin and not ({"dev", "pm", "eng"} & set(access.roles)):
            from openviking.server.projects.store import ProjectNotFoundError

            raise ProjectNotFoundError(module_id)
    owner = owner_user_id if access.is_admin else actor.user_id
    if cursor:
        try:
            int(cursor)
        except ValueError as exc:
            raise InvalidArgumentError("Invalid cursor") from exc
    rows = await service.store.list_session_bindings(
        actor.account_id,
        project_id,
        module_id=module_id,
        owner_user_id=owner,
        limit=limit,
        cursor=cursor,
    )
    items = []
    for row in rows:
        data = row.model_dump(mode="json")
        data.pop("account_id", None)
        data["can_read_messages"] = row.owner_user_id == actor.user_id
        if not data["can_read_messages"]:
            # Administrators intentionally receive ownership/statistics only.
            data["peer_id"] = None
        items.append(data)
    next_cursor = None
    if len(items) == limit:
        next_cursor = str(int(cursor or "0") + len(items))
    return Response(
        status="ok",
        result={
            "items": items,
            "next_cursor": next_cursor,
            "view": "admin_attribution" if access.is_admin else "own_sessions",
        },
    )


@router.get("/projects/{project_id}/members")
async def list_members(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    items = await service.list_members(actor, project_id)
    return Response(status="ok", result={"items": items, "next_cursor": None})


@router.put("/projects/{project_id}/members/{user_id}")
async def set_member_roles(
    project_id: str,
    user_id: str,
    request: MemberRolesRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    result = await service.set_member_roles(actor, project_id, user_id, request.roles)
    return Response(status="ok", result=result)


@router.delete("/projects/{project_id}/members/{user_id}")
async def remove_member(
    project_id: str,
    user_id: str,
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    await service.remove_member(actor, project_id, user_id)
    return Response(status="ok", result={"user_id": user_id, "roles": []})


@router.get("/projects/{project_id}/modules/tree")
async def list_modules(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    modules = await service.modules(actor, project_id)
    return Response(status="ok", result={"items": [m.model_dump(mode="json") for m in modules]})


@router.post("/projects/{project_id}/modules")
async def create_module(
    project_id: str,
    request: ModuleCreateRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    module = await service.create_module(actor, project_id, request)
    return Response(status="ok", result=module.model_dump(mode="json"))


@router.patch("/projects/{project_id}/modules/{module_id}")
async def update_module(
    project_id: str,
    module_id: str,
    request: ModuleUpdateRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    changes = request.model_dump(exclude={"revision"}, exclude_none=True)
    module = await service.update_module(actor, project_id, module_id, changes, request.revision)
    return Response(status="ok", result=module.model_dump(mode="json"))


@router.post("/projects/{project_id}/modules/{module_id}/move")
async def move_module(
    project_id: str,
    module_id: str,
    request: ModuleMoveRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    module = await service.move_module(
        actor,
        project_id,
        module_id,
        parent_id=request.parent_id,
        path=request.path,
        expected_revision=request.revision,
    )
    return Response(status="ok", result=module.model_dump(mode="json"))


@router.delete("/projects/{project_id}/modules/{module_id}")
async def delete_module(
    project_id: str,
    module_id: str,
    revision: int = Query(ge=1),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    await service.delete_module(actor, project_id, module_id, revision)
    return Response(status="ok", result={"module_id": module_id, "deleted": True})


@router.post("/projects/{project_id}/modules/resolve")
async def resolve_module(
    project_id: str,
    request: ModuleResolveRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    service: ProjectService = Depends(get_project_service),
) -> Response:
    module = await service.resolve_module(actor, project_id, request.path)
    return Response(status="ok", result=module.model_dump(mode="json"))
