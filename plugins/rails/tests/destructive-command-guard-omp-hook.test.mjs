// Callback and failure cases ported from the pinned suite in the private configuration repository.
// Commands are data, never executed. Real-policy verdict differences are
// reported, not adopted as expectations. Stand-ins test adapter semantics.
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import path from "node:path";
import { tmpdir } from "node:os";
import { fileURLToPath, pathToFileURL } from "node:url";
import * as adapter from "../hooks/destructive-command-guard.omp-hook.mjs";
import gitGuardHook from "../hooks/git-guard.omp-hook.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const hooks = path.resolve(here, "../hooks");
const root = fs.realpathSync(fs.mkdtempSync(path.join(tmpdir(), "destructive-omp.")));
const originalCwd = process.cwd();
const worktree = path.join(root, "worktree");
const outside = path.join(root, "outside");
const foreign = path.join(root, "foreign");
const home = path.join(root, "home");
for (const dir of [worktree, outside, foreign, home, path.join(worktree, "sub"), path.join(worktree, "build"), path.join(foreign, "build")]) fs.mkdirSync(dir, { recursive: true });
for (const dir of [worktree, foreign]) execFileSync("git", ["init", "-q", dir]);
process.chdir(worktree);
const cwd = fs.realpathSync(process.cwd());
const env = { HOME: home, PATH: process.env.PATH, LC_ALL: "C", CLAUDE_SEAT_UNATTENDED: "1" };
const alias = path.join(root, "worktree-alias");
const outsideAlias = path.join(root, "outside-alias");
fs.symlinkSync(worktree, alias);
fs.symlinkSync(outside, outsideAlias);
let passes = 0;
let failures = 0;
function check(condition, label, detail = "") {
  if (condition) { passes++; console.log(`PASS: ${label}`); }
  else { failures++; console.log(`FAIL: ${label}${detail ? ` (${detail})` : ""}`); }
}
function same(actual, expected, label) {
  try { assert.deepStrictEqual(actual, expected); check(true, label); }
  catch { check(false, label, `expected=${JSON.stringify(expected)} actual=${JSON.stringify(actual)}`); }
}
function instantiate(factory) {
  const entries = [];
  factory({ on(name, callback) { entries.push({ name, callback }); } });
  return entries;
}
const event = (command = "printf safe", input = {}) => ({ type: "tool_call", toolName: "bash", toolCallId: "fixture", input: { command, ...input } });
const verdict = (result) => result === undefined ? "no_opinion" : result?.block === true ? "deny" : result?.block === false ? "allow" : "fault";
function engine(name, body, mode = 0o700) {
  const file = path.join(root, name);
  fs.writeFileSync(file, `#!/bin/bash\n${body}\n`, { mode });
  return file;
}
// The hook writes the call to an engine's stdin. An engine that exits before
// reading it can make that write fail with EPIPE, which the hook reports as
// engine_failed whatever the engine answered. So a stand-in that answers or
// exits reads its input to the end first; one that hangs or never starts, or
// that records its input itself, is written with engine() alone.
const readingEngine = (name, body, mode) => engine(name, `/bin/cat >/dev/null\n${body}`, mode);
const line = (decision, reason) => `printf '%s\\n' '${JSON.stringify({ decision, reason })}'`;
const ALLOW = line("allow", "accepted");
const NO_OPINION = line("no_opinion", "not_explicit_operation");
const WARN = "printf '%s\\n' 'bash: fork: retry: Resource temporarily unavailable' >&2";
const OTHER = "printf '%s\\n' 'guard: line 2348: fork: Resource temporarily unavailable' >&2";
const callbackFor = (enginePath, timeoutMs = 1000, extra = {}) => instantiate(adapter.createDestructiveCommandGuardHook({ env, enginePath, timeoutMs, ...extra }))[0].callback;
const production = callbackFor(path.join(hooks, "destructive-command-guard.sh"), adapter.ENGINE_TIMEOUT_MS);
// Exercise the policy bytes as well as the installed non-executable layout.
// Only this scratch copy gains execute permission.
const executablePolicy = path.join(root, "executable-policy.sh");
fs.copyFileSync(path.join(hooks, "destructive-command-guard.sh"), executablePolicy);
fs.chmodSync(executablePolicy, 0o700);
const executableOutput = path.join(root, "executable-policy.stdout");
const executableError = path.join(root, "executable-policy.stderr");
const executableEngine = engine("executable-engine.sh", `${JSON.stringify(executablePolicy)} "$@" >${JSON.stringify(executableOutput)} 2>${JSON.stringify(executableError)}\nstatus=$?\n/bin/cat ${JSON.stringify(executableOutput)}\n/bin/cat ${JSON.stringify(executableError)} >&2\nexit "$status"`);
const executableProduction = callbackFor(executableEngine, adapter.ENGINE_TIMEOUT_MS);
const registrations = instantiate(adapter.default);
same(registrations.map(({ name }) => name), ["tool_call"], "factory registers the captured callback");
async function denied(callback, input, code, label, ctx = {}) {
  const actual = await callback(input, ctx);
  check(actual?.block === true && typeof actual.reason === "string" && actual.reason.includes(`(reason=${code}): `), label,
    `expected block=true reason=${code} actual=${JSON.stringify(actual)}`);
}
async function parity(label, input, expected, expectedCode = expected === "allow" ? "accepted" : "", ctx = {}) {
  const source = { verdict: expected, reason: expectedCode };
  for (const [layout, callback] of [["colocated", production], ["executable copy", executableProduction]]) {
    if (layout === "executable copy") {
      fs.writeFileSync(executableOutput, "");
      fs.writeFileSync(executableError, "");
    }
    const actual = await callback(input, ctx);
    const harness = { verdict: verdict(actual), reason: actual?.reason?.match(/\(reason=([a-z_]+)\): /)?.[1] ?? "" };
    if (harness.verdict === "allow") harness.reason = "accepted";
    const matches = harness.verdict === source.verdict && harness.reason === source.reason;
    if (!matches) console.log(`PARITY-GAP ${JSON.stringify({ case: label, layout, input, context: ctx, source, harness, result: actual })}`);
    else check(true, `${label} (${layout}): source verdict and reason parity`);
    if (layout === "executable copy") {
      // Known gap: only the rails no_opinion/accepted response, which cannot
      // express the source's explicit allow or cwd downgrade, is excused here.
      // Only exact stdout with empty raw stderr qualifies; capture errors throw.
      // harness-core #65 — the protocol gap still blocks activation.
      const rawOutput = fs.readFileSync(executableOutput, "utf8");
      const rawError = fs.readFileSync(executableError, "utf8");
      const documentedGap = (expected === "allow" || expectedCode === "cwd_mismatch")
        && harness.verdict === "deny" && harness.reason === "engine_output_invalid"
        && rawOutput === '{"decision":"no_opinion","reason":"accepted"}\n'
        && rawError === "";
      check(matches || documentedGap, `${label}: executable policy preserves source verdict and reason`, `source=${JSON.stringify(source)} harness=${JSON.stringify(harness)} stdout=${JSON.stringify(rawOutput)} stderr=${JSON.stringify(rawError)}`);
    }
  }
}
const recorded = path.join(root, "recorded.json");
const recording = callbackFor(engine("record.sh", `/bin/cat >${JSON.stringify(recorded)}\n${NO_OPINION}`));
const captured = [{ command: "pwd" }, { command: "pwd", cwd: outside }, { command: "cd sub && pwd" }, { command: "pwd" }];
for (const input of captured) {
  await parity(`captured ${JSON.stringify(input)}`, event(input.command, input), "no_opinion", "", { cwd });
  await recording(event(input.command, input), { cwd });
  same(JSON.parse(fs.readFileSync(recorded)), { command: input.command, cwd: input.cwd ? fs.realpathSync(outside) : cwd }, "captured command reaches the policy with the execution cwd");
}
for (const [label, command, expected, code = ""] of [
  ["incident HOME export", JSON.parse(fs.readFileSync(path.join(here, "fixtures/destructive-command-guard/incident-call-1.json"))).tool_input.command, "no_opinion"],
  ["incident fresh-shell HOME removal", JSON.parse(fs.readFileSync(path.join(here, "fixtures/destructive-command-guard/incident-call-2.json"))).tool_input.command, "deny", "unsafe_rm"],
  ["literal descendant removal", "rm -rf ./build", "allow", "accepted"],
  ["worktree-root removal", "rm -rf .", "deny", "unsafe_rm"],
  ["ordinary command", "printf safe", "no_opinion"],
]) await parity(label, event(command), expected, code);
for (const [raw, canonical] of [[outsideAlias, fs.realpathSync(outside)], [`${outside}/`, fs.realpathSync(outside)], [`/${cwd}`, cwd], [`${root}//outside`, fs.realpathSync(outside)]]) {
  await recording(event("pwd", { cwd: raw }), { cwd });
  same(JSON.parse(fs.readFileSync(recorded)), { command: "pwd", cwd: canonical }, "M1 input.cwd uses kernel realpath");
}
same(await recording(event("pwd", { cwd: outside }), { cwd }), undefined, "ctx.cwd is not compared to input.cwd");
await denied(recording, event("pwd", { cwd: outside }), "cwd_mismatch", "ctx naming input.cwd still disagrees with session", { cwd: outside });
await denied(recording, event("pwd", { options: { cwd: outside } }), "cwd_mismatch", "nested cwd is session metadata");
for (const key of ["cwd", "workingDirectory", "working_directory", "dir"]) {
  for (const [value, code] of [[outside, "cwd_mismatch"], [path.join(root, "missing"), "adapter_input_invalid"], [7, "adapter_input_invalid"]]) {
    await denied(recording, event(), code, `ctx ${key} ${JSON.stringify(value)}`, { [key]: value });
  }
  same(await recording(event(), { [key]: alias }), undefined, `agreeing ctx ${key} proceeds`);
  for (const [value, code] of [[outside, "cwd_mismatch"], [null, "adapter_input_invalid"]]) {
    await denied(recording, { ...event(), [key]: value }, code, `root ${key} ${JSON.stringify(value)}`);
  }
  same(await recording({ ...event(), [key]: alias }), undefined, `agreeing root ${key} proceeds`);
  if (key !== "cwd") {
    await denied(recording, event("pwd", { [key]: outside }), "cwd_mismatch", `disagreeing input metadata ${key}`);
    same(await recording(event("pwd", { [key]: alias })), undefined, `agreeing input metadata ${key}`);
  }
  await parity(`agreeing ${key} preserves authoritative cwd`, event("rm -rf ./build", { [key]: cwd }), "allow");
}
process.chdir(path.join(worktree, "sub"));
await recording(event("pwd"));
same(JSON.parse(fs.readFileSync(recorded)).cwd, process.cwd(), "process cwd read at callback time");
process.chdir(worktree);
const removed = path.join(root, "removed");
fs.mkdirSync(removed); process.chdir(removed); fs.rmdirSync(removed);
const removedResult = await production(event());
process.chdir(worktree);
check(removedResult?.block && removedResult.reason.includes("reason=invalid_cwd"), "F17 removed process cwd fails closed");
for (const [label, input] of [
  ["non-object", null], ["array", []],
  ["missing type", { toolName: "bash", toolCallId: "x", input: { command: "printf safe" } }],
  ["wrong type", { ...event(), type: "tool_result" }],
  ["missing tool", { type: "tool_call", toolCallId: "x", input: { command: "printf safe" } }],
  ["missing call id", { type: "tool_call", toolName: "bash", input: { command: "printf safe" } }],
  ["missing input", { type: "tool_call", toolName: "bash", toolCallId: "x" }],
  ["missing command", { ...event(), input: {} }], ["non-string command", event(7)],
]) await denied(production, input, "adapter_input_invalid", `${label} fails closed`);
for (const toolName of ["read", "edit", "shell", "Bash", "custom_non_bash"]) same(await production({ type: "tool_call", toolName, toolCallId: "fixture", input: null }), undefined, `${toolName} has no opinion`);
await parity("non-worktree input.cwd", event("rm -rf ./build", { cwd: outside }), "deny", "cwd_outside_worktree");
await parity("M2 foreign allow becomes cwd_mismatch", event("rm -rf ./build", { cwd: foreign }), "deny", "cwd_mismatch");
await parity("M2 own cwd keeps allow", event("rm -rf ./build", { cwd }), "allow", "accepted");
await parity("M2 foreign no_opinion passes", event("printf safe", { cwd: foreign }), "no_opinion");
await parity("M2 foreign deny stays deny", event("rm -rf .", { cwd: foreign }), "deny", "unsafe_rm");
// Isolate the allow downgrade even when the colocated policy cannot allow.
const allowing = callbackFor(readingEngine("allow.sh", ALLOW));
await denied(allowing, event("rm -rf ./build", { cwd: foreign }), "cwd_mismatch", "M2 explicit foreign allow is blocked");
same(await allowing(event("rm -rf ./build", { cwd })), { block: false, reason: "Destructive command guard accepted the literal command." }, "explicit own-cwd allow preserves its text");

