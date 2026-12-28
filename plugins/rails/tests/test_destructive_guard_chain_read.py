"""The guard log's chain_read field, on hidden_separator lines only.

It says yes when the denied command is a chain of plain reads, else no. It is
logging: no decision reads it.

* Rows. Each group of commands runs through the shell adapter and its real
  engine; every one is denied hidden_separator, and its log line ends with the
  answer the row expects. A command under NO has one fault: without it the
  answer is yes.
* Place. The field stands on no other reason's line, in both logs, last. Each
  writer refuses another value or another reason, and the OMP adapter's lines
  never hold it.
* No answer. A fault, stray output, an over-long command or a late start leaves
  the field out; the line and the denial stay.
* Decisions. The bytes of rails 0.4.1 are rebuilt from the current guard by
  undoing CHANGES and cutting the new block, and must hash to their digest. The
  two files then give the same stdout, exit status, stderr and log line, but for
  the field, on every row here and in the plain read tables.

Commands are data. Nothing here runs one: the guard reads it and denies it.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
import subprocess
import time

import pytest

from test_destructive_guard_default_log import (LINE, SESSION, environment, lines_of, log_in, omp_event, omp_run, shell_run,
                                                standin)
from test_destructive_guard_default_log import writer_program as default_writer
from test_destructive_guard_log_equivalence import ENGINE, ROOT, region
from test_destructive_guard_log_equivalence import writer_program as seat_writer
from test_destructive_guard_plain_reads import ROWS, edited, engine_text, generated

HIDDEN = "hidden_separator"
MARKER = "ZZMARKERZZ"
G = "grep -e 'a|rm' /x/f"

# group: (commands answered yes, commands answered no)
GROUPS = {
    "connectors": ([
        f"{G} | head -5",
        f"{G} && git log --oneline",
        f"{G} ; {G}",
        f"{G};head /x/f|wc -l&&tail /x/f",
        f"{G}   |   wc -l   ;   {G}",
        f"git -C /x log --format='%h|rm' -n 3 | head -2 && {G} | wc -l; tail -n 1 /x/f",
        "gh pr list -R o/r --json number,name --jq '.[] | {number,name}' | head -n 3",
    ], [
        f"{G} || {G}",
        f"{G} |& head",
        f"{G} & {G}",
        f"{G} ;; {G}",
        f"{G}\n{G}",
        f"{G} ;",
        f"; {G}",
        f"{G} | | head",
        f"{G} |\thead",
        f"{G}\t| head",
    ]),
    "quotes": ([
        "grep -e 'a;b|rm&&c' /x/f | head",
        'grep -e "a;b|rm&&c" /x/f | head',
        "grep -e 'a\"|rm' /x/f | head",
        "grep -e \"a'|rm\" /x/f | head",
        'grep -e "a\\"|rm" /x/f | head',
        'grep -e "a|rm\\\\" /x/f | head',
        "grep -e 'a|rm\\' /x/f | head",
    ], [
        "grep -e a\\|rm /x/f | head",
        f"{G} | head \\-5",
        f'{G} "/x/$v" | head',
        f'{G} "/x/b!" | head',
    ]),
    "head, tail and wc": ([
        "head 'a|rm'",
        "head -n 5 -c 3 -2 /x/f 'a|rm' /x/g",
        "tail -c 3 -n 5 'a|rm'",
        "tail -n +3 'a|rm'",
        "tail -999999 'a|rm'",
        "wc 'a|rm'",
        "wc -lw -c -m 'a|rm' /x/f",
        f"{G} | tail",
    ], [
        "head -n5 'a|rm'",
        "head -n x 'a|rm'",
        "head -n +5 'a|rm'",
        "head -n '5' 'a|rm'",
        "head '-n' 5 'a|rm'",
        "head '-5' 'a|rm'",
        "head -1234567 'a|rm'",
        "head -n 5 -n 5 'a|rm'",
        "head -5 -6 'a|rm'",
        "head -q 'a|rm'",
        "head -- 'a|rm'",
        "head - 'a|rm'",
        "head 'a|rm' -5",
        "head 'a|rm' '-x'",
        f"{G} | head -n",
        "tail -f 'a|rm'",
        "tail -F 'a|rm'",
        "tail -r 'a|rm'",
        "tail -5f 'a|rm'",
        "tail +5 'a|rm'",
        "tail -c +5 'a|rm'",
        "tail -n ++5 'a|rm'",
        "wc -L 'a|rm'",
        "wc -ll 'a|rm'",
        "wc -l -l 'a|rm'",
        "wc '-l' 'a|rm'",
        "wc --lines 'a|rm'",
        "wc - 'a|rm'",
        "wc 'a|rm' -l",
        f"{G} | 'head' -5",
        f"{G} | /usr/bin/head -5",
        f"{G} | head -5 /x/f",
        f"{G} | wc -l /x/f",
    ]),
    "other elements": ([], [
        f"rm -f ./old.txt; {G}",
        f"{G}; rm -f ./old.txt",
        f"{G}; rm -f ./old.txt; {G}",
        f"cd /x && {G}",
        f"printf x; {G}",
        f"{G} | python3 -",
        f"{G} 2>/dev/null | head",
        f"{G} | head > /x/out",
        f"{G} | head $v",
        f"{G} | head *",
        f"{G} | grep -f /x/f",
    ]),
}
CHAIN_ROWS = [command for yes, no in GROUPS.values() for command in yes + no]
assert len(set(CHAIN_ROWS)) == len(CHAIN_ROWS), "duplicate command"

# Two refused commands that hold no removal, with the reason each keeps.
SYNTHETIC = {
    'bash /x/checks.sh > /x/out 2>&1; echo "* done *"; grep -e FAIL /x/out | tail': "removal_beside_shell",
    "cat > /x/note.md <<'E'\n* one\nE\ncat > /x/more.md <<'E'\n* two\nE": "removal_beside_heredoc",
}


# ---------------------------------------------------------------------------
# Runs of the shell adapter


@pytest.fixture(scope="module")
def work(tmp_path_factory):
    """A repository, so that a removal of a file in it is accepted by itself."""
    folder = tmp_path_factory.mktemp("work").resolve()
    subprocess.run(["git", "init", "-q", str(folder)], env=environment(folder), check=True, timeout=30)
    (folder / "old.txt").write_text("x")
    return folder


def logged(folder, cwd, command, seat=False, **options):
    """One hook call with its own log: (its result, the lines it left)."""
    # A line whose append does not finish in time is dropped, so a denial that
    # left no line is run again; a line that is always missing stays missing.
    for attempt in range(3):
        place = folder / str(attempt)
        place.mkdir(parents=True)
        env = environment(folder, **{"SEAT_SCRATCH" if seat else "XDG_STATE_HOME": place})
        result = shell_run(env, cwd, command, **options)
        lines = lines_of(place / "guard.log" if seat else log_in(place))
        if lines or not result[1]:
            break
    return result, lines


def run_all(folder, cwd, commands, **options):
    with ThreadPoolExecutor(4) as pool:
        return dict(zip(commands, pool.map(lambda item: logged(folder / str(item[0]), cwd, item[1], **options),
                                           enumerate(commands))))


def reason_in(result):
    found = re.search(rb"\(reason=([a-z_]+)\)", result[1])
    return found[1].decode() if found else "silent"


def answer(lines):
    """The one line's chain_read, or None; the line must be whole and alone."""
    assert len(lines) == 1, f"expected one log line, found {len(lines)}"
    assert LINE.fullmatch(lines[0]), f"the line is outside its grammar: {lines[0]!r}"
    return json.loads(lines[0]).get("chain_read")


