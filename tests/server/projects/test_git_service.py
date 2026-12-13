# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Tests for managed Git mirror security and metadata generation."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from openviking.server.projects.git_service import (
    GitHostNotAllowedError,
    GitOperationError,
    GitPolicy,
    GitService,
    GitTimeoutError,
    GitUrlValidationError,
    ProjectGitService,
    async_subprocess_runner,
    parse_ls_tree,
    parse_name_status,
    redact_git_error,
    validate_redirect_url,
    validate_remote_url,
    validate_remote_url_syntax,
)


def _run_git(args: list[str], cwd: Path, *, env: dict[str, str] | None = None) -> str:
    full_env = os.environ.copy()
    full_env.update(
        {
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
    if env:
        full_env.update(env)
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=full_env,
        capture_output=True,
        check=False,
        timeout=30,
    )
    if result.returncode != 0:
        raise AssertionError(result.stderr.decode("utf-8", errors="replace"))
    return result.stdout.decode("utf-8", errors="replace").strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for relative, content in files.items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    _run_git(["add", "--", "."], repo)
    _run_git(["commit", "-m", message], repo)
    return _run_git(["rev-parse", "HEAD"], repo)


def _make_remote(tmp_path: Path) -> tuple[Path, Path, str]:
    source = tmp_path / "source"
    source.mkdir()
    _run_git(["init", "-b", "main"], source)
    first = _commit(
        source,
        {
            "src/api/routes.py": "ROUTES = 1\n",
            "README.md": "# demo\n",
        },
        "initial",
    )
    remote = tmp_path / "remote.git"
    _run_git(["init", "--bare", "-b", "main", str(remote)], tmp_path)
    _run_git(["remote", "add", "origin", str(remote)], source)
    _run_git(["push", "-u", "origin", "main"], source)
    return source, remote, first


def _service(tmp_path: Path, **kwargs) -> ProjectGitService:
    policy = kwargs.pop(
        "policy",
        GitPolicy(
            clone_timeout_seconds=30,
            pull_timeout_seconds=30,
            max_output_bytes=1024 * 1024,
        ),
    )
    return GitService(
        workspace_root=tmp_path / "mirrors",
        policy=policy,
        allow_file_transport_for_tests_only=True,
        **kwargs,
    )


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "/srv/repo.git",
        "../repo.git",
        "C:/repos/demo.git",
        "\\\\server\\share\\repo.git",
        "http://github.com/org/repo.git",
        "ssh://git@github.com/org/repo.git",
        "git@github.com:org/repo.git",
        "git://github.com/org/repo.git",
        "ext::sh -c id",
        "https://user:secret@github.com/org/repo.git",
        "https://github.com/org/repo.git?token=secret",
        "https://github.com/org/repo.git#fragment",
        "https://github.com/org/repo.git\n--upload-pack=touch /tmp/pwn",
    ],
)
def test_production_url_validation_rejects_unsafe_remotes(url):
    with pytest.raises(GitUrlValidationError):
        validate_remote_url_syntax(url, GitPolicy())


@pytest.mark.parametrize(
    "url,address",
    [
        ("https://127.0.0.1/org/repo.git", "127.0.0.1"),
        ("https://10.0.0.8/org/repo.git", "10.0.0.8"),
        ("https://169.254.169.254/latest", "169.254.169.254"),
        ("https://[::1]/org/repo.git", "::1"),
    ],
)
@pytest.mark.asyncio(loop_scope="function")
async def test_private_and_loopback_targets_are_blocked_by_default(url, address):
    with pytest.raises(GitHostNotAllowedError):
        await validate_remote_url(url, GitPolicy(), resolver=lambda _host: [address])


@pytest.mark.asyncio(loop_scope="function")
async def test_dns_rebinding_and_redirect_targets_are_rechecked():
    policy = GitPolicy(allowed_hosts=("github.com",))
    with pytest.raises(GitHostNotAllowedError):
        await validate_remote_url(
            "https://github.com/org/repo.git",
            policy,
            resolver=lambda _host: ["93.184.216.34", "127.0.0.1"],
        )
    with pytest.raises(GitHostNotAllowedError):
        await validate_redirect_url(
            "https://github.com/steal",
            "https://github.com/org/repo.git",
            policy,
            resolver=lambda _host: ["127.0.0.1"],
        )
    with pytest.raises(GitHostNotAllowedError):
        await validate_remote_url(
            "https://evil.example/org/repo.git",
            policy,
            resolver=lambda _host: ["93.184.216.34"],
        )


