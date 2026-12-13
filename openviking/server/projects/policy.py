# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Project role names and the legacy team knowledge-base ACL matrix.

The constants here describe provisioning defaults only.  Runtime authorization
is always performed by VikingFS; group membership is never a substitute for an
ACL decision on a concrete URI.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from openviking_cli.exceptions import InvalidArgumentError

PROJECT_ROLES = ("dev", "pm", "eng", "sales")
ProjectRole = str

# area -> role -> level, matching trae-openviking-team-best-practices.md.
DEFAULT_AREA_ACL: dict[str, dict[str, str]] = {
    "team": {"dev": "write", "pm": "write"},
    "tech": {"dev": "write", "pm": "read", "eng": "write"},
    "public": {"dev": "read", "pm": "write", "sales": "read"},
}

# The project root is readable by every role.  Missing area grants above mean
# "no default grant"; ``create`` must not revoke an extra grant added by admins.
DEFAULT_ROOT_ACL: dict[str, str] = dict.fromkeys(PROJECT_ROLES, "read")


def default_role_groups(project_id: str) -> dict[str, str]:
    """Return the legacy group names for a newly provisioned project."""

    return {role: f"{project_id}-{role}" for role in PROJECT_ROLES}


def normalize_roles(roles: Iterable[str]) -> list[str]:
    """Validate and deterministically order a member's project roles."""

    requested = {str(role).strip().lower() for role in roles}
    unknown = sorted(requested.difference(PROJECT_ROLES))
    if unknown:
        raise InvalidArgumentError(
            "Unknown project role(s): " + ", ".join(unknown),
            details={"allowed_roles": list(PROJECT_ROLES)},
        )
    return [role for role in PROJECT_ROLES if role in requested]


def roles_from_groups(
    group_ids: Iterable[str], role_groups: Mapping[str, str]
) -> list[str]:
    """Return project roles represented by the supplied existing groups."""

    groups = {str(group_id) for group_id in group_ids}
    return [
        role
        for role in PROJECT_ROLES
        if role in role_groups and role_groups[role] in groups
    ]


def grants_for_role_groups(
    knowledge_root: str, role_groups: Mapping[str, str]
) -> list[tuple[str, str, str]]:
    """Build additive default grants using actual (possibly adopted) groups."""

    root = knowledge_root.rstrip("/")
    grants: list[tuple[str, str, str]] = []
    for role in PROJECT_ROLES:
        group_id = role_groups.get(role)
        if group_id:
            grants.append((root, f"group:{group_id}", DEFAULT_ROOT_ACL[role]))
    for area, role_levels in DEFAULT_AREA_ACL.items():
        for role, level in role_levels.items():
            group_id = role_groups.get(role)
            if group_id:
                grants.append((f"{root}/{area}", f"group:{group_id}", level))
    return list(dict.fromkeys(grants))
