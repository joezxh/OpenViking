# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Managed bare Git mirrors and deterministic tree/diff parsing.

Security and execution boundaries:

* Production remotes are HTTPS only, without userinfo, query/fragment, local
  paths, SSH or the ``file`` protocol.  Host allowlists and private-address
  policy are checked before execution and every resolved address is checked.
* Git is launched with ``create_subprocess_exec`` (never a shell), a minimal
  environment, isolated global/system config, no credential helpers, prompts,
  hooks or inherited ``GIT_*`` paths.  Timeouts and capped output buffers are
  enforced by the default runner.
* The only repository path used for storage is generated from validated
  account/project identifiers under ``workspace_root``.  There is no checkout,
  merge, working-tree clean, hook execution or source-content upload.
* Redirects are disabled (fail closed).  :func:`validate_redirect_url` is also
  provided for an integration HTTP proxy that deliberately follows redirects;
  each target must pass the same scheme/host/DNS policy.

The module has no dependency on a concrete project model or store.  Integrate
it by supplying ``manifest_service`` and, optionally, a ``GitStateStore``
adapter that updates the shared project record.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import ipaddress
import os
import re
import secrets
import shutil
import signal
import socket
import stat
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence, runtime_checkable
from urllib.parse import urljoin, urlparse

from openviking_cli.exceptions import OpenVikingError

from .manifest_service import (
    ManifestFile,
    ManifestService,
    normalize_manifest_path,
)

DEFAULT_CLONE_TIMEOUT = 300.0
DEFAULT_PULL_TIMEOUT = 120.0
DEFAULT_MAX_REPOSITORY_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_CONCURRENT_JOBS = 2
DEFAULT_MAX_OUTPUT_BYTES = 4 * 1024 * 1024
DEFAULT_MAX_FILES = 5000
PROCESS_REAP_TIMEOUT = 1.0
_METADATA_ADDRESSES = frozenset(
    {
        ipaddress.ip_address("100.100.100.200"),
        ipaddress.ip_address("fd00:ec2::254"),
        ipaddress.ip_address("169.254.169.254"),
    }
)
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,255}$")
_PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_BRANCH_RE = re.compile(r"^[^\x00-\x20\x7f\\]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_URL_SECRET_PATTERNS = (
    re.compile(r"(?i)(https?://)[^/@\s]+@"),
    re.compile(r"(?i)\b(authorization\s*:\s*)(?:basic|bearer)\s+[^\s,]+"),
    re.compile(r"(?i)([?&](?:access_token|token|password|secret|key)=)[^\s&]+"),
)


class GitServiceError(OpenVikingError):
    """Base error with a router-friendly HTTP status hint."""

    code = "GIT_ERROR"
    http_status = 400

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: Mapping[str, Any] | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message, code=code or type(self).code, details=dict(details or {}))
        self.status_code = status_code or type(self).http_status


class GitUrlValidationError(GitServiceError):
    code = "INVALID_GIT_URL"
    http_status = 400


class GitHostNotAllowedError(GitServiceError):
    code = "GIT_HOST_NOT_ALLOWED"
    http_status = 403


class GitMirrorNotFoundError(GitServiceError):
    code = "GIT_MIRROR_NOT_READY"
    http_status = 412


class GitOperationError(GitServiceError):
    code = "GIT_SYNC_FAILED"
    http_status = 502


class GitTimeoutError(GitServiceError):
    code = "DEADLINE_EXCEEDED"
    http_status = 504


class GitOutputTooLargeError(GitServiceError):
    code = "GIT_OUTPUT_TOO_LARGE"
    http_status = 412


class GitRepositoryTooLargeError(GitServiceError):
    code = "GIT_REPOSITORY_TOO_LARGE"
    http_status = 412


@dataclass(frozen=True)
class GitPolicy:
    """Remote transport and resource limits.

    ``allowed_hosts`` entries match the normalized host and its subdomains.
    ``allow_private_hosts`` permits private, loopback and link-local targets;
    cloud metadata and non-addressable special ranges remain blocked.
    """

    allowed_protocols: frozenset[str] = frozenset({"https"})
    allowed_hosts: tuple[str, ...] = ()
    allow_private_hosts: bool = False
    clone_timeout_seconds: float = DEFAULT_CLONE_TIMEOUT
    pull_timeout_seconds: float = DEFAULT_PULL_TIMEOUT
    max_repository_bytes: int = DEFAULT_MAX_REPOSITORY_BYTES
    max_concurrent_jobs: int = DEFAULT_MAX_CONCURRENT_JOBS
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
    max_files: int = DEFAULT_MAX_FILES
    http_proxy: str | None = None

    @classmethod
    def from_config(cls, config: Any = None, **overrides: Any) -> "GitPolicy":
        values: dict[str, Any] = {}
        for field_name in (
            "allowed_hosts",
            "allow_private_hosts",
            "clone_timeout_seconds",
            "pull_timeout_seconds",
            "max_repository_bytes",
            "max_concurrent_jobs",
        ):
            if config is not None and hasattr(config, field_name):
                values[field_name] = getattr(config, field_name)
        if config is not None and hasattr(config, "allowed_protocols"):
            values["allowed_protocols"] = frozenset(config.allowed_protocols)
        values.update({key: value for key, value in overrides.items() if value is not None})
        if "allowed_hosts" in values:
            values["allowed_hosts"] = tuple(values["allowed_hosts"])
        if "allowed_protocols" in values:
            values["allowed_protocols"] = frozenset(values["allowed_protocols"])
        return cls(**values)


