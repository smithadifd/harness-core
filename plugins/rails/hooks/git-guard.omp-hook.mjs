// CA5 (ROLL, 2026-09-04) — git-guard, ported to OMP's plugin-hook mechanism.
//
// This is a THIN ADAPTER, never a reimplementation: the push-safety decision
// function itself stays exactly where it lives today — executable_git-guard.sh,
// governed by the SAME git-guard.conf as the Claude Code PreToolUse hook. This
// file only translates between the two harnesses' call shapes:
//
//   Claude Code PreToolUse hook:  external process, hook JSON on stdin
//                                 ({tool_name, tool_input:{command}, cwd}),
//                                 permissionDecision JSON (or nothing) on
//                                 stdout.
//   OMP plugin hook (this file):  a JS/TS module, dynamically imported
//                                 in-process, that default-exports a factory
//                                 `(pi: HookAPI) => void` which registers
//                                 `pi.on("tool_call", async (event, ctx) => ...)`;
//                                 the handler's return value
//                                 (`{block?, reason?, input?}`, or nothing to
//                                 allow) is read directly by the runtime —
//                                 no stdin/stdout, no subprocess boundary on
//                                 the OMP side.
//
// Contract verified against the upstream oh-my-pi docs (docs/hooks.md,
// fetched 2026-09-04 from https://github.com/can1357/oh-my-pi, quoted
// verbatim in the CA5 PR body) plus the installed `omp --help` (v18.1.4:
// `--hook=<value>` "Load a hook/extension file (can be used multiple
// times)"; `--hook` is an alias for `--extension` — both bind the same
// `pi.on(...)` factory shape to the runtime event bus). Key facts this file
// relies on:
//   - bash tool input shape is `{ command: string, timeout?: number }` — no
//     per-call cwd field (bash runs in a persistent, possibly PTY-backed
//     shell whose cwd is not part of the tool_call event payload).
//   - the hook's second handler argument, `ctx`, DOES carry `cwd` (the
//     session's current working directory) plus `hasUI` and, when a UI is
//     attached, `ui.confirm(title, message) -> Promise<boolean>`. With no UI
//     attached (headless/print-mode), `ctx.ui` is a no-op stub whose
//     `confirm` always resolves `false` — this is the OMP-documented
//     equivalent of Claude Code's own "ask auto-blocks in headless
//     contexts" posture, so the mapping below (see D2 in the PR body) reuses
//     that same posture rather than inventing a new one.
//   - `tool_call` return contract is BINARY (`block` true/false), with no
//     native three-way "ask" state — OMP's own docs example
//     ("Block unsafe bash commands") handles this by calling
//     `ctx.ui.confirm()` when a UI is present and blocking outright when it
//     isn't. This file does exactly that for git-guard's "ask" verdicts.
//
// The exported `runGitGuard()` function is the seam the test harness calls
// directly (no live OMP process needed) — it preserves git-guard.sh's full
// three-way allow/ask/deny verdict and reason text, unmodified, so the 36
// current-hook fixtures from .tests/git-guard.test.sh (of its 52 total; see
// the PR body's D3 for the other 16's scope exclusion) can be checked for an
// EXACT (not collapsed) match before the OMP-specific ask/deny -> block
// collapse (which only happens in the default-exported hook factory below)
// is checked separately. It is also the seam that must fail closed on its
// own internal errors — see the FAIL-CLOSED CONTRACT on its own docstring
// below (D6-D10), added after Codex's second-pass review found it defaulted
// to "allow" on subprocess failure.

import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const __dirname = path.dirname(fileURLToPath(import.meta.url));

// The existing, unmodified Claude Code hook. Never forked, never
// reimplemented — this file only ever calls it. ONE file, TWO names:
// chezmoi's SOURCE tree stores it as `executable_git-guard.sh` (the
// `executable_` prefix is chezmoi's mode attribute, stripped on apply) and
// the applied hooks folder, where OMP actually loads this hook —
// renders it as `git-guard.sh`. Resolve the applied name first and the
// source name second. A hook that knew only the source name exec'd a path
// that does not exist after `chezmoi apply`: bash exited 127, and
// runGitGuard's fail-closed contract (below) turned EVERY tool call into an
// "ask" — found live at the first OMP ROLL (2026-09-04, Queue CB), where
// every command had to be confirmed by hand. The 52-case suite had only
// ever run inside the source tree, where the source name is real.
export function resolveGitGuardSh(dir) {
  for (const name of ["git-guard.sh", "executable_git-guard.sh"]) {
    const candidate = path.join(dir, name);
    if (existsSync(candidate)) return candidate;
  }
  // Neither present: return the applied name so the spawn fails with the
  // same exit 127 the fail-closed contract already maps to "ask" — never a
  // silent "allow", and never a guess at a third location.
  return path.join(dir, "git-guard.sh");
}
export const GIT_GUARD_SH = resolveGitGuardSh(__dirname);

