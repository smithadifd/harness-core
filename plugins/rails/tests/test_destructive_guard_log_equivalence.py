"""The guard log's word field: one derivation in three writers, no decision change.

The word is the basename of a denied command's first literal word, or the
marker <unrecorded>. Three writers append it: the shell adapter
(hooks/destructive-command-guard.sh), the historical OMP module
(hooks/destructive-command-guard.omp-hook.mjs) and the optional OMP adapter
(adapters/omp/destructive-command-guard.mjs).

* Word vectors. One table, VECTORS, keyed by fixture id, runs through all three
  writers armed in fresh scratch folders, each with its real record writer.
  Every vector expects the same word from every writer, exactly one record per
  denial, and no private marker in the raw log bytes.
* Static. No locale- or Unicode-dependent regex, case folding or normalization
  enters a derivation.
* Mixed logs. A five-key record from the pre-word writer and six-key records
  parse together, and a missing word stays distinct from <unrecorded>.
* Decision equivalence. Each writer's pre-word baseline is rebuilt from the
  current bytes by reversing FORWARD_DIFF, the changes that added the word and
  then the default log, and must hash to its PRE_WORD_SHA256 pin, the bytes
  before both. Every
  adapter-mode guard call of the shell suites (the guard log is written only
  in adapter mode; suites that call only the --policy seam are listed in
  POLICY_ONLY_SUITES and checked to make no adapter call), and a fixture list
  for each OMP writer, runs on the baseline and on the current bytes: verdict,
  reason, exit status, stdout or block message, stderr (minus the audit
  timestamp, with bash's script path and line number as placeholders) and the
  record minus its word must match. Tables name fixtures by id, never by
  command text. The default log itself, which the baseline does not write, is
  covered by test_destructive_guard_default_log.py; every run here has a HOME
  of the test's own.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
TESTS = ROOT / "plugins/rails/tests"
ENGINE = "plugins/rails/hooks/destructive-command-guard.sh"
HISTORICAL = "plugins/rails/hooks/destructive-command-guard.omp-hook.mjs"
OPTIONAL = "plugins/rails/adapters/omp/destructive-command-guard.mjs"
MARKER = "ZZMARKERZZ"
UNRECORDED = "<unrecorded>"
RESERVED = ("if then else elif fi for while until do done case esac in select "
            "function time coproc").split()
P = MARKER

# Every vector expects the same word from all three writers. The shell adapter
# refuses a command holding a control character other than tab and LF before
# it reads the command (adapter_input_invalid); the marker is the word there
# too, so the expectation does not change.
VECTORS = [
    # Accepted heads.
    ("plain", f"rm -rf ./{P}", "rm"),
    ("absolute-path", f"/opt/{P}/bin/jq .a f.json", "jq"),
    ("relative-path", f"../{P}/GreP -n x", "GreP"),
    ("dot-slash", f"./tool {P}", "tool"),
    ("leading-blanks", f" \t\npython3 {P}", "python3"),
    ("boundary-semicolon", f"gh;{P}", "gh"),
    ("boundary-ampersand", f"git&{P}", "git"),
    ("boundary-pipe", f"grep|{P}", "grep"),
    ("end-of-input", "jq", "jq"),
    ("plus-dot-dash", f"g++-14.2 {P}", "g++-14.2"),
    # Positional privacy: the outer word only.
    ("wrapper-env", f"env A={P} rm -rf build", "env"),
    ("wrapper-sudo", f"sudo {P}", "sudo"),
    ("wrapper-xargs", f"xargs {P}", "xargs"),
    ("jq-filter", f"jq '.{P} | .b' f.json > out.json && rm -rf build", "jq"),
    ("redirect-target", f"cat a > {P}", "cat"),
    ("carrier-grep", f"grep -nE 'unlink|rm' {P}", "grep"),
    ("carrier-git", f"git log --oneline | grep -iE \"{P}|remove\"", "git"),
    # Quoting, expansion and other heads: the marker, never a later word.
    ("double-quoted", f"\"jq\" {P}", UNRECORDED),
    ("single-quoted", f"'jq' {P}", UNRECORDED),
    ("partial-single-quote", f"jq'{P}'", UNRECORDED),
    ("partial-double-quote", f"jq\"{P}\"", UNRECORDED),
    ("partial-expansion", f"jq${P}", UNRECORDED),
    ("escaped-space", f"jq\\ {P}", UNRECORDED),
    ("escaped-newline", f"j\\\nq {P}", UNRECORDED),
    ("assignment", f"X={P} jq", UNRECORDED),
    ("redirect-fd", f"2>{P} jq", UNRECORDED),
    ("redirect-out", f">{P} jq", UNRECORDED),
    ("redirect-in", f"<{P} jq", UNRECORDED),
    ("negation", f"!{P}", UNRECORDED),
    ("subshell", f"({P})", UNRECORDED),
    ("group", f"{{ {P}; }}", UNRECORDED),
    ("comment", f"#{P}\njq", UNRECORDED),
    ("substitution", f"$({P})", UNRECORDED),
    ("backtick", f"`{P}`", UNRECORDED),
    ("tilde", f"~/{P}", UNRECORDED),
    ("glob", f"{P}*", UNRECORDED),
    # The head followed by a character that is not a boundary.
    ("nbsp", f"jq\u00a0{P}", UNRECORDED),
    ("line-separator", f"jq\u2028{P}", UNRECORDED),
    ("ideographic-space", f"jq\u3000{P}", UNRECORDED),
    ("carriage-return", f"jq\r{P}", UNRECORDED),
    ("form-feed", f"jq\f{P}", UNRECORDED),
    ("vertical-tab", f"jq\v{P}", UNRECORDED),
    ("nul", f"jq\0{P}", UNRECORDED),
    # Non-ASCII heads, never folded.
    ("non-ascii", f"jq\u00e9 {P}", UNRECORDED),
    ("fullwidth", f"\uff4a\uff51 {P}", UNRECORDED),
    ("kelvin-sign", f"\u212aill {P}", UNRECORDED),
    ("long-s", f"\u017fh {P}", UNRECORDED),
    # Length and shape.
    ("basename-128", "a" * 128 + f" {P}", "a" * 128),
    ("basename-129", "a" * 129 + f" {P}", UNRECORDED),
    ("path-basename-128", f"/{P}/" + "b" * 128 + " x", "b" * 128),
    ("trailing-slash", f"/{P}/", UNRECORDED),
    ("dot", ".", UNRECORDED),
    ("dot-dot", "..", UNRECORDED),
    ("dot-slash-dot", f"/{P}/.. x", UNRECORDED),
    ("leading-dash", f"-rf {P}", UNRECORDED),
    ("empty", "", UNRECORDED),
    ("blank-only", " \t\n", UNRECORDED),
    # The 4096-character inspection bound.
    ("bound-end-of-input", "/" * 4094 + "jq", "jq"),
    ("bound-boundary-inside", "/" * 4093 + f"jq {P}", "jq"),
    ("bound-straddle", "/" * 4094 + f"jq {P}", UNRECORDED),
    ("bound-head-at-limit", "/" * 4092 + "jq" + "x" * 2 + f" {P}", UNRECORDED),
    ("bound-blanks", " " * 4096 + f"jq {P}", UNRECORDED),
] + [(f"reserved-{word}", f"{word} {P}", UNRECORDED) for word in RESERVED]
assert len({fixture for fixture, _, _ in VECTORS}) == len(VECTORS), "duplicate fixture id"

DENY_POLICY = "#!/bin/bash\n/bin/cat >/dev/null\nprintf '%s\\n' '{\"decision\":\"deny\",\"reason\":\"unsafe_rm\"}'\n"


def environment(home, **extra):
    env = {"HOME": str(home), "LC_ALL": "C", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    env.update(extra)
    return env


def fresh(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    return folder


def read_records(log):
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


# ---------------------------------------------------------------------------
# Word vectors through each writer


def shell_hook(engine, policy, command, cwd, home, scratch):
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(cwd),
               "tool_input": {"command": command}}
    env = environment(home, SEAT_SCRATCH=str(scratch))
    return subprocess.run(["/bin/bash", "--noprofile", "--norc", "-p", str(engine), "--adapter-policy", str(policy)],
                          input=json.dumps(payload).encode(), capture_output=True, env=env, cwd=cwd, timeout=30)


def shell_words(tmp_path):
    home = fresh(tmp_path, "home")
    policy = tmp_path / "deny-policy.sh"
    policy.write_text(DENY_POLICY)
    observed = {}
    for fixture, command, _ in VECTORS:
        scratch = fresh(tmp_path, f"scratch-{fixture}")
        done = shell_hook(ROOT / ENGINE, policy, command, tmp_path, home, scratch)
        log = scratch / "guard.log"
        raw = log.read_bytes() if log.exists() else b""
        rows = read_records(log)
        denied = done.returncode == 0 and b'"permissionDecision":"deny"' in done.stdout
        observed[fixture] = (denied, len(rows), rows[0].get("word", "<missing>") if rows else "<no record>",
                             MARKER.encode() in raw or MARKER in json.dumps(rows))
    return observed


OMP_WORDS = r"""
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
const [writer, modulePath, policy, scratch] = process.argv.slice(1);
const vectors = JSON.parse(fs.readFileSync(0, 'utf8'));
const module = await import(pathToFileURL(modulePath).href);
let invoke;
const register = writer === 'historical'
  ? module.createDestructiveCommandGuardHook({ env: process.env, enginePath: policy })
  : module.default;
