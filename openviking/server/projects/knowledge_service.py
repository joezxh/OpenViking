# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Project-owned and account-shared knowledge publication and retrieval.

This module is intentionally independent of the concrete project SQL/file
store and of vector DB internals.  ``ProjectKnowledgeService`` calls
``SearchService.find`` and ``FSService`` only; VikingFS remains the final URI
ACL authority.

Integration contract for ``app.py`` / ``dependencies.py`` (wired by the owner
of those files):

* ``ProjectKnowledgeStore`` is the small protocol below.  The existing
  ``ProjectStore`` should adapt these methods (or grow equivalent methods):

      get_project(account_id, project_id) -> ProjectRecord | Mapping | None
      list_projects(account_id, *, include_archived=False)
      get_module(account_id, project_id, module_id) -> ModuleRecord | Mapping | None
      list_knowledge(account_id, *, project_id=None, owner_project_id=None,
                     scope=None, module_id=None, area=None, tags=None,
                     limit=..., cursor=None) -> page/items (optional for search)
      upsert_knowledge(account_id, record: KnowledgeAttributionRecord) -> Any
      get_shared_provision(account_id) -> Any | None
      register_shared_provision(account_id, record) -> Any

  ``get_shared_provision``/``register_shared_provision`` may instead be
  implemented by a dedicated adapter; provisioning must persist that the
  shared root is owned by project management before subsequent idempotent
  calls succeed.  ``list_knowledge`` is required only by ``list_knowledge``.

* Construct with the already initialized OpenViking service:

      ProjectKnowledgeService(
          store=get_project_store(request),
          search=get_service().search,
          fs=get_service().fs,
          sessions=get_service().sessions,  # optional but required for source_session_id
      )

  ``acl`` is an optional callable ``(uris, ctx) -> Mapping[str, bool]``.  It
  defaults to ``fs.can_read_many``.  ``publisher`` is an optional callable
  with the same keyword contract as ``FSService.write``; it defaults to
  ``fs.write`` and exists for focused write-path adapters.  ``grant_acl``
  defaults to ``fs.grant_acl``.

* HTTP routing and the FastAPI dependency provider are intentionally owned
  by the separate router integration task.  Wire this service there from the
  same request-scoped project store and initialized OpenViking services; no
  app/config/model/store changes are required by this module.

Exact public method signatures for that wiring::

    async search(ctx, query, scopes=None, *, project_id=None, module_id=None,
                 areas=None, tags=None, limit=5, score_threshold=None,
                 read_content=False, owner_project_id=None) -> dict

    async publish(ctx, *, scope="project", project_id=None, module_id=None,
                  area="team", relative_path, content, title=None, tags=None,
                  source_session_id=None, distill_task_id=None,
                  conflict_strategy="fail_if_exists", owner_project_id=None,
                  owner_module_id=None, wait=True) -> dict

    async list_knowledge(ctx, project_id=None, *, scope="project",
                         module_id=None, area=None, tags=None, limit=5,
                         cursor=None, owner_project_id=None) -> dict

    async provision_shared(ctx, *, adopt_existing=False,
                           role_groups=None) -> dict

  ``title`` is accepted for API compatibility and returned by publish, but
  the current ``KnowledgeAttributionRecord`` has no title column; this module
  does not rewrite Markdown to inject it.  Search/list titles come from the
  existing resource metadata/URI fallback.

URI and tag rules:

