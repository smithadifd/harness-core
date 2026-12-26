"""The plain read list: the one exception to the hidden_separator rule.

A command that is, as a whole, one plain read from the exact list at
plain_read_command (a grep, a git grep or log, a gh read with --json, a gh api
GET of one repos/ endpoint) gets no opinion even when a quoted pattern or jq
filter holds a separator beside text that reads as a removal word. Everything
else denies as before.

* Rows. Every ACCEPTED row is silent in the policy, in the shell adapter and in
  both OMP modules. Every REFUSED row keeps its reason code. READER_ONLY rows
  are denied by earlier rules in the policy, so they are judged by the reader
  alone.
* Mutations. Each one loosens or breaks one check on a copy of the reader and
  names exactly the rows that change on it. A changed row is then run through a
  whole engine copy with the same edit.
* Words. The reader's words are compared with the words bash and zsh give a
  stand-in, for every ACCEPTED row and for every string up to a fixed length
  over a small alphabet of quotes, blanks and special characters that the reader
  can read. PLAIN_READS_LENGTH sets that length (5 by default; 6 is about 600,000
  strings).

Rows are data. The policy never runs a command; the comparison runs only text
the reader read as plain words, in an empty folder with an empty PATH, where
grep, git and gh are functions that record their arguments.
"""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import warnings

import pytest

from test_destructive_guard_default_log import environment, omp_event, omp_run, shell_run
from test_destructive_guard_log_equivalence import ENGINE, HISTORICAL, ROOT, node, region

HIDDEN = "hidden_separator"
JQ = "--jq '.[]|{number,name}'"

ACCEPTED = {
    "P1": "grep -nE 'unlink|rm' src/x.sh",
    "P2": "grep -rn 'x|y' '/a/b/*'",
    "P3": 'grep -n -E "^ *(note|rm)\\)|link-pr" /a/row.sh',
    "P4": "grep -rnE 'worktree|remove' /a/src --include='*.tsx' --exclude-dir=.git",
    "P5": 'grep -o -E "\\"verdict\\": \\"[a-z]+\\"|rm" -m 5 -A2 /a/f',
    "P6": "git grep -n -E 'worktree|remove' -- 'scripts/*.sh' ':(exclude)scripts/tests/*'",
    "P7": 'git -C /a/repo grep -n -i -E "worktree remove|sweep" origin/main -- scripts skills',
    "P8": "git -C /a/repo log --format='%h|%s' --grep='rm target' --since=2026-11-24 -n 20 origin/main",
    "P9": "gh pr view 12 --repo o/r --json number,title --jq '. | {number,title}'",
    "P10": "gh pr list -R o/r --state open --limit 5 --json number,mergeable --jq '.[] | {number,mergeable}'",
    "P11": "gh run view 123 -R o/r --json jobs -q '.jobs[] | {name,number}'",
    "P12": "gh run list --repo o/r --limit 8 --json name,number --jq '.[] | {name,number}'",
    "P13": "gh release view v1 --repo o/r --json name,number --jq '. | {name,number}'",
    "P14": "gh api 'repos/o/r/commits?per_page=5&page=2' --paginate --jq '.[] | {number,merged_at}'",
}

