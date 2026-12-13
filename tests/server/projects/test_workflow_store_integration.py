# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Protocol compatibility checks with the real JSON workflow store."""

from __future__ import annotations

import pytest

from openviking.server.projects.distill_service import (
    DistillCandidate,
    ProjectDistillService,
)
from openviking.server.projects.file_store import FileProjectStore
from openviking.server.projects.models import ModuleRecord, ProjectRecord
from openviking_cli.exceptions import NotFoundError


class Reader:
    async def can_read_session(
        self, account_id, user_id, session_id, *, project_id=None, module_id=None
    ):
        return user_id == "alice" and session_id == "session-1"


class LLM:
    async def generate_candidates(self, **kwargs):
        return [
            DistillCandidate(
                title="Decision",
                content="Use module boundaries.",
                area="team",
                relative_path="decisions/boundaries.md",
                module_id=kwargs["module_id"],
                tags=["type=decision"],
            )
        ]


class Publisher:
    def __init__(self):
        self.calls = []

    async def publish_candidate(self, task, candidate):
        self.calls.append((task.task_id, candidate.relative_path))
        return f"viking://resources/projects/p1/team/{candidate.relative_path}"


@pytest.mark.asyncio
async def test_distill_full_lifecycle_with_file_store(tmp_path):
    store = FileProjectStore(tmp_path / "state")
    await store.create_project(
        "acct", ProjectRecord(project_id="p1", name="Project", created_by="alice")
    )
    module = await store.create_module(
        "acct",
        ModuleRecord(project_id="p1", name="General", slug="general", path=""),
    )
    publisher = Publisher()
    service = ProjectDistillService(store=store, sessions=Reader(), publisher=publisher, llm=LLM())

    task = await service.create(
        account_id="acct",
        project_id="p1",
        user_id="alice",
        session_ids=["session-1"],
        module_id=module.module_id,
        idempotency_key="request-1",
    )
    assert task.status == "queued"
    duplicate = await service.create(
        account_id="acct",
        project_id="p1",
        user_id="alice",
        session_ids=["session-1"],
        module_id=module.module_id,
        idempotency_key="request-1",
    )
    assert duplicate.task_id == task.task_id

    with pytest.raises(NotFoundError):
        await service.get("acct", "bob", task.task_id)

    running = await service.mark_running("acct", task.task_id)
    assert running.status == "running"
    draft = await service.complete_draft(
        "acct", task.task_id, await LLM().generate_candidates(module_id=module.module_id)
    )
    assert draft.status == "draft_ready"
    assert draft.version > running.version

    edited = await service.update_draft(
        "acct",
        "alice",
        task.task_id,
        [DistillCandidate(**{**draft.candidates[0].__dict__, "title": "Edited"})],
    )
    assert edited.candidates[0].title == "Edited"

    published = await service.publish("acct", "alice", task.task_id)
    assert published.status == "succeeded"
    assert len(published.published_uris) == 1
    again = await service.publish("acct", "alice", task.task_id)
    assert again.status == "succeeded"
    assert len(publisher.calls) == 1

    reopened = await FileProjectStore(tmp_path / "state").get_distill_task("acct", task.task_id)
    assert reopened.status == "succeeded"
    assert reopened.candidates[0].title == "Edited"
    assert reopened.to_dict()["task_id"] == task.task_id