@dataclass(frozen=True)
class CommandResult:
    args: tuple[str, ...]
    returncode: int
    stdout: bytes = b""
    stderr: bytes = b""
    stdout_truncated: bool = False
    stderr_truncated: bool = False


@dataclass(frozen=True)
class GitTreeEntry:
    path: str
    type: str
    size: int
    blob_sha: str | None
    status: str = "unchanged"
    language: str | None = None

    def to_manifest_file(self) -> ManifestFile:
        return ManifestFile(
            path=self.path,
            type=self.type,
            size=self.size,
            blob_sha=self.blob_sha,
            content_sha256=None,
            status=self.status,
            language=self.language,
        )


@dataclass(frozen=True)
class GitSyncResult:
    account_id: str
    project_id: str
    status: str
    branch: str
    head_sha: str | None
    previous_head_sha: str | None = None
    files: tuple[GitTreeEntry, ...] = ()
    snapshot: Mapping[str, Any] | None = None
    error: str | None = None
    duration_seconds: float = 0.0
    mirror_path: str | None = field(default=None, repr=False)

    def to_public_dict(self) -> dict[str, Any]:
        """Return API-safe state without the server filesystem path."""

        return {
            "project_id": self.project_id,
            "status": self.status,
            "branch": self.branch,
            "commit_sha": self.head_sha,
            "previous_commit_sha": self.previous_head_sha,
            "file_count": len(self.files),
            "snapshot_id": (
                str(self.snapshot["snapshot_id"]) if self.snapshot is not None else None
            ),
            "last_error": self.error,
            "duration_seconds": self.duration_seconds,
        }


@runtime_checkable
class GitStateStore(Protocol):
    """Optional shared-project persistence adapter.

    Implementations should update only Git status/commit/error fields and must
    not require the router to pass an authenticated account override.
    """

    async def record_git_sync(
        self,
        account_id: str,
        project_id: str,
        *,
        status: str,
        branch: str,
        head_sha: str | None,
        previous_head_sha: str | None,
        error: str | None,
    ) -> None: ...


CommandRunner = Callable[..., Awaitable[CommandResult]]
DnsResolver = Callable[[str], Awaitable[Sequence[str]] | Sequence[str]]


def _normalize_host(host: str) -> str:
    host = host.rstrip(".").lower()
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise GitUrlValidationError("Git remote host is invalid") from exc


def _host_allowed(host: str, allowed_hosts: Sequence[str]) -> bool:
    if not allowed_hosts:
        return True
    for raw_allowed in allowed_hosts:
        allowed = _normalize_host(str(raw_allowed))
        root = allowed[1:] if allowed.startswith(".") else allowed
        if host == root or host.endswith("." + root):
            return True
    return False


def _effective_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = ipaddress.ip_address(value.split("%", 1)[0])
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def _validate_address(address: str, policy: GitPolicy) -> None:
    try:
        ip = _effective_ip(address)
    except ValueError as exc:
        raise GitHostNotAllowedError("Git remote resolved to an invalid address") from exc
    if ip in _METADATA_ADDRESSES:
        raise GitHostNotAllowedError("Git remote metadata addresses are blocked")
    if ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise GitHostNotAllowedError("Git remote resolves to a blocked special address")
    if not policy.allow_private_hosts:
        if ip.is_loopback or ip.is_private or ip.is_link_local or not ip.is_global:
            raise GitHostNotAllowedError(
                "Git remote resolves to a non-public address; "
                "set allow_private_hosts=true only for trusted internal Git hosts"
            )