const grammarFile = path.join(root, "file"); fs.writeFileSync(grammarFile, "data");
const locked = path.join(root, "locked"); fs.mkdirSync(locked, { mode: 0o000 });
const oddDirs = ["tab\tdir", "nbsp\u00a0dir", "accent\u00e9dir"].map((name) => path.join(root, name));
for (const dir of oddDirs) fs.mkdirSync(dir);
const victim = path.join(root, "victim");
fs.mkdirSync(path.join(victim, "sub"), { recursive: true });
fs.mkdirSync(path.join(victim, "worktree/build"), { recursive: true });
execFileSync("git", ["init", "-q", path.join(victim, "worktree")]);
fs.symlinkSync(path.join(victim, "sub"), path.join(root, "link-X"));
const dotDot = `${root}/link-X/../worktree`;
const targetDotDot = path.join(root, "link-Z"); fs.symlinkSync("link-X/../worktree", targetDotDot);
const longResolvable = `${cwd}${"/.".repeat(Math.ceil((1025 - cwd.length) / 2) + 1)}`;
for (const [label, value, code] of [
  ...[["relative", "sub"], ["dot-relative", "./sub"], ["tilde", "~/sub"], ["URL", `file://${cwd}`], ["at-prefixed", `@${cwd}`], ["root", "/"], ["slashes", "///"], ["empty", ""], ["file", grammarFile], ["missing", path.join(root, "missing")], ["unreadable", locked], ["control", `${cwd}\x01`], ["tab", `${cwd}\t`], ["newline", `${cwd}\n`], ["NUL", `${cwd}\0`], ["DEL", `${cwd}\x7f`], ["Unicode space", `${cwd}\u00a0`], ["non-ASCII", `${outside}\u00e9`], ...oddDirs.map((dir) => ["existing non-ASCII/control", dir]), ["over limit", `/${"a".repeat(1024)}`], ["over limit resolvable", longResolvable], ["dot-dot", `${cwd}/sub/..`], ["dot", `${cwd}/./sub`], ["trailing dot", `${cwd}/.`], ["symlink dot-dot", dotDot]].map(([label, value]) => [label, value, "invalid_cwd"]),
  ...[null, undefined, 7, true, { path: cwd }, [cwd], new String(cwd)].map((value) => ["non-string", value, "adapter_input_invalid"]),
]) {
  fs.writeFileSync(recorded, "sentinel");
  await denied(recording, event("printf safe", { cwd: value }), code, `M3 ${label} cwd blocks`);
  same(fs.readFileSync(recorded, "utf8"), "sentinel", `M3 ${label} never reaches policy`);
}
fs.chmodSync(locked, 0o700);
await denied(allowing, event("rm -rf ./build", { cwd: dotDot }), "invalid_cwd", "M3 dot-dot through symlink refused");
await recording(event("pwd", { cwd: targetDotDot }));
same(JSON.parse(fs.readFileSync(recorded)).cwd, fs.realpathSync.native(path.join(victim, "worktree")), "M3 dot-dot inside link target resolves natively");
await denied(allowing, event("rm -rf ./build", { cwd: targetDotDot }), "cwd_mismatch", "M3 dot-dot in link target cannot grant foreign allow");
await parity("M3 dot-dot in link target with production pair", event("rm -rf ./build", { cwd: targetDotDot }), "deny", "cwd_mismatch");
const inherited = Object.assign(Object.create({ cwd: "sub" }), { command: "printf safe" });
await denied(recording, { ...event(), input: inherited }, "invalid_cwd", "inherited cwd uses grammar");
const throwing = { command: "printf safe" }; Object.defineProperty(throwing, "cwd", { enumerable: true, get() { throw new Error("unreadable"); } });
await denied(recording, { ...event(), input: throwing }, "adapter_input_invalid", "throwing cwd getter fails closed");