# id: the command, or (the command, its reason code) when that is not
# hidden_separator.
REFUSED = {
    # A second command, a pipe, a line end.
    "N1": "grep -E 'a|rm' /a/f; ls /a",
    "N2": "grep -E 'a|rm' /a/f && echo ok",
    "N3": "grep -E 'a|rm' /a/f || echo no",
    "N4": "grep -E 'a|rm' /a/f & echo no",
    "N5": "grep -E 'a|rm' /a/f\necho no",
    "N6": "grep -E 'a|rm' \\\n/a/f",
    "N7": "grep -E 'a|rm' /a/f | head -5",
    "N8": ("grep -E 'a|rm' /a/f | sh", "removal_beside_shell"),
    "N9": "grep -E 'a|rm' /a/f | python3 -",
    "N10": ("grep -E 'a|b' /a/f; rm -rf /a/x", "unsafe_rm"),
    # Expansion, redirection and other shell syntax.
    "N11": ("grep -E 'a|rm' \"$(cat /a/f)\"", "removal_beside_substitution"),
    "N12": ("grep -E 'a|rm' <(cat /a/f)", "removal_beside_process_substitution"),
    "N13": "grep -E 'a|rm' \"$v\"",
    "N14": "grep -E 'a|rm' $v",
    "N15": "grep -E 'a|rm' /a/f > /a/out",
    "N16": "grep -E 'a|rm' /a/f 2> /a/out",
    "N17": "grep -E 'a|rm' *",
    "N18": "grep -E 'a|rm' -*",
    "N19": "grep -E 'a|rm' /a/{b,c}",
    "N20": "grep -E 'a|rm' ~/f",
    "N21": "(grep -E 'a|rm' /a/f)",
    "N22": "! grep -E 'a|rm' /a/f",
    "N23": "grep -E 'a|rm' /a/f # note",
    "N24": "grep -E a\\|rm /a/f",
    "N25": "grep -E $'a|rm' /a/f",
    "N26": 'grep -E "a|b!c" /a/f /a/rm',
    # Another command word, a wrapper, an assignment.
    "N27": "./grep -E 'a|rm' /a/f",
    "N28": "/usr/bin/grep -E 'a|rm' /a/f",
    "N29": "'grep' -E 'a|rm' /a/f",
    "N30": "command grep -E 'a|rm' /a/f",
    "N31": "env grep -E 'a|rm' /a/f",
    "N32": "GIT_PAGER=/a/x git grep -E 'a|rm'",
    "N33": f"GH_PAGER=/a/x gh pr view 1 --json number {JQ}",
    "N34": "rg --pre=/a/x 'a|rm' /a",
    "N35": "printf 'a|rm'",
    # Options that are not on the list: grep.
    "N36": "grep --filter='*:/a/x' 'a|rm' /a/f",
    "N37": "grep --pager=/a/x 'a|rm' /a/f",
    "N38": "grep --view=/a/x 'a|rm' /a/f",
    "N39": "grep --save-config=/a/x 'a|rm'",
    "N40": "grep --config=/a/x 'a|rm' /a/f",
    "N41": "grep -Q 'a|rm' /a/f",
    "N42": "grep --pre=/a/x 'a|rm' /a/f",
    # git.
    "N43": "git -c core.pager=/a/x grep 'a|rm'",
    "N44": "git --config-env=core.pager=V grep 'a|rm'",
    "N45": "git --exec-path=/a/x grep 'a|rm'",
    "N46": "git -p grep 'a|rm'",
    "N47": "git --git-dir=/a/x grep 'a|rm'",
    "N48": "git grep -O/a/x 'a|rm'",
    "N49": "git grep -nO 'a|rm'",
    "N50": "git grep --open-files-in-pager=/a/x 'a|rm'",
    "N51": "git grep --open=/a/x 'a|rm'",
    "N52": "git grep --textconv 'a|rm'",
    "N53": "git grep --ext-grep 'a|rm'",
    "N54": "git log --output=/a/x --format='%h|rm'",
    "N55": "git log -p --ext-diff --format='%h|rm'",
    "N56": "git log -p --textconv --format='%h|rm'",
    "N57": "git log --format='%G?|rm'",
    "N58": "git log --show-signature --format='%h|rm'",
    "N59": "git diff --stat -G 'a|rm'",
    "N60": "git show --format='%h|rm' HEAD",
    "N61": "git commit -m 'a|rm'",
    "N62": "git myalias 'a|rm'",
    "N63": "git branch -D 'a|rm'",
    # gh.
    "N64": f"gh pr view 1 --web --json number {JQ}",
    "N65": f"gh pr view 1 -wR o/r --json number {JQ}",
    "N66": f"gh run list -w ci --json name {JQ}",
    "N67": f"gh pr view 1 --comments {JQ}",
    "N68": f"gh api -X DELETE repos/o/r/git/refs/heads/x {JQ}",
    "N69": f"gh api -XDELETE repos/o/r/git/refs/heads/x {JQ}",
    "N70": f"gh api --method=PUT repos/o/r/x {JQ}",
    "N71": "gh api repos/o/r/issues -f title='a|rm'",
    "N72": "gh api repos/o/r/issues -F title='a|rm'",
    "N73": "gh api repos/o/r/issues --raw-field title='a|rm'",
    "N74": f"gh api repos/o/r/issues --input /a/f {JQ}",
    "N75": f"gh api graphql {JQ}",
    "N76": f"gh api https://example.invalid/x {JQ}",
    "N77": f"gh api repos/o/r/x --hostname example.invalid {JQ}",
    "N78": "gh pr merge 1 --body 'a|rm'",
    "N79": ("gh alias set x 'a|rm'", "removal_beside_alias"),
    "N80": "gh extension exec x 'a|rm'",
    "N81": "gh myext 'a|rm'",
    "N82": "gh pr create --title 'a|rm' --body x",
    "N83": "git -C /a/r* grep 'a|rm'",
    "N84": "git -C /a -C /b grep 'a|rm'",
    "N85": "git --no-pager grep 'a|rm'",
    "N86": "grep -E -e -O 'a|rm' /a/f",
    "N87": f"gh pr view 1 --repo o/r* --json name {JQ}",
    "N88": ("grep -E 'a|rm' /a/bash", "removal_beside_shell"),
    # A quote inside a quoted expansion.
    "K1": "echo \"${x//'\"'/}\"; rm -rf /a/x",
    "K5b": "p=/bin/r? ; echo \"${x//'\"'/}\"; $p -rf /a/x; echo \"${y//'\"'/}\"",
    # Format placeholders that are not on the list.
    "F1a": "git log --format='%+G?|rm'",
    "F1b": "git log --format='%-GK|rm'",
    "F1c": "git log --format='% G?|rm'",
    "F1d": "git log --format='%+(describe)|rm'",
    "F1e": "git log --format='%(describe)|rm'",
    # File-name patterns, wherever they stand in a word.
    "F2a": "git grep 'a|rm' ''*",
    "F2b": "git grep 'a|rm' \"\"*",
    "F2c": "git grep 'a|rm' '-'*",
    "F2d": "git grep 'a|rm' ?O",
    "G1": "grep -rn 'x|y' /a/b/*",
    "G2": "grep -E 'a|rm' --include=*.c /a",
    # One reason each.
    "F3a": "grep -E 'a|rm' /a/f(",
    "F3b": "grep -E 'a|rm' /a/b}",
    "F3c": "grep -E 'a|rm' /a/b]",
    "F3d": "grep -E 'a|rm' /a/b!c",
    "F3e": "grep -E 'a|rm' ^a",
    "F3f": "grep -E 'a|rm' /a/b\\ c",
    "F3g": "grep -E 'a|rm' =ls",
    "F3h": 'grep -E "a|b\\!c" /a/rm',
    "F3i": "grep -E 'a|rm'\t/a/f",
    "F3j": "grep -E 'a|rm' < /a/f",
    "F3k": "grep -E 'a|rm' /a/\u00e9",
    "F3l": "git 'grep' 'a|rm'",
    "F3m": f"gh 'pr' view 1 --json name {JQ}",
    "F3n": "git -C -x grep 'a|rm'",
    "F3o": "git grep -e a* 'a|rm'",
    "F3p": "git log --format='%h|rm' a*",
    "F3q": "git log -n x --format='%h|rm'",
    "F3r": f"gh pr view 1 {JQ}",
    "F3s": f"gh pr view 1 --json --web {JQ}",
    "F3t": f"gh api repos/o/r --paginate=true {JQ}",
    "F3u": "gh api repos/o/r -q='.|{number,name}'",
    "F3v": f"gh api repos/o/r repos/o/s {JQ}",
    "F3w": "git grep -A -- -O/a/x 'a|rm'",
    "F3x": "grep -E 'a|rm' /a/f)",
    "F3y": "grep -E 'a|rm' /a/{b",
    "F3z": "grep -E 'a|rm' /a/[b",
    "F5a": f"gh pr view 1 -R example.invalid/o/r --json number {JQ}",
    "F5b": f"gh pr view https://example.invalid/o/r/pull/1 --json number {JQ}",
    "F6": f"gh api repos/../user {JQ}",
    # Spellings beside a listed option.
    "A1": "git log --first --format='%h|rm'",
    "A2": f"gh pr view 1 --js number {JQ}",
    "A3": "grep -e'a|rm' /a/f",
    "A4": "grep -m 1234567 'a|rm' /a/f",
    "A5": "git log -n5 --format='%h|rm'",
    "A6": "grep - 'a|rm' /a/f",
    "A7": "gh pr view 1 --json number --web:--jq '.|{number,name}'",
    "A8": "git grep --include='*.c' 'a|rm'",
    "A9": f"gh pr view 1 --json number --limit 5 {JQ}",
    "A10": f"gh pr view 1 --json number {JQ} -- 2",
}

