# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Manual, private and review-before-publish distillation API."""

from __future__ import annotations

import asyncio
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Header
from pydantic import BaseModel, ConfigDict, Field

from openviking.server.auth import get_request_context
from openviking.server.dependencies import get_server_config, get_service
from openviking.server.identity import RequestContext
from openviking.server.models import Response
from openviking.server.projects.dependencies import get_project_service
from openviking.server.projects.distill_adapters import (
    KnowledgeCandidatePublisher,
    SessionReader,
    VLMDistillGenerator,
)
from openviking.server.projects.distill_service import (
    DistillCandidate,
    ProjectDistillService,
)
from openviking.server.projects.knowledge_service import ProjectKnowledgeService
from openviking.server.projects.service import ProjectService
from openviking_cli.exceptions import InvalidArgumentError

router = APIRouter(prefix="/api/v1", tags=["project-distill"])


class DistillCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["summarize", "distill"] = "distill"
    session_ids: list[str] = Field(min_length=1, max_length=100)
    module_id: str = Field(min_length=1, max_length=128)
    template_id: str | None = Field(default=None, max_length=128)
    area: Literal["team", "tech", "public"] = "team"
    instructions: str = Field(default="", max_length=4000)
    idempotency_key: str = Field(default="", max_length=128)
    wait: bool = False


class DistillCandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=512)
    content: str = Field(min_length=1, max_length=2_000_000)
    area: Literal["team", "tech", "public"]
    relative_path: str = Field(min_length=1, max_length=512)
    module_id: str = Field(min_length=1, max_length=128)
    tags: list[str] = Field(default_factory=list, max_length=20)
    source_message_ids: list[str] = Field(default_factory=list, max_length=200)
    selected: bool = True


class DistillDraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidates: list[DistillCandidateRequest] = Field(min_length=1, max_length=20)


def _candidate(data: DistillCandidateRequest) -> DistillCandidate:
    return DistillCandidate(**data.model_dump())


def _task_result(task: Any) -> dict[str, Any]:
    data = task.to_dict() if hasattr(task, "to_dict") else dict(task)
    # Account scope never leaves the service boundary.
    data.pop("account_id", None)
    data["id"] = data.get("task_id")
    return data


def _knowledge(projects: ProjectService, ctx: RequestContext) -> ProjectKnowledgeService:
    service = get_service()
    return ProjectKnowledgeService(
        store=projects.store,
        search=service.search,
        fs=service.fs,
        sessions=service.sessions,
        grant_acl=service.fs.grant_acl,
    )


async def _distill_service(
    projects: ProjectService,
    ctx: RequestContext,
    *,
    conflict_strategy: str = "fail_if_exists",
) -> ProjectDistillService:
    config = get_server_config()
    limits = config.project_management.distill
    service = get_service()
    reader = SessionReader(service.sessions, ctx)
    vlm_resolver = getattr(service, "vlm_resolver", None)
    vlm = None
    if vlm_resolver is not None:
        vlm = await vlm_resolver.get_vlm(ctx.account_id)
    generator = VLMDistillGenerator(vlm) if vlm is not None else None
    return ProjectDistillService(
        store=projects.store,
        sessions=reader,
        publisher=KnowledgeCandidatePublisher(
            _knowledge(projects, ctx), ctx, conflict_strategy=conflict_strategy
        ),
        llm=generator,
        max_sessions=limits.max_sessions_per_task,
    )


async def _run_generation(
    projects: ProjectService,
    ctx: RequestContext,
    task_id: str,
) -> None:
    """Background generation with persisted failure capture."""
    try:
        config = get_server_config()
        distill = await _distill_service(projects, ctx)
        reader = distill.sessions
        task = await distill.store.get_distill_task(ctx.account_id, task_id)
        if task is None:
            return
        inputs = await reader.load_inputs(
            task.session_ids, config.project_management.distill.max_input_chars
        )
        await distill.run_generation(ctx.account_id, task_id, inputs)
    except Exception:
        try:
            distill = await _distill_service(projects, ctx)
            await distill.mark_failed(ctx.account_id, task_id, "Distillation generation failed")
        except Exception:
            # The original task remains queued/running and can be retried by an
            # operator; never expose provider details to the requester.
            pass


@router.post("/projects/{project_id}/distill-tasks")
async def create_distill_task(
    project_id: str,
    body: DistillCreateRequest,
    ctx: RequestContext = Depends(get_request_context),
    projects: ProjectService = Depends(get_project_service),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
) -> Response:
    from openviking.server.projects.session_bindings import actor_from_context

    access = await projects.access(actor_from_context(ctx), project_id)
    module = await projects.store.get_module(ctx.account_id, project_id, body.module_id)
    if not module.is_leaf:
        raise InvalidArgumentError("Distillation target module must be a leaf")
    if access.project.status != "active":
        from openviking_cli.exceptions import ConflictError

        raise ConflictError("Project is archived")

    distill = await _distill_service(projects, ctx)
    key = body.idempotency_key or idempotency_key or ""
    task = await distill.create(
        account_id=ctx.account_id,
        project_id=project_id,
        user_id=ctx.user.user_id,
        session_ids=body.session_ids,
        module_id=body.module_id,
        kind=body.kind,
        area=body.area,
        instructions=body.instructions,
        template_id=body.template_id,
        idempotency_key=key,
    )
    should_generate = task.status == "queued" and task.version == 1
    if body.wait and should_generate:
        await _run_generation(projects, ctx, task.task_id)
        task = await distill.get(ctx.account_id, ctx.user.user_id, task.task_id)
    elif should_generate:
        # Generation has no response resources and persists every transition.
        asyncio.create_task(_run_generation(projects, ctx, task.task_id))
    return Response(status="ok", result=_task_result(task))


@router.get("/distill-tasks/{task_id}")
async def get_distill_task(
    task_id: str,
    ctx: RequestContext = Depends(get_request_context),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    distill = await _distill_service(projects, ctx)
    task = await distill.get(ctx.account_id, ctx.user.user_id, task_id)
    return Response(status="ok", result=_task_result(task))


@router.post("/distill-tasks/{task_id}/cancel")
async def cancel_distill_task(
    task_id: str,
    ctx: RequestContext = Depends(get_request_context),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    distill = await _distill_service(projects, ctx)
    task = await distill.cancel(ctx.account_id, ctx.user.user_id, task_id)
    return Response(status="ok", result=_task_result(task))


@router.put("/distill-tasks/{task_id}/draft")
async def update_distill_draft(
    task_id: str,
    body: DistillDraftRequest,
    ctx: RequestContext = Depends(get_request_context),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    distill = await _distill_service(projects, ctx)
    task = await distill.update_draft(
        ctx.account_id,
        ctx.user.user_id,
        task_id,
        [_candidate(item) for item in body.candidates],
    )
    return Response(status="ok", result=_task_result(task))


@router.post("/distill-tasks/{task_id}/publish")
async def publish_distill_task(
    task_id: str,
    body: dict[str, Any] | None = Body(default=None),
    ctx: RequestContext = Depends(get_request_context),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    strategy = "fail_if_exists"
    if body and body.get("conflict_strategy"):
        strategy = str(body["conflict_strategy"])
    if strategy not in {"fail_if_exists", "update_existing"}:
        raise InvalidArgumentError("Invalid conflict_strategy")
    distill = await _distill_service(
        projects, ctx, conflict_strategy=strategy
    )
    task = await distill.publish(ctx.account_id, ctx.user.user_id, task_id)
    return Response(status="ok", result=_task_result(task))
