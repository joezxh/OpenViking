# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Portable schema contracts for the project control-plane tables."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import BigInteger, UniqueConstraint
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.schema import CreateTable

from openviking.server.account_stores.sql_schema import Account
from openviking.server.projects import sql_models

REPOSITORY_ROOT = Path(__file__).parents[3]
SQL_ROOT = REPOSITORY_ROOT / "openviking" / "server" / "account_stores" / "sql"
MYSQL_INIT = SQL_ROOT / "init.sql"
POSTGRES_INIT = SQL_ROOT / "postgres" / "init.sql"
MYSQL_MIGRATION = SQL_ROOT / "changes" / "0003_project_management.sql"
POSTGRES_MIGRATION = SQL_ROOT / "changes" / "0003_project_management_postgres.sql"

MODELS = {
    "ov_projects": sql_models.OvProject,
    "ov_project_role_bindings": sql_models.OvProjectRoleBinding,
    "ov_project_modules": sql_models.OvProjectModule,
    "ov_project_manifest_snapshots": sql_models.OvProjectManifestSnapshot,
    "ov_project_manifest_files": sql_models.OvProjectManifestFile,
    "ov_project_session_bindings": sql_models.OvProjectSessionBinding,
    "ov_project_shared_registrations": sql_models.OvProjectSharedRegistration,
    "ov_project_knowledge": sql_models.OvProjectKnowledge,
    "ov_project_distill_tasks": sql_models.OvProjectDistillTask,
}

REQUIRED_COLUMNS = {
    "ov_projects": {
        "id",
        "service_name",
        "account_pk",
        "project_id",
        "name",
        "description",
        "status",
        "revision",
        "provision_mode",
        "knowledge_root",
        "default_module_id",
        "git_url",
        "git_branch",
        "git_commit_sha",
        "git_status",
        "git_last_synced_at",
        "git_last_error",
        "git_credential_ciphertext",
        "git_credential_ref",
        "created_by",
        "created_at",
        "updated_at",
        "archived_at",
    },
    "ov_project_role_bindings": {
        "id",
        "service_name",
        "account_pk",
        "project_id",
        "role",
        "group_id",
        "revision",
        "created_at",
        "updated_at",
    },
    "ov_project_modules": {
        "id",
        "service_name",
        "account_pk",
        "project_id",
        "module_id",
        "parent_module_id",
        "name",
        "slug",
        "path",
        "path_hash",
        "description",
        "sort_order",
        "is_leaf",
        "status",
        "revision",
        "created_at",
        "updated_at",
        "archived_at",
    },
    "ov_project_manifest_snapshots": {
        "id",
        "service_name",
        "account_pk",
        "project_id",
        "snapshot_id",
        "source",
        "owner_user_id",
        "workspace_id",
        "git_root_relative",
        "branch",
        "commit_sha",
        "head_sha",
        "manifest_hash",
        "dedupe_hash",
        "dirty",
        "status",
        "file_count",
        "reported_file_count",
        "ignored_file_count",
        "snapshot_json",
        "error_message",
        "revision",
        "created_at",
        "completed_at",
    },
    "ov_project_manifest_files": {
        "id",
        "service_name",
        "account_pk",
        "file_id",
        "project_id",
        "snapshot_id",
        "path",
        "path_hash",
        "old_path",
        "file_type",
        "size_bytes",
        "blob_sha",
        "content_sha256",
        "change_status",
        "language",
        "row_json",
        "revision",
        "created_at",
    },
    "ov_project_session_bindings": {
        "id",
        "service_name",
        "account_pk",
        "session_id",
        "project_id",
        "module_id",
        "owner_user_id",
        "peer_id",
        "revision",
        "created_at",
        "updated_at",
        "last_message_at",
    },
    "ov_project_shared_registrations": {
        "id",
        "service_name",
        "account_pk",
        "uri",
        "adopted",
        "registered_by",
        "registration_json",
        "revision",
        "registered_at",
        "created_at",
        "updated_at",
    },
    "ov_project_knowledge": {
        "id",
        "attribution_id",
        "service_name",
        "account_pk",
        "uri",
        "uri_hash",
        "scope",
        "project_id",
        "module_id",
        "owner_project_id",
        "owner_module_id",
        "area",
        "title",
        "tags",
        "source_session_id",
        "distill_task_id",
        "published_by",
        "revision",
        "created_at",
        "updated_at",
        "published_at",
    },
    "ov_project_distill_tasks": {
        "id",
        "service_name",
        "account_pk",
        "task_id",
        "project_id",
        "module_id",
        "requester_user_id",
        "kind",
        "status",
        "session_ids",
        "template_id",
        "area",
        "instructions",
        "input_ciphertext",
        "draft_ciphertext",
        "candidates",
        "progress",
        "result_uri",
        "result_uris",
        "error_code",
        "error_message",
        "idempotency_key",
        "idempotency_hash",
        "task_json",
        "revision",
        "created_at",
        "updated_at",
        "started_at",
        "finished_at",
        "cancelled_at",
        "published_at",
    },
}

