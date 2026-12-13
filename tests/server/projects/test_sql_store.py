# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Transactional tests for the account-scoped SQL project store."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.elements import TextClause

from openviking.server.account_stores.sql_schema import Account, Group
from openviking.server.projects.distill_service import DistillTask
from openviking.server.projects.models import (
    KnowledgeAttributionRecord,
    ModuleRecord,
    ProjectRecord,
    SessionBindingRecord,
)
from openviking.server.projects.sql_models import (
    Base,
    OvProject,
    OvProjectModule,
    OvProjectRoleBinding,
)
from openviking.server.projects.sql_store import SQLProjectStore
from openviking.server.projects.store import ProjectConflictError, ProjectNotFoundError
from openviking_cli.exceptions import AlreadyExistsError, NotFoundError


@compiles(TextClause, "sqlite")
def _sqlite_timestamp_default(element, compiler, **kwargs):
    if str(element) == "CURRENT_TIMESTAMP(6)":
        return "CURRENT_TIMESTAMP"
    return compiler.visit_textclause(element, **kwargs)


@pytest.fixture
async def engine():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(dbapi_connection, _record):
        raw_connection = dbapi_connection._connection._conn
        raw_connection.create_collation("C", lambda left, right: (left > right) - (left < right))
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    tables = [
        Account.__table__,
        Group.__table__,
        OvProject.__table__,
        *[table for table in Base.metadata.sorted_tables if table.name.startswith("ov_project_")],
    ]
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync_connection: Base.metadata.create_all(
                sync_connection, tables=tables, checkfirst=True
            )
        )
    yield engine
    await engine.dispose()


@pytest.fixture
async def session_factory(engine):
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def store(session_factory):
    return SQLProjectStore(session_factory=session_factory, service_name="svc-a")


async def _account(session_factory, account_id: str, *, service_name: str = "svc-a") -> int:
    async with session_factory() as session:
        account_pk = await session.scalar(
            select(func.coalesce(func.max(Account.account_pk), 0) + 1)
        )
        account = Account(
            account_pk=account_pk,
            service_name=service_name,
            account_id=account_id,
        )
        session.add(account)
        await session.commit()
        return account_pk


def _project(project_id: str = "p1", **updates) -> ProjectRecord:
    values = {
        "project_id": project_id,
        "account_id": "acct-a",
        "name": "Project One",
        "description": "initial",
    }
    values.update(updates)
    return ProjectRecord(**values)


def _module(module_id: str = "mod-1", project_id: str = "p1", **updates) -> ModuleRecord:
    values = {
        "module_id": module_id,
        "project_id": project_id,
        "account_id": "acct-a",
        "name": "Module One",
        "path": "src/one",
    }
    values.update(updates)
    return ModuleRecord(**values)


async def test_get_project_where_contains_service_account_and_project(store, session_factory):
    account_pk = await _account(session_factory, "acct-a")
    await store.create_project("acct-a", _project())

    observed = {}

    class FakeSession:
        async def scalar(self, statement):
            observed["statement"] = str(statement)
            return None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class FakeTransaction:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class FakeSessionContext(FakeSession):
        def begin(self):
            return FakeTransaction()

    class FakeFactory:
        def __call__(self):
            return FakeSessionContext()

    isolated = SQLProjectStore(session_factory=FakeFactory(), service_name="svc-a")

    # Avoid an account lookup in this query-shape unit test.
    async def _fake_account_pk(session, account_id):
        return account_pk

    isolated._account_pk = _fake_account_pk
    with pytest.raises(ProjectNotFoundError):
        await isolated.get_project("acct-a", "p1")

    sql = " ".join(observed["statement"].split())
    assert "ov_projects.service_name = :service_name_1" in sql
    assert "ov_projects.account_pk = :account_pk_1" in sql
    assert "ov_projects.project_id = :project_id_1" in sql


