# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Validation and ingestion for project file manifests.

The service deliberately never receives source contents.  It validates metadata,
normalizes repository-relative paths, applies mandatory ignore rules, verifies
the canonical manifest hash, and persists snapshot/file rows through a small
store protocol.

Canonical hash
--------------
``manifest_hash`` is the SHA-256 of UTF-8 canonical JSON for **all normalized
reported file entries**, before ignore/untracked filtering.  Entries are sorted
by path and each entry is represented by::

    [path, type, size, blob_sha, content_sha256, status, language]

The JSON document is ``{"version": 1, "files": [...]}`` serialized with
``sort_keys=True, separators=(",", ":"), ensure_ascii=False``.  The public
``compute_manifest_hash`` helper implements this exact algorithm.  Both a bare
64-character hex digest and ``sha256:<digest>`` are accepted in requests.
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence, runtime_checkable

from openviking_cli.exceptions import OpenVikingError

DEFAULT_MAX_PATH_LENGTH = 1024
DEFAULT_MAX_REQUEST_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_PART_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
MAX_FILES_PER_REQUEST = 5000
MAX_UPLOAD_PARTS = 10_000
UPLOAD_TTL_SECONDS = 24 * 60 * 60

_SHA256_RE = re.compile(r"^(?:sha256:)?([0-9a-fA-F]{64})$")
_BLOB_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
_HEAD_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_WORKSPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,255}$")
_PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

_DIRECTORY_IGNORE_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "bower_components",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".coverage",
        ".next",
        ".nuxt",
        ".turbo",
        "dist",
        "build",
        "out",
        "target",
        "coverage",
        "htmlcov",
    }
)
_FILE_IGNORE_NAMES = frozenset(
    {
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".pgpass",
        ".htpasswd",
        ".dockercfg",
        "credentials",
        "credentials.json",
        "config.local.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
    }
)
_SECRET_SUFFIXES = frozenset(
    {
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".crt",
        ".cer",
        ".der",
        ".jks",
        ".keystore",
        ".ppk",
        ".ovpn",
    }
)
_CLIENT_CONFIG_PARTS = frozenset({".openviking", ".claude", ".codex", ".qoder"})
_CLIENT_CONFIG_NAMES = frozenset(
    {
        "config.json",
        "config.local.json",
        "credentials.json",
        "auth.json",
        "settings.local.json",
    }
)

_STATUS_ALIASES = {
    "a": "added",
    "added": "added",
    "??": "untracked",
    "untracked": "untracked",
    "m": "modified",
    "modified": "modified",
    "t": "modified",
    "d": "deleted",
    "deleted": "deleted",
    "r": "renamed",
    "renamed": "renamed",
    "c": "copied",
    "copied": "copied",
    "u": "unmerged",
    "unmerged": "unmerged",
    "unchanged": "unchanged",
}
_FILE_TYPES = frozenset({"file", "directory", "symlink"})
_TYPE_ALIASES = {
    "blob": "file",
    "tree": "directory",
    "commit": "file",
    "submodule": "file",
}


class ManifestServiceError(OpenVikingError):
    """Base error carrying an integration-facing HTTP status hint."""

    code = "MANIFEST_ERROR"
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


class ManifestValidationError(ManifestServiceError):
    code = "MANIFEST_INVALID"
    http_status = 400


class ManifestPathError(ManifestValidationError, ValueError):
    code = "MANIFEST_INVALID_PATH"


class ManifestTooLargeError(ManifestServiceError):
    code = "MANIFEST_TOO_LARGE"
    http_status = 412


class ManifestBatchTooLargeError(ManifestServiceError):
    code = "MANIFEST_BATCH_TOO_LARGE"
    http_status = 413


class ManifestHashMismatchError(ManifestValidationError):
    code = "MANIFEST_HASH_MISMATCH"


class ManifestUploadNotFoundError(ManifestServiceError):
    code = "MANIFEST_UPLOAD_NOT_FOUND"
    http_status = 404


class ManifestUploadConflictError(ManifestServiceError):
    code = "MANIFEST_UPLOAD_CONFLICT"
    http_status = 409


@dataclass(frozen=True)
class ManifestFile:
    """One metadata row; source contents are intentionally absent."""

    path: str
    type: str = "file"
    size: int = 0
    blob_sha: str | None = None
    content_sha256: str | None = None
    status: str | None = None
    language: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _snapshot_to_mapping(value: Any) -> Mapping[str, Any]:
    """Accept mappings, shared Pydantic records and dataclass store results."""

    if isinstance(value, Mapping):
        return value
    if hasattr(value, "model_dump"):
        dumped = value.model_dump(mode="json")
        if isinstance(dumped, Mapping):
            return dumped
    if hasattr(value, "to_dict"):
        dumped = value.to_dict()
        if isinstance(dumped, Mapping):
            return dumped
    try:
        return asdict(value)
    except (TypeError, ValueError) as exc:
        raise ManifestServiceError("Store returned an unsupported snapshot record") from exc