EXPECTED_UNIQUE = {
    "uq_ov_projects_service_account_project": (
        "ov_projects",
        ("service_name", "account_pk", "project_id"),
    ),
    "uq_ov_project_role_bindings_service_account_project_role": (
        "ov_project_role_bindings",
        ("service_name", "account_pk", "project_id", "role"),
    ),
    "uq_ov_project_modules_service_account_project_module": (
        "ov_project_modules",
        ("service_name", "account_pk", "project_id", "module_id"),
    ),
    "uq_ov_project_manifest_snapshots_scope": (
        "ov_project_manifest_snapshots",
        ("service_name", "account_pk", "project_id", "snapshot_id"),
    ),
    "uq_ov_project_manifest_files_snapshot_path": (
        "ov_project_manifest_files",
        ("service_name", "account_pk", "project_id", "snapshot_id", "path_hash"),
    ),
    "uq_ov_project_session_bindings_session": (
        "ov_project_session_bindings",
        ("service_name", "account_pk", "session_id"),
    ),
    "uq_ov_project_shared_registrations_account": (
        "ov_project_shared_registrations",
        ("service_name", "account_pk"),
    ),
    "uq_ov_project_knowledge_account_uri": (
        "ov_project_knowledge",
        ("service_name", "account_pk", "uri_hash"),
    ),
    "uq_ov_project_distill_tasks_task": (
        "ov_project_distill_tasks",
        ("service_name", "account_pk", "task_id"),
    ),
}


def _unique_constraints(table):
    return {
        constraint.name: tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    }


def _split_sql_items(body: str) -> list[str]:
    items = []
    start = 0
    depth = 0
    quote = None
    index = 0
    while index < len(body):
        char = body[index]
        if quote:
            if char == quote:
                if index + 1 < len(body) and body[index + 1] == quote:
                    index += 2
                    continue
                quote = None
        elif char in {"'", '"', "`"}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            items.append(body[start:index].strip())
            start = index + 1
        index += 1
    if body[start:].strip():
        items.append(body[start:].strip())
    return items


