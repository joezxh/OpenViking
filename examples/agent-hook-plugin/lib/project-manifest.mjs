/**
 * Metadata-only local workspace manifests.
 *
 * Git is invoked as an argument list (never a shell) to discover tracked and
 * changed paths. File bytes are read only to compute SHA-256; source contents
 * never enter the returned snapshot or upload body. The canonical hash matches
 * openviking.server.projects.manifest_service.compute_manifest_hash exactly.
 */

import { createHash } from "node:crypto";
import { createReadStream } from "node:fs";
import { lstat } from "node:fs/promises";
import { relative, resolve } from "node:path";

import { findRepositoryRoot } from "./project-context.mjs";

export const MANIFEST_VERSION = 1;
export const MAX_MANIFEST_FILES = 5000;
export const MAX_MANIFEST_FILE_BYTES = 64 * 1024 * 1024;

const DIRECTORY_IGNORE_NAMES = new Set([
  ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "bower_components",
  "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
  ".coverage", ".next", ".nuxt", ".turbo", "dist", "build", "out", "target",
  "coverage", "htmlcov",
]);
const FILE_IGNORE_NAMES = new Set([
  ".netrc", ".npmrc", ".pypirc", ".pgpass", ".htpasswd", ".dockercfg",
  "credentials", "credentials.json", "config.local.json",
  "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
]);
const SECRET_SUFFIXES = new Set([
  ".pem", ".key", ".p12", ".pfx", ".crt", ".cer", ".der", ".jks",
  ".keystore", ".ppk", ".ovpn",
]);
const CLIENT_CONFIG_PARTS = new Set([".openviking", ".claude", ".codex", ".qoder"]);
const CLIENT_CONFIG_NAMES = new Set([
  "config.json", "config.local.json", "credentials.json", "auth.json", "settings.local.json",
]);

const LANGUAGE_BY_EXTENSION = {
  ".py": "python", ".pyi": "python", ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript",
  ".jsx": "javascript", ".ts": "typescript", ".mts": "typescript", ".cts": "typescript", ".tsx": "typescript",
  ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".kts": "kotlin", ".scala": "scala",
  ".c": "c", ".h": "c", ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".cs": "csharp",
  ".rb": "ruby", ".php": "php", ".swift": "swift", ".dart": "dart", ".lua": "lua", ".sh": "shell",
  ".bash": "shell", ".zsh": "shell", ".ps1": "powershell", ".sql": "sql", ".html": "html",
  ".css": "css", ".scss": "scss", ".vue": "vue", ".svelte": "svelte", ".json": "json",
  ".jsonl": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".xml": "xml",
  ".md": "markdown", ".mdx": "markdown", ".rst": "rst", ".txt": "text", ".dockerfile": "dockerfile",
};

function normalizeSlashes(value) {
  return String(value || "").replace(/\\/g, "/");
}

export function normalizeManifestPath(value) {
  let path = normalizeSlashes(value).trim();
  if (!path || path.startsWith("/") || /^[A-Za-z]:/.test(path) || path.includes("\0")) {
    throw new Error(`unsafe manifest path: ${String(value).slice(0, 80)}`);
  }
  while (path.startsWith("./")) path = path.slice(2);
  const parts = path.split("/");
  if (parts.some((part) => !part || part === "." || part === "..")) {
    throw new Error(`unsafe manifest path: ${String(value).slice(0, 80)}`);
  }
  return parts.join("/");
}

export function isIgnoredManifestPath(value, extraPatterns = []) {
  const path = normalizeManifestPath(value);
  const parts = path.split("/");
  const lowered = parts.map((part) => part.toLowerCase());
  if (lowered.slice(0, -1).some((part) => DIRECTORY_IGNORE_NAMES.has(part))) return true;
  const base = lowered.at(-1);
  if (DIRECTORY_IGNORE_NAMES.has(base) || FILE_IGNORE_NAMES.has(base)) return true;
  if (base.startsWith(".env")) return true;
  const dot = base.lastIndexOf(".");
  const extension = dot >= 0 ? base.slice(dot) : "";
  if (SECRET_SUFFIXES.has(extension)) return true;
  if (/^id_(?:rsa|ed25519|ecdsa|dsa)/.test(base)) return true;
  if (lowered.slice(0, -1).some((part) => CLIENT_CONFIG_PARTS.has(part)) && CLIENT_CONFIG_NAMES.has(base)) return true;
  if (parts.length >= 2 && lowered.at(-2) === ".openviking" && /^(?:credential|auth)/.test(base)) return true;
  return extraPatterns.some((pattern) => simplePatternMatch(path, pattern));
}