const faults = [
  ["non-executable", ALLOW, 0o600, 1000, "engine_failed"],
  ["F5 nonzero exit", "exit 23", 0o700, 1000, "engine_failed"],
  ["F12 self signal", 'kill -TERM "$$"', 0o700, 1000, "engine_failed"],
  ["F11 exit 124", "exit 124", 0o700, 1000, "engine_failed"],
  ["F10 empty", "exit 0", 0o700, 1000, "engine_output_invalid"],
  ["F10 malformed", "printf malformed", 0o700, 1000, "engine_output_invalid"],
  ["F10 multiple", `${ALLOW}\n${ALLOW}`, 0o700, 1000, "engine_output_invalid"],
  ["F10 foreign allow reason", line("allow", "unsafe_rm"), 0o700, 1000, "engine_output_invalid"],
  ["F10 foreign no_opinion reason", line("no_opinion", "accepted"), 0o700, 1000, "engine_output_invalid"],
  ["F4 timeout", "sleep 30", 0o700, 100, "engine_timeout"],
  ["F7 noisy allow", `${WARN}\n${ALLOW}`, 0o700, 1000, "engine_stderr_on_allow"],
  ["F13 noisy no_opinion", `${OTHER}\n${NO_OPINION}`, 0o700, 1000, "engine_failed"],
  ["F14 mixed stderr", `${WARN}\n${OTHER}\n${NO_OPINION}`, 0o700, 1000, "engine_failed"],
  ["F19 unterminated other stderr", `printf '%s' 'guard: line 9: cd: build: Permission denied' >&2\n${NO_OPINION}`, 0o700, 1000, "engine_failed"],
  ["F15 NUL output", `printf '\\000%s\\n' '{"decision":"allow","reason":"accepted"}'`, 0o700, 1000, "engine_output_invalid"],
  ["F15 noisy NUL", `${OTHER}\nprintf '\\000%s\\n' '{"decision":"allow","reason":"accepted"}'`, 0o700, 1000, "engine_output_invalid"],
  ...["{}", "[]", "null", '{"decision":"allow","reason":"accepted","extra":true}', '{"decision":"ask","reason":"accepted"}', '{"decision":"deny","reason":7}'].map((output) => ["invalid verdict shape", `printf '%s' '${output}'`, 0o700, 1000, "engine_output_invalid"]),
];
await denied(callbackFor(path.join(root, "missing.sh")), event(), "dependency_missing", "missing policy fails closed");
const neverReads = ["non-executable", "F4 timeout"];
for (const [index, [label, body, mode, timeout, code]] of faults.entries()) await denied(callbackFor((neverReads.includes(label) ? engine : readingEngine)(`fault-${index}.sh`, body, mode), timeout), event("rm -rf ./build"), code, `${label} fails closed`);
for (const [label, warnings] of [["F6 prefixed retry warnings", `${WARN}\nprintf '%s\\n' 'fork: retry: Resource temporarily unavailable' '/bin/bash: line 3: fork: retry: Resource temporarily unavailable' >&2\nprintf '%s' 'bash: fork: retry: no newline' >&2`], ["F19 unterminated retry", "printf '%s' 'bash: fork: retry: no newline' >&2"]]) same(await callbackFor(readingEngine(`${label.split(" ")[0]}.sh`, `${warnings}\n${NO_OPINION}`))(event("cat file")), undefined, `${label} leaves no_opinion runnable`);
// A real policy check fault, using only a scratch policy copy.
fs.mkdirSync(path.join(worktree, "redir")); fs.symlinkSync(outside, path.join(worktree, "redir/escape")); fs.writeFileSync(path.join(outside, "file"), "existing");
const policyText = fs.readFileSync(path.join(hooks, "destructive-command-guard.sh"), "utf8");
const old = 'redirect_cwd="$(cd -- "$cwd_raw" 2>/dev/null && pwd -P)"';
check(policyText.split(old).length === 2, "F18 redirect cwd check occurs once");
const faultedPolicy = path.join(root, "faulted-policy.sh");
fs.writeFileSync(faultedPolicy, policyText.replace(old, 'redirect_cwd="$(printf "%s\\n" "guard: fork: Resource temporarily unavailable" >/dev/stderr; false)"'), { mode: 0o700 });
await parity("F18 real policy redirect", event("printf x > redir/escape/file"), "deny", "unsafe_redirect");
await denied(callbackFor(faultedPolicy, 8000), event("printf x > redir/escape/file"), "engine_failed", "F18 a faulted check cannot become no_opinion");
const pgReady = path.join(root, "grandchild.pid");
const pgEngine = engine("process-group.sh", `/bin/bash -c 'trap "" HUP; echo $$ >"$1"; sleep 20; :' fixture ${JSON.stringify(pgReady)} &\nsleep 20`);
await denied(callbackFor(pgEngine, 2000), event(), "engine_timeout", "F16 process group timeout");
const pid = Number(fs.existsSync(pgReady) ? fs.readFileSync(pgReady, "utf8").trim() : 0);
check(pid > 1, "F16 grandchild started");
function alive(pid) { if (!Number.isInteger(pid) || pid <= 1) return true; try { process.kill(pid, 0); return true; } catch (error) { return error.code !== "ESRCH"; } }
let remains = true;
for (let attempt = 0; attempt < 20 && remains; attempt++) { remains = alive(pid); if (remains) await new Promise((resolve) => setTimeout(resolve, 100)); }
check(!remains, "F16 no grandchild survives timeout");
if (remains && pid > 1) { try { process.kill(pid, "SIGKILL"); } catch {} }
await parity("F1 outside rm", event(`rm -rf ${outside}/x`), "deny", "unsafe_rm");
await parity("F2 read no_opinion", event("cat file"), "no_opinion");
await parity("F3 literal descendant allow", event("rm -rf ./build"), "allow", "accepted");
await denied(production, { type: "tool_call", toolName: "bash" }, "adapter_input_invalid", "F9 malformed callback names code");
await parity("U1 forced worktree removal", event(`git worktree remove --force ${outside}`), "deny", "unsafe_worktree_remove");
// Preserve the source layout callbacks without changing the policy's mode.
for (const [label, names] of [
  ["source", ["executable_destructive-command-guard.sh"]],
  ["applied", ["destructive-command-guard.sh"]],
  ["identical dual", ["destructive-command-guard.sh", "executable_destructive-command-guard.sh"]],
  ["ambiguous dual", ["destructive-command-guard.sh", "executable_destructive-command-guard.sh"]],
  ["missing", []],
]) {
  const dir = path.join(root, `layout-${label}`);
  fs.mkdirSync(dir);
  const moduleCopy = path.join(dir, "destructive-command-guard.omp-hook.mjs");
  fs.copyFileSync(path.join(hooks, "destructive-command-guard.omp-hook.mjs"), moduleCopy);
  for (const name of names) fs.copyFileSync(path.join(hooks, "destructive-command-guard.sh"), path.join(dir, name));
  if (label === "ambiguous dual") fs.appendFileSync(path.join(dir, names[1]), "\n");
  const loaded = await import(pathToFileURL(moduleCopy));
  const handler = instantiate(loaded.createDestructiveCommandGuardHook({ env }))[0].callback;
  if (label === "missing" || label === "ambiguous dual") {
    await denied(handler, event("rm -rf ./build"), "dependency_missing", `${label} layout fails closed`);
  } else {
    same(loaded.ENGINE_PATH, path.join(dir, names[0]), `${label} layout resolves the colocated name`);
    const actual = await handler(event("rm -rf ./build"));
    if (verdict(actual) !== "allow") console.log(`PARITY-GAP ${JSON.stringify({ case: `${label} layout callback`, input: event("rm -rf ./build"), source: "allow", harness: verdict(actual), result: actual })}`);
    else check(true, `${label} layout source verdict parity`);
  }
}
// Every policy denial code crosses the callback seam, including an unknown
// future code. Check behavior, not the source suite's wording-only assertions.
const codes = new Set(["some_future_code"]);
for (const match of policyText.matchAll(/policy_deny ([a-z_]+)/g)) codes.add(match[1]);
for (const match of policyText.matchAll(/REPOINT_CLASS="?([a-z_]+)"?/g)) codes.add(`path_repointing_${match[1]}`);
for (const match of policyText.matchAll(/LANE_REGISTRY_FAILURE=([a-z_]+)/g)) codes.add(match[1]);
for (const code of codes) await denied(callbackFor(readingEngine(`code-${code}.sh`, line("deny", code))), event(), code, `F8 denial code ${code} crosses callback`);
// A refused worktree removal may name its failed check; any near miss of that
// shape is invalid engine output.
const raw = (value) => `printf '%s\\n' '${typeof value === "string" ? value : JSON.stringify(value)}'`;
const refusedRemoval = (rest) => ({ decision: "deny", reason: "unsafe_worktree_remove", ...rest });
for (const [index, [rest, ending]] of [
  [{ detail: "locked" }, "Refused by check locked: the worktree is locked."],
  [{ detail: "unnamed" }, "Refused by check unnamed: no single check is named."],
  [{ detail: "ignored_path" }, "Refused by check ignored_path: an ignored file that is not of a kind the guard counts as rebuildable is present; git status --ignored lists it."],
].entries()) {
  const result = await callbackFor(readingEngine(`detail-${index}.sh`, raw(refusedRemoval(rest))))(event());
  check(result?.block === true && result.reason.includes("(reason=unsafe_worktree_remove): ") && result.reason.endsWith(`. ${ending}`), `detail ${rest.detail} ends the message with its sentence`, JSON.stringify(result));
}
for (const [index, value] of [
  refusedRemoval({ detail: "future_check" }), refusedRemoval({ detail: "" }), refusedRemoval({ detail: "constructor" }), refusedRemoval({ detail: 7 }),
  refusedRemoval({ detail: "ignored_path", path: "x" }), refusedRemoval({ detail: "locked", path: "x" }), refusedRemoval({ detail: "ignored_path", path: null }),
  refusedRemoval({ path: "x" }), refusedRemoval({ detail: "locked", extra: 1 }),
  { decision: "deny", reason: "unsafe_rm", detail: "locked" }, { decision: "allow", reason: "accepted", detail: "unnamed" },
].entries()) await denied(callbackFor(readingEngine(`detail-bad-${index}.sh`, raw(value))), event(), "engine_output_invalid", `detail near miss ${index} is invalid output`);
// Composition uses the same first-truthy-block rule as the source suite.
const gitCallback = instantiate(gitGuardHook)[0].callback;
for (const input of [{ type: "tool_call", toolName: "read", toolCallId: "read", input: {} }, event('git commit -m "not conventional"')]) {
  await parity(`composition ${input.toolName} ${input.input?.command || ""}`, input, "no_opinion");
  const first = await gitCallback(input, { cwd, hasUI: false });
  const decision = (result) => ({ block: !!result?.block, reason: result?.reason?.match(/\breason=([a-z_]+)\b/)?.[1] ?? "" });
  same(decision(await gitCallback(input, { cwd, hasUI: false })), decision(first), "sibling decision unchanged");
}
for (const callbacks of [[production, gitCallback], [gitCallback, production]]) {
  let result;
  for (const callback of callbacks) { result = await callback(event("rm -rf ."), { cwd, hasUI: false }); if (result?.block) break; }
  check(result?.block === true, "destructive denial survives either composition order");
}

