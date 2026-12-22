// Fail-closed OMP adapter for the shared destructive-command policy.
//
// Evidence categories stay separate: model transcript arguments and internal
// ShellArgs strings are not the hook callback interface. The committed
// `omp-callback-capture.jsonl` fixture is labelled actual_hook_event_payload
// (OMP 18.22.2). It shows Bash input with the keys `command` and `cwd` only, a
// `cwd` among the ctx keys, a call whose input.cwd names another folder running
// in that folder, and fresh shells whose `cd` does not persist.
//
// So the folder a Bash call runs in is the realpath of a top-level
// event.input.cwd when one is present, and of process.cwd() otherwise, read at
// each callback; the engine judges the command in that folder. input.cwd is
// read under a fixed grammar (readInputCwd below); anything outside it blocks.
// A path with a `.` or `..` segment is outside it, and the rest is resolved
// with the kernel's own realpath (realpathSync.native), because OMP hands an
// absolute cwd to the shell unchanged and the kernel follows a symlink before
// it applies a `..` that comes after it. Node's JS realpathSync collapses the
// `..` as text first and can name a different folder.
// An explicit allow stands only when the judged folder is the realpath of
// process.cwd(): elsewhere an allow becomes a deny with reason cwd_mismatch,
// a no_opinion passes and a deny stays. Every other cwd-like key, at the event
// root, nested within event.input, or in ctx, describes the session: it must
// be a string whose realpath is process.cwd()'s; a disagreeing one blocks with
// cwd_mismatch, and one that cannot be read or resolved blocks with
// adapter_input_invalid. Command text stays data.
//
// Named residual: OMP resolves input.cwd again when it spawns the shell, so a
// symlink swapped in between this check and that spawn moves where the command
// runs. The `.` and `..` route is closed, and so is any difference between how
// the adapter and the kernel resolve a path; what stays is a race, which needs
// something to rewrite a symlink on the path inside that window. Its reach is
// a command this adapter let run in the folder it judged: an allow granted for
// the process cwd's folder, or a no_opinion in a named folder, can run in the
// folder the symlink then points to. A deny is never turned into a run. The
// same window exists for process.cwd() itself.
//
// The committed fixture is a hand conversion of the 18.22.2 capture into an
// older line shape (`evidence` and `event`) than the committed capture hook
// now writes, so that hook does not regenerate it byte for byte.
//
// Engine resolution inspects both colocated names before selecting one: the
// applied `destructive-command-guard.sh` first, then chezmoi's source-tree
// `executable_destructive-command-guard.sh`. One existing name is selected;
// byte-identical dual names select the applied name; byte-different dual names
// and a missing/unreadable layout yield no engine path and therefore block. No
// fallback directory or third engine location is searched.

