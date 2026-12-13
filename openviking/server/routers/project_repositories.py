# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Project Git configuration and metadata-only manifest HTTP APIs.

The router contains HTTP validation, authorization and response shaping only.
Git/request limits, path/hash validation, upload state transitions and
persistence transactions belong to the domain services and ``projects.store``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Literal, Mapping, Protocol, Sequence

from fastapi import APIRouter, Body, Depends, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from openviking.server.auth import get_request_context
from openviking.server.dependencies import get_server_config, get_service
from openviking.server.identity import RequestContext
from openviking.server.models import Response
from openviking.server.projects.dependencies import (
    get_project_actor,
    get_project_service,
)
from openviking.server.projects.git_service import (
    GitPolicy,
    ProjectGitService,
    validate_remote_url_syntax,
)
from openviking.server.projects.manifest_service import (
    ManifestBatchTooLargeError,
    ManifestService,
)
from openviking.server.projects.models import (
    ProjectGitCredentialWrite,
    ProjectRecord,
)
from openviking.server.projects.service import Actor, ProjectService
from openviking_cli.exceptions import (
    FailedPreconditionError,
    InvalidArgumentError,
    NotFoundError,
)

logger = logging.getLogger(__name__)


def _require_management(request: Request) -> None:
    from openviking.server.projects.dependencies import project_management_enabled
    from openviking_cli.exceptions import UnavailableError

    if not project_management_enabled(request):
        raise UnavailableError("project_management", "disabled")


router = APIRouter(
    prefix="/api/v1",
    tags=["project-repositories"],
    dependencies=[Depends(_require_management)],
)

_TECHNICAL_ROLES = frozenset({"dev", "pm", "eng"})
_BACKGROUND_TASKS: set[asyncio.Task[Any]] = set()


class GitConfigUpdateRequest(BaseModel):
    """PATCH semantics: omitted fields are retained; null clears URL/branch."""

    model_config = ConfigDict(extra="forbid")

    git_url: str | None = Field(default=None, max_length=4096)
    git_branch: str | None = Field(default=None, min_length=1, max_length=200)
    git_credentials: ProjectGitCredentialWrite | None = None
    revision: int = Field(ge=1)


class GitSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch: str | None = Field(default=None, min_length=1, max_length=200)


class LocalManifestSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str = Field(min_length=1, max_length=128)
    git_root_relative: str = "."
    branch: str | None = Field(default=None, max_length=200)
    head_sha: str = Field(min_length=1, max_length=64)
    dirty: bool | None = None
    manifest_hash: str = Field(min_length=1, max_length=128)
    include_untracked: bool = False
    files: list[Any]


class ManifestUploadCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str = Field(min_length=1, max_length=128)
    git_root_relative: str = "."
    branch: str | None = Field(default=None, max_length=200)
    head_sha: str = Field(min_length=1, max_length=64)
    dirty: bool | None = None
    manifest_hash: str = Field(min_length=1, max_length=128)
    include_untracked: bool = False