def _parse_create_table(sql: str, table_name: str):
    match = re.search(
        rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"]?{re.escape(table_name)}[`\"]?\s*\((.*?)\)\s*(?:ENGINE\s*=?[^;]*)?;",
        sql,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert match, f"missing CREATE TABLE {table_name}"
    columns = {}
    unique = {}
    for item in _split_sql_items(match.group(1)):
        unique_match = re.search(
            r"CONSTRAINT\s+[`\"]?([a-z0-9_]+)[`\"]?\s+UNIQUE\s*\((.*?)\)",
            item,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if unique_match:
            unique[unique_match.group(1)] = tuple(
                part.strip(' \t\r\n`"') for part in unique_match.group(2).split(",")
            )
            continue
        if re.match(r"^(?:CONSTRAINT|PRIMARY|UNIQUE|FOREIGN|INDEX|KEY)\b", item, re.I):
            continue
        column_match = re.match(r"[`\"]?([a-z0-9_]+)[`\"]?\s+", item, re.I)
        assert column_match, f"cannot parse table item: {item}"
        columns[column_match.group(1)] = item
    return columns, unique


def test_all_eight_tables_are_account_scoped_and_match_account_types():
    assert set(MODELS) == {
        table.name
        for table in sql_models.Base.metadata.sorted_tables
        if table.name == "ov_projects" or table.name.startswith("ov_project_")
    }
    assert isinstance(Account.__table__.c.account_pk.type, BigInteger)

    for table_name, model in MODELS.items():
        table = model.__table__
        assert set(REQUIRED_COLUMNS[table_name]) <= set(table.c.keys())
        assert table.c.service_name.type.length == Account.__table__.c.service_name.type.length
        assert (
            table.c.service_name.type.collation == Account.__table__.c.service_name.type.collation
        )
        assert isinstance(table.c.account_pk.type, BigInteger)
        assert table.c.service_name.nullable is False
        assert table.c.account_pk.nullable is False
        assert len(table.name) <= 63
        for constraint in table.constraints:
            if constraint.name:
                assert len(constraint.name) <= 63
        for index in table.indexes:
            assert len(index.name) <= 63


def test_required_unique_keys_contain_service_and_account():
    all_unique = {}
    for model in MODELS.values():
        all_unique.update(_unique_constraints(model.__table__))

    for name, (expected_table, columns) in EXPECTED_UNIQUE.items():
        constraint_table = next(
            model.__table__
            for model in MODELS.values()
            if name in _unique_constraints(model.__table__)
        )
        assert constraint_table.name == expected_table
        assert all_unique[name] == columns
        assert columns[:2] == ("service_name", "account_pk")

    assert _unique_constraints(sql_models.OvProjectModule.__table__)[
        "uq_ov_project_modules_service_account_project_path"
    ] == ("service_name", "account_pk", "project_id", "path_hash")
    assert _unique_constraints(sql_models.OvProjectKnowledge.__table__)[
        "uq_ov_project_knowledge_account_uri"
    ] == ("service_name", "account_pk", "uri_hash")


def test_project_and_module_composite_foreign_keys_use_account_identity():
    project_fk = next(
        fk
        for fk in sql_models.OvProject.__table__.foreign_key_constraints
        if fk.name == "fk_ov_projects_account"
    )
    assert tuple(column.name for column in project_fk.columns) == (
        "service_name",
        "account_pk",
    )
    assert tuple(element.target_fullname for element in project_fk.elements) == (
        "ov_accounts.service_name",
        "ov_accounts.account_pk",
    )

    module_project_fk = next(
        fk
        for fk in sql_models.OvProjectModule.__table__.foreign_key_constraints
        if fk.name == "fk_ov_project_modules_project"
    )
    assert tuple(column.name for column in module_project_fk.columns) == (
        "service_name",
        "account_pk",
        "project_id",
    )
    assert {element.column.table.name for element in module_project_fk.elements} == {"ov_projects"}

    for table_name in (
        "ov_project_role_bindings",
        "ov_project_manifest_snapshots",
        "ov_project_session_bindings",
        "ov_project_distill_tasks",
    ):
        assert any(
            {column.name for column in fk.columns} >= {"service_name", "account_pk", "project_id"}
            for fk in MODELS[table_name].__table__.foreign_key_constraints
        ), table_name


@pytest.mark.parametrize("model", list(MODELS.values()), ids=list(MODELS))
def test_mysql_and_postgres_ddl_compile(model):
    ddl = str(CreateTable(model.__table__).compile(dialect=mysql.dialect()))
    assert "CREATE TABLE" in ddl
    assert "DATETIME(6)" in ddl
    pg_ddl = str(CreateTable(model.__table__).compile(dialect=postgresql.dialect()))
    assert "CREATE TABLE" in pg_ddl
    assert "TIMESTAMP WITH TIME ZONE" in pg_ddl
    assert "utf8mb4_bin" not in pg_ddl


@pytest.mark.parametrize(
    "sql_path",
    [MYSQL_INIT, POSTGRES_INIT, MYSQL_MIGRATION, POSTGRES_MIGRATION],
    ids=["mysql-init", "postgres-init", "mysql-migration", "postgres-migration"],
)
def test_shipped_sql_matches_orm_table_and_unique_constraint_names(sql_path):
    sql = sql_path.read_text(encoding="utf-8")
    for table_name, model in MODELS.items():
        columns, unique = _parse_create_table(sql, table_name)
        assert set(columns) == set(model.__table__.c.keys()), f"{sql_path.name}: {table_name}"
        assert unique == _unique_constraints(model.__table__), (
            f"{sql_path.name}: {table_name} unique constraints differ"
        )


@pytest.mark.parametrize("sql_path", [MYSQL_MIGRATION, POSTGRES_MIGRATION])
def test_migration_headers_require_manual_backup_and_no_startup(sql_path):
    header = sql_path.read_text(encoding="utf-8")[:600]
    assert "一次性有序迁移" in header
    assert "执行前备份" in header
    assert "不要在应用启动时自动执行" in header