# Earlier rules of the policy deny these, so only the reader is asked.
READER_ONLY = {
    "R1": "grep 'a|rm' `x`",
    "R2": 'grep "a|rm`x`"',
    "R3": 'grep "a|rm$(x)"',
    "R4": "grep 'a|rm' <(x)",
    "R5": "grep 'a|rm",
    "R6": 'grep "a|rm',
    "R7": 'grep "a|rm\\`"',
    "R8": "grep 'a|rm' " + "x" * 5989,
    "R9": "",
    "R10": "grep 'a|rm' `",
}


def command_of(row):
    return row if isinstance(row, str) else row[0]


def reason_of(row):
    return HIDDEN if isinstance(row, str) else row[1]


ROWS = {name: command_of(row) for table in (ACCEPTED, REFUSED, READER_ONLY) for name, row in table.items()}
assert len(ROWS) == len(ACCEPTED) + len(REFUSED) + len(READER_ONLY), "duplicate row id"


# ---------------------------------------------------------------------------
# The reader alone: the engine's own functions, run on a batch of commands

DRIVER = r'''
while IFS= read -r -d '' text; do
  plain_read_command "$text"
  verdict="$PLAIN_READ"
  if read_plain_words "$text"; then
    printf '%s\0' "$verdict" "${#PLAIN_WORDS[@]}" "${PLAIN_WORDS[@]}"
  else
    printf '%s\0' "$verdict" -1
  fi
done
'''


def engine_text():
    return (ROOT / ENGINE).read_text(encoding="utf-8")


def edited(text, edits):
    for old, new in edits:
        assert text.count(old) == 1, f"the edited text does not occur exactly once: {old!r}"
        text = text.replace(old, new, 1)
    return text


