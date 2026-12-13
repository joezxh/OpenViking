-- OpenViking MySQL account store initial schema.
-- Execute manually before starting a MySQL account-store deployment.
-- Table names are fixed and service_name isolates OpenViking deployments.

CREATE TABLE `ov_accounts` (
    account_pk BIGINT NOT NULL AUTO_INCREMENT,
    service_name VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    account_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    deletion_task_id VARCHAR(64) NULL,
    deletion_owner_account_id VARCHAR(255) COLLATE utf8mb4_bin NULL,
    deletion_owner_user_id VARCHAR(255) COLLATE utf8mb4_bin NULL,
    PRIMARY KEY (account_pk),
    CONSTRAINT uq_ov_accounts_account_identity UNIQUE (service_name, account_id),
    CONSTRAINT uq_ov_accounts_account_service_pk UNIQUE (service_name, account_pk),
    INDEX ix_ov_accounts_account_deletion (service_name, deletion_task_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_accounts_users` (
    user_pk BIGINT NOT NULL AUTO_INCREMENT,
    service_name VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    account_pk BIGINT NOT NULL,
    user_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    frozen_files TEXT NULL,
    `role` VARCHAR(16) NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    deletion_task_id VARCHAR(64) NULL,
    deletion_owner_account_id VARCHAR(255) COLLATE utf8mb4_bin NULL,
    deletion_owner_user_id VARCHAR(255) COLLATE utf8mb4_bin NULL,
    PRIMARY KEY (user_pk),
    CONSTRAINT fk_ov_accounts_user_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES `ov_accounts` (service_name, account_pk)
        ON DELETE CASCADE,
    CONSTRAINT uq_ov_accounts_user_identity
        UNIQUE (service_name, account_pk, user_id),
    CONSTRAINT uq_ov_accounts_user_service_pk UNIQUE (service_name, user_pk),
    CONSTRAINT uq_ov_accounts_user_account_pk
        UNIQUE (service_name, account_pk, user_pk),
    INDEX ix_ov_accounts_user_admin (service_name, account_pk, `role`),
    INDEX ix_ov_accounts_user_deletion (service_name, deletion_task_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_accounts_groups` (
    group_pk BIGINT NOT NULL AUTO_INCREMENT,
    service_name VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    account_pk BIGINT NOT NULL,
    group_id VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (group_pk),
    CONSTRAINT fk_ov_accounts_group_account
        FOREIGN KEY (service_name, account_pk)
        REFERENCES `ov_accounts` (service_name, account_pk)
        ON DELETE CASCADE,
    CONSTRAINT uq_ov_accounts_group_identity
        UNIQUE (service_name, account_pk, group_id),
    CONSTRAINT uq_ov_accounts_group_service_pk UNIQUE (service_name, group_pk),
    CONSTRAINT uq_ov_accounts_group_account_pk
        UNIQUE (service_name, account_pk, group_pk)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_accounts_group_members` (
    service_name VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    account_pk BIGINT NOT NULL,
    group_pk BIGINT NOT NULL,
    user_pk BIGINT NOT NULL,
    PRIMARY KEY (service_name, account_pk, group_pk, user_pk),
    CONSTRAINT fk_ov_accounts_member_group
        FOREIGN KEY (service_name, account_pk, group_pk)
        REFERENCES `ov_accounts_groups` (service_name, account_pk, group_pk)
        ON DELETE CASCADE,
    CONSTRAINT fk_ov_accounts_member_user
        FOREIGN KEY (service_name, account_pk, user_pk)
        REFERENCES `ov_accounts_users` (service_name, account_pk, user_pk)
        ON DELETE CASCADE,
    INDEX ix_ov_accounts_member_user (service_name, account_pk, user_pk)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_accounts_credentials` (
    credential_id VARCHAR(32) COLLATE ascii_bin NOT NULL,
    service_name VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    user_pk BIGINT NOT NULL,
    material TEXT COLLATE ascii_bin NOT NULL,
    lookup_digest VARCHAR(64) COLLATE ascii_bin NOT NULL,
    prefix VARCHAR(8) COLLATE ascii_bin NOT NULL,
    revoked BOOLEAN NOT NULL DEFAULT 0,
    version BIGINT NOT NULL DEFAULT 1,
    sequence BIGINT NOT NULL,
    created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    revoked_at DATETIME(6) NULL,
    active_user_pk BIGINT NULL,
    PRIMARY KEY (credential_id),
    CONSTRAINT fk_ov_accounts_credential_user
        FOREIGN KEY (service_name, user_pk)
        REFERENCES `ov_accounts_users` (service_name, user_pk)
        ON DELETE CASCADE,
    CONSTRAINT uq_ov_accounts_active_credential
        UNIQUE (service_name, active_user_pk),
    INDEX ix_ov_accounts_credential_lookup
        (service_name, lookup_digest, revoked, user_pk),
    INDEX ix_ov_accounts_credential_history
        (service_name, user_pk, revoked, sequence)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Project control plane (same definitions as changes/0003_project_management.sql).
CREATE TABLE `ov_projects` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `project_id` VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    `name` VARCHAR(128) NOT NULL,
    `description` TEXT NOT NULL,
    `status` VARCHAR(16) NOT NULL DEFAULT 'active',
    `provision_mode` VARCHAR(16) NOT NULL DEFAULT 'create',
    `revision` BIGINT NOT NULL DEFAULT 1,
    `knowledge_root` TEXT NULL,
    `default_module_id` VARCHAR(128) COLLATE utf8mb4_bin NULL,
    `git_url` TEXT NULL,
    `git_branch` VARCHAR(200) NOT NULL DEFAULT 'main',
    `git_commit_sha` VARCHAR(64) NULL,
    `git_status` VARCHAR(32) NOT NULL DEFAULT 'not_configured',
    `git_last_synced_at` DATETIME(6) NULL,
    `git_last_error` TEXT NULL,
    `git_credential_ciphertext` TEXT NULL,
    `git_credential_ref` VARCHAR(255) NULL,
    `created_by` VARCHAR(255) COLLATE utf8mb4_bin NULL,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `archived_at` DATETIME(6) NULL,
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_projects_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `uq_ov_projects_service_account_project`
        UNIQUE (`service_name`, `account_pk`, `project_id`),
    INDEX `ix_ov_projects_account_status` (`service_name`, `account_pk`, `status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_project_role_bindings` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `project_id` VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    `role` VARCHAR(16) NOT NULL,
    `group_id` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `revision` BIGINT NOT NULL DEFAULT 1,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_project_role_bindings_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_role_bindings_project`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`)
        REFERENCES `ov_projects` (`service_name`, `account_pk`, `project_id`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_role_bindings_group`
        FOREIGN KEY (`service_name`, `account_pk`, `group_id`)
        REFERENCES `ov_accounts_groups` (`service_name`, `account_pk`, `group_id`) ON DELETE CASCADE,
    CONSTRAINT `uq_ov_project_role_bindings_service_account_project_role`
        UNIQUE (`service_name`, `account_pk`, `project_id`, `role`),
    INDEX `ix_ov_project_role_bindings_group` (`service_name`, `account_pk`, `group_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_project_modules` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `project_id` VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    `module_id` VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
    `parent_module_id` VARCHAR(128) COLLATE utf8mb4_bin NULL,
    `name` VARCHAR(128) NOT NULL,
    `slug` VARCHAR(128) NULL,
    `path` TEXT NOT NULL,
    `path_hash` BINARY(32) NOT NULL,
    `description` TEXT NOT NULL,
    `sort_order` INT NOT NULL DEFAULT 0,
    `is_leaf` BOOLEAN NOT NULL DEFAULT true,
    `status` VARCHAR(16) NOT NULL DEFAULT 'active',
    `revision` BIGINT NOT NULL DEFAULT 1,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `archived_at` DATETIME(6) NULL,
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_project_modules_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_modules_project`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`)
        REFERENCES `ov_projects` (`service_name`, `account_pk`, `project_id`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_modules_parent`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`, `parent_module_id`)
        REFERENCES `ov_project_modules` (`service_name`, `account_pk`, `project_id`, `module_id`)
        ON DELETE CASCADE,
    CONSTRAINT `uq_ov_project_modules_service_account_project_module`
        UNIQUE (`service_name`, `account_pk`, `project_id`, `module_id`),
    CONSTRAINT `uq_ov_project_modules_service_account_project_path`
        UNIQUE (`service_name`, `account_pk`, `project_id`, `path_hash`),
    INDEX `ix_ov_project_modules_parent_sort`
        (`service_name`, `account_pk`, `project_id`, `parent_module_id`, `sort_order`, `module_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_project_manifest_snapshots` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `project_id` VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    `snapshot_id` VARCHAR(128) NOT NULL,
    `source` VARCHAR(16) NOT NULL,
    `owner_user_id` VARCHAR(255) COLLATE utf8mb4_bin NULL,
    `workspace_id` VARCHAR(128) NULL,
    `git_root_relative` TEXT NULL,
    `branch` VARCHAR(200) NULL,
    `commit_sha` VARCHAR(64) NULL,
    `head_sha` VARCHAR(64) NULL,
    `manifest_hash` VARCHAR(128) NULL,
    `dedupe_hash` BINARY(32) NULL,
    `dirty` BOOLEAN NOT NULL DEFAULT false,
    `status` VARCHAR(16) NOT NULL DEFAULT 'receiving',
    `file_count` INT NOT NULL DEFAULT 0,
    `reported_file_count` INT NOT NULL DEFAULT 0,
    `ignored_file_count` INT NOT NULL DEFAULT 0,
    `snapshot_json` JSON NOT NULL,
    `error_message` TEXT NULL,
    `revision` BIGINT NOT NULL DEFAULT 1,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `completed_at` DATETIME(6) NULL,
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_project_manifest_snapshots_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_manifest_snapshots_project`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`)
        REFERENCES `ov_projects` (`service_name`, `account_pk`, `project_id`) ON DELETE CASCADE,
    CONSTRAINT `uq_ov_project_manifest_snapshots_scope`
        UNIQUE (`service_name`, `account_pk`, `project_id`, `snapshot_id`),
    CONSTRAINT `uq_ov_project_manifest_snapshots_dedupe`
        UNIQUE (`service_name`, `account_pk`, `project_id`, `dedupe_hash`),
    INDEX `ix_ov_project_manifest_snapshots_created`
        (`service_name`, `account_pk`, `project_id`, `created_at`, `id`),
    INDEX `ix_ov_project_manifest_snapshots_local`
        (`service_name`, `account_pk`, `project_id`, `source`, `owner_user_id`,
         `workspace_id`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_project_manifest_files` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `file_id` VARCHAR(128) NOT NULL,
    `project_id` VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    `snapshot_id` VARCHAR(128) NOT NULL,
    `path` TEXT NOT NULL,
    `path_hash` BINARY(32) NOT NULL,
    `old_path` TEXT NULL,
    `file_type` VARCHAR(16) NOT NULL DEFAULT 'file',
    `size_bytes` BIGINT NOT NULL DEFAULT 0,
    `blob_sha` VARCHAR(128) NULL,
    `content_sha256` VARCHAR(128) NULL,
    `change_status` VARCHAR(32) NULL,
    `language` VARCHAR(64) NULL,
    `row_json` JSON NOT NULL,
    `revision` BIGINT NOT NULL DEFAULT 1,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_project_manifest_files_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_manifest_files_project`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`)
        REFERENCES `ov_projects` (`service_name`, `account_pk`, `project_id`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_manifest_files_snapshot`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`, `snapshot_id`)
        REFERENCES `ov_project_manifest_snapshots`
            (`service_name`, `account_pk`, `project_id`, `snapshot_id`) ON DELETE CASCADE,
    CONSTRAINT `uq_ov_project_manifest_files_snapshot_path`
        UNIQUE (`service_name`, `account_pk`, `project_id`, `snapshot_id`, `path_hash`),
    INDEX `ix_ov_project_manifest_files_path`
        (`service_name`, `account_pk`, `project_id`, `snapshot_id`, `path_hash`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_project_session_bindings` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `session_id` VARCHAR(255) NOT NULL,
    `project_id` VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    `module_id` VARCHAR(128) COLLATE utf8mb4_bin NOT NULL,
    `owner_user_id` VARCHAR(255) COLLATE utf8mb4_bin NULL,
    `peer_id` VARCHAR(255) NULL,
    `revision` BIGINT NOT NULL DEFAULT 1,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `last_message_at` DATETIME(6) NULL,
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_project_session_bindings_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_session_bindings_project`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`)
        REFERENCES `ov_projects` (`service_name`, `account_pk`, `project_id`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_session_bindings_module`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`, `module_id`)
        REFERENCES `ov_project_modules` (`service_name`, `account_pk`, `project_id`, `module_id`)
        ON DELETE CASCADE,
    CONSTRAINT `uq_ov_project_session_bindings_session`
        UNIQUE (`service_name`, `account_pk`, `session_id`),
    INDEX `ix_ov_project_session_bindings_module_owner`
        (`service_name`, `account_pk`, `project_id`, `module_id`, `owner_user_id`,
         `last_message_at`),
    INDEX `ix_ov_project_session_bindings_owner`
        (`service_name`, `account_pk`, `owner_user_id`, `updated_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_project_shared_registrations` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `uri` TEXT NOT NULL,
    `adopted` BOOLEAN NOT NULL DEFAULT false,
    `registered_by` VARCHAR(255) COLLATE utf8mb4_bin NULL,
    `registration_json` JSON NOT NULL,
    `revision` BIGINT NOT NULL DEFAULT 1,
    `registered_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_project_shared_registrations_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `uq_ov_project_shared_registrations_account`
        UNIQUE (`service_name`, `account_pk`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_project_knowledge` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `attribution_id` VARCHAR(128) NOT NULL,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `uri` TEXT NOT NULL,
    `uri_hash` BINARY(32) NOT NULL,
    `scope` VARCHAR(16) NOT NULL DEFAULT 'project',
    `project_id` VARCHAR(64) COLLATE utf8mb4_bin NULL,
    `module_id` VARCHAR(128) COLLATE utf8mb4_bin NULL,
    `owner_project_id` VARCHAR(64) COLLATE utf8mb4_bin NULL,
    `owner_module_id` VARCHAR(128) COLLATE utf8mb4_bin NULL,
    `area` VARCHAR(16) NOT NULL,
    `title` VARCHAR(512) NULL,
    `tags` JSON NOT NULL,
    `source_session_id` VARCHAR(255) NULL,
    `distill_task_id` VARCHAR(128) NULL,
    `published_by` VARCHAR(255) COLLATE utf8mb4_bin NULL,
    `revision` BIGINT NOT NULL DEFAULT 1,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `published_at` DATETIME(6) NULL,
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_project_knowledge_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_knowledge_project`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`)
        REFERENCES `ov_projects` (`service_name`, `account_pk`, `project_id`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_knowledge_module`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`, `module_id`)
        REFERENCES `ov_project_modules` (`service_name`, `account_pk`, `project_id`, `module_id`)
        ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_knowledge_owner_project`
        FOREIGN KEY (`service_name`, `account_pk`, `owner_project_id`)
        REFERENCES `ov_projects` (`service_name`, `account_pk`, `project_id`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_knowledge_owner_module`
        FOREIGN KEY (`service_name`, `account_pk`, `owner_project_id`, `owner_module_id`)
        REFERENCES `ov_project_modules` (`service_name`, `account_pk`, `project_id`, `module_id`)
        ON DELETE CASCADE,
    CONSTRAINT `uq_ov_project_knowledge_attribution`
        UNIQUE (`service_name`, `account_pk`, `attribution_id`),
    CONSTRAINT `uq_ov_project_knowledge_account_uri`
        UNIQUE (`service_name`, `account_pk`, `uri_hash`),
    INDEX `ix_ov_project_knowledge_project_module_area`
        (`service_name`, `account_pk`, `project_id`, `module_id`, `area`),
    INDEX `ix_ov_project_knowledge_owner`
        (`service_name`, `account_pk`, `owner_project_id`, `owner_module_id`),
    INDEX `ix_ov_project_knowledge_source_session`
        (`service_name`, `account_pk`, `source_session_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE `ov_project_distill_tasks` (
    `id` BIGINT NOT NULL AUTO_INCREMENT,
    `service_name` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `account_pk` BIGINT NOT NULL,
    `task_id` VARCHAR(128) NOT NULL,
    `project_id` VARCHAR(64) COLLATE utf8mb4_bin NOT NULL,
    `module_id` VARCHAR(128) COLLATE utf8mb4_bin NULL,
    `requester_user_id` VARCHAR(255) COLLATE utf8mb4_bin NOT NULL,
    `kind` VARCHAR(16) NOT NULL DEFAULT 'distill',
    `status` VARCHAR(32) NOT NULL DEFAULT 'queued',
    `session_ids` JSON NOT NULL,
    `template_id` VARCHAR(128) NULL,
    `area` VARCHAR(16) NOT NULL DEFAULT 'team',
    `instructions` TEXT NOT NULL,
    `input_ciphertext` TEXT NULL,
    `draft_ciphertext` TEXT NULL,
    `candidates` JSON NOT NULL,
    `progress` JSON NOT NULL,
    `result_uri` TEXT NULL,
    `result_uris` JSON NOT NULL,
    `error_code` VARCHAR(128) NULL,
    `error_message` TEXT NULL,
    `idempotency_key` VARCHAR(255) NULL,
    `idempotency_hash` BINARY(32) NULL,
    `task_json` JSON NOT NULL,
    `revision` BIGINT NOT NULL DEFAULT 1,
    `created_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `updated_at` DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    `started_at` DATETIME(6) NULL,
    `finished_at` DATETIME(6) NULL,
    `cancelled_at` DATETIME(6) NULL,
    `published_at` DATETIME(6) NULL,
    PRIMARY KEY (`id`),
    CONSTRAINT `fk_ov_project_distill_tasks_account`
        FOREIGN KEY (`service_name`, `account_pk`)
        REFERENCES `ov_accounts` (`service_name`, `account_pk`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_distill_tasks_project`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`)
        REFERENCES `ov_projects` (`service_name`, `account_pk`, `project_id`) ON DELETE CASCADE,
    CONSTRAINT `fk_ov_project_distill_tasks_module`
        FOREIGN KEY (`service_name`, `account_pk`, `project_id`, `module_id`)
        REFERENCES `ov_project_modules` (`service_name`, `account_pk`, `project_id`, `module_id`)
        ON DELETE CASCADE,
    CONSTRAINT `uq_ov_project_distill_tasks_task`
        UNIQUE (`service_name`, `account_pk`, `task_id`),
    CONSTRAINT `uq_ov_project_distill_tasks_idempotency`
        UNIQUE (`service_name`, `account_pk`, `requester_user_id`, `project_id`,
                `idempotency_hash`),
    INDEX `ix_ov_project_distill_tasks_requester_status`
        (`service_name`, `account_pk`, `requester_user_id`, `status`, `created_at`),
    INDEX `ix_ov_project_distill_tasks_project`
        (`service_name`, `account_pk`, `project_id`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