import { spawnSync } from "node:child_process";
import { accessSync, constants as fsConstants, existsSync, readFileSync, realpathSync, statSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const hooksDirectory = path.dirname(fileURLToPath(import.meta.url));

export function resolveDestructiveCommandGuard(dir) {
  const candidates = [
    "destructive-command-guard.sh",
    "executable_destructive-command-guard.sh",
  ].map((name) => path.join(dir, name));
  const existing = candidates.filter((candidate) => existsSync(candidate));

  if (existing.length === 0) return null;
  if (existing.length === 1) return existing[0];

  try {
    const [first, ...rest] = existing.map((candidate) => readFileSync(candidate));
    if (!rest.every((contents) => first.equals(contents))) return null;
  } catch {
    return null;
  }
  return existing[0];
}

export const ENGINE_PATH = resolveDestructiveCommandGuard(hooksDirectory);
// The engine's wall-time budget, equal to the Claude adapter's
// TIMEOUT_SECONDS: the engine finishes the 6000-byte cap on an idle machine
// with twice this margin.
export const ENGINE_TIMEOUT_MS = 8000;
export const ALLOW_REASON =
  "Destructive command guard accepted the literal command.";

// One fixed sentence per reason code, the same sentences as the Claude
// adapter's deny_hint, so both adapters print byte-identical text. A hint
// never carries input or a path.
const HINT_GROUPS = [
  [["unsafe_rm"], "an rm target is not a literal path strictly below the current worktree or the named session scratchpad; spell a worktree target relative to the current folder, because an absolute home path is refused by spelling"],
  [["unsafe_worktree_remove"], "git worktree remove must name exactly one registered or authorized worktree and never --force; spell the repository and the target as canonical paths with no symlink component, as the cleanup registry records them; for a tree whose PR has merged, fetch the PR's final head into the clone, then rerun the same non-force remove"],
  [["unsupported_syntax"], "the command is over 6000 bytes or has an unbalanced substitution or quote; split or shorten it"],
  [["unsupported_rm_prefix", "non_literal_rm_targets"], "rm reached through a wrapper or xargs; write the rm bare with literal targets"],
  [[
    "path_repointing_substitution", "path_repointing_subshell", "path_repointing_assignment",
    "path_repointing_ln", "path_repointing_mv", "path_repointing_cd", "path_repointing_pushd",
    "path_repointing_mkdir", "path_repointing_mount", "path_repointing_eval", "path_repointing_cp_symlink",
  ], "a cd, mv, ln, mkdir, eval, subshell or substitution shares the line with a recursive rm; run the rm alone"],
  [["unsafe_redirect"], "an output redirection targets an existing path reached through a symlink"],
  [["invalid_cwd", "invalid_scratchpad", "invalid_authorized_worktree", "invalid_configuration"], "the guard's working folder or options are invalid; this is a configuration fault, not the command"],
  [["cwd_mismatch"], "the call names a working folder other than the session's own; drop the cwd argument for a destructive command and run it from the session's folder"],
  [["cwd_outside_worktree"], "the working folder is not inside a git worktree, so only absolute targets are evaluated; spell the rm target as an absolute path below the session scratchpad or the home work folder, or run the command from a worktree"],
  [["dependency_fault", "dependency_missing"], "jq, perl or the guard's policy file is missing"],
  [["malformed_normalized_input", "extraction_failure", "adapter_input_invalid"], "the hook input could not be read"],
  [["engine_timeout"], "the guard did not finish within 8 seconds; retry the same command once and keep commands under about 4 KB"],
  [["engine_failed", "engine_output_invalid", "engine_stderr_on_allow"], "the guard's engine failed; retry once and report the code if it repeats"],
  [["ledger_capture"], "the ledger capture verb belongs to the harness hooks, not to an agent Bash call"],
];
export const DENY_HINTS = Object.freeze(Object.fromEntries(
  HINT_GROUPS.flatMap(([codes, hint]) => codes.map((code) => [code, hint])),
));
const DEFAULT_HINT = "see the reason code";

// The checks the engine can name for a refused worktree removal: a closed list
// with the same sentences as the Claude adapter's check_sentence.
export const CHECK_SENTENCES = Object.freeze({
  not_whole_command: "run the six-word removal as the whole command",
  path_not_literal: "spell both paths as the registry records them, with no symlink",
  registry_untrusted: "the cleanup registry file could not be trusted or read",
  no_registry_row: "no cleanup row is registered for this worktree",
  other_seat: "the cleanup row for this worktree belongs to another seat",
  cwd_inside: "the tree to remove is the repository itself, or the command runs inside it",
  locked: "the worktree is locked",
  gitdir_mismatch: "the worktree's git pointers do not match this repository",
  tracked_change: "tracked files differ from HEAD or are hidden from status",
  nested_repository: "the tree holds another repository",
  untracked_file: "the tree holds an untracked file",
  head_not_on_a_branch: "the checked-out commit is not kept by a branch or remote, or the tree holds bisect or per-worktree refs",
  ignored_path: "an ignored file that is not a Python cache is present",
  unnamed: "no single check is named",
});
// The engine's printable path: no quote, no backslash, at most 160 bytes and
// the three dots of a cut.
const PRINTABLE_PATH = /^[ !#-\[\]-~]{1,163}$/;

const CWD_LIKE_KEYS = new Set(["cwd", "workingDirectory", "working_directory", "dir"]);
// The longest event.input.cwd the adapter reads, in bytes: PATH_MAX on macOS,
// the smaller of the two platforms the hook runs on. The grammar admits only
// printable ASCII, so characters and bytes count the same.
export const INPUT_CWD_MAX_BYTES = 1024;
const PRINTABLE_ASCII = /^[\x20-\x7e]+$/;
const ALL_SLASHES = /^\/+$/;
const REASON = /^[a-z_]+$/;
// The warning bash itself prints when fork() hits EAGAIN and the retry
// succeeds. The Claude adapter's runner classifies stderr lines with the same
// pattern.
const FORK_RETRY = /^(.*: )?fork: retry: /s;

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function hasExactKeys(value, expected) {
  if (!isObject(value)) return false;
  const actual = Object.keys(value).sort();
  const wanted = [...expected].sort();
  return actual.length === wanted.length && actual.every((key, index) => key === wanted[index]);
}

/**
 * The failed check named by a deny for unsafe_worktree_remove: `{ name }`, or
 * `{ name, path }` for ignored_path only. Null when the verdict does not have
 * exactly that shape.
 */
function readRefusal(parsed) {
  if (!isObject(parsed) || parsed.decision !== "deny" || parsed.reason !== "unsafe_worktree_remove") return null;
  const name = parsed.detail;
  if (typeof name !== "string" || !Object.prototype.hasOwnProperty.call(CHECK_SENTENCES, name)) return null;
  if (name !== "ignored_path") return hasExactKeys(parsed, ["decision", "reason", "detail"]) ? { name } : null;
  if (!hasExactKeys(parsed, ["decision", "reason", "detail", "path"])) return null;
  return typeof parsed.path === "string" && PRINTABLE_PATH.test(parsed.path) ? { name, path: parsed.path } : null;
}

/**
 * The denial text for a reason code: a fixed template plus the code's hint,
 * and the failed check when the engine named one.
 */
export function denyReason(code, refused = null) {
  const named = typeof code === "string" && REASON.test(code) ? code : "engine_output_invalid";
  const hint = Object.prototype.hasOwnProperty.call(DENY_HINTS, named) ? DENY_HINTS[named] : DEFAULT_HINT;
  const check = refused === null ? "" :
    `. Refused by check ${refused.name}: ${CHECK_SENTENCES[refused.name]}${refused.path === undefined ? "" : `: "${refused.path}"`}`;
  return `Destructive command guard denied the command (reason=${named}): ${hint}${check}.`;
}

function deny(code, refused = null) {
  const named = typeof code === "string" && REASON.test(code) ? code : "engine_output_invalid";
  const denial = { decision: "deny", reason: denyReason(named, refused), code: named };
  if (refused !== null) denial.detail = refused.name;
  return denial;
}

/**
 * The command class for a reason code, the same table as the Claude adapter's
 * guard_log_class: a pure function of the code, never a re-parse of the
 * command. Codes that more than one engine branch emits, and adapter or
 * configuration faults, are `other`.
 */
export function guardLogClass(code) {
  if (typeof code !== "string") return "other";
  if (
    ["unsafe_rm", "unsupported_rm_prefix", "non_literal_rm_targets"].includes(code) ||
    code.startsWith("path_repointing_")
  ) {
    return "rm";
  }
  if (code === "unsafe_worktree_remove" || code.startsWith("lane_registry_") || code.startsWith("lane_ids_")) {
    return "git-worktree-remove";
  }
  if (code === "unsafe_redirect") return "redirect";
  return "other";
}

const UNRECORDED = "<unrecorded>";
const RESERVED_HEADS = new Set([
  "if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done",
  "case", "esac", "in", "select", "function", "time", "coproc",
]);
const HEAD_SPACE = /[ \t\n]/;
const HEAD_CHAR = /[A-Za-z0-9_./+-]/;
const BASENAME = /^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}$/;

// Stop at the first boundary, never searching arguments for a better candidate.
// A prefix ending at the inspection limit is complete only at actual EOF.
function guardLogWord(command) {
  if (typeof command !== "string") return UNRECORDED;
  const limit = Math.min(command.length, 4096);
  let end = 0;
  while (end < limit && HEAD_SPACE.test(command[end])) end++;
  let base = end;
  while (end < limit && HEAD_CHAR.test(command[end])) {
    if (command[end] === "/") base = end + 1;
    end++;
  }
  if (end < command.length && (end === limit || !/[ \t\n;&|]/.test(command[end]))) return UNRECORDED;
  return end - base > 128 ? UNRECORDED : command.slice(base, end);
}

// The guard log writer (core Perl only).
// Arguments: SCRATCH HOME EVENT CODE CLASS CWD WORD [DETAIL].
// The writer forks: the child picks the target, creates missing folders 0700,
// opens the file no-follow and non-blocking (created 0600), writes only when it
// is a regular file, and exits on a 0.5 s alarm. The parent never touches the
// log's filesystem: it polls for the child for 0.45 s, then SIGKILLs it and
// exits, so it returns even when the child is stuck in a filesystem call that
// no signal can interrupt. Strings are escaped the way JSON.stringify escapes
// them. Any failure exits 1, and the caller ignores the status.
const GUARD_LOG_WRITER = String.raw`
use strict;
use Fcntl qw(O_WRONLY O_APPEND O_CREAT O_NOFOLLOW O_NONBLOCK);
use POSIX qw(strftime WNOHANG);
use Time::HiRes ();
my ($scratch, $home, $event, $code, $class, $cwd, $word, $detail) = @ARGV;
$detail = "" unless defined $detail;
exit 1 unless $detail =~ /\A[a-z_]{0,32}\z/;
exit 1 unless defined $cwd;
exit 1 unless $event =~ /\A(?:allow|ask|deny)\z/ && $code =~ /\A[a-z_]+\z/;
exit 1 unless $class =~ /\A(?:git-worktree-remove|rm|redirect|other)\z/;
my %short = ("\x08" => "\\b", "\t" => "\\t", "\n" => "\\n", "\x0c" => "\\f", "\r" => "\\r");
sub json_string {
  my $s = shift;
  $s =~ s/(["\\])/\\$1/g;
  $s =~ s/([\x00-\x1f])/exists $short{$1} ? $short{$1} : sprintf("\\u%04x", ord $1)/ge;
  return "\"$s\"";
}
my $pid = fork();
exit 1 unless defined $pid;
if ($pid == 0) {
  $SIG{ALRM} = sub { POSIX::_exit(1) };
  Time::HiRes::alarm(0.5);
  my ($base, $sub, $name);
  if ($scratch =~ m{\A/} && -d $scratch) {
    ($base, $sub, $name) = ($scratch, "", "guard.log");
  } elsif ($home =~ m{\A/} && -d $home) {
    ($base, $sub, $name) = ($home, ".local/state/guard", "guard.jsonl");
  } else {
    POSIX::_exit(1);
  }
  umask 077;
  my $dir = $base;
  for my $part (grep { length } split m{/}, $sub) {
    $dir .= "/$part";
    next if -d $dir;
    mkdir($dir, 0700) or POSIX::_exit(1);
  }
  my $line = "{\"timestamp\":" . json_string(strftime("%Y-%m-%dT%H:%M:%SZ", gmtime))
    . ",\"event\":" . json_string($event)
    . ",\"code\":" . json_string($code)
    . ",\"class\":" . json_string($class)
    . ",\"cwd\":" . json_string($cwd)
    . ",\"word\":" . json_string($word)
    . ($detail eq "" ? "" : ",\"detail\":" . json_string($detail)) . "}\n";
  sysopen(my $fh, "$dir/$name", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or POSIX::_exit(1);
  POSIX::_exit(1) unless -f $fh;
  my $wrote = syswrite($fh, $line);
  close($fh);
  POSIX::_exit((defined $wrote && $wrote == length $line) ? 0 : 1);
}
my $deadline = Time::HiRes::time() + 0.45;
while (1) {
  my $done = waitpid($pid, WNOHANG);
  exit(($done == $pid && $? == 0) ? 0 : 1) if $done != 0;
  last if Time::HiRes::time() >= $deadline;
  Time::HiRes::sleep(0.002);
}
kill "KILL", $pid;
exit 1;
`;
const GUARD_LOG_PERL = "/usr/bin/perl";
// The append's wall-time bound, equal to the Claude adapter writer's 0.5 s
// alarm.
export const GUARD_LOG_TIMEOUT_MS = 500;

/**
 * The persistent guard log adds the outer executable basename or <unrecorded>
 * to the Claude adapter's fields. In an attended session
 * (CLAUDE_SEAT_UNATTENDED is not "1") a denial appends one
 * JSON line with exactly the keys timestamp, event, code, class, cwd, word
 * (and detail, the failed check's name, when the engine named one) to
 * $SEAT_SCRATCH/guard.log when SEAT_SCRATCH is an existing absolute directory,
 * else to $HOME/.local/state/guard/guard.jsonl (missing folders created 0700,
 * the file 0600). The line never holds argument text. The file is opened
 * no-follow and non-blocking and written only when it is a
 * regular file. Every failure is swallowed: the log never changes a decision.
 * Both env values are read at append time.
 *
 * Every filesystem call of the append runs in the Perl writer above, never on
 * the hook's own thread, because non-blocking flags do not bound regular-file
 * I/O and a stalled mount would otherwise hang the hook. The hook waits for
 * the writer for at most GUARD_LOG_TIMEOUT_MS: spawnSync then SIGKILLs it, and
 * the writer leads its own process group, which is killed too. The writer's
 * parent does no filesystem work, so the kill always lands.
 *
 * `perlPath` names the interpreter that runs the writer, /usr/bin/perl unless
 * the hook factory is given another one, the same way `enginePath` names the
 * engine; tests pass a writer that hangs.
 */
export function appendGuardLog(env, event, code, cwd, { perlPath = GUARD_LOG_PERL, word = UNRECORDED, detail = "" } = {}) {
  try {
    if (!env || env.CLAUDE_SEAT_UNATTENDED === "1") return;
    if (!["allow", "ask", "deny"].includes(event)) return;
    if (typeof code !== "string" || !REASON.test(code)) return;
    // An argument cannot hold a NUL byte. A SEAT_SCRATCH holding one names no
    // directory, so the HOME fallback applies; a HOME holding one writes nothing.
    const scratch = typeof env.SEAT_SCRATCH === "string" && !env.SEAT_SCRATCH.includes("\0") ? env.SEAT_SCRATCH : "";
    const home = typeof env["HOME"] === "string" && !env["HOME"].includes("\0") ? env["HOME"] : "";
    const logCwd = typeof cwd === "string" ? cwd : "";
    if (logCwd.includes("\0")) return;
    // Direct callers also get the marker for anything but a safe basename.
    if (typeof word !== "string" || !BASENAME.test(word) || RESERVED_HEADS.has(word)) word = UNRECORDED;
    const result = spawnSync(
      perlPath,
      ["-e", GUARD_LOG_WRITER, "--", scratch, home, event, code, guardLogClass(code), logCwd, word, ...(detail ? [detail] : [])],
      {
        cwd: "/",
        env: {},
        stdio: "ignore",
        timeout: GUARD_LOG_TIMEOUT_MS,
        killSignal: "SIGKILL",
        detached: true,
      },
    );
    if (result.error?.code === "ETIMEDOUT") killProcessGroup(result.pid);
  } catch {
    // The log fails open; the decision stands as computed.
  }
}

/** The number of engine stderr lines that are not bash's fork-retry warning. */
function otherStderrLines(stderr) {
  if (stderr.length === 0) return 0;
  const lines = stderr.split("\n");
  if (lines[lines.length - 1] === "") lines.pop();
  return lines.filter((line) => !FORK_RETRY.test(line)).length;
}

// The engine and the guard log writer run detached, so each leads its own
// process group. spawnSync's timeout kills only the child itself; this kills
// everything it started.
function killProcessGroup(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return;
  try {
    process.kill(-pid, "SIGKILL");
  } catch {
    // The group has already exited.
  }
}

/**
 * The reason code for the first cwd-like key that does not name the process
 * cwd, or null when every one does. A key whose value is a string with
 * another realpath is cwd_mismatch; a non-string, a path that does not
 * resolve, or a structure that cannot be read is adapter_input_invalid. The
 * `cwd` key of `skipOwner` (event.input) is the call's own working folder,
 * which readInputCwd judges, so it is not compared here.
 */
function cwdLikeMetadataFault(value, authoritativeCwd, skipOwner, seen = new WeakSet()) {
  if (value === null || typeof value !== "object") return null;
  if (seen.has(value)) return null;
  seen.add(value);

  let keys;
  try {
    keys = Object.keys(value);
  } catch {
    return "adapter_input_invalid";
  }
  for (const key of keys) {
    if (value === skipOwner && key === "cwd") continue;
    let child;
    try {
      child = value[key];
    } catch {
      return "adapter_input_invalid";
    }
    if (CWD_LIKE_KEYS.has(key)) {
      if (typeof child !== "string") return "adapter_input_invalid";
      let resolved;
      try {
        resolved = realpathSync(child);
      } catch {
        return "adapter_input_invalid";
      }
      if (resolved !== authoritativeCwd) return "cwd_mismatch";
    }
    const fault = cwdLikeMetadataFault(child, authoritativeCwd, skipOwner, seen);
    if (fault !== null) return fault;
  }
  return null;
}

/**
 * Reads the top-level event.input.cwd under its grammar:
 * - absent (no `cwd` key, own or inherited): `{ absent: true }`, today's path;
 * - not a string: `{ code: "adapter_input_invalid" }`;
 * - empty, any character outside printable ASCII 0x20-0x7E, longer than
 *   INPUT_CWD_MAX_BYTES, relative, all slashes, or holding a path segment that
 *   is exactly `.` or `..`: `{ code: "invalid_cwd" }`, because OMP rewrites or
 *   resolves these forms on a base the adapter cannot see, and a `..` after a
 *   symlink means something different to the kernel than to a text collapse.
 *   An empty segment (a doubled slash) is allowed: the kernel and Node read it
 *   the same way as a single slash;
 * - absolute and printable: realpathed with realpathSync.native, the kernel's
 *   own resolution. A path that is missing, not a directory, or not readable
 *   and searchable is `{ code: "invalid_cwd" }`; otherwise
 *   `{ cwd: <realpath> }`.
 * The value is read once. Any throw, including a throwing getter, propagates
 * to the callback, which blocks.
 */
function readInputCwd(input) {
  if (!("cwd" in input)) return { absent: true };
  const raw = input.cwd;
  if (typeof raw !== "string") return { code: "adapter_input_invalid" };
  if (!PRINTABLE_ASCII.test(raw)) return { code: "invalid_cwd" };
  if (raw.length > INPUT_CWD_MAX_BYTES) return { code: "invalid_cwd" };
  if (!raw.startsWith("/")) return { code: "invalid_cwd" };
  if (ALL_SLASHES.test(raw)) return { code: "invalid_cwd" };
  if (raw.split("/").some((segment) => segment === "." || segment === "..")) return { code: "invalid_cwd" };
  let resolved;
  try {
    resolved = realpathSync.native(raw);
    if (!statSync(resolved).isDirectory()) return { code: "invalid_cwd" };
    accessSync(resolved, fsConstants.R_OK | fsConstants.X_OK);
  } catch {
    return { code: "invalid_cwd" };
  }
  return { cwd: resolved };
}

// undefined: unrelated tool; null: malformed; string: validated Bash command.
function readToolCommand(event) {
  if (!isObject(event) || event.type !== "tool_call") return null;
  if (typeof event.toolName !== "string" || event.toolName.length === 0) return null;
  if (event.toolName !== "bash") return undefined;
  if (typeof event.toolCallId !== "string" || event.toolCallId.length === 0 || !isObject(event.input)) return null;
  const command = event.input.command;
  return typeof command === "string" ? command : null;
}

/**
 * Cross the adapter-neutral engine seam with exactly `{command,cwd}`.
 * The engine's no_opinion verdict is preserved here so the OMP callback can
 * distinguish it from an explicit allow while still leaving both runnable.
 */
export function runDestructiveCommandPolicy(
  command,
  cwd,
  env = process.env,
  { enginePath = ENGINE_PATH, timeoutMs = ENGINE_TIMEOUT_MS } = {},
) {
  if (typeof enginePath !== "string" || enginePath.length === 0 || !existsSync(enginePath)) {
    return deny("dependency_missing");
  }
  let result;
  try {
    result = spawnSync(enginePath, ["--policy"], {
      input: JSON.stringify({ command, cwd }),
      env,
      encoding: "utf8",
      timeout: timeoutMs,
      detached: true,
    });
  } catch {
    return deny("engine_failed");
  }

  // Only spawnSync's own timeout is a timeout; an engine that exits 124 or
  // signals itself has failed.
  if (result.error) {
    if (result.error.code !== "ETIMEDOUT") return deny("engine_failed");
    killProcessGroup(result.pid);
    return deny("engine_timeout");
  }
  if (result.signal || result.status !== 0) return deny("engine_failed");
  const output = (result.stdout || "").trim();
  if (!output) return deny("engine_output_invalid");

  let parsed;
  try {
    parsed = JSON.parse(output);
  } catch {
    return deny("engine_output_invalid");
  }
  const refused = readRefusal(parsed);
  if (refused !== null) return deny(parsed.reason, refused);
  if (
    !hasExactKeys(parsed, ["decision", "reason"]) ||
    !["allow", "deny", "no_opinion"].includes(parsed.decision) ||
    typeof parsed.reason !== "string" || !REASON.test(parsed.reason)
  ) {
    return deny("engine_output_invalid");
  }

  // An allow bypasses the permission flow, so it must come with no stderr at
  // all. A no_opinion stands beside stderr only when every line is bash's
  // fork-retry warning; any other line can mean an engine check failed and
  // was skipped. A deny stands as given.
  const stderr = result.stderr || "";
  if (parsed.decision === "allow") {
    if (parsed.reason !== "accepted") return deny("engine_output_invalid");
    if (stderr.length !== 0) return deny("engine_stderr_on_allow");
    return { decision: "allow", reason: ALLOW_REASON };
  }
  if (parsed.decision === "no_opinion") {
    if (parsed.reason !== "not_explicit_operation") return deny("engine_output_invalid");
    if (otherStderrLines(stderr) !== 0) return deny("engine_failed");
    return { decision: "no_opinion", reason: "" };
  }
  return deny(parsed.reason);
}

export function createDestructiveCommandGuardHook({
  env = process.env,
  enginePath = ENGINE_PATH,
  timeoutMs = ENGINE_TIMEOUT_MS,
  guardLogPerl = GUARD_LOG_PERL,
} = {}) {
  return function destructiveCommandGuardHook(pi) {
    pi.on("tool_call", async (event, ctx) => {
      // Every block this callback returns appends one guard log record; the
      // cwd is the judged working folder once it is known, the resolved
      // process cwd before that, else empty.
      let logCwd = "";
      let command;
      const logDeny = (code, detail = "") => {
        let word = UNRECORDED;
        try {
          word = guardLogWord(command);
        } catch {
          // Missing metadata must not cost the record or change the decision.
        }
        appendGuardLog(env, "deny", code, logCwd, { perlPath: guardLogPerl, word, detail });
      };
      const block = (code) => {
        logDeny(code);
        return { block: true, reason: denyReason(code) };
      };
      try {
        command = readToolCommand(event);
        if (command === undefined) return;
        if (command === null) return block("adapter_input_invalid");

        // Read and resolve these at callback time. The real capture proves
        // each Bash call starts fresh, even after `cd sub`: in input.cwd when
        // the call names one, else in the OMP process directory. A process
        // cwd that no longer resolves (for example, a removed folder) is
        // named on its own, never folded into the input catch-all below.
        let cwd;
        try {
          cwd = realpathSync(process.cwd());
        } catch {
          return block("invalid_cwd");
        }
        logCwd = cwd;
        const inputCwd = readInputCwd(event.input);
        if (inputCwd.code) return block(inputCwd.code);
        const judgedCwd = inputCwd.absent ? cwd : inputCwd.cwd;
        if (typeof judgedCwd !== "string" || judgedCwd.length === 0) {
          return block("adapter_input_invalid");
        }
        logCwd = judgedCwd;
        // Session metadata is advisory only when its realpath is the process
        // cwd's; it is never compared to input.cwd.
        const metadataFault = cwdLikeMetadataFault([event, ctx], cwd, event.input);
        if (metadataFault !== null) return block(metadataFault);

        // A getter can return a different value from the classification read.
        command = event.input.command;
        const result = runDestructiveCommandPolicy(
          command,
          judgedCwd,
          env,
          { enginePath, timeoutMs },
        );
        if (result.decision === "allow") {
          // The set of (command, folder) pairs that get an explicit allow is
          // unchanged: only the process cwd's. Elsewhere the allow is a deny.
          if (judgedCwd !== cwd) return block("cwd_mismatch");
          return { block: false, reason: result.reason };
        }
        if (result.decision === "no_opinion") return;
        logDeny(result.code, result.detail);
        return { block: true, reason: result.reason };
      } catch {
        return block("adapter_input_invalid");
      }
    });
  };
}

export default createDestructiveCommandGuardHook();