@pytest.fixture(scope="module")
def observed(tmp_path_factory, work):
    return run_all(tmp_path_factory.mktemp("rows"), work, CHAIN_ROWS)


@pytest.mark.parametrize("group", GROUPS)
def test_a_chain_of_plain_reads_is_yes_and_anything_else_no(group, observed):
    yes, no = GROUPS[group]
    assert {command: reason_in(observed[command][0]) for command in yes + no} == dict.fromkeys(yes + no, HIDDEN)
    seen = {command: answer(observed[command][1]) for command in yes + no}
    wrong = {command: got for command, got in seen.items() if got != ("yes" if command in yes else "no")}
    assert not wrong, f"wrong answers: {wrong}"


def test_no_command_text_reaches_the_line(tmp_path, work):
    command = f"grep -e 'a|rm' /x/{MARKER} | head"
    for seat in (False, True):
        _, lines = logged(tmp_path / str(seat), work, command, seat=seat)
        assert len(lines) == 1, f"expected one log line, found {len(lines)}"
        assert MARKER.encode() not in lines[0], "command text reached the log"
        assert json.loads(lines[0])["chain_read"] == "yes"


def test_both_logs_carry_the_field_last(tmp_path, work):
    for name, seat, keys in (("default", False, ["timestamp", "code", "word", "session"]),
                             ("seat", True, ["timestamp", "event", "code", "class", "cwd", "word"])):
        for command, want in ((f"{G} | head", "yes"), (f"{G} | sort", "no")):
            _, lines = logged(tmp_path / (name + want), work, command, seat=seat)
            rows = [json.loads(line) for line in lines]
            assert [list(row) for row in rows] == [keys + ["chain_read"]], f"{name}: {rows}"
            assert rows[0]["chain_read"] == want


