# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

import pytest

from openviking.server.projects.policy import (
    default_role_groups,
    grants_for_role_groups,
    normalize_roles,
    roles_from_groups,
)
from openviking_cli.exceptions import InvalidArgumentError


def test_legacy_group_names_and_role_order():
    assert default_role_groups("p1") == {
        "dev": "p1-dev",
        "pm": "p1-pm",
        "eng": "p1-eng",
        "sales": "p1-sales",
    }
    assert normalize_roles(["sales", "dev", "dev"]) == ["dev", "sales"]
    with pytest.raises(InvalidArgumentError):
        normalize_roles(["owner"])


def test_effective_roles_come_from_existing_groups():
    bindings = default_role_groups("p1")
    assert roles_from_groups(["p1-pm", "other-group"], bindings) == ["pm"]
    assert roles_from_groups(["p1-dev", "p1-pm"], bindings) == ["dev", "pm"]


def test_default_grants_match_documented_matrix():
    grants = set(grants_for_role_groups("viking://resources/projects/p1", default_role_groups("p1")))
    root = "viking://resources/projects/p1"

    assert (root, "group:p1-dev", "read") in grants
    assert (f"{root}/team", "group:p1-dev", "write") in grants
    assert (f"{root}/tech", "group:p1-dev", "write") in grants
    assert (f"{root}/team", "group:p1-pm", "write") in grants
    assert (f"{root}/tech", "group:p1-pm", "read") in grants
    assert (f"{root}/public", "group:p1-pm", "write") in grants
    assert (f"{root}/tech", "group:p1-eng", "write") in grants
    assert (f"{root}/public", "group:p1-sales", "read") in grants
    assert not any(uri.endswith("/tech") and "sales" in group for uri, group, _ in grants)
    assert not any(uri.endswith("/team") and "sales" in group for uri, group, _ in grants)
    assert not any(uri.endswith("/team") and "eng" in group for uri, group, _ in grants)
    assert not any(uri.endswith("/public") and "eng" in group for uri, group, _ in grants)
    # Four root reads plus team(2), tech(3), public(3) additive area grants.
    assert len(grants) == 12
