"""The guard's default denial log: where a line goes, what it holds, and that no
state of the log changes a decision.

With no SEAT_SCRATCH folder, the shell adapter
(hooks/destructive-command-guard.sh) and the optional OMP adapter
(adapters/omp/destructive-command-guard.mjs) append one line per denial to
harness-rails/guard-denials.jsonl in the user's state folder.

* Location and switches. XDG_STATE_HOME, else HOME/.local/state; the off switch,
  an unattended session and a SEAT_SCRATCH folder.
* Grammar. Exactly four keys in order, and on a hidden_separator line chain_read
  after them, each value inside its grammar, and none of the command's other
  text. test_destructive_guard_chain_read.py covers that field.
* Target. A link, another owner, a loose mode, a second link, a file that is not
  regular or a lock not had in time writes nothing.
* Rotation and concurrent writers.
* Decisions. For every deny reason read from the two sources, stdout, stderr,
  the exit status and the block message are the same in every state of the log.
* Isolation. Every test that drives a denial keeps the log out of the account's
  own state folder.

Every run here gets its whole environment from environment(), whose HOME is a
folder of the test.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import time

import pytest

from test_destructive_guard_log_equivalence import (ENGINE, OPTIONAL, ROOT, TESTS, adapter_call_lines, engine_codes,
                                                    node, region, shell_suites)

MARKER = "ZZMARKERZZ"
SESSION = "0a1b2c3d-session_1.x"
LIMIT = 1048576
KEYS = ["timestamp", "code", "word", "session"]
SEAT_KEYS = ["timestamp", "event", "code", "class", "cwd", "word"]
LINE = re.compile(rb'\{"timestamp":"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ","code":"(?:(hidden_separator)|[a-z_]+)",'
                  rb'"word":"(?:<unrecorded>|[A-Za-z0-9_][A-Za-z0-9_.+-]{0,127})","session":"[A-Za-z0-9._-]{0,64}"'
                  # On that one reason only.
                  rb'(?(1)(?:,"chain_read":"(?:yes|no)")?)\}\n')
WRITERS = ["shell", "omp"]


def environment(home, **extra):
    env = {"HOME": str(home), "LC_ALL": "C", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    env.update({name: str(value) for name, value in extra.items() if value is not None})
    return {name: value for name, value in env.items() if name not in extra or extra[name] is not None}


def log_in(state):
    return Path(state) / "harness-rails" / "guard-denials.jsonl"


def lines_of(log):
    return log.read_bytes().splitlines(keepends=True) if log.is_file() else []


def shell_run(env, cwd, command=None, session=SESSION, engine=None, args=(), data=None):
    """One hook call: (exit status, stdout, stderr without the audit time)."""
    if data is None:
        payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(cwd),
                   "tool_input": {"command": command}}
        if session is not None:
            payload["session_id"] = session
        data = json.dumps(payload).encode()
    done = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-p", str(engine or ROOT / ENGINE), *map(str, args)],
                          input=data, capture_output=True, env=env, cwd=cwd, timeout=60)
    stderr = re.sub(rb"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ", b"", done.stderr, flags=re.MULTILINE)
    return done.returncode, done.stdout, stderr


OMP_DRIVER = r"""
import fs from 'node:fs';
import { pathToFileURL } from 'node:url';
const modules = new Map();
const base = { ...process.env };
const kill = process.kill;
const out = [];
for (const { module, env, event, context, killFault } of JSON.parse(fs.readFileSync(0, 'utf8'))) {
  if (!modules.has(module)) {
    let callback;
    (await import(pathToFileURL(module).href)).default({ on(name, fn) { callback = fn; } });
    modules.set(module, callback);
  }
  for (const name of Object.keys(process.env)) delete process.env[name];
  Object.assign(process.env, base, env);
  if (killFault) process.kill = () => { throw Object.assign(new Error('fixture'), { code: 'EPERM' }); };
  try { out.push(await modules.get(module)(event, context) ?? null); } finally { process.kill = kill; }
}
process.stdout.write(JSON.stringify(out));
"""


def omp_event(command):
    return {"type": "tool_call", "toolName": "bash", "toolCallId": "fixture", "input": {"command": command}}


def omp_run(calls, cwd):
    """Results of many callbacks in one Node process; calls: (env, event, extras)."""
    items = [{"module": str(ROOT / OPTIONAL), "context": {}, "env": env, "event": event, **extras}
             for env, event, extras in calls]
    done = subprocess.run([node(), "--input-type=module", "-e", OMP_DRIVER], input=json.dumps(items).encode(),
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LC_ALL": "C"},
                          capture_output=True, cwd=cwd, timeout=600)
    assert done.returncode == 0 and not done.stderr, done.stderr.decode(errors="replace")[-4000:]
    return json.loads(done.stdout)


def deny(writer, env, cwd, command):
    """One unsafe_rm denial through the real adapter and the real engine."""
    if writer == "shell":
        result = shell_run(env, cwd, command)
        assert result[0] == 0 and b"(reason=unsafe_rm)" in result[1], result
        assert result[2] == b"event=destructive-command-deny reason=unsafe_rm\n", result
        return result
    result = omp_run([(env, omp_event(command), {})], cwd)[0]
    assert result and result["block"] is True and "(reason=unsafe_rm)" in result["reason"], result
    return result


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


# ---------------------------------------------------------------------------
# Location, grammar and switches


@pytest.mark.parametrize("writer", WRITERS)
def test_a_denial_with_no_seat_scratch_leaves_one_line(writer, home, tmp_path):
    deny(writer, environment(home), tmp_path, f"rm -rf /{MARKER}/x")
    log = log_in(home / ".local/state")
    raw = log.read_bytes() if log.exists() else b""
    assert raw.count(b"\n") == 1, f"expected one line in the default log, found {raw.count(chr(10).encode())}"
    assert LINE.fullmatch(raw), f"the line is outside its grammar: {raw!r}"
    row = json.loads(raw)
    assert list(row) == KEYS
    assert (row["code"], row["word"]) == ("unsafe_rm", "rm")
    # An OMP tool call carries no session id.
    assert row["session"] == (SESSION if writer == "shell" else "")
    assert MARKER.encode() not in raw and str(tmp_path).encode() not in raw, "command or folder text reached the log"
    assert log.stat().st_mode & 0o7777 == 0o600
    assert log.parent.stat().st_mode & 0o777 == 0o700
    assert sorted(path.name for path in log.parent.iterdir()) == ["guard-denials.jsonl"]


@pytest.mark.parametrize("writer", WRITERS)
def test_the_state_folder_comes_from_xdg_state_home_then_home(writer, home, tmp_path):
    command, state = "rm -rf /", tmp_path / "xdg" / "deeper"
    deny(writer, environment(home, XDG_STATE_HOME=state), tmp_path, command)
    assert len(lines_of(log_in(state))) == 1, "an absolute XDG_STATE_HOME is not used"
    assert not list(home.iterdir()), "HOME was written beside an absolute XDG_STATE_HOME"
    for count, value in enumerate(("relative/state", ""), 1):
        deny(writer, environment(home, XDG_STATE_HOME=value), tmp_path, command)
        assert len(lines_of(log_in(home / ".local/state"))) == count, f"XDG_STATE_HOME={value!r} did not fall back to HOME"
    # A folder of that name is there, so only the absolute-path rule refuses it.
    (tmp_path / "relative").mkdir()
    before = sorted(tmp_path.rglob("*"))
    for value in ("relative", ""):
        deny(writer, environment(value), tmp_path, command)
    deny(writer, environment(tmp_path / "no-such-home"), tmp_path, command)
    assert sorted(tmp_path.rglob("*")) == before, "a line or folder was written with no usable base folder"


def test_a_home_the_environment_does_not_have_is_not_used(tmp_path):
    """Nothing looks the home folder up. The copy's writer call only leaves a mark."""
    text = (ROOT / ENGINE).read_text(encoding="utf-8")
    call = '/usr/bin/perl -e "$GUARD_DEFAULT_LOG_WRITER" --'
    assert text.count(call) == 1
    mark, copy = tmp_path / "mark", tmp_path / "guard.sh"
    copy.write_text(text.replace(call, f'printf x >>"{mark}"; : --'))
    policy = tmp_path / "deny.sh"
    policy.write_text(standin("unsafe_rm"))
    args = ["--adapter-policy", policy]
    shell_run(environment(tmp_path, HOME=None), tmp_path, "rm x", engine=copy, args=args)
    assert not mark.exists(), "the default log was used with no HOME in the environment"
    shell_run(environment(tmp_path), tmp_path, "rm x", engine=copy, args=args)
    assert mark.read_text() == "x", "the control run did not reach the writer"


