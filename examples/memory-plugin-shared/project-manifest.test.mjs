import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  canonicalManifestDocument,
  collectProjectManifest,
  computeManifestHash,
  isIgnoredManifestPath,
  languageForPath,
  normalizeManifestPath,
  stableWorkspaceId,
} from "../agent-hook-plugin/lib/project-manifest.mjs";

const HEAD = "0123456789abcdef0123456789abcdef01234567";

test("canonical hash exactly matches the approved seven-entry Python schema", () => {
  const files = [
    { path: "b.py", type: "file", size: 2, blob_sha: null, content_sha256: null, status: "modified", language: "python" },
    { path: "a.md", type: "file", size: 1, blob_sha: null, content_sha256: null, status: null, language: "markdown" },
  ];
  const expected = JSON.stringify({
    files: [
      ["a.md", "file", 1, null, null, null, "markdown"],
      ["b.py", "file", 2, null, null, "modified", "python"],
    ],
    version: 1,
  });
  assert.equal(canonicalManifestDocument(files), expected);
  const digest = createHash("sha256").update(expected, "utf8").digest("hex");
  assert.equal(computeManifestHash(files), digest);
  assert.equal(computeManifestHash([...files].reverse()), digest);
});

test("mandatory secret, dependency and build ignore rules match the server", () => {
  for (const path of [
    ".git/config", "node_modules/pkg/index.js", "src/__pycache__/x.pyc", "dist/app.js",
    ".env", ".env.local", "certs/server.pem", "keys/id_ed25519", "project/.claude/settings.local.json",
    ".openviking/credentials.json", "src/config.local.json",
  ]) {
    assert.equal(isIgnoredManifestPath(path), true, path);
  }
  for (const path of ["src/api/routes.py", "docs/environment.md", "src/main.ts", "README.md"]) {
    assert.equal(isIgnoredManifestPath(path), false, path);
  }
  assert.throws(() => normalizeManifestPath("../secret.txt"), /unsafe/);
  assert.throws(() => normalizeManifestPath("/etc/passwd"), /unsafe/);
  assert.equal(normalizeManifestPath("src\\api\\routes.py"), "src/api/routes.py");
  assert.equal(languageForPath("src/api/routes.py"), "python");
  assert.equal(languageForPath("src/component.tsx"), "typescript");
});

test("workspace id is stable for the same root/cwd and differs by identity", () => {
  const first = stableWorkspaceId("/repo", "/repo/src/api", "alice");
  assert.equal(first, stableWorkspaceId("/repo", "/repo/src/api", "alice"));
  assert.notEqual(first, stableWorkspaceId("/repo", "/repo/src/api", "bob"));
  assert.notEqual(first, stableWorkspaceId("/repo", "/repo/docs", "alice"));
  assert.match(first, /^[0-9a-f]{64}$/);
});

async function workspace(t) {
  const root = await mkdtemp(join(tmpdir(), "ov-project-manifest-"));
  await mkdir(join(root, "src"), { recursive: true });
  await writeFile(join(root, "README.md"), "# hello\n");
  await writeFile(join(root, "src", "api.py"), "print('secret source remains local')\n");
  await writeFile(join(root, "src", "new.txt"), "untracked\n");
  await writeFile(join(root, ".env"), "TOKEN=must-not-be-reported\n");
  t.after(() => rm(root, { recursive: true, force: true }));
  return root;
}

function fakeGit(tracked, status) {
  return async (args) => {
    if (args[0] === "rev-parse" && args[1] === "--abbrev-ref") return "feature/project\n";
    if (args[0] === "rev-parse") return `${HEAD}\n`;
    if (args[0] === "ls-files") return tracked.join("\0") + "\0";
    if (args[0] === "status") return status;
    return "";
  };
}

test("collection hashes tracked files, excludes untracked by default and never includes contents", async (t) => {
  const root = await workspace(t);
  const git = fakeGit(
    ["README.md", "src/api.py", ".env"],
    ` M src/api.py\0?? src/new.txt\0?? .env\0`,
  );
  const result = await collectProjectManifest({ cwd: root, gitRoot: root, git, identity: "alice" });
  assert.equal(result.available, true);
  assert.deepEqual(result.files.map((file) => file.path), ["README.md", "src/api.py"]);
  assert.equal(result.files.find((file) => file.path === "src/api.py").status, "modified");
  assert.match(result.files.find((file) => file.path === "src/api.py").content_sha256, /^[0-9a-f]{64}$/);
  assert.equal(result.snapshot.head_sha, HEAD);
  assert.equal(result.snapshot.branch, "feature/project");
  assert.equal(result.snapshot.dirty, true);
  assert.equal(result.snapshot.manifest_hash, computeManifestHash(result.files));
  const serialized = JSON.stringify(result.snapshot);
  assert.ok(!serialized.includes("secret source remains local"));
  assert.ok(!serialized.includes("TOKEN=must-not-be-reported"));
  assert.ok(!serialized.includes("src/new.txt"));

  const withUntracked = await collectProjectManifest({
    cwd: root, gitRoot: root, git, identity: "alice", includeUntracked: true,
  });
  assert.deepEqual(withUntracked.files.map((file) => file.path), ["README.md", "src/api.py", "src/new.txt"]);
});

test("deleted tracked paths remain metadata rows and missing unchanged files are skipped", async (t) => {
  const root = await workspace(t);
  const git = fakeGit(["deleted.py", "missing.py"], ` D deleted.py\0`);
  const result = await collectProjectManifest({ cwd: root, gitRoot: root, git });
  assert.deepEqual(result.files, [{
    path: "deleted.py", type: "file", size: 0, blob_sha: null, content_sha256: null,
    status: "deleted", language: "python",
  }]);
});

test("oversized collections fail loudly instead of silently truncating", async (t) => {
  const root = await workspace(t);
  const paths = Array.from({ length: 3 }, (_, index) => `src/f${index}.txt`);
  for (const path of paths) await writeFile(join(root, path), "x");
  const git = fakeGit(paths, "");
  await assert.rejects(
    collectProjectManifest({ cwd: root, gitRoot: root, git, maxFiles: 2, contentHashes: false }),
    { code: "MANIFEST_TOO_LARGE" },
  );
});
