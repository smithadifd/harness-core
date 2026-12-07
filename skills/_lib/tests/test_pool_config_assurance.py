"""Supplied-guard identity, policy protocols and advisory assurance."""

import copy
import importlib.util
import json
import os
import shlex
import shutil
import sys
import time
from pathlib import Path

import pytest

LIB_DIR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pool_config_assurance", LIB_DIR / "pool_config.py")
pool_config = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = pool_config
spec.loader.exec_module(pool_config)
BUILDER = "forge::anvil.8"
OUTSIDE = "glass::prism.2"
POLICY = {"version": 1, "rules": [{"kind": "retired", "patterns": ["old-forge", "old-forge/*"], "refusal": "pool_config_retired_pool"}]}
OPERATIONS = ("model_retired_pool_policy", "model_identity_family", "model_selector_drivable", "model_selection_check")


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def document():
    return json.loads((Path(__file__).parent / "fixtures/pool_config/defaults.json").read_text(encoding="utf-8"))


def guard(tmp_path, **bodies):
    functions = {
        "model_retired_pool_policy": "printf '%s\\n' " + shlex.quote(json.dumps(POLICY)),
        "model_identity_family": 'case "$1" in forge::*|relay::*) echo forge;; glass::*) echo glass;; *) echo unknown;; esac',
        "model_selector_drivable": 'case "$1" in forge::*|glass::*|relay::*|mystery::*) return 0;; *) return 1;; esac',
        "model_selection_check": "return 0",
    }
    functions.update(bodies)
    script = tmp_path / "guard.sh"
    script.write_text("".join(f"{name}() {{ {body}; }}\n" for name, body in functions.items()), encoding="utf-8")
    return script


def config(data=None):
    return pool_config.validate_document(document() if data is None else data, retired_pool_patterns=("old-forge", "old-forge/*"))


def invoke(script, operation):
    if operation == "model_retired_pool_policy":
        return pool_config.read_retired_pool_policy(script)
    if operation == "model_identity_family":
        return pool_config.model_family(BUILDER, model_selection_guard=script)
    return pool_config._guard_decision(script, operation, OUTSIDE)


def assurance(data, script, *, baseline=None, builder=BUILDER, unavailable=()):
    accepted = config(data)
    return pool_config.row_assurance(
        accepted, accepted if baseline is None else baseline, "hard_build", builder,
        unavailable, model_selection_guard=script,
    )


@pytest.mark.parametrize("model,family", [(BUILDER, "forge"), ("forge::anvil.9", "forge"), ("relay::anvil.8", "forge"), (OUTSIDE, "glass"), ("mystery::tool.1", "unknown")])
def test_family_is_supplied_guard_data(tmp_path, model, family):
    assert pool_config.model_family(model, model_selection_guard=guard(tmp_path)) == family


@pytest.mark.parametrize("model", [BUILDER, "claude-example"])
@pytest.mark.parametrize("explicit", [False, True], ids=["omitted", "none"])
def test_family_requires_guard(model, explicit):
    with pytest.raises(pool_config.ModelSelectionGuardUnsetError, match="model_selection_guard"):
        pool_config.model_family(model, **({"model_selection_guard": None} if explicit else {}))


@pytest.mark.parametrize("output", ["", "forge\\nglass\\n", "route/family\\n", " forge\\n", "forge \\n", "forge", "\\377\\n"])
def test_family_token_contract(tmp_path, output):
    script = guard(tmp_path, model_identity_family="printf " + shlex.quote(output))
    with pytest.raises(pool_config.PoolConfigError, match="stdout is not valid UTF-8" if output == "\\377\\n" else "invalid family token"):
        pool_config.model_family(BUILDER, model_selection_guard=script)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("fault", ["source", "missing", "status2", "status127"])