async def test_crud_role_bindings_and_optimistic_lock(store, session_factory):
    account_pk = await _account(session_factory, "acct-a")
    created = await store.create_project("acct-a", _project())
    assert created.revision == 1
    assert await store.create_project("acct-a", _project()) == created
    with pytest.raises(AlreadyExistsError):
        await store.create_project("acct-a", _project(description="different"))

    updated = await store.update_project(
        "acct-a",
        "p1",
        _project(name="Renamed"),
        expected_revision=1,
    )
    assert updated.name == "Renamed"
    assert updated.revision == 2
    with pytest.raises(ProjectConflictError) as conflict:
        await store.update_project(
            "acct-a",
            "p1",
            _project(name="Stale"),
            expected_revision=1,
        )
    assert conflict.value.current_revision == 2

    async with session_factory() as session:
        group = Group(
            group_pk=1,
            service_name="svc-a",
            account_pk=account_pk,
            group_id="group-dev",
        )
        session.add(group)
        await session.commit()

    await store.set_role_binding("acct-a", "p1", "dev", "group-dev")
    assert await store.get_role_bindings("acct-a", "p1") == {"dev": "group-dev"}
    await store.delete_role_binding("acct-a", "p1", "dev")
    assert await store.get_role_bindings("acct-a", "p1") == {}

    module = await store.create_module("acct-a", _module())
    assert module.parent_id is None
    assert (await store.list_modules("acct-a", "p1"))[0].module_id == "mod-1"
    with pytest.raises(AlreadyExistsError):
        await store.create_module("acct-a", _module(name="different"))

    moved = await store.update_module(
        "acct-a",
        _module(name="Module Renamed"),
        expected_revision=1,
    )
    assert moved.name == "Module Renamed"
    assert moved.revision == 2
    await store.delete_module("acct-a", "p1", "mod-1")
    assert await store.list_modules("acct-a", "p1") == []


async def test_account_and_service_isolation(store, session_factory):
    await _account(session_factory, "acct-a")
    await _account(session_factory, "acct-b")
    await store.create_project("acct-a", _project())

    with pytest.raises(ProjectNotFoundError):
        await store.get_project("acct-b", "p1")
    with pytest.raises(NotFoundError):
        await store.get_project("missing", "p1")

    other_service = SQLProjectStore(session_factory=session_factory, service_name="svc-b")
    with pytest.raises(NotFoundError):
        await other_service.get_project("acct-a", "p1")


async def test_delete_project_cascades_only_its_rows(store, session_factory):
    await _account(session_factory, "acct-a")
    await _account(session_factory, "acct-b")
    await store.create_project("acct-a", _project("p1"))
    await store.create_project("acct-a", _project("p2"))
    await store.create_module("acct-a", _module(project_id="p1"))
    await store.create_module("acct-a", _module("mod-2", project_id="p2"))

    await store.delete_project("acct-a", "p1")
    assert [p.project_id for p in await store.list_projects("acct-a")] == ["p2"]
    assert [m.module_id for m in await store.list_modules("acct-a", "p2")] == ["mod-2"]

    async with session_factory() as session:
        remaining = await session.scalar(select(OvProjectModule.module_id))
        assert remaining == "mod-2"
        assert await session.scalar(select(OvProjectRoleBinding.id)) is None


async def test_constructor_accepts_dependencies_style_session(session_factory):
    await _account(session_factory, "acct-a")
    async with session_factory() as request_session:
        store = SQLProjectStore(session_factory=request_session, service_name="svc-a")
        assert store._session_factory is not session_factory
        assert await store.list_projects("acct-a") == []


async def test_update_project_can_remove_role_and_reuse_module_id_in_other_project(
    store, session_factory
):
    account_pk = await _account(session_factory, "acct-a")
    for group_pk, group_id in enumerate(("group-dev", "group-pm"), start=1):
        async with session_factory() as session:
            session.add(
                Group(
                    group_pk=group_pk,
                    service_name="svc-a",
                    account_pk=account_pk,
                    group_id=group_id,
                )
            )
            await session.commit()

    created = await store.create_project(
        "acct-a", _project(role_groups={"dev": "group-dev", "pm": "group-pm"})
    )
    replacement = created.model_copy(update={"role_groups": {"dev": "group-dev"}})
    updated = await store.update_project(
        "acct-a", "p1", replacement, expected_revision=created.revision
    )
    assert updated.role_groups == {"dev": "group-dev"}
    assert await store.get_role_bindings("acct-a", "p1") == {"dev": "group-dev"}

    await store.create_project("acct-a", _project("p2"))
    await store.create_module("acct-a", _module("shared-id", project_id="p1"))
    other = await store.create_module("acct-a", _module("shared-id", project_id="p2"))
    assert other.project_id == "p2"


async def test_account_delete_cascades_all_project_rows(store, session_factory):
    account_pk = await _account(session_factory, "acct-a")
    await _account(session_factory, "acct-b")
    await store.create_project("acct-a", _project())
    await store.create_module("acct-a", _module())

    async with session_factory() as session:
        account = await session.get(Account, account_pk)
        await session.delete(account)
        await session.commit()

    async with session_factory() as session:
        assert await session.scalar(select(OvProject.id)) is None
        assert await session.scalar(select(OvProjectModule.id)) is None


