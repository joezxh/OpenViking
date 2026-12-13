# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Request-scoped project service wiring using authenticated server state."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Request

from openviking.server.auth import get_request_context
from openviking.server.dependencies import get_service
from openviking.server.identity import RequestContext
from openviking.server.projects.service import Actor, ProjectService
from openviking_cli.exceptions import FailedPreconditionError


class VikingACLAdapter:
    """Adapt FSService ACL calls to the small provisioning protocol."""

    def __init__(self, fs: Any, ctx: RequestContext) -> None:
        self.fs = fs
        self.ctx = ctx

    async def grant(self, uri: str, principal: str, level: str) -> None:
        await self.fs.grant_acl(uri, principal, level, ctx=self.ctx)

    async def can_read(self, uri: str, actor: Actor) -> bool:
        return await self._can(uri, "read", actor)

    async def can_write(self, uri: str, actor: Actor) -> bool:
        return await self._can(uri, "write", actor)

    async def _can(self, uri: str, level: str, actor: Actor) -> bool:
        # FSService raises PermissionDeniedError for a denied concrete URI.
        try:
            if level == "read":
                await self.fs.stat(uri, ctx=self.ctx)
            else:
                await self.fs.ensure_write_access(uri, ctx=self.ctx)
            return True
        except Exception as exc:
            from openviking_cli.exceptions import NotFoundError, PermissionDeniedError

            if isinstance(exc, (PermissionDeniedError, NotFoundError)):
                return False
            raise

    async def resource_exists(self, uri: str) -> bool:
        try:
            await self.fs.stat(uri, ctx=self.ctx)
            return True
        except Exception as exc:
            from openviking_cli.exceptions import NotFoundError, PermissionDeniedError

            if isinstance(exc, (NotFoundError, PermissionDeniedError)):
                return False
            raise

    async def create_area(self, uri: str) -> None:
        try:
            await self.fs.mkdir(uri, ctx=self.ctx)
        except Exception as exc:
            # Existing directories are idempotent during provisioning.
            from openviking_cli.exceptions import AlreadyExistsError

            if not isinstance(exc, AlreadyExistsError):
                raise


def _account_store(request: Request) -> Any:
    store = getattr(request.app.state, "project_account_store", None)
    if store is None:
        manager = getattr(request.app.state, "api_key_manager", None)
        store = getattr(manager, "_store", None)
    if store is None:
        raise FailedPreconditionError("Account store is unavailable in this auth mode")
    return store


def get_project_store(request: Request) -> Any:
    store = getattr(request.app.state, "project_store", None)
    if store is not None:
        return store

    account_store = _account_store(request)
    if "filestore" in account_store.__class__.__name__.lower():
        from pathlib import Path

        from openviking.server.projects.file_store import FileProjectStore

        # Project control-plane state is intentionally independent of accounts.json.
        service = get_service()
        storage = getattr(getattr(service, "_config", None), "storage", None)
        workspace = getattr(storage, "workspace", None)
        if not workspace:
            from openviking_cli.utils.config import get_openviking_config

            workspace = get_openviking_config().storage.workspace
        if not workspace:
            raise FailedPreconditionError("No workspace available for project store")
        store = FileProjectStore(root=Path(workspace) / "project-control-plane")
    else:
        from openviking.server.projects.sql_store import SQLProjectStore

        session_factory = getattr(account_store, "_sessions", None)
        if not callable(session_factory):
            session_factory = getattr(account_store, "_session_factory", None)
        if not callable(session_factory):
            raise FailedPreconditionError("SQL account store is not initialized")
        service_name = getattr(request.app.state, "service_name", "openviking")
        store = SQLProjectStore(
            session_factory=session_factory,
            service_name=service_name,
            # Pooled engine connections are created on the account store's
            # dedicated SQL runtime loop; without this binding the store would
            # run them on the HTTP loop (psycopg async rejects that on
            # Windows' default Proactor loop).
            runtime=getattr(account_store, "_sql_runtime", None),
        )

    request.app.state.project_store = store
    return store


def get_project_service(
    request: Request,
    ctx: RequestContext = Depends(get_request_context),
) -> ProjectService:
    config = getattr(request.app.state, "config", None)
    enabled = getattr(getattr(config, "project_management", None), "enabled", False)
    if not enabled:
        from openviking_cli.exceptions import UnavailableError

        raise UnavailableError("project_management", "disabled")
    service = get_service()
    return ProjectService(
        store=get_project_store(request),
        accounts=_account_store(request),
        acl=VikingACLAdapter(service.fs, ctx),
    )


def project_management_enabled(request: Request) -> bool:
    config = getattr(request.app.state, "config", None)
    if config is None:
        from openviking.server.dependencies import get_server_config

        config = get_server_config()
    return bool(getattr(getattr(config, "project_management", None), "enabled", False))


def get_optional_project_service(
    request: Request,
    ctx: RequestContext = Depends(get_request_context),
) -> ProjectService | None:
    """Return None for legacy session calls when the feature is disabled."""
    if not project_management_enabled(request):
        return None
    return get_project_service(request, ctx)


def get_project_actor(
    ctx: RequestContext = Depends(get_request_context),
) -> Actor:
    return Actor(
        account_id=ctx.account_id,
        user_id=ctx.user.user_id,
        role=getattr(ctx.role, "value", str(ctx.role)),
        group_ids=ctx.group_ids or (),
    )