def test_no_other_reason_carries_the_field(tmp_path, work):
    commands = {**SYNTHETIC, "rm -rf /": "unsafe_rm", "grep -e rm -e bash /x/f | head": "removal_beside_shell"}
    for seat in (False, True):
        for command, (result, lines) in run_all(tmp_path / str(seat), work, list(commands), seat=seat).items():
            assert reason_in(result) == commands[command]
            assert len(lines) == 1, f"{commands[command]}: expected one log line, found {len(lines)}"
            assert "chain_read" not in json.loads(lines[0]), f"{commands[command]}: the field is on the line"


def test_the_omp_adapter_never_writes_the_field(tmp_path):
    seat = tmp_path / "seat"
    seat.mkdir()
    command = f"{G} | head"
    results = omp_run([(environment(tmp_path, XDG_STATE_HOME=tmp_path / "state"), omp_event(command), {}),
                       (environment(tmp_path, SEAT_SCRATCH=seat), omp_event(command), {})], tmp_path)
    assert all("(reason=hidden_separator)" in result["reason"] for result in results)
    for lines in (lines_of(log_in(tmp_path / "state")), lines_of(seat / "guard.log")):
        assert len(lines) == 1 and "chain_read" not in json.loads(lines[0])


@pytest.mark.parametrize("name", ["seat", "default"])
def test_the_writer_checks_the_value_and_the_reason(name, tmp_path):
    cases = [(HIDDEN, "yes", 0), (HIDDEN, "no", 0), (HIDDEN, "", 0), ("unsafe_rm", "", 0),
             ("unsafe_rm", "yes", 1), ("removal_beside_shell", "no", 1), ("hidden_separators", "yes", 1)]
    cases += [(HIDDEN, value, 1) for value in ("YES", "y", "yes\n", " no", "yesno", "maybe", G, '"')]
    for index, (code, value, status) in enumerate(cases):
        place = tmp_path / str(index)
        place.mkdir()
        if name == "seat":
            program, log = seat_writer("shell"), place / "guard.log"
            args = [place, "guard.log", "deny", code, "other", "/cwd", "grep", "", value]
        else:
            program, log = default_writer("shell"), log_in(place)
            args = ["/", place, code, "grep", SESSION, "", value]
        for _ in range(3):
            done = subprocess.run(["/usr/bin/perl", "-e", program, "--", *map(str, args)], env={}, capture_output=True,
                                  stdin=subprocess.DEVNULL, timeout=30)
            if done.returncode == status:
                break
        lines = lines_of(log)
        assert (done.returncode, len(lines)) == (status, 1 - status), f"{code} with {value!r}: {done.returncode}, {lines}"
        if lines:
            assert json.loads(lines[0]).get("chain_read", "") == value


# ---------------------------------------------------------------------------
# No answer


LATE = '  [ "$SECONDS" -lt "$CHAIN_LATEST_SECOND" ] || return 1\n'
ALLOW = """printf '%s' '{"hookSpecificOutput":{"permissionDecision":"allow"}}'"""
# name: (what the computation does first, the field it may leave)
FAULTS = {
    "exits": ("exit 7", None),
    "answers, then fails": ("printf yes; exit 7", None),
    "reads an unset variable": (': "$NO_SUCH_VARIABLE"', None),
    "prints an allow": (ALLOW, None),
    "prints a deny": (ALLOW.replace("allow", "deny") + "; exit 0", None),
    "prints beside the answer": ("printf x", None),
    "has no jq": ("JQ_BIN=/x/none", None),
    "writes to stderr": ("printf x >&2", "yes"),
    "is slow": ("/bin/sleep 2", "yes"),
}


