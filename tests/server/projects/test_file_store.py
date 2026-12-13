# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from openviking.server.projects.distill_service import DistillTask
from openviking.server.projects.models import (
    DistillTaskRecord,
    KnowledgeAttributionRecord,
    ModuleRecord,
    ProjectRecord,
    SessionBindingRecord,
)
from openviking.server.projects.store import ProjectConflictError, ProjectNotFoundError
from openviking_cli.exceptions import AlreadyExistsError, InvalidArgumentError


def _project(project_id: str, *, name: str = "P1", revision: int = 1) -> ProjectRecord:
    return ProjectRecord(project_id=project_id, name=name, revision=revision)


def _module(
    module_id: str,
    project_id: str = "p1",
    *,
    path: str = "",
    revision: int = 1,
) -> ModuleRecord:
    return ModuleRecord(
        module_id=module_id,
        project_id=project_id,
        name=module_id,
        path=path,
        revision=revision,
    )


@pytest.mark.asyncio
async def test_project_round_trip_and_account_isolation(file_store):
    project = await file_store.create_project("acct-a", _project("p1", revision=1))
    assert project.name == "P1"
    assert (await file_store.get_project("acct-a", "p1")).project_id == "p1"
    with pytest.raises(ProjectNotFoundError):
        await file_store.get_project("acct-b", "p1")


@pytest.mark.asyncio
async def test_update_requires_revision(file_store):
    await file_store.create_project("a", _project("p1", revision=1))
    changed = _project("p1", name="new", revision=2)
    updated = await file_store.update_project("a", "p1", changed, expected_revision=1)
    assert updated.name == "new"
    with pytest.raises(ProjectConflictError) as exc_info:
        await file_store.update_project("a", "p1", changed, expected_revision=1)
    assert exc_info.value.details["current_revision"] == 2


@pytest.mark.asyncio
async def test_role_bindings_replace_only_requested_project(file_store):
    await file_store.create_project("a", _project("p1", revision=1))
    await file_store.create_project("a", _project("p2", revision=1))
    await file_store.set_role_binding("a", "p1", "dev", "p1-dev")
    await file_store.set_role_binding("a", "p1", "pm", "p1-pm")
    await file_store.set_role_binding("a", "p2", "dev", "p2-dev")

    assert await file_store.get_role_bindings("a", "p1") == {
        "dev": "p1-dev",
        "pm": "p1-pm",
    }
    await file_store.set_role_binding("a", "p1", "dev", "p1-dev-new")
    assert (await file_store.get_role_bindings("a", "p1"))["dev"] == "p1-dev-new"
    assert await file_store.get_role_bindings("a", "p2") == {"dev": "p2-dev"}

    with pytest.raises((InvalidArgumentError, ValueError)):
        await file_store.set_role_binding("a", "p1", "dev", "../bad")


@pytest.mark.asyncio
async def test_role_binding_updates_are_reflected_on_project_record(file_store):
    project = _project("p1").model_copy(update={"role_groups": {"dev": "p1-dev"}})
    await file_store.create_project("a", project)
    assert (await file_store.get_project("a", "p1")).role_groups == {"dev": "p1-dev"}

    await file_store.set_role_binding("a", "p1", "pm", "p1-pm")
    assert (await file_store.get_project("a", "p1")).role_groups == {
        "dev": "p1-dev",
        "pm": "p1-pm",
    }

    await file_store.delete_role_binding("a", "p1", "dev")
    assert (await file_store.get_project("a", "p1")).role_groups == {"pm": "p1-pm"}


@pytest.mark.asyncio
async def test_create_project_is_idempotent_only_for_same_record(file_store):
    created = await file_store.create_project("a", _project("p1"))
    assert await file_store.create_project("a", created) == created

    with pytest.raises(AlreadyExistsError):
        await file_store.create_project("a", _project("p1", name="different"))


@pytest.mark.asyncio
async def test_list_projects_hides_archived_until_requested(file_store):
    await file_store.create_project("a", _project("p1"))
    await file_store.create_project("a", _project("p2"))
    archived = await file_store.set_project_status("a", "p2", "archived")

    assert [project.project_id for project in await file_store.list_projects("a")] == ["p1"]
    assert [
        project.project_id for project in await file_store.list_projects("a", include_archived=True)
    ] == ["p1", "p2"]
    assert archived.status == "archived"
    assert archived.revision == 2
    assert archived.archived_at is not None

    restored = await file_store.set_project_status("a", "p2", "active")
    assert restored.archived_at is None
    assert restored.revision == 3


