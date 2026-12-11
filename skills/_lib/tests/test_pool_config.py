"""Tests for explicit pool inventory, deterministic order and fail-closed input.

Every negative case goes through `assert_named_error`, which fails with a
message naming the condition under test when the error does not arrive or does
not name its field. A guard that stops guarding therefore says which guard it
was, not just that something did not raise.

Stdlib + pytest only. Offline by construction: nothing here reads a quota
meter, a clock, or the network.
"""

import ast
import copy
import hashlib
import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

import pytest

LIB_DIR = Path(__file__).resolve().parents[1]
MODULE_PATH = LIB_DIR / "pool_config.py"
SHIPPED_DEFAULTS = LIB_DIR / "pool-defaults.json"
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pool_config"


def _load_module():
    """Load by explicit path, the same shape the other modules in this
    directory are loaded with — `skills/_lib/` is never on `sys.path`."""
    spec = importlib.util.spec_from_file_location("pool_config_under_test", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


pool_config = _load_module()
PoolConfigError = pool_config.PoolConfigError


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def assert_named_error(call, *, names, condition):
    """Run `call`, require a `PoolConfigError` whose message contains `names`.

    `condition` is prose describing the guard being exercised; it is what the
    failure message leads with, so a guard that stops guarding is identifiable
    from the assertion text alone.
    """
    try:
        call()
    except PoolConfigError as exc:
        message = str(exc)
        assert names in message, (
            f"{condition}: the error did not name the field — expected "
            f"{names!r} in the message, got {message!r}"
        )
        return message
    raise AssertionError(
        f"{condition}: expected PoolConfigError naming {names!r}, but the "
        "configuration was accepted and a pool would have been chosen anyway"
    )


def base_document():
    """A small, self-contained valid document. Negative cases mutate a copy of
    this rather than the shipped defaults, so a defaults edit cannot quietly
    change what a validation test is asserting."""
    return {
        "version": 1,
        "pools": [
            {"id": "big-a", "tier": "primary", "billing": "quota", "windows": ["5h", "7d"]},
            {"id": "big-b", "tier": "primary", "billing": "quota", "windows": ["7d"]},
            {"id": "small-a", "tier": "secondary", "billing": "quota", "windows": ["7d"]},
            {"id": "small-b", "tier": "secondary", "billing": "quota", "windows": ["5h", "monthly"]},
        ],
        "models": [
            {"id": "model-big-a", "pool": "big-a"},
            {"id": "model-big-b", "pool": "big-b"},
            {"id": "model-small-a", "pool": "small-a"},
            {"id": "model-small-b", "pool": "small-b"},
        ],
        "work_kinds": [
            {"id": "build", "models": ["model-small-a", "model-big-b", "model-big-a"]},
            {"id": "review", "models": ["model-big-a", "model-big-b"]},
        ],
    }


def validate(document):
    return pool_config.validate_document(
        document, retired_pool_patterns=("old-forge", "old-forge/*")
    )


def write_json(path, document):
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# The packaged document supplies work-kind names, never instance inventory.


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


@pytest.fixture
def guard(tmp_path):
    path = tmp_path / "guard.sh"
    path.write_text(
        'model_retired_pool_policy() { printf \'%s\\n\' '
        '\'{"version":1,"rules":[{"kind":"retired","patterns":["old-forge","old-forge/*"],'
        '"refusal":"pool_config_retired_pool"}]}\'; }\n'
        'model_identity_family() { case "$1" in glass::*) echo glass;; *) echo forge;; esac; }\n'
        'model_selector_drivable() { return 0; }\n'
        'model_selection_check() { return 0; }\n',
        encoding="utf-8",
    )
    return path


def instance_document():
    return json.loads((FIXTURES / "defaults.json").read_text(encoding="utf-8"))


def install_baseline(monkeypatch, document=None):
    path = pool_config.overrides.toolkit_override_path("pool-defaults.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    return write_json(path, instance_document() if document is None else document)


def test_neutral_seed_is_unconfigured():
    with pytest.raises(PoolConfigError) as raised:
        pool_config.load_pool_config()
    assert type(raised.value) is PoolConfigError
    assert raised.value.args == (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)


def test_policy_defaults_follow_pool_tier():
    config = validate(base_document())
    assert config.pools_by_id["big-a"].policy == "pace", "primary policy must default to pace"
    assert config.pools_by_id["small-a"].policy == "spend-down", "secondary policy must default to spend-down"


def test_pool_config_reads_no_clock():
    tree = ast.parse(MODULE_PATH.read_text(encoding="utf-8"))
    clock_calls = [
        ast.unparse(node.func) for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and (node.func.value.id, node.func.attr) in {
            ("datetime", "now"), ("date", "today"), ("time", "time")
        }
    ]
    assert not clock_calls, f"pool_config must read no clock; found {clock_calls}"


def test_invalid_pool_policy_fails_named():
    document = base_document()
    document["pools"][0]["policy"] = "unlimited"
    assert_named_error(lambda: validate(document), names="policy",
                       condition="unknown pool policy must fail named")


def test_dated_policy_override_applies_through_until_and_reports_expiration():
    document = base_document()
    document["pools"][0]["policy"] = "protect"
    document["overrides"] = [{"pool": "big-a", "policy": "spend-down",
                              "until": "2026-10-02", "source": "quota review"}]
    config = validate(document)
    on_date = pool_config.effective_policy(config, "big-a", date(2026, 10, 2))
    after = pool_config.effective_policy(config, "big-a", date(2026, 10, 3))
    assert on_date.policy == "spend-down", "override must apply through its until date"
    assert on_date.expired_overrides == (), "active override must not be reported expired"
    assert after.policy == "protect", "expired override must restore the pool policy"
    assert after.expired_overrides == config.overrides, "expired override must be reported separately"


def test_override_does_not_change_another_pool():
    document = base_document()
    document["overrides"] = [{"pool": "big-a", "policy": "protect",
                              "until": "2026-10-02", "source": "review"}]
    config = validate(document)
    result = pool_config.effective_policy(config, "big-b", date(2026, 10, 2))
    assert result.policy == "pace", "an override for big-a must not change big-b"
    assert result.expired_overrides == (), "another pool's override must not be reported"


def test_last_active_override_for_same_pool_wins():
    document = base_document()
    document["overrides"] = [
        {"pool": "big-a", "policy": "protect", "until": "2026-10-03", "source": "first"},
        {"pool": "big-a", "policy": "spend-down", "until": "2026-10-02", "source": "last"},
    ]
    config = validate(document)
    result = pool_config.effective_policy(config, "big-a", date(2026, 10, 2))
    assert result.policy == "spend-down", "last active override must win"


def test_override_until_requires_canonical_iso_date():
    document = base_document()
    document["overrides"] = [{"pool": "big-a", "policy": "protect",
                              "until": "20261002", "source": "review"}]
    assert_named_error(lambda: validate(document), names="until",
                       condition="non-canonical override date must fail named")


@pytest.mark.parametrize("field,value", [
    ("pool", "missing"), ("policy", "unlimited"), ("until", "bad-date"),
    ("until", None), ("source", ""),
])
def test_invalid_override_fails_named(field, value):
    document = base_document()
    document["overrides"] = [{"pool": "big-a", "policy": "protect",
                              "until": "2026-10-02", "source": "review"}]
    document["overrides"][0][field] = value
    assert_named_error(lambda: validate(document), names=field,
                       condition=f"invalid override {field} must fail named")


def test_missing_until_and_unknown_effective_pool_fail_named():
    document = base_document()
    document["overrides"] = [{"pool": "big-a", "policy": "protect", "source": "review"}]
    assert_named_error(lambda: validate(document), names="until",
                       condition="missing override until must fail named")
    config = validate(base_document())
    assert_named_error(lambda: pool_config.effective_policy(config, "absent", date(2026, 10, 2)),
                       names="unknown pool", condition="unknown effective pool must fail named")


def test_override_array_and_fields_fail_named():
    document = base_document()
    document["overrides"] = {"pool": "big-a"}
    assert_named_error(lambda: validate(document), names="overrides",
                       condition="overrides must be an array")
    document["overrides"] = [{"pool": "big-a", "policy": "protect",
                              "until": "2026-10-02", "source": "review", "extra": True}]
    assert_named_error(lambda: validate(document), names="extra",
                       condition="unknown override fields must fail named")


def test_seed_has_only_neutral_work_kind_names():
    document = pool_config.read_document(SHIPPED_DEFAULTS)
    assert document == {
        "version": 1, "pools": [], "models": [],
        "work_kinds": [{"id": kind, "models": []} for kind in (
            "orchestration", "hard_build", "mechanical_build", "docs",
            "review", "second_review", "lint", "research",
        )],
    }


def test_baseline_order_for_every_kind(monkeypatch, guard):
    baseline = install_baseline(monkeypatch)
    config = pool_config.load_pool_config(model_selection_guard=guard)
    assert [kind.id for kind in config.work_kinds] == [
        kind["id"] for kind in instance_document()["work_kinds"]
    ]
    for kind in instance_document()["work_kinds"]:
        assert pool_config.resolve_eligible_models(config, kind["id"]) == tuple(kind["models"])
    assert config.read_sources[1].path == baseline
    assert config.read_sources[1].sha256 is not None


# Retired policy uses neutral literals supplied by the caller.


@pytest.mark.parametrize("section,index,field,value,locator", [
    ("pools", 0, "id", "old-forge", "pools[0].id"),
    ("models", 0, "id", "old-forge/anvil", "models[0].id"),
    ("models", 0, "pool", "old-forge", "models[0].pool"),
    ("work_kinds", 0, "models", ["old-forge/anvil"], "work_kinds[0].models[0]"),
    ("disabled_pools", None, None, ["old-forge"], "disabled_pools[0]"),
    ("overrides", None, None, [{"pool": "old-forge"}], "overrides[0].pool"),
])
def test_retired_placements(section, index, field, value, locator):
    document = base_document()
    if index is None:
        document[section] = value
    else:
        document[section][index][field] = value
    with pytest.raises(PoolConfigError, match="pool_config_retired_pool") as raised:
        validate(document)
    assert locator in str(raised.value)


def test_defaults_fixture_is_complete(guard):
    config = pool_config.load_pool_config(
        None, defaults_path=FIXTURES / "defaults.json", model_selection_guard=guard
    )
    assert config.pools_by_id["p1"].label == "Primary quota"
    assert config.pools_by_id["p2"].label is None
    for kind in instance_document()["work_kinds"]:
        assert pool_config.resolve_eligible_models(config, kind["id"]) == tuple(kind["models"])


def test_override_fixture_replaces_and_appends(guard):
    config = pool_config.load_pool_config(
        FIXTURES / "override.json", defaults_path=FIXTURES / "defaults.json",
        model_selection_guard=guard,
    )
    assert [pool.id for pool in config.pools] == ["p1", "p2", "s1", "s2", "local"]
    assert config.pools_by_id["p1"].protected_headroom_percent == 15
    assert config.disabled_pools == ("s1",)
    assert pool_config.resolve_eligible_models(config, "docs") == (
        "glass::prism.2", "forge::anvil.8",
    )
    assert pool_config.resolve_eligible_models(config, "triage") == (
        "local::tool.1", "forge::anvil.8",
    )
    assert pool_config.resolve_eligible_models(config, "mechanical_build") == (
        "glass::prism.2", "forge::anvil.8",
    )


def test_promotion_fixture_uses_explicit_inventory(guard):
    config = pool_config.load_pool_config(
        FIXTURES / "promote-grok.json", defaults_path=FIXTURES / "defaults.json",
        model_selection_guard=guard,
    )
    assert pool_config.resolve_eligible_models(config, "hard_build")[0] == "spark::tool.1"


@pytest.mark.parametrize("filename,diagnostic", [
    ("missing-field.json", "is missing required field 'tier'"),
    ("invalid-model.json", "names the undeclared model 'missing::tool.1'"),
])
def test_invalid_fixture_fails_named(guard, filename, diagnostic):
    assert_named_error(
        lambda: pool_config.load_pool_config(
            FIXTURES / filename, defaults_path=FIXTURES / "defaults.json",
            model_selection_guard=guard,
        ),
        names=diagnostic, condition="invalid explicit instance overlay",
    )


def test_same_config_and_work_kind_resolve_identically_every_time():
    config = validate(instance_document())
    orders = {pool_config.resolve_eligible_models(config, "docs") for _ in range(50)}
    assert len(orders) == 1, f"resolution is not deterministic: {orders}"


def test_two_independent_loads_of_one_document_agree(guard):
    first = pool_config.load_pool_config(None, defaults_path=FIXTURES / "defaults.json", model_selection_guard=guard)
    second = pool_config.load_pool_config(None, defaults_path=FIXTURES / "defaults.json", model_selection_guard=guard)
    assert [
        pool_config.resolve_eligible_models(first, kind.id) for kind in first.work_kinds
    ] == [
        pool_config.resolve_eligible_models(second, kind.id)
        for kind in second.work_kinds
    ], "two loads of the same document resolved differently"

def test_ordering_does_not_move_with_the_environment(monkeypatch):
    config = validate(instance_document())
    before = pool_config.resolve_eligible_models(config, "mechanical_build")
    for name in ("HOME", "TZ", "HARNESS_ROOT", "POOL_CONFIG", "LANG", "USER"):
        monkeypatch.setenv(name, "a-value-the-resolver-must-not-read")
    after = pool_config.resolve_eligible_models(config, "mechanical_build")
    assert before == after, (
        "the eligible order changed with the environment, so it is not "
        f"portable: {before} then {after}"
    )


def test_resolution_takes_a_config_and_a_work_kind_and_nothing_else():
    import inspect

    parameters = list(
        inspect.signature(pool_config.resolve_eligible_models).parameters
    )
    assert parameters == ["config", "work_kind"], (
        "resolution must take no further input — a schedule, job or meter "
        f"parameter would couple it to one user's own setup, got {parameters}"
    )


def test_work_kind_that_is_not_declared_fails_named_and_chooses_nothing():
    config = validate(instance_document())
    assert_named_error(
        lambda: pool_config.resolve_eligible_models(config, "deployment"),
        names="work kind 'deployment' is not declared in work_kinds",
        condition="an undeclared work kind must fail named rather than resolve a default pool",
    )


# ---------------------------------------------------------------------------
# reading a document
# ---------------------------------------------------------------------------


def test_unreadable_configuration_file_fails_named(tmp_path):
    missing = tmp_path / "absent.json"
    assert_named_error(
        lambda: pool_config.load_pool_config(missing),
        names=str(missing),
        condition="a configuration file that does not exist must fail named",
    )


def test_malformed_json_fails_named(tmp_path):
    broken = tmp_path / "broken.json"
    broken.write_text('{"version": 1,', encoding="utf-8")
    assert_named_error(
        lambda: pool_config.load_pool_config(broken),
        names="is not valid JSON",
        condition="a configuration file that is not valid JSON must fail named",
    )


def test_json_that_is_not_an_object_fails_named(tmp_path):
    listed = write_json(tmp_path / "listed.json", ["pools"])
    assert_named_error(
        lambda: pool_config.load_pool_config(listed),
        names="did not parse to a JSON object",
        condition="a configuration document that is not a JSON object must fail named",
    )


# ---------------------------------------------------------------------------
# document-level validation
# ---------------------------------------------------------------------------


def test_document_that_is_not_a_mapping_fails_named():
    assert_named_error(
        lambda: validate(["not", "a", "document"]),
        names="the configuration document must be a JSON object",
        condition="a non-object document must fail named",
    )


def test_missing_version_fails_named():
    document = base_document()
    del document["version"]
    assert_named_error(
        lambda: validate(document),
        names="is missing required field 'version'",
        condition="a document with no version must fail named",
    )


def test_non_integer_version_fails_named():
    document = base_document()
    document["version"] = True
    assert_named_error(
        lambda: validate(document),
        names="version must be an integer",
        condition="a non-integer version must fail named (a JSON true is an int in Python)",
    )


def test_unsupported_version_fails_named():
    document = base_document()
    document["version"] = 2
    assert_named_error(
        lambda: validate(document),
        names="version 2 is not supported",
        condition="a version this reader does not understand must fail named",
    )


def test_unknown_top_level_field_fails_named():
    document = base_document()
    document["work_kind"] = []
    assert_named_error(
        lambda: validate(document),
        names="has unknown field(s) ['work_kind']",
        condition="a mistyped top-level section must fail named rather than silently leave the defaults in place",
    )


def test_non_string_note_fails_named():
    document = base_document()
    document["note"] = 17
    assert_named_error(
        lambda: validate(document),
        names="note must be a string",
        condition="a non-string note must fail named",
    )


# ---------------------------------------------------------------------------
# pools
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("label", [
    "A", "Équipe 🚀", "e\u0301quipe", "🚀" * 80, "inside space", "\ue000",
], ids=["one", "unicode", "combining", "80-code-points", "inner-space", "private-use"])
def test_quota_label_preserves_text_and_allows_duplicates(label):
    document = base_document()
    document["pools"][0]["label"] = label
    document["pools"][1]["label"] = label
    config = validate(document)
    assert config.pools_by_id["big-a"].label == label, "quota label must be preserved exactly"
    assert config.pools_by_id["big-b"].label == label, "duplicate labels must not change pool identity"
    assert config.pools_by_id["big-a"].id == "big-a"
    assert config.pools_by_id["big-b"].id == "big-b"


def test_absent_label_loads_none():
    assert all(pool.label is None for pool in validate(base_document()).pools), (
        "unlabelled pools must load label=None"
    )


@pytest.mark.parametrize("index", [0, 2])
@pytest.mark.parametrize("label", [
    "", " leading", "trailing ", "\u00a0leading", "trailing\u2003",
    "a\nb", "a\rb", "a\tb", "a\x00b", "a\x7fb", "a\x85b",
    "a\u200bb", "a\ud800b", "a\u2028b", "a\u2029b", "x" * 81,
    42, True, [], {}, None,
], ids=[
    "empty", "leading", "trailing", "unicode-leading", "unicode-trailing",
    "newline", "carriage-return", "tab", "nul", "del", "c1",
    "format", "surrogate", "line-separator", "paragraph-separator", "too-long",
    "number", "bool", "list", "object", "null",
])
def test_invalid_label_fails_named(index, label):
    document = base_document()
    document["pools"][index]["label"] = label
    pool_id = document["pools"][index]["id"]
    message = assert_named_error(
        lambda: validate(document),
        names=f"pools[{index}] ('{pool_id}').label",
        condition="invalid label must fail closed",
    )
    assert "must be a non-empty single-line string of at most 80 characters" in message


@pytest.mark.parametrize("layer", ["seed", "baseline", "overlay"])
@pytest.mark.parametrize("label", [42, "x" * 81, "a\u200bb", None],
                         ids=["number", "too-long", "format", "null"])
def test_invalid_label_in_each_layer_cannot_be_shadowed(tmp_path, monkeypatch, guard, layer, label):
    document = instance_document()
    document["pools"][0]["label"] = label
    seed = write_json(tmp_path / "seed.json", document if layer == "seed" else instance_document())
    install_baseline(monkeypatch, document if layer == "baseline" else instance_document())
    overlay = write_json(
        tmp_path / "overlay.json", document if layer == "overlay" else instance_document()
    )
    # Use a full later replacement so invalid seed/baseline labels would disappear
    # if only the merged document were checked.
    monkeypatch.setattr(pool_config, "SHIPPED_DEFAULTS_PATH", seed)
    message = assert_named_error(
        lambda: pool_config.load_pool_config(overlay, model_selection_guard=guard),
        names="pools[0] ('p1').label",
        condition=f"invalid {layer} label must be checked before replacement",
    )
    assert f"{layer} layer" in message


@pytest.mark.parametrize("layer", ["seed", "baseline", "overlay"])
def test_label_loads_from_each_selected_layer(tmp_path, monkeypatch, guard, layer):
    document = instance_document()
    document["pools"][0]["label"] = "Exact Équipe 🚀"
    seed = write_json(tmp_path / "seed.json", document if layer == "seed" else neutral_document())
    monkeypatch.setattr(pool_config, "SHIPPED_DEFAULTS_PATH", seed)
    if layer == "baseline":
        install_baseline(monkeypatch, document)
    overlay = write_json(tmp_path / "overlay.json", document) if layer == "overlay" else None
    config = pool_config.load_pool_config(overlay, model_selection_guard=guard)
    assert config.pools_by_id["p1"].label == "Exact Équipe 🚀"


def test_missing_pools_section_fails_named():
    document = base_document()
    del document["pools"]
    assert_named_error(
        lambda: validate(document),
        names="is missing required field 'pools'",
        condition="a document with no pools section must fail named",
    )


def test_pools_section_of_the_wrong_type_fails_named():
    document = base_document()
    document["pools"] = {"big-a": "primary"}
    assert_named_error(
        lambda: validate(document),
        names="pools must be a JSON array",
        condition="a pools section that is not an array must fail named",
    )


def test_empty_pools_section_fails_named():
    document = base_document()
    document["pools"] = []
    assert_named_error(
        lambda: validate(document),
        names="pools must declare at least one entry",
        condition="an empty pools section must fail named",
    )


def test_pool_entry_that_is_not_an_object_fails_named():
    document = base_document()
    document["pools"][1] = "big-b"
    assert_named_error(
        lambda: validate(document),
        names="pools[1] must be a JSON object",
        condition="a pool entry that is not an object must fail named",
    )


def test_pool_with_an_empty_id_fails_named():
    document = base_document()
    document["pools"][0]["id"] = "   "
    assert_named_error(
        lambda: validate(document),
        names="pools[0].id must be a non-empty string",
        condition="a pool with a blank id must fail named",
    )


def test_pool_with_an_unknown_field_fails_named():
    document = base_document()
    document["pools"][0]["protected_headroom"] = 10
    assert_named_error(
        lambda: validate(document),
        names="has unknown field(s) ['protected_headroom']",
        condition="a mistyped pool field must fail named rather than be dropped",
    )


def test_duplicate_pool_id_fails_named():
    document = base_document()
    document["pools"].append({"id": "big-a", "tier": "secondary", "windows": ["7d"]})
    assert_named_error(
        lambda: validate(document),
        names="declares pool id 'big-a' a second time",
        condition="a pool id declared twice must fail named rather than let one entry win silently",
    )


def test_unknown_pool_tier_fails_named():
    document = base_document()
    document["pools"][2]["tier"] = "tertiary"
    assert_named_error(
        lambda: validate(document),
        names="tier must be one of ['primary', 'secondary']",
        condition="a tier outside primary/secondary must fail named",
    )


def test_pool_with_no_windows_field_fails_named():
    document = base_document()
    del document["pools"][0]["windows"]
    assert_named_error(
        lambda: validate(document),
        names="is missing required field 'windows'",
        condition="a pool that declares no windows must fail named",
    )


def test_pool_with_an_empty_windows_list_fails_named():
    document = base_document()
    document["pools"][0]["windows"] = []
    assert_named_error(
        lambda: validate(document),
        names="windows must declare at least one entry",
        condition="a pool with an empty windows list must fail named",
    )


def test_non_string_window_fails_named():
    document = base_document()
    document["pools"][0]["windows"] = ["5h", 7]
    assert_named_error(
        lambda: validate(document),
        names="windows[1] must be a non-empty string",
        condition="a window that is not a string must fail named",
    )


def test_duplicate_window_fails_named():
    document = base_document()
    document["pools"][0]["windows"] = ["7d", "7d"]
    assert_named_error(
        lambda: validate(document),
        names="declares window '7d' a second time",
        condition="a window declared twice must fail named",
    )


def test_no_primary_pool_at_all_fails_named():
    document = base_document()
    for pool in document["pools"]:
        pool["tier"] = "secondary"
    assert_named_error(
        lambda: validate(document),
        names="pools declares no primary pool",
        condition="a configuration with only secondary pools must fail named",
    )


# ---------------------------------------------------------------------------
# protected primary headroom
# ---------------------------------------------------------------------------


def test_protected_headroom_is_carried_on_a_primary_pool():
    document = base_document()
    document["pools"][0]["protected_headroom_percent"] = 20
    config = validate(document)
    assert config.pools_by_id["big-a"].protected_headroom_percent == 20


def test_protected_headroom_with_protect_policy_is_valid():
    document = base_document()
    document["pools"][0].update(policy="protect", protected_headroom_percent=20)
    assert validate(document).pools_by_id["big-a"].protected_headroom_percent == 20


@pytest.mark.parametrize("pool_index,policy", [(0, "spend-down"), (2, None)])
def test_protected_headroom_with_spend_down_fails_named(pool_index, policy):
    document = base_document()
    document["pools"][pool_index]["protected_headroom_percent"] = 10
    if policy is not None:
        document["pools"][pool_index]["policy"] = policy
    assert_named_error(
        lambda: validate(document), names="protected_headroom_percent requires policy",
        condition="spend-down policy must refuse protected headroom",
    )


def test_protected_headroom_of_the_wrong_type_fails_named():
    document = base_document()
    document["pools"][0]["protected_headroom_percent"] = "20%"
    assert_named_error(
        lambda: validate(document),
        names="protected_headroom_percent must be an integer percentage",
        condition="a non-integer protected amount must fail named",
    )


def test_protected_headroom_out_of_range_fails_named():
    document = base_document()
    document["pools"][0]["protected_headroom_percent"] = 140
    assert_named_error(
        lambda: validate(document),
        names="protected_headroom_percent must be between 0 and 100",
        condition="a protected amount outside 0-100 must fail named",
    )


def test_protected_headroom_on_a_secondary_pool_fails_named():
    document = base_document()
    document["pools"][2]["protected_headroom_percent"] = 10
    document["pools"][2]["policy"] = "protect"
    assert_named_error(
        lambda: validate(document),
        names="a protected amount may only be declared on a primary pool",
        condition="a protected amount on a secondary pool must fail named",
    )


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------


def test_missing_models_section_fails_named():
    document = base_document()
    del document["models"]
    assert_named_error(
        lambda: validate(document),
        names="is missing required field 'models'",
        condition="a document with no models section must fail named",
    )


def test_model_entry_that_is_not_an_object_fails_named():
    document = base_document()
    document["models"][0] = "model-big-a"
    assert_named_error(
        lambda: validate(document),
        names="models[0] must be a JSON object",
        condition="a model entry that is not an object must fail named",
    )


def test_model_with_an_unknown_field_fails_named():
    document = base_document()
    document["models"][0]["provider"] = "big-a"
    assert_named_error(
        lambda: validate(document),
        names="has unknown field(s) ['provider']",
        condition="a mistyped model field must fail named",
    )


def test_duplicate_model_id_fails_named():
    document = base_document()
    document["models"].append({"id": "model-big-a", "pool": "big-b"})
    assert_named_error(
        lambda: validate(document),
        names="declares model id 'model-big-a' a second time",
        condition="a model id declared twice must fail named rather than resolve to whichever pool wins",
    )


def test_model_in_an_undeclared_pool_fails_named():
    document = base_document()
    document["models"][0]["pool"] = "big-c"
    assert_named_error(
        lambda: validate(document),
        names="names the undeclared pool 'big-c'",
        condition="a model pointing at a pool that is not declared must fail named",
    )


def test_model_with_no_pool_fails_named():
    document = base_document()
    del document["models"][0]["pool"]
    assert_named_error(
        lambda: validate(document),
        names="is missing required field 'pool'",
        condition="a model that names no pool must fail named rather than be assigned one",
    )


# ---------------------------------------------------------------------------
# work kinds
# ---------------------------------------------------------------------------


def test_missing_work_kinds_section_fails_named():
    document = base_document()
    del document["work_kinds"]
    assert_named_error(
        lambda: validate(document),
        names="is missing required field 'work_kinds'",
        condition="a document with no work_kinds section must fail named",
    )


def test_work_kind_entry_that_is_not_an_object_fails_named():
    document = base_document()
    document["work_kinds"][0] = "build"
    assert_named_error(
        lambda: validate(document),
        names="work_kinds[0] must be a JSON object",
        condition="a work kind entry that is not an object must fail named",
    )


def test_work_kind_with_an_unknown_field_fails_named():
    document = base_document()
    document["work_kinds"][0]["preferred"] = ["model-big-a"]
    assert_named_error(
        lambda: validate(document),
        names="has unknown field(s) ['preferred']",
        condition="a mistyped work kind field must fail named",
    )


def test_duplicate_work_kind_fails_named():
    document = base_document()
    document["work_kinds"].append({"id": "build", "models": ["model-big-a"]})
    assert_named_error(
        lambda: validate(document),
        names="declares work kind 'build' a second time",
        condition="a work kind declared twice must fail named rather than resolve to whichever entry wins",
    )


def test_work_kind_with_no_models_field_fails_named():
    document = base_document()
    del document["work_kinds"][0]["models"]
    assert_named_error(
        lambda: validate(document),
        names="is missing required field 'models'",
        condition="a work kind that names no models must fail named",
    )


def test_work_kind_with_an_empty_model_list_fails_named():
    document = base_document()
    document["work_kinds"][0]["models"] = []
    assert_named_error(
        lambda: validate(document),
        names="models must declare at least one entry",
        condition="a work kind with an empty model list must fail named",
    )


def test_non_string_model_reference_fails_named():
    document = base_document()
    document["work_kinds"][0]["models"] = [None, "model-big-a"]
    assert_named_error(
        lambda: validate(document),
        names="models[0] must be a non-empty string",
        condition="a work kind model reference that is not a string must fail named",
    )


def test_model_listed_twice_in_one_work_kind_fails_named():
    document = base_document()
    document["work_kinds"][1]["models"] = ["model-big-a", "model-big-a"]
    assert_named_error(
        lambda: validate(document),
        names="declares model 'model-big-a' a second time",
        condition="a model listed twice in one work kind must fail named",
    )


# ---------------------------------------------------------------------------
# disabled pools
# ---------------------------------------------------------------------------


def test_disabled_pool_removes_its_models_from_every_order():
    document = base_document()
    document["disabled_pools"] = ["small-a"]
    config = validate(document)
    assert pool_config.resolve_eligible_models(config, "build") == (
        "model-big-b",
        "model-big-a",
    ), "a disabled pool's models must drop out while the declared order of the rest holds"


def test_disabled_pools_of_the_wrong_type_fails_named():
    document = base_document()
    document["disabled_pools"] = "small-a"
    assert_named_error(
        lambda: validate(document),
        names="disabled_pools must be a JSON array",
        condition="a disabled_pools value that is not an array must fail named",
    )


def test_non_string_disabled_pool_fails_named():
    document = base_document()
    document["disabled_pools"] = [3]
    assert_named_error(
        lambda: validate(document),
        names="disabled_pools[0] must be a non-empty string",
        condition="a disabled pool that is not a string must fail named",
    )


def test_disabling_an_undeclared_pool_fails_named():
    document = base_document()
    document["disabled_pools"] = ["small-c"]
    assert_named_error(
        lambda: validate(document),
        names="names the undeclared pool 'small-c'",
        condition="disabling a pool that is not declared must fail named rather than be ignored",
    )


def test_pool_disabled_twice_fails_named():
    document = base_document()
    document["disabled_pools"] = ["small-a", "small-a"]
    assert_named_error(
        lambda: validate(document),
        names="declares pool id 'small-a' a second time",
        condition="a pool disabled twice must fail named",
    )


# ---------------------------------------------------------------------------
# the fallback-direction rules
# ---------------------------------------------------------------------------


def test_work_kind_drawing_on_two_secondary_pools_fails_named():
    document = base_document()
    document["work_kinds"][0]["models"] = [
        "model-small-a",
        "model-small-b",
        "model-big-a",
    ]
    assert_named_error(
        lambda: validate(document),
        names="a secondary pool never covers for another secondary pool",
        condition="a fallback chain running from one secondary pool into another must fail named",
    )


def test_two_models_of_the_same_secondary_pool_are_allowed():
    document = base_document()
    document["models"].append({"id": "model-small-a-2", "pool": "small-a"})
    document["work_kinds"][0]["models"] = [
        "model-small-a",
        "model-small-a-2",
        "model-big-a",
    ]
    config = validate(document)
    assert pool_config.resolve_eligible_models(config, "build") == (
        "model-small-a",
        "model-small-a-2",
        "model-big-a",
    ), "two models of ONE secondary pool are one pool, not a small-to-small fallback"


def test_work_kind_with_no_primary_lane_fails_named():
    document = base_document()
    document["work_kinds"][0]["models"] = ["model-small-a"]
    assert_named_error(
        lambda: validate(document),
        names="with no primary-pool model",
        condition="a work kind with no primary-pool lane must fail named",
    )


def test_work_kind_left_with_no_primary_lane_after_disabling_fails_named():
    document = base_document()
    document["work_kinds"][0]["models"] = ["model-small-a", "model-big-a"]
    document["disabled_pools"] = ["big-a"]
    assert_named_error(
        lambda: validate(document),
        names="with no primary-pool model",
        condition="disabling a pool that was a work kind's only primary lane must fail named",
    )


def test_work_kind_emptied_by_disabling_fails_named():
    document = base_document()
    document["work_kinds"][0]["models"] = ["model-small-a"]
    document["work_kinds"][0]["models"] = ["model-small-a", "model-big-a"]
    document["disabled_pools"] = ["small-a", "big-a"]
    document["work_kinds"][1]["models"] = ["model-big-b"]
    assert_named_error(
        lambda: validate(document),
        names="has no model left once disabled_pools",
        condition="a work kind every model of which sits in a disabled pool must fail named",
    )


# ---------------------------------------------------------------------------
# merge semantics
# ---------------------------------------------------------------------------


def test_merge_replaces_a_matching_entry_whole_and_keeps_its_position():
    base = base_document()
    merged = pool_config.merge_documents(
        base,
        {"pools": [{"id": "big-b", "tier": "secondary", "windows": ["monthly"]}]},
    )
    assert [pool["id"] for pool in merged["pools"]] == [
        "big-a",
        "big-b",
        "small-a",
        "small-b",
    ], "an overriding entry must keep the position of the entry it replaces"
    assert merged["pools"][1] == {
        "id": "big-b",
        "tier": "secondary",
        "windows": ["monthly"],
    }, "an overriding entry replaces the shipped entry whole, never field by field"


@pytest.mark.parametrize(
    ("section", "entries", "error_name"),
    [
        (
            "pools",
            [
                {"id": "big-b", "tier": "primary", "windows": ["5h"]},
                {"id": "big-b", "tier": "primary", "windows": ["monthly"]},
            ],
            "declares pool id 'big-b' a second time",
        ),
        (
            "models",
            [
                {"id": "model-big-b", "pool": "big-a"},
                {"id": "model-big-b", "pool": "big-b"},
            ],
            "declares model id 'model-big-b' a second time",
        ),
        (
            "work_kinds",
            [
                {"id": "review", "models": ["model-big-b"]},
                {"id": "review", "models": ["model-big-a"]},
            ],
            "declares work kind 'review' a second time",
        ),
    ],
)
def test_merge_with_duplicate_override_ids_fails_named(
    tmp_path, section, entries, error_name
):
    defaults_path = write_json(tmp_path / "defaults.json", base_document())
    override_path = write_json(tmp_path / "override.json", {section: entries})
    assert_named_error(
        lambda: pool_config.load_pool_config(
            override_path, defaults_path=defaults_path
        ),
        names=error_name,
        condition=(
            f"duplicate ids in the {section} override array must fail named "
            "rather than let one declaration win silently"
        ),
    )


def test_merge_appends_an_entry_with_a_new_id():
    base = base_document()
    merged = pool_config.merge_documents(
        base, {"pools": [{"id": "small-c", "tier": "secondary", "windows": ["7d"]}]}
    )
    assert [pool["id"] for pool in merged["pools"]][-1] == "small-c", (
        "an entry with an id the defaults do not carry must append"
    )


def test_merge_replaces_a_non_section_key_outright():
    base = base_document()
    base["disabled_pools"] = ["small-a"]
    merged = pool_config.merge_documents(base, {"disabled_pools": ["small-b"]})
    assert merged["disabled_pools"] == ["small-b"], (
        "a top-level key that is not an entry section is replaced, not merged"
    )


def test_merge_leaves_untouched_sections_alone():
    base = base_document()
    merged = pool_config.merge_documents(base, {"disabled_pools": []})
    assert merged["pools"] == base["pools"]
    assert merged["models"] == base["models"]
    assert merged["work_kinds"] == base["work_kinds"]


# ---------------------------------------------------------------------------
# the command line
# ---------------------------------------------------------------------------


def test_cli_prints_the_eligible_order_one_per_line(capsys, monkeypatch, guard):
    install_baseline(monkeypatch)
    exit_code = pool_config.main([
        "--work-kind", "mechanical_build", "--model-selection-guard", str(guard),
    ])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out.splitlines() == ["spark::tool.1", "glass::prism.2", "forge::anvil.8"]


def test_cli_applies_a_user_configuration(capsys, guard):
    exit_code = pool_config.main([
        "--work-kind", "docs", "--config", str(FIXTURES / "defaults.json"),
        "--model-selection-guard", str(guard),
    ])
    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out.splitlines() == ["spark::tool.1", "glass::prism.2", "forge::anvil.8"]


def test_cli_refuses_missing_guard(capsys):
    assert pool_config.main([
        "--work-kind", "docs", "--config", str(FIXTURES / "defaults.json"),
    ]) == 2
    captured = capsys.readouterr()
    assert "model_selection_guard" in captured.err
    assert captured.out == ""


def test_cli_unconfigured(capsys, guard):
    assert pool_config.main(["--work-kind", "docs", "--model-selection-guard", str(guard)]) == 2
    captured = capsys.readouterr()
    assert captured.err == pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE + "\n"
    assert captured.out == ""


def test_cli_refuses_an_undeclared_work_kind(capsys, guard):
    assert pool_config.main([
        "--work-kind", "deployment", "--config", str(FIXTURES / "defaults.json"),
        "--model-selection-guard", str(guard),
    ]) == 2
    captured = capsys.readouterr()
    assert "is not declared in work_kinds" in captured.err
    assert captured.out == ""


@pytest.mark.parametrize("label", [42, "x" * 81, None], ids=["number", "too-long", "null"])
def test_cli_invalid_label_has_only_named_stderr(tmp_path, capsys, guard, label):
    document = instance_document()
    document["pools"][0]["label"] = label
    config = write_json(tmp_path / "config.json", document)
    assert pool_config.main([
        "--work-kind", "docs", "--config", str(config),
        "--model-selection-guard", str(guard),
    ]) == 2, "invalid label must produce CLI exit 2"
    captured = capsys.readouterr()
    assert captured.out == "", "invalid label must not emit a model"
    assert "pools[0] ('p1').label" in captured.err


def test_cli_requires_a_work_kind():
    with pytest.raises(SystemExit) as raised:
        pool_config.main([])
    assert raised.value.code == 2


def test_retirement_precedes_unknown_key():
    document = base_document()
    document.update(disabled_pools=["old-forge"], unrelated_field=True)
    assert_named_error(
        lambda: validate(document), names="pool_config_retired_pool",
        condition="retirement precedes unknown top-level field",
    )


def neutral_document():
    return pool_config.read_document(SHIPPED_DEFAULTS)


@pytest.mark.parametrize("mode", ["baseline-none", "baseline-explicit", "seed-none", "seed-discover", "seed-explicit", "explicit-packaged"])
def test_selected_path_modes(tmp_path, monkeypatch, guard, mode):
    baseline = install_baseline(monkeypatch)
    overlay = pool_config.pool_override_path()
    changed = {"work_kinds": [{"id": "docs", "models": ["forge::anvil.9", "glass::prism.2"]}]}
    explicit = write_json(tmp_path / "explicit.json", changed)
    seed = write_json(tmp_path / "seed.json", instance_document())
    kwargs = {"model_selection_guard": guard}
    if mode.startswith("seed-"):
        baseline.write_text("{broken", encoding="utf-8")
        kwargs["defaults_path"] = seed
    if mode in ("baseline-none", "baseline-explicit", "seed-none", "seed-explicit"):
        overlay.write_text("{broken", encoding="utf-8")
    else:
        write_json(overlay, changed)
    if mode == "explicit-packaged":
        with pytest.raises(PoolConfigError) as raised:
            pool_config.load_pool_config(None, defaults_path=SHIPPED_DEFAULTS, **kwargs)
        assert raised.value.args == (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)
        return
    if mode.endswith("-none"):
        config = pool_config.load_pool_config(None, **kwargs)
    elif mode.endswith("-explicit"):
        config = pool_config.load_pool_config(explicit, **kwargs)
    else:
        config = pool_config.load_pool_config(**kwargs)
    expected = tuple(instance_document()["work_kinds"][3]["models"]) if mode.endswith("-none") else ("forge::anvil.9", "glass::prism.2")
    assert pool_config.resolve_eligible_models(config, "docs") == expected
    assert tuple(s.layer for s in config.read_sources) == ("seed", "baseline", "overlay")
    assert config.read_sources[1].path == (None if mode.startswith("seed-") else baseline)
    assert config.read_sources[2].path == (None if mode.endswith("-none") else explicit if mode.endswith("-explicit") else overlay)


def test_defaults_none_is_not_discovery(guard):
    with pytest.raises(PoolConfigError, match="defaults_path"):
        pool_config.load_pool_config(None, defaults_path=None, model_selection_guard=guard)


def test_full_overlay_without_baseline(guard):
    overlay = pool_config.pool_override_path()
    overlay.parent.mkdir(parents=True)
    write_json(overlay, instance_document())
    config = pool_config.load_pool_config(model_selection_guard=guard)
    assert pool_config.resolve_eligible_models(config, "docs") == tuple(instance_document()["work_kinds"][3]["models"])
    with pytest.raises(PoolConfigError) as raised:
        pool_config.load_pool_config(None, model_selection_guard=guard)
    assert raised.value.args == (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)


@pytest.mark.parametrize("layer", ["baseline", "overlay"])
@pytest.mark.parametrize("fault", ["json", "null", "unreadable", "dangling", "duplicate-key", "utf8"])
def test_broken_present_layer_never_falls_back(monkeypatch, guard, layer, fault):
    if layer == "overlay":
        install_baseline(monkeypatch)
        path = pool_config.pool_override_path()
    else:
        path = pool_config.overrides.toolkit_override_path("pool-defaults.json")
        path.parent.mkdir(parents=True)
    previous = pool_config.overrides.previous_toolkit_config_dir() / path.name
    previous.parent.mkdir(parents=True)
    write_json(previous, instance_document())
    if fault in ("unreadable", "dangling"):
        if fault == "unreadable":
            path.mkdir()
        else:
            path.symlink_to(path.with_name("missing-target"))
    else:
        path.write_bytes({"json": b"{", "null": b"null", "duplicate-key": b'{"version":1,"version":1}', "utf8": b"\xff"}[fault])
    with pytest.raises(PoolConfigError) as raised:
        pool_config.load_pool_config(model_selection_guard=guard)
    assert str(path) in str(raised.value)


@pytest.mark.parametrize("layer", ["seed", "overlay"])
def test_required_explicit_file_is_required(tmp_path, guard, layer):
    missing = tmp_path / "absent.json"
    with pytest.raises(PoolConfigError) as raised:
        if layer == "seed":
            pool_config.load_pool_config(None, defaults_path=missing, model_selection_guard=guard)
        else:
            pool_config.load_pool_config(missing, model_selection_guard=guard)
    assert str(missing) in str(raised.value)


def test_paths_are_discovered_per_file_at_call_time(tmp_path, monkeypatch, guard):
    first = install_baseline(monkeypatch)
    old_overlay = pool_config.overrides.previous_toolkit_config_dir() / "pool-config.json"
    old_overlay.parent.mkdir(parents=True)
    write_json(old_overlay, {"work_kinds": [{"id": "docs", "models": ["forge::anvil.9"]}]})
    config = pool_config.load_pool_config(model_selection_guard=guard)
    assert config.read_sources[1].path == first
    assert config.read_sources[2].path == old_overlay
    assert pool_config.resolve_eligible_models(config, "docs") == ("forge::anvil.9",)
    monkeypatch.setenv("HOME", str(tmp_path / "second-home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative")
    second = install_baseline(monkeypatch)
    assert second != first
    config = pool_config.load_pool_config(model_selection_guard=guard)
    assert config.read_sources[1].path == second
    assert pool_config.resolve_eligible_models(config, "docs") == tuple(instance_document()["work_kinds"][3]["models"])


@pytest.mark.parametrize("boundary", ["load", "direct"])
@pytest.mark.parametrize("section", ["pools", "models", "work_kinds"])
def test_partial_inventory_is_not_unconfigured(tmp_path, guard, boundary, section):
    document = neutral_document()
    if section == "work_kinds":
        document["work_kinds"][0]["models"] = ["missing"]
    else:
        document[section] = [instance_document()[section][0]]
    with pytest.raises(PoolConfigError) as raised:
        if boundary == "load":
            path = write_json(tmp_path / "partial.json", document)
            pool_config.load_pool_config(None, defaults_path=path, model_selection_guard=guard)
        else:
            validate(document)
    assert raised.value.args != (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)
    assert "must declare at least one entry" in str(raised.value)


@pytest.mark.parametrize("layer", ["baseline", "overlay", "direct"])
@pytest.mark.parametrize("section", ["pools", "models", "work_kinds"])
def test_duplicate_validation_boundaries(monkeypatch, guard, layer, section):
    document = instance_document()
    entry = copy.deepcopy(document[section][0])
    document[section].append(entry)
    if layer == "baseline":
        install_baseline(monkeypatch, document)
        write_json(pool_config.pool_override_path(), {section: [entry]})
    elif layer == "overlay":
        install_baseline(monkeypatch)
        write_json(pool_config.pool_override_path(), {section: [entry, entry]})
    with pytest.raises(PoolConfigError) as raised:
        if layer == "direct":
            validate(document)
        else:
            pool_config.load_pool_config(model_selection_guard=guard)
    assert "a second time" in str(raised.value)
    if layer != "direct":
        assert layer + " layer" in str(raised.value)


def test_billing_inherits_effective_baseline_only(monkeypatch, guard):
    document = instance_document()
    document["pools"][0]["note"] = "not inherited"
    document["pools"][0]["label"] = "not inherited"
    install_baseline(monkeypatch, document)
    write_json(pool_config.pool_override_path(), {"pools": [{"id": "p1", "tier": "primary", "windows": ["monthly"]}]})
    pool = pool_config.load_pool_config(model_selection_guard=guard).pools_by_id["p1"]
    assert (pool.billing, pool.windows, pool.note, pool.label) == ("quota", ("monthly",), None, None)


def test_api_billing_inherits_effective_baseline(monkeypatch, guard):
    document = json.loads((FIXTURES / "one-api-pool.json").read_text(encoding="utf-8"))
    install_baseline(monkeypatch, document)
    write_json(pool_config.pool_override_path(), {"pools": [{"id": "work-api", "tier": "primary", "ceiling": 6}]})
    config = pool_config.load_pool_config(model_selection_guard=guard)
    assert config.pools_by_id["work-api"].billing == "api"
    assert config.pools_by_id["work-api"].label is None, "replacing api entries must not inherit labels"
    assert pool_config.cheapest_within_ceiling(config, "work-api", ("forge::anvil.8", "forge::anvil.9")) == ("forge::anvil.9",)


def test_disabled_and_override_lists_replace(monkeypatch, guard):
    document = instance_document()
    document["disabled_pools"] = ["s1"]
    document["overrides"] = [{"pool": "p1", "policy": "protect", "until": "2026-12-01", "source": "test"}]
    install_baseline(monkeypatch, document)
    write_json(pool_config.pool_override_path(), {
        "disabled_pools": ["s2"],
        "overrides": [{"pool": "p2", "policy": "protect", "until": "2026-12-01", "source": "test"}],
    })
    config = pool_config.load_pool_config(model_selection_guard=guard)
    assert config.disabled_pools == ("s2",)
    assert tuple(item.pool for item in config.overrides) == ("p2",)


def test_provenance_and_parsing_share_one_byte_snapshot(monkeypatch, guard):
    baseline = install_baseline(monkeypatch)
    original = baseline.read_bytes()
    replacement = instance_document()
    replacement["work_kinds"][3]["models"].reverse()
    read_bytes = Path.read_bytes
    reads = []

    def replace_after_read(path):
        data = read_bytes(path)
        if path == baseline:
            reads.append(path)
            if len(reads) == 1:
                baseline.write_text(json.dumps(replacement), encoding="utf-8")
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    config = pool_config.load_pool_config(None, model_selection_guard=guard)
    assert reads == [baseline]
    assert config.read_sources[1].sha256 == hashlib.sha256(original).hexdigest()
    assert pool_config.resolve_eligible_models(config, "docs") == tuple(instance_document()["work_kinds"][3]["models"])


def test_absent_present_and_suppressed_provenance(tmp_path, guard):
    complete = write_json(tmp_path / "complete.json", instance_document())
    absent = pool_config.overrides.toolkit_override_path("pool-defaults.json")
    config = pool_config.load_pool_config(complete, model_selection_guard=guard)
    assert config.read_sources[1] == pool_config.ReadSource("baseline", absent, None)
    absent.parent.mkdir(parents=True)
    absent.write_bytes(b"{}")
    config = pool_config.load_pool_config(complete, model_selection_guard=guard)
    assert config.read_sources[1] == pool_config.ReadSource("baseline", absent, hashlib.sha256(b"{}").hexdigest())
    config = pool_config.load_pool_config(None, defaults_path=complete, model_selection_guard=guard)
    assert config.read_sources[1] == pool_config.ReadSource("baseline", None, None)
    assert config.read_sources[2] == pool_config.ReadSource("overlay", None, None)
    assert validate(instance_document()).read_sources == ()


@pytest.mark.parametrize("layer", ["baseline", "overlay"])
@pytest.mark.parametrize("contents", [{}, {"version": 1}], ids=["empty", "version-only"])
def test_present_unchanged_layer_has_provenance(tmp_path, guard, layer, contents):
    selected = pool_config.overrides.toolkit_override_path("pool-defaults.json") if layer == "baseline" else pool_config.pool_override_path()
    selected.parent.mkdir(parents=True)
    write_json(selected, contents)
    complete = write_json(tmp_path / "complete.json", instance_document())
    config = pool_config.load_pool_config(complete, model_selection_guard=guard) if layer == "baseline" else pool_config.load_pool_config(defaults_path=complete, model_selection_guard=guard)
    source = config.read_sources[1 if layer == "baseline" else 2]
    assert source.path == selected
    assert source.sha256 == hashlib.sha256(selected.read_bytes()).hexdigest()


@pytest.mark.parametrize("mode", ["empty-load", "placed-load", "direct"])
@pytest.mark.parametrize("unknown", [False, True], ids=["known-keys", "unknown-key"])
def test_final_empty_order(tmp_path, guard, mode, unknown):
    document = neutral_document()
    if unknown:
        document["unknown"] = True
    if mode == "direct":
        call = lambda: validate(document)
    elif mode == "placed-load":
        baseline = pool_config.overrides.toolkit_override_path("pool-defaults.json")
        baseline.parent.mkdir(parents=True)
        write_json(baseline, {"disabled_pools": ["x"]})
        write_json(pool_config.pool_override_path(), {"disabled_pools": [], **({"unknown": True} if unknown else {})})
        call = lambda: pool_config.load_pool_config(model_selection_guard=guard)
    else:
        path = write_json(tmp_path / "neutral.json", document)
        call = lambda: pool_config.load_pool_config(None, defaults_path=path)
    with pytest.raises(PoolConfigError) as raised:
        call()
    if unknown:
        assert "unknown field" in str(raised.value)
    else:
        assert type(raised.value) is PoolConfigError
        assert raised.value.args == (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)


@pytest.mark.parametrize("boundary", ["load", "direct"])
@pytest.mark.parametrize("fault,diagnostic", [
    ("version", "version 2"), ("pools-null", "pools must be a JSON array"),
    ("models-null", "models must be a JSON array"), ("both-null", "pools must be a JSON array"),
    ("disabled", "disabled_pools[0] names the undeclared pool"),
    ("override", "overrides[0].pool names the undeclared pool"),
])
def test_structure_and_references_precede_empty(tmp_path, guard, boundary, fault, diagnostic):
    document = neutral_document()
    if fault == "version":
        document["version"] = 2
    elif fault in ("pools-null", "models-null"):
        document[fault.split("-")[0]] = None
    elif fault == "both-null":
        document.update(pools=None, models=None)
    elif fault == "disabled":
        document["disabled_pools"] = ["x"]
    else:
        document["overrides"] = [{"pool": "x", "policy": "protect", "until": "2026-12-01", "source": "test"}]
    with pytest.raises(PoolConfigError) as raised:
        if boundary == "load":
            fixture = write_json(tmp_path / "neutral.json", document)
            pool_config.load_pool_config(None, defaults_path=fixture, model_selection_guard=guard)
        else:
            validate(document)
    assert diagnostic in str(raised.value)
    assert raised.value.args != (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)


@pytest.mark.parametrize("candidate", [" OLD-FORGE ", " Old-Forge/Anvil "])
def test_retired_candidate_normalization(candidate):
    document = base_document()
    document["models"][0]["id"] = candidate
    with pytest.raises(PoolConfigError, match="pool_config_retired_pool"):
        validate(document)


@pytest.mark.parametrize("candidate", ["prefix-old-forge", "old-forge-suffix", "restricted::tool.1"])
def test_live_lookalikes_are_not_retired(candidate):
    document = base_document()
    document["models"].append({"id": candidate, "pool": "big-a"})
    assert candidate in validate(document).models_by_id


def test_layer_retirement_cannot_be_laundered(monkeypatch, guard):
    document = instance_document()
    document["models"][0]["pool"] = "old-forge"
    install_baseline(monkeypatch, document)
    write_json(pool_config.pool_override_path(), {"models": [instance_document()["models"][0]]})
    with pytest.raises(PoolConfigError, match="pool_config_retired_pool") as raised:
        pool_config.load_pool_config(model_selection_guard=guard)
    assert "baseline: models[0].pool" in str(raised.value)


@pytest.mark.parametrize("boundary", ["policy", "direct"])
@pytest.mark.parametrize("pattern", ["OLD-FORGE", "old?forge", "old[forge", "old]forge", "old\\forge", "old forge", "old\u0001forge", "oldéforge"],
    ids=["uppercase", "question", "open-bracket", "close-bracket", "backslash", "space", "control", "non-ascii"])
def test_pattern_language_at_each_boundary(tmp_path, boundary, pattern):
    if boundary == "direct":
        call = lambda: pool_config.validate_document(instance_document(), retired_pool_patterns=(pattern,))
    else:
        policy = {"version": 1, "rules": [{"kind": "retired", "patterns": [pattern], "refusal": "pool_config_retired_pool"}]}
        script = tmp_path / "pattern.sh"
        import shlex
        script.write_text("model_retired_pool_policy() { printf '%s\\n' " + shlex.quote(json.dumps(policy)) + "; }\n", encoding="utf-8")
        call = lambda: pool_config.read_retired_pool_policy(script)
    with pytest.raises(PoolConfigError, match="normalized lowercase" if pattern == "OLD-FORGE" else "unsupported characters"):
        call()


@pytest.mark.parametrize("pattern,candidate", [("old-forge/*", "old-forge/nested/tool"), ("old-forge", "old-forge"), ("old-(forge)", "old-(forge)"), ("old-{forge}", "old-{forge}")])
def test_literal_and_star_patterns(pattern, candidate):
    document = base_document()
    document["models"][0]["id"] = candidate
    with pytest.raises(PoolConfigError, match="pool_config_retired_pool"):
        pool_config.validate_document(document, retired_pool_patterns=(pattern,))
    document = base_document()
    document["models"].append({"id": "old-forge", "pool": "big-a"})
    assert pool_config.validate_document(document, retired_pool_patterns=("old-(forge)", "old-{forge}")).models_by_id["old-forge"].pool == "big-a"


def test_three_layer_overlay_order_and_append(monkeypatch, guard):
    install_baseline(monkeypatch)
    write_json(pool_config.pool_override_path(), pool_config.read_document(FIXTURES / "override.json"))
    accepted = pool_config.load_pool_config(model_selection_guard=guard)
    assert [pool.id for pool in accepted.pools] == ["p1", "p2", "s1", "s2", "local"]
    assert pool_config.resolve_eligible_models(accepted, "docs") == ("glass::prism.2", "forge::anvil.8")
    assert pool_config.resolve_eligible_models(accepted, "triage") == ("local::tool.1", "forge::anvil.8")


@pytest.mark.parametrize("unknown", [False, True], ids=["empty", "unknown"])
def test_overwritten_placements_read_policy_once(guard, unknown):
    baseline = pool_config.overrides.toolkit_override_path("pool-defaults.json")
    baseline.parent.mkdir(parents=True)
    write_json(baseline, {"disabled_pools": ["x"]})
    write_json(pool_config.pool_override_path(), {"disabled_pools": [], **({"unknown": True} if unknown else {})})
    log = guard.with_suffix(".calls")
    import shlex
    text = guard.read_text(encoding="utf-8")
    guard.write_text(text.replace("model_retired_pool_policy() {", "model_retired_pool_policy() { echo policy >> " + shlex.quote(str(log)) + ";"), encoding="utf-8")
    with pytest.raises(PoolConfigError) as raised:
        pool_config.load_pool_config(model_selection_guard=guard)
    assert log.read_text(encoding="utf-8").splitlines() == ["policy"]
    if unknown:
        assert "unknown field" in str(raised.value)
    else:
        assert raised.value.args == (pool_config.POOL_CONFIG_UNCONFIGURED_MESSAGE,)


@pytest.mark.parametrize("boundary", ["direct", "load"])
def test_retirement_precedes_unknown_at_both_boundaries(tmp_path, guard, boundary):
    document = instance_document()
    document.update(disabled_pools=["old-forge"], unknown=True)
    with pytest.raises(PoolConfigError, match="pool_config_retired_pool"):
        if boundary == "direct":
            validate(document)
        else:
            fixture = write_json(tmp_path / "retired.json", document)
            pool_config.load_pool_config(None, defaults_path=fixture, model_selection_guard=guard)


@pytest.mark.parametrize("retired_layer", ["seed", "baseline", "overlay"])
@pytest.mark.parametrize("label_layer", ["seed", "baseline", "overlay"])
def test_retirement_precedes_bad_label_across_selected_layers(
    tmp_path, monkeypatch, guard, retired_layer, label_layer
):
    layers = {name: instance_document() for name in ("seed", "baseline", "overlay")}
    layers[retired_layer]["pools"][0]["id"] = "old-forge"
    layers[label_layer]["pools"][0]["label"] = 42
    seed = write_json(tmp_path / "seed.json", layers["seed"])
    monkeypatch.setattr(pool_config, "SHIPPED_DEFAULTS_PATH", seed)
    install_baseline(monkeypatch, layers["baseline"])
    overlay = write_json(tmp_path / "overlay.json", layers["overlay"])
    message = assert_named_error(
        lambda: pool_config.load_pool_config(overlay, model_selection_guard=guard),
        names="pool_config_retired_pool",
        condition="retirement must precede bad labels in every selected layer",
    )
    assert f"{retired_layer}: pools[0].id" in message


@pytest.mark.parametrize("number", ["NaN", "Infinity", "1e999"])
def test_literal_reader_rejects_nonfinite_json(tmp_path, number):
    path = tmp_path / "nonfinite.json"
    path.write_text('{"version":1,"note":' + number + '}', encoding="utf-8")
    with pytest.raises(PoolConfigError, match="not valid JSON"):
        pool_config.read_document(path)


@pytest.mark.parametrize("patterns,diagnostic", [
    (None, "nonempty tuple"), ([], "nonempty tuple"), ((), "nonempty tuple"),
    (("",), "nonempty string"), ((None,), "nonempty string"),
    (("old-forge", "old-forge"), "distinct"),
], ids=["none", "list", "empty", "empty-string", "non-string", "duplicate"])
def test_direct_patterns_require_explicit_valid_tuple(patterns, diagnostic):
    with pytest.raises(PoolConfigError, match=diagnostic):
        pool_config.validate_document(instance_document(), retired_pool_patterns=patterns)
