# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from openviking.server.models import ERROR_CODE_TO_HTTP_STATUS, ErrorInfo, Response
from openviking.server.projects.dependencies import (
    get_project_actor,
    get_project_service,
)
from openviking.server.projects.file_store import FileProjectStore
from openviking.server.projects.service import Actor, ProjectService
from openviking.server.routers.projects import router
from openviking_cli.exceptions import OpenVikingError


class Accounts:
    def __init__(self) -> None:
        self.groups: dict[str, set[str]] = {}

    async def get_groups(self, account_id):
        return [SimpleNamespace(group_id=name) for name in self.groups]

    async def create_group(self, account_id, group_id):
        self.groups.setdefault(group_id, set())
        return SimpleNamespace(group_id=group_id)

    async def get_group_members(self, account_id, group_id):
        return sorted(self.groups.get(group_id, set()))

    async def get_user_group_ids(self, account_id, user_id):
        return tuple(name for name, members in self.groups.items() if user_id in members)

    async def add_group_members(self, account_id, group_id, user_ids):
        self.groups.setdefault(group_id, set()).update(user_ids)
        return True

    async def remove_group_members(self, account_id, group_id, user_ids):
        self.groups.get(group_id, set()).difference_update(user_ids)
        return True

    async def get_user(self, account_id, user_id):
        return SimpleNamespace(user_id=user_id)


@pytest.fixture
def current_actor():
    return Actor(account_id="acme", user_id="admin", role="root")


@pytest.fixture
def client(tmp_path, current_actor):
    service = ProjectService(FileProjectStore(tmp_path / "state"), Accounts())
    app = FastAPI()
    app.include_router(router)

    @app.exception_handler(OpenVikingError)
    async def errors(request: Request, exc: OpenVikingError):
        return JSONResponse(
            status_code=ERROR_CODE_TO_HTTP_STATUS.get(exc.code, 500),
            content=Response(
                status="error",
                error=ErrorInfo(code=exc.code, message=exc.message, details=exc.details),
            ).model_dump(),
        )

    from fastapi.exceptions import RequestValidationError

    @app.exception_handler(RequestValidationError)
    async def validation_errors(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "status": "error",
                "error": {"code": "INVALID_ARGUMENT", "details": exc.errors()},
            },
        )

    app.dependency_overrides[get_project_service] = lambda: service
    app.dependency_overrides[get_project_actor] = lambda: current_actor
    with TestClient(app) as test_client:
        test_client.service = service
        yield test_client