@pytest.mark.parametrize("writer", WRITERS)
def test_the_off_switch_the_unattended_session_and_seat_scratch(writer, home, tmp_path):
    command, log = "rm -rf /", log_in(home / ".local/state")
    plain = deny(writer, environment(home, RAILS_GUARD_LOG="off"), tmp_path, command)
    assert deny(writer, environment(home, CLAUDE_SEAT_UNATTENDED="1"), tmp_path, command) == plain
    assert not list(home.iterdir()), "a line was written while off or unattended"
    seat = tmp_path / "seat"
    seat.mkdir()
    for count, setting in enumerate((None, "off"), 1):
        assert deny(writer, environment(home, SEAT_SCRATCH=seat, RAILS_GUARD_LOG=setting), tmp_path, command) == plain
        rows = [json.loads(line) for line in lines_of(seat / "guard.log")]
        assert [list(row) for row in rows] == [SEAT_KEYS] * count
    assert not list(home.iterdir()), "the default log was written beside a SEAT_SCRATCH folder"
    assert deny(writer, environment(home, SEAT_SCRATCH=seat, CLAUDE_SEAT_UNATTENDED="1"), tmp_path, command) == plain
    assert len(lines_of(seat / "guard.log")) == 2
    # Anything but exactly off, exactly 1 or an existing absolute folder.
    near = [{"RAILS_GUARD_LOG": value} for value in ("OFF", "off ", "0", "")]
    near += [{"CLAUDE_SEAT_UNATTENDED": "true"}, {"SEAT_SCRATCH": tmp_path / "absent"}, {"SEAT_SCRATCH": "seat"}]
    for count, extra in enumerate(near, 1):
        assert deny(writer, environment(home, **extra), tmp_path, command) == plain
        assert len(lines_of(log)) == count, f"{extra} left no line in the default log"


