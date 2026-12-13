# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Isolated unit-test setup for the project control plane.

The repository-wide ``tests/conftest.py`` initializes embedders, vector stores
and watch managers even for pure domain tests.  This directory owns fast tests
with injected fakes; loading this plugin stops pytest from collecting the
parent fixture module while preserving pytest-asyncio's plugin.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from openviking.server.projects.file_store import FileProjectStore

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def pytest_configure(config: pytest.Config) -> None:
    # The parent conftest is intentionally not registered for this directory.
    # pytest determines conftest loading before this hook, so collection uses
    # ``--confcutdir=tests/server/projects`` in the documented test command.
    config.addinivalue_line("markers", "mysql: requires a provisioned MySQL instance")
    config.addinivalue_line("markers", "postgres: requires a provisioned PostgreSQL instance")


@pytest.fixture
def file_store(tmp_path: Path) -> FileProjectStore:
    """Return an isolated control-plane store backed by a temporary directory."""
    return FileProjectStore(root=tmp_path)
