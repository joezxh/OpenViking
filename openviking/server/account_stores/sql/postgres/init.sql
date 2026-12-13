-- Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
-- SPDX-License-Identifier: AGPL-3.0
-- PostgreSQL Account Store, provisioned by a migration/administrator role.
-- Run once in the database used by account_store.params.database.
-- No extension is required. Runtime startup never creates or migrates tables.
BEGIN;

CREATE TABLE ov_accounts (
    account_pk BIGSERIAL PRIMARY KEY,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_id VARCHAR(255) COLLATE "C" NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    deletion_task_id VARCHAR(64),
    deletion_owner_account_id VARCHAR(255) COLLATE "C",
    deletion_owner_user_id VARCHAR(255) COLLATE "C",
    CONSTRAINT uq_ov_accounts_account_identity UNIQUE (service_name, account_id),
    CONSTRAINT uq_ov_accounts_account_service_pk UNIQUE (service_name, account_pk)
);
CREATE INDEX ix_ov_accounts_account_created ON ov_accounts (service_name, created_at, account_id);
CREATE INDEX ix_ov_accounts_account_deletion ON ov_accounts (service_name, deletion_task_id);

CREATE TABLE ov_accounts_users (
    user_pk BIGSERIAL PRIMARY KEY,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    user_id VARCHAR(255) COLLATE "C" NOT NULL,
    frozen_files TEXT,
    role VARCHAR(16) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    deletion_task_id VARCHAR(64),
    deletion_owner_account_id VARCHAR(255) COLLATE "C",
    deletion_owner_user_id VARCHAR(255) COLLATE "C",
    CONSTRAINT fk_ov_accounts_user_account FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT uq_ov_accounts_user_identity UNIQUE (service_name, account_pk, user_id),
    CONSTRAINT uq_ov_accounts_user_service_pk UNIQUE (service_name, user_pk),
    CONSTRAINT uq_ov_accounts_user_account_pk UNIQUE (service_name, account_pk, user_pk)
);
CREATE INDEX ix_ov_accounts_user_admin ON ov_accounts_users (service_name, account_pk, role);
CREATE INDEX ix_ov_accounts_user_deletion ON ov_accounts_users (service_name, deletion_task_id);
CREATE INDEX ix_ov_accounts_user_active_created
    ON ov_accounts_users (service_name, account_pk, deletion_task_id, created_at, user_pk);
CREATE INDEX ix_ov_accounts_user_role_active_created
    ON ov_accounts_users (service_name, account_pk, role, deletion_task_id, created_at, user_pk);

CREATE TABLE ov_accounts_groups (
    group_pk BIGSERIAL PRIMARY KEY,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    group_id VARCHAR(255) COLLATE "C" NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    CONSTRAINT fk_ov_accounts_group_account FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT uq_ov_accounts_group_identity UNIQUE (service_name, account_pk, group_id),
    CONSTRAINT uq_ov_accounts_group_service_pk UNIQUE (service_name, group_pk),
    CONSTRAINT uq_ov_accounts_group_account_pk UNIQUE (service_name, account_pk, group_pk)
);

CREATE TABLE ov_accounts_group_members (
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    group_pk BIGINT NOT NULL,
    user_pk BIGINT NOT NULL,
    PRIMARY KEY (service_name, account_pk, group_pk, user_pk),
    CONSTRAINT fk_ov_accounts_member_group FOREIGN KEY (service_name, account_pk, group_pk)
        REFERENCES ov_accounts_groups (service_name, account_pk, group_pk) ON DELETE CASCADE,
    CONSTRAINT fk_ov_accounts_member_user FOREIGN KEY (service_name, account_pk, user_pk)
        REFERENCES ov_accounts_users (service_name, account_pk, user_pk) ON DELETE CASCADE
);
CREATE INDEX ix_ov_accounts_member_user
    ON ov_accounts_group_members (service_name, account_pk, user_pk);

CREATE TABLE ov_accounts_credentials (
    credential_id VARCHAR(32) COLLATE "C" PRIMARY KEY,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    user_pk BIGINT NOT NULL,
    material TEXT COLLATE "C" NOT NULL,
    lookup_digest VARCHAR(64) COLLATE "C" NOT NULL,
    prefix VARCHAR(8) COLLATE "C" NOT NULL,
    revoked BOOLEAN DEFAULT false NOT NULL,
    version BIGINT DEFAULT 1 NOT NULL,
    sequence BIGINT NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    revoked_at TIMESTAMPTZ,
    active_user_pk BIGINT,
    CONSTRAINT fk_ov_accounts_credential_user FOREIGN KEY (service_name, user_pk)
        REFERENCES ov_accounts_users (service_name, user_pk) ON DELETE CASCADE,
    CONSTRAINT uq_ov_accounts_active_credential UNIQUE (service_name, active_user_pk)
);
CREATE INDEX ix_ov_accounts_credential_history
    ON ov_accounts_credentials (service_name, user_pk, revoked, sequence);