@dataclass(frozen=True)
class ManifestSubmission:
    """Result of an idempotent direct or uploaded snapshot submission."""

    snapshot: Mapping[str, Any]
    files: tuple[ManifestFile, ...] = ()
    idempotent: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.snapshot, Mapping):
            object.__setattr__(self, "snapshot", _snapshot_to_mapping(self.snapshot))

    @property
    def snapshot_id(self) -> str:
        return str(self.snapshot["snapshot_id"])

    def __getitem__(self, key: str) -> Any:
        return self.snapshot[key]


@dataclass(frozen=True)
class ManifestUpload:
    """Public upload state; local filesystem paths are not exposed."""

    upload_id: str
    snapshot_id: str
    status: str
    part_count: int
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@runtime_checkable
class ManifestStore(Protocol):
    """Persistence adapter required by :class:`ManifestService`.

    ``create_snapshot`` must atomically create a snapshot and any supplied file
    rows.  ``complete_snapshot`` must atomically transition ``receiving`` to
    ``ready`` and replace/insert the supplied file rows.  ``find_snapshot`` must
    apply account/project scope and all supplied identity filters.  The optional
    ``fail_snapshot`` and ``prune_snapshots`` methods are used when available.
    """

    async def find_snapshot(
        self,
        account_id: str,
        project_id: str,
        **filters: Any,
    ) -> Mapping[str, Any] | None: ...

    async def create_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot: Mapping[str, Any],
        files: Sequence[Mapping[str, Any]] = (),
    ) -> Mapping[str, Any] | None: ...

    async def complete_snapshot(
        self,
        account_id: str,
        project_id: str,
        snapshot_id: str,
        snapshot: Mapping[str, Any],
        files: Sequence[Mapping[str, Any]],
    ) -> Mapping[str, Any] | None: ...


def _safe_identifier(value: str, name: str, *, project: bool = False) -> str:
    pattern = _PROJECT_ID_RE if project else _SAFE_SEGMENT_RE
    if not isinstance(value, str) or not pattern.fullmatch(value) or value in {".", ".."}:
        raise ManifestValidationError(f"Invalid {name}", details={"field": name})
    return value


def normalize_manifest_path(raw: Any, *, max_length: int = DEFAULT_MAX_PATH_LENGTH) -> str:
    """Return a safe repository-relative POSIX path without touching the FS.

    Backslashes are treated as separators for cross-platform safety.  Absolute
    paths, UNC paths, drive/ADS prefixes, NUL/control characters and ``..``
    traversal are rejected.  Empty and ``.`` segments are collapsed.
    """

    if not isinstance(raw, str) or not raw:
        raise ManifestPathError("Manifest path must be a non-empty string")
    if len(raw) > max_length:
        raise ManifestPathError(
            "Manifest path is too long",
            details={"max_length": max_length},
        )
    if any(ord(char) < 32 or ord(char) == 127 for char in raw):
        raise ManifestPathError("Manifest path contains control characters")
    if raw.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", raw):
        raise ManifestPathError("Manifest path must be relative")
    if ":" in raw:
        raise ManifestPathError("Manifest path contains a drive or alternate stream prefix")

    normalized_input = raw.replace("\\", "/")
    parts: list[str] = []
    for segment in normalized_input.split("/"):
        if segment in {"", "."}:
            continue
        if segment == "..":
            raise ManifestPathError("Manifest path must not contain '..'")
        parts.append(segment)

    if not parts:
        raise ManifestPathError("Manifest path does not name a file")
    normalized = "/".join(parts)
    if len(normalized) > max_length or len(normalized.encode("utf-8")) > max_length * 4:
        raise ManifestPathError("Manifest path is too long")
    return normalized


def normalize_git_root_relative(raw: Any) -> str:
    if raw is None or raw in {"", "."}:
        return ""
    return normalize_manifest_path(raw)


def _custom_pattern_matches(path: str, parts: Sequence[str], pattern: str) -> bool:
    pattern = pattern.replace("\\", "/").strip()
    if not pattern or pattern.startswith("!"):
        raise ManifestValidationError(
            "Ignore patterns must be non-empty and cannot use negation",
            details={"reason": "unsupported_ignore_pattern"},
        )
    directory_only = pattern.endswith("/")
    pattern = pattern.strip("/")
    if not pattern:
        return False
    if directory_only:
        directory = pattern.rstrip("/")
        if "/" in directory:
            return path == directory or path.startswith(directory + "/")
        return any(fnmatch.fnmatchcase(part.lower(), directory.lower()) for part in parts[:-1]) or (
            bool(parts) and fnmatch.fnmatchcase(parts[0].lower(), directory.lower())
        )
    if "/" in pattern:
        return fnmatch.fnmatchcase(path.lower(), pattern.lower()) or path.lower().startswith(
            pattern.lower().rstrip("/*") + "/"
        )
    return any(fnmatch.fnmatchcase(part.lower(), pattern.lower()) for part in parts)