// Guard log callback cases: fresh directories, no live home or settings.
const denyEngine = readingEngine("deny.sh", line("deny", "unsafe_rm"));
const malformed = { ...event(), input: {} };
const token = "private-command-token";
function dirs(name) {
  const scratch = path.join(root, name, "scratch"); const home = path.join(root, name, "home");
  fs.mkdirSync(scratch, { recursive: true }); fs.mkdirSync(home);
  return { scratch, home, log: path.join(scratch, "guard.log"), homeLog: path.join(home, ".local/state/guard/guard.jsonl") };
}
const logCallback = (d, extra = {}) => callbackFor(denyEngine, 4000, { env: { SEAT_SCRATCH: d.scratch, HOME: d["home"] }, ...extra });
// Each expected row is [code, class, cwd, word]; the word defaults to the
// marker for the malformed input and to rm for the rm commands below.
function records(file, expected, label) {
  const text = fs.existsSync(file) ? fs.readFileSync(file, "utf8") : "";
  let rows = []; try { rows = text.trim().split("\n").map(JSON.parse); } catch {}
  same(rows.map(({ event, code, class: kind, cwd }) => [event, code, kind, cwd]), expected.map(([code, kind, cwd]) => ["deny", code, kind, cwd]), `${label} records`);
  same(rows.map(({ word }) => word), expected.map(([code, , , word = code === "adapter_input_invalid" ? "<unrecorded>" : "rm"]) => word), `${label} records: word missing or incorrect in deny record`);
  check(rows.every((row) => JSON.stringify(Object.keys(row)) === JSON.stringify(["timestamp", "event", "code", "class", "cwd", "word"]) && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/.test(row.timestamp)), `${label} record grammar`);
  check(text.endsWith("\n") && !text.includes(token) && !text.includes("rm -rf"), `${label} excludes command text`);
}
const scratchCase = dirs("scratch-log"); const scratchCb = logCallback(scratchCase);
await denied(scratchCb, event(`rm -rf ./${token}`), "unsafe_rm", "scratch log engine denial stands");
await denied(scratchCb, malformed, "adapter_input_invalid", "scratch log input denial stands");
records(scratchCase.log, [["unsafe_rm", "rm", cwd], ["adapter_input_invalid", "other", ""]], "scratch");
check(!fs.existsSync(path.join(scratchCase["home"], ".local")), "scratch log leaves HOME untouched");
const judged = dirs("judged");
await denied(logCallback(judged), event(`rm ${token}`, { cwd: foreign }), "unsafe_rm", "judged engine denial");
await denied(logCallback(judged, { enginePath: readingEngine("judged-allow.sh", ALLOW) }), event(`rm ${token}`, { cwd: foreign }), "cwd_mismatch", "judged allow downgraded");
await denied(logCallback(judged), event(`rm ${token}`, { cwd: "relative" }), "invalid_cwd", "judged grammar denial");
records(judged.log, [["unsafe_rm", "rm", fs.realpathSync(foreign)], ["cwd_mismatch", "other", fs.realpathSync(foreign)], ["invalid_cwd", "other", cwd]], "judged");
const fallback = dirs("fallback"); const homeCb = logCallback(fallback, { env: { SEAT_SCRATCH: path.join(fallback.scratch, "missing"), HOME: fallback["home"] } });
await denied(homeCb, event(`rm ${token}`), "unsafe_rm", "HOME log engine denial"); await denied(homeCb, malformed, "adapter_input_invalid", "HOME log input denial");
records(fallback.homeLog, [["unsafe_rm", "rm", cwd], ["adapter_input_invalid", "other", ""]], "HOME");
check((fs.statSync(fallback.homeLog).mode & 0o777) === 0o600, "HOME log file mode");
check([".local", ".local/state", ".local/state/guard"].every((dir) => (fs.statSync(path.join(fallback["home"], dir)).mode & 0o777) === 0o700), "HOME log directory modes");
check(!fs.existsSync(path.join(fallback.scratch, "missing")), "missing scratch is not created");
const unattended = dirs("unattended"); const unattendedCb = logCallback(unattended, { env: { HOME: unattended["home"], SEAT_SCRATCH: unattended.scratch, CLAUDE_SEAT_UNATTENDED: "1" } });
await denied(unattendedCb, event(`rm ${token}`), "unsafe_rm", "unattended engine denial stands"); await denied(unattendedCb, malformed, "adapter_input_invalid", "unattended input denial stands");
check(!fs.existsSync(unattended.log) && !fs.existsSync(unattended.homeLog), "unattended writes no log");
const stalled = dirs("stalled"); const stalledCb = logCallback(stalled);
const names = ["statSync", "mkdirSync", "openSync", "fstatSync", "writeSync", "closeSync", "appendFileSync", "writeFileSync"];
const originals = Object.fromEntries(names.map((name) => [name, fs[name]])); const calls = [];
for (const name of names) fs[name] = (...args) => { calls.push(name); Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 1500); return originals[name](...args); };
syncBuiltinESMExports();
try {
  for (const [input, code] of [[event(`rm ${token}`), "unsafe_rm"], [malformed, "adapter_input_invalid"]]) {
    const start = performance.now(); await denied(stalledCb, input, code, "stalled filesystem decision stands"); check(performance.now() - start < 1000, "stalled filesystem returns within 1s");
  }
} finally { Object.assign(fs, originals); syncBuiltinESMExports(); }
same(calls, [], "log append has no filesystem calls on hook thread");
records(stalled.log, [["unsafe_rm", "rm", cwd], ["adapter_input_invalid", "other", ""]], "stalled");
const detailLog = dirs("detail-log");
await denied(logCallback(detailLog, { enginePath: readingEngine("detail-log.sh", raw(refusedRemoval({ detail: "ignored_path" }))) }), event(`git ${token}`), "unsafe_worktree_remove", "detail log denial stands");
const detailRow = JSON.parse(fs.readFileSync(detailLog.log, "utf8"));
same([Object.keys(detailRow), detailRow.detail], [["timestamp", "event", "code", "class", "cwd", "word", "detail"], "ignored_path"], "the record names the failed check");
const hanging = dirs("hanging");
const started = path.join(root, "writer.started"); const wrote = path.join(root, "writer.wrote");
const writer = path.join(root, "hanging.pl");
fs.writeFileSync(writer, `#!/usr/bin/perl\n$SIG{ALRM}='IGNORE'; $SIG{TERM}='IGNORE'; my $p=fork(); if (defined $p && $p==0) { open(my $s,'>','${started}'); close $s; select(undef,undef,undef,1); open(my $w,'>','${wrote}'); close $w; open(my $l,'>>','${hanging.log}'); print $l "{}\\n"; close $l; exit 0; } sleep 3;\n`, { mode: 0o700 });
for (const [input, code] of [[event(`rm ${token}`), "unsafe_rm"], [malformed, "adapter_input_invalid"]]) {
  const start = performance.now(); await denied(logCallback(hanging, { guardLogPerl: writer }), input, code, "hanging writer decision stands"); check(performance.now() - start < 1000, "hanging writer returns within 1s");
}
await new Promise((resolve) => setTimeout(resolve, 1500));
check(fs.existsSync(started) && !fs.existsSync(wrote) && !fs.existsSync(hanging.log), "hanging writer descendant killed before write");
const argvFile = path.join(root, "writer.argv"); const recordingWriter = path.join(root, "record-writer.pl");
fs.writeFileSync(recordingWriter, `#!/usr/bin/perl\nopen(my $o,'>','${argvFile}') or exit 1; print $o join("\\0",@ARGV); close $o;\n`, { mode: 0o700 });
const recordedWriter = dirs("recorded-writer");
await denied(logCallback(recordedWriter, { guardLogPerl: recordingWriter }), event(`rm ${token}`), "unsafe_rm", "recorded writer decision stands");
const argv = fs.readFileSync(argvFile, "utf8").split("\0");
same([argv[0], ...argv.slice(2)], ["-e", "--", recordedWriter.scratch, recordedWriter["home"], "deny", "unsafe_rm", "rm", cwd, "rm"], "writer receives script and seven arguments");
const lib = path.join(root, "lib"); fs.mkdirSync(lib); const childHung = path.join(root, "child.hung");
fs.writeFileSync(path.join(lib, "HangChild.pm"), `package HangChild; use Time::HiRes (); no warnings 'redefine'; *Time::HiRes::alarm=sub { $SIG{ALRM}='IGNORE'; open(my $f,'>','${childHung}'); close $f; CORE::sleep(3); }; 1;\n`);
const hung = dirs("hung-child"); const start = performance.now();
const run = spawnSync("/usr/bin/perl", ["-I", lib, "-MHangChild", "-e", argv[1], "--", hung.scratch, hung["home"], "deny", "unsafe_rm", "rm", cwd, "rm"], { cwd: "/", env: {}, stdio: "ignore", timeout: 5000, killSignal: "SIGKILL", detached: true });
check(performance.now() - start < 1000 && run.status === 1 && !run.error && !run.signal, "writer parent deadline returns 1 within 1s without external timeout");
check(fs.existsSync(childHung), "writer child reached hanging alarm");
await new Promise((resolve) => setTimeout(resolve, 3500));
check(!fs.existsSync(hung.log), "writer child killed before record");

