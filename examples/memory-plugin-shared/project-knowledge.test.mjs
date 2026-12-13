import assert from "node:assert/strict";
import test from "node:test";

import {
  buildProjectKnowledgeBlock,
  callSearchProjectKnowledge,
  renderProjectKnowledgeResult,
  searchProjectKnowledge,
  urisInText,
} from "../agent-hook-plugin/lib/project-knowledge.mjs";

const CTX = { resolved: true, projectId: "p1", moduleId: "mod_api" };
const CONFIG = {
  projectKnowledgeAutoRecall: true,
  projectKnowledgeScopes: ["project", "shared"],
  projectKnowledgeLimit: 2,
  projectKnowledgeMaxTokens: 1200,
  projectKnowledgeTimeoutMs: 1000,
};

function response(result, status = 200) {
  return { ok: status >= 200 && status < 300, status, result, error: status >= 400 ? { code: "ERR" } : null };
}

function item(uri, extra = {}) {
  return { uri, title: uri.split("/").pop(), abstract: "approved detail", score: 0.9, ...extra };
}

test("automatic search uses its own scope, limit and no module filter", async () => {
  const calls = [];
  const result = await searchProjectKnowledge({
    ctx: CTX,
    config: CONFIG,
    query: "auth flow",
    fetchJSON: async (path, init, options) => {
      calls.push({ path, body: JSON.parse(init.body), options });
      return response({ items: [item("viking://resources/projects/p1/tech/a.md")] });
    },
  });
  assert.equal(result.items.length, 1);
  assert.equal(calls[0].path, "/api/v1/knowledge/search");
  assert.equal(calls[0].body.project_id, "p1");
  assert.equal("module_id" in calls[0].body, false);
  assert.deepEqual(calls[0].body.scopes, ["project", "shared"]);
  assert.equal(calls[0].body.limit, 2);
  assert.equal(calls[0].options.timeoutMs, 1000);
});

test("all knowledge failure classes become empty degraded results", async () => {
  for (const status of [403, 404, 405, 429, 503]) {
    const result = await searchProjectKnowledge({
      ctx: CTX, config: CONFIG, query: "q",
      fetchJSON: async () => response(null, status),
    });
    assert.deepEqual(result.items, []);
    assert.ok(result.degraded, `status ${status} must be degraded`);
  }
  for (const error of [new Error("network down"), Object.assign(new Error("timeout"), { name: "AbortError" })]) {
    const result = await searchProjectKnowledge({
      ctx: CTX, config: CONFIG, query: "q",
      fetchJSON: async () => { throw error; },
    });
    assert.deepEqual(result.items, []);
    assert.ok(["network", "timeout"].includes(result.degraded));
  }
});

test("unresolved project, empty query and empty scopes do not call the server", async () => {
  let calls = 0;
  const fetchJSON = async () => { calls += 1; return response({ items: [] }); };
  assert.equal((await searchProjectKnowledge({ ctx: null, query: "q", fetchJSON, config: CONFIG })).degraded, "unresolved");
  assert.equal((await searchProjectKnowledge({ ctx: CTX, query: "", fetchJSON, config: CONFIG })).degraded, "no_query");
  assert.equal((await searchProjectKnowledge({ ctx: CTX, query: "q", fetchJSON, config: { ...CONFIG, projectKnowledgeScopes: [] } })).degraded, "disabled");
  assert.equal(calls, 0);
});

test("URI deduplication excludes personal hits and never mutates personal output", async () => {
  const personal = { block: "memory viking://resources/users/alice/memory/a.md", items: [{ uri: "viking://resources/users/alice/memory/a.md" }] };
  const result = {
    items: [
      item("viking://resources/users/alice/memory/a.md"),
      item("viking://resources/projects/p1/tech/b.md"),
      item("viking://resources/projects/p1/tech/b.md"),
    ],
  };
  const excluded = urisInText(personal.block);
  const rendered = renderProjectKnowledgeResult(result, CONFIG, excluded);
  assert.deepEqual(rendered.items.map((entry) => entry.uri), ["viking://resources/projects/p1/tech/b.md"]);
  assert.match(rendered.block, /openviking-project-knowledge/);
  assert.match(rendered.block, /tech\/b\.md/);
  assert.equal(personal.block, "memory viking://resources/users/alice/memory/a.md");
});

test("independent token budget is smaller than the configured personal budget", async () => {
  const result = { items: Array.from({ length: 5 }, (_, i) => item(`viking://resources/projects/p1/tech/${i}.md`, {
    title: `document ${i}`,
    abstract: "x".repeat(4000),
  })) };
  const rendered = renderProjectKnowledgeResult(result, { ...CONFIG, projectKnowledgeMaxTokens: 120 });
  assert.ok(rendered.budgetUsed <= 220, `separate block used ${rendered.budgetUsed} estimated tokens`);
  assert.ok(rendered.contentCount < 5);
});

test("manual search works with auto recall off and passes explicit module/scope/limit", async () => {
  const calls = [];
  const output = await callSearchProjectKnowledge({ query: "q", module_id: "mod_api", scope: "shared", limit: 3 }, {
    config: { ...CONFIG, projectId: "p1", projectKnowledgeAutoRecall: false },
    fetchJSON: async (path, init) => {
      calls.push(JSON.parse(init.body));
      return response({ items: [item("viking://resources/shared/standards/a.md")] });
    },
  });
  const payload = JSON.parse(output.content[0].text);
  assert.equal(payload.items.length, 1);
  assert.equal(calls[0].module_id, "mod_api");
  assert.deepEqual(calls[0].scopes, ["shared"]);
  assert.equal(calls[0].limit, 3);
});

test("manual search without any project asks for an explicit id instead of searching all", async () => {
  let called = false;
  const output = await callSearchProjectKnowledge({ query: "q" }, {
    config: { ...CONFIG, projectId: "" },
    fetchJSON: async () => { called = true; return response({ items: [] }); },
  });
  assert.equal(output.isError, true);
  assert.equal(JSON.parse(output.content[0].text).error, "project_id_required");
  assert.equal(called, false);
});

test("block builder never throws and reports degradation", async () => {
  const block = await buildProjectKnowledgeBlock({
    ctx: CTX, config: CONFIG, query: "q",
    fetchJSON: async () => { throw new Error("boom"); },
  });
  assert.equal(block.block, "");
  assert.equal(block.degraded, "network");
});
