# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""SQLAlchemy schema for the project control plane.

Every row is scoped by ``service_name`` and ``account_pk``.  The account key
matches :mod:`openviking.server.account_stores.sql_schema` exactly: accounts
have a standalone BIGINT primary key and a UNIQUE (service_name, account_pk)
key, rather than a composite primary key.

Long normalized paths and Viking URIs are stored in full.  Their SHA-256
binary digests participate in unique constraints because MySQL's utf8mb4
index limits make indexing the full text unsafe.  The SQL migrations and this
metadata must be changed together; runtime startup never creates tables.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.dialects.mysql import BINARY, DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from openviking.server.account_stores.sql_schema import Base, _identifier

# Keep the same physical types/collations as Account.service_name and
# Account.account_pk so the composite foreign keys are valid on both dialects.
_service_name = _identifier(255)
_timestamp = DateTime(timezone=True).with_variant(DATETIME(fsp=6), "mysql")
_sha256 = LargeBinary(32).with_variant(BINARY(32), "mysql")


def _id() -> Mapped[int]:
    return mapped_column(
        BigInteger().with_variant(Integer, "sqlite"),
        primary_key=True,
        autoincrement=True,
    )


def _service() -> Mapped[str]:
    return mapped_column(_service_name)


def _account_pk() -> Mapped[int]:
    return mapped_column(BigInteger)


def _project_id() -> Mapped[str]:
    return mapped_column(_identifier(64))


def _module_id(nullable: bool = False) -> Mapped[Optional[str]]:
    return mapped_column(_identifier(128), nullable=nullable)


def _created_at() -> Mapped[datetime]:
    return mapped_column(_timestamp, server_default=text("CURRENT_TIMESTAMP(6)"))


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        _timestamp,
        server_default=text("CURRENT_TIMESTAMP(6)"),
        onupdate=text("CURRENT_TIMESTAMP(6)"),
    )


def _account_fk(name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["service_name", "account_pk"],
        ["ov_accounts.service_name", "ov_accounts.account_pk"],
        ondelete="CASCADE",
        name=name,
    )


def _project_fk(
    name: str,
    *,
    project_columns: tuple[str, ...] = ("project_id",),
    ondelete: str = "CASCADE",
) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["service_name", "account_pk", *project_columns],
        [
            "ov_projects.service_name",
            "ov_projects.account_pk",
            "ov_projects.project_id",
        ],
        ondelete=ondelete,
        name=name,
    )


def _module_fk(
    name: str,
    module_column: str = "module_id",
    *,
    ondelete: str = "CASCADE",
) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["service_name", "account_pk", "project_id", module_column],
        [
            "ov_project_modules.service_name",
            "ov_project_modules.account_pk",
            "ov_project_modules.project_id",
            "ov_project_modules.module_id",
        ],
        ondelete=ondelete,
        name=name,
    )


class OvProject(Base):
    __tablename__ = "ov_projects"
    __table_args__ = (
        _account_fk("fk_ov_projects_account"),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "project_id",
            name="uq_ov_projects_service_account_project",
        ),
        Index("ix_ov_projects_account_status", "service_name", "account_pk", "status"),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    project_id: Mapped[str] = _project_id()
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), server_default=text("'active'"))
    provision_mode: Mapped[str] = mapped_column(String(16), server_default=text("'create'"))
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    knowledge_root: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    default_module_id: Mapped[Optional[str]] = mapped_column(_identifier(128), nullable=True)
    git_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    git_branch: Mapped[str] = mapped_column(String(200), server_default=text("'main'"))
    git_commit_sha: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    git_status: Mapped[str] = mapped_column(String(32), server_default=text("'not_configured'"))
    git_last_synced_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)
    git_last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    git_credential_ciphertext: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    git_credential_ref: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(_identifier(255), nullable=True)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    archived_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)


