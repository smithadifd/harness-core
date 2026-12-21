"""Evidence mutants are separate from compatibility observations; no payload runs."""
from concurrent.futures import ThreadPoolExecutor
import base64
import copy
import difflib
import json
import os
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace

import pytest

I = SimpleNamespace(**runpy.run_path(str(Path(__file__).with_name("command_position_inventory.py"))))


def authored():
    header, cases = I.load_matrix(I.ROOT / I.MATRIX)
    return header, cases


def matrix(tmp_path, header, cases):
    path = tmp_path / "matrix.jsonl"
    path.write_bytes(I.encoded(header) + b"".join(I.encoded(row) for row in cases))
    return path


def refuses(reason, call, *args):
    try:
        call(*args)
    except I.Refusal as exc:
        assert str(exc) == reason, f"expected refusal {reason}, got {exc}"
    else:
        pytest.fail(f"expected refusal {reason}; invalid evidence was accepted")


def test_supplied_requirements_are_not_candidate_observations():
    _, cases = authored()
    rows = {row["id"]: row for row in cases}
    assert rows["probe-1"]["required"] == "deny:hidden_separator"
    assert [rows[f"probe-{i}"]["required"] for i in range(2, 6)] == ["silent"] * 4
    for name in ("nested-escaped-dquote", "unterminated-dquote-nested", "escaped-dquote-sh",
                 "dashdash-plain", "option-after-c"):
        assert rows[name]["required"] == "deny:removal_beside_shell"
        # issue: pending (hand-back). This is supplied historical evidence,
        # not an assertion that the unchanged candidate fixes the bypass.
        assert rows[name]["candidate"] == "silent"
    assert rows["escaped-dquote-xargs"]["required"] == "deny:removal_beside_xargs"
    assert rows["unterminated-dquote-top"]["required"] == "deny:unsupported_syntax"
    assert rows["top-escaped-dquote"]["required"] == "deny:removal_beside_variable_command"
    for name in ("nested-escaped-dquote-ctl", "nested-plain-ctl", "dashdash-plain-ctl", "option-after-c-ctl"):
        assert rows[name]["required"] == rows[name]["candidate"] == "silent"


def test_conflicting_bytes_refuse_consistent_bytes_load(tmp_path):
    header, cases = authored()
    first = cases[0]
    twin = dict(first, id="same-bytes")
    assert I.load_matrix(matrix(tmp_path, header, [first, twin]))[1] == [first, twin]
    twin["required"] = "silent"
    refuses("expectation_conflict", I.load_matrix, matrix(tmp_path, header, [first, twin]))


@pytest.mark.parametrize("form", ["case", "space", "bullet", "fence", "missing", "duplicate", "unknown"])
@pytest.mark.parametrize("record", ["header", "case"])
def test_authored_near_misses_refuse_schema(tmp_path, form, record):
    header, cases = authored()
    value = copy.deepcopy(header if record == "header" else cases[0])
    if form == "case":
        value["kind"] = value["kind"].upper()
    elif form == "missing":
        del value["kind"]
    elif form == "unknown":
        value["other"] = 1
    data = I.encoded(value)
    if form == "space":
        data = b" " + data
    elif form == "bullet":
        data = b"- " + data
    elif form == "fence":
        data = b"```json\n" + data + b"```\n"
    elif form == "duplicate":
        data = b'{"kind":"case",' + data[1:]
    path = tmp_path / "near-miss.jsonl"
    path.write_bytes(data + I.encoded(cases[0]) if record == "header" else I.encoded(header) + data)
    refuses("schema", I.load_matrix, path)


def test_command_hash_binds_verbatim_bytes(tmp_path):
    header, cases = authored()
    changed = dict(cases[0], command=cases[0]["command"] + " ")
    refuses("command_hash", I.load_matrix, matrix(tmp_path, header, [changed]))


def test_unreadable_input_is_not_empty_success(tmp_path):
    refuses("unreadable", I.load_matrix, tmp_path / "absent")


def require_pinned_commits():
    for commit in (I.BASELINE, I.CANDIDATE):
        # Only Git's explicit missing-object response permits a skip.
        result = I.git(I.ROOT, "cat-file", "--batch-check=%(objecttype)", data=f"{commit}\n".encode())
        if result == f"{commit} missing\n".encode():
            reason = f"pinned commits absent from this clone: {commit}"
            if os.environ.get("B0_REQUIRE_OBJECTS") == "1":
                pytest.fail(reason)
            pytest.skip(reason)