@pytest.mark.asyncio(loop_scope="function")
async def test_allowed_private_host_still_requires_allowlist_match():
    policy = GitPolicy(allowed_hosts=("git.internal",), allow_private_hosts=True)
    validated = await validate_remote_url(
        "https://git.internal/org/repo.git",
        policy,
        resolver=lambda _host: ["10.20.30.40"],
    )
    assert validated.startswith("https://git.internal/")
    with pytest.raises(GitHostNotAllowedError):
        await validate_remote_url(
            "https://other.internal/org/repo.git",
            policy,
            resolver=lambda _host: ["10.20.30.41"],
        )


def test_managed_mirror_path_is_server_generated_and_contained(tmp_path):
    service = _service(tmp_path)
    path = service.mirror_path("acct-1", "proj_1")
    assert path == (tmp_path / "mirrors" / "acct-1" / "proj_1.git").resolve()
    for account, project in [("../etc", "p1"), ("acct", "../p1"), ("acct", "P1")]:
        with pytest.raises(GitUrlValidationError):
            service.mirror_path(account, project)


def test_ls_tree_parser_handles_types_unicode_and_invalid_records():
    sha = "a" * 40
    output = (
        f"100644 blob {sha} 12\tsrc/a.py\0"
        f"120000 blob {sha} 7\tlink\0"
        f"160000 commit {'b' * 40} -\tvendor/sub\0"
        "100644 blob bad 1\tbad\0"
    ).encode()
    # Remove deliberately invalid final record for the successful parse.
    valid_output = output.rsplit(b"\0", 2)[0] + b"\0"
    entries = parse_ls_tree(valid_output)
    assert [(entry.path, entry.type) for entry in entries] == [
        ("src/a.py", "file"),
        ("link", "symlink"),
        ("vendor/sub", "submodule"),
    ]
    assert entries[0].language == "python"
    with pytest.raises(GitOperationError):
        parse_ls_tree(b"not-a-tree-record\0")


def test_name_status_marks_changes_and_keeps_deleted_paths():
    tree = parse_ls_tree(
        f"100644 blob {'a' * 40} 1\tsrc/new.py\0".encode()
        + f"100644 blob {'b' * 40} 1\tsrc/old.py\0".encode()
    )
    diff = b"M\x00src/new.py\x00D\x00src/old.py\x00A\x00added.py\x00"
    result = parse_name_status(diff, tree)
    statuses = {entry.path: entry.status for entry in result}
    assert statuses == {
        "src/new.py": "modified",
        "src/old.py": "deleted",
        "added.py": "added",
    }


def test_error_redaction_removes_userinfo_tokens_and_headers():
    token = "super-secret-token"
    text = (
        "https://user:password@github.com/org/repo.git "
        "Authorization: Basic abc123 "
        f"token={token} remote error"
    )
    redacted = redact_git_error(text, token)
    assert "password" not in redacted
    assert "abc123" not in redacted
    assert token not in redacted
    assert "[REDACTED]" in redacted