def test_a_fault_leaves_the_field_out_and_changes_nothing_else(tmp_path, work):
    command = f"{G} | head"
    want, lines = logged(tmp_path / "control", work, command)
    assert reason_in(want) == HIDDEN and answer(lines) == "yes"
    for index, (name, (body, field)) in enumerate(FAULTS.items()):
        copy = tmp_path / f"{index}.sh"
        copy.write_text(edited(engine_text(), [(LATE, LATE + f"  {body}\n")]), encoding="utf-8")
        got, lines = logged(tmp_path / str(index), work, command, engine=copy)
        assert got == want, f"{name}: the denial changed"
        assert answer(lines) == field, f"{name}: the field is {answer(lines)}"


def longest(size):
    """A chain of exactly SIZE characters, with as many elements as fit."""
    command = f"{G};" + "wc;" * ((size - len(G) - 6) // 3) + "wc "
    return command + "x" * (size - len(command))


def test_an_over_long_or_late_computation_leaves_the_field_out(tmp_path, work):
    quick, late = tmp_path / "quick.sh", tmp_path / "late.sh"
    quick.write_text(standin(HIDDEN))
    # Later than the limit, still inside the engine's own budget.
    late.write_text(standin(HIDDEN, before="/bin/sleep 5\n"))
    assert len(longest(4096)) == 4096
    for name, command, engine, want in (("at the limit", longest(4096), quick, "yes"),
                                        ("trailing newlines", longest(4096) + "\n\n", quick, "yes"),
                                        ("over the limit", longest(4097), quick, None),
                                        ("late", f"{G} | head", late, None)):
        result, lines = logged(tmp_path / name, work, command, args=["--adapter-policy", engine])
        assert reason_in(result) == HIDDEN
        assert answer(lines) == want, f"{name}: the field is {answer(lines)}"


def test_the_longest_chain_leaves_the_hook_most_of_its_time(tmp_path, work):
    """The hook is stopped at 10 seconds; the fast engine leaves the computation's own time."""
    quick = tmp_path / "quick.sh"
    quick.write_text(standin(HIDDEN))
    times = {}
    for size in (4096, 4097):
        start = time.monotonic()
        _, lines = logged(tmp_path / str(size), work, longest(size), args=["--adapter-policy", quick])
        times[size] = time.monotonic() - start
        assert answer(lines) == ("yes" if size == 4096 else None)
    print(f"the hook took {times[4096]:.2f} s with the field and {times[4097]:.2f} s without it")
    assert times[4096] < 5


# ---------------------------------------------------------------------------
# Decisions: rails 0.4.1 rebuilt, and compared


RELEASED_SHA256 = "94dab8341de37c47c60b55af5521aa5f71bf1f739b8a3bfe2cede84a4f6d5adb"
CHECK = r'''$chain = "" unless defined $chain;
exit 1 unless $chain eq "" || ($chain =~ /\A(?:yes|no)\z/ && $code eq "hidden_separator");
'''
# place: the edits (released text, current text) made there.
CHANGES = {
    "comments": [
        ("# worktree removal whose failed check the engine named also holds that name.\n",
         "# worktree removal whose failed check the engine named also holds that name,\n"
         "# and a hidden_separator line also holds chain_read, yes or no: whether the\n"
         "# command is a chain of plain reads (chain_read_verdict). No decision reads it.\n"),
        ("# CODE CLASS CWD WORD [DETAIL]. BASE must be an existing absolute directory.\n",
         "# CODE CLASS CWD WORD [DETAIL [CHAIN]]. BASE must be an existing absolute directory.\n"),
        ("# marker for anything else), and DETAIL at most 32 characters of [a-z_]; any\n",
         "# marker for anything else), DETAIL at most 32 characters of [a-z_], and CHAIN\n"
         "# empty, or yes or no when CODE is hidden_separator; any\n"),
        ("# when DETAIL is not empty; strings are\n",
         "# when DETAIL is not empty, then chain_read when CHAIN is not empty; strings are\n"),
        ("# OMP adapter's DEFAULT_WRITER. Arguments: BASE SUB CODE WORD SESSION [DETAIL].\n",
         "# OMP adapter's DEFAULT_WRITER. Arguments: BASE SUB CODE WORD SESSION [DETAIL\n"
         "# [CHAIN]], the last two as above; the OMP adapter passes no CHAIN.\n"),
        ("# then detail when DETAIL is not empty; each value is checked against its grammar, so none needs escaping. A child\n",
         "# then detail when DETAIL is not empty, then chain_read when CHAIN is not empty;\n"
         "# each value is checked against its grammar, so none needs escaping. A child\n"),
    ],
    "SEAT_SCRATCH writer": [
        ("my ($base, $name, $event, $code, $class, $cwd, $word, $detail) = @ARGV;\n",
         "my ($base, $name, $event, $code, $class, $cwd, $word, $detail, $chain) = @ARGV;\n" + CHECK),
        (r'  . ($detail eq "" ? "" : ",\"detail\":" . json_string($detail)) . "}\n";' '\n',
         r'  . ($detail eq "" ? "" : ",\"detail\":" . json_string($detail))' '\n'
         r'  . ($chain eq "" ? "" : ",\"chain_read\":" . json_string($chain)) . "}\n";' '\n'),
    ],
    "default writer": [
        ("my ($base, $sub, $code, $word, $session, $detail) = @ARGV;\n",
         "my ($base, $sub, $code, $word, $session, $detail, $chain) = @ARGV;\n" + CHECK),
        (r'    . ($detail eq "" ? "" : ",\"detail\":\"$detail\"") . "}\n";' '\n',
         r'    . ($detail eq "" ? "" : ",\"detail\":\"$detail\"")' '\n'
         r'    . ($chain eq "" ? "" : ",\"chain_read\":\"$chain\"") . "}\n";' '\n'),
    ],
    "guard_log_append": [
        ('  local cwd="" word="<unrecorded>" seat=""\n',
         '  local cwd="" word="<unrecorded>" seat="" chain=""\n'),
        ('  if [ -n "$seat" ]; then\n'
         '    guard_log_class "$2"\n',
         "  # Anything but yes or no is a computation that did not finish: no key.\n"
         '  [ "$2" != hidden_separator ] || chain="$(chain_read_verdict 2>/dev/null)" || chain=""\n'
         '  case "$chain" in yes|no) ;; *) chain="" ;; esac\n'
         '  if [ -n "$seat" ]; then\n'
         '    guard_log_class "$2"\n'),
        ('"$GUARD_LOG_CLASS" "$cwd" "$word" "${3:-}" </dev/null',
         '"$GUARD_LOG_CLASS" "$cwd" "$word" "${3:-}" "$chain" </dev/null'),
        ('"$word" "$GUARD_LOG_SESSION" "${3:-}" </dev/null',
         '"$word" "$GUARD_LOG_SESSION" "${3:-}" "$chain" </dev/null'),
    ],
}
BLOCK_START, BLOCK_END = "\n# The guard log's chain_read, on hidden_separator lines only", "\nrun_policy() {\n"


def block():
    return region(engine_text(), BLOCK_START, BLOCK_END)


def released_text():
    text = edited(engine_text(), [(current, released) for edits in CHANGES.values() for released, current in edits])
    text = edited(text, [(block(), "")])
    digest = hashlib.sha256(text.encode()).hexdigest()
    assert digest == RELEASED_SHA256, f"a byte outside CHANGES and the new block differs from rails 0.4.1 ({digest})"
    return text


def test_only_logging_code_differs_from_the_released_guard():
    released, current = released_text(), engine_text()
    places = {"SEAT_SCRATCH writer": region(current, "GUARD_LOG_WRITER='\n", "\n'\n"),
              "default writer": region(current, "GUARD_DEFAULT_LOG_WRITER='\n", "\n'\n"),
              "guard_log_append": region(current, "\nguard_log_append() {", "\n}\n")}
    assert sorted(CHANGES) == sorted([*places, "comments"])
    for place, edits in CHANGES.items():
        for old, new in edits:
            if place == "comments":
                assert all(line.startswith("#") for line in (old + new).splitlines())
            else:
                assert new in places[place], f"an edit is outside {place}"
    # The new block defines functions and constants with names of its own, and
    # assigns to nothing else.
    names, function = set(), None
    for line in block().splitlines():
        code = line.strip().replace("HOME=/dev/null ", "")  # set for the one jq call
        if not code or code.startswith("#"):
            continue
        if function is None:
            opened = re.fullmatch(r"(chain_[a-z_]+)\(\) \{(?: # [A-Z ]+)?", line)
            constant = re.fullmatch(r"(CHAIN_[A-Z_]+)=[0-9]+", line)
            assert opened or constant, f"the new block holds more than new names: {line!r}"
            names.add((opened or constant)[1])
            function, own = (opened[1], set()) if opened else (None, set())
        elif line == "}":
            function = None
        else:
            assert line.startswith("  "), f"{function}: {line!r}"
            assert not re.search(r"\(\) *[{(]|\b(?:set|shopt|trap|unset|export|readonly|declare|typeset|eval|source|exec|read)\b", code), line
            if code.startswith("local "):
                own |= set(re.findall(r"(?<= )([a-z]+)(?==| |$)", code))
            assigned = set(re.findall(r"(?:^|[;|&({] *|\) |local )([A-Za-z_][A-Za-z0-9_]*)=(?!=)", code))
            assert assigned <= own, f"{function} assigns to a variable that is not its own: {sorted(assigned - own)}"
    assert function is None and len(names) == 8, sorted(names)
    outside = current.replace(block(), "")
    for name in names:
        assert not re.search(rf"\b{name}\b", released), f"{name} is not a new name"
        elsewhere = "\n".join(line for line in outside.splitlines() if not line.startswith("#"))
        used = len(re.findall(rf"\b{name}\b", elsewhere))
        assert used == len(re.findall(rf"\b{name}\b", places["guard_log_append"])) == (name == "chain_read_verdict"), name


def without_field(lines):
    rows = [json.loads(line) for line in lines]
    return [{key: value for key, value in row.items() if key != "timestamp" and (key, row["code"]) != ("chain_read", HIDDEN)}
            for row in rows]


def test_decisions_are_those_of_the_released_guard(tmp_path, work, observed):
    # The current guard first: every chain here is still denied.
    silent = [command for command in CHAIN_ROWS if reason_in(observed[command][0]) != HIDDEN]
    assert not silent, f"no longer denied: {silent}"
    copy = tmp_path / "released.sh"
    copy.write_text(released_text(), encoding="utf-8")
    commands = list(dict.fromkeys([*CHAIN_ROWS, *SYNTHETIC, *ROWS.values()]))
    after = run_all(tmp_path / "after", work, commands)
    before = run_all(tmp_path / "before", work, commands, engine=copy)
    changed = [command for command in commands if before[command][0] != after[command][0]
               or without_field(before[command][1]) != without_field(after[command][1])]
    assert not changed, f"the denial, its message, stderr or its line changed: {changed}"
    assert not any(b"chain_read" in line for _, lines in before.values() for line in lines)
    for command, reason in SYNTHETIC.items():
        assert reason_in(before[command][0]) == reason_in(after[command][0]) == reason
    denied = sum(result[1] != b"" for result, _ in after.values())
    print(f"adapter: {len(commands)} commands, {denied} denied, {len(changed)} changed")


def test_engine_verdicts_are_those_of_the_released_guard(tmp_path, work):
    copy = tmp_path / "released.sh"
    copy.write_text(released_text(), encoding="utf-8")
    # The plain read test's generated strings, up to three characters, each
    # beside a word that makes the policy judge it.
    commands = list(dict.fromkeys([*CHAIN_ROWS, *SYNTHETIC, *ROWS.values(), *(text + " 'a|rm'" for text in generated(3))]))

    def verdict(item):
        engine, command = item
        data = json.dumps({"command": command, "cwd": str(work)}).encode()
        return shell_run(environment(work), work, data=data, engine=engine, args=["--policy"])

    with ThreadPoolExecutor(4) as pool:
        before = list(pool.map(verdict, [(copy, command) for command in commands]))
        after = list(pool.map(verdict, [(None, command) for command in commands]))
    changed = [command for command, old, new in zip(commands, before, after) if old != new]
    assert not changed, f"the verdict, its exit status or stderr changed: {changed}"
    print(f"policy: {len(commands)} commands, {len(set(result[1] for result in after))} verdicts, {len(changed)} changed")