def validate_remote_url_syntax(
    raw_url: Any,
    policy: GitPolicy | None = None,
    *,
    allow_file_transport_for_tests_only: bool = False,
) -> str:
    """Validate URL syntax/host policy without DNS or network access."""

    policy = policy or GitPolicy()
    if not isinstance(raw_url, str) or not raw_url or len(raw_url) > 4096:
        raise GitUrlValidationError("Git remote URL must be a string of at most 4096 characters")
    if (
        any(ord(char) < 32 or ord(char) == 127 or char.isspace() for char in raw_url)
        or "\\" in raw_url
    ):
        raise GitUrlValidationError(
            "Git remote URL contains control, whitespace or backslash characters"
        )
    if raw_url.startswith(("git@", "ssh://", "git://", "ext::", "fd::")):
        raise GitUrlValidationError("Only HTTPS Git remotes are supported")
    if re.match(r"^[A-Za-z]:[\\/]", raw_url) or raw_url.startswith(("/", "\\\\")):
        raise GitUrlValidationError("Local paths cannot be used as Git remotes")

    try:
        parsed = urlparse(raw_url)
    except ValueError as exc:
        raise GitUrlValidationError("Git remote URL is invalid") from exc

    scheme = parsed.scheme.lower()
    allowed = {"https"} if not allow_file_transport_for_tests_only else {"https", "file"}
    if scheme not in allowed or scheme not in policy.allowed_protocols | (
        {"file"} if allow_file_transport_for_tests_only else set()
    ):
        raise GitUrlValidationError(
            "Git remote protocol is not allowed",
            details={"allowed_protocols": sorted(allowed)},
        )
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise GitUrlValidationError("Git remote URLs cannot contain userinfo or credentials")
    if parsed.query or parsed.fragment:
        raise GitUrlValidationError("Git remote URLs cannot contain query strings or fragments")

    if scheme == "file":
        if not allow_file_transport_for_tests_only:
            raise GitUrlValidationError("file:// Git transport is disabled")
        if parsed.hostname not in (None, "", "localhost"):
            raise GitUrlValidationError("Remote file:// hosts are not allowed")
        if not parsed.path or not parsed.path.startswith("/"):
            raise GitUrlValidationError("file:// Git URL must be an absolute local path")
        return raw_url

    if scheme != "https":
        raise GitUrlValidationError("Only HTTPS Git remotes are supported")
    try:
        host = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise GitUrlValidationError("Git remote URL contains an invalid host or port") from exc
    if not host:
        raise GitUrlValidationError("Git remote URL must include a host")
    if port is not None and not 1 <= port <= 65535:
        raise GitUrlValidationError("Git remote port is invalid")
    host = _normalize_host(host)
    if not _host_allowed(host, policy.allowed_hosts):
        raise GitHostNotAllowedError("Git remote host is not in allowed_hosts")

    # Literal IP targets do not need a DNS lookup, but must satisfy the same
    # address policy as resolved hostnames.
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        _validate_address(host, policy)
    return raw_url


async def _resolve_host(host: str, resolver: DnsResolver | None) -> Sequence[str]:
    if resolver is not None:
        result = resolver(host)
        if inspect.isawaitable(result):
            result = await result
        return tuple(result)
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise GitHostNotAllowedError("Git remote host could not be resolved") from exc
    addresses: list[str] = []
    for family, _, _, _, sockaddr in infos:
        if family in {socket.AF_INET, socket.AF_INET6}:
            addresses.append(sockaddr[0])
    return tuple(addresses)


async def validate_remote_url(
    raw_url: Any,
    policy: GitPolicy | None = None,
    *,
    resolver: DnsResolver | None = None,
    allow_file_transport_for_tests_only: bool = False,
) -> str:
    """Validate a URL and every DNS address before invoking Git."""

    policy = policy or GitPolicy()
    normalized = validate_remote_url_syntax(
        raw_url,
        policy,
        allow_file_transport_for_tests_only=allow_file_transport_for_tests_only,
    )
    parsed = urlparse(normalized)
    if parsed.scheme == "file":
        return normalized
    host = _normalize_host(parsed.hostname or "")
    try:
        ipaddress.ip_address(host)
        return normalized
    except ValueError:
        pass
    addresses = await _resolve_host(host, resolver)
    if not addresses:
        raise GitHostNotAllowedError("Git remote host did not resolve to any address")
    for address in addresses:
        _validate_address(address, policy)
    return normalized


async def validate_redirect_url(
    location: str,
    base_url: str,
    policy: GitPolicy,
    *,
    resolver: DnsResolver | None = None,
) -> str:
    """Resolve and validate an HTTP redirect Location before following it."""

    try:
        target = urljoin(base_url, location)
    except ValueError as exc:
        raise GitUrlValidationError("Git redirect target is invalid") from exc
    return await validate_remote_url(target, policy, resolver=resolver)


def redact_git_error(text: Any, *secrets: str | None, limit: int = 800) -> str:
    """Remove URL credentials, authorization headers and supplied secrets."""

    if isinstance(text, bytes):
        value = text.decode("utf-8", errors="replace")
    else:
        value = str(text or "")
    for secret in secrets:
        if secret:
            value = value.replace(secret, "[REDACTED]")
    for pattern in _URL_SECRET_PATTERNS:
        value = pattern.sub(
            lambda match: match.group(1) + ("[REDACTED]" if match.lastindex else ""),
            value,
        )
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "?", value)
    value = " ".join(value.split())
    if len(value) > limit:
        value = value[-limit:]
    return value


