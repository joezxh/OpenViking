# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Behavior tests for project/shared knowledge without a vector DB."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from openviking.server.identity import RequestContext, Role
from openviking.server.projects.knowledge_service import (
    SHARED_ROOT,
    ProjectKnowledgeService,
    build_publish_tags,
    normalize_relative_path,
)
from openviking_cli.exceptions import (
    ConflictError,
    InvalidArgumentError,
    NotFoundError,
    PermissionDeniedError,
)
from openviking_cli.session.user_id import UserIdentifier

PROJECT_ROOT = "viking://resources/projects/p1"
TECH_URI = f"{PROJECT_ROOT}/tech/decisions/cache.md"
PUBLIC_URI = f"{PROJECT_ROOT}/public/release.md"
SHARED_URI = "viking://resources/shared/p1/lessons/cache.md"


def user_ctx(
    user_id: str = "u-sales",
    groups: list[str] | None = None,
    *,
    role: Role = Role.USER,
) -> RequestContext:
    return RequestContext(
        user=UserIdentifier("acme", user_id),
        role=role,
        group_ids=tuple(groups or []),
    )


def _hit(uri: str, score: float = 0.8, **extra: Any) -> dict[str, Any]:
    return {
        "uri": uri,
        "score": score,
        "abstract": f"abstract for {uri}",
        "title": uri.rsplit("/", 1)[-1],
        **extra,
    }


