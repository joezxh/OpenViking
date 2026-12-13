# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""HTTP contract tests for project Git/manifest routes without Git or network."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BUNDLED_DEPS = _REPO_ROOT / ".python-deps"
if _BUNDLED_DEPS.is_dir():
    sys.path.append(str(_BUNDLED_DEPS))

# Authentication is dependency-overridden in every test. Replace its package
# with the tiny symbol surface needed at import time so unrelated resource and
# metrics subsystems are not loaded by this isolated router test.
from types import ModuleType  # noqa: E402

_installed_auth_stub = "openviking.server.auth" not in sys.modules
if _installed_auth_stub:
    _auth_stub = ModuleType("openviking.server.auth")

    async def _unused_request_context():
        raise AssertionError("get_request_context must be overridden in tests")

    _auth_stub.get_request_context = _unused_request_context
    sys.modules["openviking.server.auth"] = _auth_stub
get_request_context = sys.modules["openviking.server.auth"].get_request_context
from openviking.server.models import ERROR_CODE_TO_HTTP_STATUS, Response  # noqa: E402
from openviking.server.projects.dependencies import (  # noqa: E402
    get_project_actor,
    get_project_service,
)
from openviking.server.projects.git_service import GitPolicy  # noqa: E402
from openviking.server.projects.manifest_service import compute_manifest_hash  # noqa: E402
from openviking.server.projects.models import ProjectRecord  # noqa: E402
from openviking.server.projects.service import Actor, ProjectService  # noqa: E402
from openviking_cli.exceptions import OpenVikingError  # noqa: E402

# Import the target module without executing routers/__init__.py, whose unrelated
# MCP routes require optional platform dependencies in minimal test images.
_ROUTER_PATH = _REPO_ROOT / "openviking/server/routers/project_repositories.py"
_SPEC = importlib.util.spec_from_file_location("project_repositories_under_test", _ROUTER_PATH)
assert _SPEC is not None and _SPEC.loader is not None
repositories = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = repositories
_SPEC.loader.exec_module(repositories)
if _installed_auth_stub:
    del sys.modules["openviking.server.auth"]
router = repositories.router

PROJECT_ID = "p1"
ACCOUNT = "acct-1"
HEAD = "a" * 40
WORKSPACE = "w" * 64


class FakeProjectStore:
    def __init__(self, project: ProjectRecord) -> None:
        self.project = project
        self.snapshots: dict[str, dict[str, Any]] = {}
        self.files: dict[str, list[dict[str, Any]]] = {}
        self.git_states: list[dict[str, Any]] = []
        self.updated: list[ProjectRecord] = []

    async def get_project(self, account_id: str, project_id: str) -> ProjectRecord:
        assert account_id == ACCOUNT
        if project_id != self.project.project_id:
            from openviking_cli.exceptions import NotFoundError

            raise NotFoundError(project_id, resource_type="project")
        return self.project.model_copy(deep=True)

    async def update_project(
        self,
        account_id: str,
        project_id: str,
        project: ProjectRecord,
        *,
        expected_revision: int,
    ) -> ProjectRecord:
        assert account_id == ACCOUNT
        if expected_revision != self.project.revision:
            from openviking_cli.exceptions import ConflictError

            raise ConflictError("revision conflict")
        project.revision = expected_revision + 1
        self.project = project.model_copy(deep=True)
        self.updated.append(project)
        return self.project.model_copy(deep=True)

    async def record_git_sync(self, account_id, project_id, **fields) -> None:
        self.git_states.append({"account_id": account_id, "project_id": project_id, **fields})

    async def find_snapshot(self, account_id, project_id, **filters):
        for snapshot in reversed(list(self.snapshots.values())):
            if all(
                value is None or snapshot.get(key) == value
                for key, value in filters.items()
            ):
                return snapshot
        return None

    async def create_snapshot(self, account_id, project_id, snapshot, files=()):
        stored = {**snapshot, "account_id": account_id, "project_id": project_id}
        self.snapshots[snapshot["snapshot_id"]] = stored
        self.files[snapshot["snapshot_id"]] = [dict(item) for item in files]
        return stored

    async def complete_snapshot(self, account_id, project_id, snapshot_id, snapshot, files):
        stored = {**snapshot, "account_id": account_id, "project_id": project_id}
        self.snapshots[snapshot_id] = stored
        self.files[snapshot_id] = [dict(item) for item in files]
        return stored

    async def get_snapshot(self, account_id, project_id, snapshot_id):
        return self.snapshots.get(snapshot_id)

    async def list_snapshots(
        self, account_id, project_id, *, limit=50, cursor=None, **filters
    ):
        rows = list(self.snapshots.values())
        for key, value in filters.items():
            if value is not None:
                rows = [row for row in rows if row.get(key) == value]
        return rows[:limit]

    async def list_files(
        self, account_id, project_id, snapshot_id, *, path_prefix=None, limit=200, cursor=None
    ):
        rows = self.files.get(snapshot_id, [])
        if path_prefix:
            rows = [row for row in rows if row["path"].startswith(path_prefix)]
        return rows[:limit]