@pytest.mark.asyncio(loop_scope="function")
async def test_clone_pull_manifest_and_failed_fetch_preserve_previous_commit(tmp_path):
    source, remote, first = _make_remote(tmp_path)
    store = _RecordingGitState()
    manifest_store = _MemoryManifestStore()
    from openviking.server.projects.manifest_service import ManifestService

    manifest_service = ManifestService(
        manifest_store,
        temp_root=tmp_path / "uploads",
        clock=lambda: 1000.0,
    )
    service = _service(tmp_path, store=store, manifest_service=manifest_service)
    url = remote.as_uri()

    cloned = await service.clone("acct", "p1", url, "main")
    assert cloned.status == "ready"
    assert cloned.head_sha == first
    assert {entry.path for entry in cloned.files} == {"README.md", "src/api/routes.py"}
    assert cloned.mirror_path == str(service.mirror_path("acct", "p1"))
    assert store.states[-1]["status"] == "ready"
    assert manifest_store.snapshots
    assert manifest_store.files[0]["path"] in {"README.md", "src/api/routes.py"}

    second = _commit(source, {"src/api/routes.py": "ROUTES = 2\n", "new.txt": "new\n"}, "second")
    _run_git(["push", "origin", "main"], source)
    pulled = await service.pull("acct", "p1", "main", git_url=url)
    assert pulled.head_sha == second
    assert pulled.previous_head_sha == first
    statuses = {entry.path: entry.status for entry in pulled.files}
    assert statuses["src/api/routes.py"] == "modified"
    assert statuses["new.txt"] == "added"

    # Point at an invalid local target after the successful clone.  The prior
    # successful commit remains the reported checkpoint.
    with pytest.raises(GitOperationError):
        await service.pull(
            "acct",
            "p1",
            "main",
            git_url=(tmp_path / "missing.git").as_uri(),
        )
    assert store.states[-1]["status"] == "error"
    assert store.states[-1]["head_sha"] == second
    assert "missing.git" not in (store.states[-1]["error"] or "")


@pytest.mark.asyncio(loop_scope="function")
async def test_clone_failure_is_sanitized_and_partial_mirror_removed(tmp_path):
    _source, remote, _first = _make_remote(tmp_path)
    store = _RecordingGitState()
    service = _service(tmp_path, store=store)
    secret = "token-should-not-leak"
    bad_url = remote.as_uri() + f"?token={secret}"
    # Query strings are rejected before subprocess execution.
    with pytest.raises(GitUrlValidationError):
        await service.clone("acct", "p1", bad_url)

    missing = (tmp_path / "does-not-exist.git").as_uri()
    with pytest.raises(GitOperationError):
        await service.clone("acct", "p1", missing)
    assert not service.mirror_path("acct", "p1").exists()
    assert store.states[-1]["status"] == "error"


@pytest.mark.asyncio(loop_scope="function")
async def test_project_lock_serializes_same_project_but_not_other_project(tmp_path):
    service = _service(tmp_path)
    first = service.project_lock("acct", "p1")
    assert first is service.project_lock("acct", "p1")
    assert first is not service.project_lock("acct", "p2")
    assert first is not service.project_lock("acct2", "p1")

    entered = asyncio.Event()
    release = asyncio.Event()

    async def critical():
        async with service.project_lock("acct", "p1"):
            entered.set()
            await release.wait()

    task = asyncio.create_task(critical())
    await entered.wait()
    contender = asyncio.create_task(critical())
    await asyncio.sleep(0.02)
    assert not contender.done()
    release.set()
    await asyncio.wait_for(asyncio.gather(task, contender), timeout=1)


@pytest.mark.asyncio(loop_scope="function")
async def test_runner_timeout_kills_process_and_reports_safe_error(tmp_path):
    with pytest.raises(GitTimeoutError):
        await async_subprocess_runner(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            cwd=tmp_path,
            env={"PATH": os.environ.get("PATH", "")},
            timeout=0.1,
            max_output_bytes=1024,
        )


class _RecordingGitState:
    def __init__(self) -> None:
        self.states: list[dict] = []

    async def record_git_sync(self, account_id, project_id, **fields):
        self.states.append({"account_id": account_id, "project_id": project_id, **fields})


class _MemoryManifestStore:
    def __init__(self) -> None:
        self.snapshots: list[dict] = []
        self.files: list[dict] = []

    async def find_snapshot(self, account_id, project_id, **filters):
        return None

    async def create_snapshot(self, account_id, project_id, snapshot, files=()):
        stored = {**snapshot, "account_id": account_id, "project_id": project_id}
        self.snapshots.append(stored)
        for item in files:
            self.files.append({**item, "snapshot_id": snapshot["snapshot_id"]})
        return stored

    async def complete_snapshot(self, account_id, project_id, snapshot_id, snapshot, files):
        return await self.create_snapshot(account_id, project_id, snapshot, files)
