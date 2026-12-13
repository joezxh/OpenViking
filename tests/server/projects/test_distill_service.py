# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from copy import deepcopy

import pytest

from openviking.server.projects.distill_service import (
    DistillCandidate,
    ProjectDistillService,
)
from openviking_cli.exceptions import ConflictError, NotFoundError, PermissionDeniedError


class FakeStore:
    def __init__(self):
        self.tasks = {}

    async def get_distill_task(self, account_id, task_id):
        task = self.tasks.get(task_id)
        return deepcopy(task) if task and task.account_id == account_id else None

    async def find_distill_by_idempotency(self, account_id, user_id, project_id, key):
        for task in self.tasks.values():
            if (task.account_id, task.requester_user_id, task.project_id, task.idempotency_key) == (
                account_id,
                user_id,
                project_id,
                key,
            ):
                return deepcopy(task)
        return None

    async def has_active_distill_for_sessions(self, account_id, session_ids):
        wanted = set(session_ids)
        return any(
            task.account_id == account_id
            and task.status in {"queued", "running", "draft_ready", "publishing"}
            and wanted.intersection(task.session_ids)
            for task in self.tasks.values()
        )

    async def create_distill_task(self, task):
        self.tasks[task.task_id] = deepcopy(task)
        return deepcopy(task)

    async def update_distill_task(self, task):
        self.tasks[task.task_id] = deepcopy(task)
        return deepcopy(task)


class FakeSessions:
    def __init__(self, readable=("s1",)):
        self.readable = set(readable)

    async def can_read_session(
        self, account_id, user_id, session_id, *, project_id=None, module_id=None
    ):
        # Tests can encode a foreign binding by removing the pair explicitly.
        if project_id == "other":
            return False
        return (user_id, session_id) in {("u1", item) for item in self.readable}


class FakePublisher:
    def __init__(self):
        self.calls = []

    async def publish_candidate(self, task, candidate):
        self.calls.append((task.task_id, candidate.title))
        if candidate.title == "denied":
            raise PermissionDeniedError("denied")
        return f"viking://resources/projects/p1/tech/{candidate.relative_path}"


def candidate(title="Decision", selected=True):
    return DistillCandidate(
        title=title,
        content="confirmed decision",
        area="tech",
        relative_path="decisions/cache.md",
        module_id="mod1",
        selected=selected,
    )


@pytest.mark.asyncio
async def test_create_is_idempotent_and_hides_foreign_sessions():
    store = FakeStore()
    service = ProjectDistillService(store, FakeSessions(), FakePublisher())
    first = await service.create(
        account_id="acct",
        project_id="p1",
        user_id="u1",
        session_ids=["s1"],
        module_id="mod1",
        idempotency_key="key-1",
    )
    replay = await service.create(
        account_id="acct",
        project_id="p1",
        user_id="u1",
        session_ids=["s1"],
        module_id="mod1",
        idempotency_key="key-1",
    )
    assert replay.task_id == first.task_id
    assert len(store.tasks) == 1

    with pytest.raises(NotFoundError):
        await service.create(
            account_id="acct",
            project_id="p1",
            user_id="u1",
            session_ids=["s2"],
            module_id="mod1",
        )


@pytest.mark.asyncio
async def test_only_requester_can_read_and_edit():
    store = FakeStore()
    service = ProjectDistillService(store, FakeSessions(), FakePublisher())
    task = await service.create(
        account_id="acct", project_id="p1", user_id="u1", session_ids=["s1"], module_id="mod1"
    )
    with pytest.raises(NotFoundError):
        await service.get("acct", "u2", task.task_id)
    with pytest.raises(NotFoundError):
        await service.cancel("acct", "u2", task.task_id)


@pytest.mark.asyncio
async def test_manual_draft_must_be_reviewed_before_publish():
    publisher = FakePublisher()
    service = ProjectDistillService(FakeStore(), FakeSessions(), publisher)
    task = await service.create(
        account_id="acct", project_id="p1", user_id="u1", session_ids=["s1"], module_id="mod1"
    )
    with pytest.raises(ConflictError):
        await service.publish("acct", "u1", task.task_id)

    await service.mark_running("acct", task.task_id)
    draft = await service.complete_draft("acct", task.task_id, [candidate()])
    assert draft.status == "draft_ready"
    assert publisher.calls == []

    published = await service.publish("acct", "u1", task.task_id)
    assert published.status == "succeeded"
    assert len(published.published_uris) == 1
    assert publisher.calls == [(task.task_id, "Decision")]


@pytest.mark.asyncio
async def test_publish_permission_failure_returns_to_editable_draft():
    store = FakeStore()
    service = ProjectDistillService(store, FakeSessions(), FakePublisher())
    task = await service.create(
        account_id="acct", project_id="p1", user_id="u1", session_ids=["s1"], module_id="mod1"
    )
    await service.mark_running("acct", task.task_id)
    await service.complete_draft("acct", task.task_id, [candidate("denied")])
    with pytest.raises(PermissionDeniedError):
        await service.publish("acct", "u1", task.task_id)
    failed = await service.get("acct", "u1", task.task_id)
    assert failed.status == "draft_ready"
    assert failed.error == "PERMISSION_DENIED"


@pytest.mark.asyncio
async def test_cancel_and_active_session_conflict():
    store = FakeStore()
    service = ProjectDistillService(store, FakeSessions(), FakePublisher())
    task = await service.create(
        account_id="acct",
        project_id="p1",
        user_id="u1",
        session_ids=["s1"],
        module_id="mod1",
        idempotency_key="other",
    )
    with pytest.raises(ConflictError):
        await service.create(
            account_id="acct", project_id="p1", user_id="u1", session_ids=["s1"], module_id="mod1"
        )
    cancelled = await service.cancel("acct", "u1", task.task_id)
    assert cancelled.status == "cancelled"
    # Cancelling releases the session for a new explicit task.
    replacement = await service.create(
        account_id="acct", project_id="p1", user_id="u1", session_ids=["s1"], module_id="mod1"
    )
    assert replacement.task_id != task.task_id