class FakeSearch:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.results: list[dict[str, Any]] = []

    async def find(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(kwargs)
        return {"resources": list(self.results), "memories": [], "skills": []}


class FakeFs:
    def __init__(self) -> None:
        self.readable: set[str] = set()
        self.writable: set[str] = set()
        self.exists: set[str] = set()
        self.readable_sessions: set[str] = set()
        self.writes: list[dict[str, Any]] = []
        self.directories: list[str] = []
        self.grants: list[dict[str, Any]] = []
        self.session_loads: list[str] = []
        self.write_error: Exception | None = None

    async def can_read_many(self, uris: list[str], ctx: RequestContext) -> dict[str, bool]:
        return {uri: uri in self.readable for uri in uris}

    async def ensure_write_access(self, uri: str, ctx: RequestContext) -> None:
        if not any(uri == allowed or uri.startswith(allowed + "/") for allowed in self.writable):
            raise PermissionDeniedError("write denied", resource=uri)

    async def stat(self, uri: str, ctx: RequestContext) -> dict[str, Any]:
        if uri not in self.exists:
            raise NotFoundError(uri, "resource")
        return {"uri": uri, "isDir": True}

    async def mkdir(self, uri: str, ctx: RequestContext) -> None:
        self.directories.append(uri)
        self.exists.add(uri)

    async def write(self, **kwargs: Any) -> dict[str, Any]:
        if self.write_error is not None:
            raise self.write_error
        self.writes.append(kwargs)
        self.exists.add(kwargs["uri"])
        return {"uri": kwargs["uri"], "status": "ok"}

    async def grant_acl(self, uri: str, principal: str, level: str, ctx: RequestContext):
        self.grants.append({"uri": uri, "principal": principal, "level": level})
        return {"uri": uri}

    async def read_visible(self, uri: str, ctx: RequestContext) -> str:
        if uri not in self.readable:
            raise PermissionDeniedError("read denied", resource=uri)
        return f"content:{uri}"

    def session(self, ctx: RequestContext, session_id: str):
        fs = self

        class _Session:
            meta = SimpleNamespace(project_id="p1", module_id="mod_api")

            async def load(self) -> None:
                fs.session_loads.append(session_id)
                if session_id not in fs.readable_sessions:
                    raise PermissionDeniedError("session read denied")
                if session_id == "other-project-session":
                    self.meta.project_id = "p2"

        return _Session()


class FakeStore:
    def __init__(self) -> None:
        self.projects: dict[str, dict[str, Any]] = {
            "p1": {
                "project_id": "p1",
                "status": "active",
                "knowledge_root": PROJECT_ROOT,
                "role_groups": {
                    "dev": "p1-dev",
                    "pm": "p1-pm",
                    "eng": "p1-eng",
                    "sales": "p1-sales",
                },
            }
        }
        self.modules: dict[str, dict[str, Any]] = {
            "mod_api": {"module_id": "mod_api", "project_id": "p1", "is_leaf": True},
            "mod_tree": {"module_id": "mod_tree", "project_id": "p1", "is_leaf": False},
        }
        self.knowledge: list[dict[str, Any]] = []
        self.shared_registered = False

    async def get_project(self, account_id: str, project_id: str):
        assert account_id == "acme"
        return self.projects.get(project_id)

    async def get_module(self, account_id: str, project_id: str, module_id: str):
        module = self.modules.get(module_id)
        if module is None or module["project_id"] != project_id:
            return None
        return module

    async def list_projects(self, account_id: str, *, include_archived: bool = False):
        return list(self.projects.values())

    async def upsert_knowledge(self, account_id: str, record: Any):
        data = record.model_dump() if hasattr(record, "model_dump") else dict(record)
        self.knowledge.append({"account_id": account_id, **data})
        return record

    async def list_knowledge(self, account_id: str, **filters: Any):
        return []

    async def get_shared_provision(self, account_id: str):
        return {"registered": self.shared_registered} if self.shared_registered else None

    async def register_shared_provision(self, account_id: str, record: dict[str, Any]):
        self.shared_registered = True
        return record


@pytest.fixture
def fakes():
    return SimpleNamespace(search=FakeSearch(), fs=FakeFs(), store=FakeStore())


@pytest.fixture
def service(fakes):
    return ProjectKnowledgeService(
        store=fakes.store,
        search=fakes.search,
        fs=fakes.fs,
    )


@pytest.mark.asyncio
async def test_sales_tech_filter_does_not_return_tech_results(service, fakes):
    ctx = user_ctx(groups=["p1-sales"])
    fakes.search.results = [_hit(TECH_URI), _hit(PUBLIC_URI)]
    fakes.fs.readable.add(PUBLIC_URI)

    unfiltered = await service.search(ctx, "rollback", project_id="p1", scopes=["project"])
    assert [item["uri"] for item in unfiltered["items"]] == [PUBLIC_URI]

    fakes.search.calls.clear()
    filtered = await service.search(
        ctx, "rollback", project_id="p1", scopes=["project"], areas=["tech"]
    )

    assert filtered["items"] == []
    assert len(fakes.search.calls) == 1
    assert fakes.search.calls[0]["target_uri"] == [f"{PROJECT_ROOT}/tech"]


@pytest.mark.asyncio
async def test_search_uses_find_target_tags_and_post_acl(service, fakes):
    ctx = user_ctx(groups=["p1-dev"])
    fakes.search.results = [_hit(TECH_URI), _hit(SHARED_URI, 0.7)]
    fakes.fs.readable.update({TECH_URI})

    result = await service.search(
        ctx,
        "rollback",
        project_id="p1",
        scopes=["project", "shared"],
        module_id="mod_api",
        areas=["tech"],
        tags=["Type=Decision", "project=p1"],
        limit=5,
        score_threshold=0.35,
        read_content=True,
    )

    project_call, shared_call = fakes.search.calls
    assert project_call["target_uri"] == [f"{PROJECT_ROOT}/tech"]
    assert project_call["filter"]["op"] == "and"
    assert {condition["conds"][0] for condition in project_call["filter"]["conds"]} == {
        "module=mod_api",
        "type=decision",
        "project=p1",
    }
    assert all(
        condition["op"] == "must" and condition["field"] == "search_tags"
        for condition in project_call["filter"]["conds"]
    )
    assert project_call["limit"] == 5
    assert project_call["score_threshold"] == 0.35
    assert "session" not in project_call
    assert shared_call["target_uri"] == [f"{SHARED_ROOT}/tech"]
    assert [item["uri"] for item in result["items"]] == [TECH_URI]
    assert result["items"][0]["content"] == f"content:{TECH_URI}"


@pytest.mark.asyncio
async def test_shared_publish_requires_owner_project_and_module(service):
    with pytest.raises(InvalidArgumentError, match="owner_project_id"):
        await service.publish(
            user_ctx(role=Role.ADMIN),
            scope="shared",
            project_id="p1",
            module_id=None,
            area="team",
            relative_path="lessons/x.md",
            content="x",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw_path", ["../secret.md", "team/../../secret.md", "/etc/passwd", "C:/x.md"]
)
async def test_publish_rejects_path_escape(service, raw_path):
    with pytest.raises(InvalidArgumentError):
        await service.publish(
            user_ctx(role=Role.ADMIN),
            scope="project",
            project_id="p1",
            module_id="mod_api",
            area="team",
            relative_path=raw_path,
            content="x",
        )
    assert fakes_has_no_write(service)


def fakes_has_no_write(service: ProjectKnowledgeService) -> bool:
    return not service.fs.writes


@pytest.mark.asyncio
async def test_project_publish_builds_uri_forced_tags_and_attribution(service, fakes):
    fakes.fs.writable.add(f"{PROJECT_ROOT}/tech")
    fakes.fs.readable_sessions.add("session-1")

    result = await service.publish(
        user_ctx("u-dev", ["p1-dev"]),
        scope="project",
        project_id="p1",
        module_id="mod_api",
        area="tech",
        relative_path="decisions/cache.md",
        title="Cache",
        content="decision",
        tags=["type=decision", "project=forged", "module=forged", "source=forged"],
        source_session_id="session-1",
        distill_task_id="task-1",
    )

    write = fakes.fs.writes[0]
    assert write["uri"] == TECH_URI
    assert write["mode"] == "replace"
    assert write["wait"] is True
    assert write["tag_mode"] == "replace"
    assert write["tags"] == [
        "type=decision",
        "project=p1",
        "module=mod_api",
        "source=session:session-1",
    ]
    assert result["uri"] == TECH_URI
    attribution = fakes.store.knowledge[0]
    assert attribution["scope"] == "project"
    assert attribution["project_id"] == "p1"
    assert attribution["owner_project_id"] == "p1"
    assert attribution["owner_module_id"] == "mod_api"
    assert attribution["source_session_id"] == "session-1"
    assert attribution["distill_task_id"] == "task-1"


@pytest.mark.asyncio
async def test_publish_rejects_unreadable_source_session_before_write(service):
    with pytest.raises(PermissionDeniedError):
        await service.publish(
            user_ctx(role=Role.ADMIN),
            scope="project",
            project_id="p1",
            module_id="mod_api",
            area="team",
            relative_path="x.md",
            content="x",
            source_session_id="private-session",
        )
    assert service.fs.writes == []


@pytest.mark.asyncio
async def test_publish_rejects_source_session_from_another_project(service):
    service.fs.readable_sessions.add("other-project-session")
    with pytest.raises(InvalidArgumentError, match="owning project"):
        await service.publish(
            user_ctx(role=Role.ADMIN),
            scope="project",
            project_id="p1",
            module_id="mod_api",
            area="team",
            relative_path="x.md",
            content="x",
            source_session_id="other-project-session",
        )
    assert service.fs.writes == []


@pytest.mark.asyncio
async def test_publish_rejects_non_leaf_module_and_missing_project(service):
    with pytest.raises(InvalidArgumentError, match="leaf"):
        await service.publish(
            user_ctx(role=Role.ADMIN),
            scope="project",
            project_id="p1",
            module_id="mod_tree",
            area="team",
            relative_path="x.md",
            content="x",
        )

    with pytest.raises(NotFoundError):
        await service.publish(
            user_ctx(role=Role.ADMIN),
            scope="project",
            project_id="missing",
            module_id="mod_api",
            area="team",
            relative_path="x.md",
            content="x",
        )


@pytest.mark.asyncio
async def test_conflict_strategy_and_update_require_existing_target(service, fakes):
    fakes.fs.writable.add(f"{PROJECT_ROOT}/team")
    fakes.fs.exists.add(f"{PROJECT_ROOT}/team/x.md")

    with pytest.raises(ConflictError):
        await service.publish(
            user_ctx(role=Role.ADMIN),
            scope="project",
            project_id="p1",
            module_id="mod_api",
            area="team",
            relative_path="x.md",
            content="x",
            conflict_strategy="fail_if_exists",
        )
    assert fakes.fs.writes == []

    fakes.fs.exists.clear()
    with pytest.raises(ConflictError):
        await service.publish(
            user_ctx(role=Role.ADMIN),
            scope="project",
            project_id="p1",
            module_id="mod_api",
            area="team",
            relative_path="x.md",
            content="x",
            conflict_strategy="update_existing",
        )


@pytest.mark.asyncio
async def test_shared_provision_conflict_and_read_only_grants(service, fakes):
    fakes.fs.exists.add(SHARED_ROOT)

    with pytest.raises(ConflictError):
        await service.provision_shared(user_ctx(role=Role.ADMIN), adopt_existing=False)
    assert fakes.fs.grants == []

    result = await service.provision_shared(user_ctx(role=Role.ADMIN), adopt_existing=True)
    assert result["registered"] is True
    assert fakes.fs.directories == []
    assert fakes.fs.grants == [
        {"uri": SHARED_ROOT, "principal": f"group:p1-{role}", "level": "read"}
        for role in ("dev", "eng", "pm", "sales")
    ]
    assert all(grant["uri"] == SHARED_ROOT for grant in fakes.fs.grants)


@pytest.mark.asyncio
async def test_shared_search_requires_acl_and_never_returns_denied_uri(service, fakes):
    fakes.search.results = [_hit(SHARED_URI)]
    result = await service.search(
        user_ctx("u-outsider", ["p2-sales"]), query="x", scopes=["shared"]
    )
    assert result["items"] == []
    assert fakes.fs.readable == set()


def test_pure_relative_path_and_tag_validation():
    assert normalize_relative_path("decisions\\cache.md") == "decisions/cache.md"
    with pytest.raises(InvalidArgumentError):
        normalize_relative_path("../escape.md")
    assert build_publish_tags(
        ["Type=Decision", "project=bad"],
        project_id="p1",
        module_id="m",
        source_session_id=None,
    ) == ["type=decision", "project=p1", "module=m"]