class OvProjectRoleBinding(Base):
    __tablename__ = "ov_project_role_bindings"
    __table_args__ = (
        _account_fk("fk_ov_project_role_bindings_account"),
        _project_fk("fk_ov_project_role_bindings_project"),
        ForeignKeyConstraint(
            ["service_name", "account_pk", "group_id"],
            [
                "ov_accounts_groups.service_name",
                "ov_accounts_groups.account_pk",
                "ov_accounts_groups.group_id",
            ],
            ondelete="CASCADE",
            name="fk_ov_project_role_bindings_group",
        ),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "project_id",
            "role",
            name="uq_ov_project_role_bindings_service_account_project_role",
        ),
        Index(
            "ix_ov_project_role_bindings_group",
            "service_name",
            "account_pk",
            "group_id",
        ),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    project_id: Mapped[str] = _project_id()
    role: Mapped[str] = mapped_column(String(16))
    group_id: Mapped[str] = mapped_column(_identifier(255))
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class OvProjectModule(Base):
    __tablename__ = "ov_project_modules"
    __table_args__ = (
        _account_fk("fk_ov_project_modules_account"),
        _project_fk("fk_ov_project_modules_project"),
        _module_fk("fk_ov_project_modules_parent", "parent_module_id", ondelete="CASCADE"),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "project_id",
            "module_id",
            name="uq_ov_project_modules_service_account_project_module",
        ),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "project_id",
            "path_hash",
            name="uq_ov_project_modules_service_account_project_path",
        ),
        Index(
            "ix_ov_project_modules_parent_sort",
            "service_name",
            "account_pk",
            "project_id",
            "parent_module_id",
            "sort_order",
            "module_id",
        ),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    project_id: Mapped[str] = _project_id()
    module_id: Mapped[str] = _module_id()
    parent_module_id: Mapped[Optional[str]] = _module_id(nullable=True)
    name: Mapped[str] = mapped_column(String(128))
    slug: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    path: Mapped[str] = mapped_column(Text)
    path_hash: Mapped[bytes] = mapped_column(_sha256)
    description: Mapped[str] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    is_leaf: Mapped[bool] = mapped_column(Boolean, server_default=true())
    status: Mapped[str] = mapped_column(String(16), server_default=text("'active'"))
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    archived_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)


class OvProjectManifestSnapshot(Base):
    __tablename__ = "ov_project_manifest_snapshots"
    __table_args__ = (
        _account_fk("fk_ov_project_manifest_snapshots_account"),
        _project_fk("fk_ov_project_manifest_snapshots_project"),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "project_id",
            "snapshot_id",
            name="uq_ov_project_manifest_snapshots_scope",
        ),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "project_id",
            "dedupe_hash",
            name="uq_ov_project_manifest_snapshots_dedupe",
        ),
        Index(
            "ix_ov_project_manifest_snapshots_created",
            "service_name",
            "account_pk",
            "project_id",
            "created_at",
            "id",
        ),
        Index(
            "ix_ov_project_manifest_snapshots_local",
            "service_name",
            "account_pk",
            "project_id",
            "source",
            "owner_user_id",
            "workspace_id",
            "created_at",
        ),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    project_id: Mapped[str] = _project_id()
    snapshot_id: Mapped[str] = mapped_column(String(128))
    source: Mapped[str] = mapped_column(String(16))
    owner_user_id: Mapped[Optional[str]] = mapped_column(_identifier(255), nullable=True)
    workspace_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    git_root_relative: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    branch: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    commit_sha: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    head_sha: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    manifest_hash: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    dedupe_hash: Mapped[Optional[bytes]] = mapped_column(_sha256, nullable=True)
    dirty: Mapped[bool] = mapped_column(Boolean, server_default=false())
    status: Mapped[str] = mapped_column(String(16), server_default=text("'receiving'"))
    file_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    reported_file_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    ignored_file_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()
    completed_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)


