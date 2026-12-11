// OpenViking agent-hook-plugin CLI 查找器单元测试
// 运行：node --test examples/agent-hook-plugin/lib/cli-launch.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { resolveCliLaunch, runCliSync, isCliAvailable } from "./cli-launch.mjs";

// ---- 回归测试（向后兼容基线） ----

test("resolveCliLaunch: aliases 为空时行为不变（向后兼容基线）", () => {
  const fakePaths = new Set(["C:\\fake-bin\\codex.exe"]);
  const result = resolveCliLaunch("codex", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: (f) => fakePaths.has(f),
  });
  assert.equal(result.kind, "exe");
  assert.equal(result.command, "C:\\fake-bin\\codex.exe");
  assert.equal(result.file, "C:\\fake-bin\\codex.exe");
  assert.deepEqual(result.argsPrefix, []);
});

test("resolveCliLaunch: aliases 显式空数组也保持行为不变", () => {
  const fakePaths = new Set(["C:\\fake-bin\\codex.exe"]);
  const result = resolveCliLaunch("codex", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: (f) => fakePaths.has(f),
    aliases: [],
  });
  assert.equal(result.kind, "exe");
});

test("resolveCliLaunch: 没有 aliases 参数（旧调用方式）不报错", () => {
  // 不传 aliases 的老式调用点应该不受影响
  const fakePaths = new Set(["C:\\fake-bin\\trae.exe"]);
  const result = resolveCliLaunch("trae", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: (f) => fakePaths.has(f),
    // 注意：故意不传 aliases
  });
  assert.equal(result.kind, "exe");
});

// ---- aliases 功能测试 ----

test("resolveCliLaunch: name 找不到时回退到 aliases 第一个", () => {
  // qodercli 不存在，qoderclicn.exe 存在
  const fakePaths = new Set([
    "C:\\fake-bin\\qoderclicn.exe",
    // 故意不提供 qodercli.exe
  ]);
  const result = resolveCliLaunch("qodercli", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: (f) => fakePaths.has(f),
    aliases: ["qoderclicn"],
  });
  assert.equal(result.kind, "exe", `期望 kind='exe'，实际 '${result.kind}'`);
  assert.equal(result.command, "C:\\fake-bin\\qoderclicn.exe");
});

test("resolveCliLaunch: aliases 依次尝试，返回第一个可用的", () => {
  // codebuddy 不存在，buddycn 不存在，buddy-cn.exe 存在
  const fakePaths = new Set([
    "C:\\fake-bin\\buddy-cn.exe",
  ]);
  const result = resolveCliLaunch("codebuddy", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: (f) => fakePaths.has(f),
    aliases: ["buddycn", "buddy-cn"],
  });
  assert.equal(result.kind, "exe");
  assert.equal(result.command, "C:\\fake-bin\\buddy-cn.exe");
});

test("resolveCliLaunch: aliases 中 cmd shim 也能被找到（不只是 .exe）", () => {
  // 有些 CLI 以 .cmd shim 形式存在
  const fakePaths = new Set([
    "C:\\fake-bin\\buddycn.cmd",
  ]);
  const result = resolveCliLaunch("codebuddy", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: (f) => fakePaths.has(f),
    aliases: ["buddycn"],
  });
  assert.equal(result.kind, "cmd", `期望 kind='cmd'（npm shim），实际 '${result.kind}'`);
  assert.equal(result.file, "C:\\fake-bin\\buddycn.cmd");
});

test("resolveCliLaunch: name 先被找到 → aliases 被跳过", () => {
  // qodercli.exe 存在，qoderclicn.exe 也存在 → 应该优先 name
  const fakePaths = new Set([
    "C:\\fake-bin\\qodercli.exe",
    "C:\\fake-bin\\qoderclicn.exe",
  ]);
  const result = resolveCliLaunch("qodercli", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: (f) => fakePaths.has(f),
    aliases: ["qoderclicn"],
  });
  assert.equal(result.kind, "exe");
  assert.equal(result.command, "C:\\fake-bin\\qodercli.exe", "name 优先于 aliases");
});

test("resolveCliLaunch: name 和所有 aliases 都找不到 → 保持 missing 语义", () => {
  const result = resolveCliLaunch("nonexistent", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: () => false,
    aliases: ["nope1", "nope2"],
  });
  assert.equal(result.kind, "missing");
  assert.equal(result.command, "nonexistent", "missing 时 command 保持 name 不变");
});

test("isCliAvailable: 通过 aliases 也能找到 CLI", () => {
  const fakePaths = new Set(["C:\\fake-bin\\qoderclicn.exe"]);
  const available = isCliAvailable("qodercli", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: (f) => fakePaths.has(f),
    aliases: ["qoderclicn"],
  });
  assert.equal(available, true);
});

test("isCliAvailable: name 和 aliases 都找不到 → false", () => {
  const available = isCliAvailable("nonexistent", {
    platform: "win32", pathValue: "C:\\fake-bin",
    pathExists: () => false,
    aliases: ["nope1", "nope2"],
  });
  assert.equal(available, false);
});

test("POSIX 平台: aliases 逻辑不影响 posix 分支（直接返回 name）", () => {
  const result = resolveCliLaunch("codex", {
    platform: "linux",  // POSIX 分支不处理 aliases
    aliases: ["codex-bin"],
  });
  assert.equal(result.kind, "posix");
  assert.equal(result.command, "codex");
});