@pytest.fixture
def actor() -> Actor:
    return Actor(account_id=ACCOUNT, user_id="alice", role="admin")


@pytest.fixture
def store() -> FakeProjectStore:
    return FakeProjectStore(
        ProjectRecord(
            project_id=PROJECT_ID,
            account_id=ACCOUNT,
            name="Project One",
            knowledge_root="viking://resources/projects/p1",
            role_groups={
                "dev": "p1-dev",
                "pm": "p1-pm",
                "eng": "p1-eng",
                "sales": "p1-sales",
            },
            git_url="https://git.example.com/org/repo.git",
            git_branch="main",
            git_status="ready",
            git_commit_sha=HEAD,
            revision=1,
        )
    )


@pytest.fixture
def app(monkeypatch, tmp_path, actor, store):
    config = SimpleNamespace(
        project_management=SimpleNamespace(
            enabled=True,
            git=GitPolicy(),
            manifest=SimpleNamespace(
                max_files_per_snapshot=5000,
                local_snapshot_versions=5,
            ),
        )
    )
    application = FastAPI()
    application.state.config = config

    @application.exception_handler(OpenVikingError)
    async def _handle_openviking(_request, exc: OpenVikingError):
        status = ERROR_CODE_TO_HTTP_STATUS.get(exc.code, 500)
        explicit = getattr(exc, "status_code", None)
        if explicit is not None and exc.code not in ERROR_CODE_TO_HTTP_STATUS:
            status = explicit
        return JSONResponse(
            status_code=status,
            content=Response(
                status="error",
                error={
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                },
            ).model_dump(),
        )

    projects = ProjectService(store=store, accounts=None)
    application.dependency_overrides[get_project_service] = lambda: projects
    application.dependency_overrides[get_project_actor] = lambda: actor
    application.dependency_overrides[get_request_context] = lambda: SimpleNamespace(
        account_id=ACCOUNT,
        user=SimpleNamespace(user_id=actor.user_id),
        role=actor.role,
        group_ids=actor.group_ids,
    )
    monkeypatch.setattr(repositories, "_storage_workspace", lambda: str(tmp_path))
    monkeypatch.setattr(
        repositories,
        "_submit_tracked_git_task",
        lambda **kwargs: _fake_task_id(kwargs),
    )
    application.include_router(router)
    return application


async def _fake_task_id(kwargs):
    return "task-123"


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def _manifest_files():
    return [
        {
            "path": "src/app.py",
            "type": "file",
            "size": 12,
            "blob_sha": None,
            "content_sha256": None,
            "status": "modified",
            "language": "python",
        }
    ]


def _local_payload(files: list[dict[str, Any]] | None = None, **overrides):
    files = files if files is not None else _manifest_files()
    payload = {
        "workspace_id": WORKSPACE,
        "git_root_relative": ".",
        "branch": "main",
        "head_sha": HEAD,
        "dirty": False,
        "manifest_hash": compute_manifest_hash(files),
        "include_untracked": False,
        "files": files,
    }
    payload.update(overrides)
    return payload


def test_feature_disabled_returns_unavailable(tmp_path, monkeypatch, store, actor):
    config = SimpleNamespace(
        project_management=SimpleNamespace(enabled=False, git=GitPolicy(), manifest=None)
    )
    application = FastAPI()
    application.state.config = config

    @application.exception_handler(OpenVikingError)
    async def _handler(_request, exc):
        return JSONResponse(
            status_code=ERROR_CODE_TO_HTTP_STATUS.get(exc.code, 500),
            content={"status": "error", "error": {"code": exc.code, "message": exc.message}},
        )

    application.dependency_overrides[get_project_service] = lambda: ProjectService(store, None)
    application.dependency_overrides[get_project_actor] = lambda: actor
    application.include_router(router)
    with TestClient(application) as client:
        response = client.get(f"/api/v1/projects/{PROJECT_ID}/git/config")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "UNAVAILABLE"