@pytest.mark.asyncio
async def test_delete_project_removes_all_control_plane_documents(file_store, tmp_path):
    await file_store.create_project("a", _project("p1"))
    await file_store.set_role_binding("a", "p1", "dev", "p1-dev")
    await file_store.create_module("a", _module("mod1"))
    await file_store.upsert_knowledge("a", _knowledge("viking://resources/projects/p1/a.md"))
    await file_store.create_snapshot("a", "p1", _snapshot("mfs_delete"), ())
    await file_store.delete_project("a", "p1")

    with pytest.raises(ProjectNotFoundError):
        await file_store.get_project("a", "p1")
    assert await file_store.get_role_bindings("a", "p1") == {}
    assert await file_store.list_modules("a", "p1") == []

    state_path = tmp_path / "project-control-plane" / "a"
    assert not (state_path / "projects.json").read_text(encoding="utf-8").count('"p1"')
    role_data = json.loads((state_path / "role-bindings.json").read_text(encoding="utf-8"))
    assert role_data["bindings"] == {}
    assert (await file_store.list_knowledge("a"))["items"] == []
    assert await file_store.get_snapshot("a", "p1", "mfs_delete") is None


@pytest.mark.asyncio
async def test_module_crud_and_project_scoping(file_store):
    await file_store.create_project("a", _project("p1"))
    created = await file_store.create_module("a", _module("mod1", path="src\\api"))
    assert created.path == "src/api"

    fetched = await file_store.get_module("a", "p1", "mod1")
    assert fetched == created
    assert [module.module_id for module in await file_store.list_modules("a", "p1")] == ["mod1"]

    changed = created.model_copy(update={"name": "API", "revision": 2})
    updated = await file_store.update_module("a", changed, expected_revision=1)
    assert updated.name == "API"
    with pytest.raises(ProjectConflictError):
        await file_store.update_module("a", changed, expected_revision=1)

    with pytest.raises(ProjectNotFoundError):
        await file_store.get_module("b", "p1", "mod1")
    with pytest.raises(ProjectNotFoundError):
        await file_store.get_module("a", "p1", "missing")

    await file_store.delete_module("a", "p1", "mod1")
    assert await file_store.list_modules("a", "p1") == []
    with pytest.raises(ProjectNotFoundError):
        await file_store.delete_module("a", "p1", "mod1")


@pytest.mark.asyncio
async def test_module_id_is_unique_within_account(file_store):
    await file_store.create_project("a", _project("p1"))
    await file_store.create_project("a", _project("p2"))
    await file_store.create_module("a", _module("mod1", "p1"))

    with pytest.raises(AlreadyExistsError):
        await file_store.create_module("a", _module("mod1", "p2"))


@pytest.mark.asyncio
async def test_missing_project_rejects_writes_but_reads_empty_collections(file_store):
    with pytest.raises(ProjectNotFoundError):
        await file_store.create_module("a", _module("mod1"))
    assert await file_store.list_modules("a", "missing") == []
    assert await file_store.get_role_bindings("a", "missing") == {}
    with pytest.raises(ProjectNotFoundError):
        await file_store.set_role_binding("a", "missing", "dev", "missing-dev")


@pytest.mark.asyncio
async def test_project_record_id_cannot_be_reassigned_in_url(file_store):
    await file_store.create_project("a", _project("p1"))
    with pytest.raises(InvalidArgumentError):
        await file_store.update_project(
            "a",
            "p1",
            _project("p2", revision=2),
            expected_revision=1,
        )


@pytest.mark.asyncio
async def test_reopening_store_preserves_records(file_store, tmp_path):
    await file_store.create_project("a", _project("p1"))
    await file_store.set_role_binding("a", "p1", "dev", "p1-dev")
    expected = await file_store.get_project("a", "p1")

    reopened = type(file_store)(root=tmp_path / "project-control-plane")
    assert await reopened.get_project("a", "p1") == expected
    assert await reopened.get_role_bindings("a", "p1") == {"dev": "p1-dev"}


def _knowledge(uri: str, **overrides) -> KnowledgeAttributionRecord:
    values = {
        "uri": uri,
        "project_id": "p1",
        "owner_project_id": "p1",
        "module_id": "mod1",
        "owner_module_id": "mod1",
        "area": "tech",
        "tags": ["project=p1"],
    }
    values.update(overrides)
    return KnowledgeAttributionRecord(**values)


def _distill(task_id: str = "distill_1", **overrides) -> DistillTask:
    values = {
        "task_id": task_id,
        "account_id": "a",
        "project_id": "p1",
        "requester_user_id": "alice",
        "session_ids": ["s1"],
        "module_id": "mod1",
    }
    values.update(overrides)
    return DistillTask(**values)


