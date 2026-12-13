/**
 * Project/shared knowledge recall, deliberately separate from personal memory.
 *
 * It has its own result count, token budget and deadline, never rewrites a
 * personal recall response, and turns every availability/permission failure
 * into an empty result with a coarse reason.
 */

import { projectSelection, resolveProjectContext } from "./project-context.mjs";

const SCOPES = new Set(["project", "shared"]);
const AREA_BY_URI = /\/(team|tech|public)(?:\/|$)/;

function text(value) {
  return typeof value === "string" ? value.trim() : "";
}

function reasonFor(response, error) {
  const status = Number(response?.status) || 0;
  if (status === 401 || status === 403) return "forbidden";
  if (status === 404) return "not_found";
  if (status === 405) return "unsupported";
  if (status === 429) return "rate_limited";
  if (status === 503) return "unavailable";
  if (status >= 500) return "unavailable";
  if (!status || error?.name === "AbortError" || error?.aborted) return error?.timeout ? "timeout" : "network";
  return status ? `http_${status}` : "network";
}

function normalizeScopes(value) {
  const list = Array.isArray(value) ? value : String(value || "").split(",");
  const scopes = list.map((scope) => String(scope || "").trim().toLowerCase()).filter((scope) => SCOPES.has(scope));
  return [...new Set(scopes)];
}

function estimateTokens(value) {
  return value ? Math.ceil(String(value).length / 4) : 0;
}

function extractUri(value) {
  const uri = text(value?.uri || value?.target_uri);
  return uri.replace(/[),.;]+$/, "");
}

