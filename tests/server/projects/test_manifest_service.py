# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Tests for metadata-only project manifest validation and uploads."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openviking.server.projects.manifest_service import (
    ManifestBatchTooLargeError,
    ManifestHashMismatchError,
    ManifestPathError,
    ManifestService,
    ManifestTooLargeError,
    ManifestUploadConflictError,
    ManifestUploadNotFoundError,
    ManifestValidationError,
    compute_manifest_hash,
    is_ignored_manifest_path,
    normalize_manifest_path,
)

HEAD = "0123456789abcdef0123456789abcdef01234567"
WORKSPACE = "w" * 64


def _file(path: str, **overrides):
    value = {
        "path": path,
        "type": "file",
        "size": 10,
        "blob_sha": None,
        "content_sha256": None,
        "status": "modified",
        "language": None,
    }
    value.update(overrides)
    return value


def _payload(files, **overrides):
    value = {
        "workspace_id": WORKSPACE,
        "git_root_relative": ".",
        "branch": "feature/project-module",
        "head_sha": HEAD,
        "dirty": True,
        "manifest_hash": compute_manifest_hash(files),
        "files": files,
    }
    value.update(overrides)
    return value


class MemoryManifestStore:
    def __init__(self) -> None:
        self.snapshots: dict[str, dict] = {}
        self.files: dict[str, list[dict]] = {}
        self.prunes: list[dict] = []
        self.failures: list[tuple[str, str]] = []

    def _matches(self, snapshot: dict, filters: dict) -> bool:
        for key, expected in filters.items():
            if snapshot.get(key) != expected:
                return False
        return True

    async def find_snapshot(self, account_id, project_id, **filters):
        for snapshot in self.snapshots.values():
            if (
                snapshot["account_id"] == account_id
                and snapshot["project_id"] == project_id
                and self._matches(snapshot, filters)
            ):
                return snapshot
        return None

    async def get_snapshot(self, account_id, project_id, snapshot_id):
        snapshot = self.snapshots.get(snapshot_id)
        if (
            snapshot is None
            or snapshot["account_id"] != account_id
            or snapshot["project_id"] != project_id
        ):
            return None
        return snapshot

    async def create_snapshot(self, account_id, project_id, snapshot, files=()):
        stored = {**snapshot, "account_id": account_id, "project_id": project_id}
        self.snapshots[snapshot["snapshot_id"]] = stored
        self.files.setdefault(snapshot["snapshot_id"], [])
        self.files[snapshot["snapshot_id"]].extend(dict(item) for item in files)
        return stored

    async def complete_snapshot(self, account_id, project_id, snapshot_id, snapshot, files):
        assert snapshot_id in self.snapshots
        stored = {**snapshot, "account_id": account_id, "project_id": project_id}
        self.snapshots[snapshot_id] = stored
        self.files[snapshot_id] = [dict(item) for item in files]
        return stored

    async def fail_snapshot(self, account_id, project_id, snapshot_id, error):
        self.failures.append((snapshot_id, error))
        self.snapshots[snapshot_id]["status"] = "failed"
        self.snapshots[snapshot_id]["error_message"] = error

    async def prune_snapshots(self, account_id, project_id, **filters):
        self.prunes.append({"account_id": account_id, "project_id": project_id, **filters})


def _service(tmp_path: Path, store=None, **kwargs) -> ManifestService:
    options = {
        "temp_root": tmp_path / "tmp",
        "clock": lambda: 1_700_000_000.0,
    }
    options.update(kwargs)
    return ManifestService(store or MemoryManifestStore(), **options)


def test_path_normalization_is_posix_and_rejects_escape():
    assert normalize_manifest_path("src\\api\\./routes.py") == "src/api/routes.py"
    assert normalize_manifest_path("src/api/") == "src/api"
    for raw in (
        "/src/api",
        "../.env",
        "src/../../etc/passwd",
        "C:/Windows/win.ini",
        "\\\\server\\share\\file",
        "src/a/../../b",
        "a/\x00b",
        "a" * 1025,
        "dir/file:stream",
    ):
        with pytest.raises(ManifestPathError):
            normalize_manifest_path(raw)


@pytest.mark.parametrize(
    "path",
    [
        ".git/config",
        "src/../.git/config",
        "node_modules/pkg/index.js",
        "packages/app/node_modules/x.js",
        "dist/bundle.js",
        "src/__pycache__/a.pyc",
        ".env",
        "config/.env.production",
        "certs/server.pem",
        "keys/id_ed25519",
        ".openviking/credentials.json",
        ".claude/settings.local.json",
        "examples/config.local.json",
    ],
)
def test_sensitive_and_generated_paths_are_ignored(path):
    if ".." in path:
        with pytest.raises(ManifestPathError):
            is_ignored_manifest_path(path)
    else:
        assert is_ignored_manifest_path(path)