def test_the_engine_seam_writes_no_line(home, tmp_path):
    data = json.dumps({"command": "rm -rf /", "cwd": str(tmp_path)}).encode()
    result = shell_run(environment(home), tmp_path, data=data, args=["--policy"])
    assert result[1] == b'{"decision":"deny","reason":"unsafe_rm"}\n'
    assert not list(home.iterdir())


SESSIONS = [("absent", None, ""), ("uuid", "6f1c0a52-7c5e-4a1e-9a7b-0d3f7a9b2c11", None), ("one", "a", None),
            ("sixty-four", "a" * 64, None), ("sixty-five", "a" * 65, ""), ("empty", "", ""), ("space", "a b", ""),
            ("slash", "a/b", ""), ("quote", 'a"b', ""), ("trailing-newline", "ab\n", ""), ("two-lines", "ab\ncd", ""),
            ("nul", "a\0b", ""), ("non-ascii", "\u00e9", ""), ("number", 7, ""), ("object", {"a": "b"}, ""), ("list", ["a"], "")]


def test_the_session_is_the_hook_inputs_or_empty(home, tmp_path):
    policy = tmp_path / "deny.sh"
    policy.write_text(standin("unsafe_rm"))
    log, results = log_in(home / ".local/state"), set()
    for count, (name, value, want) in enumerate(SESSIONS, 1):
        results.add(shell_run(environment(home), tmp_path, "rm x", session=value, args=["--adapter-policy", policy]))
        raw = lines_of(log)
        assert len(raw) == count and LINE.fullmatch(raw[-1]), f"{name}: no single well-formed line"
        assert json.loads(raw[-1])["session"] == (value if want is None else want), f"{name}: wrong session"
    assert len(results) == 1, "a session id changed the hook's output"
    # The engine still gets exactly the command and the folder.
    echo = tmp_path / "echo.sh"
    echo.write_text(f"#!/bin/bash\n/bin/cat >'{tmp_path}/engine-input'\n" + VERDICT % ("no_opinion", "accepted"))
    assert shell_run(environment(home), tmp_path, "ls", args=["--adapter-policy", echo]) == (0, b"", b"")
    assert (tmp_path / "engine-input").read_bytes() == json.dumps({"cwd": str(tmp_path), "command": "ls"},
                                                                  separators=(",", ":")).encode() + b"\n"


# ---------------------------------------------------------------------------
# The writer program: one text in both adapters, run directly here


def writer_program(name):
    if name == "shell":
        text, start, end = (ROOT / ENGINE).read_text(encoding="utf-8"), "GUARD_DEFAULT_LOG_WRITER='\n", "\n'\n"
    else:
        text, start, end = (ROOT / OPTIONAL).read_text(encoding="utf-8"), "const DEFAULT_WRITER = String.raw`\n", "\n`;"
    return region(text, start, end)[len(start):] + "\n"


def write_line(state, code="unsafe_rm", word="rm", session="s", prefix="", **options):
    return subprocess.run(["/usr/bin/perl", "-e", prefix + writer_program("shell"), "--", "/", str(state), code, word, session],
                          env={}, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, **options)


def test_both_adapters_carry_the_same_writer():
    assert writer_program("shell") == writer_program("omp")


