# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0

import pytest
from pydantic import ValidationError

from openviking.server.projects.models import (
    DistillTaskRecord,
    KnowledgeAttributionRecord,
    ManifestFileRecord,
    ManifestSnapshotRecord,
    ModuleCreateRequest,
    ModuleRecord,
    ProjectCreateRequest,
    ProjectRecord,
    RoleBindingRecord,
    SessionBindingRecord,
    normalize_module_path,
)
from openviking_cli.exceptions import InvalidArgumentError


def test_project_id_must_be_safe_and_immutable():
    request = ProjectCreateRequest(id="p1", name="P1")
    assert request.id == "p1"
    for bad in ("../p1", "P1", "p 1", "a/b", "x" * 65, ""):
        with pytest.raises(ValidationError):
            ProjectCreateRequest(id=bad, name="bad")


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, ""),
        (".", ""),
        ("src\\api\\", "src/api"),
        ("/src/api/", "src/api"),
        ("src/./api", "src/api"),
        ("src//api", "src/api"),
    ],
)
def test_normalize_module_path(raw, expected):
    assert normalize_module_path(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["..", "../src", "src/../../etc", "C:/x", "\\\\server\\x", "a/\x00b"],
)
def test_reject_escaping_module_path(raw):
    with pytest.raises((InvalidArgumentError, ValueError)):
        normalize_module_path(raw)


def test_module_requires_name_and_relative_path():
    module = ModuleCreateRequest(name="API", path="src/api")
    assert module.slug is None
    assert module.path == "src/api"


def test_requests_reject_unknown_fields_and_blank_names():
    with pytest.raises(ValidationError):
        ProjectCreateRequest(id="p1", name="P1", unknown=True)
    with pytest.raises(ValidationError):
        ModuleCreateRequest(name="  ")
    with pytest.raises(ValidationError):
        ProjectCreateRequest(id="p1", name="P1", role_groups={"owner": "p1-owner"})
    with pytest.raises(ValidationError):
        ProjectCreateRequest(id="p1", name="P1", role_groups={"dev": "../bad"})


def test_project_knowledge_root_must_be_a_resource_uri():
    request = ProjectCreateRequest(
        id="p1",
        name="P1",
        provision_mode="adopt",
        knowledge_root="viking://resources/projects/existing",
    )
    assert request.knowledge_root == "viking://resources/projects/existing"

    with pytest.raises(ValidationError):
        ProjectCreateRequest(
            id="p1",
            name="P1",
            knowledge_root="viking://user/default/private",
        )


def test_all_control_plane_records_have_persisted_scope_and_revision_defaults():
    records = [
        ProjectRecord(project_id="p1", name="P1"),
        ModuleRecord(project_id="p1", name="general"),
        RoleBindingRecord(project_id="p1", role="dev", group_id="p1-dev"),
        ManifestSnapshotRecord(project_id="p1", source="git"),
        ManifestFileRecord(snapshot_id="snap1", path="src/a.py"),
        SessionBindingRecord(session_id="s1", project_id="p1", module_id="mod1"),
        KnowledgeAttributionRecord(
            uri="viking://resources/projects/p1/tech/a.md",
            project_id="p1",
            module_id="mod1",
        ),
        DistillTaskRecord(project_id="p1", requester_user_id="u1"),
    ]

    for record in records:
        assert record.revision == 1
        assert "account_id" in type(record).model_fields
        assert record.model_config["extra"] == "ignore"

    assert records[0].project_id == "p1"
    assert records[1].module_id.startswith("mod_")
    assert records[3].snapshot_id.startswith("mfs_")
    assert records[7].task_id.startswith("dst_")


def test_project_record_accepts_api_id_alias_and_ignores_unknown_fields():
    project = ProjectRecord(id="p1", name="P1", future_field="ignored")
    assert project.project_id == "p1"
    assert project.id == "p1"
    assert "future_field" not in project.model_dump()


def test_module_record_normalizes_path():
    module = ModuleRecord(
        module_id="mod1",
        project_id="p1",
        name="API",
        path="src\\api\\",
    )
    assert module.path == "src/api"

    with pytest.raises(ValidationError):
        ModuleRecord(module_id="mod1", project_id="p1", name="API", path="../etc")