register({ on(name, callback) { invoke = callback; } });
const log = scratch + '/guard.log';
const observed = {};
let offset = 0;
for (const [fixture, command] of vectors) {
  const result = await invoke({ type: 'tool_call', toolName: 'bash', toolCallId: 'fixture', input: { command } });
  const raw = fs.existsSync(log) ? fs.readFileSync(log) : Buffer.alloc(0);
  const added = raw.subarray(offset); offset = raw.length;
  const fresh = added.length ? added.toString('utf8').trim().split('\n').map(JSON.parse) : [];
  observed[fixture] = [result?.block === true, fresh.length, fresh.length ? (fresh[0].word ?? '<missing>') : '<no record>',
    added.includes('ZZMARKERZZ') || JSON.stringify(fresh).includes('ZZMARKERZZ')];
}
process.stdout.write(JSON.stringify(observed));
"""


def node():
    found = shutil.which("node", path=os.environ.get("PATH", "/usr/bin:/bin"))
    assert found, "node is required for the OMP writers"
    return found


def omp_words(writer, tmp_path):
    home = fresh(tmp_path, "home")
    scratch = fresh(tmp_path, "scratch")
    policy = tmp_path / "deny-policy.sh"
    policy.write_text(DENY_POLICY)
    policy.chmod(0o700)
    if writer == "historical":
        module = ROOT / HISTORICAL
    else:
        # A relocated copy with no engine beside it: every call denies
        # dependency_missing after the command snapshot, through the real
        # writer, with no production seam.
        module = tmp_path / "relocated" / "destructive-command-guard.mjs"
        module.parent.mkdir()
        module.write_bytes((ROOT / OPTIONAL).read_bytes())
    done = subprocess.run([node(), "--input-type=module", "-e", OMP_WORDS, writer, str(module), str(policy), str(scratch)],
                          input=json.dumps([[fixture, command] for fixture, command, _ in VECTORS]),
                          env=environment(home, SEAT_SCRATCH=str(scratch)), cwd=tmp_path,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-4000:]
    return {fixture: tuple(value) for fixture, value in json.loads(done.stdout).items()}


@pytest.mark.parametrize("writer", ["shell", "historical", "optional"])
def test_word_vectors(writer, tmp_path):
    observed = shell_words(tmp_path) if writer == "shell" else omp_words(writer, tmp_path)
    problems = []
    for fixture, _, word in VECTORS:
        denied, count, got, leaked = observed[fixture]
        if not denied:
            problems.append(f"{fixture}: no denial")
        if count != 1:
            problems.append(f"{fixture}: {count} records, expected one record per denial")
        if got != word:
            problems.append(f"{fixture}: word missing or incorrect in deny record: {got[:40]!r} != {word[:40]!r}")
        if leaked:
            problems.append(f"{fixture}: the private marker reached the raw log bytes")
    print(f"{writer}: {len(VECTORS)} vectors, {len(problems)} problems")
    assert not problems, "\n".join(problems)


def writer_program(name):
    if name == "shell":
        text = (ROOT / ENGINE).read_text(encoding="utf-8")
        return region(text, "GUARD_LOG_WRITER='\n", "\n'\n")[len("GUARD_LOG_WRITER='\n"):]
    text = (ROOT / OPTIONAL).read_text(encoding="utf-8")
    return region(text, "const WRITER = String.raw`", "`;")[len("const WRITER = String.raw`"):]


@pytest.mark.parametrize("name", ["shell", "optional"])
def test_record_writer_refuses_a_word_outside_the_grammar(name, tmp_path):
    """The Perl writer re-validates the word; its caller substitutes the marker first."""
    program = writer_program(name)
    cases = [("rm", True), (UNRECORDED, True), ("a" * 128, True), ("g++-14.2", True), ("", False), ("a" * 129, False),
             ("-rf", False), (".", False), ("a b", False), ("a/b", False), ("rm\n", False), ("<UNRECORDED>", False),
             ("\u00e9", False), (MARKER + "\"", False)]
    problems = []
    for index, (word, accepted) in enumerate(cases):
        scratch = fresh(tmp_path, f"writer-{index}")
        fixed = [str(scratch), "guard.log", "deny"] if name == "shell" else [str(scratch)]
        args = ["/usr/bin/perl", "-e", program, "--", *fixed, "unsafe_rm", "rm", "/cwd", word]
        done = subprocess.run(args, env={}, capture_output=True, timeout=10)
        rows = read_records(scratch / "guard.log")
        if accepted and (done.returncode != 0 or [row.get("word") for row in rows] != [word]):
            problems.append(f"case {index}: a valid word was not written")
        if not accepted and (done.returncode != 1 or rows):
            problems.append(f"case {index}: the writer accepted a word outside the grammar")
    missing = subprocess.run(["/usr/bin/perl", "-e", program, "--", *([str(tmp_path), "guard.log", "deny"] if name == "shell" else [str(tmp_path)]),
                              "unsafe_rm", "rm", "/cwd"], env={}, capture_output=True, timeout=10)
    if missing.returncode != 1 or (tmp_path / "guard.log").exists():
        problems.append("a missing word argument was written")
    assert not problems, "; ".join(problems)


# ---------------------------------------------------------------------------
# Static: the derivations use only ASCII classes, literal anchors and no flags


def region(text, start, end):
    assert text.count(start) == 1, f"no single region start: {start!r}"
    head = text.index(start)
    tail = text.index(end, head)
    return text[head:tail]


def test_derivations_have_no_locale_or_unicode_dependence():
    shell = (ROOT / ENGINE).read_text(encoding="utf-8")
    historical = (ROOT / HISTORICAL).read_text(encoding="utf-8")
    optional = (ROOT / OPTIONAL).read_text(encoding="utf-8")
    regions = {
        "shell": region(shell, "# The guard log's word, the same derivation", "  /usr/bin/perl -e \"$GUARD_LOG_WRITER\""),
        "historical": region(historical, 'const UNRECORDED = "<unrecorded>";', "// The guard log writer"),
        "optional": region(optional, "const UNRECORDED = '<unrecorded>';", "// Deny-only audit."),
    }
    forbidden = ["\\s", "\\S", "\\w", "\\W", "\\b", "\\B", "\\d", "\\D", "\\p{", "[[:", "toLowerCase", "toUpperCase",
                 "toLocale", "normalize", "ascii_downcase", "ascii_upcase", "localeCompare", "use utf8"]
    # Comments may name what the derivation never does; check code lines only.
    regions = {name: "\n".join(line for line in body.splitlines()
                               if not line.lstrip().startswith(("#", "//")))
               for name, body in regions.items()}
    problems = [f"{name}: {token}" for name, body in regions.items() for token in forbidden if token in body]
    # jq's regex functions are not used by the shell derivation at all.
    problems += [f"shell: jq {name}" for name in ("test(", "match(", "capture(", "scan(", "sub(", "splits(")
                 if name in regions["shell"].split("GUARD_LOG_WORD_RE=")[0]]
    for name in ("historical", "optional"):
        for literal in re.finditer(r"(?<![\w)\]])/((?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+)/([A-Za-z]*)", regions[name]):
            if literal.group(2):
                problems.append(f"{name}: regex flag {literal.group(2)!r} on /{literal.group(1)}/")
    assert not problems, "derivation depends on locale, Unicode or case: " + "; ".join(problems)


# ---------------------------------------------------------------------------
# The pre-word baseline, rebuilt by reversing FORWARD_DIFF

FORWARD_DIFF = r'''diff --git a/plugins/rails/adapters/omp/destructive-command-guard.mjs b/plugins/rails/adapters/omp/destructive-command-guard.mjs
index d146ec3..9ce8a49 100644
--- a/plugins/rails/adapters/omp/destructive-command-guard.mjs
+++ b/plugins/rails/adapters/omp/destructive-command-guard.mjs
@@ -11,3 +11,3 @@ import { fileURLToPath } from 'node:url';
 const ENGINE = fileURLToPath(new URL('../../hooks/destructive-command-guard.sh', import.meta.url));
-const ENGINE_SHA256 = '248f1174e2fa3533a979b12429b4d7569cd027140755a19a06aa8322836f2391';
+const ENGINE_SHA256 = 'adf6d3a45684ec942366729e5522bcd238b50b1220e67a7ee90154599ceb00bb';
 const CWD_KEYS = new Set(['cwd', 'workingDirectory', 'working_directory', 'dir']);
@@ -39,4 +39,37 @@ function logClass(code) {
 
-// Armed, deny-only audit. No fallback, no raw capture. The writer's child owns
-// filesystem I/O; its parent and the caller each impose an independent bound.
+// The audit record's word: the basename of the command's first complete
+// unquoted literal word, or the marker; the same derivation as the shell
+// adapter and the historical module. Only the first 4096 code units are read,
+// leading spaces, tabs and LFs are skipped, and the head must end at a space,
+// tab, LF, ;, & or | inside that prefix, or at the true end of the command.
+// Nothing is dequoted, expanded, case-folded or normalized, and the scan never
+// moves past the head, so no argument can supply the word.
+const UNRECORDED = '<unrecorded>';
+const RESERVED_HEADS = new Set(['if', 'then', 'else', 'elif', 'fi', 'for', 'while', 'until', 'do', 'done',
+  'case', 'esac', 'in', 'select', 'function', 'time', 'coproc']);
+const HEAD_SPACE = /[ \t\n]/;
+const HEAD_CHAR = /[A-Za-z0-9_./+-]/;
+const HEAD_END = /[ \t\n;&|]/;
+const BASENAME = /^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}$/;
+function logWord(command) {
+  if (typeof command !== 'string') return UNRECORDED;
+  const limit = Math.min(command.length, 4096);
+  let end = 0;
+  while (end < limit && HEAD_SPACE.test(command[end])) end++;
+  let base = end;
+  while (end < limit && HEAD_CHAR.test(command[end])) {
+    if (command[end] === '/') base = end + 1;
+    end++;
+  }
+  if (end < command.length && (end === limit || !HEAD_END.test(command[end]))) return UNRECORDED;
+  if (end - base > 128) return UNRECORDED;
+  const word = command.slice(base, end);
+  return BASENAME.test(word) && !RESERVED_HEADS.has(word) ? word : UNRECORDED;
+}
+
+// Deny-only audit. No raw capture. Each writer's child owns filesystem
+// I/O; its parent and the caller each impose an independent bound. WRITER
+// appends to guard.log in SEAT_SCRATCH. DEFAULT_WRITER, the same program as the
+// shell adapter's GUARD_DEFAULT_LOG_WRITER, appends to the default log when
+// there is no such folder; that program is described there.
 const WRITER = String.raw`
@@ -46,5 +79,6 @@ use POSIX qw(strftime WNOHANG);
 use Time::HiRes ();
-my ($base, $code, $class, $cwd) = @ARGV;
+my ($base, $code, $class, $cwd, $word) = @ARGV;
 exit 1 unless defined $cwd && $base =~ m{\A/} && -d $base;
 exit 1 unless $code =~ /\A[a-z_]{1,64}\z/ && $class =~ /\A(?:git-worktree-remove|rm|redirect|other)\z/;
+exit 1 unless defined $word && ($word eq "<unrecorded>" || $word =~ /\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}\z/);
 my %short = ("\x08" => "\\b", "\t" => "\\t", "\n" => "\\n", "\x0c" => "\\f", "\r" => "\\r");
@@ -64,3 +98,4 @@ if ($pid == 0) {
     . ",\"event\":\"deny\",\"code\":" . json_string($code)
-    . ",\"class\":" . json_string($class) . ",\"cwd\":" . json_string($cwd) . "}\n";
+    . ",\"class\":" . json_string($class) . ",\"cwd\":" . json_string($cwd)
+    . ",\"word\":" . json_string($word) . "}\n";
   sysopen(my $fh, "$base/guard.log", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or POSIX::_exit(1);
@@ -81,2 +116,62 @@ exit 1;
 `;
+const DEFAULT_WRITER = String.raw`
+use strict;
+use Fcntl qw(O_RDONLY O_WRONLY O_APPEND O_CREAT O_NOFOLLOW O_NONBLOCK LOCK_EX S_ISREG S_ISDIR);
+use POSIX qw(strftime WNOHANG);
+use Time::HiRes ();
+my ($base, $sub, $code, $word, $session) = @ARGV;
+exit 1 unless defined $session && $session =~ /\A[A-Za-z0-9._-]{0,64}\z/;
+exit 1 unless $word eq "<unrecorded>" || $word =~ /\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}\z/;
+exit 1 unless $code =~ /\A[a-z_]+\z/ && $base =~ m{\A/};
+my ($name, $limit) = ("guard-denials.jsonl", 1048576);
+sub refuse_target { POSIX::_exit(1) }
+sub open_log {
+  sysopen(my $fh, $name, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or refuse_target();
+  my @st = stat($fh);
+  refuse_target() unless @st && S_ISREG($st[2]) && $st[3] == 1 && $st[4] == $> && !($st[2] & 077);
+  return ($fh, $st[7]);
+}
+my $pid = fork();
+exit 1 unless defined $pid;
+if ($pid == 0) {
+  $SIG{ALRM} = sub { POSIX::_exit(1) };
+  Time::HiRes::alarm(0.5);
+  umask 077;
+  refuse_target() unless -d $base;
+  my $dir = $base eq "/" ? "" : $base;
+  for my $part (grep { length } split(m{/}, "$sub/harness-rails")) {
+    $dir .= "/$part";
+    mkdir($dir, 0700);
+  }
+  my @folder = lstat($dir);
+  refuse_target() unless @folder && S_ISDIR($folder[2]) && $folder[4] == $> && !($folder[2] & 077);
+  chdir($dir) or refuse_target();
+  sysopen(my $lock, ".", O_RDONLY) or refuse_target();
+  my @here = stat($lock);
+  refuse_target() unless @here && $here[0] == $folder[0] && $here[1] == $folder[1];
+  flock($lock, LOCK_EX) or refuse_target();
+  my $line = "{\"timestamp\":\"" . strftime("%Y-%m-%dT%H:%M:%SZ", gmtime)
+    . "\",\"code\":\"$code\",\"word\":\"$word\",\"session\":\"$session\"}\n";
+  my ($fh, $size) = open_log();
+  if ($size + length($line) > $limit) {
+    my @old = lstat("$name.1");
+    refuse_target() if @old && !S_ISREG($old[2]);
+    rename($name, "$name.1") or refuse_target();
+    ($fh, $size) = open_log();
+  }
+  my $wrote = syswrite($fh, $line);
+  POSIX::_exit(0) if defined $wrote && $wrote == length $line;
+  truncate($fh, $size);
+  POSIX::_exit(1);
+}
+my $deadline = Time::HiRes::time() + 0.45;
+while (1) {
+  my $done = waitpid($pid, WNOHANG);
+  exit(($done == $pid && $? == 0) ? 0 : 1) if $done != 0;
+  last if Time::HiRes::time() >= $deadline;
+  Time::HiRes::sleep(0.002);
+}
+kill "KILL", $pid;
+exit 1;
+`;
 
@@ -142,8 +237,25 @@ function childRun(executable, args, options, input, budget, complete) {
 }
-async function appendLog(code, cwd) {
+function absolute(value) { return typeof value === 'string' && value.startsWith('/') && !value.includes('\0'); }
+function seatScratch(value) {
+  try { return absolute(value) && fs.statSync(value).isDirectory(); } catch { return false; }
+}
+// The writer and its arguments. SEAT_SCRATCH wins; otherwise the default log
+// under XDG_STATE_HOME, else HOME/.local/state, unless RAILS_GUARD_LOG is off.
+// An OMP tool call carries no session id, so that field is empty.
+function logTarget(code, cwd, word) {
+  const { SEAT_SCRATCH: scratch, RAILS_GUARD_LOG: setting, XDG_STATE_HOME: state, HOME: home } = process.env;
+  if (seatScratch(scratch)) return [WRITER, '--', scratch, code, logClass(code), cwd, word];
+  if (setting === 'off') return null;
+  if (absolute(state)) return [DEFAULT_WRITER, '--', '/', state, code, word, ''];
+  if (absolute(home)) return [DEFAULT_WRITER, '--', home, '.local/state', code, word, ''];
+  return null;
+}
+async function appendLog(code, cwd, command) {
   try {
     if (process.env.CLAUDE_SEAT_UNATTENDED === '1') return;
-    const scratch = process.env.SEAT_SCRATCH;
-    if (typeof scratch !== 'string' || !scratch.startsWith('/') || scratch.includes('\0') || !fs.statSync(scratch).isDirectory()) return;
-    await childRun('/usr/bin/perl', ['-e', WRITER, '--', scratch, code, logClass(code), cwd],
+    let word = UNRECORDED;
+    try { word = logWord(command); } catch { /* A recovery fault keeps the record, with the marker. */ }
+    const target = logTarget(code, cwd, word);
+    if (!target) return;
+    await childRun('/usr/bin/perl', ['-e', ...target],
       { env: {}, detached: true, shell: false, stdio: ['pipe', 'pipe', 'pipe'] }, '', 500, () => undefined);
@@ -151,4 +263,4 @@ async function appendLog(code, cwd) {
 }
-async function blocked(code, cwd) {
-  await appendLog(code, cwd);
+async function blocked(code, cwd, command) {
+  await appendLog(code, cwd, command);
   return denial(code);
@@ -222,18 +334,20 @@ export default function register(pi) {
   pi.on('tool_call', async (event, context) => {
-    let logCwd = '';
+    // The audit word comes only from the single command snapshot below, the
+    // value the engine judges; a block before that snapshot logs the marker.
+    let logCwd = '', command;
     try {
-      if (!object(event)) return await blocked('adapter_input_invalid', logCwd);
+      if (!object(event)) return await blocked('adapter_input_invalid', logCwd, command);
       const type = event.type, toolName = event.toolName;
-      if (type !== 'tool_call' || typeof toolName !== 'string' || toolName.length === 0) return await blocked('adapter_input_invalid', logCwd);
+      if (type !== 'tool_call' || typeof toolName !== 'string' || toolName.length === 0) return await blocked('adapter_input_invalid', logCwd, command);
       if (toolName !== 'bash') return undefined;
       const toolCallId = event.toolCallId, input = event.input;
-      if (typeof toolCallId !== 'string' || toolCallId.length === 0 || !object(input)) return await blocked('adapter_input_invalid', logCwd);
-      const command = input.command;
-      if (typeof command !== 'string') return await blocked('adapter_input_invalid', logCwd);
+      if (typeof toolCallId !== 'string' || toolCallId.length === 0 || !object(input)) return await blocked('adapter_input_invalid', logCwd, command);
+      command = input.command;
+      if (typeof command !== 'string') return await blocked('adapter_input_invalid', logCwd, command);
       let session;
       try { session = directory(process.cwd()); }
-      catch { return await blocked('invalid_cwd', logCwd); }
+      catch { return await blocked('invalid_cwd', logCwd, command); }
       logCwd = session;
       const judged = inputCwd(input, session);
-      if (judged.code) return await blocked(judged.code, logCwd);
+      if (judged.code) return await blocked(judged.code, logCwd, command);
       logCwd = judged.cwd;
@@ -242,5 +356,5 @@ export default function register(pi) {
       const metadataCode = metadata(event, session, input, snapshots) || metadata(context, session, input, snapshots);
-      if (metadataCode) return await blocked(metadataCode, logCwd);
+      if (metadataCode) return await blocked(metadataCode, logCwd, command);
       const dependencyCode = dependency();
-      if (dependencyCode) return await blocked(dependencyCode, logCwd);
+      if (dependencyCode) return await blocked(dependencyCode, logCwd, command);
       return await childRun('/bin/bash', ['--noprofile', '--norc', '-p', ENGINE, '--policy'],
@@ -249,5 +363,5 @@ export default function register(pi) {
           const code = verdict(report);
-          return code ? blocked(code, logCwd) : undefined;
+          return code ? blocked(code, logCwd, command) : undefined;
         });
-    } catch { return await blocked('adapter_input_invalid', logCwd); }
+    } catch { return await blocked('adapter_input_invalid', logCwd, command); }
   });
diff --git a/plugins/rails/hooks/destructive-command-guard.omp-hook.mjs b/plugins/rails/hooks/destructive-command-guard.omp-hook.mjs
index b772763..cb82cc9 100644
--- a/plugins/rails/hooks/destructive-command-guard.omp-hook.mjs
+++ b/plugins/rails/hooks/destructive-command-guard.omp-hook.mjs
@@ -102,2 +102,3 @@ const HINT_GROUPS = [
   [["engine_failed", "engine_output_invalid", "engine_stderr_on_allow"], "the guard's engine failed; retry once and report the code if it repeats"],
+  [["ledger_capture"], "the ledger capture verb belongs to the harness hooks, not to an agent Bash call"],
 ];
@@ -165,4 +166,29 @@ export function guardLogClass(code) {
 
-// The guard log writer (core Perl only, the same record as the Claude
-// adapter's GUARD_LOG_WRITER). Arguments: SCRATCH HOME EVENT CODE CLASS CWD.
+const UNRECORDED = "<unrecorded>";
+const RESERVED_HEADS = new Set([
+  "if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done",
+  "case", "esac", "in", "select", "function", "time", "coproc",
+]);
+const HEAD_SPACE = /[ \t\n]/;
+const HEAD_CHAR = /[A-Za-z0-9_./+-]/;
+const BASENAME = /^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}$/;
+
+// Stop at the first boundary, never searching arguments for a better candidate.
+// A prefix ending at the inspection limit is complete only at actual EOF.
+function guardLogWord(command) {
+  if (typeof command !== "string") return UNRECORDED;
+  const limit = Math.min(command.length, 4096);
+  let end = 0;
+  while (end < limit && HEAD_SPACE.test(command[end])) end++;
+  let base = end;
+  while (end < limit && HEAD_CHAR.test(command[end])) {
+    if (command[end] === "/") base = end + 1;
+    end++;
+  }
+  if (end < command.length && (end === limit || !/[ \t\n;&|]/.test(command[end]))) return UNRECORDED;
+  return end - base > 128 ? UNRECORDED : command.slice(base, end);
+}
+
+// The guard log writer (core Perl only).
+// Arguments: SCRATCH HOME EVENT CODE CLASS CWD WORD.
 // The writer forks: the child picks the target, creates missing folders 0700,
@@ -179,3 +205,3 @@ use POSIX qw(strftime WNOHANG);
 use Time::HiRes ();
-my ($scratch, $home, $event, $code, $class, $cwd) = @ARGV;
+my ($scratch, $home, $event, $code, $class, $cwd, $word) = @ARGV;
 exit 1 unless defined $cwd;
@@ -214,3 +240,4 @@ if ($pid == 0) {
     . ",\"class\":" . json_string($class)
-    . ",\"cwd\":" . json_string($cwd) . "}\n";
+    . ",\"cwd\":" . json_string($cwd)
+    . ",\"word\":" . json_string($word) . "}\n";
   sysopen(my $fh, "$dir/$name", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or POSIX::_exit(1);
@@ -237,9 +264,10 @@ export const GUARD_LOG_TIMEOUT_MS = 500;
 /**
- * The persistent guard log, the same record the Claude adapter writes. In an
- * attended session (CLAUDE_SEAT_UNATTENDED is not "1") a denial appends one
- * JSON line with exactly the keys timestamp, event, code, class, cwd to
+ * The persistent guard log adds the outer executable basename or <unrecorded>
+ * to the Claude adapter's fields. In an attended session
+ * (CLAUDE_SEAT_UNATTENDED is not "1") a denial appends one
+ * JSON line with exactly the keys timestamp, event, code, class, cwd, word to
  * $SEAT_SCRATCH/guard.log when SEAT_SCRATCH is an existing absolute directory,
  * else to $HOME/.local/state/guard/guard.jsonl (missing folders created 0700,
- * the file 0600). The line never holds the command or any argument text. The
- * file is opened no-follow and non-blocking and written only when it is a
+ * the file 0600). The line never holds argument text. The file is opened
+ * no-follow and non-blocking and written only when it is a
  * regular file. Every failure is swallowed: the log never changes a decision.
@@ -258,3 +286,3 @@ export const GUARD_LOG_TIMEOUT_MS = 500;
  */
-export function appendGuardLog(env, event, code, cwd, { perlPath = GUARD_LOG_PERL } = {}) {
+export function appendGuardLog(env, event, code, cwd, { perlPath = GUARD_LOG_PERL, word = UNRECORDED } = {}) {
   try {
@@ -269,5 +297,7 @@ export function appendGuardLog(env, event, code, cwd, { perlPath = GUARD_LOG_PER
     if (logCwd.includes("\0")) return;
+    // Direct callers also get the marker for anything but a safe basename.
+    if (typeof word !== "string" || !BASENAME.test(word) || RESERVED_HEADS.has(word)) word = UNRECORDED;
     const result = spawnSync(
       perlPath,
-      ["-e", GUARD_LOG_WRITER, "--", scratch, home, event, code, guardLogClass(code), logCwd],
+      ["-e", GUARD_LOG_WRITER, "--", scratch, home, event, code, guardLogClass(code), logCwd, word],
       {
@@ -388,13 +418,10 @@ function readInputCwd(input) {
 
-function classifyToolCall(event) {
-  if (!isObject(event) || event.type !== "tool_call") return "malformed";
-  if (typeof event.toolName !== "string" || event.toolName.length === 0) return "malformed";
-  if (event.toolName !== "bash") return "non_bash";
-  if (
-    typeof event.toolCallId !== "string" || event.toolCallId.length === 0 ||
-    !isObject(event.input) || typeof event.input.command !== "string"
-  ) {
-    return "malformed";
-  }
-  return "bash";
+// undefined: unrelated tool; null: malformed; string: validated Bash command.
+function readToolCommand(event) {
+  if (!isObject(event) || event.type !== "tool_call") return null;
+  if (typeof event.toolName !== "string" || event.toolName.length === 0) return null;
+  if (event.toolName !== "bash") return undefined;
+  if (typeof event.toolCallId !== "string" || event.toolCallId.length === 0 || !isObject(event.input)) return null;
+  const command = event.input.command;
+  return typeof command === "string" ? command : null;
 }
@@ -477,3 +504,2 @@ export function createDestructiveCommandGuardHook({
 } = {}) {
-  const logOptions = { perlPath: guardLogPerl };
   return function destructiveCommandGuardHook(pi) {
@@ -484,4 +510,14 @@ export function createDestructiveCommandGuardHook({
       let logCwd = "";
+      let command;
+      const logDeny = (code) => {
+        let word = UNRECORDED;
+        try {
+          word = guardLogWord(command);
+        } catch {
+          // Missing metadata must not cost the record or change the decision.
+        }
+        appendGuardLog(env, "deny", code, logCwd, { perlPath: guardLogPerl, word });
+      };
       const block = (code) => {
-        appendGuardLog(env, "deny", code, logCwd, logOptions);
+        logDeny(code);
         return { block: true, reason: denyReason(code) };
@@ -489,5 +525,5 @@ export function createDestructiveCommandGuardHook({
       try {
-        const classification = classifyToolCall(event);
-        if (classification === "non_bash") return;
-        if (classification === "malformed") return block("adapter_input_invalid");
+        command = readToolCommand(event);
+        if (command === undefined) return;
+        if (command === null) return block("adapter_input_invalid");
 
@@ -517,4 +553,6 @@ export function createDestructiveCommandGuardHook({
 
+        // A getter can return a different value from the classification read.
+        command = event.input.command;
         const result = runDestructiveCommandPolicy(
-          event.input.command,
+          command,
           judgedCwd,
@@ -530,3 +568,3 @@ export function createDestructiveCommandGuardHook({
         if (result.decision === "no_opinion") return;
-        appendGuardLog(env, "deny", result.code, judgedCwd, logOptions);
+        logDeny(result.code);
         return { block: true, reason: result.reason };
diff --git a/plugins/rails/hooks/destructive-command-guard.sh b/plugins/rails/hooks/destructive-command-guard.sh
index b27bc2a..2774167 100644
--- a/plugins/rails/hooks/destructive-command-guard.sh
+++ b/plugins/rails/hooks/destructive-command-guard.sh
@@ -258,5 +258,7 @@ TIMEOUT_SECONDS=8
 ARG_ERROR=0
-# The adapter's normalized input, kept only so a denial can name its cwd in
-# the persistent guard log; empty until the input is normalized.
+# The adapter's normalized input and the hook input's session id, kept only so
+# a denial can name its cwd, its outer command word and its session in the
+# persistent guard log; empty until the input is normalized.
 GUARD_LOG_INPUT=""
+GUARD_LOG_SESSION=""
 
@@ -319,3 +321,4 @@ policy_deny_dependency() {
 # protocol. The persistent guard log below is separate: it opens its file only
-# through the no-follow writer and adds the cwd.
+# through a no-follow writer and adds the outer command word, and the cwd or
+# the session id.
 audit_record() {
@@ -332,19 +335,28 @@ redacted_log() {
 
-# The persistent guard log, armed only. In an attended session
-# (CLAUDE_SEAT_UNATTENDED is not 1) whose SEAT_SCRATCH is an existing absolute
-# directory, every denial this adapter emits also appends one line to
-# $SEAT_SCRATCH/guard.log. Unarmed, nothing is written anywhere. Like the
-# stderr record above, the line never holds the command or any argument text:
-# only the time, the event, the reason code, the command class and the hook
-# input's cwd. The class is a pure function of the reason code
-# (guard_log_class), never a re-parse of the command. The log fails open: a
-# failed or slow append is ignored and never changes the decision, the output
-# or the exit code. The --policy engine never writes this log; the adapter
-# does, once per denial, after the deny line is printed.
-# The persistent guard log writer (core Perl only). Arguments: BASE NAME EVENT
-# CODE CLASS CWD. BASE must be an existing absolute directory. The file is
-# opened for append with O_NOFOLLOW and O_NONBLOCK, created 0600, and written
-# only when it is a regular file, so a symlink, FIFO or directory planted at
-# the log path is never followed, waited on or written. One JSON object per
-# line with exactly the keys timestamp, event, code, class, cwd; strings are
+# The persistent guard log. In an attended session (CLAUDE_SEAT_UNATTENDED is
+# not 1) every denial emit_claude_deny prints also appends one line to one
+# file. A SEAT_SCRATCH that is an existing absolute directory wins: the line
+# goes to $SEAT_SCRATCH/guard.log and holds only the time, the event, the
+# reason code, the command class, the hook input's cwd and the outer command
+# word. Otherwise it goes to the default log, harness-rails/guard-denials.jsonl
+# in the user's state folder (guard_default_log_base), and holds only the time,
+# the reason code, the outer command word and the session id; RAILS_GUARD_LOG
+# set to exactly off turns the default log off. A line never holds an argument
+# or any other command text. The class is a pure function of the reason code
+# (guard_log_class), never a re-parse of the command. The word is the basename
+# of the command's first literal word, or the marker <unrecorded>
+# (guard_log_word below); nothing after that word is copied. The log fails
+# open: a failed or slow append, or a word that cannot be recovered, is ignored
+# and never changes the decision, the output or the exit code. The --policy
+# engine never writes this log; the adapter does, once per denial, after the
+# deny line is printed. The two fixed lines of the crash trap are not logged:
+# it runs builtins only.
+# The SEAT_SCRATCH log's writer (core Perl only). Arguments: BASE NAME EVENT
+# CODE CLASS CWD WORD. BASE must be an existing absolute directory. WORD must
+# be <unrecorded> or a safe basename (the caller substitutes the marker for
+# anything else); any other value exits 1. The file is opened for append with
+# O_NOFOLLOW and O_NONBLOCK, created 0600, and written only when it is a
+# regular file, so a symlink, FIFO or directory planted at the log path is
+# never followed, waited on or written. One JSON object per line with exactly
+# the keys timestamp, event, code, class, cwd, word, in that order; strings are
 # escaped the way JSON.stringify escapes them. The whole append is bounded by
@@ -361,4 +373,5 @@ $SIG{ALRM} = sub { exit 1 };
 Time::HiRes::alarm(0.5);
-my ($base, $name, $event, $code, $class, $cwd) = @ARGV;
+my ($base, $name, $event, $code, $class, $cwd, $word) = @ARGV;
 exit 1 unless defined $cwd;
+exit 1 unless defined $word && ($word eq "<unrecorded>" || $word =~ /\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}\z/);
 exit 1 unless $event eq "deny" && $code =~ /\A[a-z_]+\z/;
@@ -378,3 +391,4 @@ my $line = "{\"timestamp\":" . json_string(strftime("%Y-%m-%dT%H:%M:%SZ", gmtime
   . ",\"class\":" . json_string($class)
-  . ",\"cwd\":" . json_string($cwd) . "}\n";
+  . ",\"cwd\":" . json_string($cwd)
+  . ",\"word\":" . json_string($word) . "}\n";
 sysopen(my $fh, "$base/$name", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or exit 1;
@@ -386,2 +400,98 @@ exit((defined $wrote && $wrote == length $line) ? 0 : 1);
 
+# The default log's writer (core Perl only), the same program as the optional
+# OMP adapter's DEFAULT_WRITER. Arguments: BASE SUB CODE WORD SESSION. The log
+# folder is BASE/SUB/harness-rails. BASE must exist; each missing folder below
+# it is created 0700, and those above the log folder are followed normally. The
+# log folder must be a real folder, not a symlink, owned by this user with no
+# group or other permission bit; the writer enters it, checks it is still that
+# folder, and names the files relative to it. The log file is created 0600,
+# opened with O_NOFOLLOW and O_NONBLOCK, and written only when it is a regular
+# file with one link, this owner and no group or other permission bit. One lock
+# on the folder covers the size check, the rotation and the append: a line that
+# would take the file past 1 MiB first renames it to guard-denials.jsonl.1,
+# replacing the older one, and a short write is cut back. One JSON object per
+# line with exactly the keys timestamp, code, word, session, in that order;
+# each value is checked against its grammar, so none needs escaping. A child
+# does the file work under a 0.5 s alarm and the parent stops it after 0.45 s,
+# so a lock not had in time drops only this line. Any other doubt writes
+# nothing. Exit 0 means the line was written; the caller ignores the status.
+# The single-quoted Perl program must retain Perl's own $ variables.
+# shellcheck disable=SC2016
+GUARD_DEFAULT_LOG_WRITER='
+use strict;
+use Fcntl qw(O_RDONLY O_WRONLY O_APPEND O_CREAT O_NOFOLLOW O_NONBLOCK LOCK_EX S_ISREG S_ISDIR);
+use POSIX qw(strftime WNOHANG);
+use Time::HiRes ();
+my ($base, $sub, $code, $word, $session) = @ARGV;
+exit 1 unless defined $session && $session =~ /\A[A-Za-z0-9._-]{0,64}\z/;
+exit 1 unless $word eq "<unrecorded>" || $word =~ /\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}\z/;
+exit 1 unless $code =~ /\A[a-z_]+\z/ && $base =~ m{\A/};
+my ($name, $limit) = ("guard-denials.jsonl", 1048576);
+sub refuse_target { POSIX::_exit(1) }
+sub open_log {
+  sysopen(my $fh, $name, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or refuse_target();
+  my @st = stat($fh);
+  refuse_target() unless @st && S_ISREG($st[2]) && $st[3] == 1 && $st[4] == $> && !($st[2] & 077);
+  return ($fh, $st[7]);
+}
+my $pid = fork();
+exit 1 unless defined $pid;
+if ($pid == 0) {
+  $SIG{ALRM} = sub { POSIX::_exit(1) };
+  Time::HiRes::alarm(0.5);
+  umask 077;
+  refuse_target() unless -d $base;
+  my $dir = $base eq "/" ? "" : $base;
+  for my $part (grep { length } split(m{/}, "$sub/harness-rails")) {
+    $dir .= "/$part";
+    mkdir($dir, 0700);
+  }
+  my @folder = lstat($dir);
+  refuse_target() unless @folder && S_ISDIR($folder[2]) && $folder[4] == $> && !($folder[2] & 077);
+  chdir($dir) or refuse_target();
+  sysopen(my $lock, ".", O_RDONLY) or refuse_target();
+  my @here = stat($lock);
+  refuse_target() unless @here && $here[0] == $folder[0] && $here[1] == $folder[1];
+  flock($lock, LOCK_EX) or refuse_target();
+  my $line = "{\"timestamp\":\"" . strftime("%Y-%m-%dT%H:%M:%SZ", gmtime)
+    . "\",\"code\":\"$code\",\"word\":\"$word\",\"session\":\"$session\"}\n";
+  my ($fh, $size) = open_log();
+  if ($size + length($line) > $limit) {
+    my @old = lstat("$name.1");
+    refuse_target() if @old && !S_ISREG($old[2]);
+    rename($name, "$name.1") or refuse_target();
+    ($fh, $size) = open_log();
+  }
+  my $wrote = syswrite($fh, $line);
+  POSIX::_exit(0) if defined $wrote && $wrote == length $line;
+  truncate($fh, $size);
+  POSIX::_exit(1);
+}
+my $deadline = Time::HiRes::time() + 0.45;
+while (1) {
+  my $done = waitpid($pid, WNOHANG);
+  exit(($done == $pid && $? == 0) ? 0 : 1) if $done != 0;
+  last if Time::HiRes::time() >= $deadline;
+  Time::HiRes::sleep(0.002);
+}
+kill "KILL", $pid;
+exit 1;
+'
+
+# Sets GUARD_LOG_BASE and GUARD_LOG_SUB, whose join is the user's state folder:
+# XDG_STATE_HOME when it is absolute, else .local/state in HOME when that is
+# absolute; else returns 1 and nothing is written. bash sets HOME itself when
+# the environment has none, so only an exported HOME counts.
+GUARD_LOG_BASE=""
+GUARD_LOG_SUB=""
+guard_default_log_base() {
+  case "${XDG_STATE_HOME:-}" in
+    /*) GUARD_LOG_BASE=/; GUARD_LOG_SUB="$XDG_STATE_HOME"; return 0 ;;
+  esac
+  case "$(declare -p HOME 2>/dev/null)" in
+    'declare -x HOME="/'*) GUARD_LOG_BASE="$HOME"; GUARD_LOG_SUB=.local/state; return 0 ;;
+  esac
+  return 1
+}
+
 # Sets GUARD_LOG_CLASS for a reason code. Codes that more than one branch
@@ -398,17 +508,66 @@ guard_log_class() {
 
+# The guard log's word, the same derivation as both OMP adapters. Only the
+# first 4096 characters of the command are read. Leading spaces, tabs and LFs
+# are skipped; the head is the run of [A-Za-z0-9_./+-] that follows, and it
+# counts only when a space, tab, LF, ;, & or | ends it inside those 4096
+# characters, or the command itself ends there. The word is the head's text
+# after its last /, at most 128 characters. Anything else gives the marker: a
+# quote, backslash, $, =, redirection, comment, group or other character at or
+# right after the head, a reserved word, a trailing /, . or .., or a head that
+# starts with - or another character outside [A-Za-z0-9_]. Nothing is dequoted,
+# expanded, case-folded or normalized, and the scan never moves past the head.
+# The jq program prints only the word or the marker, never more of the input.
+# The single-quoted jq program must retain jq's own $ variables.
+# shellcheck disable=SC2016
+GUARD_LOG_WORD_FILTER='.command as $c
+| ([($c | length), 4096] | min) as $limit
+| ($c[0:$limit] | explode) as $p
+| (first(range(0; $limit) | select($p[.] != 32 and $p[.] != 9 and $p[.] != 10)) // $limit) as $start
+| (first(range($start; $limit) | select($p[.] as $x
+    | ($x >= 65 and $x <= 90) or ($x >= 97 and $x <= 122) or ($x >= 48 and $x <= 57)
+      or $x == 95 or $x == 46 or $x == 47 or $x == 43 or $x == 45 | not)) // $limit) as $end
+| if $end < ($c | length) and ($end == $limit
+      or ($p[$end] as $x | $x == 32 or $x == 9 or $x == 10 or $x == 59 or $x == 38 or $x == 124 | not))
+  then "<unrecorded>"
+  else ($c[$start:$end] | split("/") | last // "") as $base
+    | if ($base | length) > 128 then "<unrecorded>" else $base end
+  end'
+GUARD_LOG_WORD_RE='^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}$'
+
+# Prints the word for GUARD_LOG_INPUT. guard_log_append runs it only in a
+# command substitution with stderr discarded, so a fault here (a failed or
+# missing jq, an unset variable) costs only the word, never the record, the
+# decision, the output or a stderr byte.
+guard_log_word() {
+  printf '%s' "$GUARD_LOG_INPUT" | HOME=/dev/null "$JQ_BIN" -j "$GUARD_LOG_WORD_FILTER"
+}
+
 guard_log_append() { # EVENT CODE
-  local cwd=""
+  local cwd="" word="<unrecorded>" seat=""
   [ "${CLAUDE_SEAT_UNATTENDED:-}" = "1" ] && return 0
   [ -x /usr/bin/perl ] || return 0
-  # Armed only: an existing absolute SEAT_SCRATCH directory, read live at
-  # every append. There is no default location.
+  # The variables are read live at every append. An existing absolute
+  # SEAT_SCRATCH directory wins over the default log.
   case "${SEAT_SCRATCH:-}" in
-    /*) [ -d "$SEAT_SCRATCH" ] || return 0 ;;
-    *) return 0 ;;
+    /*) [ ! -d "$SEAT_SCRATCH" ] || seat="$SEAT_SCRATCH" ;;
   esac
-  guard_log_class "$2"
+  if [ -z "$seat" ]; then
+    [ "${RAILS_GUARD_LOG:-}" != off ] || return 0
+    guard_default_log_base || return 0
+  fi
   if [ -n "$GUARD_LOG_INPUT" ] && [ -n "$JQ_BIN" ]; then
-    cwd="$(printf '%s' "$GUARD_LOG_INPUT" | HOME=/dev/null "$JQ_BIN" -j '.cwd' 2>/dev/null)" || cwd=""
+    [ -z "$seat" ] || cwd="$(printf '%s' "$GUARD_LOG_INPUT" | HOME=/dev/null "$JQ_BIN" -j '.cwd' 2>/dev/null)" || cwd=""
+    word="$(guard_log_word 2>/dev/null)" || word="<unrecorded>"
+  fi
+  # The writer refuses any other value, so the marker replaces it here.
+  [[ "$word" =~ $GUARD_LOG_WORD_RE ]] || word="<unrecorded>"
+  case "$word" in
+    if|then|else|elif|fi|for|while|until|do|done|case|'esac'|in|select|function|time|coproc) word="<unrecorded>" ;;
+  esac
+  if [ -n "$seat" ]; then
+    guard_log_class "$2"
+    /usr/bin/perl -e "$GUARD_LOG_WRITER" -- "$seat" guard.log "$1" "$2" "$GUARD_LOG_CLASS" "$cwd" "$word" </dev/null >/dev/null 2>&1 || :
+  else
+    /usr/bin/perl -e "$GUARD_DEFAULT_LOG_WRITER" -- "$GUARD_LOG_BASE" "$GUARD_LOG_SUB" "$2" "$word" "$GUARD_LOG_SESSION" </dev/null >/dev/null 2>&1 || :
   fi
-  /usr/bin/perl -e "$GUARD_LOG_WRITER" -- "$SEAT_SCRATCH" guard.log "$1" "$2" "$GUARD_LOG_CLASS" "$cwd" </dev/null >/dev/null 2>&1 || :
   return 0
@@ -485,4 +644,5 @@ deny_hint() {
 # no-bypass sentence, printed by one builtin printf between the two verdict
-# flags, then the audit record and the guard log, which fork. The hints hold
-# no characters that need JSON escaping.
+# flags, then the audit record and the guard log, which fork; the guard log
+# runs with stderr discarded, so no fault of it prints. The hints hold no
+# characters that need JSON escaping.
 emit_claude_deny() {
@@ -495,3 +655,3 @@ emit_claude_deny() {
   redacted_log "$code"
-  guard_log_append deny "$code"
+  guard_log_append deny "$code" 2>/dev/null
   exit 0
@@ -4922,2 +5082,5 @@ run_adapter() {
   [ -f "$POLICY_PATH" ] || emit_claude_deny dependency_missing_engine
+  # Two output lines: the session id, only for the guard log, then the
+  # normalized input. An absent session id, or one outside its grammar, is an
+  # empty line and never a fault.
   normalized="$(HOME=/dev/null "$JQ_BIN" -cers '
@@ -4930,4 +5093,8 @@ run_adapter() {
         (.cwd | type == "string" and length > 0 and (test("[\u0000-\u0008\u000b-\u001f\u007f]") | not)))
-    ) | .[0] | {cwd:.cwd,command:.tool_input.command}
+    ) | .[0]
+    | ((.session_id | select(type == "string" and test("\\A[A-Za-z0-9._-]{1,64}\\z")))? // ""),
+      {cwd:.cwd,command:.tool_input.command}
   ' 2>/dev/null)" || emit_claude_deny adapter_input_invalid
+  GUARD_LOG_SESSION="${normalized%%$'\n'*}"
+  normalized="${normalized#*$'\n'}"
   [ -n "$normalized" ] || emit_claude_deny adapter_input_invalid
'''


def reverse_hunks():
    """Per file: (current text, baseline text) blocks, from FORWARD_DIFF.

    Hunk bodies are consumed by the line counts in their @@ headers, so a body
    line that starts with --- or +++ is never read as a file header.
    """
    files = {}
    lines = FORWARD_DIFF.splitlines(keepends=True)
    index = 0
    current = None
    while index < len(lines):
        line = lines[index]
        index += 1
        if line.startswith("+++ b/"):
            current = files.setdefault(line[len("+++ b/"):].rstrip("\n"), [])
            continue
        header = re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)
        if not header:
            continue
        old_left = int(header.group(1) or 1)
        new_left = int(header.group(2) or 1)
        new, old = [], []
        while old_left or new_left:
            body = lines[index]
            index += 1
            if body.startswith("\\"):
                continue
            if body[0] in " -":
                old.append(body[1:])
                old_left -= 1
            if body[0] in " +":
                new.append(body[1:])
                new_left -= 1
        current.append(("".join(new), "".join(old)))
    return files


# The three writers' bytes before the word was added. The rebuilt baseline
# must be exactly these bytes, so every comparison below runs against the
# real pre-word writers, and any other change to these files fails here
# rather than being carried into both sides. A later change to these files
# rebuilds FORWARD_DIFF and these pins, or retires the equivalence checks.
PRE_WORD_SHA256 = {
    ENGINE: "248f1174e2fa3533a979b12429b4d7569cd027140755a19a06aa8322836f2391",
    HISTORICAL: "e5da5dae3904d2f03029cd068f2349a0c2d26b61ec12c8f91be24298a68a90cb",
    OPTIONAL: "cb11fbdfedb0465b2f03c162767fa993eb3e5b3ea6ae3913e8cee858e098ccf4",
}


def to_baseline(relative, text):
    """The text with this change reversed; each current block must occur once."""
    for new, old in reverse_hunks()[relative]:
        assert text.count(new) == 1, f"{relative}: a word hunk does not occur exactly once; rebuild FORWARD_DIFF"
        text = text.replace(new, old, 1)
    return text


def baseline_text(relative):
    """The pre-word bytes of one writer, rebuilt and checked against its pin."""
    text = to_baseline(relative, (ROOT / relative).read_text(encoding="utf-8"))
    digest = hashlib.sha256(text.encode()).hexdigest()
    assert digest == PRE_WORD_SHA256[relative], f"{relative}: the rebuilt baseline is not the pre-word bytes ({digest})"
    return text


def test_rebuilt_baselines_are_the_pre_word_bytes():
    assert sorted(reverse_hunks()) == sorted([ENGINE, HISTORICAL, OPTIONAL])
    for relative in (ENGINE, HISTORICAL, OPTIONAL):
        current = (ROOT / relative).read_text(encoding="utf-8")
        baseline = baseline_text(relative)
        assert baseline != current
        print(f"{relative}: current sha256 {hashlib.sha256(current.encode()).hexdigest()}, "
              f"rebuilt baseline sha256 {hashlib.sha256(baseline.encode()).hexdigest()}")


# ---------------------------------------------------------------------------
# Mixed five-key and six-key logs


def test_mixed_logs_parse_and_keep_missing_distinct(tmp_path):
    home = fresh(tmp_path, "home")
    scratch = fresh(tmp_path, "scratch")
    policy = tmp_path / "deny-policy.sh"
    policy.write_text(DENY_POLICY)
    baseline = tmp_path / "baseline-guard.sh"
    baseline.write_text(baseline_text(ENGINE))
    for engine, command in ((baseline, "rm -rf /"), (ROOT / ENGINE, '"rm" -rf /'), (ROOT / ENGINE, "rm -rf /")):
        done = shell_hook(engine, policy, command, tmp_path, home, scratch)
        assert done.returncode == 0
    rows = read_records(scratch / "guard.log")
    assert [list(row) for row in rows] == [["timestamp", "event", "code", "class", "cwd"],
                                           ["timestamp", "event", "code", "class", "cwd", "word"],
                                           ["timestamp", "event", "code", "class", "cwd", "word"]]
    projection = subprocess.run(["jq", "-c", "[.event, .code, .class, .cwd, (if has(\"word\") then .word else null end)]",
                                 str(scratch / "guard.log")], capture_output=True, text=True, timeout=10)
    assert projection.returncode == 0, projection.stderr
    cwd = str(tmp_path)
    assert projection.stdout.splitlines() == [json.dumps(["deny", "unsafe_rm", "rm", cwd, None], separators=(",", ":")),
                                              json.dumps(["deny", "unsafe_rm", "rm", cwd, UNRECORDED], separators=(",", ":")),
                                              json.dumps(["deny", "unsafe_rm", "rm", cwd, "rm"], separators=(",", ":"))]


# ---------------------------------------------------------------------------
# Decision equivalence: the 21 shell suites, every guard call replayed

# Run by the suites in place of /bin/bash. Calls that do not run a guard file,
# and --policy calls (the engine seam, which never reaches the guard log),
# pass straight through. An adapter call runs on the baseline (rebuilt from
# the called file, so a suite's own edit of its copy carries over) and on the
# called file at the same time, from the same state; the caller receives the
# called file's output and exit status. A baseline that cannot be rebuilt is
# a failed row, and the call still runs on the called file.
OBSERVER = r'''
import json, os, pathlib, re, subprocess, sys, tempfile
config = json.loads(pathlib.Path(sys.argv[1]).read_text())
args = sys.argv[2:]
script_index = next((i for i, a in enumerate(args) if not a.startswith("-") and pathlib.Path(a).is_file()), None)
source = pathlib.Path(args[script_index]).read_text() if script_index is not None else ""
if "guard_log_append()" not in source:
    os.execv("/bin/bash", ["/bin/bash", *args])
def report(row):
    with open(config["report"], "a") as handle:
        handle.write(json.dumps(row) + "\n")
if "--policy" in args:
    report({"layout": "policy", "before": "-", "after": "-", "compared": False, "equal": None})
    os.execv("/bin/bash", ["/bin/bash", *args])
data = sys.stdin.buffer.read()
baseline = source
for new, old in config["hunks"]:
    if baseline.count(new) != 1:
        report({"layout": "adapter", "before": "baseline-not-rebuilt", "after": "-", "compared": False, "equal": False})
        os.execv("/bin/bash", ["/bin/bash", *args])
    baseline = baseline.replace(new, old, 1)
fd, name = tempfile.mkstemp(suffix=".sh", dir=config["scratch"])
with os.fdopen(fd, "w") as handle:
    handle.write(baseline)
os.chmod(name, os.stat(args[script_index]).st_mode & 0o777)
old_args = list(args); old_args[script_index] = name
seat = os.environ.get("SEAT_SCRATCH", "")
log = pathlib.Path(seat, "guard.log") if seat.startswith("/") and os.path.isdir(seat) else None
regular = log is not None and (not os.path.lexists(log) or (os.path.isfile(log) and not os.path.islink(log)))
old_env = dict(os.environ)
if regular:
    old_env["SEAT_SCRATCH"] = tempfile.mkdtemp(dir=config["scratch"])
start = os.path.getsize(log) if regular and log.exists() else 0
# Both runs start from this (main) thread, so each inherits this process's
# signal mask and dispositions unchanged; both get their input, then both
# are read. Their output is small, so neither blocks on a full pipe.
class Result:
    pass
def launch(argv, env):
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    try:
        process.stdin.write(data)
        process.stdin.close()
    except BrokenPipeError:
        pass
    process.stdin = None
    return process
def finish(process):
    result = Result()
    result.stdout, result.stderr = process.communicate()
    result.returncode = process.returncode
    return result
processes = [launch(["/bin/bash", *old_args], old_env), launch(["/bin/bash", *args], dict(os.environ))]
before, after = finish(processes[0]), finish(processes[1])
def records(path, offset=0):
    if path is None or not os.path.isfile(path):
        return []
    with open(path, "rb") as handle:
        handle.seek(offset)
        return [json.loads(line) for line in handle.read().splitlines()]
old_rows = records(pathlib.Path(old_env["SEAT_SCRATCH"], "guard.log")) if regular else []
new_rows = records(log, start) if regular else []
def without_word(row):
    return {key: value for key, value in row.items() if key not in ("word", "timestamp")}
# Stderr is compared without the audit line's timestamp, and with bash's own
# diagnostics naming the script and line only by placeholders: the baseline
# runs from another path, and the word's lines move every later line.
stamp = re.compile(rb"^(?:\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ|time-unavailable) ", re.M)
def stderr_text(result, script):
    text = stamp.sub(b"", result.stderr).replace(script.encode(), b"<guard>")
    return re.sub(rb"<guard>: line \d+:", b"<guard>: line N:", text)
def outcome(result):
    if not result.stdout:
        return "silent/" + str(result.returncode)
    try:
        value = json.loads(result.stdout)
        if "decision" in value:
            return value["decision"] + "/" + value["reason"] + "/" + str(result.returncode)
        output = value.get("hookSpecificOutput", {})
        code = re.search(r"reason=([a-z_]+)", output.get("permissionDecisionReason", ""))
        return output.get("permissionDecision", "json") + "/" + (code[1] if code else "") + "/" + str(result.returncode)
    except (ValueError, TypeError, AttributeError):
        return "non-json/" + str(result.returncode)
old_stderr, new_stderr = stderr_text(before, name), stderr_text(after, args[script_index])
row = {
    "layout": "adapter", "compared": True,
    "before": outcome(before), "after": outcome(after),
    "stdout": before.stdout == after.stdout,
    "stderr": old_stderr == new_stderr,
    "exit": before.returncode == after.returncode,
    "records": ([without_word(r) for r in old_rows] == [without_word(r) for r in new_rows]
                and all(list(r) == ["timestamp", "event", "code", "class", "cwd"] for r in old_rows)
                and all(list(r) == ["timestamp", "event", "code", "class", "cwd", "word"] for r in new_rows))
               if regular else None,
}
row["equal"] = row["stdout"] and row["stderr"] and row["exit"] and row["records"] is not False
if not row["stderr"]:
    row["stderr_detail"] = [old_stderr[:600].decode(errors="replace"), new_stderr[:600].decode(errors="replace")]
report(row)
sys.stdout.buffer.write(after.stdout); sys.stderr.buffer.write(after.stderr)
sys.exit(after.returncode)
'''


def shell_suites():
    tree = ast.parse((TESTS / "test_destructive_guard_suites.py").read_text(encoding="utf-8"))
    return next(ast.literal_eval(node.value) for node in tree.body
                if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "SUITES" for t in node.targets))


def table(rows, prefix):
    lines = ["fixture_id | layout | before verdict/reason/exit | after verdict/reason/exit | stdout/message equal "
             "| exit equal | stderr equal | records equal | equal"]
    for index, row in enumerate(rows):
        if not row["compared"]:
            lines.append(f"{prefix}:{index} | {row['layout']} | {row['before']} | {row['after']} | - | - | - | - "
                         f"| {'not compared (policy seam)' if row['equal'] is None else row['equal']}")
            continue
        records = "n/a" if row["records"] is None else row["records"]
        lines.append(f"{prefix}:{index} | {row['layout']} | {row['before']} | {row['after']} | {row['stdout']} "
                     f"| {row['exit']} | {row['stderr']} | {records} | {row['equal']}")
    return "\n".join(lines)


SHAPES = ("/bin/bash --noprofile", '"$GUARD_BASH" --noprofile', "ulimit -u 1; exec")

# Suites whose every guard call is a --policy call (or that run no guard at
# all): the guard log is written only in adapter mode, so they hold no
# fixture this comparison can use and are not replayed. The partition is
# checked from the suites' text below, so a suite that gains an adapter call
# must move into the replay.
POLICY_ONLY_SUITES = {
    "destructive-command-guard-cleanup-home-repo.test.sh",
    "destructive-command-guard-cleanup-worktree.test.sh",
    "destructive-command-guard-git-forms.test.sh",
    "destructive-command-guard-lane-remove.test.sh",
    "destructive-command-guard-linked-worktree.test.sh",
    "destructive-command-guard-merged-remove.test.sh",
    "destructive-command-guard-pins.test.sh",
    "destructive-command-guard-reasons.test.sh",
    "destructive-command-guard-rm-roots.test.sh",
    "destructive-command-guard-workspace-cwd.test.sh",
    "destructive-command-guard-wrappers.test.sh",
}


def adapter_call_lines(text):
    """Guard call lines (the shapes replaced below) that are not --policy calls.

    A HOME_LINE= line is text a suite compares against, never a call, and is
    left unreplaced below too. A call that passes "${policy_args[@]}" is a
    --policy call when every policy_args array in the suite starts with it.
    """
    starts = re.findall(r"policy_args=\(([^)]*)\)", text)
    policy_array = bool(starts) and all(start.split()[:1] == ["--policy"] for start in starts)
    return [line for line in text.split("\n") if any(shape in line for shape in SHAPES)
            and "--policy" not in line and not line.startswith("HOME_LINE=")
            and not (policy_array and '"${policy_args[@]}"' in line)]


def test_policy_only_suites_hold_no_adapter_call():
    suites = shell_suites()
    assert POLICY_ONLY_SUITES <= set(suites)
    for suite in suites:
        lines = adapter_call_lines((TESTS / suite).read_text(encoding="utf-8"))
        assert bool(lines) == (suite not in POLICY_ONLY_SUITES), f"{suite}: adapter call lines: {len(lines)}"


def replayed_suites():
    return [suite for suite in shell_suites() if suite not in POLICY_ONLY_SUITES]


@pytest.mark.parametrize("suite", replayed_suites())
def test_shell_suite_decisions_unchanged(suite, tmp_path):
    # The suites call the guard itself and copies they edit; the guard's own
    # rebuilt baseline must be the pre-word bytes.
    baseline_text(ENGINE)
    home = fresh(tmp_path, "home")
    observer = tmp_path / "observe.py"
    observer.write_text(OBSERVER)
    config = tmp_path / "config.json"
    report = tmp_path / "decisions.jsonl"
    config.write_text(json.dumps({"scratch": str(fresh(tmp_path, "scratch")), "report": str(report),
                                  "hunks": reverse_hunks()[ENGINE]}))
    launcher = f"{sys.executable} -I {observer} {config}"
    text = (TESTS / suite).read_text(encoding="utf-8")
    text = re.sub(r"^HERE=.*$", lambda _: "HERE=" + str(TESTS), text, flags=re.MULTILINE)
    lines = []
    for line in text.split("\n"):
        if "ulimit -u 1; exec" in line:
            line = line.replace("/bin/bash -c 'ulimit -u 1; exec", launcher + " -c 'ulimit -u 1; exec")
        elif not line.startswith("HOME_LINE="):
            line = line.replace("/bin/bash --noprofile", launcher + " --noprofile")
            line = line.replace('"$GUARD_BASH" --noprofile', launcher + " --noprofile")
        lines.append(line)
    replay = tmp_path / suite
    replay.write_text("\n".join(lines))
    done = subprocess.run(["/bin/bash", str(replay)], cwd=tmp_path, env=environment(home),
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
    rows = [json.loads(line) for line in report.read_text().splitlines()] if report.exists() else []
    print(table(rows, suite.removesuffix(".test.sh")))
    compared = [row for row in rows if row["compared"]]
    print(f"{suite}: {len(rows)} guard calls, {len(compared)} adapter calls compared, "
          f"{len(rows) - len(compared)} not compared")
    unequal = [f"{suite}:{index}" for index, row in enumerate(rows) if row["equal"] is False]
    details = [row.get("stderr_detail") for row in rows if row["equal"] is False and row.get("stderr_detail")]
    assert not unequal, ("verdict, reason, exit, stdout, stderr or record changed: " + ", ".join(unequal)
                         + "".join(f"\n  stderr before {before!r}\n  stderr after  {after!r}" for before, after in details[:3]))
    failed = [line for line in done.stdout.splitlines() if line.startswith("FAIL")]
    assert done.returncode == 0 and not failed, f"{suite}: replay failed\n" + "\n".join(failed[:20]) + done.stdout[-3000:] + done.stderr[-2000:]
    assert compared, f"{suite}: no adapter call was compared"
    assert any(line.startswith("PASS") for line in done.stdout.splitlines())


# ---------------------------------------------------------------------------
# Decision equivalence: the two OMP writers

def engine_codes(text):
    """Every deny code the shell engine can emit, read from its text."""
    codes = set()
    for pattern, prefix in ((r"policy_deny ([a-z_]+)", ""), (r"emit_claude_deny ([a-z_]+)", ""),
                            (r"DEPENDENCY_CODE=([a-z_]+)", ""), (r"LANE_REGISTRY_FAILURE=([a-z_]+)", ""),
                            (r"CLEANUP_REGISTRY_FAILURE=([a-z_]+)", ""),
                            (r"CARRIER_CLASS=\"?([a-z_]+)\"?", "removal_beside_"),
                            (r"REPOINT_CLASS=\"?([a-z_]+)\"?", "path_repointing_")):
        codes.update(prefix + match for match in re.findall(pattern, text))
    return codes


HISTORICAL_FIXTURES = r"""
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const [modulePath, base, codesJson] = process.argv.slice(1);
const codes = JSON.parse(codesJson);
const adapter = await import(pathToFileURL(modulePath).href);
const root = fs.realpathSync(base);
const worktree = path.join(root, 'worktree'), other = path.join(root, 'other');
for (const dir of [worktree, other]) fs.mkdirSync(dir, { recursive: true });
process.chdir(worktree);
let serial = 0;
function engine(body) {
  const file = path.join(root, `engine-${serial++}.sh`);
  fs.writeFileSync(file, `#!/bin/bash\n/bin/cat >/dev/null\n${body}\n`, { mode: 0o700 });
  return file;
}
const frame = (decision, reason) => `printf '%s\\n' '${JSON.stringify({ decision, reason })}'`;
const event = (command = 'rm -rf ./x', input = {}) => ({ type: 'tool_call', toolName: 'bash', toolCallId: 'fixture', input: { command, ...input } });
const fixtures = [];
for (const code of codes) fixtures.push([`H-code-${code}`, event(), {}, frame('deny', code)]);
fixtures.push(['H-allow', event(), {}, frame('allow', 'accepted')]);
fixtures.push(['H-allow-other-cwd', event('rm -rf ./x', { cwd: other }), {}, frame('allow', 'accepted')]);
fixtures.push(['H-no-opinion', event(), {}, frame('no_opinion', 'not_explicit_operation')]);
fixtures.push(['H-garbage', event(), {}, 'printf garbage']);
fixtures.push(['H-exit-1', event(), {}, 'exit 1']);
fixtures.push(['H-stderr-on-allow', event(), {}, `${frame('allow', 'accepted')}\nprintf warn >&2`]);
fixtures.push(['H-timeout', event(), { timeoutMs: 200 }, 'sleep 2']);
fixtures.push(['H-engine-missing', event(), { enginePath: path.join(root, 'absent.sh') }, null]);
fixtures.push(['H-non-bash', { type: 'tool_call', toolName: 'read', toolCallId: 'r', input: {} }, {}, frame('deny', 'unsafe_rm')]);
for (const [id, value] of [['null', null], ['scalar', 1], ['wrong-type', { ...event(), type: 'other' }], ['no-name', { type: 'tool_call' }],
  ['no-id', { ...event(), toolCallId: '' }], ['no-command', { ...event(), input: {} }], ['nonstring-command', event(1)]]) {
  fixtures.push([`H-malformed-${id}`, value, {}, frame('deny', 'unsafe_rm')]);
}
fixtures.push(['H-relative-cwd', event('rm -rf ./x', { cwd: 'relative' }), {}, frame('deny', 'unsafe_rm')]);
fixtures.push(['H-missing-cwd', event('rm -rf ./x', { cwd: path.join(root, 'absent') }), {}, frame('deny', 'unsafe_rm')]);
fixtures.push(['H-context-mismatch', event(), {}, frame('deny', 'unsafe_rm'), { cwd: other }]);
fixtures.push(['H-context-throws', event(), {}, frame('deny', 'unsafe_rm'), { get cwd() { throw new Error('x'); } }]);
fixtures.push(['H-quoted-head', event('"rm" -rf ./x'), {}, frame('deny', 'unsafe_rm')]);
fixtures.push(['H-home-fallback', event(), { fallback: true }, frame('deny', 'unsafe_rm')]);
fixtures.push(['H-unattended', event(), { unattended: true }, frame('deny', 'unsafe_rm')]);
const out = [];
for (const [id, value, options, body, ctx = {}] of fixtures) {
  const scratch = fs.mkdtempSync(path.join(root, 'scratch-')), home = fs.mkdtempSync(path.join(root, 'home-'));
  const env = { HOME: home, PATH: process.env.PATH, LC_ALL: 'C', SEAT_SCRATCH: options.fallback ? path.join(scratch, 'absent') : scratch };
  if (options.unattended) env.CLAUDE_SEAT_UNATTENDED = '1';
  const enginePath = options.enginePath ?? engine(body);
  const callback = (() => { let cb; adapter.createDestructiveCommandGuardHook({ env, enginePath, timeoutMs: options.timeoutMs ?? 4000 })({ on(n, f) { cb = f; } }); return cb; })();
  let reads = 0;
  if (value && typeof value === 'object' && value.input && typeof value.input === 'object' && 'command' in value.input) {
    const command = value.input.command;
    value.input = { ...value.input };
    Object.defineProperty(value.input, 'command', { enumerable: true, get() { reads++; return command; } });
  }
  let result, threw = null;
  try { result = await callback(value, ctx); } catch (error) { threw = String(error?.message); }
  const logs = [path.join(scratch, 'guard.log'), path.join(home, '.local/state/guard/guard.jsonl')];
  const rows = logs.flatMap(file => fs.existsSync(file) ? fs.readFileSync(file, 'utf8').trim().split('\n').filter(Boolean).map(JSON.parse) : []);
  // Each side runs under its own folder; name that folder <root> in records.
  const local = ({ timestamp, word, ...rest }) => [Object.keys(rest), { ...rest, cwd: String(rest.cwd).split(root).join('<root>') }, word ?? null];
  out.push([id, result === undefined ? null : result, threw, reads, rows.map(local), rows.map(row => Object.keys(row))]);
}
process.stdout.write(JSON.stringify(out));
"""


def historical_rows(module, tmp_path, codes):
    done = subprocess.run([node(), "--input-type=module", "-e", HISTORICAL_FIXTURES, str(module), str(tmp_path), json.dumps(sorted(codes))],
                          env=environment(fresh(tmp_path, "home-root")), cwd=tmp_path, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout)


def test_historical_decisions_unchanged(tmp_path):
    engine_text = (ROOT / ENGINE).read_text(encoding="utf-8")
    codes = engine_codes(engine_text) | {"some_future_code"}
    # The historical module's hint table names ledger_capture, a code this
    # engine does not emit; its denial message is unchanged for every code
    # the engine can emit. If the engine starts to emit it, that message
    # changes and this test must fail.
    assert "ledger_capture" not in engine_codes(engine_text), "the engine emits ledger_capture; its OMP message changed"
    assert "ledger_capture" not in engine_text, "the engine names ledger_capture; its OMP message changed"
    current = ROOT / HISTORICAL
    baseline = fresh(tmp_path, "baseline") / "destructive-command-guard.omp-hook.mjs"
    baseline.write_text(baseline_text(HISTORICAL))
    before = historical_rows(baseline, fresh(tmp_path, "before"), codes)
    after = historical_rows(current, fresh(tmp_path, "after"), codes)
    assert [row[0] for row in before] == [row[0] for row in after]
    lines = ["fixture_id | before result | after result | getter reads equal | records equal | equal"]
    unequal = []
    for old, new in zip(before, after):
        fixture = old[0]
        same_result = old[1] == new[1] and old[2] == new[2]
        same_reads = old[3] == new[3]
        old_records = [(keys, rest) for keys, rest, _ in old[4]]
        new_records = [(keys, rest) for keys, rest, _ in new[4]]
        same_records = (old_records == new_records
                        and all(keys == ["timestamp", "event", "code", "class", "cwd"] for keys in old[5])
                        and all(keys == ["timestamp", "event", "code", "class", "cwd", "word"] for keys in new[5]))
        equal = same_result and same_reads and same_records
        brief = lambda row: "error" if row[2] else ("no_opinion" if row[1] is None else
                                                     f"block={row[1].get('block')}/" + (re.search(r"reason=([a-z_]+)", row[1].get("reason", "")) or [None, ""])[1])
        lines.append(f"{fixture} | {brief(old)} | {brief(new)} | {same_reads} | {same_records} | {equal}")
        if not equal:
            unequal.append(fixture)
    print("\n".join(lines))
    assert not unequal, "historical OMP decision, message, getter reads or record changed: " + ", ".join(unequal)


OPTIONAL_FIXTURES = r"""
import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const [tree, base] = process.argv.slice(1);
const relative = 'plugins/rails/adapters/omp/destructive-command-guard.mjs';
const engineRelative = 'plugins/rails/hooks/destructive-command-guard.sh';
const root = fs.realpathSync(base);
const work = path.join(root, 'work'), other = path.join(root, 'other');
for (const dir of [work, other]) fs.mkdirSync(dir, { recursive: true });
process.chdir(work);
let serial = 0;
function layout(engine) {
  const dir = path.join(root, `layout-${serial++}`);
  const a = path.join(dir, relative), e = path.join(dir, engineRelative);
  fs.mkdirSync(path.dirname(a), { recursive: true }); fs.mkdirSync(path.dirname(e), { recursive: true });
  fs.writeFileSync(a, fs.readFileSync(path.join(tree, relative)), { mode: 0o644 });
  if (engine === 'pinned') fs.writeFileSync(e, fs.readFileSync(path.join(tree, engineRelative)), { mode: 0o644 });
  if (engine === 'wrong') fs.writeFileSync(e, 'not the pinned policy', { mode: 0o644 });
  return a;
}
const event = (command, input = {}) => ({ type: 'tool_call', toolName: 'bash', toolCallId: 'fixture', input: { command, ...input } });
const controls = [1, 8, 11, 12, 13, 27, 127];
const fixtures = [
  ['O-unsafe-rm', 'pinned', event('rm -rf /')],
  ['O-worktree-rm', 'pinned', event('rm -rf .')],
  ['O-harmless', 'pinned', event('printf x')],
  ['O-eval-carrier', 'pinned', event("eval 'rm -r ./victim'")],
  ['O-shell-carrier', 'pinned', event("bash -c 'rm -r ./victim'")],
  ['O-hidden-separator', 'pinned', event("jq '.a | .b' f.json > out.json && rm -rf build")],
  ['O-grep-carrier', 'pinned', event("grep -nE 'unlink|rm' src/x.sh")],
  ['O-oversized', 'pinned', event('x'.repeat(6001))],
  ['O-empty', 'pinned', event('')],
  ...controls.map(value => [`O-control-${value}`, 'pinned', event('printf a' + String.fromCharCode(value) + 'b')]),
  ['O-quoted-head', 'pinned', event('"rm" -rf /')],
  ['O-null', 'pinned', null],
  ['O-no-command', 'pinned', { ...event('x'), input: {} }],
  ['O-non-bash', 'pinned', { type: 'tool_call', toolName: 'read', toolCallId: 'r', input: {} }],
  ['O-relative-cwd', 'pinned', event('rm -rf /', { cwd: 'relative' })],
  ['O-other-cwd', 'pinned', event('rm -rf /', { cwd: other })],
  ['O-context-mismatch', 'pinned', event('rm -rf /'), { cwd: other }],
  ['O-dependency-missing', 'none', event('rm -rf /')],
  ['O-dependency-incompatible', 'wrong', event('rm -rf /')],
  ['O-unattended', 'pinned', event('rm -rf /'), {}, true],
];
const out = [];
for (const [id, engine, value, context = {}, unattended = false] of fixtures) {
  const scratch = fs.mkdtempSync(path.join(root, 'scratch-'));
  process.env.SEAT_SCRATCH = scratch;
  if (unattended) process.env.CLAUDE_SEAT_UNATTENDED = '1'; else delete process.env.CLAUDE_SEAT_UNATTENDED;
  let invoke;
  (await import(pathToFileURL(layout(engine)).href)).default({ on(n, f) { invoke = f; } });
  let reads = 0;
  if (value?.input && 'command' in value.input) {
    const command = value.input.command;
    value.input = { ...value.input };
    Object.defineProperty(value.input, 'command', { enumerable: true, get() { reads++; return command; } });
  }
  let result, threw = null;
  try { result = await invoke(value, context); } catch (error) { threw = String(error?.message); }
  const log = path.join(scratch, 'guard.log');
  const rows = fs.existsSync(log) ? fs.readFileSync(log, 'utf8').trim().split('\n').filter(Boolean).map(JSON.parse) : [];
  // Each side runs under its own folder; name that folder <root> in records.
  const local = ({ timestamp, word, ...rest }) => [Object.keys(rest), { ...rest, cwd: String(rest.cwd).split(root).join('<root>') }, word ?? null];
  out.push([id, result === undefined ? null : result, threw, reads, rows.map(local), rows.map(row => Object.keys(row))]);
}
process.stdout.write(JSON.stringify(out));
"""


def optional_rows(tree, tmp_path):
    done = subprocess.run([node(), "--input-type=module", "-e", OPTIONAL_FIXTURES, str(tree), str(tmp_path)],
                          env=environment(fresh(tmp_path, "home-root")), cwd=tmp_path, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-4000:]
    return json.loads(done.stdout)


def test_optional_decisions_unchanged(tmp_path):
    engine_text = baseline_text(ENGINE)
    adapter_text = baseline_text(OPTIONAL)
    # Each side's adapter pins its own side's engine, so a pin mismatch never
    # masquerades as a decision.
    assert f"const ENGINE_SHA256 = '{hashlib.sha256(engine_text.encode()).hexdigest()}';" in adapter_text
    assert f"const ENGINE_SHA256 = '{hashlib.sha256((ROOT / ENGINE).read_bytes()).hexdigest()}';" in (ROOT / OPTIONAL).read_text(encoding="utf-8")
    trees = {}
    for name, engine_bytes, adapter_bytes in (("baseline", engine_text.encode(), adapter_text.encode()),
                                              ("current", (ROOT / ENGINE).read_bytes(), (ROOT / OPTIONAL).read_bytes())):
        tree = fresh(tmp_path, f"tree-{name}")
        for relative, data in ((ENGINE, engine_bytes), (OPTIONAL, adapter_bytes)):
            (tree / relative).parent.mkdir(parents=True, exist_ok=True)
            (tree / relative).write_bytes(data)
        trees[name] = tree
    before = optional_rows(trees["baseline"], fresh(tmp_path, "before"))
    after = optional_rows(trees["current"], fresh(tmp_path, "after"))
    assert [row[0] for row in before] == [row[0] for row in after]
    lines = ["fixture_id | before result | after result | getter reads equal | records equal | equal"]
    unequal = []
    for old, new in zip(before, after):
        same_result = old[1] == new[1] and old[2] == new[2]
        same_reads = old[3] == new[3]
        same_records = ([(k, r) for k, r, _ in old[4]] == [(k, r) for k, r, _ in new[4]]
                        and all(keys == ["timestamp", "event", "code", "class", "cwd"] for keys in old[5])
                        and all(keys == ["timestamp", "event", "code", "class", "cwd", "word"] for keys in new[5]))
        equal = same_result and same_reads and same_records
        brief = lambda row: "error" if row[2] else ("no_opinion" if row[1] is None else
                                                     "block/" + (re.search(r"reason=([a-z_]+)", row[1].get("reason", "")) or [None, ""])[1])
        lines.append(f"{old[0]} | {brief(old)} | {brief(new)} | {same_reads} | {same_records} | {equal}")
        if not equal:
            unequal.append(old[0])
    print("\n".join(lines))
    assert not unequal, "optional OMP decision, message, getter reads or record changed: " + ", ".join(unequal)