def _safe_segment(value: str, name: str, *, project: bool = False) -> str:
    pattern = _PROJECT_ID_RE if project else _SAFE_SEGMENT_RE
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise GitUrlValidationError(f"Invalid {name} for managed repository path")
    if value in {".", ".."}:
        raise GitUrlValidationError(f"Invalid {name}")
    return value


def validate_branch_name(branch: Any) -> str:
    if not isinstance(branch, str) or not branch or len(branch) > 200:
        raise GitUrlValidationError("Git branch must be a non-empty string of at most 200 chars")
    if (
        not _BRANCH_RE.fullmatch(branch)
        or branch.startswith(("-", "/"))
        or ".." in branch
        or "@{" in branch
        or branch.endswith((".", ".lock", "/"))
        or "//" in branch
    ):
        raise GitUrlValidationError("Git branch contains invalid ref characters")
    return branch


def _language_for_path(path: str) -> str | None:
    extension = Path(path).suffix.lower()
    return {
        ".py": "python",
        ".pyi": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".ts": "typescript",
        ".tsx": "typescript",
        ".go": "go",
        ".rs": "rust",
        ".java": "java",
        ".kt": "kotlin",
        ".kts": "kotlin",
        ".c": "c",
        ".h": "c",
        ".cc": "cpp",
        ".cpp": "cpp",
        ".hpp": "cpp",
        ".cs": "csharp",
        ".rb": "ruby",
        ".php": "php",
        ".swift": "swift",
        ".scala": "scala",
        ".sql": "sql",
        ".md": "markdown",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".toml": "toml",
        ".html": "html",
        ".css": "css",
        ".scss": "scss",
        ".vue": "vue",
        ".svelte": "svelte",
        ".sh": "shell",
        ".ps1": "powershell",
    }.get(extension)


def parse_ls_tree(output: bytes, *, max_files: int = DEFAULT_MAX_FILES) -> list[GitTreeEntry]:
    """Parse NUL-terminated ``ls-tree -r -l -z`` output.

    Malformed records and non-UTF-8 paths fail closed instead of being silently
    skipped.  Directory entries are not expected with ``-r``; nested submodule
    commits are represented as ``submodule`` rows.
    """

    entries: list[GitTreeEntry] = []
    if not output:
        return entries
    for record in output.split(b"\0"):
        if not record:
            continue
        try:
            header, raw_path = record.split(b"\t", 1)
            fields = header.decode("ascii").split()
            if len(fields) != 4:
                raise ValueError("invalid ls-tree header")
            mode, object_type, object_sha, raw_size = fields
            path = normalize_manifest_path(raw_path.decode("utf-8"))
            if object_type == "blob":
                if mode == "120000":
                    entry_type = "symlink"
                else:
                    entry_type = "file"
                size = int(raw_size) if raw_size != "-" else 0
                blob_sha: str | None = object_sha
            elif object_type == "commit" or mode == "160000":
                entry_type = "submodule"
                size = 0
                blob_sha = None
            else:
                # A recursive listing should not contain trees.  Ignore an
                # unexpected tree rather than persisting a fake file row.
                continue
            if size < 0:
                raise ValueError("negative ls-tree size")
        except (UnicodeError, ValueError) as exc:
            raise GitOperationError("Git returned an invalid ls-tree record") from exc
        entries.append(
            GitTreeEntry(
                path=path,
                type=entry_type,
                size=size,
                blob_sha=blob_sha,
                language=_language_for_path(path),
            )
        )
        if len(entries) > max_files:
            raise GitOutputTooLargeError(
                "Git tree exceeds max_files_per_snapshot",
                details={"max_files": max_files},
            )
    return entries


def parse_name_status(
    output: bytes,
    entries: Sequence[GitTreeEntry],
) -> list[GitTreeEntry]:
    """Apply ``diff --name-status --no-renames -z`` statuses and deletions."""

    statuses: dict[str, str] = {}
    tokens = [token for token in output.split(b"\0") if token]
    index = 0
    while index < len(tokens):
        try:
            raw_status = tokens[index].decode("ascii", errors="strict")
            if index + 1 >= len(tokens):
                raise ValueError("missing path")
            raw_path = tokens[index + 1]
            path = normalize_manifest_path(raw_path.decode("utf-8"))
        except (UnicodeError, ValueError) as exc:
            raise GitOperationError("Git returned an invalid name-status record") from exc
        code = raw_status[:1].upper()
        status = {
            "A": "added",
            "M": "modified",
            "T": "modified",
            "D": "deleted",
            "C": "copied",
            "R": "renamed",
            "U": "unmerged",
        }.get(code, "modified")
        statuses[path] = status
        index += 2

    result = [
        GitTreeEntry(
            path=entry.path,
            type=entry.type,
            size=entry.size,
            blob_sha=entry.blob_sha,
            status=statuses.get(entry.path, "unchanged"),
            language=entry.language,
        )
        for entry in entries
    ]
    existing = {entry.path for entry in result}
    for path, status in statuses.items():
        if path not in existing:
            result.append(
                GitTreeEntry(
                    path=path,
                    type="file",
                    size=0,
                    blob_sha=None,
                    status=status,
                )
            )
    result.sort(key=lambda entry: entry.path)
    return result