def test_the_writer_refuses_a_value_outside_the_grammar(tmp_path):
    good = {"code": "unsafe_rm", "word": "rm", "session": "s"}
    bad = [("code", value) for value in ("", "A", "a-b", "a\n", "a b")]
    bad += [("word", value) for value in ("", "a/b", "-rf", ".", "a" * 129, "rm\n", 'a"', "<UNRECORDED>")]
    bad += [("session", value) for value in ("a" * 65, "a b", "a\n", 'a"', "a/b")]
    for index, (key, value) in enumerate(bad):
        state = tmp_path / f"state-{index}"
        done = write_line(state, **{**good, key: value})
        assert done.returncode == 1 and not state.exists(), f"{key}={value!r} was written"
    for index, extra in enumerate(({"word": "<unrecorded>"}, {"word": "a" * 128}, {"session": ""}, {"session": "a" * 64})):
        state = tmp_path / f"good-{index}"
        assert write_line(state, **{**good, **extra}).returncode == 0
        assert LINE.fullmatch(log_in(state).read_bytes())


def refused_target(kind, state, tmp_path):
    """Puts one doubtful target in place; returns the files that must not change."""
    log = log_in(state)
    victim = tmp_path / "victim"
    if kind == "folder is a symlink":
        victim.mkdir(0o700)
        state.mkdir()
        log.parent.symlink_to(victim)
        return []
    if kind == "folder is a file":
        state.mkdir()
        log.parent.write_text("unchanged")
        return [log.parent]
    log.parent.mkdir(0o700, parents=True)
    victim.write_text("unchanged")
    victim.chmod(0o600)
    if kind == "file is a symlink":
        log.symlink_to(victim)
    elif kind == "file is a dangling symlink":
        log.symlink_to(tmp_path / "never-made")
        return []
    elif kind == "file has a second link":
        os.link(victim, log)
    elif kind == "file is a FIFO":
        os.mkfifo(log, 0o600)
        return []
    elif kind == "file is a folder":
        log.mkdir(0o700)
        return []
    elif kind.startswith("folder mode "):
        log.write_text("unchanged")
        log.chmod(0o600)
        log.parent.chmod(int(kind.split()[-1], 8))
        return [log]
    elif kind.startswith("file mode "):
        log.write_text("unchanged")
        log.chmod(int(kind.split()[-1], 8))
        return [log]
    return [victim]


REFUSED = ["folder is a symlink", "folder is a file", "file is a symlink", "file is a dangling symlink",
           "file has a second link", "file is a FIFO", "file is a folder"]
REFUSED += [f"{what} mode {mode}" for what, modes in (("folder", ("740", "720", "710", "704", "702", "701")),
                                                       ("file", ("640", "620", "610", "604", "602", "601"))) for mode in modes]


@pytest.mark.parametrize("kind", REFUSED)
def test_a_doubtful_target_is_not_written(kind, home, tmp_path):
    state = tmp_path / "state"
    unchanged = refused_target(kind, state, tmp_path)
    before = sorted(tmp_path.rglob("*"))
    start = time.monotonic()
    refused = shell_run(environment(home, XDG_STATE_HOME=state), tmp_path, "rm -rf /")
    assert time.monotonic() - start < 20
    assert sorted(tmp_path.rglob("*")) == before, f"{kind}: something was created"
    for path in unchanged:
        assert path.read_text() == "unchanged", f"{kind}: {path.name} was written"
    assert write_line(state).returncode == 1
    assert sorted(tmp_path.rglob("*")) == before and all(path.read_text() == "unchanged" for path in unchanged)
    assert refused == shell_run(environment(home, RAILS_GUARD_LOG="off"), tmp_path, "rm -rf /")


@pytest.mark.parametrize("call", ["stat", "lstat"])
def test_another_owner_is_not_written(call, tmp_path):
    """lstat reads the folder and stat the open file; the owner is changed in what they return."""
    state = tmp_path / "state"
    assert write_line(state).returncode == 0
    prefix = f"BEGIN {{ *CORE::GLOBAL::{call} = sub {{ my @s = CORE::{call}($_[0]); $s[4] = $> + 1 if @s; return @s; }}; }}\n"
    assert write_line(state, prefix=prefix).returncode == 1
    assert len(lines_of(log_in(state))) == 1, f"a target {call} gives another owner was written"


def test_a_folder_swapped_after_the_check_is_not_written(tmp_path):
    """The folder is entered, then compared with the one that was checked."""
    state, other = tmp_path / "state", tmp_path / "other"
    assert write_line(state).returncode == 0
    other.mkdir(0o700)
    prefix = f'BEGIN {{ *CORE::GLOBAL::chdir = sub {{ return CORE::chdir("{other}"); }}; }}\n'
    assert write_line(state, prefix=prefix).returncode == 1
    assert not list(other.iterdir())


