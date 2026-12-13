-- OpenViking project control-plane schema, PostgreSQL 13+.
-- 0003 一次性有序迁移，执行前备份；不要在应用启动时自动执行。
-- 只新增项目控制面表，不修改既有账户表或账户数据。
-- 执行前由迁移工具检查同 schema 中的同名表/对象；失败后修复失败语句，
-- 再按该脚本提示从失败位置继续，不要盲目删除已有对象。
-- path_hash / uri_hash / idempotency_hash 使用 decode(encode(digest, 'hex'), 'hex')
-- 对应的原始 SHA-256 32 字节；应用写入 bytes，不写 hex 文本。
-- 本脚本不依赖 pgcrypto，也不要求安装扩展。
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
