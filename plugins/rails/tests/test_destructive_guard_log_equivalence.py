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
  current bytes by reversing FORWARD_DIFF, the changes that added the word,
  then the default log, then the detail of a refused worktree removal, then the
  rebuildable files a registered cleanup removal allows, then the plain read
  list, then the reading of an expansion as one word, then the chain_read field
  of a hidden_separator line, and must
  hash to its PRE_WORD_SHA256 pin, the bytes before all seven. The
  runs here leave CLEANUP_ITEMS_REGISTRY unset or refuse no worktree removal
  under it, so the third and fourth show in none of them;
  test_destructive_guard_removal_detail.py and
  test_destructive_guard_cleanup_kinds.py cover them. The plain read list shows
  in exactly one command, PLAIN_READ, which both sides are expected to judge
  differently: the baseline denies it and the current bytes are silent. Every
  other command must match. No replayed suite
  holds a command the sixth decides; test_destructive_guard_expansions.py
  covers it. The seventh is one more key on that one reason's lines, which the
  replay takes out; test_destructive_guard_chain_read.py covers it. Every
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

# The one command of the replayed suites and the OMP fixtures that the plain read
# list makes silent; test_destructive_guard_plain_reads.py covers the list.
PLAIN_READ = "grep -nE 'unlink|rm' src/x.sh"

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
index d146ec3..360606c 100644
--- a/plugins/rails/adapters/omp/destructive-command-guard.mjs
+++ b/plugins/rails/adapters/omp/destructive-command-guard.mjs
@@ -11,3 +11,3 @@ import { fileURLToPath } from 'node:url';
 const ENGINE = fileURLToPath(new URL('../../hooks/destructive-command-guard.sh', import.meta.url));
-const ENGINE_SHA256 = '248f1174e2fa3533a979b12429b4d7569cd027140755a19a06aa8322836f2391';
+const ENGINE_SHA256 = '1db862a4c13c6da9730a5244e1c5a494a96ae38b884c975f9a667f4aad9a1a38';
 const CWD_KEYS = new Set(['cwd', 'workingDirectory', 'working_directory', 'dir']);
@@ -29,4 +29,26 @@ const HINTS = {
 };