function simplePatternMatch(path, rawPattern) {
  let pattern = normalizeSlashes(rawPattern || "").trim();
  if (!pattern || pattern.startsWith("!")) return false;
  const directoryOnly = pattern.endsWith("/");
  pattern = pattern.replace(/^\/+|\/+$/g, "");
  if (!pattern) return false;
  const lowerPath = path.toLowerCase();
  const lowerPattern = pattern.toLowerCase();
  if (pattern.includes("/")) {
    return globMatch(lowerPath, lowerPattern) || lowerPath.startsWith(`${lowerPattern.replace(/\/\*+$/, "")}/`);
  }
  return path.toLowerCase().split("/").some((part) => globMatch(part, lowerPattern))
    && (!directoryOnly || path.split("/").slice(0, -1).some(Boolean));
}

function globMatch(value, pattern) {
  // Only * and ? are supported by the small local ignore grammar; no character
  // classes or extglob expansion are evaluated.
  let re = "^";
  for (const char of pattern) {
    if (char === "*") re += "[^/]*";
    else if (char === "?") re += "[^/]";
    else re += char.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&");
  }
  re += "$";
  return new RegExp(re).test(value);
}

export function languageForPath(path) {
  const base = path.split("/").at(-1).toLowerCase();
  if (base === "dockerfile" || base.startsWith("dockerfile.")) return "dockerfile";
  if (base === "makefile") return "makefile";
  return LANGUAGE_BY_EXTENSION[base.slice(base.lastIndexOf("."))] || null;
}

/** Canonical JSON is sorted by path; object keys are sorted like Python sort_keys. */
export function canonicalManifestDocument(files) {
  const normalized = files.map((file) => ({
    path: normalizeManifestPath(file.path),
    type: file.type || "file",
    size: Number.isSafeInteger(file.size) && file.size >= 0 ? file.size : 0,
    blob_sha: file.blob_sha || null,
    content_sha256: file.content_sha256 || null,
    status: file.status || null,
    language: file.language || null,
  })).sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
  const entries = normalized.map((entry) => [
    entry.path, entry.type, entry.size, entry.blob_sha,
    entry.content_sha256, entry.status, entry.language,
  ]);
  // The outer document keys are lexicographically sorted: files before version.
  return JSON.stringify({ files: entries, version: MANIFEST_VERSION });
}

export function computeManifestHash(files) {
  return createHash("sha256").update(canonicalManifestDocument(files), "utf8").digest("hex");
}

export function stableWorkspaceId(gitRoot, cwd, identity = "") {
  let workspace;
  if (gitRoot) {
    const rel = normalizeSlashes(relative(gitRoot, cwd) || ".");
    workspace = `${normalizeSlashes(resolve(gitRoot))}:${rel}`;
  } else {
    workspace = normalizeSlashes(resolve(cwd));
  }
  return createHash("sha256").update(`${identity}|${workspace}`, "utf8").digest("hex");
}

function parseStatusPorcelain(output) {
  const statuses = new Map();
  const records = output.split("\0");
  for (let index = 0; index < records.length; index += 1) {
    const record = records[index];
    if (!record || record.length < 4) continue;
    const x = record[0];
    const y = record[1];
    let path = record.slice(3);
    let originalPath = "";
    if (x === "R" || x === "C" || y === "R" || y === "C") {
      originalPath = path;
      path = records[index + 1] || path;
      index += 1;
    }
    const code = x === "?" && y === "?" ? "??" : x === "!" ? "!!" : (y !== " " && y !== "?" ? y : x);
    const status = ({
      "??": "untracked", A: "added", M: "modified", T: "modified", D: "deleted",
      R: "renamed", C: "copied", U: "unmerged",
    })[code] || "modified";
    statuses.set(normalizeSlashes(path), { status, originalPath: normalizeSlashes(originalPath) || null });
  }
  return statuses;
}

async function hashFile(filePath) {
  return new Promise((resolveHash, rejectHash) => {
    const hash = createHash("sha256");
    const stream = createReadStream(filePath);
    stream.on("error", rejectHash);
    stream.on("data", (chunk) => hash.update(chunk));
    stream.on("end", () => resolveHash(hash.digest("hex")));
  });
}

/**
 * Collect a snapshot. `files`/`git` injection is for tests; production only uses
 * `git ls-files` and `git status`, never remote Git operations.
 */