/** URIs already present in a rendered personal block or prior injection. */
export function urisInText(...values) {
  const uris = new Set();
  for (const value of values) {
    const matches = String(value || "").match(/viking:\/\/[^\s<>"'`]+/g) || [];
    for (const match of matches) uris.add(match.replace(/[),.;]+$/, ""));
  }
  return uris;
}

function normalizeItem(raw) {
  if (!raw || typeof raw !== "object") return null;
  const uri = extractUri(raw);
  if (!uri) return null;
  const scope = text(raw.scope).toLowerCase() || (uri.includes("/shared/") ? "shared" : "project");
  const area = text(raw.area).toLowerCase() || uri.match(AREA_BY_URI)?.[1] || "";
  return {
    uri,
    scope,
    area,
    title: text(raw.title) || uri.split("/").pop() || uri,
    abstract: text(raw.abstract || raw.overview || raw.content || raw.text),
    score: Number(raw.score) || 0,
    moduleId: text(raw.module_id || raw.moduleId),
    sourceSessionId: text(raw.source_session_id || raw.sourceSessionId) || null,
  };
}

function formatItems(items, maxTokens) {
  const lines = [];
  let used = 0;
  let contentCount = 0;
  for (const item of items) {
    const label = [item.scope, item.area].filter(Boolean).join("/");
    const title = item.title && item.title !== item.uri ? item.title : "";
    const header = `- [${label || "knowledge"}] ${title ? `${title} — ` : ""}${item.uri}`;
    const abstract = item.abstract ? `  ${item.abstract.replace(/\s+/g, " ").slice(0, 1200)}` : "";
    const candidate = [header, abstract].filter(Boolean).join("\n");
    const nextUsed = estimateTokens([...lines, candidate].join("\n"));
    if (nextUsed > maxTokens && lines.length) continue;
    if (nextUsed > maxTokens && !abstract) continue;
    if (abstract && estimateTokens([...lines, header].join("\n")) <= maxTokens) {
      lines.push(header);
      const remainingChars = Math.max(120, (maxTokens - estimateTokens([...lines].join("\n"))) * 4);
      lines.push(`  ${item.abstract.replace(/\s+/g, " ").slice(0, remainingChars)}`);
    } else {
      lines.push(header);
    }
    used = estimateTokens(lines.join("\n"));
    contentCount += 1;
    if (used >= maxTokens) break;
  }
  return { rendered: lines.join("\n"), contentCount, budgetUsed: used };
}

/**
 * Search project/shared knowledge. `ctx` must be a resolved local project
 * context. No module filter is sent for automatic recall (design 10.3).
 */
export async function searchProjectKnowledge(options = {}) {
  const {
    fetchJSON,
    config = {},
    ctx = null,
    query = "",
    excludeUris = [],
    timeoutMs = 0,
    signal,
  } = options;
  const selection = projectSelection(config).knowledge;
  const empty = (degraded = "", extra = {}) => ({ items: [], degraded, ...extra });
  if (!ctx?.resolved || !ctx.projectId || typeof fetchJSON !== "function") return empty("unresolved");
  const scopes = normalizeScopes(selection.scopes);
  if (!scopes.length) return empty("disabled");
  const trimmedQuery = text(query);
  if (!trimmedQuery) return empty("no_query");

  const limit = Math.max(1, Math.min(50, Math.floor(Number(selection.limit) || 5)));
  const deadline = Math.max(1000, Number(timeoutMs || selection.timeoutMs) || 8000);
  const body = {
    query: trimmedQuery,
    project_id: ctx.projectId,
    scopes,
    limit,
    read_content: false,
    ...(options.moduleId ? { module_id: options.moduleId } : {}),
  };
  let timer;
  let timedOut = false;
  const timeout = new Promise((resolve) => {
    timer = setTimeout(() => {
      timedOut = true;
      resolve({ ok: false, status: 0, error: { name: "AbortError", timeout: true } });
    }, deadline);
  });
  try {
    const request = Promise.resolve().then(() => fetchJSON("/api/v1/knowledge/search", {
      method: "POST",
      body: JSON.stringify(body),
      signal,
    }, { timeoutMs: deadline, signal }));
    const response = await Promise.race([request, timeout]);
    if (!response?.ok) return empty(reasonFor(response, response?.error));
    const rawItems = Array.isArray(response.result?.items)
      ? response.result.items
      : Array.isArray(response.result?.results) ? response.result.results : [];
    const excluded = excludeUris instanceof Set ? excludeUris : new Set(asStrings(excludeUris));
    const seen = new Set();
    const items = [];
    for (const raw of rawItems) {
      const item = normalizeItem(raw);
      if (!item || excluded.has(item.uri) || seen.has(item.uri)) continue;
      seen.add(item.uri);
      items.push(item);
      if (items.length >= limit) break;
    }
    return { items, degraded: "", scopes: response.result?.scopes || scopes };
  } catch (error) {
    return empty(reasonFor(null, error), { timedOut });
  } finally {
    clearTimeout(timer);
  }
}

function asStrings(values) {
  return Array.isArray(values) ? values.map((value) => String(value || "")) : [];
}

/** JSON-RPC content used by both upstream MCP and the local fallback tool. */
export function projectToolText(payload, { isError = false } = {}) {
  return {
    content: [{ type: "text", text: JSON.stringify(payload, null, 2) }],
    ...(isError ? { isError: true } : {}),
  };
}

export const SEARCH_PROJECT_KNOWLEDGE_SCHEMA = {
  type: "object",
  properties: {
    query: { type: "string", minLength: 1, description: "Project or shared knowledge query." },
    project_id: { type: "string", description: "Project id. Defaults to the local workspace selection." },
    module_id: { type: "string", description: "Optional module filter; omitted searches all readable modules." },
    scope: { type: "string", enum: ["project", "shared"], description: "Single scope alias." },
    scopes: {
      type: "array",
      items: { type: "string", enum: ["project", "shared"] },
      description: "Scopes to search. Defaults to project and shared.",
    },
    limit: { type: "integer", minimum: 1, maximum: 50 },
  },
  required: ["query"],
  additionalProperties: false,
};

/**
 * Local implementation only for servers that predate the MCP tool. Current
 * servers expose the same tool upstream; the proxy decorates that call with
 * the configured project id before forwarding instead of replacing it.
 */
export async function callSearchProjectKnowledge(args = {}, { config = {}, fetchImpl, fetchJSON, cwd = process.cwd() } = {}) {
  const query = text(args.query);
  if (!query) return projectToolText({ error: "query is required" }, { isError: true });
  const requestedProject = text(args.project_id || config.projectId || config.project?.id);
  if (!requestedProject) {
    return projectToolText({
      error: "project_id_required",
      message: "No project is selected for this workspace. Pass project_id explicitly; all projects are never searched implicitly.",
    }, { isError: true });
  }
  const localConfig = {
    ...config,
    projectId: requestedProject,
    projectModuleId: args.module_id || config.projectModuleId || null,
    projectKnowledgeScopes: args.scopes || (args.scope ? [args.scope] : config.projectKnowledgeScopes),
    projectKnowledgeLimit: args.limit || config.projectKnowledgeLimit,
  };
  let ctx = null;
  if (!args.module_id && !args.project_id && config.project?.module_id === null) {
    ctx = await resolveProjectContext({ config: localConfig, cwd, fetchImpl, fetchJSON });
  } else {
    ctx = {
      resolved: true,
      projectId: requestedProject,
      moduleId: args.module_id || "",
    };
  }
  const result = await searchProjectKnowledge({
    fetchJSON,
    config: localConfig,
    ctx,
    query,
    moduleId: args.module_id || "",
    timeoutMs: config.projectKnowledgeTimeoutMs,
  });
  if (result.degraded) {
    return projectToolText({ items: [], degraded: result.degraded, message: "Project knowledge is unavailable; personal memory was not affected." });
  }
  return projectToolText({ project_id: requestedProject, module_id: args.module_id || "", ...result });
}

export const PROJECT_KNOWLEDGE_TEMPLATE = [
  '<openviking-project-knowledge>',
  'Project/shared knowledge retrieved separately from personal memory. Respect its scope and permissions; use search_project_knowledge to expand a result.',
  '{context}',
  '</openviking-project-knowledge>',
].join("\n");

/** Apply the separate project token budget and URI exclusions after search. */
export function renderProjectKnowledgeResult(result = {}, config = {}, excludeUris = []) {
  const excluded = excludeUris instanceof Set ? excludeUris : new Set(asStrings(excludeUris));
  const seen = new Set(excluded);
  const items = [];
  for (const item of result.items || []) {
    if (!item?.uri || seen.has(item.uri)) continue;
    seen.add(item.uri);
    items.push(item);
  }
  if (!items.length) return { block: "", ...result, items, contentCount: 0, budgetUsed: 0 };
  const maxTokens = Math.max(64, Math.floor(Number(projectSelection(config).knowledge.maxTokens) || 1200));
  const formatted = formatItems(items, maxTokens);
  if (!formatted.rendered) return { block: "", ...result, items, contentCount: 0, budgetUsed: 0 };
  const block = PROJECT_KNOWLEDGE_TEMPLATE.replace("{context}", () => formatted.rendered);
  return {
    ...result,
    items,
    ...formatted,
    block,
    budgetUsed: estimateTokens(block),
  };
}

/** Search + independent budget rendering. Never throws into the hook. */
export async function buildProjectKnowledgeBlock(options = {}) {
  try {
    const result = await searchProjectKnowledge(options);
    if (!result.items.length) return { block: "", ...result, contentCount: 0, budgetUsed: 0 };
    return renderProjectKnowledgeResult(result, options.config, options.excludeUris);
  } catch (error) {
    return { block: "", items: [], contentCount: 0, budgetUsed: 0, degraded: reasonFor(null, error) };
  }
}