def test_immutable_inputs_reject_ref_or_absent_object():
    require_pinned_commits()
    header, _ = authored()
    bound = I.immutable(I.ROOT, header)
    assert bound[I.BASELINE + ":" + I.HOOK] != bound[I.CANDIDATE + ":" + I.HOOK]


def test_invalid_immutable_candidates_refuse():
    # Resolve a real baseline even in a depth-one checkout so we reach the candidate.
    header, _ = authored()
    header["baseline"] = I.git(I.ROOT, "rev-parse", "HEAD").decode().strip()
    refuses("immutable_input", I.immutable, I.ROOT, dict(header, candidate="HEAD"))
    refuses("immutable_input", I.immutable, I.ROOT, dict(header, candidate="0" * 40))


def test_stale_head_patch_and_executed_file_refuse(tmp_path):
    path = tmp_path / "engine"
    path.write_bytes(b"printf original")
    receipt = I.binding(tmp_path, I.CANDIDATE, b"patch", ["engine"])
    I.check_binding(receipt, tmp_path, I.CANDIDATE, b"patch", ["engine"])
    refuses("binding", I.check_binding, receipt, tmp_path, I.BASELINE, b"patch", ["engine"])
    refuses("binding", I.check_binding, receipt, tmp_path, I.CANDIDATE, b"other", ["engine"])
    path.write_bytes(b"printf changed")
    refuses("binding", I.check_binding, receipt, tmp_path, I.CANDIDATE, b"patch", ["engine"])


def test_executed_hash_reads_live_bytes(tmp_path):
    engine = tmp_path / "executed.sh"
    engine.write_bytes(b"printf original")
    incoming = b'{"command":"printf inert"}'
    event = dict(executed_hash=I.sha(engine.read_bytes()), script=str(engine),
                 baseline_executed_hash=I.sha(engine.read_bytes()), baseline_script=str(engine),
                 input_b64=base64.b64encode(incoming).decode(), input_sha256=I.sha(incoming),
                 argv=[], output_b64="", baseline_output_b64="", candidate="silent", baseline="silent")
    I.check_event(event)
    engine.write_bytes(b"printf changed")
    refuses("binding", I.check_event, event)


def adapter(script, command, cwd, home):
    home.mkdir(exist_ok=True)
    payload = json.dumps(dict(hook_event_name="PreToolUse", tool_name="Bash",
                              tool_input=dict(command=command), cwd=str(cwd))).encode()
    done = subprocess.run(["/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash",
                           "--noprofile", "--norc", "-p", str(script)], input=payload,
                          capture_output=True, timeout=20,
                          env=dict(HOME=str(home), LC_ALL="C", PATH=os.environ.get("PATH", os.defpath)))
    assert done.returncode == 0, f"adapter failed: {done.stderr!r}"
    return I.verdict(done.stdout, False)


@pytest.mark.parametrize("attempt", I.ATTEMPTS)
def test_every_copy_applies_distinguishing_patch(tmp_path, attempt):
    require_pinned_commits()
    original = I.git(I.ROOT, "show", I.CANDIDATE + ":" + I.HOOK).decode()
    changed = original.replace("MAX_COMMAND_CHARS=6000", "MAX_COMMAND_CHARS=4")
    patch = "".join(difflib.unified_diff(original.splitlines(True), changed.splitlines(True),
                                      fromfile="a/" + I.HOOK, tofile="b/" + I.HOOK)).encode()
    tree = tmp_path / attempt
    receipt = I.build_copy(I.ROOT, I.CANDIDATE, patch, tree, attempt)
    observed = adapter(tree / I.HOOK, "printf inert", tree, tmp_path / "home")
    assert observed == "deny:unsupported_syntax", f"{attempt} omitted round patch: {observed}"
    I.check_binding(receipt, tree, I.CANDIDATE, patch, [I.HOOK])
    control = tmp_path / "control"
    I.build_copy(I.ROOT, I.CANDIDATE, b"", control, attempt)
    assert adapter(control / I.HOOK, "printf inert", control, tmp_path / "home") == "silent"
    refuses("concurrent_writer", I.build_copy, I.ROOT, I.CANDIDATE, patch, tree, attempt)


@pytest.mark.parametrize("cut", [0, 1, 12])
def test_interrupted_publication_never_becomes_success(tmp_path, cut):
    path = tmp_path / "receipt"
    data = I.encoded(dict(head=I.CANDIDATE, patch_sha256=I.sha(b""), executed={}))
    path.write_bytes(data[:cut])
    refuses("concurrent_writer", I.publish, path, data)
    assert path.read_bytes() == data[:cut], "partial writer was overwritten"
    complete = tmp_path / "complete"
    I.publish(complete, data)
    I.publish(complete, data)
    assert complete.read_bytes() == data, "completed publication changed on rerun"