// D8: a hung git-guard.sh subprocess must fail closed on timeout rather
// than block indefinitely. A few seconds is generous for a hook that only
// ever runs `git remote get-url`/`jq` a handful of times.
export const GIT_GUARD_TIMEOUT_MS = 5000;

/**
 * runGitGuard: translate one OMP `tool_call` bash command into the exact
 * hook JSON executable_git-guard.sh already reads on stdin, run it, and
 * return its full three-way verdict (allow|ask|deny) plus reason text —
 * byte-parity with what the Claude Code hook itself would decide for the
 * same command/cwd/env.
 *
 * @param {string} command - the bash tool's `command` input.
 * @param {string} cwd - the session cwd (from OMP's `ctx.cwd`).
 * @param {NodeJS.ProcessEnv} env - environment to run the hook under (the
 *   test harness passes a hermetic env the same way the shell test suite's
 *   `env -i` does; production use passes `process.env`).
 * @param {{timeoutMs?: number, hookPath?: string}} [opts] - `timeoutMs`
 *   overrides the default subprocess timeout (tests use a short one to
 *   exercise the timeout path without slowing the suite down); `hookPath`
 *   overrides which script is exec'd (tests use this to point at a fake
 *   stand-in script that emits deliberately malformed/unrecognized output,
 *   so the D10 regression tests exercise this function's REAL validation
 *   logic rather than a re-implementation of it). Production code never
 *   passes either — both default to the real constants above.
 * @returns {{decision: "allow"|"ask"|"deny", reason: string}}
 *
 * FAIL-CLOSED CONTRACT (D6/D7/D8/D9/D10 in the PR body — added after Codex's
 * second-pass review found this function defaulted to "allow" on subprocess
 * failure, a security-critical defect for a push-safety hook): "allow" is
 * returned in EXACTLY ONE case — empty stdout, exit status 0, empty stderr —
 * which is git-guard.sh's own documented protocol for "nothing to flag"
 * ("Output: permissionDecision JSON, or nothing to allow", per its own
 * header). Every other observable outcome (nonzero/unexpected exit status,
 * a signal, a spawn error, a timeout, non-empty stderr, unparseable stdout,
 * valid JSON missing `permissionDecision`, or a `permissionDecision` value
 * outside the recognized allow/ask/deny set) returns "ask" — never "allow" —
 * so a bug or attack that breaks the subprocess can never silently disable
 * the safety rail. ("ask" rather than "deny" so the same headless-fails-
 * closed convention D2 already established for the hook's own "ask" verdict
 * governs here too: gitGuardHook() blocks it outright with no UI attached,
 * or offers ctx.ui.confirm() when one is.)
 */
