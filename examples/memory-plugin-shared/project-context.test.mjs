import assert from "node:assert/strict";
import { mkdtemp, readFile, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  matchModulePath,
  projectCacheKey,
  projectPayload,
  projectTags,
  resolveProjectContext,
} from "../agent-hook-plugin/lib/project-context.mjs";

const MODULES = [
  { module_id: "mod_root", name: "root", path: "", is_leaf: false },
  { module_id: "mod_general", name: "general", slug: "general", path: "general", is_leaf: true },
  { module_id: "mod_api", name: "API", path: "src/api", is_leaf: true },
  { module_id: "mod_api_v2", name: "API v2", path: "src/api/v2", is_leaf: true },
  { module_id: "mod_disabled", name: "disabled", path: "src/api/v2/internal", is_leaf: true, status: "archived" },
];

function contextResult(overrides = {}) {
  return {
    project_id: "p1",
    revision: 7,
    status: "active",
    roles: ["dev", "pm"],
    default_module_id: "mod_general",
    knowledge_root: "viking://resources/projects/p1",
    permissions: { can_read_technical: true, writable_areas: ["team", "tech"] },
    modules: MODULES,
    ...overrides,
  };
}

function jsonResponse(result, { status = 200, etag = "" } = {}) {
  return new Response(JSON.stringify({ status: "ok", result }), {
    status,
    headers: { "content-type": "application/json", ...(etag ? { etag } : {}) },
  });
}

async function cacheDir(t) {
  const dir = await mkdtemp(join(tmpdir(), "ov-project-context-"));
  t.after(async () => {
    const { rm } = await import("node:fs/promises");
    await rm(dir, { recursive: true, force: true });
  });
  return dir;
}

function config(overrides = {}) {
  return {
    baseUrl: "http://127.0.0.1:1933",
    account: "acme",
    user: "alice",
    apiKey: "secret",
    sendIdentityHeaders: true,
    projectId: "p1",
    ...overrides,
  };
}

test("absent project config produces no request fields and never fetches", async () => {
  const ctx = await resolveProjectContext({
    config: {},
    cwd: process.cwd(),
    fetchImpl: async () => { throw new Error("must not fetch"); },
  });
  assert.equal(ctx.projectId, null);
  assert.equal(ctx.resolved, false);
  assert.deepEqual(projectPayload(ctx), {});
  assert.deepEqual(projectTags(ctx), {});
});

test("longest module match respects path segments, separators, case and leaf status", () => {
  assert.equal(matchModulePath(MODULES, "src/api/v2/routes.ts", { platform: "linux" }).moduleId, "mod_api_v2");
  assert.equal(matchModulePath(MODULES, "src\\API\\routes.ts", { platform: "win32" }).moduleId, "mod_api");
  assert.equal(matchModulePath(MODULES, "src/api2/routes.ts", { platform: "linux" }), null);
  assert.equal(matchModulePath(MODULES, "src/api/v2/internal/x", { platform: "linux" }).moduleId, "mod_api_v2");
  assert.equal(matchModulePath(MODULES, "unrelated/path", { platform: "linux" }), null);
  assert.equal(matchModulePath(MODULES, ".", { platform: "linux" }), null, "a non-leaf root cannot own a session");
});

test("resolve uses raw workspace config and falls back to the real general module", async (t) => {
  const dir = await cacheDir(t);
  const calls = [];
  const ctx = await resolveProjectContext({
    config: config({
      projectId: "",
      project: { id: "p1", active_role: "sales" },
    }),
    cwd: "unrelated/path",
    gitRoot: "",
    cacheDir: dir,
    now: 1000,
    fetchImpl: async (url, init) => {
      calls.push({ url, init });
      return jsonResponse(contextResult());
    },
  });
  assert.equal(ctx.resolved, true);
  assert.equal(ctx.moduleId, "mod_general");
  assert.equal(ctx.activeRole, null, "a role absent from the server response is not accepted");
  assert.equal(ctx.reason, "role_not_granted");
  assert.deepEqual(projectPayload(ctx), { project_id: "p1", module_id: "mod_general" });
  assert.equal(calls.length, 1);
  assert.match(calls[0].url, /\/api\/v1\/projects\/p1\/context$/);
  assert.equal(calls[0].init.headers.Authorization, "Bearer secret");
  assert.equal(calls[0].init.headers["X-OpenViking-Account"], "acme");
  assert.deepEqual(projectTags(ctx), { project: "p1", module: "mod_general" }, "multiple roles and rejected role add none");
});

test("a single valid server role is added only when no active role was selected", async (t) => {
  const dir = await cacheDir(t);
  const ctx = await resolveProjectContext({
    config: config(),
    cwd: "src/api",
    cacheDir: dir,
    fetchImpl: async () => jsonResponse(contextResult({ roles: ["dev"] })),
  });
  assert.equal(ctx.activeRole, "dev");
  assert.deepEqual(projectTags(ctx), { project: "p1", module: "mod_api", role: "dev" });
});