def test_guard_execution_errors_propagate(tmp_path, operation, fault):
    if fault == "missing":
        script = tmp_path / "empty.sh"
        script.write_text("", encoding="utf-8")
    elif fault == "source":
        script = guard(tmp_path)
        with script.open("a", encoding="utf-8") as handle:
            handle.write("return 7\n")
    else:
        script = guard(tmp_path, **{operation: "printf 'engine_refused\\nsecond line\\n' >&2; return " + ("2" if fault == "status2" else "127")})
    with pytest.raises(pool_config.PoolConfigError) as raised:
        invoke(script, operation)
    assert str(raised.value).startswith("pool config: guard " + operation + ": ")
    assert "\n" not in str(raised.value)
    if fault.startswith("status"):
        assert "engine_refused" in str(raised.value)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_reserved_diagnostic_keeps_operation_prefix(tmp_path, operation):
    script = guard(tmp_path, **{operation: "printf '%s\\n' " + shlex.quote(pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE) + " >&2; return 2"})
    with pytest.raises(pool_config.PoolConfigError) as raised:
        invoke(script, operation)
    assert str(raised.value).startswith("pool config: guard " + operation + ": ")
    assert pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE in str(raised.value)
    assert not (type(raised.value) is pool_config.PoolConfigError and raised.value.args == (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,))


@pytest.mark.parametrize("operation", OPERATIONS)
def test_product_deadline_prevents_eventual_success(tmp_path, monkeypatch, operation):
    success = {"model_retired_pool_policy": "printf '%s\\n' " + shlex.quote(json.dumps(POLICY)), "model_identity_family": "echo forge"}.get(operation, "return 0")
    script = guard(tmp_path, **{operation: "sleep 0.25; " + success})
    monkeypatch.setattr(pool_config, "_GUARD_TIMEOUT_SECONDS", 0.05)
    with pytest.raises(pool_config.PoolConfigError, match="guard " + operation + ": timeout"):
        invoke(script, operation)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_success_stderr_is_only_diagnostic(tmp_path, operation):
    script = guard(tmp_path)
    text = script.read_text(encoding="utf-8")
    text = text.replace(operation + "() { ", operation + "() { echo diagnostic >&2; ")
    script.write_text(text, encoding="utf-8")
    expected = {"model_retired_pool_policy": ("old-forge", "old-forge/*"), "model_identity_family": "forge"}.get(operation, True)
    assert invoke(script, operation) == expected


@pytest.mark.parametrize("operation", ["model_selector_drivable", "model_selection_check"])
@pytest.mark.parametrize("status", [0, 1, 2, 127])
def test_selector_and_selection_statuses(tmp_path, operation, status):
    script = guard(tmp_path, **{operation: f"echo diagnostic >&2; return {status}"})
    if status > 1:
        with pytest.raises(pool_config.PoolConfigError, match=f"guard {operation}: exit {status}"):
            pool_config._review_model_can_run(OUTSIDE, script)
    else:
        assert pool_config._review_model_can_run(OUTSIDE, script) is (status == 0)


@pytest.mark.parametrize("operation", ["model_selector_drivable", "model_selection_check"])
def test_selector_stdout_is_contract_error(tmp_path, operation):
    script = guard(tmp_path, **{operation: "echo unexpected"})
    with pytest.raises(pool_config.PoolConfigError, match="expected empty stdout"):
        pool_config._review_model_can_run(OUTSIDE, script)


@pytest.mark.parametrize("reviewer,builder,reduced,reason", [
    (OUTSIDE, BUILDER, False, ""),
    ("relay::anvil.8", BUILDER, True, "no review model outside"),
    ("mystery::tool.1", BUILDER, True, "no review model outside"),
    (OUTSIDE, "mystery::tool.1", True, "unknown model family"),
    ("old/selector", BUILDER, True, "no review model outside"),
])
def test_independence_requires_known_distinct_training_families(tmp_path, reviewer, builder, reduced, reason):
    data = document()
    data["models"].append({"id": reviewer, "pool": "p2"}) if reviewer not in {m["id"] for m in data["models"]} else None
    data["work_kinds"] = [k for k in data["work_kinds"] if k["id"] != "second_review"]
    next(k for k in data["work_kinds"] if k["id"] == "review")["models"] = [reviewer]
    result = assurance(data, guard(tmp_path), builder=builder)
    assert result.reduced is reduced
    assert reason in result.reason