def is_ignored_manifest_path(path: str, extra_patterns: Sequence[str] = ()) -> bool:
    """Apply mandatory secret/dependency/build ignores plus custom patterns.

    Mandatory rules cannot be negated by repository metadata or custom patterns.
    ``extra_patterns`` supports simple Gitignore-like directory, basename and
    glob patterns; it intentionally does not implement negation.
    """

    normalized = normalize_manifest_path(path)
    parts = normalized.split("/")
    lowered = [part.lower() for part in parts]
    if any(part in _DIRECTORY_IGNORE_NAMES for part in lowered[:-1]):
        return True
    if lowered[-1] in _DIRECTORY_IGNORE_NAMES or lowered[-1] in _FILE_IGNORE_NAMES:
        return True
    basename = lowered[-1]
    if basename.startswith(".env"):
        return True
    if Path(basename).suffix in _SECRET_SUFFIXES:
        return True
    if basename.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")):
        return True
    if (
        any(part in _CLIENT_CONFIG_PARTS for part in lowered[:-1])
        and basename in _CLIENT_CONFIG_NAMES
    ):
        return True
    if (
        len(parts) >= 2
        and lowered[-2] == ".openviking"
        and basename.startswith(("credential", "auth"))
    ):
        return True
    return any(_custom_pattern_matches(normalized, parts, pattern) for pattern in extra_patterns)


def _normalize_optional_sha(value: Any, *, kind: str) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ManifestValidationError(f"{kind} must be a string or null")
    if kind == "content_sha256":
        match = _SHA256_RE.fullmatch(value)
        if not match:
            raise ManifestValidationError("content_sha256 must be a SHA-256 hex digest")
        return match.group(1).lower()
    if not _BLOB_SHA_RE.fullmatch(value):
        raise ManifestValidationError(f"{kind} must be a Git object ID")
    return value.lower()


def normalize_manifest_file(
    item: ManifestFile | Mapping[str, Any],
    *,
    max_path_length: int = DEFAULT_MAX_PATH_LENGTH,
) -> ManifestFile:
    if isinstance(item, ManifestFile):
        raw: Mapping[str, Any] = asdict(item)
    elif isinstance(item, Mapping):
        raw = item
    else:
        raise ManifestValidationError("Each manifest file must be an object")

    path = normalize_manifest_path(raw.get("path"), max_length=max_path_length)
    file_type = raw.get("type") or "file"
    file_type = _TYPE_ALIASES.get(str(file_type).lower(), str(file_type).lower())
    if file_type not in _FILE_TYPES:
        raise ManifestValidationError(
            "Unsupported manifest file type",
            details={"path": path, "reason": "invalid_type"},
        )

    size = raw.get("size", 0)
    if size is None:
        size = 0
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise ManifestValidationError(
            "Manifest file size must be a non-negative integer",
            details={"path": path},
        )

    status_value = raw.get("status")
    status = None
    if status_value not in (None, ""):
        status = _STATUS_ALIASES.get(str(status_value).lower())
        if status is None:
            raise ManifestValidationError(
                "Unsupported manifest file status",
                details={"path": path, "reason": "invalid_status"},
            )

    language = raw.get("language")
    if language in (None, ""):
        language = None
    elif not isinstance(language, str) or len(language) > 64:
        raise ManifestValidationError("language must be at most 64 characters")
    else:
        language = language.lower()

    return ManifestFile(
        path=path,
        type=file_type,
        size=size,
        blob_sha=_normalize_optional_sha(raw.get("blob_sha"), kind="blob_sha"),
        content_sha256=_normalize_optional_sha(raw.get("content_sha256"), kind="content_sha256"),
        status=status,
        language=language,
    )


def normalize_file_collection(
    files: Sequence[ManifestFile | Mapping[str, Any]],
    *,
    max_files: int | None = None,
    max_path_length: int = DEFAULT_MAX_PATH_LENGTH,
) -> list[ManifestFile]:
    if not isinstance(files, Sequence) or isinstance(files, (str, bytes, bytearray)):
        raise ManifestValidationError("files must be an array")
    normalized: list[ManifestFile] = []
    seen: set[str] = set()
    for index, item in enumerate(files):
        try:
            entry = normalize_manifest_file(item, max_path_length=max_path_length)
        except ManifestServiceError as exc:
            details = dict(exc.details)
            details.setdefault("file_index", index)
            exc.details = details
            raise
        if entry.path in seen:
            raise ManifestValidationError(
                "Duplicate normalized manifest path",
                details={"file_index": index},
            )
        seen.add(entry.path)
        normalized.append(entry)
    if max_files is not None and len(normalized) > max_files:
        raise ManifestTooLargeError(
            "Manifest exceeds the configured snapshot file limit",
            details={"max_files": max_files, "actual_files": len(normalized)},
        )
    return normalized


def canonical_file_entries(files: Sequence[ManifestFile]) -> list[list[Any]]:
    return [
        [
            entry.path,
            entry.type,
            entry.size,
            entry.blob_sha,
            entry.content_sha256,
            entry.status,
            entry.language,
        ]
        for entry in sorted(files, key=lambda item: item.path)
    ]


def compute_manifest_hash(
    files: Sequence[ManifestFile | Mapping[str, Any]],
    *,
    max_path_length: int = DEFAULT_MAX_PATH_LENGTH,
) -> str:
    """Compute the documented canonical hash over all reported entries."""

    normalized = normalize_file_collection(files, max_path_length=max_path_length)
    document = {"version": 1, "files": canonical_file_entries(normalized)}
    encoded = json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_expected_hash(value: Any) -> str:
    match = _SHA256_RE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ManifestHashMismatchError("manifest_hash must be a SHA-256 digest")
    return match.group(1).lower()


