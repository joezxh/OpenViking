# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Project and account-shared knowledge retrieval/publication APIs."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from openviking.server.auth import get_request_context
from openviking.server.dependencies import get_service
from openviking.server.identity import RequestContext
from openviking.server.models import Response
from openviking.server.projects.dependencies import get_project_service
from openviking.server.projects.knowledge_service import ProjectKnowledgeService
from openviking.server.projects.service import ProjectService

router = APIRouter(prefix="/api/v1", tags=["project-knowledge"])


class KnowledgeSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=8000)
    project_id: str | None = None
    module_id: str | None = None
    scopes: list[Literal["project", "shared"]] | None = None
    areas: list[Literal["team", "tech", "public"]] | None = None
    tags: list[str] | None = Field(default=None, max_length=20)
    limit: int = Field(default=10, ge=1, le=50)
    score_threshold: float | None = Field(default=None, ge=0, le=1)
    read_content: bool = False


class KnowledgePublishRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relative_path: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1, max_length=2_000_000)
    title: str | None = Field(default=None, max_length=512)
    module_id: str | None = None
    area: Literal["team", "tech", "public"] = "team"
    tags: list[str] | None = Field(default=None, max_length=20)
    source_session_id: str | None = Field(default=None, max_length=128)
    distill_task_id: str | None = Field(default=None, max_length=128)
    conflict_strategy: Literal["fail_if_exists", "update_existing"] = "fail_if_exists"
    owner_project_id: str | None = None
    owner_module_id: str | None = None
    wait: bool = True


class SharedProvisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adopt_existing: bool = False


def get_knowledge_service(
    ctx: RequestContext = Depends(get_request_context),
    projects: ProjectService = Depends(get_project_service),
) -> ProjectKnowledgeService:
    service = get_service()
    return ProjectKnowledgeService(
        store=projects.store,
        search=service.search,
        fs=service.fs,
        sessions=service.sessions,
        grant_acl=service.fs.grant_acl,
    )


@router.post("/projects/{project_id}/knowledge/search")
async def search_project_knowledge(
    project_id: str,
    request: KnowledgeSearchRequest = Body(...),
    ctx: RequestContext = Depends(get_request_context),
    knowledge: ProjectKnowledgeService = Depends(get_knowledge_service),
) -> Response:
    result = await knowledge.search(
        ctx,
        query=request.query,
        project_id=project_id,
        module_id=request.module_id,
        scopes=["project"],
        areas=request.areas,
        tags=request.tags,
        limit=request.limit,
        score_threshold=request.score_threshold,
        read_content=request.read_content,
    )
    return Response(status="ok", result=result)


@router.post("/knowledge/search")
async def search_knowledge(
    request: KnowledgeSearchRequest = Body(...),
    ctx: RequestContext = Depends(get_request_context),
    knowledge: ProjectKnowledgeService = Depends(get_knowledge_service),
) -> Response:
    result = await knowledge.search(
        ctx,
        query=request.query,
        project_id=request.project_id,
        module_id=request.module_id,
        scopes=request.scopes,
        areas=request.areas,
        tags=request.tags,
        limit=request.limit,
        score_threshold=request.score_threshold,
        read_content=request.read_content,
    )
    return Response(status="ok", result=result)


@router.get("/projects/{project_id}/knowledge")
async def list_project_knowledge(
    project_id: str,
    module_id: str | None = None,
    area: str | None = None,
    tags: list[str] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    ctx: RequestContext = Depends(get_request_context),
    knowledge: ProjectKnowledgeService = Depends(get_knowledge_service),
) -> Response:
    result = await knowledge.list_knowledge(
        ctx,
        project_id,
        scope="project",
        module_id=module_id,
        area=area,
        tags=tags,
        limit=limit,
        cursor=cursor,
    )
    return Response(status="ok", result=result)


@router.post("/projects/{project_id}/knowledge")
async def publish_project_knowledge(
    project_id: str,
    request: KnowledgePublishRequest = Body(...),
    ctx: RequestContext = Depends(get_request_context),
    knowledge: ProjectKnowledgeService = Depends(get_knowledge_service),
) -> Response:
    result = await knowledge.publish(
        ctx,
        scope="project",
        project_id=project_id,
        module_id=request.module_id,
        area=request.area,
        relative_path=request.relative_path,
        content=request.content,
        title=request.title,
        tags=request.tags,
        source_session_id=request.source_session_id,
        distill_task_id=request.distill_task_id,
        conflict_strategy=request.conflict_strategy,
        wait=request.wait,
    )
    return Response(status="ok", result=result)


@router.get("/knowledge/shared")
async def list_shared_knowledge(
    project_id: str | None = None,
    owner_project_id: str | None = None,
    module_id: str | None = None,
    area: str | None = None,
    tags: list[str] | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    ctx: RequestContext = Depends(get_request_context),
    knowledge: ProjectKnowledgeService = Depends(get_knowledge_service),
) -> Response:
    result = await knowledge.list_knowledge(
        ctx,
        project_id,
        scope="shared",
        module_id=module_id,
        area=area,
        tags=tags,
        limit=limit,
        cursor=cursor,
        owner_project_id=owner_project_id,
    )
    return Response(status="ok", result=result)


@router.post("/knowledge/shared")
async def publish_shared_knowledge(
    request: KnowledgePublishRequest = Body(...),
    ctx: RequestContext = Depends(get_request_context),
    knowledge: ProjectKnowledgeService = Depends(get_knowledge_service),
) -> Response:
    result = await knowledge.publish(
        ctx,
        scope="shared",
        area=request.area,
        relative_path=request.relative_path,
        content=request.content,
        title=request.title,
        tags=request.tags,
        source_session_id=request.source_session_id,
        distill_task_id=request.distill_task_id,
        conflict_strategy=request.conflict_strategy,
        owner_project_id=request.owner_project_id,
        owner_module_id=request.owner_module_id,
        wait=request.wait,
    )
    return Response(status="ok", result=result)


@router.post("/knowledge/shared/provision")
async def provision_shared_knowledge(
    request: SharedProvisionRequest = Body(default_factory=SharedProvisionRequest),
    ctx: RequestContext = Depends(get_request_context),
    knowledge: ProjectKnowledgeService = Depends(get_knowledge_service),
) -> Response:
    result = await knowledge.provision_shared(
        ctx, adopt_existing=request.adopt_existing
    )
    return Response(status="ok", result=result)
