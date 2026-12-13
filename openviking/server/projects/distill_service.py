# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Manual, review-before-publish session summarization/distillation.

This module deliberately contains no scheduler.  Tasks are only created by an
explicit user action and no draft becomes searchable until ``publish`` succeeds.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol
from uuid import uuid4

from openviking_cli.exceptions import (
    ConflictError,
    FailedPreconditionError,
    InvalidArgumentError,
    NotFoundError,
    PermissionDeniedError,
)

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = frozenset({"queued", "running", "draft_ready", "publishing"})
TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled", "failed"}),
    "running": frozenset({"draft_ready", "cancelled", "failed"}),
    "draft_ready": frozenset({"publishing", "discarded", "cancelled", "failed"}),
    "publishing": frozenset({"succeeded", "draft_ready", "failed"}),
    "succeeded": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "discarded": frozenset(),
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class DistillCandidate:
    title: str
    content: str
    area: str
    relative_path: str
    module_id: str
    tags: list[str] = field(default_factory=list)
    source_message_ids: list[str] = field(default_factory=list)
    selected: bool = True


@dataclass
class DistillTask:
    task_id: str
    account_id: str
    project_id: str
    requester_user_id: str
    session_ids: list[str]
    module_id: str
    kind: str = "distill"
    area: str = "team"
    status: str = "queued"
    idempotency_key: str = ""
    instructions: str = ""
    template_id: str | None = None
    candidates: list[DistillCandidate] = field(default_factory=list)
    published_uris: list[str] = field(default_factory=list)
    error: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DistillStore(Protocol):
    async def get_distill_task(self, account_id: str, task_id: str) -> DistillTask | None: ...

    async def find_distill_by_idempotency(
        self, account_id: str, requester_user_id: str, project_id: str, key: str
    ) -> DistillTask | None: ...

    async def has_active_distill_for_sessions(
        self, account_id: str, session_ids: list[str]
    ) -> bool: ...

    async def create_distill_task(self, task: DistillTask) -> DistillTask: ...

    async def update_distill_task(self, task: DistillTask) -> DistillTask: ...


class SessionReadAuthorizer(Protocol):
    async def can_read_session(
        self,
        account_id: str,
        user_id: str,
        session_id: str,
        *,
        project_id: str | None = None,
        module_id: str | None = None,
    ) -> bool: ...


class DistillPublisher(Protocol):
    async def publish_candidate(
        self, task: DistillTask, candidate: DistillCandidate
    ) -> str: ...


class DistillLLM(Protocol):
    async def generate_candidates(
        self, *, kind: str, sessions: list[dict[str, Any]], instructions: str,
        template_id: str | None, area: str, module_id: str,
    ) -> list[DistillCandidate]: ...