def test_custom_ignore_patterns_cannot_negate_mandatory_rules():
    assert is_ignored_manifest_path("generated/api.ts", ("generated/",))
    assert is_ignored_manifest_path("src/generated/api.ts", ("generated",))
    assert not is_ignored_manifest_path("src/api/routes.py", ("generated/",))
    with pytest.raises(ManifestValidationError):
        is_ignored_manifest_path("src/api.py", ("!src/api.py",))


def test_canonical_hash_is_order_independent_but_content_sensitive():
    first = [_file("b.py", size=2), _file("a.py", size=1)]
    second = [_file("a.py", size=1), _file("b.py", size=2)]
    assert compute_manifest_hash(first) == compute_manifest_hash(second)
    assert compute_manifest_hash(first) != compute_manifest_hash(
        [_file("a.py", size=999), _file("b.py", size=2)]
    )
    assert compute_manifest_hash(first).startswith(tuple("0123456789abcdef"))
    assert len(compute_manifest_hash(first)) == 64


@pytest.mark.asyncio(loop_scope="function")
async def test_direct_snapshot_filters_ignored_files_and_is_idempotent_per_user(tmp_path):
    store = MemoryManifestStore()
    service = _service(tmp_path, store)
    files = [
        _file("src/api.py"),
        _file(".env", status="modified"),
        _file("untracked.log", status="untracked"),
    ]
    payload = _payload(files)
    result = await service.submit_local_manifest("acct", "p1", "alice", payload)
    assert not result.idempotent
    assert [item.path for item in result.files] == ["src/api.py"]
    assert result.snapshot["file_count"] == 1
    assert result.snapshot["reported_file_count"] == 3
    assert result.snapshot["ignored_file_count"] == 2
    assert result.snapshot["owner_user_id"] == "alice"
    assert result.snapshot["commit_sha"] == HEAD
    assert result.snapshot_id.startswith("mfs_")

    again = await service.submit_local_manifest("acct", "p1", "alice", payload)
    assert again.idempotent
    assert again.snapshot_id == result.snapshot_id
    assert len(store.snapshots) == 1

    bob = await service.submit_local_manifest("acct", "p1", "bob", payload)
    assert not bob.idempotent
    assert bob.snapshot_id != result.snapshot_id
    assert {item["owner_user_id"] for item in store.snapshots.values()} == {"alice", "bob"}
    assert all(prune["keep"] == 5 for prune in store.prunes)


@pytest.mark.asyncio(loop_scope="function")
async def test_include_untracked_opt_in_and_workspace_isolation(tmp_path):
    store = MemoryManifestStore()
    service = _service(tmp_path, store)
    files = [_file("new.log", status="untracked")]
    first = await service.submit_local_manifest("acct", "p1", "alice", _payload(files))
    assert first.files == ()
    second = await service.submit_local_manifest(
        "acct",
        "p1",
        "alice",
        _payload(files, include_untracked=True, head_sha="a" * 40),
    )
    assert [item.path for item in second.files] == ["new.log"]
    other_workspace = await service.submit_local_manifest(
        "acct",
        "p1",
        "alice",
        _payload(files, include_untracked=True, workspace_id="w" * 63 + "x"),
    )
    assert other_workspace.snapshot["workspace_id"] != first.snapshot["workspace_id"]


@pytest.mark.asyncio(loop_scope="function")
async def test_hash_mismatch_and_duplicate_normalized_paths_are_rejected(tmp_path):
    service = _service(tmp_path)
    files = [_file("src/a.py")]
    bad = _payload(files, manifest_hash="0" * 64)
    with pytest.raises(ManifestHashMismatchError):
        await service.submit_local_manifest("acct", "p1", "alice", bad)
    with pytest.raises(ManifestValidationError, match="Duplicate"):
        await service.submit_local_manifest(
            "acct",
            "p1",
            "alice",
            _payload([_file("src/a.py"), _file("src\\a.py")]),
        )


@pytest.mark.asyncio(loop_scope="function")
async def test_direct_request_limits_and_long_path_are_distinct(tmp_path):
    service = _service(tmp_path, max_files_per_request=2, max_files_per_snapshot=3)
    files = [_file(f"src/{index}.py") for index in range(3)]
    with pytest.raises(ManifestBatchTooLargeError) as batch:
        await service.submit_local_manifest("acct", "p1", "alice", _payload(files))
    assert batch.value.status_code == 413

    service = _service(tmp_path, max_files_per_request=10, max_files_per_snapshot=2)
    with pytest.raises(ManifestTooLargeError) as too_large:
        await service.submit_local_manifest(
            "acct",
            "p1",
            "alice",
            _payload([_file(f"src/{index}.py") for index in range(3)]),
        )
    assert too_large.value.code == "MANIFEST_TOO_LARGE"
    assert too_large.value.status_code == 412

    service = _service(tmp_path, max_path_length=20)
    with pytest.raises(ManifestPathError):
        await service.submit_local_manifest("acct", "p1", "alice", _payload([_file("a" * 21)]))