class OvProjectManifestFile(Base):
    __tablename__ = "ov_project_manifest_files"
    __table_args__ = (
        _account_fk("fk_ov_project_manifest_files_account"),
        _project_fk("fk_ov_project_manifest_files_project"),
        ForeignKeyConstraint(
            ["service_name", "account_pk", "project_id", "snapshot_id"],
            [
                "ov_project_manifest_snapshots.service_name",
                "ov_project_manifest_snapshots.account_pk",
                "ov_project_manifest_snapshots.project_id",
                "ov_project_manifest_snapshots.snapshot_id",
            ],
            ondelete="CASCADE",
            name="fk_ov_project_manifest_files_snapshot",
        ),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "project_id",
            "snapshot_id",
            "path_hash",
            name="uq_ov_project_manifest_files_snapshot_path",
        ),
        Index(
            "ix_ov_project_manifest_files_path",
            "service_name",
            "account_pk",
            "project_id",
            "snapshot_id",
            "path_hash",
        ),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    file_id: Mapped[str] = mapped_column(String(128))
    project_id: Mapped[str] = _project_id()
    snapshot_id: Mapped[str] = mapped_column(String(128))
    path: Mapped[str] = mapped_column(Text)
    path_hash: Mapped[bytes] = mapped_column(_sha256)
    old_path: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    file_type: Mapped[str] = mapped_column(String(16), server_default=text("'file'"))
    size_bytes: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    blob_sha: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    content_sha256: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    change_status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    language: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    row_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()


class OvProjectSessionBinding(Base):
    __tablename__ = "ov_project_session_bindings"
    __table_args__ = (
        _account_fk("fk_ov_project_session_bindings_account"),
        _project_fk("fk_ov_project_session_bindings_project"),
        _module_fk("fk_ov_project_session_bindings_module"),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "session_id",
            name="uq_ov_project_session_bindings_session",
        ),
        Index(
            "ix_ov_project_session_bindings_module_owner",
            "service_name",
            "account_pk",
            "project_id",
            "module_id",
            "owner_user_id",
            "last_message_at",
        ),
        Index(
            "ix_ov_project_session_bindings_owner",
            "service_name",
            "account_pk",
            "owner_user_id",
            "updated_at",
        ),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    session_id: Mapped[str] = mapped_column(String(255))
    project_id: Mapped[str] = _project_id()
    module_id: Mapped[str] = _module_id()
    owner_user_id: Mapped[Optional[str]] = mapped_column(_identifier(255), nullable=True)
    peer_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    last_message_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)