async def _read_capped(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, bool]:
    chunks = bytearray()
    truncated = False
    while True:
        chunk = await stream.read(64 * 1024)
        if not chunk:
            break
        remaining = limit - len(chunks)
        if remaining > 0:
            chunks.extend(chunk[:remaining])
        if len(chunk) > remaining:
            truncated = True
    return bytes(chunks), truncated


async def _reap_process(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError):
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(asyncio.shield(process.wait()), timeout=PROCESS_REAP_TIMEOUT)


async def async_subprocess_runner(
    args: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    max_output_bytes: int,
) -> CommandResult:
    """Default no-shell runner with wall-clock timeout and bounded memory."""

    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=str(cwd),
            env=dict(env),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=os.name == "posix",
            shell=False,
        )
    except FileNotFoundError as exc:
        raise GitServiceError(
            "Git executable is unavailable on the server",
            code="GIT_UNAVAILABLE",
            status_code=503,
        ) from exc

    assert process.stdout is not None and process.stderr is not None
    try:
        stdout_task = asyncio.create_task(_read_capped(process.stdout, max_output_bytes))
        stderr_task = asyncio.create_task(_read_capped(process.stderr, max_output_bytes))
        try:
            await asyncio.wait_for(
                asyncio.gather(process.wait(), stdout_task, stderr_task),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            raise GitTimeoutError(
                "Git operation timed out",
                details={"timeout_seconds": timeout},
            ) from None
    except BaseException:
        for task in (locals().get("stdout_task"), locals().get("stderr_task")):
            if task is not None and not task.done():
                task.cancel()
        await _reap_process(process)
        raise

    stdout, stdout_truncated = stdout_task.result()
    stderr, stderr_truncated = stderr_task.result()
    return CommandResult(
        args=tuple(str(arg) for arg in args),
        returncode=process.returncode if process.returncode is not None else -1,
        stdout=stdout,
        stderr=stderr,
        stdout_truncated=stdout_truncated,
        stderr_truncated=stderr_truncated,
    )


class ProjectGitService:
    """Clone/fetch managed mirrors and generate metadata-only manifests."""

    def __init__(
        self,
        store: GitStateStore | None = None,
        *,
        workspace_root: str | os.PathLike[str] | None = None,
        config: GitPolicy | Any | None = None,
        policy: GitPolicy | None = None,
        runner: CommandRunner | None = None,
        resolver: DnsResolver | None = None,
        manifest_service: ManifestService | None = None,
        clock: Callable[[], float] = time.monotonic,
        allow_file_transport_for_tests_only: bool = False,
        extra_env: Mapping[str, str] | None = None,
    ) -> None:
        if policy is not None and config is not None:
            raise ValueError("Pass either policy or config, not both")
        self.policy = policy or GitPolicy.from_config(config)
        configured_root = workspace_root
        if configured_root is None and config is not None:
            configured_root = getattr(config, "workspace_root", None)
        if not configured_root:
            raise ValueError("workspace_root is required for managed Git mirrors")
        self.workspace_root = Path(configured_root).expanduser().resolve()
        self.store = store
        self.runner = runner or async_subprocess_runner
        self.resolver = resolver
        self.manifest_service = manifest_service
        self.clock = clock
        self.allow_file_transport_for_tests_only = allow_file_transport_for_tests_only
        self.extra_env = dict(extra_env or {})
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._slots = asyncio.Semaphore(self.policy.max_concurrent_jobs)
        self._cwd = self.workspace_root / ".run"
        self._home_root = self.workspace_root / ".home"
        self._empty_root = self.workspace_root / ".empty"
        for directory in (self._cwd, self._home_root, self._empty_root):
            directory.mkdir(parents=True, exist_ok=True)

    def project_lock(self, account_id: str, project_id: str) -> asyncio.Lock:
        key = (
            _safe_segment(account_id, "account_id"),
            _safe_segment(project_id, "project_id", project=True),
        )
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def mirror_path(self, account_id: str, project_id: str) -> Path:
        """Return the generated path and reject symlink path escapes."""

        account = _safe_segment(account_id, "account_id")
        project = _safe_segment(project_id, "project_id", project=True)
        account_dir = self.workspace_root / account
        expected = account_dir / f"{project}.git"
        if account_dir.exists() and account_dir.is_symlink():
            raise GitUrlValidationError("Managed account directory cannot be a symlink")
        if expected.exists() or expected.is_symlink():
            try:
                mode = os.lstat(expected).st_mode
            except OSError as exc:
                raise GitMirrorNotFoundError("Managed mirror path is inaccessible") from exc
            if stat.S_ISLNK(mode):
                raise GitUrlValidationError("Managed mirror cannot be a symlink")
        resolved_root = self.workspace_root.resolve()
        resolved = expected.resolve(strict=False)
        if resolved.parent != account_dir.resolve(strict=False) or not str(resolved).startswith(
            str(resolved_root) + os.sep
        ):
            raise GitUrlValidationError("Managed mirror path escapes workspace_root")
        return expected

    def _environment(self, operation_dir: Path, auth_header: str | None) -> dict[str, str]:
        home = operation_dir / "home"
        config_global = operation_dir / "gitconfig"
        config_system = operation_dir / "system-gitconfig"
        hooks = self._empty_root / "hooks"
        templates = self._empty_root / "templates"
        home.mkdir(parents=True, exist_ok=True)
        hooks.mkdir(parents=True, exist_ok=True)
        templates.mkdir(parents=True, exist_ok=True)
        config_global.touch(exist_ok=True)
        config_system.touch(exist_ok=True)

        env = {
            "PATH": os.environ.get("PATH", ""),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "HOME": str(home),
            "USERPROFILE": str(home),
            "TMPDIR": str(operation_dir),
            "TEMP": str(operation_dir),
            "TMP": str(operation_dir),
            "GIT_CONFIG_GLOBAL": str(config_global),
            "GIT_CONFIG_SYSTEM": str(config_system),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_ASKPASS": str(self._empty_root / "no-askpass"),
            "GIT_ALLOW_PROTOCOL": (
                "https:file" if self.allow_file_transport_for_tests_only else "https"
            ),
            "GIT_TEMPLATE_DIR": str(templates),
            "GIT_ATTR_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0",
        }
        if os.name == "nt":
            for key in ("SYSTEMROOT", "SYSTEMDRIVE", "COMSPEC", "PATHEXT"):
                if os.environ.get(key):
                    env[key] = os.environ[key]
        if self.policy.http_proxy:
            env["HTTPS_PROXY"] = self.policy.http_proxy
            env["HTTP_PROXY"] = self.policy.http_proxy
            env["NO_PROXY"] = ""
        # Explicit extra environment is an integration escape hatch.  Never
        # allow it to restore Git config discovery, shell loaders or GIT_DIR.
        blocked = {
            "GIT_DIR",
            "GIT_COMMON_DIR",
            "GIT_NAMESPACE",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_CONFIG_PARAMETERS",
            "GIT_SSH",
            "GIT_SSH_COMMAND",
            "GIT_CONFIG_GLOBAL",
            "GIT_CONFIG_SYSTEM",
            "GIT_TERMINAL_PROMPT",
            "LD_PRELOAD",
            "NODE_OPTIONS",
        }
        for key, value in self.extra_env.items():
            if key not in blocked:
                env[key] = value

        git_config: list[tuple[str, str]] = [
            ("core.hooksPath", str(hooks)),
            ("core.fsmonitor", "false"),
            ("core.autocrlf", "false"),
            ("credential.helper", ""),
            ("http.followRedirects", "false"),
            ("http.maxRedirects", "0"),
            ("http.emptyAuth", "false"),
            ("http.delegation", "none"),
            ("protocol.ext.allow", "never"),
            (
                "protocol.file.allow",
                "always" if self.allow_file_transport_for_tests_only else "never",
            ),
        ]
        if auth_header:
            git_config.append(("http.extraHeader", auth_header))
        env["GIT_CONFIG_COUNT"] = str(len(git_config))
        for index, (key, value) in enumerate(git_config):
            env[f"GIT_CONFIG_KEY_{index}"] = key
            env[f"GIT_CONFIG_VALUE_{index}"] = value
        return env

    async def _run_git(
        self,
        args: Sequence[str],
        *,
        timeout: float,
        operation_dir: Path,
        auth_header: str | None = None,
        secrets: Sequence[str] = (),
    ) -> CommandResult:
        env = self._environment(operation_dir, auth_header)
        result = await self.runner(
            ["git", *args],
            cwd=self._cwd,
            env=env,
            timeout=timeout,
            max_output_bytes=self.policy.max_output_bytes,
        )
        if result.returncode != 0:
            safe_error = redact_git_error(result.stderr, *secrets)
            raise GitOperationError(
                f"Git command failed with exit code {result.returncode}",
                details={
                    "returncode": result.returncode,
                    "stderr": safe_error,
                },
            )
        if result.stdout_truncated:
            raise GitOutputTooLargeError("Git stdout exceeded the configured output limit")
        return result

    async def _resolve_commit(self, mirror: Path, revision: str, operation_dir: Path) -> str:
        result = await self._run_git(
            [
                f"--git-dir={mirror}",
                "rev-parse",
                "--verify",
                f"{revision}^{{commit}}",
            ],
            timeout=min(30.0, self.policy.pull_timeout_seconds),
            operation_dir=operation_dir,
        )
        sha = result.stdout.decode("ascii").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            raise GitOperationError("Git did not return a full commit SHA")
        return sha

    async def repository_size_bytes(self, mirror: Path) -> int:
        def measure() -> int:
            total = 0
            stack = [mirror]
            while stack:
                directory = stack.pop()
                with os.scandir(directory) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(Path(entry.path))
                            elif entry.is_file(follow_symlinks=False):
                                total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
            return total

        return await asyncio.to_thread(measure)

    async def _check_repository_size(self, mirror: Path) -> None:
        size = await self.repository_size_bytes(mirror)
        if size > self.policy.max_repository_bytes:
            raise GitRepositoryTooLargeError(
                "Managed Git mirror exceeds max_repository_bytes",
                details={"max_bytes": self.policy.max_repository_bytes, "actual_bytes": size},
            )

    async def _record(self, result: GitSyncResult) -> None:
        if self.store is None:
            return
        await self.store.record_git_sync(
            result.account_id,
            result.project_id,
            status=result.status,
            branch=result.branch,
            head_sha=result.head_sha,
            previous_head_sha=result.previous_head_sha,
            error=result.error,
        )

    def _auth_header(self, token: str | None) -> str | None:
        if not token:
            return None
        import base64

        # The provider supplies an opaque token; Basic is compatible with
        # common HTTPS Git hosts.  It only lives in the child environment.
        encoded = base64.b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
        return f"Authorization: Basic {encoded}"

    async def clone(
        self,
        account_id: str,
        project_id: str,
        git_url: str,
        branch: str = "main",
        *,
        token: str | None = None,
    ) -> GitSyncResult:
        """Clone a mirror and build its first manifest.

        Failures are sanitized, recorded as ``error`` and re-raised.  A failed
        new clone cannot leave a usable partial mirror at the managed path.
        """

        branch = validate_branch_name(branch)
        await validate_remote_url(
            git_url,
            self.policy,
            resolver=self.resolver,
            allow_file_transport_for_tests_only=self.allow_file_transport_for_tests_only,
        )
        mirror = self.mirror_path(account_id, project_id)
        started = self.clock()
        async with self.project_lock(account_id, project_id), self._slots:
            if mirror.exists():
                raise GitOperationError("Managed Git mirror already exists; use pull/retry")
            operation_dir = self._home_root / f"clone-{secrets.token_hex(12)}"
            operation_dir.mkdir(parents=True, exist_ok=False)
            header = self._auth_header(token)
            try:
                account_dir = mirror.parent
                account_dir.mkdir(parents=True, exist_ok=True)
                await self._run_git(
                    ["clone", "--mirror", "--", git_url, str(mirror)],
                    timeout=self.policy.clone_timeout_seconds,
                    operation_dir=operation_dir,
                    auth_header=header,
                    secrets=(token,),
                )
                await self._check_repository_size(mirror)
                head_sha = await self._resolve_commit(mirror, f"refs/heads/{branch}", operation_dir)
                files = await self._build_manifest(
                    mirror,
                    head_sha,
                    previous_sha=None,
                    operation_dir=operation_dir,
                )
                snapshot = await self._save_manifest(
                    account_id, project_id, branch, head_sha, files
                )
                result = GitSyncResult(
                    account_id=account_id,
                    project_id=project_id,
                    status="ready",
                    branch=branch,
                    head_sha=head_sha,
                    files=tuple(files),
                    snapshot=snapshot,
                    duration_seconds=max(0.0, self.clock() - started),
                    mirror_path=str(mirror),
                )
                await self._record(result)
                return result
            except Exception as exc:
                if mirror.exists():
                    await asyncio.to_thread(shutil.rmtree, mirror, ignore_errors=True)
                safe = redact_git_error(getattr(exc, "message", str(exc)), token)
                failure = GitSyncResult(
                    account_id=account_id,
                    project_id=project_id,
                    status="error",
                    branch=branch,
                    head_sha=None,
                    error=safe[:500],
                    duration_seconds=max(0.0, self.clock() - started),
                    mirror_path=str(mirror),
                )
                await self._record(failure)
                if isinstance(exc, GitServiceError):
                    raise
                raise GitOperationError("Git clone failed") from exc
            finally:
                await asyncio.to_thread(shutil.rmtree, operation_dir, ignore_errors=True)

    async def pull(
        self,
        account_id: str,
        project_id: str,
        branch: str = "main",
        *,
        token: str | None = None,
        git_url: str | None = None,
    ) -> GitSyncResult:
        """Fetch into an existing bare mirror and update the target ref."""

        branch = validate_branch_name(branch)
        if git_url is not None:
            await validate_remote_url(
                git_url,
                self.policy,
                resolver=self.resolver,
                allow_file_transport_for_tests_only=self.allow_file_transport_for_tests_only,
            )
        mirror = self.mirror_path(account_id, project_id)
        if not mirror.is_dir():
            raise GitMirrorNotFoundError("Project has no managed mirror; clone first")
        started = self.clock()
        async with self.project_lock(account_id, project_id), self._slots:
            operation_dir = self._home_root / f"pull-{secrets.token_hex(12)}"
            operation_dir.mkdir(parents=True, exist_ok=False)
            header = self._auth_header(token)
            previous_sha: str | None = None
            try:
                previous_sha = await self._resolve_commit(
                    mirror, f"refs/heads/{branch}", operation_dir
                )
                fetch_args = [
                    f"--git-dir={mirror}",
                    "fetch",
                    "--prune",
                    "origin",
                    f"+refs/heads/{branch}:refs/openviking/candidate",
                ]
                if git_url is not None:
                    # The validated URL is only a one-shot fetch target; do not
                    # persist credentials or overwrite the origin configuration.
                    fetch_args[3] = git_url
                await self._run_git(
                    fetch_args,
                    timeout=self.policy.pull_timeout_seconds,
                    operation_dir=operation_dir,
                    auth_header=header,
                    secrets=(token,),
                )
                await self._check_repository_size(mirror)
                head_sha = await self._resolve_commit(
                    mirror, "refs/openviking/candidate", operation_dir
                )
                files = await self._build_manifest(
                    mirror,
                    head_sha,
                    previous_sha=previous_sha,
                    operation_dir=operation_dir,
                )
                snapshot = await self._save_manifest(
                    account_id, project_id, branch, head_sha, files
                )
                update_args = [
                    f"--git-dir={mirror}",
                    "update-ref",
                    f"refs/heads/{branch}",
                    head_sha,
                ]
                if previous_sha is not None:
                    update_args.append(previous_sha)
                await self._run_git(
                    update_args,
                    timeout=min(30.0, self.policy.pull_timeout_seconds),
                    operation_dir=operation_dir,
                )
                result = GitSyncResult(
                    account_id=account_id,
                    project_id=project_id,
                    status="ready",
                    branch=branch,
                    head_sha=head_sha,
                    previous_head_sha=previous_sha,
                    files=tuple(files),
                    snapshot=snapshot,
                    duration_seconds=max(0.0, self.clock() - started),
                    mirror_path=str(mirror),
                )
                await self._record(result)
                return result
            except Exception as exc:
                safe = redact_git_error(getattr(exc, "message", str(exc)), token)
                failure = GitSyncResult(
                    account_id=account_id,
                    project_id=project_id,
                    status="error",
                    branch=branch,
                    # Preserve the last successful commit in reported state.
                    head_sha=previous_sha,
                    previous_head_sha=previous_sha,
                    error=safe[:500],
                    duration_seconds=max(0.0, self.clock() - started),
                    mirror_path=str(mirror),
                )
                await self._record(failure)
                if isinstance(exc, GitServiceError):
                    raise
                raise GitOperationError("Git fetch failed") from exc
            finally:
                await asyncio.to_thread(shutil.rmtree, operation_dir, ignore_errors=True)

    async def _build_manifest(
        self,
        mirror: Path,
        head_sha: str,
        *,
        previous_sha: str | None,
        operation_dir: Path,
    ) -> list[GitTreeEntry]:
        tree = await self._run_git(
            [
                f"--git-dir={mirror}",
                "ls-tree",
                "-r",
                "-l",
                "-z",
                "--full-tree",
                head_sha,
                "--",
            ],
            timeout=min(60.0, self.policy.pull_timeout_seconds),
            operation_dir=operation_dir,
        )
        entries = parse_ls_tree(tree.stdout, max_files=self.policy.max_files)
        if previous_sha and previous_sha != head_sha:
            diff = await self._run_git(
                [
                    f"--git-dir={mirror}",
                    "diff",
                    "--name-status",
                    "--no-renames",
                    "-z",
                    previous_sha,
                    head_sha,
                    "--",
                ],
                timeout=min(60.0, self.policy.pull_timeout_seconds),
                operation_dir=operation_dir,
            )
            entries = parse_name_status(diff.stdout, entries)
        if len(entries) > self.policy.max_files:
            raise GitOutputTooLargeError(
                "Git tree and deleted entries exceed max_files_per_snapshot",
                details={"max_files": self.policy.max_files, "actual_files": len(entries)},
            )
        return entries

    async def _save_manifest(
        self,
        account_id: str,
        project_id: str,
        branch: str,
        head_sha: str,
        files: Sequence[GitTreeEntry],
    ) -> Mapping[str, Any] | None:
        if self.manifest_service is None:
            return None
        submission = await self.manifest_service.save_git_snapshot(
            account_id,
            project_id,
            [entry.to_manifest_file() for entry in files],
            branch=branch,
            head_sha=head_sha,
        )
        return submission.snapshot


# Spec-facing alias: section 7 calls the domain object ProjectGitService.
GitService = ProjectGitService