async def _bootstrap(file_store, account_id: str = "a") -> None:
    await file_store.create_project(account_id, _project("p1"))
    await file_store.create_module(account_id, _module("mod1"))


@pytest.mark.asyncio
async def test_knowledge_upsert_deduplicates_uri_and_filters_by_scope(file_store):
    await _bootstrap(file_store)
    first = _knowledge("viking://resources/projects/p1/tech/a.md")
    await file_store.upsert_knowledge("a", first)
    updated = first.model_copy(update={"tags": ["project=p1", "reviewed=true"]})
    await file_store.upsert_knowledge("a", updated)

    page = await file_store.list_knowledge("a", project_id="p1", area="tech")
    assert page["total"] == 1
    assert page["items"][0].tags == ["project=p1", "reviewed=true"]
    assert page["items"][0].revision == 2

    unfiltered = await file_store.list_knowledge(
        "a",
        project_id="p1",
        module_id=None,
        area=None,
        scope="project",
        tags=[],
        limit=5,
        cursor=None,
    )
    assert unfiltered["total"] == 1

    second = _knowledge(
        "viking://resources/shared/team/b.md",
        scope="shared",
        project_id=None,
        module_id=None,
    )
    await file_store.upsert_knowledge("a", second)
    shared = await file_store.list_knowledge(
        "a",
        owner_project_id="p1",
        scope="shared",
        tags=["project=p1"],
    )
    assert [item.uri for item in shared["items"]] == [second.uri]
    assert await file_store.list_knowledge("b", project_id="p1") == {
        "items": [],
        "next_cursor": None,
        "total": 0,
    }


@pytest.mark.asyncio
async def test_shared_registration_is_account_scoped_and_idempotent(file_store):
    registration = {
        "uri": "viking://resources/shared",
        "adopted": True,
        "registered_by": "alice",
    }
    created = await file_store.register_shared_provision("a", registration)
    assert created["uri"] == registration["uri"]
    again = await file_store.register_shared_provision(
        "a",
        {**registration, "registered_by": "bob"},
    )
    assert again["registered_by"] == "alice"
    upserted = await file_store.upsert_shared_registration(
        "a",
        {**registration, "registered_by": "bob"},
    )
    assert upserted["registered_by"] == "bob"
    assert (await file_store.get_shared_registration("a"))["registered_by"] == "bob"
    assert await file_store.get_shared_provision("a") is not None
    assert await file_store.get_shared_registration("b") is None


@pytest.mark.asyncio
async def test_distill_idempotency_active_sessions_and_version_lock(file_store):
    await _bootstrap(file_store)
    task = _distill(idempotency_key="idem-1")
    created = await file_store.create_distill_task(task)
    assert created == task
    assert await file_store.find_distill_by_idempotency("a", "alice", "p1", "idem-1") == task
    assert await file_store.get_distill_task("a", task.task_id) == task
    assert await file_store.get_distill_task("b", task.task_id) is None
    assert await file_store.has_active_distill_for_sessions("a", ["s1", "other"])

    task.status = "running"
    task.version = 2
    saved = await file_store.update_distill_task(task)
    assert saved.version == 2
    stale = deepcopy(task)
    stale.status = "failed"
    stale.version = 1
    with pytest.raises(ProjectConflictError):
        await file_store.update_distill_task(stale)

    same_version = deepcopy(task)
    same_version.status = "failed"
    with pytest.raises(ProjectConflictError):
        await file_store.update_distill_task(same_version)

    task.status = "succeeded"
    task.version = 3
    await file_store.update_distill_task(task)
    assert not await file_store.has_active_distill_for_sessions("a", ["s1"])

    duplicate = _distill("distill_2", session_ids=["s1"], idempotency_key="idem-1")
    assert await file_store.create_distill_task(duplicate) == task


@pytest.mark.asyncio
async def test_distill_short_aliases_and_active_session_list(file_store):
    await _bootstrap(file_store)
    task = _distill()
    await file_store.create_task("a", task)
    assert await file_store.get_task("a", task.task_id) == task
    assert await file_store.get_task_by_idempotency("a", "alice", "p1", "") is None
    assert await file_store.list_active_for_session("a", "s1") == [task]
    assert await file_store.list_active_for_session("a", "missing") == []

    record = DistillTaskRecord(
        task_id="dst_record1",
        project_id="p1",
        module_id="mod1",
        requester_user_id="alice",
        session_ids=["s2"],
    )
    stored = await file_store.create_task("a", record)
    assert stored.task_id == "dst_record1"
    assert await file_store.get_task("a", "dst_record1") == stored