def test_first_runnable_reviewer_is_not_scanned_past(tmp_path):
    data = document()
    data["work_kinds"] = [k for k in data["work_kinds"] if k["id"] != "second_review"]
    result = assurance(data, guard(tmp_path))
    assert result.reduced
    assert "no review model outside" in result.reason


@pytest.mark.parametrize("disabled", [False, True], ids=["unavailable", "disabled"])
def test_unavailable_reviewers_do_not_invoke_guard(tmp_path, disabled):
    data = document()
    data["work_kinds"] = [k for k in data["work_kinds"] if k["id"] != "second_review"]
    next(k for k in data["work_kinds"] if k["id"] == "review")["models"] = [OUTSIDE, BUILDER]
    if disabled:
        data["disabled_pools"] = ["p2"]
    log = tmp_path / "calls"
    script = guard(tmp_path, model_selector_drivable="printf '%s\\n' \"$1\" >> " + shlex.quote(str(log)) + "; return 0")
    result = assurance(data, script, unavailable=() if disabled else ("p2",))
    assert result.reduced
    assert OUTSIDE not in log.read_text(encoding="utf-8")


def test_overlay_promotion_compares_effective_baseline(tmp_path):
    data = document()
    baseline = config(data)
    next(k for k in data["work_kinds"] if k["id"] == "hard_build")["models"].reverse()
    result = assurance(data, guard(tmp_path), baseline=baseline)
    assert result.reduced
    assert "ranked above" in result.reason
    assert not assurance(data, guard(tmp_path)).reduced


def test_absent_baseline_retains_outside_family_evaluation(tmp_path):
    accepted = config()
    result = pool_config.row_assurance(accepted, None, "hard_build", BUILDER, model_selection_guard=guard(tmp_path))
    assert result.reasons == ("promotion assurance unavailable without a configured baseline",)


@pytest.mark.parametrize("reason", ["unknown", "promoted"])
def test_assurance_reasons_are_one_line(tmp_path, reason):
    data = document()
    baseline = config(data)
    builder = "mystery::tool\nline"
    if reason == "promoted":
        builder = BUILDER
        model = "forge::new\nline"
        data["models"].append({"id": model, "pool": "p1"})
        next(k for k in data["work_kinds"] if k["id"] == "hard_build")["models"].insert(0, model)
    result = assurance(data, guard(tmp_path), builder=builder, baseline=baseline)
    assert result.reduced
    assert "\n" not in result.reason
    assert "unknown model family" in result.reason if reason == "unknown" else "ranked above" in result.reason


def test_transitively_sourced_operations_work(tmp_path):
    helper = guard(tmp_path)
    top = tmp_path / "top.sh"
    top.write_text("source " + shlex.quote(str(helper)) + "\n", encoding="utf-8")
    assert pool_config.model_family(BUILDER, model_selection_guard=top) == "forge"
    assert pool_config.read_retired_pool_policy(top) == ("old-forge", "old-forge/*")
    assert pool_config._review_model_can_run(OUTSIDE, top)


def test_source_failure_stops_defined_operation(tmp_path):
    script = tmp_path / "failed-source.sh"
    script.write_text("model_identity_family() { echo forge; }\nreturn 9\n", encoding="utf-8")
    with pytest.raises(pool_config.PoolConfigError, match="guard model_identity_family"):
        pool_config.model_family(BUILDER, model_selection_guard=script)