CREATE INDEX ix_ov_accounts_credential_lookup
    ON ov_accounts_credentials (service_name, lookup_digest, revoked, user_pk);

COMMIT;

-- Project control plane (same definitions as changes/0003_project_management_postgres.sql).
BEGIN;

CREATE TABLE ov_projects (
    id BIGSERIAL NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    project_id VARCHAR(64) COLLATE "C" NOT NULL,
    name VARCHAR(128) NOT NULL,
    description TEXT NOT NULL,
    status VARCHAR(16) DEFAULT 'active' NOT NULL,
    provision_mode VARCHAR(16) DEFAULT 'create' NOT NULL,
    revision BIGINT DEFAULT 1 NOT NULL,
    knowledge_root TEXT,
    default_module_id VARCHAR(128) COLLATE "C",
    git_url TEXT,
    git_branch VARCHAR(200) DEFAULT 'main' NOT NULL,
    git_commit_sha VARCHAR(64),
    git_status VARCHAR(32) DEFAULT 'not_configured' NOT NULL,
    git_last_synced_at TIMESTAMPTZ,
    git_last_error TEXT,
    git_credential_ciphertext TEXT,
    git_credential_ref VARCHAR(255),
    created_by VARCHAR(255) COLLATE "C",
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    archived_at TIMESTAMPTZ,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_projects_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT uq_ov_projects_service_account_project
        UNIQUE (service_name, account_pk, project_id)
);
CREATE INDEX ix_ov_projects_account_status
    ON ov_projects (service_name, account_pk, status);

CREATE TABLE ov_project_role_bindings (
    id BIGSERIAL NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    project_id VARCHAR(64) COLLATE "C" NOT NULL,
    role VARCHAR(16) NOT NULL,
    group_id VARCHAR(255) COLLATE "C" NOT NULL,
    revision BIGINT DEFAULT 1 NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_project_role_bindings_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_role_bindings_project
        FOREIGN KEY (service_name, account_pk, project_id)
        REFERENCES ov_projects (service_name, account_pk, project_id) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_role_bindings_group
        FOREIGN KEY (service_name, account_pk, group_id)
        REFERENCES ov_accounts_groups (service_name, account_pk, group_id) ON DELETE CASCADE,
    CONSTRAINT uq_ov_project_role_bindings_service_account_project_role
        UNIQUE (service_name, account_pk, project_id, role)
);
CREATE INDEX ix_ov_project_role_bindings_group
    ON ov_project_role_bindings (service_name, account_pk, group_id);