class ProjectDistillService:
    """Ownership, idempotency and state-machine checks for manual distillation."""

    def __init__(
        self,
        store: DistillStore,
        sessions: SessionReadAuthorizer,
        publisher: DistillPublisher,
        llm: DistillLLM | None = None,
        *,
        max_sessions: int = 10,
    ) -> None:
        self.store = store
        self.sessions = sessions
        self.publisher = publisher
        self.llm = llm
        self.max_sessions = max_sessions

    async def create(
        self,
        *,
        account_id: str,
        project_id: str,
        user_id: str,
        session_ids: list[str],
        module_id: str,
        kind: str = "distill",
        area: str = "team",
        instructions: str = "",
        template_id: str | None = None,
        idempotency_key: str = "",
    ) -> DistillTask:
        if kind not in {"summarize", "distill"}:
            raise InvalidArgumentError("kind must be summarize or distill")
        if not session_ids or len(session_ids) > self.max_sessions:
            raise InvalidArgumentError(
                f"session_ids must contain 1..{self.max_sessions} items"
            )
        if len(set(session_ids)) != len(session_ids):
            raise InvalidArgumentError("session_ids must not contain duplicates")
        if not module_id:
            raise InvalidArgumentError("module_id is required")

        if idempotency_key:
            existing = await self.store.find_distill_by_idempotency(
                account_id, user_id, project_id, idempotency_key
            )
            if existing is not None:
                return existing

        for session_id in session_ids:
            if not await self.sessions.can_read_session(
                account_id,
                user_id,
                session_id,
                project_id=project_id,
                module_id=module_id,
            ):
                # Do not distinguish missing and foreign sessions to callers.
                raise NotFoundError(f"Session {session_id} was not found")

        if await self.store.has_active_distill_for_sessions(account_id, session_ids):
            raise ConflictError("An active distillation task already covers one or more sessions")

        task = DistillTask(
            task_id=f"distill_{uuid4().hex}",
            account_id=account_id,
            project_id=project_id,
            requester_user_id=user_id,
            session_ids=session_ids,
            module_id=module_id,
            kind=kind,
            area=area,
            instructions=instructions,
            template_id=template_id,
            idempotency_key=idempotency_key,
        )
        return await self.store.create_distill_task(task)

    async def get(self, account_id: str, user_id: str, task_id: str) -> DistillTask:
        task = await self._owned_task(account_id, user_id, task_id)
        return task

    async def cancel(self, account_id: str, user_id: str, task_id: str) -> DistillTask:
        task = await self._owned_task(account_id, user_id, task_id)
        if task.status in {"cancelled", "discarded"}:
            return task
        return await self._save(task, "cancelled")

    async def update_draft(
        self,
        account_id: str,
        user_id: str,
        task_id: str,
        candidates: list[DistillCandidate],
    ) -> DistillTask:
        task = await self._owned_task(account_id, user_id, task_id)
        if task.status != "draft_ready":
            raise ConflictError("Only draft_ready tasks can be edited")
        if not candidates:
            raise InvalidArgumentError("At least one candidate is required; discard the task instead")
        for candidate in candidates:
            if not candidate.title.strip() or not candidate.content.strip():
                raise InvalidArgumentError("Candidate title and content must not be empty")
            if candidate.module_id != task.module_id:
                raise InvalidArgumentError("Candidate module must match the task module")
        task.candidates = candidates
        task.version += 1
        task.updated_at = utc_now()
        return await self.store.update_distill_task(task)

    async def mark_running(self, account_id: str, task_id: str) -> DistillTask:
        task = await self._get(account_id, task_id)
        return await self._save(task, "running")

    async def mark_failed(self, account_id: str, task_id: str, error: str) -> DistillTask:
        task = await self._get(account_id, task_id)
        if task.status in {"cancelled", "discarded", "succeeded"}:
            return task
        task.error = error[:2000]
        return await self._save(task, "failed")

    async def complete_draft(
        self, account_id: str, task_id: str, candidates: list[DistillCandidate]
    ) -> DistillTask:
        task = await self._get(account_id, task_id)
        if task.status == "cancelled":
            return task
        task.candidates = candidates
        task.error = None
        return await self._save(task, "draft_ready")

    async def publish(self, account_id: str, user_id: str, task_id: str) -> DistillTask:
        task = await self._owned_task(account_id, user_id, task_id)
        if task.status == "succeeded":
            return task
        if task.status != "draft_ready":
            raise ConflictError("Only reviewed draft_ready tasks can be published")
        selected = [candidate for candidate in task.candidates if candidate.selected]
        if not selected:
            raise InvalidArgumentError("Select at least one candidate before publishing")

        task = await self._save(task, "publishing")
        published: list[str] = []
        try:
            for candidate in selected:
                uri = await self.publisher.publish_candidate(task, candidate)
                published.append(uri)
        except PermissionDeniedError as exc:
            task.error = getattr(exc, "code", "PERMISSION_DENIED")
            task.status = "draft_ready"
            task.updated_at = utc_now()
            task.version += 1
            await self.store.update_distill_task(task)
            raise
        except ConflictError as exc:
            task.error = getattr(exc, "code", "CONFLICT")
            task.status = "draft_ready"
            task.updated_at = utc_now()
            task.version += 1
            await self.store.update_distill_task(task)
            raise
        except Exception as exc:
            # A failed candidate batch must be retryable. Already published
            # URIs remain recorded by the next successful attempt; the knowledge
            # service rejects an existing target unless explicitly updated.
            from openviking_cli.exceptions import OpenVikingError

            task.error = (
                getattr(exc, "code", None)
                if isinstance(exc, OpenVikingError)
                else "DISTILL_PUBLISH_FAILED"
            ) or "DISTILL_PUBLISH_FAILED"
            logger.exception("Distill publishing failed task_id=%s", task.task_id)
            task.status = "draft_ready"
            task.updated_at = utc_now()
            task.version += 1
            await self.store.update_distill_task(task)
            raise

        task.published_uris = list(dict.fromkeys([*task.published_uris, *published]))
        return await self._save(task, "succeeded")

    async def run_generation(self, account_id: str, task_id: str, sessions: list[dict[str, Any]]) -> DistillTask:
        """Execute the injected text-only LLM after ownership was checked at create."""

        if self.llm is None:
            raise FailedPreconditionError("No distillation language model is configured")
        task = await self.mark_running(account_id, task_id)
        try:
            candidates = await self.llm.generate_candidates(
                kind=task.kind,
                sessions=sessions,
                instructions=task.instructions,
                template_id=task.template_id,
                area=task.area,
                module_id=task.module_id,
            )
        except Exception as exc:
            # Persist only a stable, public-safe category. Provider messages
            # and request payloads remain in server logs, not task responses.
            from openviking_cli.exceptions import OpenVikingError

            safe_error = (
                getattr(exc, "code", None)
                if isinstance(exc, OpenVikingError)
                else "DISTILL_GENERATION_FAILED"
            ) or "DISTILL_GENERATION_FAILED"
            await self.mark_failed(account_id, task_id, safe_error)
            raise
        return await self.complete_draft(account_id, task_id, candidates)

    async def _owned_task(self, account_id: str, user_id: str, task_id: str) -> DistillTask:
        task = await self._get(account_id, task_id)
        if task.requester_user_id != user_id:
            raise NotFoundError(f"Distill task {task_id} was not found")
        return task

    async def _get(self, account_id: str, task_id: str) -> DistillTask:
        task = await self.store.get_distill_task(account_id, task_id)
        if task is None:
            raise NotFoundError(f"Distill task {task_id} was not found")
        return task

    async def _save(self, task: DistillTask, target: str) -> DistillTask:
        self._transition(task, target)
        return await self.store.update_distill_task(task)

    def _transition(self, task: DistillTask, target: str) -> DistillTask:
        if target not in TRANSITIONS[task.status]:
            raise ConflictError(
                f"Invalid distill task transition {task.status} -> {target}"
            )
        task.status = target
        task.updated_at = utc_now()
        task.version += 1
        # Callers that need persistence use ``_save_transition`` in the adapter;
        # keeping transition pure makes illegal states impossible in tests.
        return task