@pytest.mark.parametrize("cwd_decoy", [False, True], ids=["path-decoy", "cwd-decoy"])
def test_relative_guard_cannot_be_replaced_by_decoys(tmp_path, monkeypatch, capsys, cwd_decoy):
    named_marker = tmp_path / "named-ran"
    decoy_marker = tmp_path / "decoy-ran"
    script = guard(tmp_path)
    if cwd_decoy:
        script = script.rename(tmp_path / "named-guard.sh")
    script.write_text(
        "printf 'named\\n' >> " + shlex.quote(str(named_marker)) + "\n"
        + script.read_text(encoding="utf-8"), encoding="utf-8",
    )
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    decoy = guard(
        binary_dir, model_identity_family="echo glass",
        model_retired_pool_policy="printf '%s\\n' " + shlex.quote(json.dumps({
            "version": 1, "rules": [{
                "kind": "retired", "patterns": ["unrelated-retired"],
                "refusal": "pool_config_retired_pool",
            }],
        })),
    )
    decoy.write_text(
        "printf 'decoy\\n' >> " + shlex.quote(str(decoy_marker)) + "\n"
        + decoy.read_text(encoding="utf-8"), encoding="utf-8",
    )
    if cwd_decoy:
        shutil.copy(decoy, tmp_path / "guard.sh")
        decoy.rename(binary_dir / script.name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(binary_dir) + os.pathsep + os.environ["PATH"])
    relative_guard = "./" + script.name
    assert pool_config.model_family(BUILDER, model_selection_guard=relative_guard) == "forge"
    retired = document()
    retired["disabled_pools"] = ["old-forge"]
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps(retired), encoding="utf-8")
    assert pool_config.main([
        "--config", str(inventory), "--work-kind", "docs",
        "--model-selection-guard", relative_guard,
    ]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert "pool_config_retired_pool" in output.err
    assert named_marker.read_text(encoding="utf-8") == "named\nnamed\n"
    assert not decoy_marker.exists()


@pytest.mark.parametrize("initialization", ["false", "source ./missing-dependency.sh"],
                         ids=["failed-command", "missing-dependency"])
def test_guard_errexit_initialization_refuses_review(tmp_path, monkeypatch, initialization):
    script = guard(tmp_path)
    script.write_text(
        "set -e\n" + initialization + "\n" + script.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    with pytest.raises(pool_config.PoolConfigError, match="guard model_selector_drivable: initialization failed"):
        pool_config._review_model_can_run(OUTSIDE, script)
    with pytest.raises(pool_config.PoolConfigError, match="guard model_identity_family: initialization failed"):
        assurance(document(), script)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_guard_owned_exit_trap_cannot_hide_initialization_failure(tmp_path, operation):
    script = guard(tmp_path)
    script.write_text(
        script.read_text(encoding="utf-8") + "set -e\ntrap 'exit 0' EXIT\nfalse\n",
        encoding="utf-8",
    )
    with pytest.raises(pool_config.PoolConfigError, match=f"guard {operation}: initialization failed"):
        invoke(script, operation)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_healthy_guard_retains_exit_cleanup(tmp_path, operation):
    cleanup = tmp_path / "cleanup"
    script = guard(tmp_path)
    script.write_text(
        script.read_text(encoding="utf-8")
        + "trap " + shlex.quote("printf 'released\\n' >> " + shlex.quote(str(cleanup))) + " EXIT\n",
        encoding="utf-8",
    )
    expected = {"model_retired_pool_policy": ("old-forge", "old-forge/*"),
                "model_identity_family": "forge"}.get(operation, True)
    assert invoke(script, operation) == expected
    assert cleanup.exists(), "guard-owned EXIT cleanup did not run"
    assert cleanup.read_text(encoding="utf-8") == "released\n"
    assert invoke(script, operation) == expected
    assert cleanup.read_text(encoding="utf-8") == "released\nreleased\n"


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("status", [0, 1])
def test_initialization_exit_is_never_an_operation_verdict(tmp_path, operation, status):
    script = guard(tmp_path)
    script.write_text(script.read_text(encoding="utf-8") + f"exit {status}\n", encoding="utf-8")
    with pytest.raises(pool_config.PoolConfigError, match=f"guard {operation}: initialization failed"):
        invoke(script, operation)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_initialization_exec_is_not_load_completion(tmp_path, operation):
    script = guard(tmp_path)
    script.write_text(script.read_text(encoding="utf-8") + "exec /usr/bin/true\n", encoding="utf-8")
    with pytest.raises(pool_config.PoolConfigError, match=f"guard {operation}: initialization failed"):
        invoke(script, operation)


@pytest.mark.parametrize("operation", OPERATIONS)
@pytest.mark.parametrize("fault", ["closed", "junk"])
def test_guard_reserved_descriptor_requires_exact_marker(tmp_path, operation, fault):
    script = guard(tmp_path)
    initialization = ('eval "exec ${_pool_guard_fd}>&-"\n' if fault == "closed"
                      else 'builtin printf junk >&"$_pool_guard_fd"\nexit 0\n')
    script.write_text(script.read_text(encoding="utf-8") + initialization, encoding="utf-8")
    with pytest.raises(pool_config.PoolConfigError, match=f"guard {operation}: initialization failed"):
        invoke(script, operation)


@pytest.fixture(params=["/bin/bash", shutil.which("bash")], ids=["system-bash", "path-bash"])
def guard_bash(request, monkeypatch):
    shell = request.param
    assert shell is not None, "Bash must be available on PATH"
    popen = pool_config.subprocess.Popen

    def with_shell(command, **kwargs):
        return popen([shell, *command[1:]], **kwargs)

    monkeypatch.setattr(pool_config.subprocess, "Popen", with_shell)
    return shell


@pytest.mark.parametrize("operation", OPERATIONS)
def test_operation_cannot_write_reserved_descriptor(tmp_path, guard_bash, operation):
    script = guard(tmp_path)
    body = script.read_text(encoding="utf-8").replace(
        f"{operation}() {{ ",
        f'{operation}() {{ if builtin printf junk >&"$_pool_guard_fd"; then :; fi; ',
    )
    script.write_text(body + "set -e\n", encoding="utf-8")
    expected = {"model_retired_pool_policy": ("old-forge", "old-forge/*"),
                "model_identity_family": "forge"}.get(operation, True)
    try:
        actual = invoke(script, operation)
    except pool_config.PoolConfigError as exc:
        pytest.fail(f"normal operation verdict lost: {exc}")
    assert actual == expected, "failed descriptor write changed the normal verdict"


def test_strict_guard_zero_argument_policy(tmp_path, guard_bash):
    script = guard(
        tmp_path,
        model_retired_pool_policy='test "$#" -eq 0; printf \'%s\\n\' ' + shlex.quote(json.dumps(POLICY)),
    )
    script.write_text(script.read_text(encoding="utf-8") + "set -eu\n", encoding="utf-8")
    try:
        patterns = pool_config.read_retired_pool_policy(script)
    except pool_config.PoolConfigError as exc:
        pytest.fail(f"strict zero-argument policy failed: {exc}")
    assert patterns == ("old-forge", "old-forge/*")


@pytest.mark.parametrize("argument", ["", "multi word"], ids=["empty", "multi-word"])
def test_guard_preserves_single_argument(tmp_path, guard_bash, argument):
    script = guard(
        tmp_path,
        model_identity_family='printf \'%s\\n\' "$#"; for argument in "$@"; do printf \'<%s>\\n\' "$argument"; done',
    )
    script.write_text(script.read_text(encoding="utf-8") + "set -eu\n", encoding="utf-8")
    status, stdout = pool_config._run_guard(script, "model_identity_family", argument)
    assert status == 0
    assert stdout == f"1\n<{argument}>\n", "expected exactly one intact argument, including an empty string"


@pytest.mark.parametrize("early_exit", [False, True], ids=["healthy", "init-exit"])
def test_background_descriptor_holder_cannot_delay_verdict(tmp_path, early_exit):
    script = guard(tmp_path)
    script.write_text(
        script.read_text(encoding="utf-8")
        + "(sleep 0.2; sleep 0.2; sleep 0.2) >/dev/null 2>&1 &\n"
        + ("exit 0\n" if early_exit else ""),
        encoding="utf-8",
    )
    started = time.monotonic()
    if early_exit:
        with pytest.raises(pool_config.PoolConfigError, match="guard model_selection_check: initialization failed"):
            invoke(script, "model_selection_check")
    else:
        assert invoke(script, "model_selection_check") is True
    elapsed = time.monotonic() - started
    assert elapsed < 0.4, f"descriptor holder delayed verdict for {elapsed:.3f}s"


@pytest.mark.parametrize("operation", ["model_selector_drivable", "model_selection_check"])
@pytest.mark.parametrize("status", [0, 1, 2])
def test_healthy_errexit_guard_owned_trap_preserves_decisions(tmp_path, operation, status):
    script = guard(tmp_path, **{operation: f"return {status}"})
    script.write_text(script.read_text(encoding="utf-8") + "set -e\ntrap ':' EXIT\n", encoding="utf-8")
    if status == 2:
        with pytest.raises(pool_config.PoolConfigError, match=f"guard {operation}: exit 2:"):
            invoke(script, operation)
    else:
        assert invoke(script, operation) is (status == 0)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_guard_load_positional_changes_preserve_original_call(tmp_path, operation):
    log = tmp_path / "arguments"
    script = guard(tmp_path)
    body = script.read_text(encoding="utf-8")
    body = body.replace(
        f"{operation}() {{ ",
        f"{operation}() {{ builtin printf '%s\\n' \"$#\" \"${{1-}}\" > " + shlex.quote(str(log)) + "; ",
    )
    script.write_text(body + "shift\nset -- replacement arguments\n", encoding="utf-8")
    expected = {"model_retired_pool_policy": ("old-forge", "old-forge/*"),
                "model_identity_family": "forge"}.get(operation, True)
    assert invoke(script, operation) == expected
    argument = "" if operation == "model_retired_pool_policy" else BUILDER if operation == "model_identity_family" else OUTSIDE
    assert log.read_text(encoding="utf-8") == ("0\n\n" if not argument else f"1\n{argument}\n"), "guard did not receive original arguments"


def test_relative_guard_in_deleted_cwd_is_named_error(tmp_path, monkeypatch):
    deleted = tmp_path / "deleted"
    deleted.mkdir()
    monkeypatch.chdir(deleted)
    deleted.rmdir()
    with pytest.raises(pool_config.PoolConfigError, match="guard model_identity_family: "):
        pool_config.model_family(BUILDER, model_selection_guard="./guard.sh")


@pytest.mark.parametrize("ambient", ["BASH_ENV", "exported"])
def test_empty_guard_cannot_inherit_operation(tmp_path, monkeypatch, ambient):
    script = tmp_path / "empty.sh"
    script.write_text("", encoding="utf-8")
    if ambient == "BASH_ENV":
        startup = tmp_path / "startup.sh"
        startup.write_text("model_identity_family() { echo forge; }\n", encoding="utf-8")
        monkeypatch.setenv("BASH_ENV", str(startup))
    else:
        monkeypatch.setenv("BASH_FUNC_model_identity_family%%", "() { echo forge; }")
    with pytest.raises(pool_config.PoolConfigError, match="guard model_identity_family"):
        pool_config.model_family(BUILDER, model_selection_guard=script)


@pytest.mark.parametrize("operation", ["model_selector_drivable", "model_selection_check"])
def test_inherited_noexec_cannot_suppress_rejection(tmp_path, monkeypatch, operation):
    marker = tmp_path / "ran"
    script = guard(tmp_path, **{operation: "echo ran > " + shlex.quote(str(marker)) + "; return 1"})
    monkeypatch.setenv("SHELLOPTS", "noexec")
    assert invoke(script, operation) is False
    assert marker.read_text(encoding="utf-8") == "ran\n"
    assert assurance(document(), script).reduced


@pytest.mark.parametrize("operation", ["model_identity_family", "model_selector_drivable"])
def test_model_argument_is_not_shell_code(tmp_path, operation):
    marker = tmp_path / "injected"
    log = tmp_path / "argument"
    model = "'; touch " + str(marker) + "; $(touch " + str(marker) + ")"
    body = "printf '%s' \"$1\" > " + shlex.quote(str(log)) + ("; echo forge" if operation == "model_identity_family" else "; return 0")
    script = guard(tmp_path, **{operation: body})
    if operation == "model_identity_family":
        assert pool_config.model_family(model, model_selection_guard=script) == "forge"
    else:
        assert pool_config._guard_decision(script, operation, model)
    assert log.read_text(encoding="utf-8") == model
    assert not marker.exists()


def test_isolated_library_copy_needs_no_toolkit(tmp_path):
    lib = tmp_path / "isolated"
    lib.mkdir()
    for name in ("pool_config.py", "overrides.py", "pool-defaults.json"):
        shutil.copy(LIB_DIR / name, lib / name)
    scratch_spec = importlib.util.spec_from_file_location("pool_config_scratch", lib / "pool_config.py")
    scratch = importlib.util.module_from_spec(scratch_spec)
    sys.modules[scratch_spec.name] = scratch
    scratch_spec.loader.exec_module(scratch)
    inventory = lib / "inventory.json"
    inventory.write_text(json.dumps(document()), encoding="utf-8")
    supplied = guard(tmp_path)
    accepted = scratch.load_pool_config(None, defaults_path=inventory, model_selection_guard=supplied)
    assert scratch.resolve_eligible_models(accepted, "hard_build") == (BUILDER, OUTSIDE)
    assert not scratch.row_assurance(accepted, accepted, "hard_build", BUILDER, model_selection_guard=supplied).reduced


@pytest.mark.parametrize("fault", ["json", "duplicate-key", "extra", "bool", "empty-rules", "empty-patterns", "wrong-refusal", "wrong-kind", "utf8", "extra-document", "nonfinite"])
def test_retired_policy_response_contract(tmp_path, fault):
    data = copy.deepcopy(POLICY)
    if fault == "extra":
        data["extra"] = True
    elif fault == "bool":
        data["version"] = True
    elif fault == "empty-rules":
        data["rules"] = []
    elif fault == "empty-patterns":
        data["rules"][0]["patterns"] = []
    elif fault == "wrong-refusal":
        data["rules"][0]["refusal"] = "other"
    elif fault == "wrong-kind":
        data["rules"][0]["kind"] = "forbidden"
    text = json.dumps(data)
    text = {"json": "{bad}", "duplicate-key": text.replace('"version": 1', '"version": 1, "version": 1'), "extra-document": text + "{}", "nonfinite": text.replace('"version": 1', '"version": NaN')}.get(fault, text)
    body = "printf '\\377\\n'" if fault == "utf8" else "printf '%s\\n' " + shlex.quote(text)
    diagnostic = {
        "json": "not valid JSON", "duplicate-key": "duplicate JSON key", "nonfinite": "not valid JSON",
        "extra": "exact version/rules keys", "bool": "version must be integer 1",
        "empty-rules": "exactly one retired rule", "empty-patterns": "nonempty tuple",
        "wrong-refusal": "invalid retired refusal", "wrong-kind": "expected retired rule",
        "utf8": "not valid UTF-8", "extra-document": "not valid JSON",
    }[fault]
    with pytest.raises(pool_config.PoolConfigError, match=diagnostic):
        pool_config.read_retired_pool_policy(guard(tmp_path, model_retired_pool_policy=body))


def test_each_load_reads_the_supplied_policy_fresh(tmp_path):
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps(document()), encoding="utf-8")
    rejecting = copy.deepcopy(POLICY)
    rejecting["rules"][0]["patterns"] = ["forge::*"]
    first = guard(tmp_path, model_retired_pool_policy="printf '%s\\n' " + shlex.quote(json.dumps(rejecting)))
    with pytest.raises(pool_config.PoolConfigError, match="pool_config_retired_pool"):
        pool_config.load_pool_config(None, defaults_path=inventory, model_selection_guard=first)
    accepting = tmp_path / "accepting"
    accepting.mkdir()
    accepted = pool_config.load_pool_config(None, defaults_path=inventory, model_selection_guard=guard(accepting))
    assert accepted.models_by_id[BUILDER].pool == "p1"


def test_configured_load_requires_explicit_guard(tmp_path, monkeypatch):
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps(document()), encoding="utf-8")
    monkeypatch.setenv("BASH_FUNC_model_retired_pool_policy%%", "() { echo forged; }")
    with pytest.raises(pool_config.ModelSelectionGuardUnsetError):
        pool_config.load_pool_config(None, defaults_path=inventory)