def test_a_fifo_with_a_reader_is_not_written(tmp_path):
    """With a reader the open succeeds, so only the check of the open file refuses it."""
    log = log_in(tmp_path / "state")
    log.parent.mkdir(0o700, parents=True)
    os.mkfifo(log, 0o600)
    reader = os.open(log, os.O_RDONLY | os.O_NONBLOCK)
    try:
        assert write_line(tmp_path / "state").returncode == 1
        assert os.read(reader, 100) == b"", "a line was written to a FIFO"
    finally:
        os.close(reader)


def test_folders_above_the_log_folder_are_followed(tmp_path):
    real = tmp_path / "real"
    real.mkdir(0o755)
    (tmp_path / "link").symlink_to(real)
    assert write_line(tmp_path / "link" / "state").returncode == 0
    assert len(lines_of(log_in(real / "state"))) == 1


# ---------------------------------------------------------------------------
# Rotation, a short write and concurrent writers


def filled(state, size, byte=b"x"):
    log = log_in(state)
    log.parent.mkdir(0o700, parents=True, exist_ok=True)
    log.write_bytes(byte * (size - 1) + b"\n")
    log.chmod(0o600)
    return log


def test_rotation_keeps_the_log_within_its_limit(tmp_path):
    state = tmp_path / "state"
    assert write_line(state).returncode == 0
    length = log_in(state).stat().st_size
    log, old = filled(state, LIMIT - length), log_in(state).with_name("guard-denials.jsonl.1")
    assert write_line(state).returncode == 0
    assert log.stat().st_size == LIMIT and not old.exists(), "a line that fits was rotated"
    full = log.read_bytes()
    assert write_line(state).returncode == 0
    assert old.read_bytes() == full, "the full log did not become the one older file"
    assert len(lines_of(log)) == 1 and LINE.fullmatch(log.read_bytes())
    assert (log.stat().st_mode & 0o7777, old.stat().st_mode & 0o7777) == (0o600, 0o600)
    # The next rotation replaces the older file: one generation, no more.
    filled(state, LIMIT, b"y")
    assert write_line(state).returncode == 0
    assert old.read_bytes() == b"y" * (LIMIT - 1) + b"\n" and len(lines_of(log)) == 1
    assert sorted(path.name for path in log.parent.iterdir()) == [log.name, old.name]


def test_an_older_file_that_is_not_regular_stops_the_rotation(tmp_path):
    state = tmp_path / "state"
    log = filled(state, LIMIT)
    old, victim = log.with_name(log.name + ".1"), tmp_path / "victim"
    victim.write_text("unchanged")
    old.symlink_to(victim)
    assert write_line(state).returncode == 1
    assert old.is_symlink() and victim.read_text() == "unchanged" and log.stat().st_size == LIMIT


def test_a_short_write_is_cut_back(tmp_path):
    state = tmp_path / "state"
    log = filled(state, 1000)
    before = log.read_bytes()
    limit = lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1010, 1010))
    assert write_line(state, preexec_fn=limit).returncode == 1
    assert log.read_bytes() == before, "a part of a line stayed in the log"


def test_a_lock_not_had_in_time_drops_only_that_line(home, tmp_path):
    state = home / ".local/state"
    assert write_line(state).returncode == 0
    folder = os.open(log_in(state).parent, os.O_RDONLY)
    try:
        fcntl.flock(folder, fcntl.LOCK_EX)
        start = time.monotonic()
        assert write_line(state).returncode == 1
        assert time.monotonic() - start < 5, "the wait for the lock is not bounded"
        held = shell_run(environment(home), tmp_path, "rm -rf /")
        assert len(lines_of(log_in(state))) == 1, "a line was written without the lock"
    finally:
        os.close(folder)
    assert held == shell_run(environment(home), tmp_path, "rm -rf /")
    assert len(lines_of(log_in(state))) == 2


def test_concurrent_writers_lose_no_written_line(tmp_path):
    state, count = tmp_path / "state", 40
    assert write_line(state).returncode == 0
    length = log_in(state).stat().st_size
    # About half the lines fit before the rotation.
    log = filled(state, LIMIT - length * (count // 2))
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda index: write_line(state, session=str(index % 10)).returncode, range(count)))
    old = log.with_name(log.name + ".1")
    kept = lines_of(old) + lines_of(log)
    written = [line for line in kept if not line.startswith(b"x")]
    assert len(kept) == len(written) + 1, "the lines before the rotation were lost"
    assert codes.count(0) == len(written), f"{codes.count(0)} writers reported a line, {len(written)} are there"
    assert codes.count(0) > count // 2 and old.exists(), "the run did not reach the rotation"
    assert all(LINE.fullmatch(line) for line in written)


# ---------------------------------------------------------------------------
# Every deny reason, in every state of the log