-function denial(code) {
-  return { block: true, reason: `Destructive command guard denied the command (reason=${code}): ${Object.hasOwn(HINTS, code) ? HINTS[code] : 'see the reason code'}.` };
+// The checks the policy can name for a refused worktree removal, a closed list
+// with the same sentences as the shell adapter's check_sentence.
+const CHECKS = {
+  not_whole_command: 'run the six-word removal as the whole command, with every word, paths included, spelled plainly',
+  path_not_literal: 'spell both paths as the registry records them, with no symlink',
+  registry_untrusted: 'the cleanup registry file could not be trusted or read',
+  no_registry_row: 'no cleanup row is registered for this worktree',
+  other_seat: 'the cleanup row for this worktree belongs to another seat',
+  cwd_inside: 'the tree to remove is the repository itself, or the command runs inside it',
+  locked: 'the worktree is locked',
+  gitdir_mismatch: "the worktree's git pointers do not match this repository",
+  tracked_change: 'tracked files differ from HEAD or are hidden from status',
+  nested_repository: 'the tree holds a repository-shaped marker: a .git below its top folder, a name such as HEAD or refs inside a Python cache, or the files of a repository inside a build folder',
+  untracked_file: 'the tree holds an untracked file',
+  head_not_on_a_branch: 'the checked-out commit is not the tip of a local branch and no remote branch keeps it, or the tree holds bisect or per-worktree refs',
+  ignored_path: 'an ignored file that is not of a kind the guard counts as rebuildable is present; git status --ignored lists it',
+  unnamed: 'no single check is named',
+};
+// refused is what refusal() read below, or undefined.
+function refusedBy(refused) {
+  return refused ? `. Refused by check ${refused.name}: ${CHECKS[refused.name]}` : '';
+}
+function denial(code, refused) {
+  return { block: true, reason: `Destructive command guard denied the command (reason=${code}): ${Object.hasOwn(HINTS, code) ? HINTS[code] : 'see the reason code'}${refusedBy(refused)}.` };
 }
@@ -39,4 +61,37 @@ function logClass(code) {
 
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
@@ -46,5 +101,8 @@ use POSIX qw(strftime WNOHANG);
 use Time::HiRes ();
-my ($base, $code, $class, $cwd) = @ARGV;
+my ($base, $code, $class, $cwd, $word, $detail) = @ARGV;
+$detail = "" unless defined $detail;
+exit 1 unless $detail =~ /\A[a-z_]{0,32}\z/;
 exit 1 unless defined $cwd && $base =~ m{\A/} && -d $base;
 exit 1 unless $code =~ /\A[a-z_]{1,64}\z/ && $class =~ /\A(?:git-worktree-remove|rm|redirect|other)\z/;
+exit 1 unless defined $word && ($word eq "<unrecorded>" || $word =~ /\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}\z/);
 my %short = ("\x08" => "\\b", "\t" => "\\t", "\n" => "\\n", "\x0c" => "\\f", "\r" => "\\r");
@@ -64,3 +122,5 @@ if ($pid == 0) {
     . ",\"event\":\"deny\",\"code\":" . json_string($code)
-    . ",\"class\":" . json_string($class) . ",\"cwd\":" . json_string($cwd) . "}\n";
+    . ",\"class\":" . json_string($class) . ",\"cwd\":" . json_string($cwd)
+    . ",\"word\":" . json_string($word)
+    . ($detail eq "" ? "" : ",\"detail\":" . json_string($detail)) . "}\n";
   sysopen(my $fh, "$base/guard.log", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or POSIX::_exit(1);
@@ -81,2 +141,68 @@ exit 1;
 `;
+const DEFAULT_WRITER = String.raw`
+use strict;
+use Fcntl qw(O_RDONLY O_WRONLY O_APPEND O_CREAT O_NOFOLLOW O_NONBLOCK LOCK_EX S_ISREG S_ISDIR);
+use POSIX qw(strftime WNOHANG);
+use Time::HiRes ();
+my ($base, $sub, $code, $word, $session, $detail, $chain) = @ARGV;
+$chain = "" unless defined $chain;
+exit 1 unless $chain eq "" || ($chain =~ /\A(?:yes|no)\z/ && $code eq "hidden_separator");
+$detail = "" unless defined $detail;
+exit 1 unless $detail =~ /\A[a-z_]{0,32}\z/;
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
+    . "\",\"code\":\"$code\",\"word\":\"$word\",\"session\":\"$session\""
+    . ($detail eq "" ? "" : ",\"detail\":\"$detail\"")
+    . ($chain eq "" ? "" : ",\"chain_read\":\"$chain\"") . "}\n";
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
 
@@ -142,8 +268,27 @@ function childRun(executable, args, options, input, budget, complete) {
 }
-async function appendLog(code, cwd) {
+function absolute(value) { return typeof value === 'string' && value.startsWith('/') && !value.includes('\0'); }
+function seatScratch(value) {
+  try { return absolute(value) && fs.statSync(value).isDirectory(); } catch { return false; }
+}
+// The writer and its arguments. SEAT_SCRATCH wins; otherwise the default log
+// under XDG_STATE_HOME, else HOME/.local/state, unless RAILS_GUARD_LOG is off.
+// An OMP tool call carries no session id, so that field is empty. A refused
+// worktree removal adds the name of its failed check.
+function logTarget(code, cwd, word, refused) {
+  const { SEAT_SCRATCH: scratch, RAILS_GUARD_LOG: setting, XDG_STATE_HOME: state, HOME: home } = process.env;
+  const detail = refused ? [refused.name] : [];
+  if (seatScratch(scratch)) return [WRITER, '--', scratch, code, logClass(code), cwd, word, ...detail];
+  if (setting === 'off') return null;
+  if (absolute(state)) return [DEFAULT_WRITER, '--', '/', state, code, word, '', ...detail];
+  if (absolute(home)) return [DEFAULT_WRITER, '--', home, '.local/state', code, word, '', ...detail];
+  return null;
+}
+async function appendLog(code, cwd, command, refused) {
   try {
     if (process.env.CLAUDE_SEAT_UNATTENDED === '1') return;
-    const scratch = process.env.SEAT_SCRATCH;
-    if (typeof scratch !== 'string' || !scratch.startsWith('/') || scratch.includes('\0') || !fs.statSync(scratch).isDirectory()) return;
-    await childRun('/usr/bin/perl', ['-e', WRITER, '--', scratch, code, logClass(code), cwd],
+    let word = UNRECORDED;
+    try { word = logWord(command); } catch { /* A recovery fault keeps the record, with the marker. */ }
+    const target = logTarget(code, cwd, word, refused);
+    if (!target) return;
+    await childRun('/usr/bin/perl', ['-e', ...target],
       { env: {}, detached: true, shell: false, stdio: ['pipe', 'pipe', 'pipe'] }, '', 500, () => undefined);
@@ -151,5 +296,5 @@ async function appendLog(code, cwd) {
 }
-async function blocked(code, cwd) {
-  await appendLog(code, cwd);
-  return denial(code);
+async function blocked(code, cwd, command, refused) {
+  await appendLog(code, cwd, command, refused);
+  return denial(code, refused);
 }
@@ -205,4 +350,14 @@ function dependency() {
 const VERDICT = /^[ \t]*\{[ \t]*(?:"decision"[ \t]*:[ \t]*"(no_opinion|deny)"[ \t]*,[ \t]*"reason"[ \t]*:[ \t]*"([a-z_]{1,64})"|"reason"[ \t]*:[ \t]*"([a-z_]{1,64})"[ \t]*,[ \t]*"decision"[ \t]*:[ \t]*"(no_opinion|deny)")[ \t]*\}[ \t]*(?:\n)?(?![\s\S])/;
+// The one longer verdict: a refused worktree removal with the name of the
+// failed check. The policy prints these three keys, in this order, and no other.
+const DETAILED = /^[ \t]*\{[ \t]*"decision"[ \t]*:[ \t]*"deny"[ \t]*,[ \t]*"reason"[ \t]*:[ \t]*"(unsafe_worktree_remove)"[ \t]*,[ \t]*"detail"[ \t]*:[ \t]*"([a-z_]{1,32})"[ \t]*\}[ \t]*(?:\n)?(?![\s\S])/;
+function refusal(report) {
+  if (report.fault) return undefined;
+  const match = DETAILED.exec(report.stdout.toString('utf8'));
+  return match && Object.hasOwn(CHECKS, match[2]) ? { code: match[1], name: match[2] } : undefined;
+}
 function verdict(report) {
   if (report.fault) return report.fault;
+  const refused = refusal(report);
+  if (refused) return refused.code;
   const match = VERDICT.exec(report.stdout.toString('utf8'));
@@ -222,18 +377,20 @@ export default function register(pi) {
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
@@ -242,5 +399,5 @@ export default function register(pi) {
       const metadataCode = metadata(event, session, input, snapshots) || metadata(context, session, input, snapshots);
-      if (metadataCode) return await blocked(metadataCode, logCwd);
+      if (metadataCode) return await blocked(metadataCode, logCwd, command);
       const dependencyCode = dependency();
-      if (dependencyCode) return await blocked(dependencyCode, logCwd);
+      if (dependencyCode) return await blocked(dependencyCode, logCwd, command);
       return await childRun('/bin/bash', ['--noprofile', '--norc', '-p', ENGINE, '--policy'],
@@ -249,5 +406,5 @@ export default function register(pi) {
           const code = verdict(report);
-          return code ? blocked(code, logCwd) : undefined;
+          return code ? blocked(code, logCwd, command, refusal(report)) : undefined;
         });
-    } catch { return await blocked('adapter_input_invalid', logCwd); }
+    } catch { return await blocked('adapter_input_invalid', logCwd, command); }
   });
diff --git a/plugins/rails/hooks/destructive-command-guard.omp-hook.mjs b/plugins/rails/hooks/destructive-command-guard.omp-hook.mjs
index b772763..c5927b1 100644
--- a/plugins/rails/hooks/destructive-command-guard.omp-hook.mjs
+++ b/plugins/rails/hooks/destructive-command-guard.omp-hook.mjs
@@ -102,2 +102,3 @@ const HINT_GROUPS = [
   [["engine_failed", "engine_output_invalid", "engine_stderr_on_allow"], "the guard's engine failed; retry once and report the code if it repeats"],
+  [["ledger_capture"], "the ledger capture verb belongs to the harness hooks, not to an agent Bash call"],
 ];
@@ -108,2 +109,21 @@ const DEFAULT_HINT = "see the reason code";
 
+// The checks the engine can name for a refused worktree removal: a closed list
+// with the same sentences as the Claude adapter's check_sentence.
+export const CHECK_SENTENCES = Object.freeze({
+  not_whole_command: "run the six-word removal as the whole command, with every word, paths included, spelled plainly",
+  path_not_literal: "spell both paths as the registry records them, with no symlink",
+  registry_untrusted: "the cleanup registry file could not be trusted or read",
+  no_registry_row: "no cleanup row is registered for this worktree",
+  other_seat: "the cleanup row for this worktree belongs to another seat",
+  cwd_inside: "the tree to remove is the repository itself, or the command runs inside it",
+  locked: "the worktree is locked",
+  gitdir_mismatch: "the worktree's git pointers do not match this repository",
+  tracked_change: "tracked files differ from HEAD or are hidden from status",
+  nested_repository: "the tree holds a repository-shaped marker: a .git below its top folder, a name such as HEAD or refs inside a Python cache, or the files of a repository inside a build folder",
+  untracked_file: "the tree holds an untracked file",
+  head_not_on_a_branch: "the checked-out commit is not the tip of a local branch and no remote branch keeps it, or the tree holds bisect or per-worktree refs",
+  ignored_path: "an ignored file that is not of a kind the guard counts as rebuildable is present; git status --ignored lists it",
+  unnamed: "no single check is named",
+});
+
 const CWD_LIKE_KEYS = new Set(["cwd", "workingDirectory", "working_directory", "dir"]);
@@ -132,12 +152,29 @@ function hasExactKeys(value, expected) {
 
-/** The denial text for a reason code: a fixed template plus the code's hint. */
-export function denyReason(code) {
+/**
+ * The name of the failed check in a deny for unsafe_worktree_remove, or null
+ * when the verdict is not exactly decision, reason and a detail from the list.
+ */
+function readRefusal(parsed) {
+  if (!hasExactKeys(parsed, ["decision", "reason", "detail"])) return null;
+  if (parsed.decision !== "deny" || parsed.reason !== "unsafe_worktree_remove") return null;
+  const name = parsed.detail;
+  return typeof name === "string" && Object.prototype.hasOwnProperty.call(CHECK_SENTENCES, name) ? name : null;
+}
+
+/**
+ * The denial text for a reason code: a fixed template plus the code's hint,
+ * and the failed check when the engine named one.
+ */
+export function denyReason(code, refused = null) {
   const named = typeof code === "string" && REASON.test(code) ? code : "engine_output_invalid";
   const hint = Object.prototype.hasOwnProperty.call(DENY_HINTS, named) ? DENY_HINTS[named] : DEFAULT_HINT;
-  return `Destructive command guard denied the command (reason=${named}): ${hint}.`;
+  const check = refused === null ? "" : `. Refused by check ${refused}: ${CHECK_SENTENCES[refused]}`;
+  return `Destructive command guard denied the command (reason=${named}): ${hint}${check}.`;
 }
 
-function deny(code) {
+function deny(code, refused = null) {
   const named = typeof code === "string" && REASON.test(code) ? code : "engine_output_invalid";
-  return { decision: "deny", reason: denyReason(named), code: named };
+  const denial = { decision: "deny", reason: denyReason(named, refused), code: named };
+  if (refused !== null) denial.detail = refused;
+  return denial;
 }
@@ -165,4 +202,29 @@ export function guardLogClass(code) {
 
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
+// Arguments: SCRATCH HOME EVENT CODE CLASS CWD WORD [DETAIL].
 // The writer forks: the child picks the target, creates missing folders 0700,
@@ -179,3 +241,5 @@ use POSIX qw(strftime WNOHANG);
 use Time::HiRes ();
-my ($scratch, $home, $event, $code, $class, $cwd) = @ARGV;
+my ($scratch, $home, $event, $code, $class, $cwd, $word, $detail) = @ARGV;
+$detail = "" unless defined $detail;
+exit 1 unless $detail =~ /\A[a-z_]{0,32}\z/;
 exit 1 unless defined $cwd;
@@ -214,3 +278,5 @@ if ($pid == 0) {
     . ",\"class\":" . json_string($class)
-    . ",\"cwd\":" . json_string($cwd) . "}\n";
+    . ",\"cwd\":" . json_string($cwd)
+    . ",\"word\":" . json_string($word)
+    . ($detail eq "" ? "" : ",\"detail\":" . json_string($detail)) . "}\n";
   sysopen(my $fh, "$dir/$name", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or POSIX::_exit(1);
@@ -237,9 +303,11 @@ export const GUARD_LOG_TIMEOUT_MS = 500;
 /**
- * The persistent guard log, the same record the Claude adapter writes. In an
- * attended session (CLAUDE_SEAT_UNATTENDED is not "1") a denial appends one
- * JSON line with exactly the keys timestamp, event, code, class, cwd to
+ * The persistent guard log adds the outer executable basename or <unrecorded>
+ * to the Claude adapter's fields. In an attended session
+ * (CLAUDE_SEAT_UNATTENDED is not "1") a denial appends one
+ * JSON line with exactly the keys timestamp, event, code, class, cwd, word
+ * (and detail, the failed check's name, when the engine named one) to
  * $SEAT_SCRATCH/guard.log when SEAT_SCRATCH is an existing absolute directory,
  * else to $HOME/.local/state/guard/guard.jsonl (missing folders created 0700,
- * the file 0600). The line never holds the command or any argument text. The
- * file is opened no-follow and non-blocking and written only when it is a
+ * the file 0600). The line never holds argument text. The file is opened
+ * no-follow and non-blocking and written only when it is a
  * regular file. Every failure is swallowed: the log never changes a decision.
@@ -258,3 +326,3 @@ export const GUARD_LOG_TIMEOUT_MS = 500;
  */
-export function appendGuardLog(env, event, code, cwd, { perlPath = GUARD_LOG_PERL } = {}) {
+export function appendGuardLog(env, event, code, cwd, { perlPath = GUARD_LOG_PERL, word = UNRECORDED, detail = "" } = {}) {
   try {
@@ -269,5 +337,7 @@ export function appendGuardLog(env, event, code, cwd, { perlPath = GUARD_LOG_PER
     if (logCwd.includes("\0")) return;
+    // Direct callers also get the marker for anything but a safe basename.
+    if (typeof word !== "string" || !BASENAME.test(word) || RESERVED_HEADS.has(word)) word = UNRECORDED;
     const result = spawnSync(
       perlPath,
-      ["-e", GUARD_LOG_WRITER, "--", scratch, home, event, code, guardLogClass(code), logCwd],
+      ["-e", GUARD_LOG_WRITER, "--", scratch, home, event, code, guardLogClass(code), logCwd, word, ...(detail ? [detail] : [])],
       {
@@ -388,13 +458,10 @@ function readInputCwd(input) {
 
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
@@ -445,2 +512,4 @@ export function runDestructiveCommandPolicy(
   }
+  const refused = readRefusal(parsed);
+  if (refused !== null) return deny(parsed.reason, refused);
   if (
@@ -477,3 +546,2 @@ export function createDestructiveCommandGuardHook({
 } = {}) {
-  const logOptions = { perlPath: guardLogPerl };
   return function destructiveCommandGuardHook(pi) {
@@ -484,4 +552,14 @@ export function createDestructiveCommandGuardHook({
       let logCwd = "";
+      let command;
+      const logDeny = (code, detail = "") => {
+        let word = UNRECORDED;
+        try {
+          word = guardLogWord(command);
+        } catch {
+          // Missing metadata must not cost the record or change the decision.
+        }
+        appendGuardLog(env, "deny", code, logCwd, { perlPath: guardLogPerl, word, detail });
+      };
       const block = (code) => {
-        appendGuardLog(env, "deny", code, logCwd, logOptions);
+        logDeny(code);
         return { block: true, reason: denyReason(code) };
@@ -489,5 +567,5 @@ export function createDestructiveCommandGuardHook({
       try {
-        const classification = classifyToolCall(event);
-        if (classification === "non_bash") return;
-        if (classification === "malformed") return block("adapter_input_invalid");
+        command = readToolCommand(event);
+        if (command === undefined) return;
+        if (command === null) return block("adapter_input_invalid");
 
@@ -517,4 +595,6 @@ export function createDestructiveCommandGuardHook({
 
+        // A getter can return a different value from the classification read.
+        command = event.input.command;
         const result = runDestructiveCommandPolicy(
-          event.input.command,
+          command,
           judgedCwd,
@@ -530,3 +610,3 @@ export function createDestructiveCommandGuardHook({
         if (result.decision === "no_opinion") return;
-        appendGuardLog(env, "deny", result.code, judgedCwd, logOptions);
+        logDeny(result.code, result.detail);
         return { block: true, reason: result.reason };
diff --git a/plugins/rails/hooks/destructive-command-guard.sh b/plugins/rails/hooks/destructive-command-guard.sh
index b27bc2a..168053c 100644
--- a/plugins/rails/hooks/destructive-command-guard.sh
+++ b/plugins/rails/hooks/destructive-command-guard.sh
@@ -29,5 +29,12 @@
 # backslash or as a line continuation denies as hidden_separator
-# (run_policy), so a wrong quote state can only split a command too much,
-# never too little. The redirection operators >&, &>, >|, <& and <| are not
-# separators. A separator inside a $( ) span or a heredoc body is not
+# (judge_reading). The one exception is a command that is, as a whole, one
+# plain read from the exact list at plain_read_command: it gets no opinion.
+# Rule G covers only text the segmenter did not split. A
+# command that holds a ${ } or $[ ] whose text has a quote, a blank or a
+# separator, or a $'...' with an escaped ' in it, is therefore judged again
+# with each of those read whole, as bash and as zsh read it
+# (mask_expansions); a deny in any reading denies the
+# command, and a later reading never lifts one. The redirection operators
+# >&, &>, >|, <& and <| are not separators. A separator inside a $( ) span or
+# a heredoc body is not
 # flagged; that is safe only because $(, backticks, <( or >( and << are
@@ -52,4 +59,7 @@
 # worktree remove TARGET` form for a clean linked tree registered to this seat
-# whose only ignored files are Python caches, or a linked tree strictly below a
-# temp root that no registry row names. Every other removal is denied, and the
+# whose only ignored files are of the rebuildable kinds (Python and ruff
+# caches, a .mut folder holding only its .gitignore, files below node_modules,
+# dist, .astro or .next, next-env.d.ts and *.tsbuildinfo; see
+# CLEANUP_KINDS_PROGRAM), or a linked tree strictly below a temp root that no
+# registry row names. Every other removal is denied, and the
 # person runs it by hand outside Claude Code. The lane and cleanup registries
@@ -258,5 +268,7 @@ TIMEOUT_SECONDS=8
 ARG_ERROR=0
-# The adapter's normalized input, kept only so a denial can name its cwd in
-# the persistent guard log; empty until the input is normalized.
+# The adapter's normalized input and the hook input's session id, kept only so
+# a denial can name its cwd, its outer command word and its session in the
+# persistent guard log; empty until the input is normalized.
 GUARD_LOG_INPUT=""
+GUARD_LOG_SESSION=""
 
@@ -287,5 +299,28 @@ emit_policy() {
 
+# The name of the check that refused a worktree removal, always one of the fixed
+# names check_sentence lists. It is text for a person: it is set only where a
+# check has already failed, it is read only to print, and no decision reads it.
+# It never holds a path or a file name: a repository chooses those, and a denial
+# is read by a model. The first name set stands until judge_worktree_segment
+# clears it for the next segment. A failure that sets no name prints as unnamed;
+# a check whose own helper failed (a git call, a find) is one of those, because
+# the state it asks about is not known. A git pointer that does not resolve is a
+# gitdir_mismatch.
+REMOVE_DETAIL=""
+name_failed_check() { # NAME
+  REMOVE_DETAIL="${REMOVE_DETAIL:-$1}"
+}
+
+# While the cleanup registry is armed, a refused worktree removal prints
+# emit_policy's two keys and then detail. With CLEANUP_ITEMS_REGISTRY unset or
+# empty no detail is printed, so an install that never arms the registry prints
+# exactly what it printed before the detail existed. No other reason ever
+# carries one.
 policy_deny() {
   redacted_log "$1"
-  emit_policy deny "$1"
+  if [ "$1" = unsafe_worktree_remove ] && [ -n "${CLEANUP_ITEMS_REGISTRY:-}" ]; then
+    printf '{"decision":"deny","reason":"%s","detail":"%s"}\n' "$1" "${REMOVE_DETAIL:-unnamed}"
+  else
+    emit_policy deny "$1"
+  fi
   exit 0
@@ -319,3 +354,4 @@ policy_deny_dependency() {
 # protocol. The persistent guard log below is separate: it opens its file only
-# through the no-follow writer and adds the cwd.
+# through a no-follow writer and adds the outer command word, and the cwd or
+# the session id.
 audit_record() {
@@ -332,19 +368,35 @@ redacted_log() {
 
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
+# set to exactly off turns the default log off. In either log, a refused
+# worktree removal whose failed check the engine named also holds that name,
+# and a hidden_separator line also holds chain_read, yes or no: whether the
+# command is a chain of plain reads (chain_read_verdict). No decision reads it.
+# A line never holds an argument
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
+# CODE CLASS CWD WORD [DETAIL [CHAIN]]. BASE must be an existing absolute directory.
+# WORD must be <unrecorded> or a safe basename (the caller substitutes the
+# marker for anything else), DETAIL at most 32 characters of [a-z_], and CHAIN
+# empty, or yes or no when CODE is hidden_separator; any
+# other value exits 1. The file is opened for append with
+# O_NOFOLLOW and O_NONBLOCK, created 0600, and written only when it is a
+# regular file, so a symlink, FIFO or directory planted at the log path is
+# never followed, waited on or written. One JSON object per line with exactly
+# the keys timestamp, event, code, class, cwd, word, in that order, then detail
+# when DETAIL is not empty, then chain_read when CHAIN is not empty; strings are
 # escaped the way JSON.stringify escapes them. The whole append is bounded by
@@ -361,4 +413,9 @@ $SIG{ALRM} = sub { exit 1 };
 Time::HiRes::alarm(0.5);
-my ($base, $name, $event, $code, $class, $cwd) = @ARGV;
+my ($base, $name, $event, $code, $class, $cwd, $word, $detail, $chain) = @ARGV;
+$chain = "" unless defined $chain;
+exit 1 unless $chain eq "" || ($chain =~ /\A(?:yes|no)\z/ && $code eq "hidden_separator");
 exit 1 unless defined $cwd;
+$detail = "" unless defined $detail;
+exit 1 unless $detail =~ /\A[a-z_]{0,32}\z/;
+exit 1 unless defined $word && ($word eq "<unrecorded>" || $word =~ /\A[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127}\z/);
 exit 1 unless $event eq "deny" && $code =~ /\A[a-z_]+\z/;
@@ -378,3 +435,6 @@ my $line = "{\"timestamp\":" . json_string(strftime("%Y-%m-%dT%H:%M:%SZ", gmtime
   . ",\"class\":" . json_string($class)
-  . ",\"cwd\":" . json_string($cwd) . "}\n";
+  . ",\"cwd\":" . json_string($cwd)
+  . ",\"word\":" . json_string($word)
+  . ($detail eq "" ? "" : ",\"detail\":" . json_string($detail))
+  . ($chain eq "" ? "" : ",\"chain_read\":" . json_string($chain)) . "}\n";
 sysopen(my $fh, "$base/$name", O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0600) or exit 1;
@@ -386,2 +446,106 @@ exit((defined $wrote && $wrote == length $line) ? 0 : 1);
 
+# The default log's writer (core Perl only), the same program as the optional
+# OMP adapter's DEFAULT_WRITER. Arguments: BASE SUB CODE WORD SESSION [DETAIL
+# [CHAIN]], the last two as above; the OMP adapter passes no CHAIN.
+# The log folder is BASE/SUB/harness-rails. BASE must exist; each missing folder below
+# it is created 0700, and those above the log folder are followed normally. The
+# log folder must be a real folder, not a symlink, owned by this user with no
+# group or other permission bit; the writer enters it, checks it is still that
+# folder, and names the files relative to it. The log file is created 0600,
+# opened with O_NOFOLLOW and O_NONBLOCK, and written only when it is a regular
+# file with one link, this owner and no group or other permission bit. One lock
+# on the folder covers the size check, the rotation and the append: a line that
+# would take the file past 1 MiB first renames it to guard-denials.jsonl.1,
+# replacing the older one, and a short write is cut back. One JSON object per
+# line with exactly the keys timestamp, code, word, session, in that order,
+# then detail when DETAIL is not empty, then chain_read when CHAIN is not empty;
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
+my ($base, $sub, $code, $word, $session, $detail, $chain) = @ARGV;
+$chain = "" unless defined $chain;
+exit 1 unless $chain eq "" || ($chain =~ /\A(?:yes|no)\z/ && $code eq "hidden_separator");
+$detail = "" unless defined $detail;
+exit 1 unless $detail =~ /\A[a-z_]{0,32}\z/;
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
+    . "\",\"code\":\"$code\",\"word\":\"$word\",\"session\":\"$session\""
+    . ($detail eq "" ? "" : ",\"detail\":\"$detail\"")
+    . ($chain eq "" ? "" : ",\"chain_read\":\"$chain\"") . "}\n";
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
+# absolute; else returns 1 and nothing is written. An unset HOME is never
+# looked up in the user database.
+GUARD_LOG_BASE=""
+GUARD_LOG_SUB=""
+guard_default_log_base() {
+  case "${XDG_STATE_HOME:-}" in
+    /*) GUARD_LOG_BASE=/; GUARD_LOG_SUB="$XDG_STATE_HOME"; return 0 ;;
+  esac
+  case "${HOME:-}" in
+    /*) GUARD_LOG_BASE="$HOME"; GUARD_LOG_SUB=.local/state; return 0 ;;
+  esac
+  return 1
+}
+
 # Sets GUARD_LOG_CLASS for a reason code. Codes that more than one branch
@@ -398,17 +562,69 @@ guard_log_class() {
 
-guard_log_append() { # EVENT CODE
-  local cwd=""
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
+guard_log_append() { # EVENT CODE [DETAIL]
+  local cwd="" word="<unrecorded>" seat="" chain=""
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
+  # Anything but yes or no is a computation that did not finish: no key.
+  [ "$2" != hidden_separator ] || chain="$(chain_read_verdict 2>/dev/null)" || chain=""
+  case "$chain" in yes|no) ;; *) chain="" ;; esac
+  if [ -n "$seat" ]; then
+    guard_log_class "$2"
+    /usr/bin/perl -e "$GUARD_LOG_WRITER" -- "$seat" guard.log "$1" "$2" "$GUARD_LOG_CLASS" "$cwd" "$word" "${3:-}" "$chain" </dev/null >/dev/null 2>&1 || :
+  else
+    /usr/bin/perl -e "$GUARD_DEFAULT_LOG_WRITER" -- "$GUARD_LOG_BASE" "$GUARD_LOG_SUB" "$2" "$word" "$GUARD_LOG_SESSION" "${3:-}" "$chain" </dev/null >/dev/null 2>&1 || :
   fi
-  /usr/bin/perl -e "$GUARD_LOG_WRITER" -- "$SEAT_SCRATCH" guard.log "$1" "$2" "$GUARD_LOG_CLASS" "$cwd" </dev/null >/dev/null 2>&1 || :
   return 0
@@ -483,10 +699,39 @@ deny_hint() {
 
-# Denies with a reason code: the fixed template, the code's hint and the fixed
+# Sets CHECK_SENTENCE to the one fixed sentence for a failed check of a
+# worktree removal; returns 1 for a name that is not in this closed list. A
+# sentence says only what its check establishes, for every cause that sets the
+# name, and holds no character that needs JSON escaping.
+CHECK_SENTENCE=""
+check_sentence() { # NAME
+  case "$1" in
+    not_whole_command) CHECK_SENTENCE='run the six-word removal as the whole command, with every word, paths included, spelled plainly' ;;
+    path_not_literal) CHECK_SENTENCE='spell both paths as the registry records them, with no symlink' ;;
+    registry_untrusted) CHECK_SENTENCE='the cleanup registry file could not be trusted or read' ;;
+    no_registry_row) CHECK_SENTENCE='no cleanup row is registered for this worktree' ;;
+    other_seat) CHECK_SENTENCE='the cleanup row for this worktree belongs to another seat' ;;
+    cwd_inside) CHECK_SENTENCE='the tree to remove is the repository itself, or the command runs inside it' ;;
+    locked) CHECK_SENTENCE='the worktree is locked' ;;
+    gitdir_mismatch) CHECK_SENTENCE="the worktree's git pointers do not match this repository" ;;
+    tracked_change) CHECK_SENTENCE='tracked files differ from HEAD or are hidden from status' ;;
+    nested_repository) CHECK_SENTENCE='the tree holds a repository-shaped marker: a .git below its top folder, a name such as HEAD or refs inside a Python cache, or the files of a repository inside a build folder' ;;
+    untracked_file) CHECK_SENTENCE='the tree holds an untracked file' ;;
+    head_not_on_a_branch) CHECK_SENTENCE='the checked-out commit is not the tip of a local branch and no remote branch keeps it, or the tree holds bisect or per-worktree refs' ;;
+    ignored_path) CHECK_SENTENCE='an ignored file that is not of a kind the guard counts as rebuildable is present; git status --ignored lists it' ;;
+    unnamed) CHECK_SENTENCE='no single check is named' ;;
+    *) return 1 ;;
+  esac
+}
+
+# Denies with a reason code: the fixed template, the code's hint (then, for a
+# refused worktree removal the engine gave a detail for, the check's name and
+# the CHECK_SENTENCE run_adapter set) and the fixed
 # no-bypass sentence, printed by one builtin printf between the two verdict
-# flags, then the audit record and the guard log, which fork. The hints hold
-# no characters that need JSON escaping.
-emit_claude_deny() {
-  local code="${1:-}"
+# flags, then the audit record and the guard log, which fork; the guard log
+# runs with stderr discarded, so no fault of it prints. The hints hold no
+# characters that need JSON escaping.
+emit_claude_deny() { # CODE [DETAIL]
+  local code="${1:-}" detail="${2:-}"
   case "$code" in ''|*[!a-z_]*) code=engine_output_invalid ;; esac
   deny_hint "$code"
+  [ -z "$detail" ] || DENY_HINT="$DENY_HINT. Refused by check $detail: $CHECK_SENTENCE"
   VERDICT_STARTED=1
@@ -495,3 +740,3 @@ emit_claude_deny() {
   redacted_log "$code"
-  guard_log_append deny "$code"
+  guard_log_append deny "$code" "$detail" 2>/dev/null
   exit 0
@@ -706,3 +951,5 @@ collect_heredocs() {
 # >( and << are carriers that R2 finds in the raw text before any segment is
-# judged. run_policy reads the flag (G2).
+# judged. judge_reading reads the flag (G2). This function gives a ${ } no
+# reading of its own; run_policy hands it the text a second time with those
+# expansions masked (mask_expansions).
 HIDDEN_SEPARATOR=0
@@ -2462,2 +2709,3 @@ validate_cleanup_registry_file() {
 
+# Returns 1 when it refuses the spelling, 2 when the path does not resolve.
 literal_cleanup_dir() {
@@ -2468,3 +2716,3 @@ literal_cleanup_dir() {
   has_symlink_component "$raw" && return 1
-  resolved="$(canonical_dir "$raw")" || return 1
+  resolved="$(canonical_dir "$raw")" || return 2
   [ "$resolved" = "$raw" ] || return 1
@@ -2481,3 +2729,4 @@ literal_cleanup_dir() {
 # registry row's stored repository with this result. The typed word is never
-# used again.
+# used again. Returns 1 when it refuses the spelling, 2 when the path does not
+# resolve.
 cleanup_repo_dir() { # WORD RAW-WORD
@@ -2495,4 +2744,4 @@ cleanup_repo_dir() { # WORD RAW-WORD
   case "/$path/" in */../*|*/./*) return 1 ;; esac
-  resolved="$(cd -P -- "$path" 2>/dev/null && pwd -P)" || return 1
-  case "$resolved" in /*) ;; *) return 1 ;; esac
+  resolved="$(cd -P -- "$path" 2>/dev/null && pwd -P)" || return 2
+  case "$resolved" in /*) ;; *) return 2 ;; esac
   printf '%s' "$resolved"
@@ -2515,3 +2764,4 @@ cleanup_git_raw_shape() {
 # Reads every row before returning true. A malformed row anywhere cannot
-# authorize a removal.
+# authorize a removal. Returns 2 when the file is not trusted or not well
+# formed, 1 when no row matches.
 cleanup_registry_worktree_row() { # REPO PATH REQUIRE-SEAT(0|1)
@@ -2520,3 +2770,3 @@ cleanup_registry_worktree_row() { # REPO PATH REQUIRE-SEAT(0|1)
   [ "$require_seat" -eq 0 ] || [ -n "$seat" ] || return 1
-  trusted_cleanup_registry || return 1
+  trusted_cleanup_registry || return 2
   while IFS= read -r line || [ -n "$line" ]; do
@@ -2524,8 +2774,8 @@ cleanup_registry_worktree_row() { # REPO PATH REQUIRE-SEAT(0|1)
       first=0
-      [ "$line" = "$CLEANUP_REGISTRY_HEADER" ] || return 1
+      [ "$line" = "$CLEANUP_REGISTRY_HEADER" ] || return 2
       continue
     fi
-    split_tsv_line "$line" 6 || return 1
-    case "${TSV_FIELDS[0]}" in /*) ;; *) return 1 ;; esac
-    case "${TSV_FIELDS[1]}" in /*) ;; *) return 1 ;; esac
+    split_tsv_line "$line" 6 || return 2
+    case "${TSV_FIELDS[0]}" in /*) ;; *) return 2 ;; esac
+    case "${TSV_FIELDS[1]}" in /*) ;; *) return 2 ;; esac
     [ "${TSV_FIELDS[0]}" = "$want_repo" ] || continue
@@ -2536,3 +2786,4 @@ cleanup_registry_worktree_row() { # REPO PATH REQUIRE-SEAT(0|1)
   done < "$CLEANUP_ITEMS_REGISTRY"
-  [ "$first" -eq 0 ] && [ "$matched" -eq 1 ]
+  [ "$first" -eq 0 ] || return 2
+  [ "$matched" -eq 1 ]
 }
@@ -2556,2 +2807,14 @@ cleanup_registry_mentions_worktree() { # REPO PATH
 
+# Names the registry check that failed, from cleanup_registry_worktree_row's
+# status. Runs only after that refusal, and decides nothing.
+name_registry_refusal() { # STATUS REPO PATH
+  if [ "$1" -ne 1 ]; then
+    name_failed_check registry_untrusted
+  elif cleanup_registry_mentions_worktree "$2" "$3"; then
+    name_failed_check other_seat
+  else
+    name_failed_check no_registry_row
+  fi
+}
+
 CLEANUP_GIT_DIR=""
@@ -2615,2 +2878,3 @@ read_cleanup_pointer() { # FILE PREFIX
 # succeeds, so a swapped gitfile cannot select executable repository config.
+# Only the lock is named here; the caller names every other failure.
 bind_cleanup_worktree_gitdir() { # TARGET REPO
@@ -2632,3 +2896,3 @@ bind_cleanup_worktree_gitdir() { # TARGET REPO
   [ "$repo_git" = "$common" ] || return 1
-  { [ ! -e "$admin/locked" ] && [ ! -L "$admin/locked" ]; } || return 1
+  { [ ! -e "$admin/locked" ] && [ ! -L "$admin/locked" ]; } || { name_failed_check locked; return 1; }
   CLEANUP_GIT_DIR="$admin"
@@ -2637,3 +2901,33 @@ bind_cleanup_worktree_gitdir() { # TARGET REPO
 
-# Python caches are the only ignored paths a registered cleanup removal allows.
+# The one walk of the tree that the two repository checks below share: a large
+# node_modules makes each walk cost seconds of the engine's time budget. Sets
+# CLEANUP_MARKERS to the entries, below TARGET's own top level, that either check
+# reads: every .git; in a Python cache, every repository-shaped name; in one of
+# the four build folders, every HEAD and packed-refs. All in any letter case.
+# The check that runs first walks; a failed walk leaves nothing for the other to
+# reuse, so it walks, and fails, again.
+CLEANUP_MARKERS=""
+CLEANUP_MARKERS_TREE=""
+read_cleanup_markers() { # TARGET
+  local target="$1" found status=0
+  [ "$CLEANUP_MARKERS_TREE" != "$target" ] || return 0
+  local -a cache=(-path "$target/__pycache__/*" -o -path "$target/*/__pycache__/*"
+    -o -path "$target/.pytest_cache/*" -o -path "$target/*/.pytest_cache/*")
+  local -a build=(-path "$target/node_modules/*" -o -path "$target/*/node_modules/*"
+    -o -path "$target/dist/*" -o -path "$target/*/dist/*"
+    -o -path "$target/.astro/*" -o -path "$target/*/.astro/*"
+    -o -path "$target/.next/*" -o -path "$target/*/.next/*")
+  found="$(/usr/bin/find -P "$target" -mindepth 2 \
+    \( -iname .git -o -iname HEAD -o -iname objects -o -iname refs \
+      -o -iname commondir -o -iname gitdir -o -iname packed-refs \) \
+    \( -iname .git -o \( "${cache[@]}" \) \
+      -o \( \( -iname HEAD -o -iname packed-refs \) \( "${build[@]}" \) \) \) \
+    -print 2>/dev/null)" || status=$?
+  [ "$status" -eq 0 ] || return 1
+  CLEANUP_MARKERS="$found"
+  CLEANUP_MARKERS_TREE="$target"
+}
+
+# The Python-cache rule for one ignored path. It judges every path the kinds of
+# CLEANUP_KINDS_PROGRAM do not cover.
 cleanup_cache_path_allowed() { # TARGET PATH
@@ -2651,21 +2945,42 @@ cleanup_cache_path_allowed() { # TARGET PATH
 cleanup_nested_git_absent() {
-  local target="$1" found status=0
-  found="$(/usr/bin/find -P "$target" -mindepth 2 -iname .git \
-    -print -quit 2>/dev/null)" || status=$?
-  [ "$status" -eq 0 ] && [ -z "$found" ]
-}
-
-
-# Refuses a repository-shaped entry (a .git, HEAD, objects, refs, ...) inside
-# a directory the ignored-path allowance admits: the Python caches.
-cleanup_cache_markers_absent() { # TARGET
-  local target="$1" found status=0
-  local -a scope=(-path "$target/__pycache__/*" -o -path "$target/*/__pycache__/*"
-    -o -path "$target/.pytest_cache/*" -o -path "$target/*/.pytest_cache/*")
-  found="$(/usr/bin/find -P "$target" -mindepth 2 \
-    \( "${scope[@]}" \) \
-    \( -iname .git -o -iname HEAD -o -iname objects -o -iname refs \
-      -o -iname commondir -o -iname gitdir -o -iname packed-refs \) \
-    -print -quit 2>/dev/null)" || status=$?
-  [ "$status" -eq 0 ] && [ -z "$found" ]
+  local entry
+  read_cleanup_markers "$1" || return 1
+  while IFS= read -r entry; do
+    case "$entry" in */.[Gg][Ii][Tt]) name_failed_check nested_repository; return 1 ;; esac
+  done < <(printf '%s\n' "$CLEANUP_MARKERS")
+}
+
+# Refuses a repository-shaped entry inside a directory the ignored-path
+# allowance admits. In a Python cache any one of the names (a .git, HEAD,
+# objects, refs, ...) refuses. In MODE build the four build folders are judged
+# too. Packages ship plain folders named refs or objects there, so only a real
+# repository refuses: a .git, a packed-refs, or a HEAD beside an objects, refs,
+# commondir or gitdir in one directory, each name in any letter case. A line
+# that is no such entry (part of a name that holds a newline) and a folder that
+# cannot be listed refuse unnamed.
+cleanup_cache_markers_absent() { # TARGET [MODE: cache|build]
+  local target="$1" mode="${2:-cache}" entry siblings
+  read_cleanup_markers "$target" || return 1
+  while IFS= read -r entry; do
+    [ -n "$entry" ] || continue
+    case "$entry" in
+      "$target"/__pycache__/*|"$target"/*/__pycache__/*|"$target"/.pytest_cache/*|"$target"/*/.pytest_cache/*)
+        name_failed_check nested_repository; return 1 ;;
+    esac
+    [ "$mode" = build ] || continue
+    case "$entry" in
+      "$target"/node_modules/*|"$target"/*/node_modules/*|"$target"/dist/*|"$target"/*/dist/*) ;;
+      "$target"/.astro/*|"$target"/*/.astro/*|"$target"/.next/*|"$target"/*/.next/*) ;;
+      "$target"/*/.[Gg][Ii][Tt]) continue ;;
+      *) return 1 ;;
+    esac
+    case "$entry" in
+      */[Hh][Ee][Aa][Dd]) ;;
+      *) name_failed_check nested_repository; return 1 ;;
+    esac
+    siblings="$(/usr/bin/find -P "${entry%/*}" -mindepth 1 -maxdepth 1 \
+      \( -iname objects -o -iname refs -o -iname commondir -o -iname gitdir \) \
+      -print 2>/dev/null)" || return 1
+    [ -z "$siblings" ] || { name_failed_check nested_repository; return 1; }
+  done < <(printf '%s\n' "$CLEANUP_MARKERS")
 }
@@ -2680,8 +2995,14 @@ cleanup_symlink_matches_index() { # PATH OID
   cleanup_git hash-object --stdin < <(printf '%s' "$link_text") || return 1
-  [ "$CLEANUP_GIT_OUTPUT" = "$2" ]
+  [ "$CLEANUP_GIT_OUTPUT" = "$2" ] || { name_failed_check tracked_change; return 1; }
 }
 
+# diff-index --quiet exits 1 for a difference; any other failure, a path this
+# check cannot read (one git quotes) and an entry it does not know (a submodule)
+# stay unnamed.
 cleanup_tracked_files_match_index() {
   local line meta mode rest oid stage path hash_paths="" expected=""
-  cleanup_git diff-index --cached --quiet --no-ext-diff HEAD -- || return 1
+  if ! cleanup_git diff-index --cached --quiet --no-ext-diff HEAD --; then
+    [ "$CLEANUP_GIT_STATUS" -ne 1 ] || name_failed_check tracked_change
+    return 1
+  fi
   cleanup_git ls-files --stage || return 1
@@ -2695,10 +3016,10 @@ cleanup_tracked_files_match_index() {
     oid="${rest%% *}"; stage="${rest#* }"
-    [ "$stage" = 0 ] || return 1
+    [ "$stage" = 0 ] || { name_failed_check tracked_change; return 1; }
     case "$mode" in
       100644) [ -f "$CLEANUP_GIT_WORK_TREE/$path" ] && [ ! -L "$CLEANUP_GIT_WORK_TREE/$path" ] \
-        && [ ! -x "$CLEANUP_GIT_WORK_TREE/$path" ] || return 1 ;;
+        && [ ! -x "$CLEANUP_GIT_WORK_TREE/$path" ] || { name_failed_check tracked_change; return 1; } ;;
       100755) [ -f "$CLEANUP_GIT_WORK_TREE/$path" ] && [ ! -L "$CLEANUP_GIT_WORK_TREE/$path" ] \
-        && [ -x "$CLEANUP_GIT_WORK_TREE/$path" ] || return 1 ;;
+        && [ -x "$CLEANUP_GIT_WORK_TREE/$path" ] || { name_failed_check tracked_change; return 1; } ;;
       120000)
-        [ -L "$CLEANUP_GIT_WORK_TREE/$path" ] || return 1
+        [ -L "$CLEANUP_GIT_WORK_TREE/$path" ] || { name_failed_check tracked_change; return 1; }
         cleanup_symlink_matches_index "$CLEANUP_GIT_WORK_TREE/$path" "$oid" || return 1
@@ -2713,3 +3034,83 @@ cleanup_tracked_files_match_index() {
   cleanup_git -C "$CLEANUP_GIT_WORK_TREE" hash-object --no-filters --stdin-paths <<< "$hash_paths" || return 1
-  [ "$CLEANUP_GIT_OUTPUT" = "$expected" ]
+  [ "$CLEANUP_GIT_OUTPUT" = "$expected" ] || { name_failed_check tracked_change; return 1; }
+}
+
+# The rebuildable kinds a registered cleanup removal allows beside the Python
+# caches. The program reads git's ignored listing on stdin and drops each path
+# it proves to be one of these; every name is case-sensitive:
+#   * below a .ruff_cache whose CACHEDIR.TAG starts with the cache-folder
+#     signature: that tag, that folder's .gitignore, or VERSION/DIGITS;
+#   * .mut/.gitignore at the top of the tree, holding only a * line;
+#   * anything below a folder named node_modules, dist, .astro or .next (a file
+#     or link of that name is not a folder);
+#   * a file named next-env.d.ts or ending in .tsbuildinfo.
+# A path of the other three kinds must be a regular file, not a link, and the
+# program has to read it: a file it has to read and cannot refuses. An ignored
+# file below the four folders is allowed by its name and is not read, so one
+# there that cannot be read is allowed too. The program exits 3, a refusal, on a
+# path no kind may hold, a Python cache included: one with an empty, . or ..
+# component, one with a component that starts with .env, any other path with a
+# .mut component (a mutation copy), or a database by these file endings: .db,
+# .db3, .sqlite, .sqlite3 and .duckdb, each also followed by -wal, -shm,
+# -journal or .wal (DuckDB names its log x.duckdb.wal); the last three in any
+# letter case. A .wal with none of those endings before it is no database here.
+# It prints every other path, a name git quotes included, for the Python-cache
+# rule to judge. The four folder names and the two file names are the whole
+# proof there: no content is judged.
+# The listing is read to its end before any answer; the program runs nothing and
+# writes no file.
+# The single-quoted Perl program must retain Perl's own $ variables.
+# shellcheck disable=SC2016
+CLEANUP_KINDS_PROGRAM='
+use strict;
+use Fcntl qw(O_RDONLY O_NOFOLLOW O_NONBLOCK);
+my $tree = shift @ARGV;
+my $signature = "Signature: 8a477f597d28d172789f06886806bc55";
+sub regular { return lstat("$tree/$_[0]") && -f _ }
+sub first_bytes {
+  my ($path, $length) = @_;
+  sysopen(my $file, "$tree/$path", O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or return undef;
+  my $text = "";
+  return undef unless -f $file && defined sysread($file, $text, $length);
+  return $text;
+}
+sub readable { return regular($_[0]) && defined first_bytes($_[0], 1) }
+my (%tagged, @rest);
+my @paths = <STDIN>;
+for my $path (@paths) {
+  chomp $path;
+  next if $path eq "";
+  if ($path =~ /\A"/) { push @rest, $path; next }
+  my $parts = "/$path/";
+  exit 3 if $parts =~ m{/\.{0,2}/};
+  exit 3 if $parts =~ m{/\.env}i;
+  exit 3 if $path =~ /\.(?:db3?|sqlite3?|duckdb)(?:-(?:wal|shm|journal)|\.wal)?\z/i;
+  if ($parts =~ m{/\.mut/}i) {
+    exit 3 unless $path eq ".mut/.gitignore" && regular($path) && first_bytes($path, 3) eq "*\n";
+    next;
+  }
+  next if $parts =~ m{/(?:node_modules|dist|\.astro|\.next)/[^/]};
+  next if $path =~ m{(?:(?:\A|/)next-env\.d\.ts|\.tsbuildinfo)\z} && readable($path);
+  if ($path =~ m{\A((?:.*/)?\.ruff_cache)/(?:CACHEDIR\.TAG|\.gitignore|[0-9]+\.[0-9]+\.[0-9]+/[0-9]+)\z}) {
+    my $folder = $1;
+    $tagged{$folder} = first_bytes("$folder/CACHEDIR.TAG", length $signature) eq $signature
+      unless exists $tagged{$folder};
+    next if $tagged{$folder} && readable($path);
+  }
+  push @rest, $path;
+}
+print map { "$_\n" } @rest;
+close(STDOUT) or exit 1;
+exit 0;
+'
+
+# Sets CLEANUP_IGNORED_REST to the paths of CLEANUP_GIT_OUTPUT, an ignored
+# listing, that are of none of the kinds above. Only exit 3 names its check.
+CLEANUP_IGNORED_REST=""
+cleanup_other_ignored() {
+  local status=0
+  CLEANUP_IGNORED_REST="$(/usr/bin/perl -e "$CLEANUP_KINDS_PROGRAM" -- "$CLEANUP_GIT_WORK_TREE" \
+    < <(printf '%s\n' "$CLEANUP_GIT_OUTPUT") 2>/dev/null)" || status=$?
+  [ "$status" -ne 3 ] || name_failed_check ignored_path
+  [ "$status" -eq 0 ]
 }
@@ -2717,13 +3118,30 @@ cleanup_tracked_files_match_index() {
 # Every ignored path must be a Python cache (cleanup_cache_path_allowed), and
-# no allowed directory may hold a repository-shaped entry.
-cleanup_ignored_paths_allowed() {
-  local path
+# no allowed directory may hold a repository-shaped entry. MODE build, which
+# only the registered cleanup removal passes, first drops the other rebuildable
+# kinds (cleanup_other_ignored). A name git quotes is refused unread, even below
+# an allowed folder. git's escapes never stand for a slash or a plain letter, so
+# that folder still shows in the quoted form; the refusal then stays unnamed,
+# because ignored_path says the file is of no rebuildable kind.
+cleanup_ignored_paths_allowed() { # [MODE: cache|build]
+  local mode="${1:-cache}" path
   cleanup_git ls-files --others --ignored --exclude-standard || return 1
+  CLEANUP_IGNORED_REST="$CLEANUP_GIT_OUTPUT"
+  if [ "$mode" = build ]; then
+    cleanup_other_ignored || return 1
+  fi
   while IFS= read -r path; do
     [ -n "$path" ] || continue
-    case "$path" in \"*) return 1 ;; esac
-    case "/$path/" in *//*|*/./*|*/../*) return 1 ;; esac
-    cleanup_cache_path_allowed "$CLEANUP_GIT_WORK_TREE" "$path" || return 1
-  done < <(printf '%s\n' "$CLEANUP_GIT_OUTPUT")
-  cleanup_cache_markers_absent "$CLEANUP_GIT_WORK_TREE" || return 1
+    case "$path" in
+      \"*)
+        case "/${path#?}" in
+          */__pycache__/*|*/.pytest_cache/*|*.pyc\") ;;
+          */node_modules/*|*/dist/*|*/.astro/*|*/.next/*|*.tsbuildinfo\") ;;
+          *) name_failed_check ignored_path ;;
+        esac
+        return 1 ;;
+    esac
+    case "/$path/" in *//*|*/./*|*/../*) name_failed_check ignored_path; return 1 ;; esac
+    cleanup_cache_path_allowed "$CLEANUP_GIT_WORK_TREE" "$path" || { name_failed_check ignored_path; return 1; }
+  done < <(printf '%s\n' "$CLEANUP_IGNORED_REST")
+  cleanup_cache_markers_absent "$CLEANUP_GIT_WORK_TREE" "$mode" || return 1
 }
@@ -2740,3 +3158,3 @@ cleanup_worktree_is_clean() { # [MODE: cache|any]
   cleanup_git ls-files --others --exclude-standard || return 1
-  [ -z "$CLEANUP_GIT_OUTPUT" ] || return 1
+  [ -z "$CLEANUP_GIT_OUTPUT" ] || { name_failed_check untracked_file; return 1; }
   if [ "$mode" != any ]; then
@@ -2748,3 +3166,3 @@ cleanup_worktree_is_clean() { # [MODE: cache|any]
     tag="${line:0:1}"
-    case "$tag" in [a-z]|S) return 1 ;; esac
+    case "$tag" in [a-z]|S) name_failed_check tracked_change; return 1 ;; esac
   done < <(printf '%s\n' "$CLEANUP_GIT_OUTPUT")
@@ -2755,3 +3173,3 @@ cleanup_worktree_head_is_safe() {
   cleanup_git for-each-ref --format='%(refname)' refs/worktree refs/bisect || return 1
-  [ -z "$CLEANUP_GIT_OUTPUT" ] || return 1
+  [ -z "$CLEANUP_GIT_OUTPUT" ] || { name_failed_check head_not_on_a_branch; return 1; }
   cleanup_git rev-parse --verify 'HEAD^{commit}' || return 1
@@ -2764,3 +3182,3 @@ cleanup_worktree_head_is_safe() {
   cleanup_git for-each-ref --contains="$head" --format='%(refname)' refs/remotes || return 1
-  [ -n "$CLEANUP_GIT_OUTPUT" ]
+  [ -n "$CLEANUP_GIT_OUTPUT" ] || { name_failed_check head_not_on_a_branch; return 1; }
 }
@@ -2771,13 +3189,14 @@ validate_registered_cleanup_worktree_remove() {
   local raw_segment="$1" repo target
-  [ "$CLEANUP_COMMAND_IS_WHOLE" -eq 1 ] || return 1
-  cleanup_git_raw_shape "$raw_segment" || return 1
+  [ "$CLEANUP_COMMAND_IS_WHOLE" -eq 1 ] || { name_failed_check not_whole_command; return 1; }
+  cleanup_git_raw_shape "$raw_segment" || { name_failed_check not_whole_command; return 1; }
   [ "${#WORDS[@]}" -eq 6 ] && [ "${WORDS[0]}" = git ] && [ "${WORDS[1]}" = -C ] \
-    && [ "${WORDS[3]}" = worktree ] && [ "${WORDS[4]}" = remove ] || return 1
-  repo="$(cleanup_repo_dir "${WORDS[2]}" "${SPLIT_RAW[2]}")" || return 1
-  target="$(literal_cleanup_dir "${WORDS[5]}")" || return 1
-  cleanup_registry_worktree_row "$repo" "$target" 1 || return 1
-  [ "$target" != "$repo" ] || return 1
-  [ "$target" != "$WORKTREE_ROOT" ] && [ "$target" != "$CWD_CANON" ] || return 1
-  strict_descendant "$CWD_CANON" "$target" && return 1
-  bind_cleanup_worktree_gitdir "$target" "$repo" || return 1
+    && [ "${WORDS[3]}" = worktree ] && [ "${WORDS[4]}" = remove ] || { name_failed_check not_whole_command; return 1; }
+  repo="$(cleanup_repo_dir "${WORDS[2]}" "${SPLIT_RAW[2]}")" || { [ "$?" -ne 1 ] || name_failed_check path_not_literal; return 1; }
+  target="$(literal_cleanup_dir "${WORDS[5]}")" || { [ "$?" -ne 1 ] || name_failed_check path_not_literal; return 1; }
+  cleanup_registry_worktree_row "$repo" "$target" 1 || { name_registry_refusal "$?" "$repo" "$target"; return 1; }
+  [ "$target" != "$repo" ] || { name_failed_check cwd_inside; return 1; }
+  [ "$target" != "$WORKTREE_ROOT" ] && [ "$target" != "$CWD_CANON" ] || { name_failed_check cwd_inside; return 1; }
+  strict_descendant "$CWD_CANON" "$target" && { name_failed_check cwd_inside; return 1; }
+  # A lock has already named itself, and the first name stands.
+  bind_cleanup_worktree_gitdir "$target" "$repo" || { name_failed_check gitdir_mismatch; return 1; }
   # Tracked state, untracked files, nested repositories and HEAD refuse first.
@@ -2785,6 +3204,7 @@ validate_registered_cleanup_worktree_remove() {
   cleanup_worktree_head_is_safe || return 1
-  # Ignored Python caches are the only ignored paths allowed. Any other
-  # ignored path (build output, .env, a local note) refuses: the removal is
-  # then the person's to run by hand.
-  cleanup_ignored_paths_allowed
+  # Python caches and the kinds of CLEANUP_KINDS_PROGRAM are the only ignored
+  # paths allowed. Any other ignored path (.env, a database by the file endings
+  # listed there, a mutation copy, a virtual environment, a local note) refuses:
+  # the removal is then the person's to run by hand.
+  cleanup_ignored_paths_allowed build
 }
@@ -3587,2 +4007,3 @@ judge_worktree_segment() {
   TEMP_ONLY_REMOVE=0
+  REMOVE_DETAIL=""
   # The two patterns below find the git word on the segment with its
@@ -3612,3 +4033,3 @@ judge_worktree_segment() {
     # therefore refuses every spelling except the exact six-word form.
-    [ "$NORMALIZE_UNSAFE" -eq 0 ] || policy_deny unsafe_worktree_remove
+    [ "$NORMALIZE_UNSAFE" -eq 0 ] || { name_failed_check not_whole_command; policy_deny unsafe_worktree_remove; }
     initialize_context
@@ -3623,2 +4044,3 @@ judge_worktree_segment() {
     # substitutions, repeated -C) is never left without a decision.
+    name_failed_check not_whole_command
     policy_deny unsafe_worktree_remove
@@ -3628,2 +4050,3 @@ judge_worktree_segment() {
     # without a decision.
+    name_failed_check not_whole_command
     policy_deny unsafe_worktree_remove
@@ -4632,8 +5055,515 @@ deny_unsafe_redirections() {
 
+# Expansions read whole. In bash and zsh the text between ${ and its }, or
+# between $[ and its ], belongs to one word: a quote in it does not end a
+# double quote around the expansion, and a blank or a separator in it ends
+# nothing. mask_expansions gives the command with each such expansion replaced
+# by ${_}, which is still an expansion to every later check (no validator
+# accepts a word that holds one) but holds nothing to split at. A $'...' string
+# with an escaped ' in it is replaced the same way: it is part of one word too.
+#
+# The two shells differ in two places, so each has its reading: inside double
+# quotes a ' in an expansion quotes in bash and is text in zsh; and outside
+# them a { in a ${ } nests in zsh and is text in bash. An expansion that never
+# closes is left as text: neither shell runs a command that holds one.
+EXPANSION_END=0
+expansion_end() { # STR INDEX_AFTER_OPEN CLOSE QUOTED(0|1) READING(bash|zsh)
+  local s="$1" i="$2" n="${#1}" close="$3" quoted="$4" reading="$5" depth=1 c apostrophe=1
+  [ "$quoted" -eq 0 ] || [ "$reading" = bash ] || apostrophe=0
+  while [ "$i" -lt "$n" ]; do
+    c="${s:i:1}"
+    case "$c" in
+      \\) i=$((i + 2)); continue ;;
+      \') if [ "$apostrophe" -eq 1 ]; then
+            i=$((i + 1))
+            while [ "$i" -lt "$n" ] && [ "${s:i:1}" != "'" ]; do i=$((i + 1)); done
+          fi ;;
+      \") quoted_end "$s" $((i + 1)) "$reading" || return 1; i="$EXPANSION_END"; continue ;;
+      '$')
+        case "${s:i+1:1}" in
+          '{') expansion_end "$s" $((i + 2)) '}' "$quoted" "$reading" || return 1; i="$EXPANSION_END"; continue ;;
+          '[') expansion_end "$s" $((i + 2)) ']' "$quoted" "$reading" || return 1; i="$EXPANSION_END"; continue ;;
+          "'") if [ "$apostrophe" -eq 1 ]; then
+                 i=$((i + 2))
+                 while [ "$i" -lt "$n" ] && [ "${s:i:1}" != "'" ]; do
+                   [ "${s:i:1}" != "\\" ] || i=$((i + 1))
+                   i=$((i + 1))
+                 done
+               fi ;;
+        esac ;;
+      '[') [ "$close" != ']' ] || depth=$((depth + 1)) ;;
+      '{') if [ "$close" = '}' ] && [ "$quoted" -eq 0 ] && [ "$reading" = zsh ]; then depth=$((depth + 1)); fi ;;
+      "$close")
+        depth=$((depth - 1))
+        if [ "$depth" -eq 0 ]; then EXPANSION_END=$((i + 1)); return 0; fi ;;
+    esac
+    i=$((i + 1))
+  done
+  return 1
+}
+quoted_end() { # STR INDEX_AFTER_OPEN READING: EXPANSION_END past the closing "
+  local s="$1" i="$2" n="${#1}" reading="$3"
+  while [ "$i" -lt "$n" ]; do
+    case "${s:i:1}" in
+      \\) i=$((i + 2)); continue ;;
+      \") EXPANSION_END=$((i + 1)); return 0 ;;
+      '$')
+        case "${s:i+1:1}" in
+          '{') expansion_end "$s" $((i + 2)) '}' 1 "$reading" || return 1; i="$EXPANSION_END"; continue ;;
+          '[') expansion_end "$s" $((i + 2)) ']' 1 "$reading" || return 1; i="$EXPANSION_END"; continue ;;
+        esac ;;
+    esac
+    i=$((i + 1))
+  done
+  return 1
+}
+# Sets MASKED_TEXT and returns 0 when TEXT holds an expansion whose text has a
+# quote, a blank, a newline or one of ; & |, or a $'...' with an escaped ';
+# returns 1 when it holds neither, and the command then has no second reading.
+# Every other expansion and string stays as it is.
+MASKED_TEXT=""
+mask_expansions() { # TEXT READING(bash|zsh)
+  local s="$1" reading="$2" n="${#1}" i=0 end state=plain out="" c next close quoted span found=1
+  case "$s" in *'${'*|*'$['*|*"\$'"*) ;; *) return 1 ;; esac
+  while [ "$i" -lt "$n" ]; do
+    c="${s:i:1}"
+    next="${s:i+1:1}"
+    case "$state:$c" in
+      double:\\|plain:\\) out="$out$c$next"; i=$((i + 2)); continue ;;
+      single:\'|double:\") state=plain ;;
+      plain:\') state=single ;;
+      plain:\") state=double ;;
+      plain:'$'|double:'$')
+        quoted=0
+        [ "$state" = plain ] || quoted=1
+        close=""
+        case "$next" in
+          '{') close='}' ;;
+          '[') close=']' ;;
+          "'")
+            end=$((i + 2))
+            while [ "$end" -lt "$n" ] && [ "${s:end:1}" != "'" ]; do
+              [ "${s:end:1}" != "\\" ] || end=$((end + 1))
+              end=$((end + 1))
+            done
+            if [ "$quoted" -eq 0 ] && [ "$end" -lt "$n" ]; then
+              span="${s:i:end-i+1}"
+              case "$span" in
+                *"\\'"?*) out="$out\${_}"; found=0 ;;
+                *) out="$out$span" ;;
+              esac
+              i=$((end + 1))
+              continue
+            fi ;;
+        esac
+        if [ -n "$close" ] && expansion_end "$s" $((i + 2)) "$close" "$quoted" "$reading"; then
+          span="${s:i:EXPANSION_END-i}"
+          case "$span" in
+            *[\"\'\;\&\|[:space:]]*) out="$out\${_}"; found=0 ;;
+            *) out="$out$span" ;;
+          esac
+          i="$EXPANSION_END"
+          continue
+        fi ;;
+    esac
+    out="$out$c"
+    i=$((i + 1))
+  done
+  MASKED_TEXT="$out"
+  return "$found"
+}
+
 MAX_COMMAND_CHARS=6000
 
+# The plain read list: the one exception to rule G. A search pattern or a jq
+# filter often holds a | inside quotes beside text that reads as a removal word
+# (rm, or a brace list such as {number,name}). A command whose whole text is one
+# plain read from this exact list gets no opinion instead of hidden_separator,
+# never an allow:
+#   grep
+#   git [-C DIR] grep, git [-C DIR] log
+#   gh pr view, gh pr list, gh run view, gh run list, gh release view, each
+#   with --json
+#   gh api with exactly one repos/ endpoint
+# plain_read_command certifies it: read_plain_words must read the whole text as
+# the words of one simple command, and those words must match one entry. Every
+# table below names what is accepted. A byte, an option or a value that is not
+# named is not certified, and the command denies as before. Only the command's
+# text is read: no file, environment, git setting, PATH or working folder.
+#
+# read_plain_words sets PLAIN_WORDS to the decoded words and PLAIN_KINDS to bare
+# or quoted (any part of the word was quoted). It has its own small grammar,
+# in which bash and zsh split a text into the same words, and it takes nothing
+# from the segmenter's quote state. Every byte is 0x20 to 0x7E, and words are
+# separated by spaces:
+#   unquoted  A-Z a-z 0-9 _ . / , : @ % + - and = (= only after another
+#             character of the word); any other byte is refused
+#   '...'     every byte
+#   "..."     every byte but $, ` and !; a backslash before ", \ or $ gives that
+#             character, before ` or ! it is refused, and before anything else
+#             both characters stay
+PLAIN_WORDS=()
+PLAIN_KINDS=()
+read_plain_words() { # TEXT
+  local text="$1" length i=0 ch next word="" kind="" quote=""
+  PLAIN_WORDS=()
+  PLAIN_KINDS=()
+  length=${#text}
+  [ "$length" -ge 1 ] && [ "$length" -le "$MAX_COMMAND_CHARS" ] || return 1
+  case "$text" in *[!\ -~]*) return 1 ;; esac
+  # kind is empty between words.
+  while [ "$i" -lt "$length" ]; do
+    ch="${text:$i:1}"
+    i=$((i + 1))
+    case "$quote" in
+      single)
+        if [ "$ch" = "'" ]; then quote=""; else word="$word$ch"; fi
+        continue
+        ;;
+      double)
+        case "$ch" in
+          '"') quote="" ;;
+          '$'|'`'|'!') return 1 ;;
+          "\\")
+            next="${text:$i:1}"
+            i=$((i + 1))
+            case "$next" in
+              '"'|"\\"|'$') word="$word$next" ;;
+              ''|'`'|'!') return 1 ;;
+              *) word="$word$ch$next" ;;
+            esac
+            ;;
+          *) word="$word$ch" ;;
+        esac
+        continue
+        ;;
+    esac
+    case "$ch" in
+      ' ')
+        if [ -n "$kind" ]; then
+          PLAIN_WORDS[${#PLAIN_WORDS[@]}]="$word"
+          PLAIN_KINDS[${#PLAIN_KINDS[@]}]="$kind"
+          word=""
+          kind=""
+        fi
+        ;;
+      "'") quote=single; kind=quoted ;;
+      '"') quote=double; kind=quoted ;;
+      '=') [ -n "$word" ] || return 1; word="$word$ch" ;;
+      [A-Za-z0-9_./,:@%+-]) word="$word$ch"; kind="${kind:-bare}" ;;
+      *) return 1 ;;
+    esac
+  done
+  [ -z "$quote" ] || return 1
+  if [ -n "$kind" ]; then
+    PLAIN_WORDS[${#PLAIN_WORDS[@]}]="$word"
+    PLAIN_KINDS[${#PLAIN_KINDS[@]}]="$kind"
+  fi
+  [ "${#PLAIN_WORDS[@]}" -ge 1 ]
+}
+
+# True when word INDEX is NAME and wholly unquoted.
+plain_bare_word_is() { # INDEX NAME
+  [ "$1" -lt "${#PLAIN_WORDS[@]}" ] || return 1
+  [ "${PLAIN_KINDS[$1]}" = bare ] && [ "${PLAIN_WORDS[$1]}" = "$2" ]
+}
+
+# True when word INDEX exists and can be an option's separate value.
+plain_value_at() { # INDEX
+  [ "$1" -lt "${#PLAIN_WORDS[@]}" ] || return 1
+  case "${PLAIN_WORDS[$1]}" in -*) return 1 ;; esac
+}
+
+# True for one to six digits.
+plain_number() { # TEXT
+  case "$1" in ''|*[!0-9]*) return 1 ;; esac
+  [ "${#1}" -le 6 ]
+}
+
+plain_number_at() { # INDEX
+  plain_value_at "$1" && plain_number "${PLAIN_WORDS[$1]}"
+}
+
+# The words of grep and git grep from START on. LETTERS are the options with no
+# value, alone or in a bundle. e, A, B, C and m take a value and may end a
+# bundle: e takes the next word, the others the next word or the digits right
+# after the letter. FILTERS is 1 where --include=, --exclude= and --exclude-dir=
+# are accepted. After -- every word is an operand.
+plain_search_words() { # START LETTERS FILTERS
+  local i="$1" letters="$2" filters="$3" word rest
+  while [ "$i" -lt "${#PLAIN_WORDS[@]}" ]; do
+    word="${PLAIN_WORDS[$i]}"
+    i=$((i + 1))
+    case "$word" in
+      --) return 0 ;;
+      --include=*|--exclude=*|--exclude-dir=*) [ "$filters" -eq 1 ] || return 1 ;;
+      -|--*) return 1 ;;
+      -*)
+        rest="${word#-}"
+        while [ -n "$rest" ]; do
+          case "$rest" in
+            e) plain_value_at "$i" || return 1; i=$((i + 1)); break ;;
+            [ABCm]) plain_number_at "$i" || return 1; i=$((i + 1)); break ;;
+            [ABCm]*) plain_number "${rest#?}" || return 1; break ;;
+          esac
+          case "$letters" in *"${rest:0:1}"*) ;; *) return 1 ;; esac
+          rest="${rest#?}"
+        done
+        ;;
+    esac
+  done
+}
+
+# The words of git log from START on. PLAIN_FORMAT_RE lists every placeholder a
+# format may hold; any other % is refused.
+PLAIN_FORMAT_RE='^(format:|tformat:)?([^%]|%[HhTtPpsbBfdDSn%]|%[ac][nNeEdDrtiIsh]|%x[0-9A-Fa-f]{2}|%C\([a-z ]+\))*$'
+plain_log_words() { # START
+  local i="$1" word
+  while [ "$i" -lt "${#PLAIN_WORDS[@]}" ]; do
+    word="${PLAIN_WORDS[$i]}"
+    i=$((i + 1))
+    case "$word" in
+      --) return 0 ;;
+      --oneline|--no-merges|--merges|--first-parent|--reverse|--all|-i|-E|-F) ;;
+      -n|--max-count) plain_number_at "$i" || return 1; i=$((i + 1)) ;;
+      --max-count=*) plain_number "${word#*=}" || return 1 ;;
+      --format=*|--pretty=*) [[ "${word#*=}" =~ $PLAIN_FORMAT_RE ]] || return 1 ;;
+      --date=*|--since=*|--until=*|--author=*|--grep=*) ;;
+      -*) plain_number "${word#-}" || return 1 ;;
+    esac
+  done
+}
+
+# The words of one gh entry from START on. A long option takes its value after =
+# or as the next word, a short one only as the next word.
+PLAIN_REPO_RE='^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'
+PLAIN_ENDPOINT_RE='^/?repos/[A-Za-z0-9_.{}/:-]+(\?[A-Za-z0-9_.=&%/:+-]*)?$'
+plain_gh_words() { # START ENTRY
+  local i="$1" entry="$2" word name value takes json=0 endpoints=0
+  while [ "$i" -lt "${#PLAIN_WORDS[@]}" ]; do
+    word="${PLAIN_WORDS[$i]}"
+    i=$((i + 1))
+    case "$word" in
+      --*) name="${word%%=*}" ;;
+      -*) name="$word" ;;
+      *)
+        if [ "$entry" = api ]; then
+          [[ "$word" =~ $PLAIN_ENDPOINT_RE ]] || return 1
+          case "${word%%\?*}/" in */../*) return 1 ;; esac
+          endpoints=$((endpoints + 1))
+        else
+          case "$word" in *://*) return 1 ;; esac
+        fi
+        continue
+        ;;
+    esac
+    takes=""
+    case "$name" in
+      --jq|-q) takes=text ;;
+      --paginate|--slurp) [ "$entry" != api ] || takes=nothing ;;
+      --json) [ "$entry" = api ] || { takes=text; json=1; } ;;
+      --repo|-R) [ "$entry" = api ] || takes=repo ;;
+      --limit|-L) case "$entry" in 'pr list'|'run list') takes=number ;; esac ;;
+      --state|--author|--app|--base|--head|--label|--search) [ "$entry" != 'pr list' ] || takes=text ;;
+      --attempt) [ "$entry" != 'run view' ] || takes=number ;;
+      --job) [ "$entry" != 'run view' ] || takes=text ;;
+      --branch|--commit|--event|--status|--workflow|--created) [ "$entry" != 'run list' ] || takes=text ;;
+    esac
+    [ -n "$takes" ] || return 1
+    if [ "$takes" = nothing ]; then
+      [ "$word" = "$name" ] || return 1
+      continue
+    fi
+    if [ "$word" = "$name" ]; then
+      plain_value_at "$i" || return 1
+      value="${PLAIN_WORDS[$i]}"
+      i=$((i + 1))
+    else
+      value="${word#*=}"
+    fi
+    case "$takes" in
+      text) ;;
+      number) plain_number "$value" || return 1 ;;
+      repo) [[ "$value" =~ $PLAIN_REPO_RE ]] || return 1 ;;
+      *) return 1 ;;
+    esac
+  done
+  if [ "$entry" = api ]; then
+    [ "$endpoints" -eq 1 ]
+  else
+    [ "$json" -eq 1 ]
+  fi
+}
+
+# Sets PLAIN_READ to 1 only when TEXT is certified; anything else leaves 0. The
+# command and subcommand words must be wholly unquoted.
+PLAIN_READ=0
+plain_read_command() { # TEXT
+  local at=1
+  PLAIN_READ=0
+  # Other checks switch nocasematch on; here -O and -o are different options.
+  shopt -u nocasematch
+  read_plain_words "$1" || return 1
+  if plain_bare_word_is 0 grep; then
+    plain_search_words 1 EFGPacnHhiIlLorRsqvwx 1 || return 1
+  elif plain_bare_word_is 0 git; then
+    if [ "${#PLAIN_WORDS[@]}" -gt 1 ] && [ "${PLAIN_WORDS[1]}" = -C ]; then
+      plain_value_at 2 || return 1
+      at=3
+    fi
+    if plain_bare_word_is "$at" grep; then
+      plain_search_words $((at + 1)) EFGPacnHhiIlLorwvqz 0 || return 1
+    elif plain_bare_word_is "$at" log; then
+      plain_log_words $((at + 1)) || return 1
+    else
+      return 1
+    fi
+  elif plain_bare_word_is 0 gh; then
+    if plain_bare_word_is 1 api; then
+      plain_gh_words 2 api || return 1
+    elif plain_bare_word_is 1 pr && plain_bare_word_is 2 view; then
+      plain_gh_words 3 'pr view' || return 1
+    elif plain_bare_word_is 1 pr && plain_bare_word_is 2 list; then
+      plain_gh_words 3 'pr list' || return 1
+    elif plain_bare_word_is 1 run && plain_bare_word_is 2 view; then
+      plain_gh_words 3 'run view' || return 1
+    elif plain_bare_word_is 1 run && plain_bare_word_is 2 list; then
+      plain_gh_words 3 'run list' || return 1
+    elif plain_bare_word_is 1 release && plain_bare_word_is 2 view; then
+      plain_gh_words 3 'release view' || return 1
+    else
+      return 1
+    fi
+  else
+    return 1
+  fi
+  PLAIN_READ=1
+}
+
+# The guard log's chain_read, on hidden_separator lines only: yes when the
+# command is a chain of plain reads, else no. It is computed after the denial is
+# printed and only the log writer reads it; nothing that decides calls these
+# functions. The grammar:
+#   a chain is one element, then any number of a connector and an element, with
+#   only spaces around the connector; a connector is an unquoted |, && or ;
+#   an element is one entry of the plain read list, or
+#     head  with -n NUM, -c NUM, -NUM
+#     tail  with the same and -n +NUM
+#     wc    with -l, -w, -c, -m, alone or in a bundle
+#   and any number of files, none after a |. The options stand before the
+#   files, wholly unquoted, each at most once; NUM is one to six digits.
+# Anything else is no. A yes judges the text only: it is not a verdict, and it
+# does not say that the command is safe. Past either limit, or on any fault,
+# nothing is printed and the line is written without the key.
+CHAIN_MAX_CHARS=4096
+CHAIN_LATEST_SECOND=5
+
+# Prints yes or no for GUARD_LOG_INPUT's command, less its trailing newlines.
+# guard_log_append runs it only in a command substitution.
+chain_read_verdict() {
+  local command
+  [ "$SECONDS" -lt "$CHAIN_LATEST_SECOND" ] || return 1
+  command="$(printf '%s' "$GUARD_LOG_INPUT" | HOME=/dev/null "$JQ_BIN" -j '.command')" || return 1
+  [ -n "$command" ] && [ "${#command}" -le "$CHAIN_MAX_CHARS" ] || return 1
+  if chain_read_command "$command"; then printf yes; else printf no; fi
+}
+
+# True when TEXT is a chain. Only quotes are tracked here. Each piece is read
+# again from its start by read_plain_words, so a cut in the wrong place leaves
+# an open quote or an empty piece, which is no element.
+chain_read_command() { # TEXT
+  local text="$1" length="${#1}" at=0 start=0 open="" piped=0 ch
+  while [ "$at" -lt "$length" ]; do
+    ch="${text:$at:1}"
+    case "$open" in
+      '')
+        case "$ch" in
+          \'|\") open="$ch" ;;
+          '|'|'&'|';')
+            [ "$ch" != '&' ] || [ "${text:$((at + 1)):1}" = '&' ] || return 1
+            chain_element "${text:$start:$((at - start))}" "$piped" || return 1
+            piped=0
+            [ "$ch" != '|' ] || piped=1
+            [ "$ch" != '&' ] || at=$((at + 1))
+            start=$((at + 1))
+            ;;
+        esac
+        ;;
+      "$ch") open="" ;;
+      \") [ "$ch" != \\ ] || at=$((at + 1)) ;;
+    esac
+    at=$((at + 1))
+  done
+  chain_element "${text:$start}" "$piped"
+}
+
+# True when TEXT is one element. PIPED is 1 after a |.
+chain_element() { # TEXT PIPED
+  plain_read_command "$1" && return 0
+  read_plain_words "$1" || return 1
+  # Not on the plain read list: the three commands of a chain only.
+  if plain_bare_word_is 0 head; then
+    chain_count_words head "$2"
+  elif plain_bare_word_is 0 tail; then
+    chain_count_words tail "$2"
+  elif plain_bare_word_is 0 wc; then
+    chain_wc_words "$2"
+  else
+    return 1
+  fi
+}
+
+# The words of head or tail. A leading + is an option to some tails.
+chain_count_words() { # NAME PIPED
+  local at=1 seen="" word option value
+  while [ "$at" -lt "${#PLAIN_WORDS[@]}" ]; do
+    word="${PLAIN_WORDS[$at]}"
+    case "$word" in [-+]*) ;; *) break ;; esac
+    [ "${PLAIN_KINDS[$at]}" = bare ] || return 1
+    case "$word" in
+      -n|-c)
+        option="$word"
+        at=$((at + 1))
+        [ "$at" -lt "${#PLAIN_WORDS[@]}" ] && [ "${PLAIN_KINDS[$at]}" = bare ] || return 1
+        value="${PLAIN_WORDS[$at]}"
+        [ "$1$option" != tail-n ] || value="${value#+}"
+        ;;
+      *) option=-NUM; value="${word#-}" ;;
+    esac
+    plain_number "$value" || return 1
+    case "$seen" in *"$option"*) return 1 ;; esac
+    seen="$seen$option"
+    at=$((at + 1))
+  done
+  chain_files "$at" "$2"
+}
+
+# The words of wc. left holds the letters not used yet.
+chain_wc_words() { # PIPED
+  local at=1 left=lwcm word rest
+  while [ "$at" -lt "${#PLAIN_WORDS[@]}" ]; do
+    word="${PLAIN_WORDS[$at]}"
+    case "$word" in -*) ;; *) break ;; esac
+    [ "${PLAIN_KINDS[$at]}" = bare ] && [ "$word" != - ] || return 1
+    rest="${word#-}"
+    while [ -n "$rest" ]; do
+      case "$left" in *"${rest:0:1}"*) left="${left/${rest:0:1}/}" ;; *) return 1 ;; esac
+      rest="${rest#?}"
+    done
+    at=$((at + 1))
+  done
+  chain_files "$at" "$1"
+}
+
+# True when every word from START on is a file, and there is none after a |.
+chain_files() { # START PIPED
+  local at="$1"
+  [ "$2" -eq 0 ] || [ "$at" -ge "${#PLAIN_WORDS[@]}" ] || return 1
+  while [ "$at" -lt "${#PLAIN_WORDS[@]}" ]; do
+    plain_value_at "$at" || return 1
+    at=$((at + 1))
+  done
+}
+
 run_policy() {
-  local normalized command_raw command_len segment raw_segment saw_explicit=0 saw_worktree=0 saw_rm=0 saw_temp_only=0 all_accepted=1 command_has_rm=0 index detect_segment stripped segment_index hidden_separator
-  local rm_segments=()
-  local -a judged
+  local normalized command_raw command_len accepted=0 reading judged_text
   [ "$ARG_ERROR" -eq 0 ] || policy_deny invalid_configuration
@@ -4672,5 +5602,27 @@ run_policy() {
   fi
+  # The command as it stands, then with its expansions read whole. Every
+  # reading can deny (policy_deny exits); the first alone names a verdict that
+  # is not a deny, so a further reading only ever adds denials.
+  judge_reading "$command_raw" && accepted=1
+  judged_text="$command_raw"
+  for reading in bash zsh; do
+    mask_expansions "$command_raw" "$reading" || continue
+    [ "$MASKED_TEXT" != "$judged_text" ] || continue
+    judged_text="$MASKED_TEXT"
+    judge_reading "$judged_text" || :
+  done
+  [ "$accepted" -eq 1 ] || policy_no_opinion
+  policy_accepted
+}
+
+# Judges one reading of a command that holds a removal word. Denies by exiting;
+# returns 0 when every segment is an accepted removal and 1 when the reading
+# calls for no opinion.
+judge_reading() { # TEXT
+  local text="$1" segment raw_segment saw_explicit=0 saw_worktree=0 saw_rm=0 saw_temp_only=0 all_accepted=1 command_has_rm=0 index detect_segment stripped segment_index hidden_separator
+  local rm_segments=()
+  local -a judged
   # A removal word beside any code-carrying construct denies, without the
   # guard reading inside the construct.
-  if find_carrier "$command_raw"; then
+  if find_carrier "$text"; then
     policy_deny "removal_beside_$CARRIER_CLASS"
@@ -4682,3 +5634,3 @@ run_policy() {
   # policy's charter.
-  split_command_segments "$command_raw"
+  split_command_segments "$text"
   # Judging splits other text, so the top-level split's rule G flag is kept
@@ -4747,3 +5699,3 @@ run_policy() {
     CLEANUP_COMMAND_IS_WHOLE=0
-    if [ "${#judged[@]}" -eq 1 ] && [ "$command_raw" = "$raw_segment" ]; then
+    if [ "${#judged[@]}" -eq 1 ] && [ "$text" = "$raw_segment" ]; then
       CLEANUP_COMMAND_IS_WHOLE=1
@@ -4800,2 +5752,3 @@ run_policy() {
   if [ "$saw_temp_only" -eq 1 ] && { [ "$all_accepted" -eq 0 ] || [ "$saw_rm" -eq 1 ]; }; then
+    name_failed_check not_whole_command
     policy_deny unsafe_worktree_remove
@@ -4805,9 +5758,14 @@ run_policy() {
   # may end a command there that the guard did not judge, so deny. unsafe_rm
-  # and the path_repointing_ codes keep precedence where they fire first.
-  [ "$hidden_separator" -eq 0 ] || policy_deny hidden_separator
-  [ "$saw_explicit" -eq 1 ] || policy_no_opinion
-  [ "$all_accepted" -eq 1 ] || policy_no_opinion
+  # and the path_repointing_ codes keep precedence where they fire first. The
+  # one exception is a command plain_read_command certifies as one plain read,
+  # with no removal judged in it; every check above has already run on it.
+  if [ "$hidden_separator" -ne 0 ]; then
+    plain_read_command "$text"
+    [ "$saw_explicit" -eq 0 ] && [ "$PLAIN_READ" -eq 1 ] || policy_deny hidden_separator
+  fi
+  [ "$saw_explicit" -eq 1 ] || return 1
+  [ "$all_accepted" -eq 1 ] || return 1
   # A worktree removal can accept only worktree removals, never an rm.
-  [ "$saw_worktree" -eq 0 ] || [ "$saw_rm" -eq 0 ] || policy_no_opinion
-  policy_accepted
+  [ "$saw_worktree" -eq 0 ] || [ "$saw_rm" -eq 0 ] || return 1
+  return 0
 }
@@ -4914,2 +5872,3 @@ run_adapter() {
   local runner_rc=0
+  local detail
   local framing_re='^__GUARD_RUNNER__ status=([0-9]+) timed_out=([01]) stderr_lines=([0-9]+) stderr_other=([0-9]+) nul=([01])$'
@@ -4922,2 +5881,5 @@ run_adapter() {
   [ -f "$POLICY_PATH" ] || emit_claude_deny dependency_missing_engine
+  # Two output lines: the session id, only for the guard log, then the
+  # normalized input. An absent session id, or one outside its grammar, is an
+  # empty line and never a fault.
   normalized="$(HOME=/dev/null "$JQ_BIN" -cers '
@@ -4930,4 +5892,8 @@ run_adapter() {
         (.cwd | type == "string" and length > 0 and (test("[\u0000-\u0008\u000b-\u001f\u007f]") | not)))
-    ) | .[0] | {cwd:.cwd,command:.tool_input.command}
+    ) | .[0]
+    | ((.session_id | select(type == "string" and test("\\A[A-Za-z0-9._-]{1,64}\\z")))? // ""),
+      {cwd:.cwd,command:.tool_input.command}
   ' 2>/dev/null)" || emit_claude_deny adapter_input_invalid
+  GUARD_LOG_SESSION="${normalized%%$'\n'*}"
+  normalized="${normalized#*$'\n'}"
   [ -n "$normalized" ] || emit_claude_deny adapter_input_invalid
@@ -4959,3 +5925,4 @@ run_adapter() {
   # not_explicit_operation or accepted. Anything else, an allow included, is
-  # invalid output and denies.
+  # invalid output and denies. Only a deny for unsafe_worktree_remove may hold
+  # a third key, detail, naming the failed check; no other key is read.
   parsed="$(printf '%s' "$body" | HOME=/dev/null "$JQ_BIN" -ers '
@@ -4963,6 +5930,10 @@ run_adapter() {
       length == 1 and
-      (.[0] | type == "object" and keys == ["decision","reason"] and
+      (.[0] | type == "object" and
         (.decision == "deny" or .decision == "no_opinion") and
-        (.reason | type == "string" and test("^[a-z_]+$")))
-    ) | .[0] | [.decision,.reason] | @tsv
+        (.reason | type == "string" and test("^[a-z_]+$")) and
+        (keys == ["decision","reason"] or
+          (.decision == "deny" and .reason == "unsafe_worktree_remove" and
+            keys == ["decision","detail","reason"] and
+            (.detail | type == "string" and test("\\A[a-z_]+\\z")))))
+    ) | .[0] | [.decision,.reason,(.detail // "")] | @tsv
   ' 2>/dev/null)" || emit_claude_deny engine_output_invalid
@@ -4970,3 +5941,7 @@ run_adapter() {
   decision="${parsed%%$'\t'*}"
-  reason="${parsed#*$'\t'}"
+  parsed="${parsed#*$'\t'}"
+  reason="${parsed%%$'\t'*}"
+  detail="${parsed#*$'\t'}"
+  # A name outside the closed list is invalid output, like any other.
+  [ -z "$detail" ] || check_sentence "$detail" || emit_claude_deny engine_output_invalid
   case "$decision/$reason" in
@@ -4982,3 +5957,3 @@ run_adapter() {
       exit 0 ;;
-    deny/*) emit_claude_deny "$reason" ;;
+    deny/*) emit_claude_deny "$reason" "$detail" ;;
   esac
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
    return {key: value for key, value in row.items() if key not in ("word", "timestamp")
            and not (key == "chain_read" and row.get("code") == "hidden_separator")}
def current_keys(row):
    # A hidden_separator line may end with chain_read; no other line may.
    keys = list(row)
    if row.get("code") == "hidden_separator" and keys[-1:] == ["chain_read"] and row["chain_read"] in ("yes", "no"):
        keys.pop()
    return keys == ["timestamp", "event", "code", "class", "cwd", "word"]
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
                and all(current_keys(r) for r in new_rows))
               if regular else None,
}
row["equal"] = row["stdout"] and row["stderr"] and row["exit"] and row["records"] is not False
try:
    command = json.loads(data)["tool_input"]["command"]
except (ValueError, TypeError, KeyError):
    command = None
row["plain_read"] = command == config["plain_read"]
if row["plain_read"]:
    row["equal"] = [row["before"], row["after"]] == ["deny/hidden_separator/0", "silent/0"]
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
                                  "hunks": reverse_hunks()[ENGINE], "plain_read": PLAIN_READ}))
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
    plain_reads = sum(row["plain_read"] for row in compared)
    assert plain_reads == (suite == "destructive-command-guard-carriers.test.sh"), f"{suite}: {plain_reads} plain reads"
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
  const command = value?.input?.command;
  if (value?.input && 'command' in value.input) {
    value.input = { ...value.input };
    Object.defineProperty(value.input, 'command', { enumerable: true, get() { reads++; return command; } });
  }
  let result, threw = null;
  try { result = await invoke(value, context); } catch (error) { threw = String(error?.message); }
  const log = path.join(scratch, 'guard.log');
  const rows = fs.existsSync(log) ? fs.readFileSync(log, 'utf8').trim().split('\n').filter(Boolean).map(JSON.parse) : [];
  // Each side runs under its own folder; name that folder <root> in records.
  const local = ({ timestamp, word, ...rest }) => [Object.keys(rest), { ...rest, cwd: String(rest.cwd).split(root).join('<root>') }, word ?? null];
  out.push([id, result === undefined ? null : result, threw, reads, rows.map(local), rows.map(row => Object.keys(row)), command]);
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
    for rows in (before, after):
        assert [row[6] for row in rows if row[0] == "O-grep-carrier"] == [PLAIN_READ]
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
        if old[0] == "O-grep-carrier":
            equal = (brief(old), brief(new)) == ("block/hidden_separator", "no_opinion") and same_reads
        lines.append(f"{old[0]} | {brief(old)} | {brief(new)} | {same_reads} | {same_records} | {equal}")
        if not equal:
            unequal.append(old[0])
    print("\n".join(lines))
    assert not unequal, "optional OMP decision, message, getter reads or record changed: " + ", ".join(unequal)