def read_all(commands, folder, text=None, before=""):
    """[(certified, words or None)] for each command, from the production reader."""
    text = engine_text() if text is None else text
    script = folder / "reader.sh"
    script.write_text("set -u\nLC_ALL=C\n" + region(text, "MAX_COMMAND_CHARS=6000\n", "\nrun_policy() {\n") + "\n" + before + DRIVER,
                      encoding="utf-8")
    done = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-p", str(script)],
                          input=b"".join(command.encode() + b"\0" for command in commands),
                          capture_output=True, env={"LC_ALL": "C", "PATH": str(folder)}, timeout=3000)
    assert done.returncode == 0 and not done.stderr, done.stderr[-2000:]
    fields = done.stdout.decode().split("\0")
    assert fields.pop() == ""
    results, at = [], 0
    for _ in commands:
        certified, count = fields[at] == "1", int(fields[at + 1])
        at += 2
        words = fields[at:at + count] if count >= 0 else None
        at += max(count, 0)
        results.append((certified, words))
    assert at == len(fields)
    return results


def certified_rows(folder, text=None, before=""):
    results = read_all(list(ROWS.values()), folder, text, before)
    return {name for name, (certified, _) in zip(ROWS, results) if certified}


def policy(command, cwd, engine=None):
    done = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-p", str(engine or ROOT / ENGINE), "--policy"],
                          input=json.dumps({"command": command, "cwd": str(cwd)}).encode(), capture_output=True,
                          env=environment(cwd), cwd=cwd, timeout=60)
    assert done.returncode == 0, done.stderr
    record = json.loads(done.stdout)
    return record["decision"] + "/" + record["reason"]


SILENT = "no_opinion/not_explicit_operation"


# ---------------------------------------------------------------------------
# Rows


def test_accepted_rows_get_no_opinion(tmp_path):
    seen = {name: policy(command, tmp_path) for name, command in ACCEPTED.items()}
    assert seen == dict.fromkeys(ACCEPTED, SILENT)


def test_refused_rows_keep_their_reason(tmp_path):
    seen = {name: policy(command_of(row), tmp_path) for name, row in REFUSED.items()}
    assert seen == {name: "deny/" + reason_of(row) for name, row in REFUSED.items()}


def test_reader_certifies_only_the_accepted_rows(tmp_path):
    # N88 fits the list; the rule for a shell name denies it before the reader.
    assert certified_rows(tmp_path) == set(ACCEPTED) | {"N88"}


def test_trailing_newlines_are_dropped_and_the_size_limit_holds(tmp_path):
    longest = "grep 'a|rm' "
    longest += "x" * (6000 - len(longest))
    assert policy(ACCEPTED["P1"] + "\n\n", tmp_path) == SILENT
    assert policy(longest, tmp_path) == SILENT
    assert policy(longest + "x", tmp_path) == "deny/unsupported_syntax"
    assert [certified for certified, _ in read_all([longest, longest + "x"], tmp_path)] == [True, False]


def test_shell_adapter_is_silent_only_for_the_accepted_rows(tmp_path):
    env = environment(tmp_path)
    for name, command in ACCEPTED.items():
        assert shell_run(env, tmp_path, command) == (0, b"", b""), name
    for name in ("N1", "N5", "N17", "N54", "N68", "F1a"):
        status, stdout, _ = shell_run(env, tmp_path, command_of(REFUSED[name]))
        assert status == 0 and b"(reason=hidden_separator)" in stdout, name