def test_baseline_reorder_is_not_overlay_promotion(tmp_path):
    data = document()
    next(k for k in data["work_kinds"] if k["id"] == "hard_build")["models"].reverse()
    assert not assurance(data, guard(tmp_path)).reduced


def test_policy_stray_stdout_is_not_an_empty_policy(tmp_path):
    script = guard(tmp_path, model_retired_pool_policy="echo stray; printf '%s\\n' " + shlex.quote(json.dumps(POLICY)))
    with pytest.raises(pool_config.PoolConfigError, match="expected one JSON object plus newline"):
        pool_config.read_retired_pool_policy(script)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_external_command_is_not_a_guard_function(tmp_path, monkeypatch, operation):
    import os
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    answer = json.dumps(POLICY) + "\n" if operation == "model_retired_pool_policy" else "forge\n" if operation == "model_identity_family" else ""
    command = binary_dir / operation
    command.write_text("#!/bin/sh\nprintf '%s' " + shlex.quote(answer) + "\n", encoding="utf-8")
    command.chmod(0o700)
    monkeypatch.setenv("PATH", str(binary_dir) + os.pathsep + os.environ["PATH"])
    empty = tmp_path / "empty.sh"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(pool_config.PoolConfigError, match="guard " + operation + r": initialization failed \(exit 126\):"):
        invoke(empty, operation)


