# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from __future__ import annotations

import pytest

from openviking.server.projects.models import ModuleRecord, ProjectRecord
from openviking.server.projects.service import Actor, ProjectAccess
from openviking.server.projects.session_bindings import (
    change_module,
    ensure_message_binding,
    initialize_binding,
    validate_pair,
)
from openviking.session.session import SessionMeta, _with_project_source_tags
from openviking_cli.exceptions import ConflictError, InvalidArgumentError, PermissionDeniedError


class FakeProjects:
    def __init__(self) -> None:
        self.validated: list[tuple[str, str]] = []
        self.project = ProjectRecord(project_id="p1", name="P1", role_groups={"dev": "p1-dev"})
        self.modules = {
            "mod1": ModuleRecord(
                module_id="mod1", project_id="p1", name="One", path="services/one"
            ),
            "mod2": ModuleRecord(
                module_id="mod2", project_id="p1", name="Two", path="services/two"
            ),
        }

    async def validate_binding(self, actor, project_id, module_id):
        self.validated.append((project_id, module_id))
        if project_id != "p1":
            from openviking.server.projects.store import ProjectNotFoundError

            raise ProjectNotFoundError(project_id)
        if module_id not in self.modules:
            raise InvalidArgumentError("unknown module")
        return ProjectAccess(project=self.project, roles=["dev"], is_admin=False)

    async def access(self, actor, project_id):
        return ProjectAccess(project=self.project, roles=["dev"], is_admin=False)

    @property
    def store(self):
        outer = self

        class Store:
            async def get_module(self, account_id, project_id, module_id):
                return outer.modules[module_id]

            async def upsert_session_binding(self, account_id, record):
                return record

        return Store()


class FakeSession:
    def __init__(self, *, owner: str = "u1", project_id=None, module_id=None) -> None:
        self.session_id = "session-1"
        self.meta = SessionMeta(
            session_id=self.session_id,
            created_by_user_id=owner,
            project_id=project_id,
            module_id=module_id,
        )
        self.loaded = False
        self.saves = 0

    async def load(self) -> None:
        self.loaded = True

    async def _save_meta(self) -> None:
        self.saves += 1


@pytest.fixture
def actor():
    return Actor(account_id="acme", user_id="u1", group_ids=("p1-dev",))


def test_pair_required_and_legacy_meta_round_trip():
    assert validate_pair(None, None) is False
    assert validate_pair("p1", "mod1") is True
    with pytest.raises(InvalidArgumentError, match="together"):
        validate_pair("p1", None)

    legacy = SessionMeta.from_dict({"session_id": "old"})
    assert legacy.project_id is None and legacy.module_id is None
    assert "project_id" in legacy.to_dict()
    bound = SessionMeta.from_dict({"session_id": "new", "project_id": "p1", "module_id": "mod1"})
    assert bound.to_dict()["module_id"] == "mod1"


def test_project_source_tags_override_forged_labels():
    tags = _with_project_source_tags(
        ["project=forged", "module=forged", "type=decision"], "p1", "mod1"
    )
    assert tags == ["project=p1", "module=mod1", "type=decision"]
    assert _with_project_source_tags(["project=x"], None, None) == ["project=x"]


@pytest.mark.asyncio
async def test_initialize_new_binding(actor):
    projects = FakeProjects()
    session = FakeSession()
    assert await initialize_binding(projects, actor, session, "p1", "mod1") is True
    assert (session.meta.project_id, session.meta.module_id) == ("p1", "mod1")
    assert projects.validated == [("p1", "mod1")]
    assert await initialize_binding(projects, actor, session, None, None) is False


@pytest.mark.asyncio
async def test_message_binding_same_is_idempotent_but_module_change_conflicts(actor):
    projects = FakeProjects()
    session = FakeSession(project_id="p1", module_id="mod1")

    await ensure_message_binding(projects, actor, session, "p1", "mod1")
    assert projects.validated == []

    with pytest.raises(ConflictError, match="project-binding endpoint"):
        await ensure_message_binding(projects, actor, session, "p1", "mod2")
    with pytest.raises(ConflictError, match="another project"):
        await ensure_message_binding(projects, actor, session, "p2", "mod1")


@pytest.mark.asyncio
async def test_first_message_can_bind_auto_created_session(actor):
    projects = FakeProjects()
    session = FakeSession()
    await ensure_message_binding(projects, actor, session, "p1", "mod1")
    assert session.meta.project_id == "p1"
    assert projects.validated == [("p1", "mod1")]


@pytest.mark.asyncio
async def test_change_module_owner_only_and_persists(actor):
    projects = FakeProjects()
    session = FakeSession(project_id="p1", module_id="mod1")
    result = await change_module(projects, actor, session, "mod2")
    assert result["module_id"] == "mod2"
    assert session.meta.module_id == "mod2"
    assert session.saves == 1

    other = Actor(account_id="acme", user_id="u2")
    with pytest.raises(PermissionDeniedError):
        await change_module(projects, other, session, "mod1")

    admin = Actor(account_id="acme", user_id="root", role="root")
    await change_module(projects, admin, session, "mod1")
    assert session.meta.module_id == "mod1"


@pytest.mark.asyncio
async def test_unbound_session_cannot_change_module(actor):
    with pytest.raises(InvalidArgumentError, match="not bound"):
        await change_module(FakeProjects(), actor, FakeSession(), "mod1")