HISTORICAL_DRIVER = r"""
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
const [modulePath, enginePath] = process.argv.slice(1);
const { createDestructiveCommandGuardHook } = await import(pathToFileURL(modulePath).href);
let callback;
createDestructiveCommandGuardHook({ env: process.env, enginePath })({ on(name, fn) { callback = fn; } });
const out = [];
for (const event of JSON.parse(fs.readFileSync(0, 'utf8'))) out.push(await callback(event, {}) ?? null);
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.parametrize("module", ["optional", "historical"])
def test_omp_modules_are_silent_only_for_the_accepted_rows(module, tmp_path):
    refused = ("N1", "N5", "N17", "N54", "N68", "F1a")
    events = [omp_event(command) for command in ACCEPTED.values()]
    events += [omp_event(command_of(REFUSED[name])) for name in refused]
    if module == "optional":
        results = omp_run([(environment(tmp_path), event, {}) for event in events], tmp_path)
    else:
        # This module starts the policy as a program, so it gets an executable copy.
        engine = tmp_path / "engine.sh"
        engine.write_bytes((ROOT / ENGINE).read_bytes())
        engine.chmod(0o700)
        done = subprocess.run([node(), "--input-type=module", "-e", HISTORICAL_DRIVER, str(ROOT / HISTORICAL), str(engine)],
                              input=json.dumps(events).encode(), env=environment(tmp_path), cwd=tmp_path,
                              capture_output=True, timeout=300)
        assert done.returncode == 0, done.stderr[-2000:]
        results = json.loads(done.stdout)
    assert results[:len(ACCEPTED)] == [None] * len(ACCEPTED)
    for name, result in zip(refused, results[len(ACCEPTED):], strict=True):
        assert result and result["block"] is True and "(reason=hidden_separator)" in result["reason"], name


# ---------------------------------------------------------------------------
# Mutations: name, the edits, the rows newly certified, the rows no longer

BYTES = "[A-Za-z0-9_./,:@%+-]) word="
TEXT_BYTES = r"*[!\ -~]*) return 1 ;; esac"


def admits(byte):
    return (BYTES, f"[A-Za-z0-9_./,:@%+{byte}-]) word=")


ANY_VALUE = ("""  case "${PLAIN_WORDS[$1]}" in -*) return 1 ;; esac\n}""", "}")
ANY_NUMBER = ("""  plain_value_at "$1" && plain_number "${PLAIN_WORDS[$1]}"\n""", """  plain_value_at "$1"\n""")
ANY_GH_OPTION = ("""    [ -n "$takes" ] || return 1\n""", """    [ -n "$takes" ] || continue\n""")
NO_JSON = ("""    [ "$json" -eq 1 ]\n""", "    :\n")
ANY_GIT_OPTION = ("""    if plain_bare_word_is "$at" grep; then""", """    while :; do
      case "${PLAIN_WORDS[$at]:-}" in -[cC]) at=$((at + 2)) ;; -*) at=$((at + 1)) ;; *) break ;; esac
    done
    if plain_bare_word_is "$at" grep; then""")

MUTATIONS = {
    "never certifies": ([("  fi\n  PLAIN_READ=1\n", "  fi\n")], "", " ".join(ACCEPTED) + " N88"),
    # The grammar, one byte at a time.
    "admits *": ([admits("*")], "N17 N83 F2a F2b F3o F3p G1 G2", ""),
    "admits ?": ([admits("?")], "F2d", ""),
    "admits ;": ([admits(r"\;")], "N1", ""),
    "admits &": ([admits(r"\&")], "N2 N4", ""),
    "admits |": ([admits(r"\|")], "N3 N8", ""),
    "admits <": ([admits(r"\<")], "F3j", ""),
    "admits >": ([admits(r"\>")], "N15 N16", ""),
    "admits (": ([admits(r"\(")], "F3a", ""),
    "admits )": ([admits(r"\)")], "F3x", ""),
    "admits {": ([admits("{")], "F3y", ""),
    "admits }": ([admits("}")], "F3b", ""),
    "admits [": ([admits(r"\[")], "F3z", ""),
    "admits ]": ([admits(r"\]")], "F3c", ""),
    "admits $": ([admits(r"\$")], "N14 N25", ""),
    "admits a backslash": ([admits(r"\\")], "F3f", ""),
    "admits #": ([admits(r"\#")], "N23", ""),
    "admits ~": ([admits(r"\~")], "N20", ""),
    "admits !": ([admits(r"\!")], "F3d", ""),
    "admits ^": ([admits(r"\^")], "F3e", ""),
    "admits a backtick": ([admits(r"\`")], "R1 R10", ""),
    "admits a newline": ([admits("$'\\n'"), (TEXT_BYTES, r"*[!\ -~$'\n']*) return 1 ;; esac")], "N5", ""),
    "admits a tab": ([admits("$'\\t'"), (TEXT_BYTES, r"*[!\ -~$'\t']*) return 1 ;; esac")], "F3i", ""),
    "admits non-ASCII bytes": ([admits("\\\u00e9"), (TEXT_BYTES, "*[!\\ -~\u00e9]*) return 1 ;; esac")], "F3k", ""),
    "admits a leading =": ([("""'=') [ -n "$word" ] || return 1; word="$word$ch" ;;""",
                             """'=') word="$word$ch"; kind="${kind:-bare}" ;;""")], "F3g", ""),
    "admits $ in double quotes": ([("""'$'|'`'|'!') return 1 ;;""", """'`'|'!') return 1 ;;""")], "N11 N13 R3", ""),
    "admits ! in double quotes": ([("""'$'|'`'|'!') return 1 ;;""", """'$'|'`') return 1 ;;""")], "N26", ""),
    "admits a backtick in double quotes": ([("""'$'|'`'|'!') return 1 ;;""", """'$'|'!') return 1 ;;""")], "R2", ""),
    "admits an escaped ! in double quotes": ([("""''|'`'|'!') return 1 ;;""", """''|'`') return 1 ;;""")], "F3h", ""),
    "admits an escaped backtick in double quotes": ([("""''|'`'|'!') return 1 ;;""", """''|'!') return 1 ;;""")], "R7", ""),
    "admits an unclosed quote": ([("""  [ -z "$quote" ] || return 1\n""", "")], "R5 R6", ""),
    "drops the size limit": ([(""" && [ "$length" -le "$MAX_COMMAND_CHARS" ] || return 1""", " || return 1")], "R8", ""),
    # The names.
    "drops the command name": ([("  if plain_bare_word_is 0 grep; then", "  if ! plain_bare_word_is 0 git && ! plain_bare_word_is 0 gh; then")],
                               "N27 N28 N29 N30 N31 N32 N35", ""),
    "admits a quoted name": ([("""[ "${PLAIN_KINDS[$1]}" = bare ] && """, "")], "N29 F3l F3m", ""),
    "admits any git command": ([("""      plain_log_words $((at + 1)) || return 1\n    else\n      return 1\n    fi""",
                                 """      plain_log_words $((at + 1)) || return 1\n    fi""")],
                               "N43 N44 N45 N46 N47 N59 N60 N61 N62 N63 N84 N85 F3l", ""),
    "admits any gh command": ([("""      plain_gh_words 3 'release view' || return 1\n    else\n      return 1\n    fi""",
                                """      plain_gh_words 3 'release view' || return 1\n    fi""")], "N78 N79 N80 N81 N82 F3m", ""),
    "admits any git option before the command": ([ANY_GIT_OPTION], "N43 N44 N45 N46 N47 N84 N85", ""),
    # The options and their values.
    "accepts any search option": ([("      -|--*) return 1 ;;\n", "      -|--*) ;;\n"),
                                   ("""*"${rest:0:1}"*) ;; *) return 1 ;; esac""", """*"${rest:0:1}"*) ;; esac""")],
                                  "N36 N37 N38 N39 N40 N41 N42 N48 N49 N50 N51 N52 N53 A6", ""),
    "accepts a value attached to -e": ([("            e) plain_value_at", "            e?*) break ;;\n            e) plain_value_at")],
                                       "A3", ""),
    "reads -A, -B, -C and -m as options with no value": ([("""            [ABCm]) plain_number_at "$i" || return 1; i=$((i + 1)); break ;;""",
                                                           "            [ABCm]) break ;;")], "F3w A4", ""),
    "accepts any log option": ([("""      -*) plain_number "${word#-}" || return 1 ;;\n""", "")], "N54 N55 N56 N58 A1 A5", ""),
    "accepts any gh option": ([ANY_GH_OPTION], "N64 N65 N66 N69 N70 F3u A7 A9 A10", ""),
    "accepts any gh option and its value": ([("""    [ -n "$takes" ] || return 1\n""",
                                              """    [ -n "$takes" ] || { ! plain_value_at "$i" || i=$((i + 1)); continue; }\n""")],
                                            "N64 N65 N66 N68 N71 N72 N73 N74 N77 F3u A7 A9 A10", ""),
    "accepts any gh option and drops the need for --json": ([ANY_GH_OPTION, NO_JSON],
                                                            "N64 N65 N66 N67 N69 N70 F3r F3u A2 A7 A9 A10", ""),
    "accepts an abbreviated log option": ([("--first-parent|", "--first*|")], "A1", ""),
    "accepts an abbreviated gh option": ([("      --json) ", "      --js*) ")], "A2", ""),
    "accepts git grep file filters": ([(""" [ "$filters" -eq 1 ] || return 1 ;;""", " ;;")], "A8", ""),
    "accepts a limit everywhere": ([("""case "$entry" in 'pr list'|'run list') takes=number ;; esac""", "takes=number")], "A9", ""),
    "accepts a value that starts with -": ([ANY_VALUE], "N86 F3n F3s", ""),
    "accepts a word for a number": ([ANY_NUMBER], "F3q A4", ""),
    "accepts any word for a number": ([ANY_VALUE, ANY_NUMBER], "N86 F3n F3q F3s A4", ""),
    "accepts a value for --paginate": ([("""      [ "$word" = "$name" ] || return 1\n      continue""", "      continue")], "F3t", ""),
    "accepts = after a short gh option": ([("""      -*) name="$word" ;;""", """      -*) name="${word%%=*}" ;;""")], "F3u", ""),
    "drops the need for --json": ([NO_JSON], "F3r", ""),
    "drops the endpoint pattern": ([("""          [[ "$word" =~ $PLAIN_ENDPOINT_RE ]] || return 1\n""", "")], "N75 N76", ""),
    "accepts a .. endpoint segment": ([("""          case "${word%%\\?*}/" in */../*) return 1 ;; esac\n""", "")], "F6", ""),
    "accepts two endpoints": ([("""    [ "$endpoints" -eq 1 ]""", """    [ "$endpoints" -ge 1 ]""")], "F3v", ""),
    "drops the format table": ([("""[[ "${word#*=}" =~ $PLAIN_FORMAT_RE ]] || return 1 ;;""", ";;")], "N57 F1a F1b F1c F1d F1e", ""),
    "drops the repository pattern": ([("""[[ "$value" =~ $PLAIN_REPO_RE ]] || return 1 ;;""", ";;")], "F5a", ""),
    "accepts a URL operand": ([("""case "$word" in *://*) return 1 ;; esac""", ":")], "F5b", ""),
}


@pytest.mark.parametrize("name", MUTATIONS)
def test_mutation_changes_exactly_its_rows(name, tmp_path):
    edits, gained, lost = MUTATIONS[name]
    assert certified_rows(tmp_path) == set(ACCEPTED) | {"N88"}
    text = edited(engine_text(), edits)
    seen = certified_rows(tmp_path, text)
    expected = set(ACCEPTED) | {"N88"}
    print(f"{name}: newly certified {sorted(seen - expected)}, no longer certified {sorted(expected - seen)}")
    assert (seen - expected, expected - seen) == (set(gained.split()), set(lost.split()))
    # The same rows through the whole engine, where the reader's answer decides.
    copy = tmp_path / "engine.sh"
    copy.write_text(text, encoding="utf-8")
    for row in sorted(seen - expected):
        if row in REFUSED:
            want = SILENT if reason_of(REFUSED[row]) == HIDDEN else "deny/" + reason_of(REFUSED[row])
            assert policy(ROWS[row], tmp_path, copy) == want, row
    for row in sorted((expected - seen) & set(ACCEPTED)):
        assert policy(ROWS[row], tmp_path, copy) == "deny/" + HIDDEN, row


def test_a_reader_that_always_certifies_shows(tmp_path):
    copy = tmp_path / "engine.sh"
    copy.write_text(edited(engine_text(), [("""  read_plain_words "$1" || return 1\n  if plain""", "  PLAIN_READ=1; return 0\n  if plain")]))
    seen = {row: policy(ROWS[row], tmp_path, copy) for row in ("K1", "K5b", "N1", "N5", "N35")}
    # K1 and K5b hold an expansion the guard also reads whole. That reading finds
    # the removal, so it denies whatever the reader said of the first one.
    whole = {"K1": "deny/unsafe_rm", "K5b": "deny/removal_beside_variable_command"}
    assert seen == {**dict.fromkeys(seen, SILENT), **whole}


def test_the_reader_runs_after_the_carrier_rule(tmp_path):
    copy = tmp_path / "engine.sh"
    copy.write_text(edited(engine_text(), [("""  if find_carrier "$text"; then\n""", """  plain_read_command "$text"
  [ "$PLAIN_READ" -eq 0 ] || policy_no_opinion
  if find_carrier "$text"; then\n""")]))
    assert policy(ROWS["N88"], tmp_path) == "deny/removal_beside_shell"
    assert policy(ROWS["N88"], tmp_path, copy) == SILENT


def test_explicit_judgment_takes_precedence_over_a_plain_read(tmp_path):
    # Supply the prior judgment independently of the reader, then remove
    # only the condition that checks it.
    copy = tmp_path / "engine.sh"
    judged = edited(engine_text(), [("saw_explicit=0 saw_worktree=0", "saw_explicit=1 saw_worktree=0")])
    copy.write_text(judged)
    assert policy(ACCEPTED["P1"], tmp_path, copy) == "deny/" + HIDDEN
    copy.write_text(edited(judged, [('    [ "$saw_explicit" -eq 0 ] && [ "$PLAIN_READ" -eq 1 ]',
                                    '    [ "$PLAIN_READ" -eq 1 ]')]))
    assert policy(ACCEPTED["P1"], tmp_path, copy) == SILENT


# A quoted assignment in front of a plain read. The last two hold an expansion the
# guard also reads whole, so the plain read check runs in every reading.
IN_FRONT = ('X="a;b" ', 'X="${x//";"/_}" ', 'X="${x// /_}" ')


@pytest.mark.parametrize("front", IN_FRONT)
def test_a_quoted_assignment_in_front_of_a_plain_read_denies(front, tmp_path):
    seen = {name: policy(front + command, tmp_path) for name, command in ACCEPTED.items()}
    assert seen == dict.fromkeys(ACCEPTED, "deny/" + HIDDEN)
    # A check that skips what stands in front makes every one of them silent.
    copy = tmp_path / "engine.sh"
    copy.write_text(edited(engine_text(), [("""    plain_read_command "$text"\n""",
                                            """    plain_read_command "${text#*=*\\" }"\n""")]))
    seen = {name: policy(front + command, tmp_path, copy) for name, command in ACCEPTED.items()}
    assert seen == dict.fromkeys(ACCEPTED, SILENT)


def test_letter_case_counts_whatever_the_shell_setting(tmp_path):
    expected = set(ACCEPTED) | {"N88"}
    leaked = "shopt -s nocasematch\n"
    reset = DRIVER.replace("""  plain_read_command "$text"\n""", """  shopt -s nocasematch\n  plain_read_command "$text"\n""")
    assert reset != DRIVER
    looped = leaked + reset + "exit 0\n"
    assert certified_rows(tmp_path, before=looped) == expected
    text = edited(engine_text(), [("""  shopt -u nocasematch\n  read_plain_words""", "  read_plain_words")])
    changed = certified_rows(tmp_path, text, looped) - expected
    print(f"without the reset: {sorted(changed)}")
    assert {"N41", "N49"} <= changed


# ---------------------------------------------------------------------------
# The reader's words against the shells' words

ALPHABET = "a'\"\\ ;-$*"
BASHES = ["/bin/bash", "/opt/homebrew/bin/bash", "/usr/local/bin/bash"]
ZSHES = ["/bin/zsh", "/usr/bin/zsh"]
STAND_INS = "".join(f"{name}() {{ printf '%s\\0' {name} \"$#\" \"$@\"; }}\n" for name in ("grep", "git", "gh"))


def shells():
    """{version line: command}: every bash and zsh here, one per version."""
    found = {}
    for path in BASHES + ZSHES:
        if not os.access(path, os.X_OK):
            continue
        flags = ["-f"] if path in ZSHES else ["--noprofile", "--norc"]
        version = subprocess.run([path, "--version"], env={"LC_ALL": "C"}, check=True,
                                 capture_output=True, text=True, timeout=30).stdout.splitlines()[0]
        found.setdefault(version, [path, *flags])
    assert any(command[0] in BASHES for command in found.values())
    for name, prefix in (("bash 3.2", "GNU bash, version 3.2."), ("bash 5", "GNU bash, version 5."), ("zsh", "zsh ")):
        if not any(version.startswith(prefix) for version in found):
            warnings.warn(f"SKIPPED {name}: shell unavailable for word comparison", pytest.PytestWarning, stacklevel=2)
    return found


def shell_records(command, texts, folder):
    """What the stand-ins record when the shell runs each text on its own line."""
    empty = folder / "empty"
    empty.mkdir(exist_ok=True)
    script = folder / "texts.sh"
    script.write_text(STAND_INS + "".join(text + "\n" for text in texts), encoding="utf-8")
    done = subprocess.run([*command, str(script)], cwd=empty, env={"PATH": str(empty), "HOME": str(empty), "LC_ALL": "C"},
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=1200)
    assert done.returncode == 0 and not done.stderr, (command, done.stderr[-2000:])
    assert not list(empty.iterdir())
    return done.stdout


def expected_records(readings):
    return b"".join(b"".join(field.encode() + b"\0" for field in (words[0], str(len(words) - 1), *words[1:]))
                    for words in readings)


def test_shells_read_the_accepted_rows_as_the_reader_does(tmp_path):
    readings = [words for _, words in read_all(list(ACCEPTED.values()), tmp_path)]
    assert all(readings)
    for version, command in shells().items():
        assert shell_records(command, ACCEPTED.values(), tmp_path) == expected_records(readings), version


def generated(longest):
    return ["grep " + "".join(letters) for length in range(1, longest + 1)
            for letters in itertools.product(ALPHABET, repeat=length)]


def test_shells_read_generated_strings_as_the_reader_does(tmp_path):
    texts = generated(int(os.environ.get("PLAIN_READS_LENGTH", "5")))
    results = read_all(texts, tmp_path)
    # Every string the reader can split is compared, those with an option it then
    # refuses too, so the certified strings are a part of the compared ones.
    readings = [(text, words) for text, (_, words) in zip(texts, results) if words is not None]
    certified = sum(certified for certified, _ in results)
    assert all(words is not None for certified, words in results if certified)
    print(f"generated {len(texts)}, certified {certified}, split and compared {len(readings)}")
    assert certified > len(texts) // 100
    expected = expected_records(words for _, words in readings)
    for version, command in shells().items():
        got = shell_records(command, [text for text, _ in readings], tmp_path)
        print(f"compared {len(readings)} in {version}: {'equal' if got == expected else 'DIFFERENT'}")
        assert got == expected, version


WRONG_READERS = {
    "drops a backslash before a letter": ("""              *) word="$word$ch$next" ;;""", """              *) word="$word$next" ;;"""),
    "keeps a backslash before a quote, a backslash or a $": ("""word="$word$next" ;;\n              ''|""", """word="$word$ch$next" ;;\n              ''|"""),
    "loses an empty quoted word": ("""      "'") quote=single; kind=quoted ;;""", """      "'") quote=single; [ -z "$word" ] || kind=quoted ;;"""),
    "ends a word at a closing quote": ("""          '"') quote="" ;;""", """          '"') quote=""; text="${text:0:$i} ${text:$i}"; length=$((length + 1)) ;;"""),
}


@pytest.mark.parametrize("name", WRONG_READERS)
def test_the_comparison_shows_a_wrong_reader(name, tmp_path):
    results = read_all(generated(4), tmp_path, edited(engine_text(), [WRONG_READERS[name]]))
    readings = [(text, words) for text, (_, words) in zip(generated(4), results) if words is not None]
    got = shell_records(["/bin/bash", "--noprofile", "--norc"], [text for text, _ in readings], tmp_path)
    assert got != expected_records(words for _, words in readings)
