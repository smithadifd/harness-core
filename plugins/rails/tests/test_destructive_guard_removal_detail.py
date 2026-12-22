"""The failed check a refused worktree removal names, and that naming it decides
nothing.

While CLEANUP_ITEMS_REGISTRY is set, a deny for unsafe_worktree_remove holds
`detail`, one name from a closed list, and for ignored_path also `path`, the
first refused path in a printable form. The two adapters' block messages print
the name with one fixed sentence, and the guard log records the name only.

* Names. One registered, clean, merged worktree; each case breaks one thing and
  expects one name. Each name's case is also run on an engine copy whose
  recorder reports that name as unnamed.
* Path. Newline, quote, escape byte, non-ASCII bytes and length.
* Limits. No detail on an accepted removal, on another reason, or with the
  registry variable unset, and none carried from one segment to the next.
* Adapters. The same names and sentences in all three; any verdict near the
  longer shape is invalid output to the shell adapter. The two OMP suites hold
  the same near misses for their modules.

A mutated engine copy here is the red half of its case: the case's own
expectation must fail on it. The decision and reason of every removal are
pinned by the cleanup-worktree and cleanup-home-repo shell suites.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import pytest

from test_destructive_guard_default_log import (KEYS, SEAT_KEYS, environment, lines_of, log_in, omp_event, omp_run,
                                                shell_run)
from test_destructive_guard_log_equivalence import ENGINE, HISTORICAL, OPTIONAL, ROOT, region

SENTENCES = {
    "not_whole_command": "run the six-word removal as the whole command",
    "path_not_literal": "spell both paths as the registry records them, with no symlink",
    "registry_untrusted": "the cleanup registry file could not be trusted or read",
    "no_registry_row": "no cleanup row is registered for this worktree",
    "other_seat": "the cleanup row for this worktree belongs to another seat",
    "cwd_inside": "the tree to remove is the repository itself, or the command runs inside it",
    "locked": "the worktree is locked",
    "gitdir_mismatch": "the worktree's git pointers do not match this repository",
    "tracked_change": "tracked files differ from HEAD or are hidden from status",
    "nested_repository": "the tree holds another repository",
    "untracked_file": "the tree holds an untracked file",
    "head_not_on_a_branch": "the checked-out commit is not kept by a branch or remote, or the tree holds bisect or per-worktree refs",
    "ignored_path": "an ignored file that is not a Python cache is present",
    "unnamed": "no single check is named",
}
ACCEPTED = b'{"decision":"no_opinion","reason":"accepted"}\n'
PLAIN = b'{"decision":"deny","reason":"unsafe_worktree_remove"}\n'


def named(detail, path=None):
    """The engine's one line for a refused removal that names its check."""
    tail = "" if path is None else f',"path":"{path}"'
    return f'{{"decision":"deny","reason":"unsafe_worktree_remove","detail":"{detail}"{tail}}}\n'.encode()


