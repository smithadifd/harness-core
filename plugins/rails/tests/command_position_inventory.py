#!/usr/bin/env python3
"""B0 evidence only. See fixtures/destructive-command-guard/INVENTORY.md."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor
import uuid

ROOT = Path(__file__).resolve().parents[3]
HOOK = "plugins/rails/hooks/destructive-command-guard.sh"
BASELINE = "996d8b2bcc03bdd0c871d2f5443c890c392529df"
CANDIDATE = "9527981c01698f503de0e1ec1e0adc86fe2e0652"
SUITES = tuple("plugins/rails/tests/destructive-command-guard" + suffix + ".test.sh"
               for suffix in ("", "-carriers", "-compound", "-pins", "-wrappers",
                              "-never-allow", "-reasons"))
CARRIERS = "substitution backtick process_substitution heredoc eval source trap alias xargs find_exec env_split shell variable_command git_foreach git_rebase_exec git_bisect_run flock".split()
PATHS = "input carrier prefix repointing redirect target compound hidden_separator silence".split()
MATRIX = "plugins/rails/tests/fixtures/destructive-command-guard/command-position.jsonl"
REASON = re.compile(r"[a-z_]+\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
ATTEMPTS = ("first", "retry", "fallback")


class Refusal(ValueError):
    """Named evidence failure; never an admission decision."""


def encoded(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=True) + "\n").encode("ascii")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_bytes(path):
    try:
        return Path(path).read_bytes()
    except OSError as exc:
        raise Refusal("unreadable") from exc


def decode(data):
    try:
        value = json.loads(data)
        if type(value) is not dict or encoded(value) != data:
            raise Refusal("schema")
        return value
    except (ValueError, UnicodeError, TypeError) as exc:
        raise Refusal("schema") from exc


def fields(value, names):
    if type(value) is not dict or set(value) != set(names.split()):
        raise Refusal("schema")


def decision(value):
    return isinstance(value, str) and (value == "silent" or
           (value.startswith("deny:") and REASON.fullmatch(value[5:]) is not None))


def load_matrix(path):
    lines = read_bytes(path).splitlines(keepends=True)
    if not lines:
        raise Refusal("schema")
    header = decode(lines[0])
    fields(header, "kind version baseline candidate hook suites carrier_order path_order")
    if header != dict(kind="inputs", version=1, baseline=BASELINE,
                      candidate=CANDIDATE, hook=HOOK, suites=list(SUITES),
                      carrier_order=CARRIERS, path_order=PATHS) or type(header["version"]) is not int:
        raise Refusal("schema")
    cases, expectations, ids = [], {}, set()
    for line in lines[1:]:
        row = decode(line)
        fields(row, "kind id command sha256 required candidate source competing")
        if (row["kind"] != "case" or not isinstance(row["id"], str) or
                re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", row["id"]) is None or
                row["id"] in ids or not isinstance(row["command"], str) or not row["command"] or
                not isinstance(row["sha256"], str) or not HEX.fullmatch(row["sha256"]) or
                not decision(row["required"]) or not decision(row["candidate"]) or
                not isinstance(row["source"], str) or
                re.fullmatch(r"(?:probe:[1-5]|round2:[1-9][0-9]*)", row["source"]) is None or
                type(row["competing"]) is not list or
                any(not isinstance(x, str) or not REASON.fullmatch(x) for x in row["competing"])):
            raise Refusal("schema")
        if sha(row["command"].encode("utf-8")) != row["sha256"]:
            raise Refusal("command_hash")
        command = row["command"].encode("utf-8")
        if command in expectations and expectations[command] != row["required"]:
            raise Refusal("expectation_conflict")
        expectations[command] = row["required"]
        ids.add(row["id"])
        cases.append(row)
    if not cases:
        raise Refusal("schema")
    return header, cases


def git(root, *args, data=None):
    env = {"PATH": os.defpath, "HOME": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}
    done = subprocess.run(["/usr/bin/git", "-C", str(root), *args], input=data,
                          capture_output=True, env=env, timeout=60)
    if done.returncode:
        raise Refusal("immutable_input")
    return done.stdout


def immutable(root, header):
    inputs = {}
    for commit in (header["baseline"], header["candidate"]):
        if git(root, "rev-parse", "--verify", commit + "^{commit}").decode().strip() != commit:
            raise Refusal("immutable_input")
        for path in (HOOK, *SUITES):
            data = git(root, "show", commit + ":" + path)
            inputs[commit + ":" + path] = sha(data)
    return inputs


def relative(path):
    return (isinstance(path, str) and bool(path) and not path.startswith("/") and
            all(part not in ("", ".", "..", ".git") for part in path.split("/")))


def binding(tree, head, patch, paths):
    return dict(head=head, patch_sha256=sha(patch),
                executed={path: sha(read_bytes(tree / path)) for path in paths})


def check_binding(receipt, tree, head, patch, paths):
    fields(receipt, "head patch_sha256 executed")
    if (not re.fullmatch(r"[0-9a-f]{40}", head) or
            any(not relative(path) for path in paths) or
            receipt != binding(tree, head, patch, paths)):
        raise Refusal("binding")


def build_copy(root, head, patch, target, attempt):
    """The sole export/apply site; every caller passes actual patch bytes."""
    if attempt not in ATTEMPTS or not re.fullmatch(r"[0-9a-f]{40}", head):
        raise Refusal("binding")
    archive = git(root, "archive", "--format=tar", head)
    try:
        target.mkdir()
    except FileExistsError as exc:
        raise Refusal("concurrent_writer") from exc
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        source.extractall(target, filter="data")
    if patch:
        git(target, "apply", "--no-index", "--whitespace=error", "-", data=patch)
    return binding(target, head, patch, [HOOK])


def publish(path, data):
    """Never trust or overwrite a partial/competing publication."""
    try:
        with path.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        if read_bytes(path) != data:
            raise Refusal("concurrent_writer") from exc


def verdict(output, policy):
    if not output and not policy:
        return "silent"
    try:
        value = json.loads(output)
        if policy:
            if value["decision"] == "no_opinion" and value["reason"] in ("accepted", "not_explicit_operation"):
                return "silent"
            if value["decision"] == "deny" and REASON.fullmatch(value["reason"]):
                return "deny:" + value["reason"]
        else:
            value = value["hookSpecificOutput"]
            text = value["permissionDecisionReason"]
            match = re.match(r"Destructive command guard denied the command \(reason=([a-z_]+)\): ", text)
            if value["permissionDecision"] == "deny" and match:
                return "deny:" + match[1]
    except (ValueError, KeyError, TypeError):
        pass
    raise Refusal("observation")


def denial_site(path, source):
    if not path.exists():
        return None  # Adapter/dependency faults can precede any policy call.
    lines = read_bytes(path).decode("ascii").splitlines()
    if len(lines) != 1:
        raise Refusal("observation")
    code, stack = lines[0].split("\t")
    if not REASON.fullmatch(code) or not re.fullmatch(r"[0-9]+(?: [0-9]+)*", stack):
        raise Refusal("observation")
    number = int(stack.split()[0])
    source_lines = source.decode("utf-8").splitlines()
    if not 1 <= number <= len(source_lines):
        raise Refusal("observation")
    return dict(reason=code, line=number, statement=source_lines[number - 1], stack=stack)


def scanner(source):
    start = source.index(b"R1G_CHUNKS=()\n")
    end = source.index(b"\nr1_word_tests()", start)
    return start, end


def baseline_copy(source, candidate, baseline):
    start, end = scanner(candidate)
    bstart, bend = scanner(baseline)
    chunk = candidate[start:end]
    if source.count(chunk) != 1:
        raise Refusal("immutable_input")
    return source.replace(chunk, baseline[bstart:bend], 1)


def check_event(event):
    for field, path in (("executed_hash", "script"),
                        ("baseline_executed_hash", "baseline_script")):
        if event[field] != sha(read_bytes(event[path])):
            raise Refusal("binding")
    incoming = base64.b64decode(event["input_b64"], validate=True)
    if event["input_sha256"] != sha(incoming):
        raise Refusal("binding")
    policy = "--policy" in event["argv"]
    for key, output in (("candidate", "output_b64"), ("baseline", "baseline_output_b64")):
        if event[key] != verdict(base64.b64decode(event[output], validate=True), policy):
            raise Refusal("binding")


def capture(script, args):
    """Called only by the prefix inserted into a scratch hook."""
    incoming = sys.stdin.buffer.read()
    before = read_bytes(script)
    trace = Path(os.environ["B0_EVENTS"]) / (uuid.uuid4().hex + ".trace")
    env = dict(os.environ, B0_CAPTURE_INNER="1", B0_TRACE=str(trace))
    candidate = git(Path(os.environ["B0_REPO"]), "show", CANDIDATE + ":" + HOOK)
    baseline = git(Path(os.environ["B0_REPO"]), "show", BASELINE + ":" + HOOK)
    done = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-p", str(script), *args],
                          input=incoming, capture_output=True, env=env, timeout=30)
    if before != read_bytes(script):
        raise Refusal("binding")
    base_script = Path(os.environ["B0_EVENTS"]) / (uuid.uuid4().hex + ".baseline.sh")
    base_script.write_bytes(baseline_copy(before, candidate, baseline))
    # Explicit injected engines are fixture stand-ins/faults, not the default
    # scanner. Keep their actual argv and bytes; never invent a baseline result.
    base_trace = trace.with_suffix(".baseline.trace")
    base = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-p", str(base_script), *args],
                          input=incoming, capture_output=True,
                          env=dict(env, B0_TRACE=str(base_trace)), timeout=30)
    policy = "--policy" in args
    observed = verdict(done.stdout, policy)
    old = verdict(base.stdout, policy)
    if done.returncode != 0 or base.returncode != 0:
        raise Refusal("observation")
    event = dict(input_b64=base64.b64encode(incoming).decode(), input_sha256=sha(incoming),
                 argv=args, cwd=os.getcwd(), executed_hash=sha(before),
                 baseline_executed_hash=sha(read_bytes(base_script)),
                 output_b64=base64.b64encode(done.stdout).decode(),
                 stderr_b64=base64.b64encode(done.stderr).decode(),
                 baseline_output_b64=base64.b64encode(base.stdout).decode(),
                 candidate=observed, baseline=old,
                 first_denial=denial_site(trace, before),
                 baseline_first_denial=denial_site(base_trace, read_bytes(base_script)),
                 classification=("fixture" if "--adapter-policy" in args else
                                 "F" if old.startswith("deny:") else
                                 "route-preservation" if observed.startswith("deny:") else "control"),
                 script=str(script), baseline_script=str(base_script))
    check_event(event)
    publish(Path(os.environ["B0_EVENTS"]) / (uuid.uuid4().hex + ".json"), encoded(event))
    sys.stdout.buffer.write(done.stdout)
    sys.stderr.buffer.write(done.stderr)
    return done.returncode


def check_suite(done, suite):
    lines = done.stdout.splitlines()
    if (done.returncode or any(x.startswith(b"FAIL") for x in lines) or
            not any(x.startswith(b"PASS") for x in lines)):
        raise Refusal("suite_failed:" + Path(suite).name)


def collect(root, destination):
    header, cases = load_matrix(root / MATRIX)
    inputs = immutable(root, header)
    head = git(root, "rev-parse", "HEAD").decode().strip()
    patch = git(root, "diff", "--binary", "HEAD", "--")
    destination.mkdir()
    tree = destination / "tree"
    build_copy(root, head, patch, tree, "first")
    paths = [HOOK, MATRIX, "plugins/rails/hooks/hooks.json",
             "plugins/rails/tests/command_position_inventory.py", *SUITES,
             *("plugins/rails/tests/fixtures/destructive-command-guard/" + name
               for name in ("incident-call-1.json", "incident-call-2.json", "warn-then-exec.sh"))]
    receipt = binding(tree, head, patch, paths)
    immutable_dir = destination / "inputs"
    immutable_dir.mkdir()
    for name, commit in (("baseline", BASELINE), ("candidate", CANDIDATE)):
        (immutable_dir / (name + ".sh")).write_bytes(git(root, "show", commit + ":" + HOOK))
    for suite in SUITES:
        if sha(read_bytes(tree / suite)) != inputs[CANDIDATE + ":" + suite]:
            raise Refusal("immutable_input")
    raw_hook = read_bytes(tree / HOOK)
    if raw_hook != read_bytes(immutable_dir / "candidate.sh"):
        raise Refusal("immutable_input")
    runner = tree / "plugins/rails/tests/command_position_inventory.py"
    prefix = ("#!/bin/bash\nif [ \"${B0_CAPTURE_INNER-}\" != 1 ]; then\n"
              "  exec " + str(Path(sys.executable).resolve()) + " -I " + str(runner) +
              " --capture \"$0\" \"$@\"\nfi\n").encode()
    traced_hook = raw_hook.replace(
        b"policy_deny() {\n",
        b'policy_deny() {\n  printf \'%s\\t%s\\n\' "$1" "${BASH_LINENO[*]}" >> "$B0_TRACE"\n', 1)
    if traced_hook == raw_hook:
        raise Refusal("immutable_input")
    (tree / HOOK).write_bytes(prefix + traced_hook)

    def run_suite(suite):
        folder = destination / Path(suite).name
        folder.mkdir()
        home, events = folder / "home", folder / "events"
        home.mkdir()
        events.mkdir()
        env = dict(HOME=str(home), LC_ALL="C", PATH=os.environ.get("PATH", os.defpath),
                   TMPDIR=str(folder), B0_EVENTS=str(events), B0_REPO=str(root))
        done = subprocess.run(["/bin/bash", str(tree / suite)], cwd=folder,
                              env=env, capture_output=True, timeout=600)
        publish(folder / "suite.stdout", done.stdout)
        publish(folder / "suite.stderr", done.stderr)
        check_suite(done, suite)
        rows = [decode(read_bytes(path)) for path in sorted(events.glob("*.json"))]
        for row in rows:
            check_event(row)
        if not rows and "-reasons." not in suite:
            raise Refusal("observation")
        return dict(suite=suite, source_sha256=sha(read_bytes(tree / suite)),
                    rows=rows, stdout_sha256=sha(done.stdout))

    with ThreadPoolExecutor(max_workers=4) as pool:
        observations = list(pool.map(run_suite, SUITES))
    (tree / HOOK).write_bytes(raw_hook)
    check_binding(receipt, tree, head, patch, paths)
    if head != git(root, "rev-parse", "HEAD").decode().strip() or patch != git(root, "diff", "--binary", "HEAD", "--"):
        raise Refusal("binding")
    result = dict(binding=receipt, immutable=inputs, authored_cases=cases, suites=observations)
    publish(destination / "inventory.json", encoded(result))
    print("inventory: ok", sum(len(x["rows"]) for x in observations), "boundary observations;", len(cases), "authored cases")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--collect", type=Path)
    group.add_argument("--capture", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    try:
        if args.capture is not None:
            return capture(Path(args.capture[0]), args.capture[1:])
        collect(ROOT, args.collect.resolve())
        return 0
    except (Refusal, OSError, subprocess.TimeoutExpired) as exc:
        print("inventory: refused", str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