export async function collectProjectManifest(options = {}) {
  const cwd = resolve(options.cwd || process.cwd());
  const identity = options.identity || "";
  const includeUntracked = options.includeUntracked === true;
  const root = options.gitRoot || findRepositoryRoot(cwd);
  if (!root) return { available: false, reason: "not_a_git_workspace", snapshot: null, files: [] };
  if (typeof options.git !== "function") {
    return { available: false, reason: "git_adapter_unavailable", snapshot: null, files: [] };
  }
  const git = options.git;
  try {
    const [branchOutput, headOutput, trackedOutput, statusOutput] = await Promise.all([
      git(["rev-parse", "--abbrev-ref", "HEAD"]).catch(() => ""),
      git(["rev-parse", "HEAD"]).catch(() => ""),
      git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"]),
      git(["status", "--porcelain=v1", "-z", "--untracked-files=all"]),
    ]);
    const head = headOutput.trim();
    if (!/^[0-9a-f]{7,64}$/i.test(head) && !options.allowUnborn) {
      return { available: false, reason: "git_head_unavailable", snapshot: null, files: [] };
    }
    const branch = branchOutput.trim() === "HEAD" ? null : branchOutput.trim() || null;
    const statuses = parseStatusPorcelain(statusOutput);
    const relativeCwd = normalizeSlashes(relative(root, cwd) || ".");
    const prefix = relativeCwd === "." ? "" : `${relativeCwd}/`;
    const tracked = [...new Set(trackedOutput.split("\0").filter(Boolean).map(normalizeSlashes))]
      .filter((path) => !prefix || path.startsWith(prefix));
    const candidates = new Map();
    for (const repoPath of tracked) {
      const localPath = prefix ? repoPath.slice(prefix.length) : repoPath;
      const status = statuses.get(repoPath) || { status: "unchanged", originalPath: null };
      if (status.status === "untracked" && !includeUntracked) continue;
      candidates.set(localPath, status);
    }
    for (const [repoPath, status] of statuses) {
      if (prefix && !repoPath.startsWith(prefix)) continue;
      const localPath = prefix ? repoPath.slice(prefix.length) : repoPath;
      if (!localPath || localPath.startsWith("../")) continue;
      if (status.status === "untracked" && !includeUntracked) continue;
      candidates.set(localPath, status);
    }

    const files = [];
    let ignoredFileCount = 0;
    for (const [rawPath, status] of [...candidates.entries()].sort(([a], [b]) => a.localeCompare(b))) {
      let path;
      try { path = normalizeManifestPath(rawPath); } catch { ignoredFileCount += 1; continue; }
      if (isIgnoredManifestPath(path, options.ignorePatterns)) { ignoredFileCount += 1; continue; }
      if (files.length >= (options.maxFiles || MAX_MANIFEST_FILES)) {
        const error = new Error(`manifest exceeds ${options.maxFiles || MAX_MANIFEST_FILES} files`);
        error.code = "MANIFEST_TOO_LARGE";
        throw error;
      }
      const absolute = resolve(root, prefix, path);
      let stat;
      try {
        stat = await lstat(absolute);
      } catch {
        if (status.status === "deleted") {
          files.push({ path, type: "file", size: 0, blob_sha: null, content_sha256: null, status: "deleted", language: languageForPath(path) });
          continue;
        }
        ignoredFileCount += 1;
        continue;
      }
      if (stat.isSymbolicLink()) {
        files.push({
          path, type: "symlink", size: stat.size, blob_sha: null, content_sha256: null,
          status: status.status, language: null,
        });
        continue;
      }
      if (!stat.isFile()) continue;
      let contentHash = null;
      if (options.contentHashes !== false && stat.size <= (options.maxHashFileBytes || MAX_MANIFEST_FILE_BYTES)) {
        try { contentHash = await hashFile(absolute); } catch { contentHash = null; }
      }
      files.push({
        path,
        type: "file",
        size: stat.size,
        blob_sha: null,
        content_sha256: contentHash,
        status: status.status,
        language: languageForPath(path),
      });
    }

    const manifestHash = computeManifestHash(files);
    const dirty = [...statuses.values()].some((entry) => entry.status !== "untracked")
      || (includeUntracked && [...statuses.values()].some((entry) => entry.status === "untracked"));
    const workspaceId = stableWorkspaceId(root, cwd, identity);
    const snapshot = {
      workspace_id: workspaceId,
      git_root_relative: relativeCwd,
      branch,
      head_sha: head,
      dirty,
      manifest_hash: manifestHash,
      include_untracked: includeUntracked,
      files,
    };
    return { available: true, reason: "", snapshot, files, ignoredFileCount, root };
  } catch (error) {
    if (error?.code === "MANIFEST_TOO_LARGE") throw error;
    return { available: false, reason: error?.message || "manifest_collection_failed", snapshot: null, files: [] };
  }
}

/** POST metadata only. Caller decides debounce and never awaits this in prompt path. */
export async function uploadProjectManifest({ fetchJSON, projectId, snapshot }) {
  if (typeof fetchJSON !== "function") return { ok: false, status: 0, error: "fetch unavailable" };
  if (!projectId || !snapshot) return { ok: false, status: 0, error: "project and snapshot required" };
  return fetchJSON(`/api/v1/projects/${encodeURIComponent(projectId)}/manifests/local`, {
    method: "POST",
    body: JSON.stringify(snapshot),
  }, { timeoutMs: 30_000 });
}