def _knowledge(uri: str, **updates) -> KnowledgeAttributionRecord:
    values = {
        "uri": uri,
        "project_id": "p1",
        "owner_project_id": "p1",
        "module_id": "mod-1",
        "owner_module_id": "mod-1",
        "area": "tech",
        "tags": ["project=p1"],
    }
    values.update(updates)
    return KnowledgeAttributionRecord(**values)


def _distill(task_id: str = "dst_1", **updates) -> DistillTask:
    values = {
        "task_id": task_id,
        "account_id": "acct-a",
        "project_id": "p1",
        "requester_user_id": "alice",
        "session_ids": ["s1"],
        "module_id": "mod-1",
    }
    values.update(updates)
    return DistillTask(**values)


def _snapshot(snapshot_id: str = "mfs_1", **updates) -> dict:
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
    values.update(updates)
    return values


async def _bootstrap_workflow(store, session_factory) -> None:
    await _account(session_factory, "acct-a")
    await store.create_project("acct-a", _project())
    await store.create_module("acct-a", _module())


async def test_knowledge_upsert_list_filters_pagination_and_account_scope(store, session_factory):
    await _bootstrap_workflow(store, session_factory)
    first = _knowledge("viking://resources/projects/p1/tech/a.md")
    await store.upsert_knowledge("acct-a", first)
    updated = first.model_copy(update={"tags": ["project=p1", "reviewed=true"]})
    saved = await store.upsert_knowledge("acct-a", updated)
    assert saved.revision == 2
    assert saved.account_id == "acct-a"

    for index in range(3):
        await store.upsert_knowledge(
            "acct-a",
            _knowledge(f"viking://resources/projects/p1/tech/page-{index}.md"),
        )
    page = await store.list_knowledge(
        "acct-a", project_id="p1", area="tech", tags=["reviewed=true"], limit=1
    )
    assert page["total"] == 1
    assert len(page["items"]) == 1
    assert page["next_cursor"] is None

    all_tech = await store.list_knowledge("acct-a", project_id="p1", limit=2)
    assert all_tech["total"] == 4
    assert all_tech["next_cursor"] == "2"
    second = await store.list_knowledge(
        "acct-a", project_id="p1", limit=2, cursor=all_tech["next_cursor"]
    )
    assert len(second["items"]) == 2
    assert (await store.list_knowledge("acct-b", project_id="p1"))["items"] == []


async def test_shared_registration_idempotent_upsert_and_account_scope(store, session_factory):
    await _account(session_factory, "acct-a")
    registration = {
        "uri": "viking://resources/shared",
        "adopted": True,
        "registered_by": "alice",
    }
    created = await store.register_shared_provision("acct-a", registration)
    assert created["revision"] == 1
    again = await store.register_shared_provision(
        "acct-a", {**registration, "registered_by": "bob"}
    )
    assert again["registered_by"] == "alice"
    upserted = await store.upsert_shared_registration(
        "acct-a", {**registration, "registered_by": "bob"}
    )
    assert upserted["registered_by"] == "bob"
    assert upserted["revision"] == 2
    assert (await store.get_shared_provision("acct-a"))["registered_by"] == "bob"
    assert await store.get_shared_registration("acct-b") is None


async def test_distill_idempotency_active_sessions_aliases_and_version_lock(store, session_factory):
    await _bootstrap_workflow(store, session_factory)
    task = _distill(idempotency_key="idem-1")
    assert await store.create_distill_task(task) == task
    assert await store.find_distill_by_idempotency("acct-a", "alice", "p1", "idem-1") == task
    assert await store.get_distill_task("acct-a", task.task_id) == task
    assert await store.get_distill_task("acct-b", task.task_id) is None
    assert await store.has_active_distill_for_sessions("acct-a", ["s1", "other"])
    assert await store.list_active_for_session("acct-a", "s1") == [task]

    running = deepcopy(task)
    running.status = "running"
    running.version = 2
    saved = await store.update_distill_task(running)
    assert saved.version == 2
    stale = deepcopy(running)
    stale.status = "failed"
    stale.version = 1
    with pytest.raises(ProjectConflictError):
        await store.update_distill_task(stale)

    succeeded = deepcopy(running)
    succeeded.status = "succeeded"
    succeeded.version = 3
    await store.update_distill_task(succeeded)
    assert not await store.has_active_distill_for_sessions("acct-a", ["s1"])
    duplicate = _distill("dst_2", idempotency_key="idem-1")
    assert await store.create_distill_task(duplicate) == succeeded

    alias_task = _distill("dst_alias", idempotency_key="")
    await store.create_task("acct-a", alias_task)
    assert await store.get_task("acct-a", "dst_alias") == alias_task
    assert await store.get_task_by_idempotency("acct-a", "alice", "p1", "") is None
    assert await store.update_task(alias_task) == alias_task


