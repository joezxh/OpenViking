/** Process-only Git adapter. Only hook subprocess entries import this module. */

import { execFile } from "node:child_process";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const MAX_GIT_OUTPUT = 32 * 1024 * 1024;

export async function runProjectGit(gitRoot, args, { timeoutMs = 5000 } = {}) {
  try {
    const { stdout } = await execFileAsync("git", args, {
      cwd: gitRoot,
      encoding: "utf8",
      timeout: timeoutMs,
      maxBuffer: MAX_GIT_OUTPUT,
      windowsHide: true,
      env: {
        ...process.env,
        GIT_TERMINAL_PROMPT: "0",
        LC_ALL: "C",
      },
    });
    return String(stdout || "");
  } catch (error) {
    if (error?.code === "ENOENT") throw new Error("git executable unavailable");
    throw new Error(`git ${args[0]} failed`);
  }
}