def verify_manifest_hash(
    files: Sequence[ManifestFile],
    expected: Any,
    *,
    max_path_length: int = DEFAULT_MAX_PATH_LENGTH,
) -> str:
    expected_hash = normalize_expected_hash(expected)
    actual = compute_manifest_hash(files, max_path_length=max_path_length)
    if not hmac.compare_digest(actual, expected_hash):
        raise ManifestHashMismatchError(
            "manifest_hash does not match the normalized file collection",
            details={"expected": expected_hash, "actual": actual},
        )
    return actual


def validate_request_size(raw_size: int | None, max_bytes: int) -> None:
    if raw_size is not None and raw_size > max_bytes:
        raise ManifestBatchTooLargeError(
            "Manifest request body is too large",
            details={"max_bytes": max_bytes, "actual_bytes": raw_size},
        )


def validate_branch(branch: Any, *, required: bool = False) -> str | None:
    if branch in (None, "") and not required:
        return None
    if not isinstance(branch, str) or not branch or len(branch) > 200:
        raise ManifestValidationError("branch must be a string of at most 200 characters")
    if (
        branch.startswith("-")
        or branch.startswith("/")
        or "\\" in branch
        or any(ord(char) < 32 or ord(char) == 127 for char in branch)
        or ".." in branch
        or "@{" in branch
        or branch.endswith((".", ".lock", "/"))
        or "//" in branch
    ):
        raise ManifestValidationError("branch contains invalid Git ref characters")
    return branch


def validate_head_sha(head_sha: Any, *, required: bool = True) -> str | None:
    if head_sha in (None, "") and not required:
        return None
    if not isinstance(head_sha, str) or not _HEAD_SHA_RE.fullmatch(head_sha):
        raise ManifestValidationError("head_sha must contain 7 to 64 hexadecimal characters")
    return head_sha.lower()


def validate_workspace_id(workspace_id: Any, *, required: bool = True) -> str | None:
    if workspace_id in (None, "") and not required:
        return None
    if not isinstance(workspace_id, str) or not _WORKSPACE_RE.fullmatch(workspace_id):
        raise ManifestValidationError(
            "workspace_id must be a safe identifier of at most 128 characters"
        )
    return workspace_id