@pytest.mark.asyncio
async def test_session_binding_upsert_preserves_created_at_and_is_account_scoped(file_store):
    await _bootstrap(file_store)
    now = datetime.now(timezone.utc)
    record = SessionBindingRecord(
        session_id="s1",
        project_id="p1",
        module_id="mod1",
        owner_user_id="alice",
        created_at=now,
        last_message_at=now,
    )
    await file_store.upsert_session_binding("a", record)
    changed = record.model_copy(update={"module_id": "mod1", "last_message_at": None})
    await file_store.upsert_session_binding("a", changed)

    stored = await file_store.get_session_binding("a", "s1")
    assert stored.session_id == "s1"
    assert stored.created_at == now
    assert stored.revision == 2
    assert await file_store.get_session_binding("b", "s1") is None


def _snapshot(snapshot_id: str = "mfs_1", **overrides) -> dict:
    values = {
        "snapshot_id": snapshot_id,
        "source": "local",
        "owner_user_id": "alice",
        "workspace_id": "ws1",
        "head_sha": "abc123",
        "manifest_hash": "hash1",
        "status": "ready",
        "file_count": 1,
        "reported_file_count": 2,
        "created_at": "2026-12-12T00:00:00+00:00",
    }
    values.update(overrides)
    return values


@pytest.mark.asyncio
async def test_manifest_snapshot_dedupe_complete_fail_and_scope(file_store):
    await _bootstrap(file_store)
    snapshot = _snapshot()
    files = [{"path": "src/a.py", "size": 10, "change_status": "added"}]
    stored = await file_store.create_snapshot("a", "p1", snapshot, files)
    assert stored["account_id"] == "a"
    assert stored["reported_file_count"] == 2

    found = await file_store.find_snapshot(
        "a",
        "p1",
        source="local",
        owner_user_id="alice",
        workspace_id="ws1",
        head_sha="abc123",
        manifest_hash="hash1",
        status="ready",
    )
    assert found["snapshot_id"] == "mfs_1"
    assert await file_store.find_snapshot("b", "p1", manifest_hash="hash1") is None
    assert await file_store.get_snapshot("a", "p1", "mfs_1") is not None
    assert await file_store.get_snapshot("a", "p1", "missing") is None

    await file_store.create_snapshot("a", "p1", _snapshot("mfs_upload", status="receiving"), ())
    completed = _snapshot("mfs_upload", status="ready", file_count=1, manifest_hash="hash2")
    result = await file_store.complete_snapshot(
        "a",
        "p1",
        "mfs_upload",
        completed,
        [{"path": "src/b.py", "size": 20}],
    )
    assert result["manifest_hash"] == "hash2"
    assert await file_store.list_manifest_files("a", "p1", "mfs_upload") == [
        {"path": "src/b.py", "size": 20}
    ]

    await file_store.create_snapshot("a", "p1", _snapshot("mfs_failed", status="receiving"), ())
    await file_store.fail_snapshot("a", "p1", "mfs_failed", "bad manifest")
    failed = await file_store.get_snapshot("a", "p1", "mfs_failed")
    assert failed["status"] == "failed"
    assert failed["error_message"] == "bad manifest"


@pytest.mark.asyncio
async def test_prune_snapshots_keeps_newest_matching_versions(file_store):
    await _bootstrap(file_store)
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for index in range(3):
        await file_store.create_snapshot(
            "a",
            "p1",
            _snapshot(
                f"mfs_{index}",
                manifest_hash=f"hash-{index}",
                created_at=(base + timedelta(days=index)).isoformat(),
            ),
            (),
        )
    await file_store.prune_snapshots(
        "a",
        "p1",
        source="local",
        owner_user_id="alice",
        workspace_id="ws1",
        keep=1,
    )
    assert await file_store.get_snapshot("a", "p1", "mfs_0") is None
    assert await file_store.get_snapshot("a", "p1", "mfs_1") is None
    assert await file_store.get_snapshot("a", "p1", "mfs_2") is not None


@pytest.mark.asyncio
async def test_record_git_sync_only_updates_git_fields(file_store):
    await _bootstrap(file_store)
    await file_store.record_git_sync(
        "a",
        "p1",
        status="ready",
        branch="main",
        head_sha="new-sha",
        previous_head_sha="old-sha",
        error=None,
    )
    project = await file_store.get_project("a", "p1")
    assert project.git_status == "ready"
    assert project.git_branch == "main"
    assert project.git_commit_sha == "new-sha"
    assert project.git_last_error_sanitized is None
    assert project.name == "P1"
    assert project.revision == 2