@pytest.mark.parametrize("operation", OPERATIONS)
def test_guard_spawn_failure_is_a_named_error(tmp_path, monkeypatch, operation):
    script = guard(tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "no-bash"))
    with pytest.raises(pool_config.PoolConfigError, match="guard " + operation + ": "):
        invoke(script, operation)


def test_row_assurance_requires_explicit_guard():
    accepted = config()
    with pytest.raises(pool_config.ModelSelectionGuardUnsetError, match="model_selection_guard"):
        pool_config.row_assurance(accepted, accepted, "hard_build", BUILDER)


@pytest.mark.parametrize("fault,diagnostic", [
    ("rules-object", "exactly one retired rule"), ("empty-rule", "exact kind/patterns/refusal"),
    ("extra-rule-key", "exact kind/patterns/refusal"), ("patterns-object", "patterns must be an array"),
    ("duplicate-pattern", "distinct"), ("empty-string", "nonempty string"),
    ("non-string", "nonempty string"), ("float-version", "version must be integer 1"),
    ("unsupported-version", "version must be integer 1"),
])
def test_retired_descriptor_shapes_are_strict(tmp_path, fault, diagnostic):
    data = copy.deepcopy(POLICY)
    if fault == "rules-object":
        data["rules"] = {}
    elif fault == "empty-rule":
        data["rules"] = [{}]
    elif fault == "extra-rule-key":
        data["rules"][0]["extra"] = True
    elif fault == "patterns-object":
        data["rules"][0]["patterns"] = {}
    elif fault == "duplicate-pattern":
        data["rules"][0]["patterns"] = ["old-forge", "old-forge"]
    elif fault in ("empty-string", "non-string"):
        data["rules"][0]["patterns"] = ["" if fault == "empty-string" else None]
    else:
        data["version"] = 1.0 if fault == "float-version" else 2
    script = guard(tmp_path, model_retired_pool_policy="printf '%s\\n' " + shlex.quote(json.dumps(data)))
    with pytest.raises(pool_config.PoolConfigError, match=diagnostic):
        pool_config.read_retired_pool_policy(script)