@pytest.mark.asyncio(loop_scope="function")
async def test_default_snapshot_limit_is_5000_without_allocating_rows(tmp_path):
    service = _service(tmp_path)
    files = [_file(f"f{index}.py") for index in range(5001)]
    payload = {
        "workspace_id": WORKSPACE,
        "head_sha": HEAD,
        "manifest_hash": "0" * 64,
        "files": files,
    }
    with pytest.raises(ManifestTooLargeError):
        await service.submit_local_manifest("acct", "p1", "alice", payload)


@pytest.mark.asyncio(loop_scope="function")
async def test_chunked_upload_orders_parts_verifies_hash_and_is_user_scoped(tmp_path):
    store = MemoryManifestStore()
    service = _service(tmp_path, store, max_part_bytes=1024 * 1024)
    files = [_file("b.py"), _file("a.py"), _file(".env")]
    payload = _payload(files)
    upload = await service.create_upload("acct", "p1", "alice", payload)
    assert upload.status == "receiving"
    assert store.snapshots[upload.snapshot_id]["status"] == "receiving"

    document = json.dumps({"files": files}, ensure_ascii=False).encode()
    split = len(document) // 2
    await service.upload_part("acct", "p1", "alice", upload.upload_id, 2, document[split:])
    state = await service.upload_part("acct", "p1", "alice", upload.upload_id, 1, document[:split])
    assert state.part_count == 2

    with pytest.raises(ManifestUploadNotFoundError):
        await service.upload_part("acct", "p1", "bob", upload.upload_id, 3, b"{}")

    completed = await service.complete_upload("acct", "p1", "alice", upload.upload_id)
    assert completed.snapshot["status"] == "ready"
    assert [item["path"] for item in store.files[upload.snapshot_id]] == ["a.py", "b.py"]
    assert store.snapshots[upload.snapshot_id]["manifest_hash"] == payload["manifest_hash"]

    # Repeating complete is idempotent when the adapter can fetch the snapshot.
    repeated = await service.complete_upload("acct", "p1", "alice", upload.upload_id)
    assert repeated.idempotent
    assert repeated.snapshot_id == upload.snapshot_id
    with pytest.raises(ManifestUploadConflictError):
        await service.upload_part("acct", "p1", "alice", upload.upload_id, 3, b"{}")


@pytest.mark.asyncio(loop_scope="function")
async def test_chunked_upload_rejects_gap_and_hash_failure(tmp_path):
    store = MemoryManifestStore()
    service = _service(tmp_path, store)
    files = [_file("a.py")]
    upload = await service.create_upload("acct", "p1", "alice", _payload(files))
    await service.upload_part("acct", "p1", "alice", upload.upload_id, 2, b"[]")
    with pytest.raises(ManifestValidationError, match="contiguous"):
        await service.complete_upload("acct", "p1", "alice", upload.upload_id)
    assert store.snapshots[upload.snapshot_id]["status"] == "failed"

    upload2 = await service.create_upload("acct", "p1", "alice", _payload(files))
    await service.upload_part(
        "acct",
        "p1",
        "alice",
        upload2.upload_id,
        1,
        json.dumps([_file("a.py", size=999)]).encode(),
    )
    with pytest.raises(ManifestHashMismatchError):
        await service.complete_upload("acct", "p1", "alice", upload2.upload_id)
    assert store.snapshots[upload2.snapshot_id]["status"] == "failed"
    assert store.failures[-1][1] == "MANIFEST_HASH_MISMATCH"


@pytest.mark.asyncio(loop_scope="function")
async def test_json_lines_upload_and_part_limit(tmp_path):
    service = _service(tmp_path)
    files = [_file("a.py"), _file("b.py")]
    upload = await service.create_upload("acct", "p1", "alice", _payload(files))
    data = b"\n".join(json.dumps(item).encode() for item in files)
    await service.upload_part("acct", "p1", "alice", upload.upload_id, 1, data)
    result = await service.complete_upload("acct", "p1", "alice", upload.upload_id)
    assert result.snapshot["file_count"] == 2

    with pytest.raises(ManifestValidationError):
        await service.upload_part("acct", "p1", "alice", upload.upload_id, 0, b"{}")


@pytest.mark.asyncio(loop_scope="function")
async def test_upload_metadata_cannot_be_owned_by_payload(tmp_path):
    store = MemoryManifestStore()
    service = _service(tmp_path, store)
    payload = _payload([_file("a.py")], owner_user_id="bob", account_id="other")
    result = await service.submit_local_manifest("acct", "p1", "alice", payload)
    assert result.snapshot["owner_user_id"] == "alice"
    assert result.snapshot["account_id"] == "acct"