class OvProjectSharedRegistration(Base):
    """One account-level shared knowledge root registration."""

    __tablename__ = "ov_project_shared_registrations"
    __table_args__ = (
        _account_fk("fk_ov_project_shared_registrations_account"),
        UniqueConstraint(
            "service_name",
            "account_pk",
            name="uq_ov_project_shared_registrations_account",
        ),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    uri: Mapped[str] = mapped_column(Text)
    adopted: Mapped[bool] = mapped_column(Boolean, server_default=false())
    registered_by: Mapped[Optional[str]] = mapped_column(_identifier(255), nullable=True)
    registration_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    registered_at: Mapped[datetime] = _created_at()
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class OvProjectKnowledge(Base):
    __tablename__ = "ov_project_knowledge"
    __table_args__ = (
        # project_id is the publication/managing project.  Shared rows may
        # additionally name a different owner_project_id below.
        _account_fk("fk_ov_project_knowledge_account"),
        _project_fk("fk_ov_project_knowledge_project"),
        _module_fk("fk_ov_project_knowledge_module"),
        ForeignKeyConstraint(
            ["service_name", "account_pk", "owner_project_id"],
            [
                "ov_projects.service_name",
                "ov_projects.account_pk",
                "ov_projects.project_id",
            ],
            ondelete="CASCADE",
            name="fk_ov_project_knowledge_owner_project",
        ),
        ForeignKeyConstraint(
            ["service_name", "account_pk", "owner_project_id", "owner_module_id"],
            [
                "ov_project_modules.service_name",
                "ov_project_modules.account_pk",
                "ov_project_modules.project_id",
                "ov_project_modules.module_id",
            ],
            ondelete="CASCADE",
            name="fk_ov_project_knowledge_owner_module",
        ),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "attribution_id",
            name="uq_ov_project_knowledge_attribution",
        ),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "uri_hash",
            name="uq_ov_project_knowledge_account_uri",
        ),
        Index(
            "ix_ov_project_knowledge_project_module_area",
            "service_name",
            "account_pk",
            "project_id",
            "module_id",
            "area",
        ),
        Index(
            "ix_ov_project_knowledge_owner",
            "service_name",
            "account_pk",
            "owner_project_id",
            "owner_module_id",
        ),
        Index(
            "ix_ov_project_knowledge_source_session",
            "service_name",
            "account_pk",
            "source_session_id",
        ),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    attribution_id: Mapped[str] = mapped_column(String(128))
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    uri: Mapped[str] = mapped_column(Text)
    uri_hash: Mapped[bytes] = mapped_column(_sha256)
    scope: Mapped[str] = mapped_column(String(16), server_default=text("'project'"))
    project_id: Mapped[Optional[str]] = _project_id()
    module_id: Mapped[Optional[str]] = _module_id(nullable=True)
    owner_project_id: Mapped[Optional[str]] = _project_id()
    owner_module_id: Mapped[Optional[str]] = _module_id(nullable=True)
    area: Mapped[str] = mapped_column(String(16))
    title: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    source_session_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    distill_task_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    published_by: Mapped[Optional[str]] = mapped_column(_identifier(255), nullable=True)
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    published_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)


class OvProjectDistillTask(Base):
    __tablename__ = "ov_project_distill_tasks"
    __table_args__ = (
        _account_fk("fk_ov_project_distill_tasks_account"),
        _project_fk("fk_ov_project_distill_tasks_project"),
        _module_fk("fk_ov_project_distill_tasks_module"),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "task_id",
            name="uq_ov_project_distill_tasks_task",
        ),
        UniqueConstraint(
            "service_name",
            "account_pk",
            "requester_user_id",
            "project_id",
            "idempotency_hash",
            name="uq_ov_project_distill_tasks_idempotency",
        ),
        Index(
            "ix_ov_project_distill_tasks_requester_status",
            "service_name",
            "account_pk",
            "requester_user_id",
            "status",
            "created_at",
        ),
        Index(
            "ix_ov_project_distill_tasks_project",
            "service_name",
            "account_pk",
            "project_id",
            "created_at",
        ),
        {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"},
    )

    id: Mapped[int] = _id()
    service_name: Mapped[str] = _service()
    account_pk: Mapped[int] = _account_pk()
    task_id: Mapped[str] = mapped_column(String(128))
    project_id: Mapped[str] = _project_id()
    module_id: Mapped[Optional[str]] = _module_id(nullable=True)
    requester_user_id: Mapped[str] = mapped_column(_identifier(255))
    kind: Mapped[str] = mapped_column(String(16), server_default=text("'distill'"))
    status: Mapped[str] = mapped_column(String(32), server_default=text("'queued'"))
    session_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    template_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    area: Mapped[str] = mapped_column(String(16), server_default=text("'team'"))
    instructions: Mapped[str] = mapped_column(Text)
    input_ciphertext: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    draft_ciphertext: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    progress: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result_uri: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    result_uris: Mapped[list[str]] = mapped_column(JSON, default=list)
    error_code: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    idempotency_key: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    idempotency_hash: Mapped[Optional[bytes]] = mapped_column(_sha256, nullable=True)
    task_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    revision: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    started_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)
    finished_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)
    cancelled_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(_timestamp, nullable=True)