class ManifestService:
    """Validate local/Git snapshots and manage resumable local uploads.

    ``clock`` is an injectable epoch-seconds callable used for timestamps and
    upload expiry.  ``temp_root`` is server-controlled and must not be a user
    source directory.
    """

    def __init__(
        self,
        store: ManifestStore,
        *,
        temp_root: str | os.PathLike[str],
        max_files_per_snapshot: int = 5000,
        local_snapshot_versions: int = 5,
        max_files_per_request: int = MAX_FILES_PER_REQUEST,
        max_path_length: int = DEFAULT_MAX_PATH_LENGTH,
        max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES,
        max_snapshot_bytes: int = DEFAULT_MAX_SNAPSHOT_BYTES,
        max_part_bytes: int = DEFAULT_MAX_PART_BYTES,
        ignore_patterns: Sequence[str] = (),
        clock: Callable[[], float] = time.time,
        upload_ttl_seconds: int = UPLOAD_TTL_SECONDS,
    ) -> None:
        if max_files_per_snapshot < 1:
            raise ValueError("max_files_per_snapshot must be positive")
        self.store = store
        self.temp_root = Path(temp_root) / "project-manifest-uploads"
        self.max_files_per_snapshot = max_files_per_snapshot
        self.local_snapshot_versions = local_snapshot_versions
        self.max_files_per_request = max_files_per_request
        self.max_path_length = max_path_length
        self.max_request_bytes = max_request_bytes
        self.max_snapshot_bytes = max_snapshot_bytes
        self.max_part_bytes = max_part_bytes
        self.ignore_patterns = tuple(ignore_patterns)
        self.clock = clock
        self.upload_ttl_seconds = upload_ttl_seconds

    def _now_iso(self) -> str:
        # Epoch conversion keeps the injected clock simple and deterministic.
        from datetime import datetime, timezone

        return datetime.fromtimestamp(self.clock(), tz=timezone.utc).isoformat()

    def _upload_dir(self, account_id: str, project_id: str, upload_id: str) -> Path:
        account = _safe_identifier(account_id, "account_id")
        project = _safe_identifier(project_id, "project_id", project=True)
        if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
            raise ManifestUploadNotFoundError("Upload session not found")
        root = (self.temp_root / account / project).resolve()
        directory = (root / upload_id).resolve()
        if directory.parent != root:
            raise ManifestUploadNotFoundError("Upload session not found")
        return directory

    def _metadata_path(self, directory: Path) -> Path:
        return directory / "upload.json"

    def _read_metadata(self, directory: Path) -> dict[str, Any]:
        path = self._metadata_path(directory)
        try:
            metadata = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError) as exc:
            raise ManifestUploadNotFoundError("Upload session not found") from exc
        if not isinstance(metadata, dict):
            raise ManifestUploadNotFoundError("Upload session not found")
        return metadata

    def _write_metadata(self, directory: Path, metadata: Mapping[str, Any]) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        target = self._metadata_path(directory)
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(
            json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(temporary, target)

    def _load_owned_upload(
        self,
        account_id: str,
        project_id: str,
        owner_user_id: str,
        upload_id: str,
        *,
        allow_terminal: bool = False,
    ) -> tuple[Path, dict[str, Any]]:
        _safe_identifier(owner_user_id, "owner_user_id")
        directory = self._upload_dir(account_id, project_id, upload_id)
        metadata = self._read_metadata(directory)
        if metadata.get("owner_user_id") != owner_user_id:
            # Do not reveal whether another user's upload exists.
            raise ManifestUploadNotFoundError("Upload session not found")
        expires_at = metadata.get("expires_at_epoch", 0)
        if (
            not allow_terminal
            and metadata.get("status") == "receiving"
            and expires_at < self.clock()
        ):
            metadata["status"] = "failed"
            metadata["error"] = "upload_expired"
            metadata["updated_at"] = self._now_iso()
            self._write_metadata(directory, metadata)
            raise ManifestUploadConflictError("Upload session has expired")
        return directory, metadata

    def _upload_state(
        self, upload_id: str, metadata: Mapping[str, Any], directory: Path
    ) -> ManifestUpload:
        parts = list(directory.glob("part-*.bin"))
        return ManifestUpload(
            upload_id=upload_id,
            snapshot_id=str(metadata["snapshot_id"]),
            status=str(metadata["status"]),
            part_count=len(parts),
            created_at=str(metadata["created_at"]),
            updated_at=str(metadata["updated_at"]),
        )

    def _build_snapshot(
        self,
        *,
        account_id: str,
        project_id: str,
        source: str,
        owner_user_id: str | None,
        workspace_id: str | None,
        git_root_relative: str,
        branch: str | None,
        head_sha: str | None,
        dirty: bool | None,
        manifest_hash: str,
        status: str,
        file_count: int,
        reported_file_count: int,
        ignored_file_count: int,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        now = self._now_iso()
        return {
            "snapshot_id": snapshot_id or f"mfs_{secrets.token_hex(16)}",
            "account_id": account_id,
            "project_id": project_id,
            "source": source,
            "owner_user_id": owner_user_id,
            "workspace_id": workspace_id,
            "git_root_relative": git_root_relative,
            "branch": branch,
            "head_sha": head_sha,
            "commit_sha": head_sha,
            "dirty": bool(dirty),
            "manifest_hash": manifest_hash,
            "status": status,
            "file_count": file_count,
            "reported_file_count": reported_file_count,
            "ignored_file_count": ignored_file_count,
            "created_at": now,
            "completed_at": now if status == "ready" else None,
        }

    def _file_rows(
        self,
        snapshot_id: str,
        project_id: str,
        files: Sequence[ManifestFile],
    ) -> list[dict[str, Any]]:
        rows = []
        for entry in files:
            row = entry.to_dict()
            row.update({"snapshot_id": snapshot_id, "project_id": project_id})
            rows.append(row)
        return rows

    def _filter_stored_files(
        self,
        files: Sequence[ManifestFile],
        *,
        include_untracked: bool,
    ) -> tuple[list[ManifestFile], int]:
        retained: list[ManifestFile] = []
        ignored = 0
        for entry in files:
            if is_ignored_manifest_path(entry.path, self.ignore_patterns):
                ignored += 1
                continue
            if not include_untracked and entry.status == "untracked":
                ignored += 1
                continue
            retained.append(entry)
        retained.sort(key=lambda item: item.path)
        return retained, ignored

    async def _find_existing(
        self,
        account_id: str,
        project_id: str,
        *,
        source: str,
        owner_user_id: str | None,
        workspace_id: str | None,
        head_sha: str | None,
        manifest_hash: str,
    ) -> Mapping[str, Any] | None:
        return await self.store.find_snapshot(
            account_id,
            project_id,
            source=source,
            owner_user_id=owner_user_id,
            workspace_id=workspace_id,
            head_sha=head_sha,
            manifest_hash=manifest_hash,
            status="ready",
        )

    async def submit_local_manifest(
        self,
        account_id: str,
        project_id: str,
        owner_user_id: str,
        payload: Mapping[str, Any],
        *,
        raw_size: int | None = None,
    ) -> ManifestSubmission:
        """Validate and persist a complete single-request local snapshot.

        The authenticated account/project/owner must be supplied by the router;
        any owner fields inside ``payload`` are ignored for persistence scope.
        """

        _safe_identifier(account_id, "account_id")
        _safe_identifier(project_id, "project_id", project=True)
        _safe_identifier(owner_user_id, "owner_user_id")
        if not isinstance(payload, Mapping):
            raise ManifestValidationError("Manifest request must be an object")
        validate_request_size(raw_size, self.max_request_bytes)

        raw_files = payload.get("files")
        if not isinstance(raw_files, Sequence) or isinstance(raw_files, (str, bytes, bytearray)):
            raise ManifestValidationError("files must be an array")
        if len(raw_files) > self.max_files_per_snapshot:
            raise ManifestTooLargeError(
                "Manifest exceeds max_files_per_snapshot",
                details={
                    "max_files": self.max_files_per_snapshot,
                    "actual_files": len(raw_files),
                },
            )
        if len(raw_files) > self.max_files_per_request:
            raise ManifestBatchTooLargeError(
                "More than 5000 entries must use resumable upload",
                details={
                    "max_files_per_request": self.max_files_per_request,
                    "actual_files": len(raw_files),
                },
            )

        files = normalize_file_collection(
            raw_files,
            max_path_length=self.max_path_length,
        )
        manifest_hash = verify_manifest_hash(
            files,
            payload.get("manifest_hash"),
            max_path_length=self.max_path_length,
        )
        workspace_id = validate_workspace_id(payload.get("workspace_id"), required=True)
        head_sha = validate_head_sha(payload.get("head_sha"), required=True)
        branch = validate_branch(payload.get("branch"))
        git_root = normalize_git_root_relative(payload.get("git_root_relative"))
        include_untracked = payload.get("include_untracked", False)
        if not isinstance(include_untracked, bool):
            raise ManifestValidationError("include_untracked must be a boolean")
        dirty = payload.get("dirty")
        if dirty is not None and not isinstance(dirty, bool):
            raise ManifestValidationError("dirty must be a boolean")

        existing = await self._find_existing(
            account_id,
            project_id,
            source="local",
            owner_user_id=owner_user_id,
            workspace_id=workspace_id,
            head_sha=head_sha,
            manifest_hash=manifest_hash,
        )
        if existing is not None:
            return ManifestSubmission(existing, idempotent=True)

        retained, ignored = self._filter_stored_files(
            files,
            include_untracked=include_untracked,
        )
        snapshot = self._build_snapshot(
            account_id=account_id,
            project_id=project_id,
            source="local",
            owner_user_id=owner_user_id,
            workspace_id=workspace_id,
            git_root_relative=git_root,
            branch=branch,
            head_sha=head_sha,
            dirty=dirty,
            manifest_hash=manifest_hash,
            status="ready",
            file_count=len(retained),
            reported_file_count=len(files),
            ignored_file_count=ignored,
        )
        stored = await self.store.create_snapshot(
            account_id,
            project_id,
            snapshot,
            self._file_rows(snapshot["snapshot_id"], project_id, retained),
        )
        await self._prune_local(account_id, project_id, owner_user_id, workspace_id)
        return ManifestSubmission(stored or snapshot, tuple(retained), idempotent=False)

    async def save_git_snapshot(
        self,
        account_id: str,
        project_id: str,
        files: Sequence[ManifestFile | Mapping[str, Any]],
        *,
        branch: str,
        head_sha: str,
        manifest_hash: str | None = None,
        dirty: bool | None = False,
    ) -> ManifestSubmission:
        """Persist a ready Git-tree snapshot after GitService validation."""

        _safe_identifier(account_id, "account_id")
        _safe_identifier(project_id, "project_id", project=True)
        normalized = normalize_file_collection(
            files,
            max_files=self.max_files_per_snapshot,
            max_path_length=self.max_path_length,
        )
        actual_hash = (
            verify_manifest_hash(
                normalized,
                manifest_hash,
                max_path_length=self.max_path_length,
            )
            if manifest_hash is not None
            else compute_manifest_hash(
                normalized,
                max_path_length=self.max_path_length,
            )
        )
        head_sha = validate_head_sha(head_sha, required=True)
        branch = validate_branch(branch, required=True)
        existing = await self._find_existing(
            account_id,
            project_id,
            source="git",
            owner_user_id=None,
            workspace_id=None,
            head_sha=head_sha,
            manifest_hash=actual_hash,
        )
        if existing is not None:
            return ManifestSubmission(existing, idempotent=True)
        retained, ignored = self._filter_stored_files(normalized, include_untracked=True)
        snapshot = self._build_snapshot(
            account_id=account_id,
            project_id=project_id,
            source="git",
            owner_user_id=None,
            workspace_id=None,
            git_root_relative="",
            branch=branch,
            head_sha=head_sha,
            dirty=dirty,
            manifest_hash=actual_hash,
            status="ready",
            file_count=len(retained),
            reported_file_count=len(normalized),
            ignored_file_count=ignored,
        )
        stored = await self.store.create_snapshot(
            account_id,
            project_id,
            snapshot,
            self._file_rows(snapshot["snapshot_id"], project_id, retained),
        )
        return ManifestSubmission(stored or snapshot, tuple(retained))

    async def _prune_local(
        self,
        account_id: str,
        project_id: str,
        owner_user_id: str,
        workspace_id: str | None,
    ) -> None:
        prune = getattr(self.store, "prune_snapshots", None)
        if prune is None:
            return
        await prune(
            account_id,
            project_id,
            source="local",
            owner_user_id=owner_user_id,
            workspace_id=workspace_id,
            keep=self.local_snapshot_versions,
        )

    async def create_upload(
        self,
        account_id: str,
        project_id: str,
        owner_user_id: str,
        payload: Mapping[str, Any],
    ) -> ManifestUpload:
        """Create a server-side resumable upload and a ``receiving`` snapshot."""

        _safe_identifier(account_id, "account_id")
        _safe_identifier(project_id, "project_id", project=True)
        _safe_identifier(owner_user_id, "owner_user_id")
        if not isinstance(payload, Mapping):
            raise ManifestValidationError("Upload metadata must be an object")
        manifest_hash = normalize_expected_hash(payload.get("manifest_hash"))
        workspace_id = validate_workspace_id(payload.get("workspace_id"), required=True)
        head_sha = validate_head_sha(payload.get("head_sha"), required=True)
        branch = validate_branch(payload.get("branch"))
        git_root = normalize_git_root_relative(payload.get("git_root_relative"))
        include_untracked = payload.get("include_untracked", False)
        if not isinstance(include_untracked, bool):
            raise ManifestValidationError("include_untracked must be a boolean")

        upload_id = secrets.token_hex(16)
        snapshot = self._build_snapshot(
            account_id=account_id,
            project_id=project_id,
            source="local",
            owner_user_id=owner_user_id,
            workspace_id=workspace_id,
            git_root_relative=git_root,
            branch=branch,
            head_sha=head_sha,
            dirty=payload.get("dirty") if isinstance(payload.get("dirty"), bool) else None,
            manifest_hash=manifest_hash,
            status="receiving",
            file_count=0,
            reported_file_count=0,
            ignored_file_count=0,
        )
        directory = self._upload_dir(account_id, project_id, upload_id)
        self._write_metadata(
            directory,
            {
                "format_version": 1,
                "upload_id": upload_id,
                "snapshot_id": snapshot["snapshot_id"],
                "account_id": account_id,
                "project_id": project_id,
                "owner_user_id": owner_user_id,
                "workspace_id": workspace_id,
                "git_root_relative": git_root,
                "branch": branch,
                "head_sha": head_sha,
                "dirty": snapshot["dirty"],
                "include_untracked": include_untracked,
                "manifest_hash": manifest_hash,
                "status": "receiving",
                "created_at": snapshot["created_at"],
                "updated_at": snapshot["created_at"],
                "expires_at_epoch": self.clock() + self.upload_ttl_seconds,
            },
        )
        await self.store.create_snapshot(account_id, project_id, snapshot, ())
        return ManifestUpload(
            upload_id=upload_id,
            snapshot_id=snapshot["snapshot_id"],
            status="receiving",
            part_count=0,
            created_at=snapshot["created_at"],
            updated_at=snapshot["created_at"],
        )

    async def upload_part(
        self,
        account_id: str,
        project_id: str,
        owner_user_id: str,
        upload_id: str,
        part_no: int,
        data: bytes | bytearray | memoryview,
    ) -> ManifestUpload:
        if isinstance(part_no, bool) or not isinstance(part_no, int):
            raise ManifestValidationError("part_no must be an integer")
        if not 1 <= part_no <= MAX_UPLOAD_PARTS:
            raise ManifestValidationError(
                "part_no is out of range",
                details={"min": 1, "max": MAX_UPLOAD_PARTS},
            )
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ManifestValidationError("Upload part must be bytes")
        raw = bytes(data)
        if len(raw) > self.max_part_bytes:
            raise ManifestBatchTooLargeError(
                "Upload part is too large",
                details={"max_bytes": self.max_part_bytes, "actual_bytes": len(raw)},
            )
        directory, metadata = self._load_owned_upload(
            account_id, project_id, owner_user_id, upload_id
        )
        if metadata["status"] != "receiving":
            raise ManifestUploadConflictError(
                "Upload is already complete or failed",
                details={"status": metadata["status"]},
            )
        existing_bytes = sum(
            path.stat().st_size for path in directory.glob("part-*.bin") if path.is_file()
        )
        target = directory / f"part-{part_no:08d}.bin"
        previous_size = target.stat().st_size if target.is_file() else 0
        if existing_bytes - previous_size + len(raw) > self.max_snapshot_bytes:
            raise ManifestTooLargeError(
                "Combined manifest upload exceeds max_snapshot_bytes",
                details={"max_bytes": self.max_snapshot_bytes},
            )
        temporary = target.with_suffix(".tmp")
        temporary.write_bytes(raw)
        os.replace(temporary, target)
        metadata["updated_at"] = self._now_iso()
        self._write_metadata(directory, metadata)
        return self._upload_state(upload_id, metadata, directory)

    def _read_uploaded_files(self, directory: Path) -> list[Any]:
        parts = sorted(directory.glob("part-*.bin"))
        if not parts:
            raise ManifestValidationError("Upload contains no parts")
        expected_numbers = list(range(1, len(parts) + 1))
        actual_numbers: list[int] = []
        total_bytes = 0
        chunks: list[bytes] = []
        for part in parts:
            match = re.fullmatch(r"part-(\d{8})\.bin", part.name)
            if not match:
                continue
            actual_numbers.append(int(match.group(1)))
            chunk = part.read_bytes()
            total_bytes += len(chunk)
            if total_bytes > self.max_snapshot_bytes:
                raise ManifestTooLargeError(
                    "Combined manifest upload is too large",
                    details={"max_bytes": self.max_snapshot_bytes},
                )
            chunks.append(chunk)
        if actual_numbers != expected_numbers:
            raise ManifestValidationError(
                "Upload parts must be contiguous and numbered from 1",
                details={"expected_parts": len(expected_numbers), "actual_parts": actual_numbers},
            )

        raw = b"".join(chunks)
        try:
            document = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            # Also accept JSON Lines, one file object per line, when clients
            # choose not to send a single JSON array.
            items: list[Any] = []
            try:
                for line in raw.splitlines():
                    if not line.strip():
                        continue
                    item = json.loads(line)
                    if not isinstance(item, Mapping):
                        raise ValueError("line is not an object")
                    items.append(item)
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
                raise ManifestValidationError(
                    "Upload must contain a JSON files array/object or JSON Lines"
                ) from exc
            return items

        if isinstance(document, Mapping):
            files = document.get("files")
            if not isinstance(files, list):
                raise ManifestValidationError("Uploaded object must contain a files array")
            # The hash is fixed when the upload session is created.  Any hash
            # embedded in a combined request document is deliberately ignored.
            return files
        if isinstance(document, list):
            return document
        raise ManifestValidationError("Uploaded manifest must be an array or object")

    async def _fail_upload(
        self,
        account_id: str,
        project_id: str,
        directory: Path,
        metadata: dict[str, Any],
        error: str,
    ) -> None:
        metadata["status"] = "failed"
        metadata["error"] = error[:200]
        metadata["updated_at"] = self._now_iso()
        self._write_metadata(directory, metadata)
        fail = getattr(self.store, "fail_snapshot", None)
        if fail is not None:
            await fail(account_id, project_id, metadata["snapshot_id"], error[:200])

    async def complete_upload(
        self,
        account_id: str,
        project_id: str,
        owner_user_id: str,
        upload_id: str,
    ) -> ManifestSubmission:
        """Merge ordered parts, verify the full hash and atomically persist."""

        directory, metadata = self._load_owned_upload(
            account_id,
            project_id,
            owner_user_id,
            upload_id,
            allow_terminal=True,
        )
        if metadata["status"] == "receiving" and metadata.get("expires_at_epoch", 0) < self.clock():
            await self._fail_upload(account_id, project_id, directory, metadata, "upload_expired")
            raise ManifestUploadConflictError("Upload session has expired")
        if metadata["status"] == "ready":
            snapshot_id = metadata["snapshot_id"]
            existing = (
                await self.store.get_snapshot(
                    account_id,
                    project_id,
                    snapshot_id,
                )
                if hasattr(self.store, "get_snapshot")
                else None
            )
            if existing is not None:
                return ManifestSubmission(existing, idempotent=True)
            raise ManifestUploadConflictError("Upload has already been completed")
        if metadata["status"] != "receiving":
            raise ManifestUploadConflictError(
                "Upload has failed",
                details={"status": metadata["status"]},
            )
        try:
            raw_files = self._read_uploaded_files(directory)
            if len(raw_files) > self.max_files_per_snapshot:
                raise ManifestTooLargeError(
                    "Manifest exceeds max_files_per_snapshot",
                    details={
                        "max_files": self.max_files_per_snapshot,
                        "actual_files": len(raw_files),
                    },
                )
            files = normalize_file_collection(
                raw_files,
                max_path_length=self.max_path_length,
            )
            manifest_hash = verify_manifest_hash(
                files,
                metadata["manifest_hash"],
                max_path_length=self.max_path_length,
            )
            existing = await self._find_existing(
                account_id,
                project_id,
                source="local",
                owner_user_id=owner_user_id,
                workspace_id=metadata["workspace_id"],
                head_sha=metadata["head_sha"],
                manifest_hash=manifest_hash,
            )
            if existing is not None:
                await self._fail_upload(
                    account_id, project_id, directory, metadata, "duplicate_snapshot"
                )
                return ManifestSubmission(existing, idempotent=True)

            retained, ignored = self._filter_stored_files(
                files,
                include_untracked=bool(metadata["include_untracked"]),
            )
            completed_at = self._now_iso()
            snapshot = {
                "snapshot_id": metadata["snapshot_id"],
                "account_id": account_id,
                "project_id": project_id,
                "source": "local",
                "owner_user_id": owner_user_id,
                "workspace_id": metadata["workspace_id"],
                "git_root_relative": metadata["git_root_relative"],
                "branch": metadata["branch"],
                "head_sha": metadata["head_sha"],
                "commit_sha": metadata["head_sha"],
                "dirty": metadata["dirty"],
                "manifest_hash": manifest_hash,
                "status": "ready",
                "file_count": len(retained),
                "reported_file_count": len(files),
                "ignored_file_count": ignored,
                "created_at": metadata["created_at"],
                "completed_at": completed_at,
            }
            stored = await self.store.complete_snapshot(
                account_id,
                project_id,
                metadata["snapshot_id"],
                snapshot,
                self._file_rows(snapshot["snapshot_id"], project_id, retained),
            )
            metadata["status"] = "ready"
            metadata["updated_at"] = completed_at
            self._write_metadata(directory, metadata)
            await self._prune_local(account_id, project_id, owner_user_id, metadata["workspace_id"])
            return ManifestSubmission(stored or snapshot, tuple(retained))
        except ManifestServiceError as exc:
            await self._fail_upload(account_id, project_id, directory, metadata, exc.code)
            raise

    def get_upload(
        self,
        account_id: str,
        project_id: str,
        owner_user_id: str,
        upload_id: str,
    ) -> ManifestUpload:
        directory, metadata = self._load_owned_upload(
            account_id, project_id, owner_user_id, upload_id
        )
        return self._upload_state(upload_id, metadata, directory)