class World:
    """A primary checkout, one registered clean worktree on its own branch, one
    unregistered worktree, a private registry, and a folder in no repository."""

    def __init__(self, base):
        self.base = base.resolve()
        self.primary, self.tree, self.other = (self.base / name for name in ("primary", "tree", "other"))
        self.fake_home, self.cwd = self.base / "home", self.base / "elsewhere"
        self.registry = self.base / "seat" / "cleanup-items.tsv"
        self.seat = "seat-test"
        self.copies = 0
        for folder in (self.primary / "sub", self.fake_home, self.cwd):
            folder.mkdir(parents=True)
        self.registry.parent.mkdir(mode=0o700)
        self.registry.parent.chmod(0o700)
        self.git(self.primary, "init", "-q", "--initial-branch=main")
        (self.primary / ".gitignore").write_text("__pycache__/\n*.log\nodd/\n")
        (self.primary / "f.txt").write_text("base\n")
        (self.primary / "sub/keep.txt").write_text("keep\n")
        self.git(self.primary, "add", ".gitignore", "f.txt", "sub/keep.txt")
        self.git(self.primary, "commit", "-qm", "base")
        self.git(self.primary, "worktree", "add", "-q", "-b", "tree", str(self.tree), "HEAD")
        self.git(self.primary, "worktree", "add", "-q", "-b", "other", str(self.other), "HEAD")
        self.registry.write_text("repo\tpath\tkind\tseat\trow\tcreated_at\n"
                                 f"{self.primary}\t{self.tree}\tworktree\tseat-test\tR1\t2026-01-01T00:00:00Z\n")
        self.registry.chmod(0o600)
        self.command = self.remove(self.tree)

    def git(self, folder, *args):
        env = environment(self.fake_home, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")
        done = subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                              env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def remove(self, tree):
        return f"git -C {self.primary} worktree remove {tree}"

    def env(self, **extra):
        return environment(self.fake_home, **{"CLEANUP_ITEMS_REGISTRY": self.registry, "CLEANUP_SEAT": self.seat, **extra})

    def policy(self, engine=None, **extra):
        """The engine's stdout for this world's command."""
        data = json.dumps({"cwd": str(self.cwd), "command": self.command}).encode()
        code, out, _ = shell_run(self.env(**extra), self.base, engine=engine, args=["--policy"], data=data)
        assert code == 0, (code, out)
        return out

    def engine(self, *edits, source=None):
        """An engine copy with each (old, new) applied; old must occur once."""
        text = (source or ROOT / ENGINE).read_text(encoding="utf-8")
        for old, new in edits:
            assert text.count(old) == 1, f"an edit's anchor occurs {text.count(old)} times: {old!r}"
            text = text.replace(old, new)
        self.copies += 1
        path = self.base / f"engine-{self.copies}.sh"
        path.write_text(text, encoding="utf-8")
        path.chmod(0o700)
        return path


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


# With no temp root, an unregistered worktree reaches the registry's own check.
NO_TEMP_ROOTS = ("TEMP_ROOTS=(/tmp /private/tmp /var/folders /private/var/folders)\n", "TEMP_ROOTS=()\n")
# The engine validates the whole registry file before any rule and denies under
# another reason. This edit removes that first look, so the check at the row
# lookup, the only place the name registry_untrusted is set, can be reached.
NO_EARLY_REGISTRY_CHECK = (
    '      validate_cleanup_registry_file || policy_deny "${CLEANUP_REGISTRY_FAILURE:-unsafe_worktree_remove}"\n', "      :\n")


# ---------------------------------------------------------------------------
# One fixture per name


def whole_command(w):
    w.command += " && echo done"


def not_literal(w):
    w.command += "/"


def untrusted(w):
    w.registry.chmod(0o644)


def unregistered(w):
    w.command = w.remove(w.other)


def other_seat(w):
    w.seat = "seat-other"


def inside(w):
    w.cwd = w.tree / "sub"


def lock(w):
    w.git(w.primary, "worktree", "lock", str(w.tree))


def swapped_pointer(w):
    (w.tree / ".git").write_text((w.other / ".git").read_text())


def tracked(w):
    (w.tree / "f.txt").write_text("changed\n")


def nested(w):
    (w.tree / "sub/.git").mkdir()


def untracked(w):
    (w.tree / "new.txt").write_text("new\n")


def detached(w):
    w.git(w.tree, "checkout", "-q", "--detach")
    (w.tree / "f.txt").write_text("only here\n")
    w.git(w.tree, "commit", "-qam", "only here")


def ignored(w):
    (w.tree / "build.log").write_text("ignored\n")


CASES = {
    "not_whole_command": (whole_command, []),
    "path_not_literal": (not_literal, []),
    "registry_untrusted": (untrusted, [NO_TEMP_ROOTS, NO_EARLY_REGISTRY_CHECK]),
    "no_registry_row": (unregistered, [NO_TEMP_ROOTS]),
    "other_seat": (other_seat, []),
    "cwd_inside": (inside, []),
    "locked": (lock, []),
    "gitdir_mismatch": (swapped_pointer, []),
    "tracked_change": (tracked, []),
    "nested_repository": (nested, []),
    "untracked_file": (untracked, []),
    "head_not_on_a_branch": (detached, []),
    "ignored_path": (ignored, []),
}
RECORDER = "name_failed_check() { # NAME [PATH]\n"


def test_every_name_but_unnamed_has_a_case():
    assert set(CASES) == set(SENTENCES) - {"unnamed"}


@pytest.mark.parametrize("name", CASES)
def test_the_failed_check_is_named(name, world):
    break_one_thing, edits = CASES[name]
    accepted = world.policy(world.engine(*edits) if edits else None)
    assert accepted == ACCEPTED, "the unbroken fixture is not accepted, so the case proves nothing"
    break_one_thing(world)
    expected = named(name, "build.log" if name == "ignored_path" else None)
    assert world.policy(world.engine(*edits) if edits else None) == expected
    mutant = world.engine(*edits, (RECORDER, RECORDER + f'  [ "$1" != {name} ] || set -- unnamed\n'))
    assert world.policy(mutant) == named("unnamed"), "the name does not come from its own check"


def test_an_unset_seat_and_an_untrusted_registry_keep_their_own_reasons(world):
    assert world.policy(CLEANUP_SEAT=None) == b'{"decision":"deny","reason":"cleanup_seat_missing"}\n'
    world.registry.chmod(0o644)
    assert world.policy() == b'{"decision":"deny","reason":"cleanup_registry_untrusted"}\n'
    world.registry.chmod(0o600)
    world.registry.write_text("not the header\n")
    assert world.policy() == b'{"decision":"deny","reason":"cleanup_registry_malformed"}\n'


def test_a_failed_helper_is_unnamed(world):
    """git cannot read the index: the state the check asks about is not known."""
    index = world.git(world.tree, "rev-parse", "--path-format=absolute", "--git-path", "index")
    with open(index, "wb") as handle:
        handle.write(b"not an index")
    assert world.policy() == named("unnamed")
    leak = world.engine(('    [ "$CLEANUP_GIT_STATUS" -ne 1 ] || name_failed_check tracked_change\n',
                         "    name_failed_check tracked_change\n"))
    assert world.policy(leak) == named("tracked_change"), "the fixture does not reach the guarded line"


def test_the_first_failed_check_is_the_one_named(world):
    untracked(world)
    ignored(world)
    assert world.policy() == named("untracked_file")
    clean = "  cleanup_worktree_is_clean any || return 1\n"
    swapped = world.engine((clean, "  cleanup_ignored_paths_allowed || return 1\n" + clean))
    assert world.policy(swapped) == named("ignored_path", "build.log"), "the fixture does not hold both faults"


# ---------------------------------------------------------------------------
# The printable path


def odd_file(world, *parts):
    path = os.path.join(os.fsencode(world.tree), b"odd", *parts)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(b"x")


def test_a_hostile_name_prints_as_one_safe_line(world):
    odd_file(world, b'a\nb"c\x1bd')
    # git quotes this name, so each escape's backslash is replaced too.
    expected = named("ignored_path", "odd/a?nb??c?033d")
    assert world.policy() == expected
    assert json.loads(expected)["path"] == "odd/a?nb??c?033d"
    for line in ('  path="${path//$quote/?}"\n', '  path="${path//$backslash/?}"\n'):
        assert world.policy(world.engine((line, ""))) != expected, f"dropping {line.strip()} changes nothing"


def test_raw_bytes_outside_ascii_are_replaced(world):
    """core.quotepath off makes git list the bytes themselves."""
    world.git(world.primary, "config", "core.quotepath", "false")
    odd_file(world, "\u00e9".encode())
    expected = named("ignored_path", "odd/??")
    assert world.policy() == expected
    raw = world.policy(world.engine(('  path="${path//$unprintable/?}"\n', "")))
    assert "\u00e9".encode() in raw, "the fixture's name does not reach the replacement"


def test_a_long_name_is_cut_at_160_bytes(world):
    odd_file(world, b"x" * 200, b"y" * 100)
    whole = "odd/" + "x" * 200 + "/" + "y" * 100
    assert world.policy() == named("ignored_path", whole[:160] + "...")
    uncut = world.engine(('  if [ "${#path}" -gt 160 ]; then path="${path:0:160}"; cut=...; fi\n', ""))
    assert world.policy(uncut) == named("ignored_path", whole), "the fixture's name does not reach the cut"


# ---------------------------------------------------------------------------
# Where no detail may appear


ARMED = '  if [ "$1" = unsafe_worktree_remove ] && [ -n "${CLEANUP_ITEMS_REGISTRY:-}" ]; then\n'


@pytest.mark.parametrize("registry", [None, ""])
def test_no_detail_with_the_registry_not_armed(registry, world):
    untracked(world)
    assert world.policy(world.engine(NO_TEMP_ROOTS), CLEANUP_ITEMS_REGISTRY=registry) == PLAIN
    always = world.engine(NO_TEMP_ROOTS, (ARMED, '  if [ "$1" = unsafe_worktree_remove ]; then\n'))
    assert world.policy(always, CLEANUP_ITEMS_REGISTRY=registry) == named("unnamed")


def test_no_detail_on_another_reason(world):
    world.command = "rm -rf /"
    expected = b'{"decision":"deny","reason":"unsafe_rm"}\n'
    assert world.policy() == expected
    any_reason = world.engine((ARMED, '  if [ -n "${CLEANUP_ITEMS_REGISTRY:-}" ]; then\n'))
    assert world.policy(any_reason) != expected


def test_a_segment_does_not_inherit_the_segment_before(world):
    """The first removal is accepted by the temp-root rule with a name planted
    on it; the second is the one refused, and must print its own name."""
    temp_root = (NO_TEMP_ROOTS[0], f'TEMP_ROOTS=("{world.base}")\n')
    planted = ("  validate_registered_lane_remove && return 0\n",
               "  validate_registered_lane_remove && { name_failed_check locked; return 0; }\n")
    world.command = f"{world.remove(world.other)} && {world.remove(world.tree)}"
    assert world.policy(world.engine(temp_root, planted)) == named("not_whole_command")
    no_reset = world.engine(temp_root, planted, ('  REMOVE_DETAIL=""\n  REMOVE_DETAIL_PATH=""\n', ""))
    assert world.policy(no_reset) == named("locked"), "the planted name does not reach the second segment"


# ---------------------------------------------------------------------------
# The adapters: message, log and grammar


def message_of(result):
    return json.loads(result[1])["hookSpecificOutput"]["permissionDecisionReason"]


def test_the_three_adapters_hold_the_same_sentences():
    shell = region((ROOT / ENGINE).read_text(encoding="utf-8"), "check_sentence() { # NAME [PATH]\n", "\n}\n")
    names = re.findall(r"^    ([a-z_]+)\) CHECK_SENTENCE=", shell, re.MULTILINE)
    assert sorted(names) == sorted(SENTENCES)
    for relative, start, end in ((OPTIONAL, "const CHECKS = {\n", "\n};"),
                                 (HISTORICAL, "export const CHECK_SENTENCES = Object.freeze({\n", "\n});")):
        table = region((ROOT / relative).read_text(encoding="utf-8"), start, end)
        rows = {name: text for name, _, text in re.findall(r"^  ([a-z_]+): (['\"])(.*)\2,$", table, re.MULTILINE)}
        assert rows == SENTENCES, relative
        assert table.count("\n") == len(SENTENCES), f"{relative}: a line of the table was not read"


def stand_in(world, verdict):
    path = world.base / "stand-in.sh"
    path.write_text("#!/bin/bash\n/bin/cat >/dev/null\n/bin/cat <<'VERDICT'\n" + verdict + "\nVERDICT\n")
    return path


@pytest.mark.parametrize("name", SENTENCES)
def test_the_shell_adapter_prints_each_sentence(name, world):
    path = "dist/a b.js" if name == "ignored_path" else None
    policy = stand_in(world, named(name, path).decode().rstrip("\n"))
    result = shell_run(world.env(SEAT_SCRATCH=world.base), world.base, "ls", args=["--adapter-policy", policy])
    sentence = SENTENCES[name] + (f': "{path}"' if path else "")
    assert result[0] == 0
    assert f". Refused by check {name}: {sentence}. This deny is final: " in message_of(result)
    assert result[2] == b"event=destructive-command-deny reason=unsafe_worktree_remove\n"


REFUSED = {"decision": "deny", "reason": "unsafe_worktree_remove"}
NEAR_MISSES = {
    "unknown name": {**REFUSED, "detail": "future_check"},
    "empty name": {**REFUSED, "detail": ""},
    "name with a line feed": {**REFUSED, "detail": "locked\n"},
    "number for a name": {**REFUSED, "detail": 7},
    "null for a name": {**REFUSED, "detail": None},
    "path beside another name": {**REFUSED, "detail": "locked", "path": "x"},
    "ignored_path without a path": {**REFUSED, "detail": "ignored_path"},
    "empty path": {**REFUSED, "detail": "ignored_path", "path": ""},
    "path over the limit": {**REFUSED, "detail": "ignored_path", "path": "x" * 164},
    "path with a quote": {**REFUSED, "detail": "ignored_path", "path": 'a"b'},
    "path with a backslash": {**REFUSED, "detail": "ignored_path", "path": "a\\b"},
    "path with a line feed": {**REFUSED, "detail": "ignored_path", "path": "a\n"},
    "path outside ASCII": {**REFUSED, "detail": "ignored_path", "path": "a\u00e9"},
    "path alone": {**REFUSED, "path": "x"},
    "extra key": {**REFUSED, "detail": "locked", "extra": 1},
    "another reason": {"decision": "deny", "reason": "unsafe_rm", "detail": "locked"},
    "another decision": {"decision": "no_opinion", "reason": "accepted", "detail": "unnamed"},
}


@pytest.mark.parametrize("case", NEAR_MISSES)
def test_the_shell_adapter_refuses_a_near_miss(case, world):
    policy = stand_in(world, json.dumps(NEAR_MISSES[case], separators=(",", ":")))
    result = shell_run(world.env(SEAT_SCRATCH=world.base), world.base, "ls", args=["--adapter-policy", policy])
    assert result[0] == 0
    assert "(reason=engine_output_invalid)" in message_of(result)
    assert "Refused by check" not in message_of(result)


def shell_message(world, engine=None, **extra):
    result = shell_run(world.env(**extra), world.cwd, world.command, engine=engine)
    assert result[0] == 0
    return message_of(result)


def installed(world, module):
    """MODULE beside an executable engine. The historical adapter runs the engine
    file itself, and this repository tracks files without the execute bit."""
    folder = world.base / "hooks"
    folder.mkdir(exist_ok=True)
    for relative, mode in ((module, 0o600), (ENGINE, 0o700)):
        copy = folder / os.path.basename(relative)
        shutil.copyfile(ROOT / relative, copy)
        copy.chmod(mode)
    return folder / os.path.basename(module)


def omp_message(module, copied=False):
    def message(world, **extra):
        env = {name: str(value) for name, value in world.env(**extra).items()}
        path = installed(world, module) if copied else ROOT / module
        result = omp_run([(env, omp_event(world.command), {"module": str(path)})], world.cwd)[0]
        assert result and result["block"] is True, result
        return result["reason"]
    return message


# Per adapter: how to get its message, and its log with no SEAT_SCRATCH.
ADAPTERS = {
    "shell": (shell_message, lambda state, home: log_in(state), KEYS),
    "optional": (omp_message(OPTIONAL), lambda state, home: log_in(state), KEYS),
    "historical": (omp_message(HISTORICAL, copied=True), lambda state, home: home / ".local/state/guard/guard.jsonl", SEAT_KEYS),
}


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_a_real_refusal_ends_with_its_sentence_and_logs_the_name(adapter, world):
    """The real engine behind the adapter, with each of the two logs."""
    ignored(world)
    denied_message, default_log, default_keys = ADAPTERS[adapter]
    scratch, state = world.base / "scratch", world.base / "state"
    scratch.mkdir()
    ending = '. Refused by check ignored_path: an ignored file that is not a Python cache is present: "build.log".'
    for extra in ({"SEAT_SCRATCH": scratch}, {"XDG_STATE_HOME": state}):
        message = denied_message(world, **extra)
        assert "(reason=unsafe_worktree_remove): " in message
        assert message.split(" This deny is final: ")[0].endswith(ending), message
    for log, keys in ((scratch / "guard.log", SEAT_KEYS), (default_log(state, world.fake_home), default_keys)):
        lines = lines_of(log)
        assert len(lines) == 1, f"{log.name}: {len(lines)} lines"
        row = json.loads(lines[0])
        assert list(row) == [*keys, "detail"]
        assert row["detail"] == "ignored_path"
        assert b"build.log" not in lines[0], "the refused path reached the log"


def test_the_log_holds_no_detail_key_without_a_detail(world):
    """The key is absent, not empty, so a line of any other denial is unchanged."""
    world.command = "rm -rf /"
    state = world.base / "state"
    shell_message(world, SEAT_SCRATCH=world.base)
    shell_message(world, XDG_STATE_HOME=state)
    assert list(json.loads(lines_of(world.base / "guard.log")[0])) == SEAT_KEYS
    assert list(json.loads(lines_of(log_in(state))[0])) == KEYS


@pytest.mark.parametrize("change", ["name dropped", "path added"])
def test_the_log_call_carries_the_name_and_nothing_else(change, world):
    """Red half of the log assertions above, on the shell adapter's one call."""
    ignored(world)
    call = '  guard_log_append deny "$code" "$detail" 2>/dev/null\n'
    new = {"name dropped": '  guard_log_append deny "$code" 2>/dev/null\n',
           "path added": '  guard_log_append deny "$code" "$detail $refused_path" 2>/dev/null\n'}[change]
    shell_message(world, engine=world.engine((call, new)), SEAT_SCRATCH=world.base)
    lines = lines_of(world.base / "guard.log")
    # The writer refuses a detail outside [a-z_], so a path costs the line.
    assert [json.loads(line).get("detail") for line in lines] == ([None] if change == "name dropped" else [])