def test_git_config_and_status_permissions(client, app, actor):
    response = client.get(f"/api/v1/projects/{PROJECT_ID}/git/config")
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["git_url"] == "https://git.example.com/org/repo.git"
    assert result["credential_configured"] is False
    assert "git_credentials" not in result

    actor.role = "user"
    actor.group_ids = ("p1-sales",)
    assert client.get(f"/api/v1/projects/{PROJECT_ID}/git/status").status_code == 404
    assert client.get(f"/api/v1/projects/{PROJECT_ID}/manifests/git").status_code == 404

    actor.group_ids = ("p1-dev",)
    status = client.get(f"/api/v1/projects/{PROJECT_ID}/git/status")
    assert status.status_code == 200
    assert status.json()["result"]["commit_sha"] == HEAD


def test_non_member_is_hidden_from_git_status(client, actor):
    actor.role = "user"
    actor.group_ids = ()
    response = client.get(f"/api/v1/projects/{PROJECT_ID}/git/status")
    assert response.status_code == 404


def test_admin_patch_git_config_validates_and_uses_revision(client, store):
    response = client.patch(
        f"/api/v1/projects/{PROJECT_ID}/git/config",
        json={
            "git_url": "https://git.example.com/org/new.git",
            "git_branch": "release/1.x",
            "revision": 1,
        },
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["git_url"].endswith("/new.git")
    assert result["git_branch"] == "release/1.x"
    assert result["revision"] == 2
    assert store.project.revision == 2

    conflict = client.patch(
        f"/api/v1/projects/{PROJECT_ID}/git/config",
        json={"git_branch": "main", "revision": 1},
    )
    assert conflict.status_code == 409

    unsafe = client.patch(
        f"/api/v1/projects/{PROJECT_ID}/git/config",
        json={"git_url": "file:///etc/passwd", "revision": 2},
    )
    assert unsafe.status_code == 400
    assert unsafe.json()["error"]["code"] == "INVALID_GIT_URL"


def test_non_admin_cannot_trigger_sync(client, actor):
    actor.role = "user"
    actor.group_ids = ("p1-dev",)
    response = client.post(f"/api/v1/projects/{PROJECT_ID}/git/sync", json={})
    assert response.status_code == 404


def test_admin_sync_endpoints_return_task_and_record_status(client, store, tmp_path):
    mirror = tmp_path / "project-git-mirrors" / ACCOUNT / f"{PROJECT_ID}.git"
    mirror.mkdir(parents=True)
    response = client.post(
        f"/api/v1/projects/{PROJECT_ID}/git/sync",
        json={"branch": "main"},
    )
    assert response.status_code == 202
    assert response.json()["result"]["task_id"] == "task-123"
    assert store.git_states[-1]["status"] == "pulling"
    assert store.git_states[-1]["branch"] == "main"

    fetch = client.post(f"/api/v1/projects/{PROJECT_ID}/git/fetch", json={})
    assert fetch.status_code == 202
    assert fetch.json()["result"]["action"] == "pull"


def test_local_manifest_hash_error_maps_to_400_and_preserves_code(client):
    response = client.post(
        f"/api/v1/projects/{PROJECT_ID}/manifests/local",
        json=_local_payload(manifest_hash="0" * 64),
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "MANIFEST_HASH_MISMATCH"
    assert error["details"]["expected"] == "0" * 64
    assert "actual" in error["details"]


def test_local_manifest_submission_forces_owner_and_persists_file_rows(client, store):
    response = client.post(
        f"/api/v1/projects/{PROJECT_ID}/manifests/local",
        json=_local_payload(),
    )
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["owner_user_id"] == "alice"
    assert result["account_id"] == ACCOUNT
    assert result["file_count"] == 1
    snapshot_id = result["snapshot_id"]
    assert store.files[snapshot_id][0]["snapshot_id"] == snapshot_id
    assert store.files[snapshot_id][0]["project_id"] == PROJECT_ID


def test_upload_create_part_complete_routes(client, store):
    files = _manifest_files()
    created = client.post(
        f"/api/v1/projects/{PROJECT_ID}/manifests/local/uploads",
        json={key: value for key, value in _local_payload(files).items() if key != "files"},
    )
    assert created.status_code == 200, created.text
    upload_id = created.json()["result"]["upload_id"]

    part = client.put(
        f"/api/v1/projects/{PROJECT_ID}/manifests/local/uploads/{upload_id}/parts/1",
        content=b"[" + b",".join(__import__("json").dumps(item).encode() for item in files) + b"]",
        headers={"content-type": "application/octet-stream"},
    )
    assert part.status_code == 200, part.text
    completed = client.post(
        f"/api/v1/projects/{PROJECT_ID}/manifests/local/uploads/{upload_id}/complete"
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["result"]["status"] == "ready"
    assert completed.json()["result"]["file_count"] == 1


def test_git_manifest_read_and_path_filter(client, store):
    snapshot_id = "mfs_git_1"
    store.snapshots[snapshot_id] = {
        "snapshot_id": snapshot_id,
        "project_id": PROJECT_ID,
        "source": "git",
        "status": "ready",
        "commit_sha": HEAD,
        "file_count": 1,
    }
    store.files[snapshot_id] = [
        {"path": "src/app.py", "type": "file", "size": 12, "status": "unchanged"}
    ]
    response = client.get(
        f"/api/v1/projects/{PROJECT_ID}/manifests/git",
        params={"path_prefix": "src/"},
    )
    assert response.status_code == 200
    body = response.json()["result"]
    assert body["snapshot"]["snapshot_id"] == snapshot_id
    assert body["items"][0]["path"] == "src/app.py"


def test_local_snapshot_list_defaults_to_current_user(client, store):
    for owner in ("alice", "bob"):
        snapshot_id = f"mfs_{owner}"
        store.snapshots[snapshot_id] = {
            "snapshot_id": snapshot_id,
            "project_id": PROJECT_ID,
            "source": "local",
            "status": "ready",
            "owner_user_id": owner,
            "workspace_id": WORKSPACE,
        }
    response = client.get(f"/api/v1/projects/{PROJECT_ID}/manifests/local")
    assert response.status_code == 200
    assert [item["owner_user_id"] for item in response.json()["result"]["items"]] == ["alice"]

    latest = client.get(f"/api/v1/projects/{PROJECT_ID}/manifests/local/latest")
    assert latest.json()["result"]["snapshot"]["owner_user_id"] == "alice"


def test_file_store_manifest_files_adapter_paginates(client, store):
    snapshot_id = "mfs_git_files"
    store.snapshots[snapshot_id] = {
        "snapshot_id": snapshot_id,
        "project_id": PROJECT_ID,
        "source": "git",
        "status": "ready",
    }
    store.files[snapshot_id] = [
        {"path": f"src/{index:02d}.py", "type": "file", "size": 1} for index in range(4)
    ]

    async def list_manifest_files(account_id, project_id, manifest_snapshot_id):
        return store.files[manifest_snapshot_id]

    store.list_manifest_files = list_manifest_files
    store.list_files = None
    response = client.get(
        f"/api/v1/projects/{PROJECT_ID}/manifests/{snapshot_id}/files",
        params={"limit": 2},
    )
    assert response.status_code == 200
    body = response.json()["result"]
    assert [row["path"] for row in body["items"]] == ["src/00.py", "src/01.py"]
    assert body["next_cursor"] == "2"

    second = client.get(
        f"/api/v1/projects/{PROJECT_ID}/manifests/{snapshot_id}/files",
        params={"limit": 2, "cursor": body["next_cursor"]},
    )
    assert [row["path"] for row in second.json()["result"]["items"]] == [
        "src/02.py",
        "src/03.py",
    ]


def test_request_model_rejects_unknown_fields_and_missing_hash(client):
    response = client.post(
        f"/api/v1/projects/{PROJECT_ID}/manifests/local",
        json={**_local_payload(), "unexpected": True},
    )
    assert response.status_code == 422

    forged_owner = client.post(
        f"/api/v1/projects/{PROJECT_ID}/manifests/local",
        json=_local_payload(owner_user_id="forged-owner"),
    )
    assert forged_owner.status_code == 422