class ManifestReadStore(Protocol):
    """Read methods used by snapshot/file query endpoints."""

    async def get_snapshot(
        self, account_id: str, project_id: str, snapshot_id: str
    ) -> Mapping[str, Any] | Any | None: ...

    async def list_snapshots(
        self,
        account_id: str,
        project_id: str,
        *,
        source: str,
        owner_user_id: str | None = None,
        workspace_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> Sequence[Any]: ...

    async def list_files(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
        *,
        path_prefix: str | None = None,
        limit: int = 200,
        cursor: str | None = None,
    ) -> Sequence[Any]: ...


def _as_dict(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if hasattr(value, "to_dict"):
        return dict(value.to_dict())
    raise InvalidArgumentError("Project store returned an unsupported record")


def _server_config(request: Request) -> Any:
    return getattr(request.app.state, "config", None) or get_server_config()


def _project_management(request: Request) -> Any:
    config = _server_config(request)
    management = getattr(config, "project_management", None)
    if management is None:
        raise FailedPreconditionError("Project management is not configured")
    return management


def _storage_workspace() -> str | None:
    try:
        service = get_service()
    except RuntimeError:
        return None
    config = getattr(service, "_config", None)
    storage = getattr(config, "storage", None)
    workspace = getattr(storage, "workspace", None)
    return str(workspace) if workspace else None


def _repository_roots(request: Request) -> tuple[str, str]:
    management = _project_management(request)
    git_config = getattr(management, "git", None)
    configured_git_root = getattr(git_config, "workspace_root", "") if git_config else ""
    workspace = _storage_workspace()
    if configured_git_root:
        git_root = str(configured_git_root)
    elif workspace:
        git_root = workspace.rstrip("/\\") + "/project-git-mirrors"
    else:
        git_root = ""
    if not workspace and not configured_git_root:
        raise FailedPreconditionError(
            "No safe workspace is available for project Git/manifest storage"
        )
    manifest_base = workspace or configured_git_root
    manifest_root = manifest_base.rstrip("/\\") + "/project-manifest-tmp"
    return git_root, manifest_root


def _git_policy(request: Request) -> GitPolicy:
    management = _project_management(request)
    return GitPolicy.from_config(getattr(management, "git", None))


def _build_manifest_service(request: Request, projects: ProjectService) -> ManifestService:
    _git_root, manifest_root = _repository_roots(request)
    management = _project_management(request)
    manifest_config = getattr(management, "manifest", None)
    return ManifestService(
        projects.store,
        temp_root=manifest_root,
        max_files_per_snapshot=getattr(manifest_config, "max_files_per_snapshot", 5000),
        local_snapshot_versions=getattr(manifest_config, "local_snapshot_versions", 5),
    )


def _build_git_service(
    request: Request,
    projects: ProjectService,
    manifest_service: ManifestService,
) -> ProjectGitService:
    git_root, _manifest_root = _repository_roots(request)
    management = _project_management(request)
    return ProjectGitService(
        store=projects.store,
        workspace_root=git_root,
        config=getattr(management, "git", None),
        manifest_service=manifest_service,
    )


async def _technical_access(
    projects: ProjectService,
    actor: Actor,
    project_id: str,
) -> Any:
    access = await projects.access(actor, project_id)
    permissions = await projects.effective_permissions(actor, access.project)
    if not permissions.get("can_read_technical"):
        # Match access(): do not reveal the project to non-technical roles.
        raise NotFoundError(project_id, resource_type="project")
    return access


async def _member_access(
    projects: ProjectService,
    actor: Actor,
    project_id: str,
) -> Any:
    return await projects.access(actor, project_id)


def _require_active(project: ProjectRecord) -> None:
    if project.status != "active":
        raise FailedPreconditionError(
            "Archived projects do not accept new Git/manifest operations",
            details={"project_id": project.project_id, "status": project.status},
        )


async def _require_git_admin(
    projects: ProjectService,
    actor: Actor,
    project_id: str,
) -> Any:
    access = await projects.access(actor, project_id)
    await projects.require_admin(actor, project_id)
    _require_active(access.project)
    return access


def _git_config_result(project: ProjectRecord) -> dict[str, Any]:
    return {
        "project_id": project.project_id,
        "git_url": project.git_url,
        "git_branch": project.git_branch,
        "revision": project.revision,
        "credential_configured": bool(project.git_credential_ref),
        # The reference is safe to expose; ciphertext/plaintext never is.
        "credential_ref": project.git_credential_ref,
    }


def _git_status_result(project: ProjectRecord) -> dict[str, Any]:
    return {
        "project_id": project.project_id,
        "status": project.git_status,
        "branch": project.git_branch,
        "commit_sha": project.git_commit_sha,
        "head_sha": project.git_commit_sha,
        "last_synced_at": project.git_last_synced_at,
        "last_error": project.git_last_error_sanitized,
        "credential_configured": bool(project.git_credential_ref),
        "revision": project.revision,
    }


def _snapshot_result(value: Any) -> dict[str, Any]:
    snapshot = _as_dict(value)
    snapshot.pop("dedupe_hash", None)
    return snapshot


def _file_result(value: Any) -> dict[str, Any]:
    row = _as_dict(value)
    # Shared records use type/status; keep those names stable in HTTP output.
    row.pop("path_hash", None)
    return row


async def _list_store_rows(
    store: Any,
    method_name: str,
    *args: Any,
    **kwargs: Any,
) -> Any:
    method = getattr(store, method_name, None)
    if method is None:
        raise FailedPreconditionError(
            f"Project store does not implement {method_name}()",
            details={"store_method": method_name},
        )
    return await method(*args, **kwargs)


async def _get_snapshot(store: Any, account_id: str, project_id: str, snapshot_id: str) -> Any:
    getter = getattr(store, "get_snapshot", None)
    if getter is None:
        getter = getattr(store, "get_manifest_snapshot", None)
    if getter is None:
        raise FailedPreconditionError(
            "Project store does not implement get_snapshot()",
            details={"store_method": "get_snapshot"},
        )
    return await getter(account_id, project_id, snapshot_id)


async def _latest_snapshot(
    store: Any,
    account_id: str,
    project_id: str,
    source: Literal["git", "local"],
    *,
    owner_user_id: str | None = None,
    workspace_id: str | None = None,
) -> Any:
    getter = getattr(store, "get_latest_snapshot", None)
    if getter is not None:
        return await getter(
            account_id,
            project_id,
            source=source,
            owner_user_id=owner_user_id,
            workspace_id=workspace_id,
            status="ready",
        )
    finder = getattr(store, "find_snapshot", None)
    if finder is not None:
        return await finder(
            account_id,
            project_id,
            source=source,
            owner_user_id=owner_user_id,
            workspace_id=workspace_id,
            status="ready",
        )
    rows = await _list_store_rows(
        store,
        "list_snapshots",
        account_id,
        project_id,
        source=source,
        owner_user_id=owner_user_id,
        workspace_id=workspace_id,
        status="ready",
        limit=1,
    )
    if hasattr(rows, "items"):
        rows = rows.items
    return rows[0] if rows else None


def _ensure_snapshot_access(
    snapshot: Mapping[str, Any],
    *,
    source: Literal["git", "local"],
    actor: Actor,
) -> None:
    if snapshot.get("source") != source:
        raise NotFoundError(str(snapshot.get("snapshot_id")), resource_type="manifest snapshot")
    if source == "local" and not actor.is_admin:
        if snapshot.get("owner_user_id") != actor.user_id:
            raise NotFoundError(str(snapshot.get("snapshot_id")), resource_type="manifest snapshot")


async def _read_latest_files(
    store: Any,
    account_id: str,
    project_id: str,
    snapshot: Any,
    *,
    path_prefix: str | None,
    limit: int,
    cursor: str | None,
) -> dict[str, Any]:
    if snapshot is None:
        return {"snapshot": None, "items": [], "next_cursor": None}
    snapshot_data = _snapshot_result(snapshot)
    snapshot_id = str(snapshot_data["snapshot_id"])
    lister = getattr(store, "list_files", None)
    if lister is not None:
        rows = await lister(
            account_id,
            project_id,
            snapshot_id,
            path_prefix=path_prefix,
            limit=limit,
            cursor=cursor,
        )
        if hasattr(rows, "items"):
            next_cursor = getattr(rows, "next_cursor", None)
            files = [_file_result(row) for row in rows.items]
        else:
            files = [_file_result(row) for row in rows]
            next_cursor = None if len(files) < limit else cursor
        return {"snapshot": snapshot_data, "items": files, "next_cursor": next_cursor}

    # FileStore keeps rows inside the snapshot document and exposes the full
    # list. Apply deterministic prefix/cursor pagination in this thin adapter.
    rows = await _list_store_rows(store, "list_manifest_files", account_id, project_id, snapshot_id)
    normalized = [_file_result(row) for row in rows]
    normalized.sort(key=lambda row: str(row.get("path", "")))
    if path_prefix:
        normalized = [row for row in normalized if str(row.get("path", "")).startswith(path_prefix)]
    offset = 0
    if cursor:
        try:
            offset = int(cursor)
        except (TypeError, ValueError) as exc:
            raise InvalidArgumentError("cursor must be a numeric row offset") from exc
        if offset < 0:
            raise InvalidArgumentError("cursor must be non-negative")
    page = normalized[offset : offset + limit]
    next_offset = offset + len(page)
    return {
        "snapshot": snapshot_data,
        "items": page,
        "next_cursor": str(next_offset) if next_offset < len(normalized) else None,
    }


async def _read_limited_body(request: Request, max_bytes: int) -> bytes:
    chunks = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(chunks) + len(chunk) > max_bytes:
            raise ManifestBatchTooLargeError(
                "Manifest request body is too large",
                details={"max_bytes": max_bytes},
            )
        chunks.extend(chunk)
    return bytes(chunks)


async def _checked_json_body(
    request: Request,
    model: type[BaseModel],
    *,
    max_bytes: int,
) -> tuple[dict[str, Any], int]:
    raw = await _read_limited_body(request, max_bytes)
    try:
        parsed = json.loads(raw) if raw else {}
        if not isinstance(parsed, Mapping):
            raise ValueError("body must be a JSON object")
        validated = model.model_validate(parsed)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    except (json.JSONDecodeError, UnicodeError, ValueError) as exc:
        raise InvalidArgumentError("Invalid JSON request body") from exc
    return validated.model_dump(mode="python"), len(raw)


@router.get("/projects/{project_id}/git/config")
async def get_git_config(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
    ctx: RequestContext = Depends(get_request_context),
) -> Response:
    del ctx
    access = await _technical_access(projects, actor, project_id)
    return Response(status="ok", result=_git_config_result(access.project))


@router.patch("/projects/{project_id}/git/config")
async def patch_git_config(
    request: Request,
    project_id: str,
    body: GitConfigUpdateRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    access = await _require_git_admin(projects, actor, project_id)
    project = access.project
    changes = body.model_dump(exclude_unset=True, exclude={"revision", "git_credentials"})
    if "git_url" in changes:
        url = changes["git_url"]
        if not url:
            raise InvalidArgumentError("git_url cannot be null or empty")
        validate_remote_url_syntax(url, _git_policy(request))
        project.git_url = url
    if "git_branch" in changes:
        from openviking.server.projects.git_service import validate_branch_name

        if changes["git_branch"] is None:
            raise InvalidArgumentError("git_branch cannot be null")
        project.git_branch = validate_branch_name(changes["git_branch"])

    previous_credential_ref = project.git_credential_ref
    new_credential = body.git_credentials
    if new_credential is not None:
        # Assign an unreferenced candidate first. The project revision CAS
        # below wins before any credential becomes visible to Git jobs.
        project.git_credential_ref = f"gcred_{secrets.token_hex(16)}"

    project.updated_at = datetime.now(timezone.utc)
    updated = await projects.store.update_project(
        actor.account_id,
        project_id,
        project,
        expected_revision=body.revision,
    )
    if new_credential is not None:
        try:
            await _persist_git_credentials(request, projects, updated, new_credential)
        except Exception:
            logger.error(
                "Git credential encryption/save failed after project update project_id=%s",
                project_id,
                exc_info=True,
            )
            raise
        if previous_credential_ref and previous_credential_ref != updated.git_credential_ref:
            deleter = getattr(projects.store, "delete_git_credentials", None)
            if deleter is not None:
                try:
                    await deleter(
                        actor.account_id,
                        project_id,
                        credential_ref=previous_credential_ref,
                    )
                except Exception:
                    logger.warning("Failed to remove rotated Git credential ciphertext")
    return Response(status="ok", result=_git_config_result(updated))


async def _persist_git_credentials(
    request: Request,
    projects: ProjectService,
    project: ProjectRecord,
    credentials: ProjectGitCredentialWrite,
) -> None:
    """Encrypt and persist a write-only credential through ``projects.store``."""

    writer = getattr(projects.store, "save_git_credentials", None)
    if writer is None:
        raise FailedPreconditionError(
            "Git credential persistence is not implemented by this project store",
            details={"store_method": "save_git_credentials"},
        )
    encryptor = _credential_encryptor(request)
    plaintext = json.dumps(
        {
            "type": credentials.type,
            "username": credentials.username,
            "token": credentials.token.get_secret_value(),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    account_id = project.account_id or ""
    ciphertext = await encryptor.encrypt(account_id, plaintext)
    import base64

    stored = base64.b64encode(ciphertext).decode("ascii")
    ref = project.git_credential_ref
    if not ref:
        raise FailedPreconditionError("Credential reference was not assigned")
    await writer(
        account_id,
        project.project_id,
        credential_ref=ref,
        ciphertext=stored,
    )


def _credential_encryptor(request: Request) -> Any:
    from openviking.crypto.encryptor import build_credential_encryptor

    config = _server_config(request)
    encryption_config = getattr(config, "encryption", None)
    if encryption_config is None:
        try:
            encryption_config = get_service()._config.encryption
        except (RuntimeError, AttributeError):
            encryption_config = None
    if encryption_config is None:
        raise FailedPreconditionError("Encryption configuration is unavailable")
    return build_credential_encryptor(encryption_config)


@router.get("/projects/{project_id}/git/status")
async def get_git_status(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    access = await _technical_access(projects, actor, project_id)
    return Response(status="ok", result=_git_status_result(access.project))


class GitSyncDispatcher:
    """Authorized request wrapper around asynchronous clone/pull execution."""

    def __init__(
        self,
        *,
        account_id: str,
        user_id: str,
        project: ProjectRecord,
        git: ProjectGitService,
        store: Any,
        policy: GitPolicy,
        encryptor: Any = None,
    ) -> None:
        self.account_id = account_id
        self.user_id = user_id
        self.project = project
        self.git = git
        self.store = store
        self.policy = policy
        self.encryptor = encryptor

    async def submit(self, action: str, branch: str | None) -> str:
        branch = branch or self.project.git_branch
        if action == "sync":
            action = (
                "pull"
                if self.git.mirror_path(self.account_id, self.project.project_id).is_dir()
                else "clone"
            )
        if action == "clone" and not self.project.git_url:
            raise FailedPreconditionError("Configure git_url before cloning")
        if self.project.git_url:
            # Only syntax/allowlist work happens before 202. DNS and address
            # revalidation run in the background immediately before Git itself.
            validate_remote_url_syntax(self.project.git_url, self.policy)

        previous = self.project.git_commit_sha
        await self.store.record_git_sync(
            self.account_id,
            self.project.project_id,
            status="cloning" if action == "clone" else "pulling",
            branch=branch,
            head_sha=previous,
            previous_head_sha=previous,
            error=None,
        )

        async def operation() -> dict[str, Any]:
            from openviking.server.projects.git_service import validate_remote_url

            if self.project.git_url:
                await validate_remote_url(self.project.git_url, self.policy)
            token = await self._token()
            if action == "clone":
                result = await self.git.clone(
                    self.account_id,
                    self.project.project_id,
                    self.project.git_url or "",
                    branch,
                    token=token,
                )
            else:
                result = await self.git.pull(
                    self.account_id,
                    self.project.project_id,
                    branch,
                    token=token,
                    git_url=self.project.git_url,
                )
            return result.to_public_dict()

        return await _submit_tracked_git_task(
            account_id=self.account_id,
            user_id=self.user_id,
            project_id=self.project.project_id,
            action=action,
            operation=operation,
        )

    async def _token(self) -> str | None:
        if not self.project.git_credential_ref:
            return None
        getter = getattr(self.store, "get_git_credentials", None)
        if getter is None:
            return None
        record = await getter(self.account_id, self.project.project_id)
        if not isinstance(record, Mapping) or not record.get("ciphertext"):
            return None
        if self.encryptor is None:
            raise FailedPreconditionError("Git credential decryption is unavailable")
        import base64

        ciphertext = base64.b64decode(record["ciphertext"], validate=True)
        plaintext = await self.encryptor.decrypt(self.account_id, ciphertext)
        value = json.loads(plaintext.decode("utf-8"))
        if not isinstance(value, Mapping) or not value.get("token"):
            raise FailedPreconditionError("Stored Git credential is invalid")
        return str(value["token"])


async def _submit_tracked_git_task(
    *,
    account_id: str,
    user_id: str,
    project_id: str,
    action: str,
    operation: Callable[[], Awaitable[dict[str, Any]]],
) -> str:
    from openviking.service.task_tracker import get_task_tracker, run_tracked_operation

    tracker = get_task_tracker()
    task = await tracker.create(
        "project_git_sync",
        resource_id=project_id,
        account_id=account_id,
        user_id=user_id,
        meta={"project_id": project_id, "action": action},
    )

    async def execute() -> None:
        try:
            await run_tracked_operation(
                "project_git_sync",
                account_id=account_id,
                user_id=user_id,
                resource_id=project_id,
                operation=operation,
                wait=False,
                existing_task=task,
                meta={"project_id": project_id, "action": action},
            )
        except Exception:
            # run_tracked_operation records the sanitized domain failure. Do
            # not emit exception text here because unexpected Git errors may
            # contain provider response details.
            logger.warning("Project Git background task %s failed", task.task_id)

    background = asyncio.create_task(execute(), name=f"project-git-{task.task_id}")
    _BACKGROUND_TASKS.add(background)
    background.add_done_callback(_BACKGROUND_TASKS.discard)
    return task.task_id


async def _sync_endpoint(
    request: Request,
    project_id: str,
    body: GitSyncRequest | None,
    actor: Actor,
    projects: ProjectService,
    action: str,
) -> Response:
    access = await _require_git_admin(projects, actor, project_id)
    manifest = _build_manifest_service(request, projects)
    git = _build_git_service(request, projects, manifest)
    policy = _git_policy(request)
    dispatcher = GitSyncDispatcher(
        account_id=actor.account_id,
        user_id=actor.user_id,
        project=access.project,
        git=git,
        store=projects.store,
        policy=policy,
        encryptor=_credential_encryptor(request) if access.project.git_credential_ref else None,
    )
    branch = body.branch if body is not None else None
    task_id = await dispatcher.submit(action, branch)
    return Response(
        status="ok",
        result={"task_id": task_id, "project_id": project_id, "action": action},
    )


@router.post("/projects/{project_id}/git/clone", status_code=202)
async def clone_git(
    request: Request,
    project_id: str,
    body: GitSyncRequest | None = Body(default=None),
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    return await _sync_endpoint(request, project_id, body, actor, projects, "clone")


@router.post("/projects/{project_id}/git/pull", status_code=202)
async def pull_git(
    request: Request,
    project_id: str,
    body: GitSyncRequest | None = Body(default=None),
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    return await _sync_endpoint(request, project_id, body, actor, projects, "pull")


@router.post("/projects/{project_id}/git/sync", status_code=202)
async def sync_git(
    request: Request,
    project_id: str,
    body: GitSyncRequest | None = Body(default=None),
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    return await _sync_endpoint(request, project_id, body, actor, projects, "sync")


@router.post("/projects/{project_id}/git/fetch", status_code=202)
async def fetch_git(
    request: Request,
    project_id: str,
    body: GitSyncRequest | None = Body(default=None),
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    return await _sync_endpoint(request, project_id, body, actor, projects, "pull")


@router.get("/projects/{project_id}/manifests/git")
async def list_git_manifest(
    project_id: str,
    snapshot_id: str | None = None,
    path_prefix: str | None = Query(default=None, max_length=1024),
    prefix: str | None = Query(default=None, max_length=1024),
    limit: int = Query(default=200, ge=1, le=1000),
    cursor: str | None = None,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    await _technical_access(projects, actor, project_id)
    store = projects.store
    if snapshot_id:
        snapshot = await _get_snapshot(store, actor.account_id, project_id, snapshot_id)
        if snapshot is None:
            raise NotFoundError(snapshot_id, resource_type="manifest snapshot")
        _ensure_snapshot_access(_as_dict(snapshot), source="git", actor=actor)
    else:
        snapshot = await _latest_snapshot(store, actor.account_id, project_id, "git")
    result = await _read_latest_files(
        store,
        actor.account_id,
        project_id,
        snapshot,
        path_prefix=path_prefix if path_prefix is not None else prefix,
        limit=limit,
        cursor=cursor,
    )
    return Response(status="ok", result=result)


@router.get("/projects/{project_id}/manifests/git/latest")
async def get_latest_git_manifest(
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    await _technical_access(projects, actor, project_id)
    snapshot = await _latest_snapshot(projects.store, actor.account_id, project_id, "git")
    return Response(
        status="ok", result={"snapshot": _snapshot_result(snapshot) if snapshot else None}
    )


@router.post(
    "/projects/{project_id}/manifests/local",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    },
)
async def submit_local_manifest(
    request: Request,
    project_id: str,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    access = await _technical_access(projects, actor, project_id)
    _require_active(access.project)
    management = _project_management(request)
    max_bytes = getattr(management, "max_request_bytes", 16 * 1024 * 1024)
    payload, raw_size = await _checked_json_body(
        request, LocalManifestSubmitRequest, max_bytes=max_bytes
    )
    service = _build_manifest_service(request, projects)
    submission = await service.submit_local_manifest(
        actor.account_id,
        project_id,
        actor.user_id,
        payload,
        raw_size=raw_size,
    )
    return Response(
        status="ok",
        result={
            **_snapshot_result(submission.snapshot),
            "idempotent": submission.idempotent,
        },
    )


@router.get("/projects/{project_id}/manifests/local")
async def list_local_manifests(
    project_id: str,
    workspace_id: str | None = None,
    owner_user_id: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    await _member_access(projects, actor, project_id)
    owner = owner_user_id if actor.is_admin and owner_user_id else actor.user_id
    method_name = (
        "list_snapshots" if hasattr(projects.store, "list_snapshots") else "list_manifest_snapshots"
    )
    rows = await _list_store_rows(
        projects.store,
        method_name,
        actor.account_id,
        project_id,
        source="local",
        owner_user_id=owner,
        workspace_id=workspace_id,
        limit=limit,
        cursor=cursor,
    )
    if hasattr(rows, "items"):
        items = [_snapshot_result(row) for row in rows.items]
        next_cursor = getattr(rows, "next_cursor", None)
    else:
        items = [_snapshot_result(row) for row in rows]
        next_cursor = None if len(items) < limit else cursor
    return Response(status="ok", result={"items": items, "next_cursor": next_cursor})


@router.get("/projects/{project_id}/manifests/local/latest")
async def get_latest_local_manifest(
    project_id: str,
    workspace_id: str | None = None,
    owner_user_id: str | None = None,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    await _member_access(projects, actor, project_id)
    owner = owner_user_id if actor.is_admin and owner_user_id else actor.user_id
    snapshot = await _latest_snapshot(
        projects.store,
        actor.account_id,
        project_id,
        "local",
        owner_user_id=owner,
        workspace_id=workspace_id,
    )
    if snapshot is not None:
        _ensure_snapshot_access(_as_dict(snapshot), source="local", actor=actor)
    return Response(
        status="ok", result={"snapshot": _snapshot_result(snapshot) if snapshot else None}
    )


@router.post("/projects/{project_id}/manifests/local/uploads")
async def create_manifest_upload(
    request: Request,
    project_id: str,
    body: ManifestUploadCreateRequest = Body(...),
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    access = await _technical_access(projects, actor, project_id)
    _require_active(access.project)
    payload = body.model_dump(mode="python")
    service = _build_manifest_service(request, projects)
    upload = await service.create_upload(actor.account_id, project_id, actor.user_id, payload)
    return Response(status="ok", result=upload.to_dict())


@router.put("/projects/{project_id}/manifests/local/uploads/{upload_id}/parts/{part_no}")
async def upload_manifest_part(
    request: Request,
    project_id: str,
    upload_id: str,
    part_no: int = Path(ge=1, le=10000),
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    access = await _member_access(projects, actor, project_id)
    _require_active(access.project)
    service = _build_manifest_service(request, projects)
    data = await _read_limited_body(request, service.max_part_bytes)
    upload = await service.upload_part(
        actor.account_id,
        project_id,
        actor.user_id,
        upload_id,
        part_no,
        data,
    )
    return Response(status="ok", result=upload.to_dict())


@router.post("/projects/{project_id}/manifests/local/uploads/{upload_id}/complete")
async def complete_manifest_upload(
    request: Request,
    project_id: str,
    upload_id: str,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    access = await _member_access(projects, actor, project_id)
    _require_active(access.project)
    service = _build_manifest_service(request, projects)
    submission = await service.complete_upload(
        actor.account_id, project_id, actor.user_id, upload_id
    )
    return Response(
        status="ok",
        result={
            **_snapshot_result(submission.snapshot),
            "idempotent": submission.idempotent,
        },
    )


@router.get("/projects/{project_id}/manifests/local/uploads/{upload_id}")
async def get_manifest_upload(
    request: Request,
    project_id: str,
    upload_id: str,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    await _member_access(projects, actor, project_id)
    service = _build_manifest_service(request, projects)
    upload = service.get_upload(actor.account_id, project_id, actor.user_id, upload_id)
    return Response(status="ok", result=upload.to_dict())


@router.get("/projects/{project_id}/manifests/{snapshot_id}")
async def get_manifest_snapshot(
    project_id: str,
    snapshot_id: str,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    access = await _member_access(projects, actor, project_id)
    snapshot = await _get_snapshot(projects.store, actor.account_id, project_id, snapshot_id)
    if snapshot is None:
        raise NotFoundError(snapshot_id, resource_type="manifest snapshot")
    data = _as_dict(snapshot)
    if data.get("source") == "git":
        permissions = await projects.effective_permissions(actor, access.project)
        if not permissions.get("can_read_technical"):
            raise NotFoundError(snapshot_id, resource_type="manifest snapshot")
    _ensure_snapshot_access(
        data,
        source=data.get("source") if data.get("source") in {"git", "local"} else "local",
        actor=actor,
    )
    return Response(status="ok", result=_snapshot_result(data))


@router.get("/projects/{project_id}/manifests/{snapshot_id}/files")
async def list_manifest_files(
    project_id: str,
    snapshot_id: str,
    path_prefix: str | None = Query(default=None, max_length=1024),
    prefix: str | None = Query(default=None, max_length=1024),
    limit: int = Query(default=200, ge=1, le=1000),
    cursor: str | None = None,
    actor: Actor = Depends(get_project_actor),
    projects: ProjectService = Depends(get_project_service),
) -> Response:
    access = await _member_access(projects, actor, project_id)
    snapshot = await _get_snapshot(projects.store, actor.account_id, project_id, snapshot_id)
    if snapshot is None:
        raise NotFoundError(snapshot_id, resource_type="manifest snapshot")
    data = _as_dict(snapshot)
    if data.get("source") == "git":
        permissions = await projects.effective_permissions(actor, access.project)
        if not permissions.get("can_read_technical"):
            raise NotFoundError(snapshot_id, resource_type="manifest snapshot")
    _ensure_snapshot_access(
        data,
        source=data.get("source") if data.get("source") in {"git", "local"} else "local",
        actor=actor,
    )
    result = await _read_latest_files(
        projects.store,
        actor.account_id,
        project_id,
        snapshot,
        path_prefix=path_prefix if path_prefix is not None else prefix,
        limit=limit,
        cursor=cursor,
    )
    return Response(status="ok", result=result)
