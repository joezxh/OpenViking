/** Harness-side defaults for the upstream search_project_knowledge MCP tool. */

import { createOvHttp } from "./ov-http.mjs";
import { resolveProjectContext } from "./project-context.mjs";

export function createProjectKnowledgeDecorator({ cwd = process.cwd() } = {}) {
  return async function decorate(args = {}, { config = {}, fetchImpl } = {}) {
    const next = args && typeof args === "object" ? { ...args } : {};
    const explicitProject = String(next.project_id || "").trim();
    const projectId = explicitProject || config.projectId || config.project?.id || "";
    if (projectId && !next.project_id) next.project_id = projectId;
    if (!next.scopes && !next.scope && Array.isArray(config.projectKnowledgeScopes)) {
      next.scopes = config.projectKnowledgeScopes;
    }
    if (next.limit === undefined && config.projectKnowledgeLimit !== undefined) {
      next.limit = config.projectKnowledgeLimit;
    }

    const explicitModule = String(next.module_id || "").trim();
    const configuredModule = config.projectModuleId || config.project?.module_id || "";
    if (!projectId && !explicitProject) {
      // The upstream tool supports shared-only search. Do not invent a project
      // or block that explicit request; the server applies shared ACLs.
      return next;
    }
    if (explicitModule || configuredModule) {
      if (!next.module_id && configuredModule) next.module_id = configuredModule;
      return next;
    }

    // Do not let an unresolved local module silently broaden a request that
    // explicitly asked for the current workspace module. The server still
    // enforces project membership and may search all readable modules when no
    // module filter is supplied; omission here is intentional and documented
    // in the tool result.
    const fetchJSON = createOvHttp(config, { fetchImpl });
    const ctx = await resolveProjectContext({ config, cwd, fetchJSON, fetchImpl });
    if (ctx.moduleId) next.module_id = ctx.moduleId;
    return next;
  };
}
