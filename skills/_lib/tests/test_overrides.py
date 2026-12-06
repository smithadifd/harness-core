"""Behavioral tests for the shared read-time JSON overrides loader."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

LIB_DIR = Path(__file__).resolve().parents[1]
OVERRIDES_PATH = LIB_DIR / "overrides.py"
POOL_CONFIG_PATH = LIB_DIR / "pool_config.py"
NEW_DIR = "harness-core"


def _load_overrides():
    spec = importlib.util.spec_from_file_location("overrides_under_test", OVERRIDES_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


overrides = _load_overrides()
# The previous folder name is read from the module so no test spells it out.
PREVIOUS_DIR = overrides.PREVIOUS_TOOLKIT_CONFIG_DIRNAME


def _env(home: Path, *, xdg: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    if xdg is None:
        env.pop("XDG_CONFIG_HOME", None)
    else:
        env["XDG_CONFIG_HOME"] = str(xdg)
    return env


def _run_pool(
    home: Path, *, xdg: Path | None = None, env: dict[str, str] | None = None,
    cwd: Path | None = None, guard: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, str(POOL_CONFIG_PATH), "--work-kind", "mechanical_build"]
    if guard is not None:
        command += ["--model-selection-guard", str(guard)]
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        env=env if env is not None else _env(home, xdg=xdg),
        cwd=cwd,
        timeout=30,
    )


def _run_skill_loader(home: Path, name: str, defaults: dict) -> subprocess.CompletedProcess[str]:
    code = (
        "import importlib.util,json,sys;"
        "spec=importlib.util.spec_from_file_location('overrides_runtime',sys.argv[1]);"
        "module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);"
        "print(json.dumps(module.load_skill_overrides(sys.argv[2],json.loads(sys.argv[3])),sort_keys=True))"
    )
    return subprocess.run(
        [sys.executable, "-c", code, str(OVERRIDES_PATH), name, json.dumps(defaults)],
        capture_output=True,
        text=True,
        env=_env(home),
        timeout=30,
    )


def _guard(tmp_path):
    path = tmp_path / "guard.sh"
    path.write_text(
        'model_retired_pool_policy() { printf \'%s\\n\' '
        '\'{"version":1,"rules":[{"kind":"retired","patterns":["old-forge","old-forge/*"],'
        '"refusal":"pool_config_retired_pool"}]}\'; }\n',
        encoding="utf-8",
    )
    return path


def _instance(home, *, xdg=None):
    base = home / ".config" if xdg is None else xdg
    document = json.loads(
        (LIB_DIR / "tests" / "fixtures" / "pool_config" / "defaults.json").read_text(encoding="utf-8")
    )
    _put(base / NEW_DIR / "pool-defaults.json", document)


def test_missing_well_known_pool_override_refuses_unconfigured(tmp_path):
    result = _run_pool(tmp_path / "home", guard=_guard(tmp_path))
    assert result.returncode == 2, result.stderr
    assert result.stderr == "pool config: pool_config_unconfigured: no inventory is configured\n"
    assert result.stdout == ""


def test_well_known_pool_override_is_read_at_run_time(tmp_path):
    home = tmp_path / "home"
    _instance(home)
    guard = _guard(tmp_path)
    before = _run_pool(home, guard=guard)
    config_dir = home / ".config" / NEW_DIR
    (config_dir / "pool-config.json").write_text(
        json.dumps({"disabled_pools": ["s1"]}), encoding="utf-8"
    )
    after = _run_pool(home, guard=guard)

    assert before.returncode == after.returncode == 0, before.stderr + after.stderr
    assert before.stdout.splitlines()[0] == "spark::tool.1"
    assert after.stdout.splitlines()[0] == "glass::prism.2", (
        "the override created between runs was not read from the current HOME"
    )


def test_xdg_pool_override_takes_precedence_over_home_fallback(tmp_path):
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    home_config = home / ".config" / NEW_DIR
    xdg_config = xdg / NEW_DIR
    _instance(home)
    _instance(home, xdg=xdg)
    (home_config / "pool-config.json").write_text(
        json.dumps({"disabled_pools": ["s1"]}), encoding="utf-8"
    )
    (xdg_config / "pool-config.json").write_text(
        json.dumps({"disabled_pools": ["s2"]}), encoding="utf-8"
    )
    result = _run_pool(home, xdg=xdg, guard=_guard(tmp_path))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "spark::tool.1", (
        "the HOME fallback won even though XDG_CONFIG_HOME was set"
    )


def test_relative_xdg_config_home_is_ignored_from_any_directory(tmp_path):
    home = tmp_path / "home"
    config_dir = home / ".config" / NEW_DIR
    _instance(home)
    guard = _guard(tmp_path)
    (config_dir / "pool-config.json").write_text(
        json.dumps({"disabled_pools": ["s1"]}), encoding="utf-8"
    )
    first_cwd = tmp_path / "cwd-a"
    second_cwd = tmp_path / "cwd-b"
    first_cwd.mkdir()
    second_cwd.mkdir()
    env = _env(home)
    env["XDG_CONFIG_HOME"] = "relative-config"

    first = _run_pool(home, env=env, cwd=first_cwd, guard=guard)
    second = _run_pool(home, env=env, cwd=second_cwd, guard=guard)
    assert first.returncode == second.returncode == 0, first.stderr + second.stderr
    assert first.stdout.splitlines()[0] == second.stdout.splitlines()[0] == (
        "glass::prism.2"
    ), "a relative XDG_CONFIG_HOME was not ignored in favour of the HOME fallback"


def test_nested_skill_override_keeps_default_sibling(tmp_path):
    home = tmp_path / "home"
    path = home / ".claude" / "skill-config" / "example.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"paths": {"primary": "custom"}}), encoding="utf-8")

    result = _run_skill_loader(
        home, "example", {"paths": {"primary": "default", "secondary": "kept"}}
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "paths": {"primary": "custom", "secondary": "kept"}
    }, "overriding one nested key discarded its shipped sibling"


def test_malformed_well_known_override_fails_loudly(tmp_path):
    home = tmp_path / "home"
    path = home / ".config" / NEW_DIR / "pool-config.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"disabled_pools": [', encoding="utf-8")

    result = _run_pool(home)
    assert result.returncode == 2
    assert str(path) in result.stderr and "not valid JSON" in result.stderr, (
        "a malformed override did not fail with a named path and parse error"
    )
    assert result.stdout == ""


# --- previous-folder fallback -------------------------------------------------


def _point(monkeypatch, home: Path, xdg: Path | None = None) -> None:
    monkeypatch.setenv("HOME", str(home))
    if xdg is None:
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    else:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))


def _put(path: Path, document: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_new_folder_is_named_for_the_repository_and_previous_sits_beside_it(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    assert overrides.toolkit_config_dir() == home / ".config" / NEW_DIR
    assert overrides.previous_toolkit_config_dir() == home / ".config" / PREVIOUS_DIR
    assert PREVIOUS_DIR != NEW_DIR


def test_file_only_in_new_folder_resolves_there(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    new = _put(home / ".config" / NEW_DIR / "pool-config.json", {})
    assert overrides.pool_override_path() == new


def test_file_only_in_previous_folder_falls_back_to_it(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    old = _put(home / ".config" / PREVIOUS_DIR / "pool-config.json", {})
    assert overrides.pool_override_path() == old, (
        "a file present only in the previous folder was not found"
    )


def test_previous_folder_pool_override_is_applied_end_to_end(tmp_path):
    home = tmp_path / "home"
    _instance(home)
    _put(
        home / ".config" / PREVIOUS_DIR / "pool-config.json",
        {"disabled_pools": ["s1"]},
    )
    result = _run_pool(home, guard=_guard(tmp_path))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "glass::prism.2", (
        "the previous-folder override was not applied"
    )


def test_new_folder_wins_when_both_hold_the_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    new = _put(home / ".config" / NEW_DIR / "pool-config.json", {})
    _put(home / ".config" / PREVIOUS_DIR / "pool-config.json", {})
    assert overrides.pool_override_path() == new, (
        "the previous folder won although the new folder held the file"
    )


@pytest.mark.parametrize("directory", [NEW_DIR, PREVIOUS_DIR], ids=["current", "previous"])
def test_dangling_override_entry_remains_selected(tmp_path, monkeypatch, directory):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    entry = home / ".config" / directory / "pool-config.json"
    entry.parent.mkdir(parents=True)
    entry.symlink_to(tmp_path / "missing.json")
    if directory == NEW_DIR:
        _put(home / ".config" / PREVIOUS_DIR / "pool-config.json", {"previous": True})

    assert overrides.toolkit_override_path("pool-config") == entry, (
        "a dangling override entry was treated as absent"
    )
    with pytest.raises(overrides.OverrideError) as raised:
        overrides.read_json_object(entry, missing_ok=True)
    assert str(entry) in str(raised.value)


def test_absent_optional_override_returns_none(tmp_path, monkeypatch):
    _point(monkeypatch, tmp_path / "home")
    selected = overrides.toolkit_override_path("pool-config")

    assert overrides.read_json_object(selected, missing_ok=True) is None


def test_dangling_current_trackers_override_refuses_writeback_defaults(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    current = home / ".config" / NEW_DIR / "trackers.json"
    current.parent.mkdir(parents=True)
    current.symlink_to(tmp_path / "missing-trackers.json")
    _put(
        home / ".config" / PREVIOUS_DIR / "trackers.json",
        {"github": {"writeback": "auto"}},
    )
    spec = importlib.util.spec_from_file_location(
        "ticket_source_dangling_test", LIB_DIR / "ticket_source.py"
    )
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)

    with pytest.raises(module.WritebackPolicyError) as raised:
        module.writeback_policy("github")
    assert str(current) in str(raised.value)
    assert type(raised.value.__cause__).__name__ == "OverrideError"

    with pytest.raises(overrides.OverrideError) as raised:
        overrides.load_toolkit_overrides("trackers", {"default": 1})
    assert str(current) in str(raised.value)


def test_new_folder_wins_end_to_end_when_both_hold_the_file(tmp_path):
    home = tmp_path / "home"
    _instance(home)
    _put(
        home / ".config" / NEW_DIR / "pool-config.json",
        {"disabled_pools": ["s2"]},
    )
    _put(
        home / ".config" / PREVIOUS_DIR / "pool-config.json",
        {"disabled_pools": ["s1"]},
    )
    result = _run_pool(home, guard=_guard(tmp_path))
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == "spark::tool.1", (
        "the previous-folder override beat the new-folder override"
    )


def test_file_in_neither_folder_resolves_to_new_folder_and_creates_nothing(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    expected = home / ".config" / NEW_DIR / "pool-config.json"
    assert overrides.pool_override_path() == expected
    assert overrides.toolkit_override_path("anything") == (
        home / ".config" / NEW_DIR / "anything.json"
    )
    assert not (home / ".config").exists(), "the lookup created a directory"


def test_choice_is_made_per_file_so_a_partial_move_works(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    new_pool = _put(home / ".config" / NEW_DIR / "pool-config.json", {})
    old_registry = _put(home / ".config" / PREVIOUS_DIR / "model-registry.json", {})
    assert overrides.pool_override_path() == new_pool
    assert overrides.model_registry_override_path() == old_registry
    assert overrides.toolkit_override_path("model-registry") == old_registry


def test_malformed_previous_file_with_new_absent_raises_naming_the_previous_path(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    old = home / ".config" / PREVIOUS_DIR / "pool-config.json"
    old.parent.mkdir(parents=True)
    old.write_text('{"disabled_pools": [', encoding="utf-8")

    try:
        overrides.load_toolkit_overrides("pool-config", {})
    except overrides.OverrideError as exc:
        assert str(old) in str(exc) and "not valid JSON" in str(exc)
    else:
        raise AssertionError("a malformed previous-folder override was accepted")

    result = _run_pool(home)
    assert result.returncode == 2
    assert str(old) in result.stderr and "not valid JSON" in result.stderr, (
        "a malformed previous-folder override did not fail with its named path"
    )
    assert result.stdout == ""


def test_malformed_new_file_never_falls_through_to_a_valid_previous_file(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    new = home / ".config" / NEW_DIR / "pool-config.json"
    new.parent.mkdir(parents=True)
    new.write_text("[]", encoding="utf-8")
    _put(home / ".config" / PREVIOUS_DIR / "pool-config.json", {"ok": True})

    try:
        overrides.load_toolkit_overrides("pool-config", {})
    except overrides.OverrideError as exc:
        assert str(new) in str(exc)
    else:
        raise AssertionError("a bad new-folder file silently fell back to the old one")


@pytest.mark.skipif(os.geteuid() == 0, reason="mode 000 does not block root")
def test_unsearchable_new_folder_never_falls_through_to_a_valid_previous_file(
    tmp_path, monkeypatch
):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    new = _put(home / ".config" / NEW_DIR / "pool-config.json", {"new": True})
    _put(home / ".config" / PREVIOUS_DIR / "pool-config.json", {"previous": True})
    original_mode = new.parent.stat().st_mode
    try:
        new.parent.chmod(0o000)
        try:
            overrides.load_toolkit_overrides("pool-config", {})
        except overrides.OverrideError as exc:
            assert str(new) in str(exc)
        else:
            raise AssertionError(
                "an unsearchable new folder silently fell back to the old one"
            )
    finally:
        new.parent.chmod(original_mode)


def test_xdg_base_is_used_for_both_folders(tmp_path, monkeypatch):
    home = tmp_path / "home"
    xdg = tmp_path / "xdg"
    _point(monkeypatch, home, xdg)
    # A decoy under HOME must not be seen while XDG_CONFIG_HOME is set.
    _put(home / ".config" / PREVIOUS_DIR / "pool-config.json", {})
    xdg_old = _put(xdg / PREVIOUS_DIR / "pool-config.json", {})

    assert overrides.previous_toolkit_config_dir() == xdg / PREVIOUS_DIR
    assert overrides.pool_override_path() == xdg_old, (
        "the previous folder was looked up under HOME although XDG_CONFIG_HOME was set"
    )

    xdg_old.unlink()
    assert overrides.pool_override_path() == xdg / NEW_DIR / "pool-config.json", (
        "a previous-folder file under HOME was used while XDG_CONFIG_HOME was set"
    )


def test_relative_xdg_falls_back_to_home_for_both_folders(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative-config")
    old = _put(home / ".config" / PREVIOUS_DIR / "pool-config.json", {})
    assert overrides.pool_override_path() == old


def test_lookup_is_silent_and_leaves_user_files_untouched(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    _put(home / ".config" / PREVIOUS_DIR / "pool-config.json", {"a": 1})
    _put(home / ".config" / NEW_DIR / "model-registry.json", {"b": 2})
    before = sorted(
        (str(p.relative_to(home)), p.read_bytes() if p.is_file() else None)
        for p in home.rglob("*")
    )
    overrides.pool_override_path()
    overrides.model_registry_override_path()
    overrides.toolkit_override_path("other")
    after = sorted(
        (str(p.relative_to(home)), p.read_bytes() if p.is_file() else None)
        for p in home.rglob("*")
    )
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    assert before == after, "the lookup wrote, moved or deleted a user file"


def test_per_skill_path_is_unchanged(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _point(monkeypatch, home)
    assert overrides.skill_override_path("example") == (
        home / ".claude" / "skill-config" / "example.json"
    )