VERDICT = "printf '%%s\\n' '{\"decision\":\"%s\",\"reason\":\"%s\"}'\n"


def standin(reason, decision="deny", before=""):
    return "#!/bin/bash\n/bin/cat >/dev/null\n" + before + VERDICT % (decision, reason)


def log_states(tmp_path):
    """name: (environment, the default log a line must reach, or None)."""
    home = tmp_path / "home"
    home.mkdir()
    working, unwritable = tmp_path / "working", tmp_path / "unwritable"
    assert write_line(working).returncode == 0
    (unwritable / "harness-rails").mkdir(0o700, parents=True)
    (unwritable / "harness-rails").chmod(0o500)
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where a folder should be")
    states = {"working": (environment(home, XDG_STATE_HOME=working), log_in(working)),
              "missing": (environment(home, XDG_STATE_HOME=tmp_path / "missing"), log_in(tmp_path / "missing")),
              "blocked": (environment(home, XDG_STATE_HOME=blocked / "state"), None),
              "no base": (environment("relative"), None),
              "off": (environment(home, RAILS_GUARD_LOG="off"), None)}
    # The superuser can write a folder without the write bit.
    states["unwritable"] = (environment(home, XDG_STATE_HOME=unwritable), log_in(unwritable) if os.geteuid() == 0 else None)
    return states


def code_lines(relative, comment):
    return "\n".join(line for line in (ROOT / relative).read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith(comment))


# The reasons the crash trap prints; it runs builtins only and logs nothing.
TRAP_REASONS = {"adapter_failed", "adapter_interrupted"}
# A line whose append does not finish inside the time limit is dropped, so on a
# loaded host a call that left no line is made again; its decision still counts.
ATTEMPTS = 3


def shell_routes(folder):
    """The shell adapter's own reasons, each by the path that emits it."""
    text = (ROOT / ENGINE).read_text(encoding="utf-8")

    def copy(name, old, new):
        assert text.count(old) == 1, old
        path = folder / f"{name}.sh"
        path.write_text(text.replace(old, new))
        return path

    def policy(name, body):
        path = folder / f"policy-{name}.sh"
        path.write_text(body)
        return ["--adapter-policy", path]

    anchor = '  GUARD_LOG_INPUT="$normalized"\n'
    roots = re.search(r"^TRUSTED_ROOTS=.*$", text, re.MULTILINE).group(0)
    return {
        "invalid_configuration": {"args": ["--no-such-option"]},
        "dependency_missing_jq": {"engine": copy("no-jq", roots, f'TRUSTED_ROOTS=("{folder}/none")')},
        "dependency_missing_perl": {"args": ["--timeout-runner", folder / "none"]},
        "dependency_missing_engine": {"args": ["--adapter-policy", folder / "none"]},
        "adapter_input_invalid": {"data": b"not json"},
        "engine_failed": {"args": policy("fails", "#!/bin/bash\n/bin/cat >/dev/null\nexit 3\n")},
        "engine_timeout": {"engine": copy("fast", "\nTIMEOUT_SECONDS=8\n", "\nTIMEOUT_SECONDS=1\n"),
                           "args": policy("sleeps", "#!/bin/bash\nexec /bin/sleep 20\n")},
        "engine_output_invalid": {"args": policy("garbage", "#!/bin/bash\n/bin/cat >/dev/null\nprintf garbage\n")},
        "engine_stderr_on_accept": {"args": policy("noisy", standin("accepted", "no_opinion", "printf 'x\\n' >&2\n"))},
        "adapter_failed": {"engine": copy("fault", anchor, anchor + '  : "$NO_SUCH_VARIABLE"\n')},
        "adapter_interrupted": {"engine": copy("signal", anchor, anchor + "  kill -TERM $$\n")},
    }


def check_states(states, reasons, observed, problems):
    """observed[state][reason]: (result, lines the call added)."""
    for reason in reasons:
        want = observed["off"][reason][0]
        for state, (_, log) in states.items():
            got, added = observed[state][reason]
            if got != want:
                problems.append(f"{reason}: the decision changed with the log {state}")
            expected = 0 if log is None or reason in TRAP_REASONS else 1
            codes = [json.loads(line)["code"] for line in added]
            if codes != [reason] * expected:
                problems.append(f"{reason}: log {state} gained {codes}, expected {expected} line")


