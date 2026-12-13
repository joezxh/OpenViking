/** Debounced, best-effort manifest upload invoked only from capture paths. */

import { readHookState, withAgentHookLock, writeHookState } from "./agent-hook-runtime.mjs";
import { collectProjectManifest, uploadProjectManifest } from "./project-manifest.mjs";
import { runProjectGit } from "./project-git.mjs";
import { findRepositoryRoot } from "./project-context.mjs";

const STALE_MS = 120_000;

export async function maybeUploadProjectManifest(ctx) {
  const { cfg, project, log } = ctx;
  if (!project?.resolved || !cfg.projectManifestAutoUpload) return { skipped: "unresolved" };
  const debounceMs = Math.max(1000, Number(cfg.projectManifestDebounceMs) || 30_000);
  const now = Date.now();
  const done = await withAgentHookLock(ctx.host.id, `${ctx.stateKey}:project-manifest`, async (stateFile) => {
    const state = await readHookState(ctx.host.id, `${ctx.stateKey}:project-manifest`, cfg);
    if (state.lastUploadedAt && now - Number(state.lastUploadedAt) < debounceMs) {
      return { skipped: "debounced" };
    }
    if (state.inProgressAt && now - Number(state.inProgressAt) < STALE_MS) {
      return { skipped: "in_progress" };
    }
    await writeHookState(ctx.host.id, `${ctx.stateKey}:project-manifest`, {
      ...state, inProgressAt: now, projectId: project.projectId, workspaceId: "",
    }, cfg);
    let result;
    try {
      const cwd = ctx.cwd || process.cwd();
      const gitRoot = findRepositoryRoot(cwd);
      if (!gitRoot) return { skipped: "not_a_git_workspace" };
      const collected = await collectProjectManifest({
        cwd,
        gitRoot,
        identity: `${cfg.account || ""}:${cfg.user || ""}`,
        includeUntracked: cfg.projectManifestIncludeUntracked === true,
        git: (args) => runProjectGit(gitRoot, args),
      });
      if (!collected.available) {
        await writeHookState(ctx.host.id, `${ctx.stateKey}:project-manifest`, {
          ...state, inProgressAt: 0, lastAttemptAt: now, reason: collected.reason,
        }, cfg);
        return { skipped: collected.reason };
      }
      result = await uploadProjectManifest({
        fetchJSON: ctx.fetchJSON,
        projectId: project.projectId,
        snapshot: collected.snapshot,
      });
      const next = {
        ...state,
        inProgressAt: 0,
        lastAttemptAt: now,
        ...(result?.ok ? {
          lastUploadedAt: now,
          manifestHash: collected.snapshot.manifest_hash,
          workspaceId: collected.snapshot.workspace_id,
        } : { lastError: result?.status || "upload_failed" }),
      };
      await writeHookState(ctx.host.id, `${ctx.stateKey}:project-manifest`, next, cfg);
      if (!result?.ok) log("project_manifest_degraded", { status: result?.status || 0 });
      return { ok: Boolean(result?.ok), fileCount: collected.files.length, status: result?.status || 0 };
    } catch (error) {
      await writeHookState(ctx.host.id, `${ctx.stateKey}:project-manifest`, {
        ...state, inProgressAt: 0, lastAttemptAt: now, lastError: error?.code || "collection_failed",
      }, cfg).catch(() => {});
      log("project_manifest_degraded", { reason: error?.code || "collection_failed" });
      // A too-large or unreadable repository must not fail personal capture.
      return { ok: false, error: error?.code || "collection_failed" };
    }
  }, {
    hookStateDir: cfg.hookStateDir,
    waitMs: 100,
    staleMs: STALE_MS,
    heartbeatMs: 10_000,
  });
  return done || { skipped: "locked" };
}