def create_project(client):
    response = client.post(
        "/api/v1/projects",
        json={"id": "p1", "name": "Project One", "description": "demo"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    return body["result"]


def test_create_get_list_and_legacy_envelope(client, current_actor):
    project = create_project(client)
    assert project["id"] == "p1"
    assert project["permissions"]["can_manage"] is True
    assert project["git"]["credential_configured"] is False
    assert "git_credential_ref" not in project
    general_id = project["default_module_id"]
    assert general_id

    detail = client.get("/api/v1/projects/p1")
    assert detail.status_code == 200
    assert detail.json()["result"]["roles"] == []

    current_actor.role = "user"
    current_actor.user_id = "outsider"
    current_actor.group_ids = ()
    assert client.get("/api/v1/projects").json()["result"]["items"] == []
    denied = client.get("/api/v1/projects/p1")
    assert denied.status_code == 404
    assert denied.json()["error"]["code"] == "NOT_FOUND"


def test_sales_context_is_minimal_and_admin_manages_members(client, current_actor):
    project = create_project(client)
    module = client.post(
        "/api/v1/projects/p1/modules",
        json={"name": "API", "path": "services/api"},
    ).json()["result"]

    current_actor.role = "user"
    current_actor.user_id = "sales1"
    current_actor.group_ids = ("p1-sales",)
    context = client.get("/api/v1/projects/p1/context")
    assert context.status_code == 200
    assert [item["module_id"] for item in context.json()["result"]["modules"]] == [
        project["default_module_id"]
    ]

    assert (
        client.patch(
            f"/api/v1/projects/p1/modules/{module['module_id']}",
            json={"name": "Hacked", "revision": module["revision"]},
        ).status_code
        == 404
    )

    current_actor.role = "root"
    current_actor.user_id = "admin"
    current_actor.group_ids = ()
    member = client.put("/api/v1/projects/p1/members/dev1", json={"roles": ["dev", "pm"]})
    assert member.status_code == 200
    assert member.json()["result"]["roles"] == ["dev", "pm"]
    members = client.get("/api/v1/projects/p1/members").json()["result"]["items"]
    assert {"user_id": "dev1", "roles": ["dev", "pm"]} in members


def test_module_lifecycle_and_default_protection(client):
    project = create_project(client)
    general_id = project["default_module_id"]
    response = client.delete(f"/api/v1/projects/p1/modules/{general_id}?revision=1")
    assert response.status_code == 409

    module = client.post(
        "/api/v1/projects/p1/modules",
        json={"name": "API", "path": "services/api"},
    ).json()["result"]
    moved = client.post(
        f"/api/v1/projects/p1/modules/{module['module_id']}/move",
        json={"path": "services/public-api", "revision": module["revision"]},
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["result"]["path"] == "services/public-api"
    revision = moved.json()["result"]["revision"]

    resolved = client.post(
        "/api/v1/projects/p1/modules/resolve",
        json={"path": "services/public-api/handler.py"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["result"]["module_id"] == module["module_id"]

    deleted = client.delete(
        f"/api/v1/projects/p1/modules/{module['module_id']}?revision={revision}"
    )
    assert deleted.status_code == 200


def test_project_sessions_are_owner_scoped_and_never_expose_other_peer(client, current_actor):
    from openviking.server.projects.models import SessionBindingRecord

    project = create_project(client)
    general_id = project["default_module_id"]

    async def seed():
        for user, session in (("u1", "s1"), ("u2", "s2")):
            await client.service.store.upsert_session_binding(
                "acme",
                SessionBindingRecord(
                    session_id=session,
                    project_id="p1",
                    module_id=general_id,
                    account_id="acme",
                    owner_user_id=user,
                    peer_id=f"peer-{user}",
                ),
            )

    client.portal.call(seed)
    current_actor.role = "root"
    current_actor.user_id = "admin"
    body = client.get("/api/v1/projects/p1/sessions").json()["result"]
    assert body["view"] == "admin_attribution"
    assert {row["owner_user_id"] for row in body["items"]} == {"u1", "u2"}
    assert all(row["can_read_messages"] is False for row in body["items"])
    assert all(row["peer_id"] is None for row in body["items"])

    current_actor.role = "user"
    current_actor.user_id = "u1"
    current_actor.group_ids = ("p1-dev",)
    own = client.get("/api/v1/projects/p1/sessions").json()["result"]
    assert [row["session_id"] for row in own["items"]] == ["s1"]
    assert own["items"][0]["can_read_messages"] is True

    current_actor.group_ids = ("p1-sales",)
    assert client.get(f"/api/v1/projects/p1/sessions?module_id={general_id}").status_code == 404


def test_module_lifecycle_protects_content_cycles_and_default(client):
    from openviking.server.projects.models import SessionBindingRecord

    project = create_project(client)
    general_id = project["default_module_id"]
    api = client.post(
        "/api/v1/projects/p1/modules",
        json={"name": "API", "path": "services/api"},
    ).json()["result"]
    child = client.post(
        "/api/v1/projects/p1/modules",
        json={"name": "Worker", "path": "services/worker"},
    ).json()["result"]

    moved = client.post(
        f"/api/v1/projects/p1/modules/{child['module_id']}/move",
        json={"parent_id": api["module_id"], "revision": child["revision"]},
    )
    assert moved.status_code == 200, moved.text

    cycle = client.post(
        f"/api/v1/projects/p1/modules/{api['module_id']}/move",
        json={"parent_id": child["module_id"], "revision": api["revision"]},
    )
    assert cycle.status_code == 400

    duplicate_path = client.post(
        f"/api/v1/projects/p1/modules/{child['module_id']}/move",
        json={"path": api["path"], "revision": moved.json()["result"]["revision"]},
    )
    assert duplicate_path.status_code == 409

    content_module = client.post(
        "/api/v1/projects/p1/modules",
        json={"name": "Owned", "path": "services/owned"},
    ).json()["result"]

    async def seed_binding():
        await client.service.store.upsert_session_binding(
            "acme",
            SessionBindingRecord(
                session_id="bound-session",
                project_id="p1",
                module_id=content_module["module_id"],
                account_id="acme",
                owner_user_id="admin",
            ),
        )

    client.portal.call(seed_binding)
    cannot_parent = client.post(
        f"/api/v1/projects/p1/modules/{child['module_id']}/move",
        json={
            "parent_id": content_module["module_id"],
            "revision": moved.json()["result"]["revision"],
        },
    )
    assert cannot_parent.status_code == 409
    assert cannot_parent.json()["error"]["message"] == "TARGET_PARENT_HAS_DIRECT_CONTENT"

    cannot_leaf = client.patch(
        f"/api/v1/projects/p1/modules/{content_module['module_id']}",
        json={"is_leaf": False, "revision": content_module["revision"]},
    )
    assert cannot_leaf.status_code == 409
    cannot_delete = client.delete(
        f"/api/v1/projects/p1/modules/{content_module['module_id']}?revision={content_module['revision']}"
    )
    assert cannot_delete.status_code == 409
    current_modules = client.get("/api/v1/projects/p1/modules/tree").json()["result"]["items"]
    api_revision = next(
        item["revision"] for item in current_modules if item["module_id"] == api["module_id"]
    )
    cannot_delete_parent = client.delete(
        f"/api/v1/projects/p1/modules/{api['module_id']}?revision={api_revision}"
    )
    assert cannot_delete_parent.status_code == 409
    assert cannot_delete_parent.json()["error"]["message"] == "MODULE_HAS_CHILDREN"

    default_delete = client.delete(
        f"/api/v1/projects/p1/modules/{general_id}?revision=1"
    )
    assert default_delete.status_code == 409


def test_validation_does_not_create_partial_project(client):
    response = client.post("/api/v1/projects", json={"id": "../escape", "name": "Bad"})
    assert response.status_code == 422
    assert response.json()["status"] == "error"
    assert client.get("/api/v1/projects").json()["result"]["items"] == []


def test_disabled_project_dependency_returns_503(tmp_path):
    app = FastAPI()
    app.state.config = SimpleNamespace(project_management=SimpleNamespace(enabled=False))
    app.include_router(router)

    @app.exception_handler(OpenVikingError)
    async def errors(request: Request, exc: OpenVikingError):
        return JSONResponse(
            status_code=ERROR_CODE_TO_HTTP_STATUS[exc.code],
            content={"status": "error", "error": {"code": exc.code}},
        )

    # Only identity is replaced; the real enabled-check dependency stays active.
    from openviking.server.auth import get_request_context

    app.dependency_overrides[get_request_context] = lambda: SimpleNamespace(
        account_id="acme",
        user=SimpleNamespace(user_id="u1"),
        role="user",
        group_ids=(),
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/projects")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "UNAVAILABLE"