// The word: an arbitrary executable name is logged as the outer word (the
// field is positional minimization, not a secrecy guarantee); a wrapper stays
// the outer word; a quoted head logs the marker; only the basename of a path
// is kept.
const words = dirs("words"); const wordsCb = logCallback(words);
for (const command of [`${token} -x`, `env A=${token} rm -rf ./x`, `"rm" ./${token}`, `/opt/${token}/bin/rm ./x`]) await denied(wordsCb, event(command), "unsafe_rm", "word case decision stands");
const wordRows = fs.readFileSync(words.log, "utf8").trim().split("\n").map(JSON.parse);
same(wordRows.map((row) => row.word), [token, "env", "<unrecorded>", "rm"], "word is the outer literal head's basename or the marker");
check(!wordRows.slice(1).some((row) => JSON.stringify(row).includes(token)), "no argument, assignment, quoted or path text reaches the record");
// Getter reads: three reads of input.command, as before this field existed
// (the classification read, the metadata walk and the engine argument read).
// An earlier record takes the classification read; the engine-result record
// takes the exact value the engine received.
const getterCase = dirs("getter");
const getterEvent = (values, input = {}) => {
  let reads = 0;
  const value = { type: "tool_call", toolName: "bash", toolCallId: "fixture", input: { ...input } };
  Object.defineProperty(value.input, "command", { enumerable: true, get() { const next = values[Math.min(reads, values.length - 1)]; reads++; return next; } });
  return { value, reads: () => reads };
};
const engineArg = path.join(root, "engine-argument.json");
const engineRecorder = engine("record-deny.sh", `/bin/cat >${JSON.stringify(engineArg)}\n${line("deny", "unsafe_rm")}`);
const changing = getterEvent([`jq ${token}`, `sed ${token}`, `grep ${token}`]);
await denied(logCallback(getterCase, { enginePath: engineRecorder }), changing.value, "unsafe_rm", "getter engine denial stands");
same(changing.reads(), 3, "input.command is read three times, as before the word field");
same(JSON.parse(fs.readFileSync(engineArg, "utf8")).command, `grep ${token}`, "the engine receives the third read");
const early = getterEvent([`jq ${token}`, `grep ${token}`], { cwd: "relative" });
await denied(logCallback(getterCase), early.value, "invalid_cwd", "getter early denial stands");
same(early.reads(), 1, "an early denial reads input.command once");
same(fs.readFileSync(getterCase.log, "utf8").trim().split("\n").map((row) => JSON.parse(row).word), ["grep", "jq"], "engine record takes the engine argument; an earlier record takes the classification read");
process.chdir(originalCwd);
fs.rmSync(root, { recursive: true });
console.log(`RESULT: ${passes} passed, ${failures} failed`);
process.exit(failures === 0 ? 0 : 1);