CREATE TABLE ov_project_modules (
    id BIGSERIAL NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    project_id VARCHAR(64) COLLATE "C" NOT NULL,
    module_id VARCHAR(128) COLLATE "C" NOT NULL,
    parent_module_id VARCHAR(128) COLLATE "C",
    name VARCHAR(128) NOT NULL,
    slug VARCHAR(128),
    path TEXT NOT NULL,
    path_hash BYTEA NOT NULL,
    description TEXT NOT NULL,
    sort_order INTEGER DEFAULT 0 NOT NULL,
    is_leaf BOOLEAN DEFAULT true NOT NULL,
    status VARCHAR(16) DEFAULT 'active' NOT NULL,
    revision BIGINT DEFAULT 1 NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    archived_at TIMESTAMPTZ,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_project_modules_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_modules_project
        FOREIGN KEY (service_name, account_pk, project_id)
        REFERENCES ov_projects (service_name, account_pk, project_id) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_modules_parent
        FOREIGN KEY (service_name, account_pk, project_id, parent_module_id)
        REFERENCES ov_project_modules (service_name, account_pk, project_id, module_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_ov_project_modules_service_account_project_module
        UNIQUE (service_name, account_pk, project_id, module_id),
    CONSTRAINT uq_ov_project_modules_service_account_project_path
        UNIQUE (service_name, account_pk, project_id, path_hash)
);
CREATE INDEX ix_ov_project_modules_parent_sort
    ON ov_project_modules
    (service_name, account_pk, project_id, parent_module_id, sort_order, module_id);

CREATE TABLE ov_project_manifest_snapshots (
    id BIGSERIAL NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    project_id VARCHAR(64) COLLATE "C" NOT NULL,
    snapshot_id VARCHAR(128) NOT NULL,
    source VARCHAR(16) NOT NULL,
    owner_user_id VARCHAR(255) COLLATE "C",
    workspace_id VARCHAR(128),
    git_root_relative TEXT,
    branch VARCHAR(200),
    commit_sha VARCHAR(64),
    head_sha VARCHAR(64),
    manifest_hash VARCHAR(128),
    dedupe_hash BYTEA,
    dirty BOOLEAN DEFAULT false NOT NULL,
    status VARCHAR(16) DEFAULT 'receiving' NOT NULL,
    file_count INTEGER DEFAULT 0 NOT NULL,
    reported_file_count INTEGER DEFAULT 0 NOT NULL,
    ignored_file_count INTEGER DEFAULT 0 NOT NULL,
    snapshot_json JSON NOT NULL,
    error_message TEXT,
    revision BIGINT DEFAULT 1 NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    completed_at TIMESTAMPTZ,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_project_manifest_snapshots_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_manifest_snapshots_project
        FOREIGN KEY (service_name, account_pk, project_id)
        REFERENCES ov_projects (service_name, account_pk, project_id) ON DELETE CASCADE,
    CONSTRAINT uq_ov_project_manifest_snapshots_scope
        UNIQUE (service_name, account_pk, project_id, snapshot_id),
    CONSTRAINT uq_ov_project_manifest_snapshots_dedupe
        UNIQUE (service_name, account_pk, project_id, dedupe_hash)
);
CREATE INDEX ix_ov_project_manifest_snapshots_created
    ON ov_project_manifest_snapshots
    (service_name, account_pk, project_id, created_at, id);
CREATE INDEX ix_ov_project_manifest_snapshots_local
    ON ov_project_manifest_snapshots
    (service_name, account_pk, project_id, source, owner_user_id, workspace_id, created_at);

CREATE TABLE ov_project_manifest_files (
    id BIGSERIAL NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    file_id VARCHAR(128) NOT NULL,
    project_id VARCHAR(64) COLLATE "C" NOT NULL,
    snapshot_id VARCHAR(128) NOT NULL,
    path TEXT NOT NULL,
    path_hash BYTEA NOT NULL,
    old_path TEXT,
    file_type VARCHAR(16) DEFAULT 'file' NOT NULL,
    size_bytes BIGINT DEFAULT 0 NOT NULL,
    blob_sha VARCHAR(128),
    content_sha256 VARCHAR(128),
    change_status VARCHAR(32),
    language VARCHAR(64),
    row_json JSON NOT NULL,
    revision BIGINT DEFAULT 1 NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_project_manifest_files_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_manifest_files_project
        FOREIGN KEY (service_name, account_pk, project_id)
        REFERENCES ov_projects (service_name, account_pk, project_id) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_manifest_files_snapshot
        FOREIGN KEY (service_name, account_pk, project_id, snapshot_id)
        REFERENCES ov_project_manifest_snapshots
            (service_name, account_pk, project_id, snapshot_id) ON DELETE CASCADE,
    CONSTRAINT uq_ov_project_manifest_files_snapshot_path
        UNIQUE (service_name, account_pk, project_id, snapshot_id, path_hash)
);
CREATE INDEX ix_ov_project_manifest_files_path
    ON ov_project_manifest_files
    (service_name, account_pk, project_id, snapshot_id, path_hash);

CREATE TABLE ov_project_session_bindings (
    id BIGSERIAL NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    session_id VARCHAR(255) NOT NULL,
    project_id VARCHAR(64) COLLATE "C" NOT NULL,
    module_id VARCHAR(128) COLLATE "C" NOT NULL,
    owner_user_id VARCHAR(255) COLLATE "C",
    peer_id VARCHAR(255),
    revision BIGINT NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    last_message_at TIMESTAMPTZ,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_project_session_bindings_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_session_bindings_project
        FOREIGN KEY (service_name, account_pk, project_id)
        REFERENCES ov_projects (service_name, account_pk, project_id) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_session_bindings_module
        FOREIGN KEY (service_name, account_pk, project_id, module_id)
        REFERENCES ov_project_modules (service_name, account_pk, project_id, module_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_ov_project_session_bindings_session
        UNIQUE (service_name, account_pk, session_id)
);
CREATE INDEX ix_ov_project_session_bindings_module_owner
    ON ov_project_session_bindings
    (service_name, account_pk, project_id, module_id, owner_user_id, last_message_at);
CREATE INDEX ix_ov_project_session_bindings_owner
    ON ov_project_session_bindings
    (service_name, account_pk, owner_user_id, updated_at);

CREATE TABLE ov_project_shared_registrations (
    id BIGSERIAL NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    uri TEXT NOT NULL,
    adopted BOOLEAN DEFAULT false NOT NULL,
    registered_by VARCHAR(255) COLLATE "C",
    registration_json JSON NOT NULL,
    revision BIGINT DEFAULT 1 NOT NULL,
    registered_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_project_shared_registrations_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT uq_ov_project_shared_registrations_account
        UNIQUE (service_name, account_pk)
);

CREATE TABLE ov_project_knowledge (
    id BIGSERIAL NOT NULL,
    attribution_id VARCHAR(128) NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    uri TEXT NOT NULL,
    uri_hash BYTEA NOT NULL,
    scope VARCHAR(16) DEFAULT 'project' NOT NULL,
    project_id VARCHAR(64) COLLATE "C",
    module_id VARCHAR(128) COLLATE "C",
    owner_project_id VARCHAR(64) COLLATE "C",
    owner_module_id VARCHAR(128) COLLATE "C",
    area VARCHAR(16) NOT NULL,
    title VARCHAR(512),
    tags JSON NOT NULL,
    source_session_id VARCHAR(255),
    distill_task_id VARCHAR(128),
    published_by VARCHAR(255) COLLATE "C",
    revision BIGINT DEFAULT 1 NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    published_at TIMESTAMPTZ,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_project_knowledge_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_knowledge_project
        FOREIGN KEY (service_name, account_pk, project_id)
        REFERENCES ov_projects (service_name, account_pk, project_id) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_knowledge_module
        FOREIGN KEY (service_name, account_pk, project_id, module_id)
        REFERENCES ov_project_modules (service_name, account_pk, project_id, module_id)
        ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_knowledge_owner_project
        FOREIGN KEY (service_name, account_pk, owner_project_id)
        REFERENCES ov_projects (service_name, account_pk, project_id) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_knowledge_owner_module
        FOREIGN KEY (service_name, account_pk, owner_project_id, owner_module_id)
        REFERENCES ov_project_modules (service_name, account_pk, project_id, module_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_ov_project_knowledge_attribution
        UNIQUE (service_name, account_pk, attribution_id),
    CONSTRAINT uq_ov_project_knowledge_account_uri
        UNIQUE (service_name, account_pk, uri_hash)
);
CREATE INDEX ix_ov_project_knowledge_project_module_area
    ON ov_project_knowledge (service_name, account_pk, project_id, module_id, area);
CREATE INDEX ix_ov_project_knowledge_owner
    ON ov_project_knowledge (service_name, account_pk, owner_project_id, owner_module_id);
CREATE INDEX ix_ov_project_knowledge_source_session
    ON ov_project_knowledge (service_name, account_pk, source_session_id);

CREATE TABLE ov_project_distill_tasks (
    id BIGSERIAL NOT NULL,
    service_name VARCHAR(255) COLLATE "C" NOT NULL,
    account_pk BIGINT NOT NULL,
    task_id VARCHAR(128) NOT NULL,
    project_id VARCHAR(64) COLLATE "C" NOT NULL,
    module_id VARCHAR(128) COLLATE "C",
    requester_user_id VARCHAR(255) COLLATE "C" NOT NULL,
    kind VARCHAR(16) DEFAULT 'distill' NOT NULL,
    status VARCHAR(32) DEFAULT 'queued' NOT NULL,
    session_ids JSON NOT NULL,
    template_id VARCHAR(128),
    area VARCHAR(16) DEFAULT 'team' NOT NULL,
    instructions TEXT NOT NULL,
    input_ciphertext TEXT,
    draft_ciphertext TEXT,
    candidates JSON NOT NULL,
    progress JSON NOT NULL,
    result_uri TEXT,
    result_uris JSON NOT NULL,
    error_code VARCHAR(128),
    error_message TEXT,
    idempotency_key VARCHAR(255),
    idempotency_hash BYTEA,
    task_json JSON NOT NULL,
    revision BIGINT DEFAULT 1 NOT NULL,
    created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP(6) NOT NULL,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    cancelled_at TIMESTAMPTZ,
    published_at TIMESTAMPTZ,
    PRIMARY KEY (id),
    CONSTRAINT fk_ov_project_distill_tasks_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES ov_accounts (service_name, account_pk) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_distill_tasks_project
        FOREIGN KEY (service_name, account_pk, project_id)
        REFERENCES ov_projects (service_name, account_pk, project_id) ON DELETE CASCADE,
    CONSTRAINT fk_ov_project_distill_tasks_module
        FOREIGN KEY (service_name, account_pk, project_id, module_id)
        REFERENCES ov_project_modules (service_name, account_pk, project_id, module_id)
        ON DELETE CASCADE,
    CONSTRAINT uq_ov_project_distill_tasks_task
        UNIQUE (service_name, account_pk, task_id),
    CONSTRAINT uq_ov_project_distill_tasks_idempotency
        UNIQUE (service_name, account_pk, requester_user_id, project_id, idempotency_hash)
);
CREATE INDEX ix_ov_project_distill_tasks_requester_status
    ON ov_project_distill_tasks
    (service_name, account_pk, requester_user_id, status, created_at);
CREATE INDEX ix_ov_project_distill_tasks_project
    ON ov_project_distill_tasks (service_name, account_pk, project_id, created_at);

COMMIT;
