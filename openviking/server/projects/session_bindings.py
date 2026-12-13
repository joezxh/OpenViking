# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""SessionMeta project binding rules and best-effort query projection."""

from __future__ import annotations

import logging
from typing import Any

from openviking.server.projects.models import SessionBindingRecord, utc_now
from openviking.server.projects.service import Actor, ProjectService
from openviking_cli.exceptions import ConflictError, InvalidArgumentError, PermissionDeniedError

logger = logging.getLogger(__name__)


def actor_from_context(ctx: Any) -> Actor:
    return Actor(
        account_id=ctx.account_id,
        user_id=ctx.user.user_id,
        role=getattr(ctx.role, "value", str(ctx.role)),
        group_ids=ctx.group_ids or (),
    )


def validate_pair(project_id: str | None, module_id: str | None) -> bool:
    if (project_id is None) != (module_id is None):
        raise InvalidArgumentError("project_id and module_id must be provided together")
    return project_id is not None


async def initialize_binding(
    projects: ProjectService,
    actor: Actor,
    session: Any,
    project_id: str | None,
    module_id: str | None,
) -> bool:
    """Validate and assign a binding before a new session is persisted."""
    if not validate_pair(project_id, module_id):
        return False
    await projects.validate_binding(actor, project_id, module_id)
    session.meta.project_id = project_id
    session.meta.module_id = module_id
    return True


async def ensure_message_binding(
    projects: ProjectService | None,
    actor: Actor,
    session: Any,
    project_id: str | None,
    module_id: str | None,
) -> bool:
    """Validate message-level binding fields without rebinding a session."""
    if not validate_pair(project_id, module_id):
        # Omitted fields preserve the authoritative SessionMeta binding.
        return False
    if projects is None:
        # A pair cannot be accepted while the control plane is disabled.
        from openviking_cli.exceptions import UnavailableError

        raise UnavailableError("project_management", "disabled")

    # Always observe the persisted meta before deciding that an auto-created
    # session is unbound; otherwise add_messages() can reload and discard an
    # in-memory assignment.
    await session.load()
    current_project = getattr(session.meta, "project_id", None)
    current_module = getattr(session.meta, "module_id", None)
    if current_project:
        if current_project != project_id:
            raise ConflictError(
                "A session cannot be rebound to another project",
                details={
                    "current_project_id": current_project,
                    "requested_project_id": project_id,
                    "code": "SESSION_PROJECT_IMMUTABLE",
                },
            )
        if current_module != module_id:
            raise ConflictError(
                "Use the project-binding endpoint to change a session module",
                details={
                    "current_module_id": current_module,
                    "requested_module_id": module_id,
                    "code": "SESSION_MODULE_BINDING_CONFLICT",
                },
            )
        return True

    await projects.validate_binding(actor, project_id, module_id)
    bind = getattr(session, "bind_project", None)
    if callable(bind):
        await bind(project_id, module_id)
    else:
        session.meta.project_id = project_id
        session.meta.module_id = module_id
        save_meta = getattr(session, "_save_meta", None)
        if callable(save_meta):
            await save_meta()
    return True


async def change_module(
    projects: ProjectService,
    actor: Actor,
    session: Any,
    module_id: str,
) -> dict[str, Any]:
    await session.load()
    project_id = getattr(session.meta, "project_id", None)
    if not project_id:
        raise InvalidArgumentError("Session is not bound to a project")
    if not actor.is_admin and actor.user_id != session.meta.created_by_user_id:
        raise PermissionDeniedError("Only the session owner or an administrator can rebind it")
    access = await projects.validate_binding(actor, project_id, module_id)
    module = await projects.store.get_module(actor.account_id, project_id, module_id)
    session.meta.module_id = module_id
    await session._save_meta()
    await upsert_projection(actor, session, last_message=False)
    return {
        "session_id": session.session_id,
        "project_id": project_id,
        "module_id": module_id,
        "roles": access.roles,
        "module": module.model_dump(mode="json"),
    }


async def binding_view(
    projects: ProjectService,
    actor: Actor,
    session: Any,
) -> dict[str, Any]:
    await session.load()
    project_id = getattr(session.meta, "project_id", None)
    module_id = getattr(session.meta, "module_id", None)
    if not project_id or not module_id:
        return {"session_id": session.session_id, "project_id": None, "module_id": None}
    access = await projects.access(actor, project_id)
    module = await projects.store.get_module(actor.account_id, project_id, module_id)
    return {
        "session_id": session.session_id,
        "project_id": project_id,
        "module_id": module_id,
        "project_name": access.project.name,
        "module": {
            "module_id": module.module_id,
            "name": module.name,
            "slug": module.slug,
            "path": module.path if access.is_admin or {"dev", "pm", "eng"} & set(access.roles) else "",
        },
    }


async def upsert_projection(actor: Actor, session: Any, *, last_message: bool) -> None:
    """Best-effort query index update; never changes session write semantics."""
    # The actual store is resolved by the caller's service and attached by the
    # route helper below. This function intentionally accepts that injection
    # through the session attribute to keep session internals project-free.
    store = getattr(session, "_project_binding_store", None)
    if store is None:
        return
    project_id = getattr(session.meta, "project_id", None)
    module_id = getattr(session.meta, "module_id", None)
    if not project_id or not module_id:
        return
    try:
        now = utc_now()
        record = SessionBindingRecord(
            session_id=session.session_id,
            project_id=project_id,
            module_id=module_id,
            account_id=actor.account_id,
            owner_user_id=getattr(session.meta, "created_by_user_id", actor.user_id),
            peer_id=getattr(session, "peer_id", None),
            created_at=now,
            updated_at=now,
            last_message_at=now if last_message else None,
        )
        upsert = getattr(store, "upsert_session_binding", None)
        if upsert is not None:
            await upsert(actor.account_id, record)
    except Exception:
        logger.warning(
            "Failed to update project session projection for %s",
            session.session_id,
            exc_info=True,
        )