async def test_session_binding_crud_preserves_created_at_and_module_content(store, session_factory):
    await _bootstrap_workflow(store, session_factory)
    now = datetime.now(timezone.utc)
    record = SessionBindingRecord(
        session_id="s1",
        project_id="p1",
        module_id="mod-1",
        owner_user_id="alice",
        created_at=now,
        last_message_at=now,
    )
    await store.upsert_session_binding("acct-a", record)
    changed = record.model_copy(update={"last_message_at": None})
    saved = await store.upsert_session_binding("acct-a", changed)
    assert saved.created_at == now
    assert saved.last_message_at == now
    assert saved.revision == 2
    assert await store.get_session_binding("acct-a", "s1") == saved
    assert await store.list_session_bindings("acct-a", "p1") == [saved]
    assert await store.has_module_content("acct-a", "p1", "mod-1")
    assert await store.get_session_binding("acct-b", "s1") is None

    await store.delete_session_binding("acct-a", "s1")
    assert await store.get_session_binding("acct-a", "s1") is None
    assert await store.list_session_bindings("acct-a", "p1") == []


async def test_manifest_lifecycle_replace_files_and_scope(store, session_factory):
    await _bootstrap_workflow(store, session_factory)
    snapshot = _snapshot()
    files = [{"path": "src/a.py", "size": 10, "change_status": "added"}]
    created = await store.create_snapshot("acct-a", "p1", snapshot, files)
    assert created["account_id"] == "acct-a"
    assert created["reported_file_count"] == 2
    assert await store.create_snapshot("acct-a", "p1", snapshot, []) == created
    found = await store.find_snapshot(
        "acct-a",
        "p1",
        source="local",
        owner_user_id="alice",
        workspace_id="ws1",
        head_sha="abc123",
        manifest_hash="hash1",
        status="ready",
    )
    assert found["snapshot_id"] == "mfs_1"
    assert await store.find_snapshot("acct-b", "p1", manifest_hash="hash1") is None
    assert await store.get_snapshot("acct-a", "p1", "missing") is None

    await store.create_snapshot("acct-a", "p1", _snapshot("mfs_upload", status="receiving"), ())
    completed = _snapshot("mfs_upload", status="ready", file_count=1, manifest_hash="hash2")
    result = await store.complete_snapshot(
        "acct-a",
        "p1",
        "mfs_upload",
        completed,
        [{"path": "src/b.py", "size": 20}],
    )
    assert result["manifest_hash"] == "hash2"
    assert await store.list_manifest_files("acct-a", "p1", "mfs_upload") == [
        {"path": "src/b.py", "size": 20}
    ]
    replaced = await store.replace_manifest_files(
        "acct-a",
        "p1",
        "mfs_upload",
        [{"path": "src/c.py", "type": "file", "size": 30}],
    )
    assert replaced == 1
    assert [
        row["path"] for row in await store.list_manifest_files("acct-a", "p1", "mfs_upload")
    ] == ["src/c.py"]

    await store.create_snapshot("acct-a", "p1", _snapshot("mfs_failed", status="receiving"), ())
    await store.fail_snapshot("acct-a", "p1", "mfs_failed", "bad manifest")
    failed = await store.get_snapshot("acct-a", "p1", "mfs_failed")
    assert failed["status"] == "failed"
    assert failed["error_message"] == "bad manifest"


async def test_prune_snapshots_and_record_git_sync(store, session_factory):
    await _bootstrap_workflow(store, session_factory)
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for index in range(3):
        await store.create_snapshot(
            "acct-a",
            "p1",
            _snapshot(
                f"mfs_{index}",
                manifest_hash=f"hash-{index}",
                created_at=(base + timedelta(days=index)).isoformat(),
            ),
            (),
        )
    removed = await store.prune_snapshots(
        "acct-a",
        "p1",
        source="local",
        owner_user_id="alice",
        workspace_id="ws1",
        keep=1,
    )
    assert removed == 2
    assert await store.get_snapshot("acct-a", "p1", "mfs_2") is not None

    before = await store.get_project("acct-a", "p1")
    await store.record_git_sync(
        "acct-a",
        "p1",
        status="ready",
        branch="main",
        head_sha="new-sha",
        previous_head_sha="old-sha",
        error=None,
    )
    after = await store.get_project("acct-a", "p1")
    assert after.git_status == "ready"
    assert after.git_branch == "main"
    assert after.git_commit_sha == "new-sha"
    assert after.git_last_error_sanitized is None
    assert after.name == before.name
    assert after.revision == before.revision + 1