def test_every_shell_reason_decides_the_same_in_every_state(tmp_path):
    source = code_lines(ENGINE, "#")
    own = set(re.findall(r"emit_claude_deny ([a-z_]+)", source)) | set(re.findall(r"\(reason=([a-z_]+)\)", source))
    folder = tmp_path / "routes"
    folder.mkdir()
    routes = shell_routes(folder)
    # jq is the adapter tier's one named tool; its reason comes from DEPENDENCY_CODE.
    assert re.search(r"^ADAPTER_TOOLS=\(jq\)$", source, re.MULTILINE)
    assert own | {"dependency_missing_jq"} == set(routes), "an adapter reason has no route here"
    judged = engine_codes(source) - set(routes)
    # The hint table is a second list of the reasons; the two must agree.
    hints = {name for labels in re.findall(r"^    ([a-z_|]+)\) DENY_HINT=", source, re.MULTILINE) for name in labels.split("|")}
    assert hints and hints <= judged | set(routes), f"reasons with no coverage: {sorted(hints - judged - set(routes))}"
    for reason in judged:
        path = folder / f"deny-{reason}.sh"
        path.write_text(standin(reason))
        routes[reason] = {"args": ["--adapter-policy", path]}
    states = log_states(tmp_path)

    def one_state(name):
        env, log = states[name]
        results = {}
        for reason, route in sorted(routes.items()):
            for _ in range(ATTEMPTS):
                before = len(lines_of(log)) if log else 0
                result = shell_run(env, tmp_path, f"tool {MARKER}", **route)
                added = lines_of(log)[before:] if log else []
                results[reason] = (result, added)
                if added or log is None or reason in TRAP_REASONS:
                    break
        return results

    with ThreadPoolExecutor(4) as pool:
        observed = dict(zip(states, pool.map(one_state, states)))
    problems = []
    for reason in routes:
        status, stdout, stderr = observed["off"][reason][0]
        text = json.loads(stdout)["hookSpecificOutput"]
        if status != 0 or text["permissionDecision"] != "deny" or f"(reason={reason})" not in text["permissionDecisionReason"]:
            problems.append(f"{reason}: the route gave another verdict")
        if reason not in TRAP_REASONS and stderr != f"event=destructive-command-deny reason={reason}\n".encode():
            problems.append(f"{reason}: stderr is not the one audit line: {stderr!r}")
    check_states(states, routes, observed, problems)
    for state, (_, log) in states.items():
        if log and not all(LINE.fullmatch(line) for line in lines_of(log)):
            problems.append(f"log {state}: a line is outside its grammar")
        if log and MARKER.encode() in log.read_bytes():
            problems.append(f"log {state}: argument text reached the log")
    print(f"shell: {len(routes)} reasons, {len(states)} log states, {len(problems)} problems")
    assert not problems, "\n".join(problems)
    assert not list((tmp_path / "home").iterdir())


def omp_tree(folder, engine, budget=None):
    """The adapter beside a stand-in engine, its pin moved to that engine."""
    module, policy = folder / OPTIONAL, folder / ENGINE
    text = (ROOT / OPTIONAL).read_text(encoding="utf-8")
    text, pins = re.subn(r"(const ENGINE_SHA256 = ')[0-9a-f]{64}(';)",
                         lambda m: m[1] + hashlib.sha256(engine.encode()).hexdigest() + m[2], text)
    assert pins == 1
    if budget:
        assert text.count("}), 8000, ") == 1
        text = text.replace("}), 8000, ", "}), %d, " % budget)
    for path, body in ((module, text), (policy, engine)):
        path.parent.mkdir(parents=True)
        path.write_text(body)
    return str(module)