test("fresh cache avoids fetch; expiry sends If-None-Match and 304 refreshes it", async (t) => {
  const dir = await cacheDir(t);
  let calls = 0;
  const fetchImpl = async (_url, init) => {
    calls += 1;
    assert.equal(init.headers["If-None-Match"], undefined);
    return jsonResponse(contextResult(), { etag: '"rev-7"' });
  };
  const first = await resolveProjectContext({ config: config(), cwd: "src/api", cacheDir: dir, now: 10_000, fetchImpl });
  assert.equal(first.fromCache, false);
  const second = await resolveProjectContext({
    config: config(), cwd: "src/api", cacheDir: dir, now: 11_000,
    fetchImpl: async () => { throw new Error("fresh cache must not fetch"); },
  });
  assert.equal(second.fromCache, true);
  assert.equal(calls, 1);

  const third = await resolveProjectContext({
    config: config(), cwd: "src/api", cacheDir: dir, now: 10_000 + 6 * 60_000,
    fetchImpl: async (_url, init) => {
      calls += 1;
      assert.equal(init.headers["If-None-Match"], '"rev-7"');
      return new Response(null, { status: 304, headers: { etag: '"rev-7"' } });
    },
  });
  assert.equal(third.fromCache, true);
  assert.equal(third.revision, 7);
  assert.equal(calls, 2);
});

test("corrupt, incompatible and other-identity caches are misses", async (t) => {
  const dir = await cacheDir(t);
  const first = await resolveProjectContext({
    config: config(), cwd: "src/api", cacheDir: dir, now: 1000,
    fetchImpl: async () => jsonResponse(contextResult({ roles: ["dev"] })),
  });
  assert.equal(first.resolved, true);

  let calls = 0;
  const fetchImpl = async () => {
    calls += 1;
    return jsonResponse(contextResult({ roles: ["sales"], default_module_id: "mod_general" }));
  };
  const switched = await resolveProjectContext({
    config: config({ user: "bob" }), cwd: "src/api", cacheDir: dir, now: 2000, fetchImpl,
  });
  assert.deepEqual(switched.roles, ["sales"]);
  assert.equal(calls, 1);

  const sameIdentity = config();
  const key = projectCacheKey({ server: sameIdentity.baseUrl, account: "acme", user: "alice", project: "p1" });
  const file = join(dir, `${key}.json`);
  const cached = JSON.parse(await readFile(file, "utf8"));
  cached.version = 999;
  await writeFile(file, JSON.stringify(cached));
  await resolveProjectContext({ config: sameIdentity, cwd: "src/api", cacheDir: dir, now: 3000, fetchImpl });
  assert.equal(calls, 2, "incompatible version must be rebuilt");

  await writeFile(file, "{not json");
  await resolveProjectContext({ config: sameIdentity, cwd: "src/api", cacheDir: dir, now: 4000, fetchImpl });
  assert.equal(calls, 3, "corrupt JSON must be rebuilt");
});

for (const [status, reason] of [[403, "forbidden"], [404, "not_found"], [405, "unsupported"], [429, "rate_limited"], [503, "unavailable"]]) {
  test(`HTTP ${status} degrades without throwing or producing a binding`, async (t) => {
    const dir = await cacheDir(t);
    const ctx = await resolveProjectContext({
      config: config(), cwd: "src/api", cacheDir: dir,
      fetchImpl: async () => new Response(JSON.stringify({ error: { code: "X" } }), {
        status, headers: { "content-type": "application/json" },
      }),
    });
    assert.equal(ctx.resolved, false);
    assert.equal(ctx.reason, reason);
    assert.deepEqual(projectPayload(ctx), {});
  });
}

test("timeout and network errors degrade without throwing", async (t) => {
  const dir = await cacheDir(t);
  for (const error of [Object.assign(new Error("aborted"), { name: "AbortError" }), new TypeError("fetch failed")]) {
    const ctx = await resolveProjectContext({
      config: config(), cwd: "src/api", cacheDir: dir,
      fetchImpl: async () => { throw error; },
    });
    assert.equal(ctx.resolved, false);
    assert.ok(["timeout", "network"].includes(ctx.reason));
    assert.deepEqual(projectPayload(ctx), {});
  }
});

test("explicit unknown module is not replaced by a path match", async (t) => {
  const dir = await cacheDir(t);
  const ctx = await resolveProjectContext({
    config: config({ projectModuleId: "mod_missing" }), cwd: "src/api", cacheDir: dir,
    fetchImpl: async () => jsonResponse(contextResult()),
  });
  assert.equal(ctx.resolved, false);
  assert.equal(ctx.reason, "module_not_found");
  assert.deepEqual(projectPayload(ctx), {});
});