def test_competing_receipt_writers_do_not_overwrite(tmp_path):
    path = tmp_path / "receipt"
    def write(data):
        try:
            I.publish(path, data)
            return "written"
        except I.Refusal as exc:
            return str(exc)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, [b"one\n", b"two\n"]))
    assert sorted(results) == ["concurrent_writer", "written"], results
    assert path.read_bytes() in (b"one\n", b"two\n"), "racing publication was torn"


WITNESSES = [
    'echo "$(true)"', 'echo `true`', 'cat <(true)', 'cat <<EOF\ntrue\nEOF\n',
    'eval true', 'source ./x', 'trap true EXIT', 'alias a=true', 'xargs echo',
    'find . -exec echo {} +', "env -S 'echo true'", 'bash -c true', '$tool true',
    'git submodule foreach true', 'git rebase -x true HEAD~1', 'git bisect run true',
    'flock /tmp/guard-lock -c true',
]


@pytest.mark.parametrize("index", range(len(I.CARRIERS) - 1), ids=I.CARRIERS[:-1])
def test_whole_line_carrier_precedence(tmp_path, index):
    header, _ = authored()
    earlier, later = header["carrier_order"][index:index + 2]
    pair = "echo rm; " + WITNESSES[index + 1] + "; " + WITNESSES[index]
    assert adapter(I.ROOT / I.HOOK, pair, tmp_path, tmp_path / "home") == "deny:removal_beside_" + earlier
    control = "echo rm; " + WITNESSES[index + 1]
    assert adapter(I.ROOT / I.HOOK, control, tmp_path, tmp_path / "home") == "deny:removal_beside_" + later


@pytest.mark.parametrize("command,expected", [
    ("cd /; rm -f /etc/hosts; eval true", "removal_beside_eval"),
    ("cd /; sudo -X rm -f /etc/hosts", "unsupported_rm_prefix"),
    ("cd /; rm -f /etc/hosts; echo x > lnk", "path_repointing_cd"),
    ("rm -f /etc/hosts; echo x > lnk", "unsafe_redirect"),
    ("rm -f /etc/hosts; echo 'a;b'", "unsafe_rm"),
    ("jq '.[] | select(.n==\"x\"|.form)' f.json", "hidden_separator"),
])
def test_policy_spine_first_denial(tmp_path, command, expected):
    repo = tmp_path / "repo"
    repo.mkdir()
    I.git(repo, "init", "-q")
    outside = tmp_path / "outside"
    outside.write_text("inert")
    (repo / "lnk").symlink_to(outside)
    observed = adapter(I.ROOT / I.HOOK, command, repo, tmp_path / "home")
    assert observed == "deny:" + expected, f"first denial changed: {observed}"


@pytest.mark.parametrize("status,output", [(1, b"PASS: row\n"), (0, b"PASS: row\nFAIL: row\n"), (0, b"")])
def test_suite_failure_is_not_valid_evidence(status, output):
    refuses("suite_failed:fixture", I.check_suite,
            subprocess.CompletedProcess([], status, output), "fixture")
    I.check_suite(subprocess.CompletedProcess([], 0, b"PASS: row\n"), "fixture")


@pytest.mark.parametrize("output,policy", [(b"{}", False), (b"garbage", False),
                                         (b'{"decision":"allow","reason":"accepted"}', True)])
def test_invalid_adapter_observation_refuses(output, policy):
    refuses("observation", I.verdict, output, policy)


def test_baseline_reconstruction_preserves_fixture_rewrites():
    require_pinned_commits()
    old = I.git(I.ROOT, "show", I.BASELINE + ":" + I.HOOK)
    new = I.git(I.ROOT, "show", I.CANDIDATE + ":" + I.HOOK)
    fixture = new.replace(b"TEMP_ROOTS=(/tmp /private/tmp /var/folders /private/var/folders)",
                          b"TEMP_ROOTS=()")
    reconstructed = I.baseline_copy(fixture, new, old)
    start, end = I.scanner(old)
    actual_start, actual_end = I.scanner(reconstructed)
    assert reconstructed[actual_start:actual_end] == old[start:end], "baseline scanner bytes changed"
    assert b"TEMP_ROOTS=()" in reconstructed, "fixture rewrite was lost"


def test_missing_candidate_scanner_refuses():
    hook = I.read_bytes(I.ROOT / I.HOOK)
    refuses("immutable_input", I.baseline_copy, b"not the candidate scanner", hook, hook)