export function runGitGuard(command, cwd, env = process.env, opts = {}) {
  const timeoutMs = opts.timeoutMs ?? GIT_GUARD_TIMEOUT_MS;
  const hookPath = opts.hookPath ?? GIT_GUARD_SH;
  const input = JSON.stringify({
    tool_name: "Bash",
    tool_input: { command },
    cwd: cwd ?? "",
  });

  let result;
  try {
    result = spawnSync("/bin/bash", [hookPath], {
      input,
      env,
      encoding: "utf8",
      timeout: timeoutMs,
    });
  } catch (err) {
    // spawnSync normally reports failures via result.error rather than
    // throwing, but a thrown exception (D9) must never propagate uncaught
    // out of a hook handler — fail closed.
    return {
      decision: "ask",
      reason: `git-guard.sh threw during spawn — failing closed: ${err instanceof Error ? err.message : String(err)}`,
    };
  }

  if (result.error) {
    // Covers ENOENT (missing /bin/bash), EACCES, and — per Node's own
    // documented spawnSync behavior — a timeout abort, which surfaces as
    // both `result.error.code === "ETIMEDOUT"` and `result.signal` set
    // (D8: this branch catches it first).
    return {
      decision: "ask",
      reason: `git-guard.sh failed to run (${result.error.code || result.error.message}) — failing closed.`,
    };
  }

  if (result.signal) {
    // Killed by a signal (SIGTERM from our own timeout, or anything else)
    // rather than exiting normally.
    return {
      decision: "ask",
      reason: `git-guard.sh was terminated by signal ${result.signal} — failing closed.`,
    };
  }

  if (result.status !== 0) {
    // D6: git-guard.sh's own contract exits 0 on EVERY normal path (every
    // decide() call and the script's final fallthrough) — a nonzero exit
    // (e.g. a BASH_ENV-injected early `exit 42`, reproduced in the
    // regression tests below) is by definition abnormal termination, never
    // a legitimate verdict.
    return {
      decision: "ask",
      reason: `git-guard.sh exited with unexpected status ${result.status} — failing closed.`,
    };
  }

  const stderr = (result.stderr || "").trim();
  if (stderr) {
    // D7: no code path in git-guard.sh writes to stderr on success (verified
    // empirically across every fixture this port's test suite exercises).
    // Non-empty stderr with exit status 0 means something inside the script
    // failed WITHOUT changing the exit code — e.g. a broken PATH missing
    // `jq`/`git`/`cat` fails silently since the script has no `set -e` and
    // command-substitution failures fall through to `[ -z "$cmd" ] && exit
    // 0`, which looks identical to a legitimate empty-command allow from
    // the outside unless stderr is also checked. Never read that as allow.
    return {
      decision: "ask",
      reason: `git-guard.sh wrote to stderr, indicating an internal failure — failing closed: ${stderr}`,
    };
  }

  const out = (result.stdout || "").trim();
  if (!out) {
    // The one legitimate "allow": exit 0, no stderr, no stdout.
    return { decision: "allow", reason: "" };
  }

  let parsed;
  try {
    parsed = JSON.parse(out);
  } catch {
    // Malformed/unexpected hook output must never be read as a silent
    // allow — fail closed the same way the rest of this function does.
    return {
      decision: "ask",
      reason: `git-guard.sh produced unparseable output — failing closed: ${out}`,
    };
  }

  const rawDecision = parsed?.hookSpecificOutput?.permissionDecision;
  const reason = parsed?.hookSpecificOutput?.permissionDecisionReason || "";
  if (rawDecision !== "allow" && rawDecision !== "ask" && rawDecision !== "deny") {
    // D10: valid JSON missing `permissionDecision`, or carrying any value
    // outside the recognized three-way contract, must never pass through
    // as an implicit allow.
    return {
      decision: "ask",
      reason:
        reason ||
        `git-guard.sh returned an unrecognized decision (${JSON.stringify(rawDecision)}) — failing closed.`,
    };
  }
  return { decision: rawDecision, reason };
}

/**
 * gitGuardHook: the OMP hook factory itself (what `--hook=<this file>`
 * actually loads). Maps git-guard.sh's three-way verdict onto OMP's binary
 * tool_call contract:
 *   allow -> no return value (OMP treats undefined as "not blocked")
 *   deny  -> { block: true, reason }
 *   ask   -> ctx.ui.confirm() when a UI is attached (mirrors Claude Code's
 *            interactive prompt); block when it is not (mirrors Claude
 *            Code's own documented headless auto-block for "ask")
 *
 * @param {import("@oh-my-pi/pi-coding-agent/extensibility/hooks").HookAPI} pi
 */
export default function gitGuardHook(pi) {
  pi.on("tool_call", async (event, ctx) => {
    if (event?.toolName !== "bash") return;
    const command = String(event?.input?.command ?? "");
    if (!command) return;
    const cwd = ctx?.cwd ?? process.cwd();
    const { decision, reason } = runGitGuard(command, cwd, process.env);

    if (decision === "deny") {
      return { block: true, reason };
    }
    if (decision === "ask") {
      if (ctx?.hasUI && ctx?.ui?.confirm) {
        const ok = await ctx.ui.confirm(
          "git-guard",
          reason || "Confirm this git operation?",
        );
        if (!ok) return { block: true, reason };
        return;
      }
      return { block: true, reason };
    }
    // decision === "allow": fall through, no return value.
  });
}