def test_every_omp_reason_decides_the_same_in_every_state(tmp_path):
    source = code_lines(OPTIONAL, "//")
    own = set(re.findall(r"(?:blocked\(|stop\(|return |code: |null : )'([a-z]+_[a-z_]+)'", source))
    hints = set(re.findall(r"^  ([a-z_]+): '", region(source, "const HINTS = {\n", "\n};"), re.MULTILINE))
    trees = tmp_path / "trees"
    missing, wrong = omp_tree(trees / "missing", "none"), omp_tree(trees / "wrong", "none")
    (trees / "missing" / ENGINE).unlink()
    (trees / "wrong" / ENGINE).write_text("other bytes")
    call, noisy = omp_event(f"tool {MARKER}"), standin("accepted", "no_opinion", "printf x >&2\n")
    other = tmp_path / "other"
    other.mkdir()
    routes = {
        "adapter_input_invalid": (None, {}),
        "invalid_cwd": ({**call, "input": {"command": "x", "cwd": "relative"}}, {}),
        "cwd_mismatch": (call, {"context": {"cwd": str(other)}}),
        "dependency_missing": (call, {"module": missing}),
        "dependency_incompatible": (call, {"module": wrong}),
        "engine_timeout": (call, {"module": omp_tree(trees / "sleeps", "exec /bin/sleep 20\n", 300)}),
        "engine_failed": (call, {"module": omp_tree(trees / "fails", "/bin/cat >/dev/null\nexit 3\n")}),
        # Larger than a pipe buffer: a stand-in that prints without reading its input fails here every time.
        "engine_output_invalid": (omp_event(f"tool {MARKER} " + "x" * 1048576),
                                  {"module": omp_tree(trees / "garbage", "/bin/cat >/dev/null\nprintf garbage\n")}),
        "engine_stderr_on_accept": (call, {"module": omp_tree(trees / "noisy", noisy)}),
        "engine_cleanup_failed": (call, {"module": omp_tree(trees / "quiet", standin("accepted", "no_opinion")), "killFault": True}),
    }
    assert own == set(routes), "an adapter reason has no route here"
    # The rest come from the policy; this stand-in denies with the reason the command names.
    echo = omp_tree(trees / "echo", "reason=\"$(/usr/bin/sed 's/^{\"command\":\"\\([a-z_]*\\) .*/\\1/')\"\n"
                                    "printf '{\"decision\":\"deny\",\"reason\":\"%s\"}\\n' \"$reason\"\n")
    judged = (engine_codes(code_lines(ENGINE, "#")) | hints) - set(routes)
    for reason in judged:
        routes[reason] = (omp_event(f"{reason} {MARKER}"), {"module": echo})
    states, order = log_states(tmp_path), sorted(routes)

    def one_state(name):
        env, log = states[name]
        for _ in range(ATTEMPTS):
            before = len(lines_of(log)) if log else 0
            results = omp_run([(env, *routes[reason]) for reason in order], tmp_path)
            added = lines_of(log)[before:] if log else [b""] * len(order)
            if len(added) == len(order):
                break
        assert len(added) == len(order), f"log {name}: {len(added)} lines for {len(order)} denials"
        return {reason: (result, [line] if line else []) for reason, result, line in zip(order, results, added)}

    with ThreadPoolExecutor(3) as pool:
        observed = dict(zip(states, pool.map(one_state, states)))
    problems = []
    for reason in order:
        result = observed["off"][reason][0]
        if not result or result["block"] is not True or f"(reason={reason})" not in result["reason"]:
            problems.append(f"{reason}: the route gave {result}")
    check_states(states, order, observed, problems)
    for state, (_, log) in states.items():
        if log and (MARKER.encode() in log.read_bytes() or not all(LINE.fullmatch(line) for line in lines_of(log))):
            problems.append(f"log {state}: a line is outside its grammar or holds argument text")
    print(f"omp: {len(routes)} reasons, {len(states)} log states, {len(problems)} problems")
    assert not problems, "\n".join(problems)
    assert not list((tmp_path / "home").iterdir())


# ---------------------------------------------------------------------------
# Isolation: no test writes the account's own state folder

STATE_LINE = re.compile(r'^export XDG_STATE_HOME="\$(?:TEST_ROOT|T)/state"$', re.MULTILINE)


def test_every_suite_that_drives_a_denial_moves_the_state_folder():
    """A suite run by hand has the person's own HOME; its own line moves the log."""
    for suite in shell_suites():
        text = (TESTS / suite).read_text(encoding="utf-8")
        if not adapter_call_lines(text):
            continue
        moved = STATE_LINE.search(text)
        assert moved, f"{suite} drives denials and does not move XDG_STATE_HOME"
        calls = [text.index(line) for line in adapter_call_lines(text) if not line.startswith("#")]
        assert moved.start() < min(calls), f"{suite} moves XDG_STATE_HOME after a guard call"
    callback = (TESTS / "omp-destructive-command-guard.test.mjs").read_text(encoding="utf-8")
    assert "const env = { ...process.env, XDG_STATE_HOME: path.join(storage, 'state'), RAILS_GUARD_LOG: 'off', ...options.env };" in callback
    package = (TESTS / "omp-destructive-command-guard-package.test.mjs").read_text(encoding="utf-8")
    assert package.index("process.env.XDG_STATE_HOME = path.join(storage, 'state');") < package.index("async function callback(")


def test_a_suite_run_by_hand_leaves_its_home_alone(tmp_path):
    """The whole path once, with a HOME and an XDG_STATE_HOME standing in for a person's own."""
    home, state = tmp_path / "home", tmp_path / "own-state"
    home.mkdir()
    done = subprocess.run(["/bin/bash", str(TESTS / "destructive-command-guard-unavailable-temp.test.sh")],
                          env=environment(home, XDG_STATE_HOME=state), cwd=tmp_path, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and "PASS" in done.stdout, done.stdout + done.stderr
    assert not state.exists() and not list(home.iterdir()), "a suite wrote its caller's state folder"
