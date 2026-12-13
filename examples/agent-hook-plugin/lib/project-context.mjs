/**
 * Local project selection, module resolution and short-lived permission
 * summary cache.
 *
 * This module never authorizes anything: the project id and locally selected
 * role are only request hints. The server re-checks membership and ACLs on every
 * call. Failures degrade to an unresolved context so personal recall and
 * capture continue exactly as before.
 */

import { createHash } from "node:crypto";
import { chmodSync, existsSync, mkdirSync, statSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { dirname, isAbsolute, relative, resolve as resolvePath, sep } from "node:path";

import { writeFileAtomic } from "./atomic-write.mjs";
import { userOvDir } from "./home.mjs";

export const PROJECT_CONTEXT_CACHE_VERSION = 1;
export const PROJECT_CONTEXT_TTL_MS = 5 * 60 * 1000;
export const PROJECT_ID_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const MODULE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;
const EMPTY_ROLES = [];

function text(value) {
  return typeof value === "string" ? value.trim() : "";
}

function firstText(...values) {
  for (const value of values) {
    const item = text(value);
    if (item) return item;
  }
  return "";
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function normalizeId(value, pattern) {
  const id = text(value);
  return id && pattern.test(id) ? id : "";
}

/** Accept both flat resolved knobs and the raw snake_case workspace section. */
export function projectSelection(config = {}) {
  const section = config.project && typeof config.project === "object" && !Array.isArray(config.project)
    ? config.project
    : {};
  const knowledge = section.knowledge && typeof section.knowledge === "object" ? section.knowledge : {};
  const manifest = section.manifest && typeof section.manifest === "object" ? section.manifest : {};
  return {
    projectId: firstText(config.projectId, section.id),
    explicitModuleId: firstText(config.projectModuleId, section.module_id) || null,
    activeRole: firstText(config.projectActiveRole, section.active_role) || null,
    knowledge: {
      autoRecall: config.projectKnowledgeAutoRecall ?? knowledge.auto_recall ?? true,
      scopes: config.projectKnowledgeScopes ?? knowledge.scopes ?? ["project", "shared"],
      limit: config.projectKnowledgeLimit ?? knowledge.limit ?? 5,
      maxTokens: config.projectKnowledgeMaxTokens ?? knowledge.max_tokens ?? 1200,
      timeoutMs: config.projectKnowledgeTimeoutMs ?? knowledge.timeout_ms ?? 8000,
    },
    manifest: {
      autoUpload: config.projectManifestAutoUpload ?? manifest.auto_upload ?? true,
      includeUntracked: config.projectManifestIncludeUntracked ?? manifest.include_untracked ?? false,
      debounceMs: config.projectManifestDebounceMs ?? manifest.debounce_ms ?? 30000,
    },
  };
}

function serverIdentity(config = {}) {
  return firstText(config.baseUrl, config.endpoint, config.server, config.url).replace(/\/+$/, "");
}

function cacheIdentity(config, projectId) {
  return {
    server: serverIdentity(config),
    account: firstText(config.account, config.accountId),
    user: firstText(config.user, config.userId),
    project: projectId,
  };
}

/** The cache filename deliberately contains no account/user/project spelling. */
export function projectCacheKey(identity) {
  const raw = [
    identity?.server || "",
    identity?.account || "",
    identity?.user || "",
    identity?.project || "",
  ].join("|");
  return createHash("sha256").update(raw, "utf8").digest("hex");
}

export function projectCachePath({ config = {}, projectId = "", env = process.env, cacheDir = "" } = {}) {
  const identity = cacheIdentity(config, projectId);
  const dir = cacheDir || (env.OPENVIKING_PROJECT_CACHE_DIR
    ? resolvePath(env.OPENVIKING_PROJECT_CACHE_DIR)
    : `${userOvDir(env)}${sep}cache${sep}project-context`);
  return `${dir}${sep}${projectCacheKey(identity)}.json`;
}

function ensurePrivateDir(dir) {
  try {
    mkdirSync(dir, { recursive: true, mode: 0o700 });
    try { chmodSync(dir, 0o700); } catch { /* Windows may not implement POSIX modes. */ }
  } catch {
    // Cache writes are best effort and must never affect a hook.
  }
}

async function readCache(file, identity) {
  let cached;
  try {
    cached = JSON.parse(await readFile(file, "utf8"));
  } catch {
    return null;
  }
  if (!cached || cached.version !== PROJECT_CONTEXT_CACHE_VERSION || !cached.snapshot) return null;
  if (cached.cacheKey !== projectCacheKey(identity)) return null;
  for (const key of ["server", "account", "user", "project"]) {
    if ((cached.identity?.[key] || "") !== (identity[key] || "")) return null;
  }
  if (!Number.isFinite(Number(cached.cachedAt))) return null;
  return cached;
}

async function writeCache(file, identity, snapshot, etag, now) {
  try {
    ensurePrivateDir(dirname(file));
    const value = {
      version: PROJECT_CONTEXT_CACHE_VERSION,
      cacheKey: projectCacheKey(identity),
      identity,
      cachedAt: now,
      etag: etag || "",
      snapshot,
    };
    await writeFileAtomic(file, JSON.stringify(value), { mode: 0o600 });
  } catch {
    // A read-only home only loses the cache, not project functionality.
  }
}

function normalizeRole(value) {
  if (typeof value === "string") return value.trim().toLowerCase();
  if (value && typeof value === "object") {
    return firstText(value.role, value.name, value.id).toLowerCase();
  }
  return "";
}

function normalizeModule(raw) {
  if (!raw || typeof raw !== "object") return null;
  const moduleId = normalizeId(firstText(raw.module_id, raw.moduleId, raw.id), MODULE_ID_RE);
  if (!moduleId) return null;
  const status = firstText(raw.status).toLowerCase() || "active";
  return {
    moduleId,
    name: firstText(raw.name, raw.slug),
    slug: firstText(raw.slug),
    path: normalizeSlashes(firstText(raw.path)),
    parentId: firstText(raw.parent_id, raw.parent_module_id) || null,
    isLeaf: raw.is_leaf !== false,
    status,
  };
}

function normalizeSlashes(value) {
  return String(value || "").replace(/\\/g, "/");
}

function pathSegments(value, platform = process.platform) {
  let normalized = normalizeSlashes(value).trim();
  if (platform === "win32") normalized = normalized.toLowerCase();
  const segments = [];
  for (const segment of normalized.split("/")) {
    if (!segment || segment === ".") continue;
    if (segment === "..") return null;
    segments.push(segment);
  }
  return segments;
}

function isGeneral(module) {
  return [module.slug, module.name, module.moduleId]
    .some((value) => String(value || "").toLowerCase() === "general");
}

function isActive(module) {
  return !module.status || module.status === "active";
}

function usableAutoModule(module) {
  return module && isActive(module) && module.isLeaf !== false;
}

/** Find a repository root without spawning Git (some generated targets forbid it). */
export function findRepositoryRoot(startCwd) {
  let current = resolvePath(String(startCwd || process.cwd()));
  try {
    if (!existsSync(current) || !statSync(current).isDirectory()) {
      current = dirname(current);
    }
  } catch {
    current = dirname(current);
  }
  for (;;) {
    try {
      if (existsSync(join(current, ".git"))) return current;
    } catch { /* unreadable ancestor: stop below. */ }
    const parent = dirname(current);
    if (parent === current) return "";
    current = parent;
  }
}

function relativeRepositoryPath(cwdOrRelativePath, { gitRoot = "", platform = process.platform } = {}) {
  const raw = String(cwdOrRelativePath || "");
  if (!raw) return { segments: [], exactRoot: true };
  if (isAbsolute(raw) || /^[A-Za-z]:[\\/]/.test(raw) || raw.startsWith("\\\\")) {
    const root = gitRoot || findRepositoryRoot(raw);
    if (!root) return { segments: null, exactRoot: false };
    let rel;
    try {
      rel = relative(root, raw);
    } catch {
      rel = "";
    }
    if (rel.startsWith("..") || isAbsolute(rel)) return { segments: null, exactRoot: false };
    const segments = pathSegments(rel, platform);
    return { segments, exactRoot: segments.length === 0 };
  }
  const segments = pathSegments(raw, platform);
  return { segments, exactRoot: segments.length === 0 };
}

/**
 * Longest active leaf module whose path is a segment-wise prefix of cwd.
 * An empty-path root only matches the repository root exactly; for a nested
 * unmatched path use the project default or the real `general` module.
 */
export function matchModulePath(modules, cwdOrRelativePath, options = {}) {
  const list = asArray(modules).map(normalizeModule).filter(Boolean);
  const { segments, exactRoot } = relativeRepositoryPath(cwdOrRelativePath, options);
  if (!segments) return null;
  if (segments.length === 0 && exactRoot) {
    const root = list.find((module) => usableAutoModule(module) && module.path === "");
    if (root) return root;
  }
  const matches = [];
  for (const module of list) {
    if (!usableAutoModule(module)) continue;
    const moduleSegments = pathSegments(module.path, options.platform);
    if (!moduleSegments || moduleSegments.length > segments.length) continue;
    if (moduleSegments.length === 0 && segments.length !== 0) continue;
    if (!moduleSegments.every((segment, index) => segment === segments[index])) continue;
    matches.push(module);
  }
  matches.sort((a, b) => {
    const lengthDifference = pathSegments(b.path, options.platform).length
      - pathSegments(a.path, options.platform).length;
    if (lengthDifference) return lengthDifference;
    return a.moduleId.localeCompare(b.moduleId);
  });
  return matches[0] || null;
}

function fallbackModule(modules, defaultModuleId = "") {
  const list = asArray(modules).map(normalizeModule).filter(Boolean);
  const byId = (id) => list.find((module) => module.moduleId === id);
  const preferred = normalizeId(defaultModuleId, MODULE_ID_RE);
  const defaultModule = byId(preferred);
  if (usableAutoModule(defaultModule)) return defaultModule;
  const general = list.find((module) => usableAutoModule(module) && isGeneral(module));
  if (general) return general;
  // Older project payloads represented general as the sole empty-path root.
  const roots = list.filter((module) => usableAutoModule(module) && module.path === "");
  return roots.length === 1 ? roots[0] : null;
}

function normalizePermissions(raw) {
  const permissions = raw && typeof raw === "object" ? raw : {};
  const writableAreas = asArray(permissions.writable_areas ?? permissions.writableAreas)
    .filter((area) => ["team", "tech", "public"].includes(area));
  return {
    canReadTechnical: Boolean(permissions.can_read_technical ?? permissions.canReadTechnical),
    writableAreas,
    canManage: Boolean(permissions.can_manage ?? permissions.canManage),
  };
}

function snapshotFromResult(result, projectId) {
  const raw = result && typeof result === "object" ? result : {};
  const project = raw.project && typeof raw.project === "object" ? raw.project : {};
  const roles = [...new Set(asArray(raw.roles ?? raw.active_roles ?? raw.activeRoles)
    .map(normalizeRole).filter(Boolean))];
  const permissions = normalizePermissions(raw.permissions ?? project.permissions);
  const modules = asArray(raw.modules ?? raw.module_tree ?? raw.moduleTree ?? raw.items)
    .flatMap((entry) => Array.isArray(entry?.children) ? [entry, ...entry.children] : [entry])
    .map(normalizeModule)
    .filter(Boolean);
  return {
    projectId: firstText(raw.project_id, raw.projectId, project.id, projectId),
    revision: raw.revision ?? project.revision ?? null,
    status: firstText(raw.status, project.status) || "active",
    roles,
    modules,
    defaultModuleId: firstText(raw.default_module_id, raw.defaultModuleId, project.default_module_id) || null,
    knowledgeRoot: firstText(raw.knowledge_root, raw.knowledgeRoot, project.knowledge_root) || null,
    permissions: raw.permissions || project.permissions || {},
    ...permissions,
  };
}

function emptyContext(projectId = null, reason = "disabled") {
  return {
    projectId,
    moduleId: null,
    module: null,
    resolved: false,
    reason,
    degraded: reason === "disabled" ? "" : reason,
    revision: null,
    status: "",
    roles: EMPTY_ROLES,
    activeRole: null,
    modules: EMPTY_ROLES,
    defaultModuleId: null,
    knowledgeRoot: null,
    canReadTechnical: false,
    writableAreas: EMPTY_ROLES,
    canManage: false,
    cachedAt: 0,
    fromCache: false,
    etag: "",
  };
}

function selectContextSnapshot(snapshot, selection, options = {}) {
  const projectId = snapshot.projectId;
  const base = {
    ...emptyContext(projectId, ""),
    revision: snapshot.revision ?? null,
    status: snapshot.status || "active",
    roles: snapshot.roles || [],
    modules: snapshot.modules || [],
    defaultModuleId: snapshot.defaultModuleId || null,
    knowledgeRoot: snapshot.knowledgeRoot || null,
    canReadTechnical: Boolean(snapshot.canReadTechnical),
    writableAreas: snapshot.writableAreas || [],
    canManage: Boolean(snapshot.canManage),
    cachedAt: Number(options.cachedAt) || 0,
    fromCache: Boolean(options.fromCache),
    etag: options.etag || "",
  };
  if (base.status && base.status !== "active") {
    return { ...base, reason: "project_archived", degraded: "project_archived" };
  }

  let module = null;
  if (selection.explicitModuleId) {
    module = base.modules.find((entry) => entry.moduleId === selection.explicitModuleId) || null;
    if (!module) return { ...base, reason: "module_not_found", degraded: "module_not_found" };
    if (!usableAutoModule(module)) return { ...base, reason: "module_unavailable", degraded: "module_unavailable" };
  } else {
    module = matchModulePath(base.modules, options.cwd || "", options)
      || fallbackModule(base.modules, base.defaultModuleId);
    if (!module && base.defaultModuleId && MODULE_ID_RE.test(base.defaultModuleId)) {
      module = normalizeModule({ module_id: base.defaultModuleId, path: "", is_leaf: true });
    }
  }
  if (!module) return { ...base, reason: "module_unresolved", degraded: "module_unresolved" };

  const requestedRole = selection.activeRole;
  const activeRole = requestedRole
    ? (base.roles.includes(requestedRole) ? requestedRole : null)
    : (base.roles.length === 1 ? base.roles[0] : null);
  const roleRejected = requestedRole && !activeRole ? "role_not_granted" : "";
  const reason = text(options.degraded) || roleRejected;
  return {
    ...base,
    moduleId: module.moduleId,
    module,
    activeRole,
    resolved: true,
    reason,
    degraded: reason,
  };
}

async function getContext(fetchImpl, path, { baseUrl = "", headers, timeoutMs, fetchJSON, signal } = {}) {
  if (typeof fetchJSON === "function") {
    const response = await fetchJSON(path, { method: "GET", headers }, { timeoutMs, signal });
    return {
      ok: Boolean(response?.ok),
      status: Number(response?.status) || 0,
      result: response?.result ?? null,
      error: response?.error,
      etag: text(response?.etag),
    };
  }
  if (typeof fetchImpl !== "function") throw new TypeError("no project context fetch implementation");
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(new Error("project context timeout")), Math.max(1000, timeoutMs || 8000));
  const onAbort = () => controller.abort(signal?.reason || new Error("aborted"));
  if (signal) {
    if (signal.aborted) onAbort();
    else signal.addEventListener("abort", onAbort, { once: true });
  }
  try {
    const response = await fetchImpl(`${baseUrl}${path}`, { method: "GET", headers, signal: controller.signal });
    const status = Number(response?.status) || 0;
    if (status === 304) return { ok: false, status, result: null, etag: response.headers?.get?.("etag") || "" };
    let body = null;
    try { body = await response.json(); } catch { body = null; }
    return {
      ok: Boolean(response?.ok) && body?.status !== "error",
      status,
      result: body?.result ?? body ?? null,
      error: body?.error,
      etag: response?.headers?.get?.("etag") || "",
    };
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener?.("abort", onAbort);
  }
}

function failureReason(status, error) {
  if (status === 403 || status === 401) return "forbidden";
  if (status === 404) return "not_found";
  if (status === 405) return "unsupported";
  if (status === 429) return "rate_limited";
  if (status === 503) return "unavailable";
  if (status === 409 || status === 412) return "unavailable";
  if (!status || error?.name === "AbortError" || error?.aborted) return "timeout";
  if (status >= 500) return "unavailable";
  return status ? `http_${status}` : "network";
}

function requestHeaders(config, etag) {
  const headers = { Accept: "application/json" };
  if (config.apiKey) headers.Authorization = `Bearer ${config.apiKey}`;
  if (config.sendIdentityHeaders !== false && config.account) {
    headers["X-OpenViking-Account"] = config.account;
  }
  if (config.sendIdentityHeaders !== false && config.user) headers["X-OpenViking-User"] = config.user;
  if (etag) headers["If-None-Match"] = etag;
  return headers;
}

/**
 * Resolve project/module/role. Never throws for cache, HTTP, timeout or parsing
 * failures. `config` may contain flat resolved knobs or a raw `project` object.
 */
export async function resolveProjectContext(options = {}) {
  const { config = {}, cwd = process.cwd(), now = Date.now() } = options;
  const selection = projectSelection(config);
  const projectId = normalizeId(selection.projectId, PROJECT_ID_RE);
  if (!projectId) {
    return emptyContext(null, selection.projectId ? "invalid_project_id" : "disabled");
  }

  const identity = cacheIdentity(config, projectId);
  const file = options.cachePath || projectCachePath({
    config,
    projectId,
    env: options.env || process.env,
    cacheDir: options.cacheDir || "",
  });
  const ttlMs = Number.isFinite(Number(options.ttlMs)) ? Math.max(0, Number(options.ttlMs)) : PROJECT_CONTEXT_TTL_MS;
  // The documented key has exactly server/account/user/project. If an API-key
  // deployment exposes neither identity field, that tuple cannot distinguish
  // two principals; do not persist or reuse permission summaries across keys.
  const cacheable = Boolean(identity.account && identity.user);
  const cached = cacheable ? await readCache(file, identity) : null;
  const gitRoot = options.gitRoot || findRepositoryRoot(cwd);
  const selectOptions = {
    ...options,
    cwd,
    gitRoot,
    platform: options.platform || process.platform,
  };

  if (cached && now - cached.cachedAt < ttlMs) {
    return selectContextSnapshot(cached.snapshot, selection, {
      ...selectOptions,
      cachedAt: cached.cachedAt,
      fromCache: true,
      etag: cached.etag,
    });
  }

  const baseUrl = serverIdentity(config);
  const path = `/api/v1/projects/${encodeURIComponent(projectId)}/context`;
  const timeoutMs = Math.max(1000, Number(selection.knowledge.timeoutMs) || 8000);
  try {
    const response = await getContext(options.fetchImpl || options.globalFetch || globalThis.fetch, path, {
      baseUrl,
      headers: requestHeaders(config, cached?.etag),
      timeoutMs,
      fetchJSON: options.fetchJSON || config.fetchJSON,
      signal: options.signal,
    });
    if (response.status === 304 && cached) {
      const refreshedAt = now;
      if (cacheable) await writeCache(file, identity, cached.snapshot, cached.etag, refreshedAt);
      return selectContextSnapshot(cached.snapshot, selection, {
        ...selectOptions,
        cachedAt: refreshedAt,
        fromCache: true,
        etag: cached.etag,
      });
    }
    if (!response.ok || !response.result) {
      const reason = failureReason(response.status, response.error);
      // A recent network/5xx failure may use the last module map. Explicit
      // auth/route failures never fall back to stale role/permission data.
      if (cached && ["timeout", "network", "unavailable", "rate_limited"].includes(reason)) {
        return selectContextSnapshot(cached.snapshot, selection, {
          ...selectOptions,
          cachedAt: cached.cachedAt,
          fromCache: true,
          etag: cached.etag,
          degraded: reason,
        });
      }
      return { ...emptyContext(projectId, reason), status: "unavailable" };
    }
    const snapshot = snapshotFromResult(response.result, projectId);
    if (snapshot.projectId !== projectId) return emptyContext(projectId, "invalid_response");
    const etag = response.etag || "";
    if (cacheable) await writeCache(file, identity, snapshot, etag, now);
    return selectContextSnapshot(snapshot, selection, { ...selectOptions, cachedAt: now, etag });
  } catch (error) {
    const reason = failureReason(0, error);
    if (cached && ["timeout", "network"].includes(reason)) {
      return selectContextSnapshot(cached.snapshot, selection, {
        ...selectOptions,
        cachedAt: cached.cachedAt,
        fromCache: true,
        etag: cached.etag,
      });
    }
    return emptyContext(projectId, reason);
  }
}

/** Fields for session create/first auto-create message; never half a pair. */
export function projectPayload(ctx) {
  if (!ctx || !ctx.resolved) return {};
  const projectId = normalizeId(ctx.projectId, PROJECT_ID_RE);
  const moduleId = normalizeId(ctx.moduleId, MODULE_ID_RE);
  return projectId && moduleId ? { project_id: projectId, module_id: moduleId } : {};
}

/**
 * Reserved session tags. An explicit local role is accepted only when the
 * server reported it; otherwise exactly one role may be added automatically.
 */
export function projectTags(ctx) {
  const payload = projectPayload(ctx);
  if (!payload.project_id) return {};
  const role = ctx.activeRole || (ctx.roles?.length === 1 ? ctx.roles[0] : "");
  return {
    project: payload.project_id,
    module: payload.module_id,
    ...(role ? { role } : {}),
  };
}