* project root: the validated project ``knowledge_root`` (default
  ``viking://resources/projects/<project_id>``);
* shared root: exactly ``viking://resources/shared``;
* publish URI: ``<root>/<area>/<relative_path>``;
* forced tags: ``project=<project_id>``, ``module=<module_id>`` and, when a
  source is supplied, ``source=session:<id>`` / ``source=distill:<id>``.
  For shared publication ``project`` remains the owner project;
* search uses ``find(..., target_uri=..., filter=...)`` without a session or
  ``mode='context'``.  Area directories narrow the search, while every hit
  is checked again with ``can_read_many`` before it is returned or counted.

No method treats project membership, owner_project_id or a tag as an ACL
grant.  Drafts are never written here and therefore cannot become searchable
until an explicit publish call succeeds.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable
from urllib.parse import unquote

from openviking.core.uri_validation import validate_viking_uri
from openviking.server.identity import RequestContext, Role
from openviking.server.projects.models import (
    KnowledgeAttributionRecord,
    ProjectArea,
    validate_module_id,
    validate_project_id,
)
from openviking_cli.exceptions import (
    ConflictError,
    InvalidArgumentError,
    NotFoundError,
    PermissionDeniedError,
)

SHARED_ROOT = "viking://resources/shared"
AREAS: tuple[str, ...] = ("team", "tech", "public")
SCOPES: tuple[str, ...] = ("project", "shared")
DEFAULT_SEARCH_LIMIT = 5
MAX_SEARCH_LIMIT = 50
MAX_LIST_LIMIT = 100
_PATH_SEGMENT_FORBIDDEN = re.compile(r"[\x00\r\n?#]")
_DRIVE_PREFIX = re.compile(r"^[A-Za-z]:")


@runtime_checkable
class ProjectKnowledgeStore(Protocol):
    """Minimal project lookup and knowledge-attribution persistence SPI.

    Returned projects/modules may be domain models or mappings.  ``None``
    means that the record does not exist in the authenticated account.
    """

    async def get_project(self, account_id: str, project_id: str) -> Any: ...

    async def list_projects(
        self, account_id: str, *, include_archived: bool = False
    ) -> Sequence[Any]: ...

    async def get_module(
        self, account_id: str, project_id: str, module_id: str
    ) -> Any: ...

    async def list_knowledge(self, account_id: str, **filters: Any) -> Any: ...

    async def upsert_knowledge(self, account_id: str, record: Any) -> Any: ...

    async def get_shared_provision(self, account_id: str) -> Any | None: ...

    async def register_shared_provision(self, account_id: str, record: Any) -> Any: ...


@dataclass(frozen=True)
class KnowledgeSearchQuery:
    """Validated transport-independent search parameters."""

    query: str
    project_id: str | None = None
    scopes: tuple[str, ...] = ("project",)
    module_id: str | None = None
    areas: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    limit: int = DEFAULT_SEARCH_LIMIT
    score_threshold: float | None = None
    read_content: bool = False
    owner_project_id: str | None = None


def _value(record: Any, key: str, default: Any = None) -> Any:
    if record is None:
        return default
    if isinstance(record, Mapping):
        return record.get(key, default)
    return getattr(record, key, default)


def _is_admin(ctx: RequestContext) -> bool:
    return ctx.role in {Role.ADMIN, Role.ROOT}


def _not_found_project(project_id: str) -> NotFoundError:
    # Do not distinguish a missing project from one hidden by membership.
    return NotFoundError(project_id, resource_type="project")


def normalize_relative_path(raw: str) -> str:
    """Validate a file path relative to the selected area; never touch disk.

    Backslashes are normalized to ``/`` for Windows clients.  Empty/dot
    segments are removed, but parent traversal, absolute paths, UNC paths,
    Windows drives, control characters and URI query/fragment separators are
    rejected.  A filename is required and `.md` is enforced separately by
    publication request models.
    """

    if not isinstance(raw, str) or not raw.strip():
        raise InvalidArgumentError("relative_path must be a non-empty string")
    if len(raw) > 2048:
        raise InvalidArgumentError("relative_path must not exceed 2048 characters")
    if _PATH_SEGMENT_FORBIDDEN.search(raw):
        raise InvalidArgumentError("relative_path contains an invalid character")

    # Decode repeatedly so double-encoded traversal cannot reach a downstream
    # URI/path normalizer after this pure validation has accepted it.
    decoded = raw
    for _ in range(8):
        next_value = unquote(decoded)
        if next_value == decoded:
            break
        decoded = next_value
    else:
        raise InvalidArgumentError("relative_path contains excessive URL encoding")
    if _PATH_SEGMENT_FORBIDDEN.search(decoded):
        raise InvalidArgumentError("relative_path contains an encoded invalid character")

    value = decoded.strip().replace("\\", "/")
    if value.startswith("/") or value.startswith("//") or _DRIVE_PREFIX.match(value):
        raise InvalidArgumentError("relative_path must be relative to the selected area")

    segments: list[str] = []
    for segment in value.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            raise InvalidArgumentError("relative_path must not escape the selected area")
        if _DRIVE_PREFIX.match(segment):
            raise InvalidArgumentError("relative_path must not contain a drive prefix")
        segments.append(segment)

    if not segments:
        raise InvalidArgumentError("relative_path must name a file")
    normalized = "/".join(segments)
    if normalized.endswith("/"):
        raise InvalidArgumentError("relative_path must name a file")
    return normalized


def normalize_search_tags(tags: Iterable[str] | None) -> list[str]:
    """Validate strict lowercase ``k=v`` tags with last-value-wins semantics.

    This mirrors ``openviking.utils.tags`` without importing the package's
    optional LLM dependencies in the project control plane.  ``None`` entries
    are ignored; malformed or repeated ``=`` values are rejected.
    """

    if not tags:
        return []
    values: dict[str, str] = {}
    for item in tags:
        if item is None:
            continue
        value = str(item).strip().lower()
        if not value or value.count("=") != 1:
            raise InvalidArgumentError(f"invalid search tag {item!r}: expected strict k=v format")
        key, raw_value = value.split("=", 1)
        if not key or not raw_value:
            raise InvalidArgumentError(
                f"invalid search tag {item!r}: key and value must both be non-empty"
            )
        values[key] = raw_value
    return [f"{key}={value}" for key, value in values.items()]


def build_search_tags_filter(tags: Iterable[str] | None) -> dict[str, Any] | None:
    """Build the existing vector metadata AND filter for explicit tags."""

    normalized = normalize_search_tags(tags)
    conditions = [
        {"op": "must", "field": "search_tags", "conds": [tag]} for tag in normalized
    ]
    if not conditions:
        return None
    if len(conditions) == 1:
        return conditions[0]
    return {"op": "and", "conds": conditions}


def normalize_areas(areas: Iterable[str] | None) -> tuple[str, ...]:
    """Validate and de-duplicate knowledge area filters in stable order."""

    if not areas:
        return ()
    requested = {str(area).strip().lower() for area in areas}
    unknown = sorted(requested.difference(AREAS))
    if unknown:
        raise InvalidArgumentError(
            "Unknown knowledge area(s): " + ", ".join(unknown),
            details={"allowed_areas": list(AREAS)},
        )
    return tuple(area for area in AREAS if area in requested)


def normalize_scopes(scopes: Iterable[str] | None, *, default: str = "project") -> tuple[str, ...]:
    """Validate and de-duplicate search scopes without implicit global search."""

    if scopes is None:
        scopes = [default]
    values = [str(scope).strip().lower() for scope in scopes]
    if not values:
        raise InvalidArgumentError("at least one knowledge scope is required")
    unknown = sorted(set(values).difference(SCOPES))
    if unknown:
        raise InvalidArgumentError(
            "Unknown knowledge scope(s): " + ", ".join(unknown),
            details={"allowed_scopes": list(SCOPES)},
        )
    return tuple(scope for scope in SCOPES if scope in values)


def build_publish_tags(
    user_tags: Iterable[str] | None,
    *,
    project_id: str,
    module_id: str,
    source_session_id: str | None,
    distill_task_id: str | None = None,
) -> list[str]:
    """Normalize user tags and overwrite every server-owned attribution key."""

    tags = normalize_search_tags(user_tags)
    by_key: dict[str, str] = {}
    for tag in tags:
        key, value = tag.split("=", 1)
        by_key[key] = value
    # These keys cannot be forged by request input.  ``source`` is singular
    # because the existing strict tag model is key=value, not repeated keys.
    by_key["project"] = project_id
    by_key["module"] = module_id
    if source_session_id:
        by_key["source"] = f"session:{source_session_id}".lower()
    elif distill_task_id:
        by_key["source"] = f"distill:{distill_task_id}".lower()
    else:
        by_key.pop("source", None)
    return [f"{key}={value}" for key, value in by_key.items()]


def _is_not_found(exc: Exception) -> bool:
    """Recognize not-found errors without importing server error mapping."""

    if isinstance(exc, (FileNotFoundError, NotFoundError)):
        return True
    status = getattr(exc, "status_code", None)
    if status == 404:
        return True
    code = str(getattr(exc, "code", "")).upper()
    if code in {"NOT_FOUND", "RESOURCE_NOT_FOUND"}:
        return True
    message = str(exc).lower()
    return any(marker in message for marker in ("not found", "no such file", "does not exist"))


def _as_items(result: Any) -> list[Any]:
    if result is None:
        return []
    if isinstance(result, Mapping):
        resources = result.get("resources", [])
        return list(resources or [])
    resources = getattr(result, "resources", None)
    return list(resources or [])


def _hit_value(hit: Any, key: str, default: Any = None) -> Any:
    if isinstance(hit, Mapping):
        return hit.get(key, default)
    return getattr(hit, key, default)


def _record_page(value: Any) -> tuple[list[Any], str | None, int | None]:
    if value is None:
        return [], None, 0
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return list(value), None, len(value)
    if isinstance(value, Mapping):
        raw_items = value.get("items", value.get("records", []))
        items = list(raw_items or [])
        return (
            items,
            value.get("next_cursor"),
            value.get("total"),
        )
    items = list(getattr(value, "items", []) or [])
    return items, getattr(value, "next_cursor", None), getattr(value, "total", None)


class ProjectKnowledgeService:
    """Application service for knowledge URIs and their control-plane records."""

    def __init__(
        self,
        *,
        store: ProjectKnowledgeStore,
        search: Any,
        fs: Any,
        sessions: Any | None = None,
        acl: Callable[[Sequence[str], RequestContext], Any] | None = None,
        publisher: Callable[..., Any] | None = None,
        grant_acl: Callable[..., Any] | None = None,
        shared_root: str = SHARED_ROOT,
    ) -> None:
        self.store = store
        # Accept either SearchService itself or its ``find`` callable.  The
        # latter keeps MCP/session integrations a one-function adapter.
        self._search = search
        self._find = search if callable(search) else search.find
        self.fs = fs
        self.sessions = sessions
        self._acl = acl
        self._publisher = publisher
        self._grant_acl = grant_acl
        self.shared_root = self._validated_root(shared_root, field_name="shared_root")

    @staticmethod
    def _validated_root(root: str, *, field_name: str) -> str:
        normalized = validate_viking_uri(
            root, field_name=field_name, allowed_scopes={"resources"}
        ).rstrip("/")
        path = normalized[len("viking://resources/") :]
        if not path or any(part in {"", ".", ".."} for part in path.split("/")):
            raise InvalidArgumentError(f"{field_name} must name a resource directory")
        return normalized

    async def _project(
        self,
        ctx: RequestContext,
        project_id: str,
        *,
        require_member: bool = True,
        require_active: bool = False,
    ) -> Any:
        validate_project_id(project_id)
        project = await self.store.get_project(ctx.account_id, project_id)
        if project is None:
            raise _not_found_project(project_id)
        if require_member and not _is_admin(ctx):
            role_groups = _value(project, "role_groups", {}) or {}
            allowed_groups = {str(group) for group in role_groups.values() if group}
            if not allowed_groups.intersection(ctx.group_ids or ()):
                raise _not_found_project(project_id)
        if require_active and _value(project, "status", "active") != "active":
            raise ConflictError(
                "Project is archived and cannot receive new knowledge",
                resource=project_id,
            )
        return project

    def _project_root(self, project: Any, project_id: str) -> str:
        configured = _value(project, "knowledge_root")
        root = configured or f"viking://resources/projects/{project_id}"
        return self._validated_root(str(root), field_name="knowledge_root")

    async def _module(
        self,
        ctx: RequestContext,
        project_id: str,
        module_id: str,
        *,
        require_leaf: bool = False,
    ) -> Any:
        validate_module_id(module_id)
        module = await self.store.get_module(ctx.account_id, project_id, module_id)
        if module is None or _value(module, "project_id") != project_id:
            raise NotFoundError(module_id, resource_type="module")
        if _value(module, "status", "active") != "active":
            raise ConflictError("Module is archived", resource=module_id)
        if require_leaf and not bool(_value(module, "is_leaf", True)):
            raise InvalidArgumentError(
                "Knowledge can only be published to a leaf module",
                details={"module_id": module_id},
            )
        return module

    async def _can_read(self, uris: Sequence[str], ctx: RequestContext) -> dict[str, bool]:
        unique = list(dict.fromkeys(uris))
        if not unique:
            return {}
        try:
            if self._acl is not None:
                result = self._acl(unique, ctx)
            else:
                result = self.fs.can_read_many(unique, ctx)
            if hasattr(result, "__await__"):
                result = await result
        except PermissionDeniedError:
            return dict.fromkeys(unique, False)
        return {uri: bool((result or {}).get(uri, False)) for uri in unique}

    async def _ensure_source_session(
        self,
        ctx: RequestContext,
        session_id: str | None,
        *,
        project_id: str,
        module_id: str,
    ) -> None:
        if not session_id:
            return
        if len(session_id) > 255:
            raise InvalidArgumentError("source_session_id is too long")
        sessions = self.sessions or getattr(self.fs, "sessions", None)
        if sessions is None and callable(getattr(self.fs, "session", None)):
            sessions = self.fs
        if sessions is None:
            raise PermissionDeniedError("Source session read validation is unavailable")
        # SessionService.get performs open+load and its existing owner/ACL
        # checks.  A simple ``session(ctx, id)`` factory is also accepted for
        # focused adapters.  No message body is copied into the knowledge
        # record or publication content.
        getter = getattr(sessions, "get", None)
        if getter is not None:
            # SessionService.get(session_id, ctx) loads and authorizes it.
            session = await getter(session_id, ctx)
        else:
            session = sessions.session(ctx, session_id)
            await session.load()
        meta = getattr(session, "meta", None)
        if (
            getattr(meta, "project_id", None) != project_id
            or getattr(meta, "module_id", None) != module_id
        ):
            raise InvalidArgumentError(
                "source_session_id must belong to the owning project and module"
            )

    async def search(
        self,
        ctx: RequestContext,
        query: str,
        scopes: Sequence[str] | None = None,
        *,
        project_id: str | None = None,
        module_id: str | None = None,
        areas: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        limit: int = DEFAULT_SEARCH_LIMIT,
        score_threshold: float | None = None,
        read_content: bool = False,
        owner_project_id: str | None = None,
    ) -> dict[str, Any]:
        """Search each selected root independently, then ACL-filter and merge.

        ``project_id`` is required for project scope.  Shared-only search does
        not require project membership; VikingFS decides whether the caller
        may read shared URIs.  ``owner_project_id`` only narrows attribution
        tags/URI prefixes when explicitly supplied by a later adapter.
        """

        if not isinstance(query, str) or not query.strip():
            raise InvalidArgumentError("query must not be empty")
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise InvalidArgumentError("limit must be an integer")
        if not 1 <= limit <= MAX_SEARCH_LIMIT:
            raise InvalidArgumentError(f"limit must be between 1 and {MAX_SEARCH_LIMIT}")
        if score_threshold is not None:
            if not isinstance(score_threshold, (int, float)) or isinstance(score_threshold, bool):
                raise InvalidArgumentError("score_threshold must be a number")
            if score_threshold < 0 or score_threshold > 1:
                raise InvalidArgumentError("score_threshold must be between 0 and 1")

        selected_scopes = normalize_scopes(scopes)
        selected_areas = normalize_areas(areas)
        normalized_tags = normalize_search_tags(tags)
        if module_id:
            validate_module_id(module_id)
        if owner_project_id:
            validate_project_id(owner_project_id)

        project = None
        project_root = None
        if "project" in selected_scopes:
            if not project_id:
                raise InvalidArgumentError("project_id is required for project scope")
            project = await self._project(ctx, project_id)
            project_root = self._project_root(project, project_id)
        if module_id and project_id:
            await self._module(ctx, project_id, module_id)

        # Server-owned filters win over user-supplied duplicates.  Do not add
        # project=<id> implicitly: adopted/legacy knowledge may predate tags.
        tag_by_key = {tag.split("=", 1)[0]: tag.split("=", 1)[1] for tag in normalized_tags}
        if module_id:
            tag_by_key["module"] = module_id
        if owner_project_id and "project" not in selected_scopes:
            tag_by_key["project"] = owner_project_id
        tag_values = [f"{key}={value}" for key, value in tag_by_key.items()]
        effective_filter = build_search_tags_filter(tag_values)

        all_items: list[dict[str, Any]] = []
        errors: list[dict[str, str]] = []
        for scope in selected_scopes:
            if scope == "project":
                root = project_root
                assert root is not None
                scope_project_id = project_id
            else:
                root = self.shared_root
                scope_project_id = owner_project_id

            target_uri = (
                [f"{root}/{area}" for area in selected_areas]
                if selected_areas
                else [root]
            )
            try:
                result = await self._find(
                    query=query,
                    ctx=ctx,
                    target_uri=target_uri,
                    limit=limit,
                    score_threshold=score_threshold,
                    filter=effective_filter,
                )
            except PermissionDeniedError:
                # A denied root is an empty scope, not an error containing a
                # URI or other protected details.
                continue

            hits = _as_items(result)[:limit]
            # Search backends should honor target_uri; validate the boundary
            # again so a faulty adapter cannot leak another area's URI.
            target_prefixes = tuple(f"{uri.rstrip('/')}/" for uri in target_uri)
            hits = [
                hit
                for hit in hits
                if isinstance(_hit_value(hit, "uri"), str)
                and str(_hit_value(hit, "uri")).startswith(target_prefixes)
            ]
            uris = [str(_hit_value(hit, "uri")) for hit in hits]
            access = await self._can_read(uris, ctx)
            visible_hits = [
                hit
                for hit in hits
                if access.get(str(_hit_value(hit, "uri")), False)
            ]
            contents: dict[str, str] = {}
            if read_content and visible_hits:
                contents = await self._read_contents(
                    [str(_hit_value(hit, "uri")) for hit in visible_hits], ctx
                )
            for hit in visible_hits:
                uri = str(_hit_value(hit, "uri"))
                item = self._result_item(
                    hit,
                    scope=scope,
                    project_id=scope_project_id,
                    module_id=module_id,
                    selected_areas=selected_areas,
                    content=contents.get(uri),
                )
                all_items.append(item)

        # Stable score ordering with URI/scope tie-breakers, then de-duplicate
        # by URI across project+shared scopes.  Each scope was limited before
        # merging; the final response is also bounded by the same limit.
        all_items.sort(
            key=lambda item: (
                -float(item.get("score") or 0.0),
                str(item.get("uri") or ""),
                str(item.get("scope") or ""),
            )
        )
        deduplicated: list[dict[str, Any]] = []
        seen_uris: set[str] = set()
        for item in all_items:
            uri = str(item.get("uri") or "")
            if uri in seen_uris:
                continue
            seen_uris.add(uri)
            deduplicated.append(item)
            if len(deduplicated) == limit:
                break
        return {
            "items": deduplicated,
            "total": len(deduplicated),
            "scopes": list(selected_scopes),
            "degraded": bool(errors),
            "errors": errors,
        }

    async def _read_contents(self, uris: Sequence[str], ctx: RequestContext) -> dict[str, str]:
        reader = getattr(self.fs, "read_visible_many", None)
        if reader is not None:
            try:
                values = await reader(uris, ctx=ctx, bypass_acl=True)
                if isinstance(values, Mapping):
                    return {str(uri): str(content) for uri, content in values.items()}
            except PermissionDeniedError:
                return {}
            except TypeError:
                # Small FS adapters may expose only read_visible.
                pass
        result: dict[str, str] = {}
        for uri in uris:
            try:
                result[uri] = await self.fs.read_visible(uri, ctx=ctx)
            except (PermissionDeniedError, NotFoundError, OSError):
                continue
        return result

    @staticmethod
    def _result_item(
        hit: Any,
        *,
        scope: str,
        project_id: str | None,
        module_id: str | None,
        selected_areas: Sequence[str],
        content: str | None,
    ) -> dict[str, Any]:
        uri = str(_hit_value(hit, "uri"))
        tags = list(_hit_value(hit, "tags", _hit_value(hit, "search_tags", [])) or [])
        area = next(
            (candidate for candidate in AREAS if f"/{candidate}/" in uri),
            selected_areas[0] if len(selected_areas) == 1 else None,
        )
        source_session_id = None
        for tag in tags:
            if isinstance(tag, str) and tag.startswith("source=session:"):
                source_session_id = tag.split(":", 1)[1] or None
        title = _hit_value(hit, "title")
        if not title:
            title = uri.rsplit("/", 1)[-1]
        item = {
            "scope": scope,
            "project_id": project_id,
            "module_id": module_id,
            "area": area,
            "uri": uri,
            "title": title,
            "abstract": _hit_value(hit, "abstract", ""),
            "score": _hit_value(hit, "score", 0.0),
            "source_session_id": source_session_id,
            "tags": tags,
        }
        if content is not None:
            item["content"] = content
        return item

    async def publish(
        self,
        ctx: RequestContext,
        *,
        scope: str = "project",
        project_id: str | None = None,
        module_id: str | None = None,
        area: ProjectArea = "team",
        relative_path: str,
        content: str,
        title: str | None = None,
        tags: Sequence[str] | None = None,
        source_session_id: str | None = None,
        distill_task_id: str | None = None,
        conflict_strategy: str = "fail_if_exists",
        owner_project_id: str | None = None,
        owner_module_id: str | None = None,
        wait: bool = True,
    ) -> dict[str, Any]:
        """Validate and write Markdown, then upsert its attribution record.

        ``project_id/module_id`` are the project route's owning path values.
        For shared publication, ``owner_project_id/owner_module_id`` are
        mandatory and do not grant shared-root access.  The caller still needs
        WRITE on the concrete destination through ``FSService.write``.
        """

        scope = str(scope).strip().lower()
        if scope not in SCOPES:
            raise InvalidArgumentError("scope must be 'project' or 'shared'")
        if area not in AREAS:
            raise InvalidArgumentError("area must be one of: team, tech, public")
        if not isinstance(content, str):
            raise InvalidArgumentError("content must be a Markdown string")
        if not content.strip():
            raise InvalidArgumentError("content must not be empty")
        if conflict_strategy not in {"fail_if_exists", "update_existing"}:
            raise InvalidArgumentError(
                "conflict_strategy must be fail_if_exists or update_existing"
            )

        if scope == "shared":
            if not owner_project_id:
                raise InvalidArgumentError("owner_project_id is required for shared publication")
            if not owner_module_id:
                raise InvalidArgumentError("owner_module_id is required for shared publication")
            project_id = owner_project_id
            module_id = owner_module_id
        else:
            if not project_id:
                raise InvalidArgumentError("project_id is required for project publication")
            if not module_id:
                raise InvalidArgumentError("module_id is required for project publication")
            owner_project_id = project_id
            owner_module_id = module_id

        assert project_id is not None and module_id is not None
        # Explicit target-directory WRITE is the publish authorization.
        # Owner project/module are management attribution, not a substitute
        # for shared-root ACLs (and membership is not an extra publish gate).
        project = await self._project(
            ctx, project_id, require_member=False, require_active=True
        )
        await self._module(ctx, project_id, module_id, require_leaf=True)

        normalized_path = normalize_relative_path(relative_path)
        if not normalized_path.lower().endswith(".md"):
            raise InvalidArgumentError("knowledge relative_path must end with .md")
        await self._ensure_source_session(
            ctx,
            source_session_id,
            project_id=owner_project_id or project_id,
            module_id=owner_module_id or module_id,
        )

        root = self.shared_root if scope == "shared" else self._project_root(project, project_id)
        uri = f"{root}/{area}/{normalized_path}"
        # Validate the constructed URI as a final defense against odd paths.
        self._validated_root(uri, field_name="knowledge_uri")
        write_access = getattr(self.fs, "ensure_write_access", None)
        if write_access is not None:
            await write_access(uri, ctx)

        exists = await self._resource_exists(uri, ctx)
        if exists and conflict_strategy == "fail_if_exists":
            raise ConflictError(f"Knowledge target already exists: {uri}", resource=uri)
        if not exists and conflict_strategy == "update_existing":
            raise ConflictError("Cannot update knowledge that does not exist", resource=uri)

        effective_tags = build_publish_tags(
            tags,
            project_id=project_id,
            module_id=module_id,
            source_session_id=source_session_id,
            distill_task_id=distill_task_id,
        )
        clean_title = title.strip() if isinstance(title, str) and title.strip() else None
        if title is not None and clean_title is None:
            raise InvalidArgumentError("title must not be blank")

        publisher = self._publisher or self.fs.write
        await publisher(
            uri=uri,
            content=content,
            ctx=ctx,
            mode="replace",
            wait=wait,
            tags=effective_tags,
            # Update preserves unrelated existing tags while the normalized
            # attribution keys above deterministically overwrite their old values.
            tag_mode="append" if exists else "replace",
        )

        record = KnowledgeAttributionRecord(
            uri=uri,
            project_id=project_id if scope == "project" else None,
            owner_project_id=owner_project_id or project_id,
            module_id=module_id if scope == "project" else None,
            owner_module_id=owner_module_id or module_id,
            scope=scope,
            area=area,
            source_session_id=source_session_id,
            distill_task_id=distill_task_id,
            published_by=ctx.user.user_id,
            tags=effective_tags,
        )
        await self.store.upsert_knowledge(ctx.account_id, record)
        return {
            "uri": uri,
            "scope": scope,
            "project_id": project_id if scope == "project" else None,
            "owner_project_id": record.owner_project_id,
            "module_id": module_id if scope == "project" else None,
            "owner_module_id": record.owner_module_id,
            "area": area,
            "title": clean_title,
            "tags": effective_tags,
            "source_session_id": source_session_id,
            "distill_task_id": distill_task_id,
        }

    async def _resource_exists(self, uri: str, ctx: RequestContext) -> bool:
        try:
            await self.fs.stat(uri, ctx)
            return True
        except PermissionDeniedError:
            # WRITE implies READ, so a denial here must not become "missing"
            # and bypass fail_if_exists by attempting a create/replace.
            raise
        except Exception as exc:
            if _is_not_found(exc):
                return False
            raise

    async def list_knowledge(
        self,
        ctx: RequestContext,
        project_id: str | None = None,
        *,
        scope: str = "project",
        module_id: str | None = None,
        area: str | None = None,
        tags: Sequence[str] | None = None,
        limit: int = DEFAULT_SEARCH_LIMIT,
        cursor: str | None = None,
        owner_project_id: str | None = None,
    ) -> dict[str, Any]:
        """List control-plane knowledge only after per-URI ACL filtering.

        Pagination is deliberately applied after filtering.  A store adapter
        that paginates before ACL filtering may leak inaccessible totals or
        produce short pages; integrations should filter at the URI ACL layer
        or pass a sufficiently large bounded candidate page.  This method
        requests up to ``MAX_LIST_LIMIT`` candidates and never exposes raw
        store totals before visibility filtering.
        """

        selected_scope = str(scope).lower()
        if selected_scope not in SCOPES:
            raise InvalidArgumentError("scope must be project or shared")
        if area is not None:
            area = normalize_areas([area])[0]
        if not 1 <= limit <= MAX_LIST_LIMIT:
            raise InvalidArgumentError(f"limit must be between 1 and {MAX_LIST_LIMIT}")
        if project_id and not _is_admin(ctx):
            await self._project(ctx, project_id)
        elif project_id:
            await self._project(ctx, project_id, require_member=False)

        filters: dict[str, Any] = {
            "scope": selected_scope,
            "module_id": module_id,
            "area": area,
            "tags": normalize_search_tags(tags),
            "limit": MAX_LIST_LIMIT,
            "cursor": cursor,
        }
        if selected_scope == "project":
            if not project_id:
                raise InvalidArgumentError("project_id is required for project knowledge list")
            filters["project_id"] = project_id
        else:
            filters["owner_project_id"] = owner_project_id or project_id

        page = await self.store.list_knowledge(ctx.account_id, **filters)
        records, next_cursor, _raw_total = _record_page(page)
        uris = [str(_value(record, "uri", "")) for record in records]
        access = await self._can_read(uris, ctx)
        visible = [
            record
            for record in records
            if access.get(str(_value(record, "uri", "")), False)
        ]
        page_items = visible[:limit]
        return {
            "items": [
                record.model_dump(mode="json") if hasattr(record, "model_dump") else dict(record)
                for record in page_items
            ],
            "next_cursor": next_cursor if len(visible) > limit else None,
            # Only the visible count in this filtered page is safe to expose.
            "total": len(visible),
        }

    async def provision_shared(
        self,
        ctx: RequestContext,
        *,
        adopt_existing: bool = False,
        role_groups: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, Any]:
        """Idempotently initialize/adopt the shared root and add READ grants.

        The first call registers ownership.  If the root already exists in the
        filesystem but has no registration, ``adopt_existing=False`` yields a
        conflict and changes no ACL.  Adoption only records ownership and
        adds shared-root READ grants; it never modifies project-root ACLs.

        ``role_groups`` maps ``project_id -> group IDs``.  When omitted, the
        service reads all projects and uses their configured role groups.
        """

        if not _is_admin(ctx):
            raise PermissionDeniedError("Shared knowledge provisioning requires ADMIN/ROOT")
        existing_registration = await self.store.get_shared_provision(ctx.account_id)
        root_exists = await self._shared_root_exists(ctx)
        if root_exists and existing_registration is None and not adopt_existing:
            raise ConflictError(
                "Shared root already exists but is not registered; explicit adoption is required",
                resource=self.shared_root,
                details={"code": "SHARED_ROOT_UNREGISTERED"},
            )
        if not root_exists:
            mkdir = getattr(self.fs, "mkdir", None)
            if mkdir is None:
                raise ConflictError(
                    "Shared root does not exist and the FS adapter cannot create it",
                    resource=self.shared_root,
                )
            await mkdir(self.shared_root, ctx)

        if existing_registration is None:
            await self.store.register_shared_provision(
                ctx.account_id,
                {
                    "uri": self.shared_root,
                    "adopted": bool(root_exists or adopt_existing),
                    "registered_by": ctx.user.user_id,
                },
            )

        groups_by_project: dict[str, list[str]] = {}
        if role_groups is None:
            projects = await self.store.list_projects(ctx.account_id, include_archived=True)
            for project in projects:
                project_id = str(_value(project, "project_id", ""))
                configured = _value(project, "role_groups", {}) or {}
                groups_by_project[project_id] = [
                    str(group) for group in configured.values() if group
                ]
        else:
            groups_by_project = {
                str(project_id): [str(group) for group in groups if group]
                for project_id, groups in role_groups.items()
            }

        grants: list[str] = []
        grant = self._grant_acl or self.fs.grant_acl
        for project_id in sorted(groups_by_project):
            validate_project_id(project_id)
            for group_id in dict.fromkeys(sorted(groups_by_project[project_id])):
                await grant(
                    self.shared_root,
                    f"group:{group_id}",
                    "read",
                    ctx=ctx,
                )
                grants.append(group_id)
        return {
            "uri": self.shared_root,
            "registered": True,
            "adopted": bool(root_exists or adopt_existing),
            "read_grants": grants,
        }

    async def _shared_root_exists(self, ctx: RequestContext) -> bool:
        try:
            await self.fs.stat(self.shared_root, ctx)
            return True
        except Exception as exc:
            if _is_not_found(exc) or isinstance(exc, PermissionDeniedError):
                return False
            raise
