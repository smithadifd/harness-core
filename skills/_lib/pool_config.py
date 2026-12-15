#!/usr/bin/env python3
"""Explicit instance pool inventory and deterministic work-kind eligibility.

The packaged seed contains only version-one work-kind names. At call time the
loader reads the seed, an optional instance baseline, and an optional sparse
overlay. Entries replace whole by id in stable order; only pool billing is
inherited from the preceding effective layer. Malformed present data refuses.

Configured inventory requires a caller-supplied guard exporting retired policy.
Direct validation takes explicit trusted patterns and never invokes a process.
Family identity and non-Claude selector syntax belong to that same guard, not
to serving-route names. Unknown family never establishes independence.

Every enabled work kind retains a primary lane and at most one secondary pool.
Resolution reads no clock, meter or network. Guard calls are explicit, bounded
subprocesses; no inventory, guard, policy or engine is inferred.
"""

from __future__ import annotations

import argparse
from datetime import date
import importlib.util
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from fnmatch import fnmatchcase
from types import MappingProxyType
from typing import Any, Dict, List, Mapping, Optional, Tuple, Union

SHIPPED_DEFAULTS_PATH = Path(__file__).resolve().parent / "pool-defaults.json"
_DISCOVER_OVERRIDE = object()
_DISCOVER_DEFAULTS = object()
_GUARD_TIMEOUT_SECONDS = 10.0

_overrides_spec = importlib.util.spec_from_file_location(
    "pool_config_overrides", Path(__file__).with_name("overrides.py")
)
if _overrides_spec is None or _overrides_spec.loader is None:
    raise RuntimeError("cannot load overrides reader")
overrides = importlib.util.module_from_spec(_overrides_spec)
_overrides_spec.loader.exec_module(overrides)
SUPPORTED_VERSION = 1

PRIMARY = "primary"
SECONDARY = "secondary"
POOL_TIERS = (PRIMARY, SECONDARY)

QUOTA = "quota"
API = "api"
BILLINGS = (QUOTA, API)
# The policy an `api` pool reports: it has no quota to pace, spend or protect.
API_POLICY = "none"

ENTRY_SECTIONS = ("pools", "models", "work_kinds")
TOP_LEVEL_KEYS = ("version", "note", "pools", "models", "work_kinds", "disabled_pools", "overrides")
POOL_KEYS = (
    "id", "tier", "billing", "windows", "protected_headroom_percent", "policy",
    "ceiling", "note", "label",
)
QUOTA_ONLY_POOL_KEYS = ("windows", "policy", "protected_headroom_percent")
POLICIES = ("spend-down", "pace", "protect")
DEFAULT_POLICIES = {PRIMARY: "pace", SECONDARY: "spend-down"}
OVERRIDE_KEYS = ("pool", "policy", "until", "source")
MODEL_KEYS = ("id", "pool", "price", "note")
PRICE_KEYS = ("usd_per_mtok", "as_of")
# The largest integer a float holds exactly; a price or ceiling given as a
# bigger int is refused rather than rounded.
_MAX_EXACT_PRICE_INT = 2**53
WORK_KIND_KEYS = ("id", "models", "note")

_PREFIX = "pool config: "

# The stable refusal token for a document that names a retired pool.
RETIRED_POOL_REFUSAL = "pool_config_retired_pool"
POOL_CONFIG_UNCONFIGURED = "pool_config_unconfigured"
POOL_CONFIG_UNCONFIGURED_MESSAGE = "pool config: pool_config_unconfigured: no inventory is configured"


class PoolConfigError(ValueError):
    """Raised for every invalid or missing field. The message always names the
    field that failed. Never raised for a condition that could be resolved by
    picking a pool — this module refuses instead of choosing."""


class ModelSelectionGuardUnsetError(PoolConfigError):
    """The caller did not supply the model-selection script path."""


class WorkKindUndeclaredError(PoolConfigError):
    """Raised by `resolve_eligible_models` when the work kind is not declared.
    A subclass, so every `except PoolConfigError` still catches it; a caller
    that must tell an undeclared work kind from a broken configuration keys
    off this type, never off the message text."""


@dataclass(frozen=True)
class Pool:
    id: str
    tier: str
    windows: Tuple[str, ...]
    protected_headroom_percent: Optional[int] = None
    note: Optional[str] = None
    policy: str = "pace"
    billing: str = QUOTA
    ceiling: Optional[float] = None
    label: Optional[str] = None

    @property
    def is_api(self) -> bool:
        return self.billing == API

    @property
    def is_primary(self) -> bool:
        return self.tier == PRIMARY


@dataclass(frozen=True)
class Price:
    """A dated price: blended USD per million tokens, read on `as_of`."""

    usd_per_mtok: float
    as_of: date


@dataclass(frozen=True)
class Model:
    id: str
    pool: str
    note: Optional[str] = None
    price: Optional[Price] = None


@dataclass(frozen=True)
class WorkKind:
    id: str
    models: Tuple[str, ...]
    note: Optional[str] = None


@dataclass(frozen=True)
class PolicyOverride:
    pool: str
    policy: str
    until: date
    source: str


@dataclass(frozen=True)
class EffectivePolicy:
    policy: str
    expired_overrides: Tuple[PolicyOverride, ...]


@dataclass(frozen=True)
class ReadSource:
    layer: str
    path: Optional[Path]
    sha256: Optional[str]


@dataclass(frozen=True)
class PoolConfig:
    """A validated configuration. Every invariant this module enforces already
    held when this object was constructed."""

    version: int
    pools: Tuple[Pool, ...]
    models: Tuple[Model, ...]
    work_kinds: Tuple[WorkKind, ...]
    disabled_pools: Tuple[str, ...] = ()
    note: Optional[str] = None
    overrides: Tuple[PolicyOverride, ...] = ()
    read_sources: Tuple[ReadSource, ...] = ()

    @property
    def pools_by_id(self) -> Mapping[str, Pool]:
        return MappingProxyType({pool.id: pool for pool in self.pools})

    @property
    def models_by_id(self) -> Mapping[str, Model]:
        return MappingProxyType({model.id: model for model in self.models})

    @property
    def work_kinds_by_id(self) -> Mapping[str, WorkKind]:
        return MappingProxyType({kind.id: kind for kind in self.work_kinds})

    def pool_of(self, model_id: str) -> Pool:
        """The pool a declared model belongs to. Both lookups are total on a
        validated configuration."""
        return self.pools_by_id[self.models_by_id[model_id].pool]

    def is_enabled(self, model_id: str) -> bool:
        return self.models_by_id[model_id].pool not in self.disabled_pools


# --------------------------------------------------------------------------
# reading and merging
# --------------------------------------------------------------------------


def _json_object(text: str, where: str) -> Dict[str, Any]:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"duplicate JSON key {key!r}")
            result[key] = value
        return result

    def nonfinite(value):
        raise ValueError(f"nonfinite JSON number {value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("nonfinite JSON number")
        return number

    try:
        document = json.loads(text, object_pairs_hook=pairs, parse_constant=nonfinite, parse_float=finite_float)
    except ValueError as exc:
        raise PoolConfigError(f"{where} is not valid JSON ({exc})") from exc
    if not isinstance(document, dict):
        raise PoolConfigError(f"{where} did not parse to a JSON object (got {type(document).__name__})")
    return document


def _read_snapshot(path: Path, *, missing_ok: bool = False):
    try:
        data = path.read_bytes()
    except FileNotFoundError as exc:
        if missing_ok and not path.is_symlink():
            return None, None
        raise PoolConfigError(f"{_PREFIX}could not read the configuration file {path} ({exc})") from exc
    except OSError as exc:
        raise PoolConfigError(f"{_PREFIX}could not read the configuration file {path} ({exc})") from exc
    try:
        text = data.decode("utf-8")
    except UnicodeError as exc:
        raise PoolConfigError(f"{_PREFIX}{path} is not valid UTF-8 ({exc})") from exc
    return _json_object(text, f"{_PREFIX}{path}"), hashlib.sha256(data).hexdigest()


def read_document(path: Union[str, Path]) -> Dict[str, Any]:
    """Read a literal required object and strictly parse its one byte snapshot."""
    document, _digest = _read_snapshot(Path(path))
    return document


def merge_documents(
    base: Mapping[str, Any], override: Mapping[str, Any]
) -> Dict[str, Any]:
    """Merge a user document over the shipped defaults. Entry sections merge
    by `id` (whole-entry replacement in place, new ids appended); every other
    top-level key is replaced outright."""
    merged: Dict[str, Any] = dict(base)
    for key, value in override.items():
        if key in ENTRY_SECTIONS and isinstance(merged.get(key), list) and isinstance(value, list):
            merged[key] = _merge_entries(merged[key], value)
        else:
            merged[key] = value
    return merged


def _merge_entries(base_entries: List[Any], override_entries: List[Any]) -> List[Any]:
    merged = list(base_entries)
    positions: Dict[str, int] = {}
    for position, entry in enumerate(merged):
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            positions.setdefault(entry["id"], position)
    for entry in override_entries:
        entry_id = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(entry_id, str) and entry_id in positions:
            merged[positions[entry_id]] = entry
            del positions[entry_id]
        else:
            merged.append(entry)
    return merged


# --------------------------------------------------------------------------
# field-level helpers — every one of them names the field it rejects
# --------------------------------------------------------------------------


def _require_mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise PoolConfigError(
            f"{_PREFIX}{where} must be a JSON object, got {type(value).__name__}"
        )
    return value


def _require_non_empty_list(value: Any, where: str) -> List[Any]:
    if not isinstance(value, list):
        raise PoolConfigError(
            f"{_PREFIX}{where} must be a JSON array, got {type(value).__name__}"
        )
    if not value:
        raise PoolConfigError(f"{_PREFIX}{where} must declare at least one entry")
    return value


def _require_string(mapping: Mapping[str, Any], key: str, where: str) -> str:
    if key not in mapping:
        raise PoolConfigError(f"{_PREFIX}{where} is missing required field '{key}'")
    value = mapping[key]
    if not isinstance(value, str) or not value.strip():
        raise PoolConfigError(
            f"{_PREFIX}{where}.{key} must be a non-empty string, got {value!r}"
        )
    return value


def _reject_unknown_keys(mapping: Mapping[str, Any], allowed: Tuple[str, ...], where: str) -> None:
    unknown = sorted(key for key in mapping if key not in allowed)
    if unknown:
        raise PoolConfigError(
            f"{_PREFIX}{where} has unknown field(s) {unknown} — allowed fields "
            f"are {sorted(allowed)}"
        )


def _optional_note(mapping: Mapping[str, Any], where: str) -> Optional[str]:
    if "note" not in mapping:
        return None
    note = mapping["note"]
    if not isinstance(note, str):
        raise PoolConfigError(
            f"{_PREFIX}{where}.note must be a string, got {type(note).__name__}"
        )
    return note


def _optional_label(mapping: Mapping[str, Any], where: str) -> Optional[str]:
    if "label" not in mapping:
        return None
    label = mapping["label"]
    if (
        not isinstance(label, str)
        or not 1 <= len(label) <= 80
        or label != label.strip()
        or any(unicodedata.category(char) in ("Cc", "Cf", "Cs", "Zl", "Zp") for char in label)
    ):
        raise PoolConfigError(
            f"{_PREFIX}{where}.label must be a non-empty single-line string of at most "
            "80 characters, with no surrounding whitespace or control/format characters"
        )
    return label


def _reject_duplicate(seen: Dict[str, int], value: str, where: str, what: str) -> None:
    if value in seen:
        raise PoolConfigError(
            f"{_PREFIX}{where} declares {what} {value!r} a second time — it is "
            f"already declared at index {seen[value]}"
        )


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------


def _validate_structure(document: Mapping[str, Any], *, complete: bool) -> None:
    _require_mapping(document, "the configuration document")
    _optional_note(document, "the configuration document")
    if complete and "version" not in document:
        raise PoolConfigError(f"{_PREFIX}the configuration document is missing required field 'version'")
    if "version" in document:
        version = document["version"]
        if isinstance(version, bool) or not isinstance(version, int):
            raise PoolConfigError(f"{_PREFIX}version must be an integer, got {version!r}")
        if version != SUPPORTED_VERSION:
            raise PoolConfigError(f"{_PREFIX}version {version} is not supported — this reader understands version {SUPPORTED_VERSION}")
    for section in ENTRY_SECTIONS:
        if section not in document:
            if complete:
                raise PoolConfigError(f"{_PREFIX}the configuration document is missing required field '{section}'")
            continue
        entries = document[section]
        if not isinstance(entries, list):
            raise PoolConfigError(f"{_PREFIX}{section} must be a JSON array, got {type(entries).__name__}")
        for index, entry in enumerate(entries):
            where = f"{section}[{index}]"
            _require_mapping(entry, where)
            _require_string(entry, "id", where)
            if section == "work_kinds":
                if "models" not in entry:
                    raise PoolConfigError(f"{_PREFIX}{where} is missing required field 'models'")
                if not isinstance(entry["models"], list):
                    raise PoolConfigError(f"{_PREFIX}{where}.models must be a JSON array")
                for position, model_id in enumerate(entry["models"]):
                    if not isinstance(model_id, str) or not model_id.strip():
                        raise PoolConfigError(f"{_PREFIX}{where}.models[{position}] must be a non-empty string, got {model_id!r}")
    for section in ("disabled_pools", "overrides"):
        if section in document and not isinstance(document[section], list):
            raise PoolConfigError(f"{_PREFIX}{section} must be a JSON array")


def _validate_layer(document: Mapping[str, Any], layer: str) -> None:
    try:
        _validate_structure(document, complete=False)
        for section, what in zip(ENTRY_SECTIONS, ("pool id", "model id", "work kind")):
            seen: Dict[str, int] = {}
            for index, entry in enumerate(document.get(section, ())):
                _reject_duplicate(seen, entry["id"], f"{section}[{index}]", what)
                seen[entry["id"]] = index
    except PoolConfigError as exc:
        raise PoolConfigError(f"{_PREFIX}{layer} layer: {exc}") from exc


def _validate_layer_labels(document: Mapping[str, Any], layer: str) -> None:
    try:
        for index, entry in enumerate(document.get("pools", ())):
            _optional_label(entry, f"pools[{index}] ({entry['id']!r})")
    except PoolConfigError as exc:
        raise PoolConfigError(f"{_PREFIX}{layer} layer: {exc}") from exc


def _reject_empty_inventory(document: Mapping[str, Any]) -> None:
    _validate_structure(document, complete=True)
    if document["pools"] == []:
        _validate_disabled_pools(document, ())
        _validate_overrides(document, ())
    if (document["pools"] == [] and document["models"] == []
            and all(kind["models"] == [] for kind in document["work_kinds"])):
        raise PoolConfigError(POOL_CONFIG_UNCONFIGURED_MESSAGE)


def validate_document(
    document: Mapping[str, Any], *, retired_pool_patterns: Tuple[str, ...]
) -> PoolConfig:
    """Validate literal data using explicit trusted retired-policy patterns."""
    _validate_patterns(retired_pool_patterns, f"{_PREFIX}retired_pool_patterns")
    _require_mapping(document, "the configuration document")
    _reject_retired_pools(document, retired_pool_patterns)
    _reject_unknown_keys(document, TOP_LEVEL_KEYS, "the configuration document")
    _reject_empty_inventory(document)
    version = document["version"]
    note = _optional_note(document, "the configuration document")
    pools = _validate_pools(document)
    models = _validate_models(document, pools)
    work_kinds = _validate_work_kinds(document, models)
    disabled = _validate_disabled_pools(document, pools)
    overrides = _validate_overrides(document, pools)

    config = PoolConfig(
        version=version,
        pools=pools,
        models=models,
        work_kinds=work_kinds,
        disabled_pools=disabled,
        note=note,
        overrides=overrides,
    )
    _validate_fallback_direction(config)
    return config


def _validate_patterns(patterns: Tuple[str, ...], where: str) -> None:
    if not isinstance(patterns, tuple) or not patterns:
        raise PoolConfigError(f"{where}: patterns must be a nonempty tuple")
    seen = set()
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern:
            raise PoolConfigError(f"{where}: pattern must be a nonempty string")
        if pattern != pattern.strip().lower():
            raise PoolConfigError(f"{where}: pattern must be normalized lowercase")
        if any(not 0x21 <= ord(char) <= 0x7e or char in "?[]\\" for char in pattern):
            raise PoolConfigError(f"{where}: pattern uses unsupported characters")
        if pattern in seen:
            raise PoolConfigError(f"{where}: patterns must be distinct")
        seen.add(pattern)


def _retirement_placements(document: Mapping[str, Any]):
    for section, field in (
        ("pools", "id"), ("models", "id"), ("models", "pool"), ("overrides", "pool"),
    ):
        entries = document.get(section)
        for index, entry in enumerate(entries if isinstance(entries, list) else ()):
            if isinstance(entry, dict) and isinstance(entry.get(field), str):
                yield f"{section}[{index}].{field}", entry[field]
    kinds = document.get("work_kinds")
    for index, entry in enumerate(kinds if isinstance(kinds, list) else ()):
        listed = entry.get("models") if isinstance(entry, dict) else None
        for position, model_id in enumerate(listed if isinstance(listed, list) else ()):
            if isinstance(model_id, str):
                yield f"work_kinds[{index}].models[{position}]", model_id
    disabled = document.get("disabled_pools")
    for index, pool_id in enumerate(disabled if isinstance(disabled, list) else ()):
        if isinstance(pool_id, str):
            yield f"disabled_pools[{index}]", pool_id


def _reject_retired_pools(
    document: Mapping[str, Any], patterns: Tuple[str, ...], layer: str = ""
) -> None:
    for where, value in _retirement_placements(document):
        if any(fnmatchcase(value.strip().lower(), pattern) for pattern in patterns):
            raise PoolConfigError(
                f"{_PREFIX}{RETIRED_POOL_REFUSAL}: {layer + ': ' if layer else ''}{where} "
                f"names {value!r}, which is a retired pool — remove it"
            )


def _validate_pools(document: Mapping[str, Any]) -> Tuple[Pool, ...]:
    if "pools" not in document:
        raise PoolConfigError(
            f"{_PREFIX}the configuration document is missing required field 'pools'"
        )
    entries = _require_non_empty_list(document["pools"], "pools")
    pools: List[Pool] = []
    seen: Dict[str, int] = {}
    for index, raw in enumerate(entries):
        where = f"pools[{index}]"
        entry = _require_mapping(raw, where)
        _reject_unknown_keys(entry, POOL_KEYS, where)
        pool_id = _require_string(entry, "id", where)
        where = f"pools[{index}] ({pool_id!r})"
        _reject_duplicate(seen, pool_id, where, "pool id")
        seen[pool_id] = index
        label = _optional_label(entry, where)

        tier = _require_string(entry, "tier", where)
        if tier not in POOL_TIERS:
            raise PoolConfigError(
                f"{_PREFIX}{where}.tier must be one of {list(POOL_TIERS)}, got {tier!r}"
            )

        billing = _validate_billing(entry, where)
        if billing == API:
            ceiling = _validate_api_pool(entry, where)
            pools.append(
                Pool(
                    id=pool_id,
                    tier=tier,
                    windows=(),
                    note=_optional_note(entry, where),
                    policy=API_POLICY,
                    billing=API,
                    ceiling=ceiling,
                    label=label,
                )
            )
            continue
        if "ceiling" in entry:
            raise PoolConfigError(
                f"{_PREFIX}{where}.ceiling is an api-pool field but billing is "
                f"{QUOTA!r} — a quota pool is limited by its windows, not a price"
            )

        windows = _validate_windows(entry, where)
        policy = entry.get("policy", DEFAULT_POLICIES[tier])
        if not isinstance(policy, str) or policy not in POLICIES:
            raise PoolConfigError(
                f"{_PREFIX}{where}.policy must be one of {list(POLICIES)}, got {policy!r}"
            )
        protected = _validate_protected_headroom(entry, where, tier, pool_id, policy)
        pools.append(
            Pool(
                id=pool_id,
                tier=tier,
                windows=windows,
                protected_headroom_percent=protected,
                note=_optional_note(entry, where),
                policy=policy,
                label=label,
            )
        )

    if not any(pool.is_primary for pool in pools):
        raise PoolConfigError(
            f"{_PREFIX}pools declares no primary pool — a secondary pool has "
            "nothing to fall back to"
        )
    return tuple(pools)


def _validate_billing(entry: Mapping[str, Any], where: str) -> str:
    billing = _require_string(entry, "billing", where)
    if billing not in BILLINGS:
        raise PoolConfigError(
            f"{_PREFIX}{where}.billing must be one of {list(BILLINGS)}, got {billing!r}"
        )
    return billing


def _validate_api_pool(entry: Mapping[str, Any], where: str) -> Optional[float]:
    """An `api` pool has no quota: refuse every quota-only field by name, and
    read the optional ceiling."""
    for key in QUOTA_ONLY_POOL_KEYS:
        if key in entry:
            raise PoolConfigError(
                f"{_PREFIX}{where}.{key} is a quota-pool field but billing is "
                f"{API!r} — an api pool carries no windows, policy or protected "
                "headroom"
            )
    if "ceiling" not in entry:
        return None
    return _require_price_number(entry["ceiling"], f"{where}.ceiling")


def _require_price_number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PoolConfigError(
            f"{_PREFIX}{where} must be a non-negative number, got {value!r}"
        )
    # An int past 2**53 does not survive float(): neighbours collapse onto one
    # float (a price over the ceiling could tie it) and a huge one overflows.
    # Refuse it by name before converting. The message never stringifies the
    # value: str() of an int past the decimal-conversion limit raises ValueError.
    if isinstance(value, int) and abs(value) > _MAX_EXACT_PRICE_INT:
        raise PoolConfigError(
            f"{_PREFIX}{where} must be a non-negative number no larger than "
            f"{_MAX_EXACT_PRICE_INT} (2**53), got an integer of {value.bit_length()} bits"
        )
    if not math.isfinite(value) or value < 0:
        raise PoolConfigError(
            f"{_PREFIX}{where} must be a non-negative number, got {value!r}"
        )
    return float(value)


def _validate_price(entry: Mapping[str, Any], where: str, pool: Pool) -> Optional[Price]:
    if "price" not in entry:
        if pool.is_api:
            raise PoolConfigError(
                f"{_PREFIX}{where} is missing required field 'price' — a model "
                f"in the api pool {pool.id!r} needs a dated price"
            )
        return None
    if not pool.is_api:
        raise PoolConfigError(
            f"{_PREFIX}{where}.price is set on a model in the {QUOTA} pool "
            f"{pool.id!r} — only a model in an api pool carries a price"
        )
    raw = _require_mapping(entry["price"], f"{where}.price")
    _reject_unknown_keys(raw, PRICE_KEYS, f"{where}.price")
    for key in PRICE_KEYS:
        if key not in raw:
            raise PoolConfigError(
                f"{_PREFIX}{where}.price is missing required field '{key}' — a "
                "price is a number and the date it was read"
            )
    amount = _require_price_number(raw["usd_per_mtok"], f"{where}.price.usd_per_mtok")
    as_of = _parse_date(raw["as_of"], f"{where}.price.as_of")
    return Price(usd_per_mtok=amount, as_of=as_of)


def _validate_windows(entry: Mapping[str, Any], where: str) -> Tuple[str, ...]:
    if "windows" not in entry:
        raise PoolConfigError(f"{_PREFIX}{where} is missing required field 'windows'")
    raw_windows = _require_non_empty_list(entry["windows"], f"{where}.windows")
    windows: List[str] = []
    seen: Dict[str, int] = {}
    for index, window in enumerate(raw_windows):
        position = f"{where}.windows[{index}]"
        if not isinstance(window, str) or not window.strip():
            raise PoolConfigError(
                f"{_PREFIX}{position} must be a non-empty string, got {window!r}"
            )
        _reject_duplicate(seen, window, position, "window")
        seen[window] = index
        windows.append(window)
    return tuple(windows)


def _validate_protected_headroom(
    entry: Mapping[str, Any], where: str, tier: str, pool_id: str, policy: str
) -> Optional[int]:
    if "protected_headroom_percent" not in entry:
        return None
    value = entry["protected_headroom_percent"]
    if isinstance(value, bool) or not isinstance(value, int):
        raise PoolConfigError(
            f"{_PREFIX}{where}.protected_headroom_percent must be an integer "
            f"percentage, got {value!r}"
        )
    if not 0 <= value <= 100:
        raise PoolConfigError(
            f"{_PREFIX}{where}.protected_headroom_percent must be between 0 and "
            f"100, got {value}"
        )
    if policy == "spend-down":
        raise PoolConfigError(
            f"{_PREFIX}{where}.protected_headroom_percent requires policy "
            f"'pace' or 'protect', got {policy!r}"
        )
    if tier != PRIMARY:
        raise PoolConfigError(
            f"{_PREFIX}{where}.protected_headroom_percent is set on the "
            f"{tier} pool {pool_id!r} — a protected amount may only be "
            "declared on a primary pool"
        )
    return value


def _validate_models(
    document: Mapping[str, Any], pools: Tuple[Pool, ...]
) -> Tuple[Model, ...]:
    if "models" not in document:
        raise PoolConfigError(
            f"{_PREFIX}the configuration document is missing required field 'models'"
        )
    entries = _require_non_empty_list(document["models"], "models")
    pool_ids = [pool.id for pool in pools]
    pools_by_id = {pool.id: pool for pool in pools}
    models: List[Model] = []
    seen: Dict[str, int] = {}
    for index, raw in enumerate(entries):
        where = f"models[{index}]"
        entry = _require_mapping(raw, where)
        _reject_unknown_keys(entry, MODEL_KEYS, where)
        model_id = _require_string(entry, "id", where)
        where = f"models[{index}] ({model_id!r})"
        _reject_duplicate(seen, model_id, where, "model id")
        seen[model_id] = index

        pool_id = _require_string(entry, "pool", where)
        if pool_id not in pool_ids:
            raise PoolConfigError(
                f"{_PREFIX}{where}.pool names the undeclared pool {pool_id!r} — "
                f"declared pools are {pool_ids}"
            )
        price = _validate_price(entry, where, pools_by_id[pool_id])
        models.append(
            Model(id=model_id, pool=pool_id, note=_optional_note(entry, where), price=price)
        )
    return tuple(models)


def _validate_work_kinds(
    document: Mapping[str, Any], models: Tuple[Model, ...]
) -> Tuple[WorkKind, ...]:
    if "work_kinds" not in document:
        raise PoolConfigError(
            f"{_PREFIX}the configuration document is missing required field "
            "'work_kinds'"
        )
    entries = _require_non_empty_list(document["work_kinds"], "work_kinds")
    model_ids = [model.id for model in models]
    work_kinds: List[WorkKind] = []
    seen: Dict[str, int] = {}
    for index, raw in enumerate(entries):
        where = f"work_kinds[{index}]"
        entry = _require_mapping(raw, where)
        _reject_unknown_keys(entry, WORK_KIND_KEYS, where)
        kind_id = _require_string(entry, "id", where)
        where = f"work_kinds[{index}] ({kind_id!r})"
        _reject_duplicate(seen, kind_id, where, "work kind")
        seen[kind_id] = index

        if "models" not in entry:
            raise PoolConfigError(
                f"{_PREFIX}{where} is missing required field 'models'"
            )
        raw_models = _require_non_empty_list(entry["models"], f"{where}.models")
        preference: List[str] = []
        seen_models: Dict[str, int] = {}
        for position, model_id in enumerate(raw_models):
            at = f"{where}.models[{position}]"
            if not isinstance(model_id, str) or not model_id.strip():
                raise PoolConfigError(
                    f"{_PREFIX}{at} must be a non-empty string, got {model_id!r}"
                )
            if model_id not in model_ids:
                raise PoolConfigError(
                    f"{_PREFIX}{at} names the undeclared model {model_id!r} — "
                    f"declared models are {model_ids}"
                )
            _reject_duplicate(seen_models, model_id, at, "model")
            seen_models[model_id] = position
            preference.append(model_id)
        work_kinds.append(
            WorkKind(
                id=kind_id,
                models=tuple(preference),
                note=_optional_note(entry, where),
            )
        )
    return tuple(work_kinds)


def _validate_disabled_pools(
    document: Mapping[str, Any], pools: Tuple[Pool, ...]
) -> Tuple[str, ...]:
    if "disabled_pools" not in document:
        return ()
    raw = document["disabled_pools"]
    if not isinstance(raw, list):
        raise PoolConfigError(
            f"{_PREFIX}disabled_pools must be a JSON array, got {type(raw).__name__}"
        )
    pool_ids = [pool.id for pool in pools]
    disabled: List[str] = []
    seen: Dict[str, int] = {}
    for index, pool_id in enumerate(raw):
        where = f"disabled_pools[{index}]"
        if not isinstance(pool_id, str) or not pool_id.strip():
            raise PoolConfigError(
                f"{_PREFIX}{where} must be a non-empty string, got {pool_id!r}"
            )
        if pool_id not in pool_ids:
            raise PoolConfigError(
                f"{_PREFIX}{where} names the undeclared pool {pool_id!r} — "
                f"declared pools are {pool_ids}"
            )
        _reject_duplicate(seen, pool_id, where, "pool id")
        seen[pool_id] = index
        disabled.append(pool_id)
    return tuple(disabled)


def _parse_date(value: Any, where: str) -> date:
    if not isinstance(value, str):
        raise PoolConfigError(f"{_PREFIX}{where} must be an ISO date, got {value!r}")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise PoolConfigError(f"{_PREFIX}{where} must be an ISO date, got {value!r}") from exc
    if parsed.isoformat() != value:
        raise PoolConfigError(f"{_PREFIX}{where} must be an ISO date, got {value!r}")
    return parsed


def _validate_overrides(
    document: Mapping[str, Any], pools: Tuple[Pool, ...]
) -> Tuple[PolicyOverride, ...]:
    raw = document.get("overrides", [])
    if not isinstance(raw, list):
        raise PoolConfigError(f"{_PREFIX}overrides must be a JSON array")
    pool_ids = {pool.id for pool in pools}
    api_ids = {pool.id for pool in pools if pool.is_api}
    overrides = []
    for index, item in enumerate(raw):
        where = f"overrides[{index}]"
        entry = _require_mapping(item, where)
        _reject_unknown_keys(entry, OVERRIDE_KEYS, where)
        pool = _require_string(entry, "pool", where)
        if pool not in pool_ids:
            raise PoolConfigError(f"{_PREFIX}{where}.pool names the undeclared pool {pool!r}")
        if pool in api_ids:
            raise PoolConfigError(
                f"{_PREFIX}{where}.pool names the api pool {pool!r} — a dated "
                "policy override applies to a quota pool only"
            )
        policy = _require_string(entry, "policy", where)
        if policy not in POLICIES:
            raise PoolConfigError(f"{_PREFIX}{where}.policy must be one of {list(POLICIES)}, got {policy!r}")
        if "until" not in entry:
            raise PoolConfigError(f"{_PREFIX}{where} is missing required field 'until'")
        until = _parse_date(entry["until"], f"{where}.until")
        source = _require_string(entry, "source", where)
        overrides.append(PolicyOverride(pool, policy, until, source))
    return tuple(overrides)


def _validate_fallback_direction(config: PoolConfig) -> None:
    """Rules 3 and 4 of the ordering rules, checked against what actually
    resolves after the user's disabled pools are applied."""
    for index, kind in enumerate(config.work_kinds):
        where = f"work_kinds[{index}] ({kind.id!r})"
        enabled = [model_id for model_id in kind.models if config.is_enabled(model_id)]
        if not enabled:
            raise PoolConfigError(
                f"{_PREFIX}{where} has no model left once disabled_pools "
                f"{list(config.disabled_pools)} is applied — every model it names "
                "belongs to a disabled pool"
            )
        if not any(config.pool_of(model_id).is_primary for model_id in enabled):
            raise PoolConfigError(
                f"{_PREFIX}{where} resolves to {enabled} with no primary-pool "
                "model — a work kind must keep a primary-pool lane to fall back to"
            )
        secondaries: List[str] = []
        for model_id in enabled:
            pool = config.pool_of(model_id)
            if not pool.is_primary and pool.id not in secondaries:
                secondaries.append(pool.id)
        if len(secondaries) > 1:
            raise PoolConfigError(
                f"{_PREFIX}{where} draws on more than one secondary pool "
                f"({secondaries}) — a secondary pool never covers for another "
                "secondary pool"
            )


# --------------------------------------------------------------------------
# the public seam
# --------------------------------------------------------------------------


def pool_override_path() -> Path:
    """Return the optional per-user pool override path for the current process."""
    return overrides.pool_override_path()


def _inherit_pool_billing(
    defaults: Mapping[str, Any], document: Dict[str, Any]
) -> Dict[str, Any]:
    """A user's pool entry replaces the shipped entry whole, so one that names a
    shipped pool and omits `billing` would otherwise lose it. Copy `billing`
    from the shipped pool of the same id onto such an entry. Nothing else is
    inherited, and an entry with no shipped counterpart is left to the
    validator, which refuses it."""
    shipped = defaults.get("pools")
    merged = document.get("pools")
    if not isinstance(shipped, list) or not isinstance(merged, list):
        return document
    billing_by_id: Dict[str, Any] = {}
    for entry in shipped:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str) and "billing" in entry:
            billing_by_id.setdefault(entry["id"], entry["billing"])
    pools: List[Any] = []
    for entry in merged:
        if (
            isinstance(entry, dict)
            and "billing" not in entry
            and isinstance(entry.get("id"), str)
            and entry["id"] in billing_by_id
        ):
            entry = {**entry, "billing": billing_by_id[entry["id"]]}
        pools.append(entry)
    return {**document, "pools": pools}


def load_pool_config(
    override_path: Optional[Union[str, Path]] | object = _DISCOVER_OVERRIDE,
    *,
    defaults_path: Union[str, Path] | object = _DISCOVER_DEFAULTS,
    model_selection_guard: Union[str, Path, None] = None,
) -> PoolConfig:
    """Read seed, optional instance baseline, and optional overlay at call time.

    Explicit defaults suppress baseline discovery. Explicit override None
    suppresses only the overlay. Every selected file has exact-byte provenance.
    """
    if defaults_path is None:
        raise PoolConfigError(f"{_PREFIX}defaults_path must be a file path, not None")
    discover_defaults = defaults_path is _DISCOVER_DEFAULTS
    seed_path = SHIPPED_DEFAULTS_PATH if discover_defaults else Path(defaults_path)
    baseline_path = overrides.toolkit_override_path("pool-defaults.json") if discover_defaults else None
    overlay_path = pool_override_path() if override_path is _DISCOVER_OVERRIDE else (
        None if override_path is None else Path(override_path)
    )
    seed, seed_digest = _read_snapshot(seed_path)
    _validate_layer(seed, "seed")
    baseline, baseline_digest = (
        _read_snapshot(baseline_path, missing_ok=True) if baseline_path is not None else (None, None)
    )
    if baseline is not None:
        _validate_layer(baseline, "baseline")
    overlay, overlay_digest = (
        _read_snapshot(overlay_path, missing_ok=override_path is _DISCOVER_OVERRIDE)
        if overlay_path is not None else (None, None)
    )
    if overlay is not None:
        _validate_layer(overlay, "overlay")
    document = seed
    if baseline is not None:
        document = _inherit_pool_billing(document, merge_documents(document, baseline))
    if overlay is not None:
        document = _inherit_pool_billing(document, merge_documents(document, overlay))
    layers = (("seed", seed), ("baseline", baseline), ("overlay", overlay))
    if not any(next(_retirement_placements(layer), None) is not None
               for _name, layer in layers if layer is not None):
        for _name, layer in layers:
            if layer is not None:
                _reject_unknown_keys(layer, TOP_LEVEL_KEYS, "the configuration document")
        _reject_empty_inventory(document)
    patterns = read_retired_pool_policy(model_selection_guard)
    for name, layer in layers:
        if layer is not None:
            _reject_retired_pools(layer, patterns, name)
    for name, layer in layers:
        if layer is not None:
            _validate_layer_labels(layer, name)
    for _name, layer in layers:
        if layer is not None:
            _reject_unknown_keys(layer, TOP_LEVEL_KEYS, "the configuration document")
    config = validate_document(document, retired_pool_patterns=patterns)
    return replace(config, read_sources=(
        ReadSource("seed", seed_path, seed_digest),
        ReadSource("baseline", baseline_path, baseline_digest),
        ReadSource("overlay", overlay_path, overlay_digest),
    ))


def resolve_eligible_models(config: PoolConfig, work_kind: str) -> Tuple[str, ...]:
    """The observable: one deterministic eligible-model order for one work
    kind. Pure — the configuration and the work kind are the only inputs, so
    the same pair gives the same tuple on any machine, at any time."""
    kind = config.work_kinds_by_id.get(work_kind)
    if kind is None:
        declared = [entry.id for entry in config.work_kinds]
        raise WorkKindUndeclaredError(
            f"{_PREFIX}work kind {work_kind!r} is not declared in work_kinds — "
            f"declared work kinds are {declared}; no pool is chosen for an "
            "undeclared work kind"
        )
    return tuple(model_id for model_id in kind.models if config.is_enabled(model_id))


def cheapest_within_ceiling(
    config: PoolConfig, pool_id: str, model_ids: Tuple[str, ...]
) -> Tuple[str, ...]:
    """The pick on an `api` pool: of ``model_ids`` (the models a work kind lists
    in that pool, in declared order), those priced at or under the pool's
    ceiling (all of them when it sets none), cheapest first. A tie keeps the
    order given. Pure: no clock, no network. An empty tuple means nothing in
    this pool qualifies, and the caller refuses by name rather than choosing
    something over the ceiling."""
    pool = config.pools_by_id.get(pool_id)
    if pool is None:
        raise PoolConfigError(f"{_PREFIX}unknown pool {pool_id!r}")
    if not pool.is_api:
        raise PoolConfigError(
            f"{_PREFIX}pool {pool_id!r} is a {pool.billing} pool — only an api "
            "pool is picked by price"
        )
    priced: List[Tuple[float, int, str]] = []
    for position, model_id in enumerate(model_ids):
        model = config.models_by_id.get(model_id)
        if model is None or model.pool != pool_id:
            raise PoolConfigError(
                f"{_PREFIX}model {model_id!r} is not declared in pool {pool_id!r}"
            )
        assert model.price is not None  # validated: every api-pool model is priced
        if pool.ceiling is not None and model.price.usd_per_mtok > pool.ceiling:
            continue
        priced.append((model.price.usd_per_mtok, position, model_id))
    return tuple(model_id for _price, _position, model_id in sorted(priced))


def effective_policy(config: PoolConfig, pool_id: str, as_of: date) -> EffectivePolicy:
    """Resolve policy on an explicit date; the last active override wins."""
    pool = config.pools_by_id.get(pool_id)
    if pool is None:
        raise PoolConfigError(f"{_PREFIX}unknown pool {pool_id!r}")
    if not isinstance(as_of, date):
        raise PoolConfigError(f"{_PREFIX}as_of must be a date")
    if pool.is_api:
        return EffectivePolicy(API_POLICY, ())
    policy = pool.policy
    expired = []
    for override in config.overrides:
        if override.pool != pool_id:
            continue
        if override.until < as_of:
            expired.append(override)
        else:
            policy = override.policy
    return EffectivePolicy(policy, tuple(expired))


# --------------------------------------------------------------------------
# assurance
# --------------------------------------------------------------------------

REVIEW_KINDS = ("review", "second_review")
UNKNOWN_FAMILY = "unknown"


@dataclass(frozen=True)
class Assurance:
    """Whether a row keeps its full review assurance. `reduced` never blocks
    anything; it only carries the one-line reason to print."""

    reduced: bool
    reasons: Tuple[str, ...] = ()

    @property
    def reason(self) -> str:
        return "; ".join(self.reasons)


def _guard_path(model_selection_guard) -> Path:
    if model_selection_guard is None:
        raise ModelSelectionGuardUnsetError(
            "model_selection_guard: the path to the model-selection script is required"
        )
    return Path(model_selection_guard)


def _safe_line(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", text).strip()


def _run_guard(guard, operation: str, *args: str, statuses=(0,)):
    path = _guard_path(guard)
    prefix = f"{_PREFIX}guard {operation}: "
    env = {key: os.environ[key] for key in (
        "PATH", "HOME", "XDG_CONFIG_HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE"
    ) if key in os.environ}
    read_fd = write_fd = None
    try:
        path = path.absolute()
        read_fd, write_fd = os.pipe()
        os.set_blocking(read_fd, False)
        nonce = os.urandom(32).hex().encode("ascii")
        # Capture call inputs before sourcing: a guard may change positional argv.
        # Closing the descriptor is hygiene for an honest guard, not a security
        # boundary: the guard is the trust root and can read the nonce and fd.
        # The numeric exec is bare on purpose: builtin-prefixed redirection is undone.
        program = (
            'builtin readonly _pool_guard_operation="$2" _pool_guard_fd="$3" _pool_guard_nonce="$4"\n'
            '_pool_guard_args=("${@:5}")\n'
            'builtin readonly -a _pool_guard_args\n'
            'builtin source "$1"\n'
            'builtin test "$?" -eq 0 || builtin exit 125\n'
            'builtin declare -F "$_pool_guard_operation" >/dev/null || builtin exit 126\n'
            'builtin printf \'%s\' "$_pool_guard_nonce" >&"$_pool_guard_fd" || builtin exit 125\n'
            f'exec {write_fd}>&-\n'
            '"$_pool_guard_operation" ${_pool_guard_args[@]+"${_pool_guard_args[@]}"}'
        )
        with subprocess.Popen(
            ["bash", "--noprofile", "--norc", "-c", program, "pool-guard",
             str(path), operation, str(write_fd), nonce.decode("ascii"), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, pass_fds=(write_fd,),
        ) as child:
            os.close(write_fd)
            write_fd = None
            try:
                stdout_bytes, stderr = child.communicate(timeout=_GUARD_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate()
                raise
        # A background descendant may still hold the write end. Never wait for
        # EOF; one nonblocking read distinguishes the exact marker from absence
        # or extra bytes without touching the guard's own EXIT trap.
        try:
            marker = os.read(read_fd, len(nonce) + 1)
        except BlockingIOError:
            marker = b""
    except subprocess.TimeoutExpired as exc:
        raise PoolConfigError(prefix + "timeout") from exc
    except OSError as exc:
        raise PoolConfigError(prefix + _safe_line(str(exc))) from exc
    finally:
        if write_fd is not None:
            os.close(write_fd)
        if read_fd is not None:
            os.close(read_fd)
    if marker != nonce:
        diagnostic = stderr.decode("utf-8", errors="replace")
        raise PoolConfigError(
            prefix + f"initialization failed (exit {child.returncode}): " + _safe_line(diagnostic)
        )
    if child.returncode not in statuses:
        diagnostic = stderr.decode("utf-8", errors="replace")
        raise PoolConfigError(prefix + f"exit {child.returncode}: " + _safe_line(diagnostic))
    try:
        stdout = stdout_bytes.decode("utf-8")
    except UnicodeError as exc:
        raise PoolConfigError(prefix + "stdout is not valid UTF-8") from exc
    return child.returncode, stdout


def read_retired_pool_policy(model_selection_guard) -> Tuple[str, ...]:
    operation = "model_retired_pool_policy"
    _status, stdout = _run_guard(model_selection_guard, operation)
    where = f"{_PREFIX}guard {operation}: "
    if not stdout.startswith("{") or not stdout.endswith("}\n"):
        raise PoolConfigError(where + "expected one JSON object plus newline")
    document = _json_object(stdout, where)
    if set(document) != {"version", "rules"}:
        raise PoolConfigError(where + "expected exact version/rules keys")
    if type(document["version"]) is not int or document["version"] != 1:
        raise PoolConfigError(where + "version must be integer 1")
    rules = document["rules"]
    if not isinstance(rules, list) or len(rules) != 1:
        raise PoolConfigError(where + "expected exactly one retired rule")
    rule = rules[0]
    if not isinstance(rule, dict) or set(rule) != {"kind", "patterns", "refusal"}:
        raise PoolConfigError(where + "expected exact kind/patterns/refusal rule keys")
    if rule["kind"] != "retired":
        raise PoolConfigError(where + "expected retired rule")
    if rule["refusal"] != RETIRED_POOL_REFUSAL:
        raise PoolConfigError(where + "invalid retired refusal")
    if not isinstance(rule["patterns"], list):
        raise PoolConfigError(where + "patterns must be an array")
    patterns = tuple(rule["patterns"])
    _validate_patterns(patterns, where)
    return patterns


def model_family(model_id: str, *, model_selection_guard=None) -> str:
    """Read exact training-family identity from the supplied trusted guard."""
    _status, stdout = _run_guard(model_selection_guard, "model_identity_family", model_id)
    if re.fullmatch(r"[a-z][a-z0-9-]*\n", stdout) is None:
        raise PoolConfigError(f"{_PREFIX}guard model_identity_family: invalid family token")
    return stdout[:-1]


def _promoted_models(config: PoolConfig, shipped: PoolConfig, work_kind: str) -> Tuple[str, ...]:
    """Models moved above their shipped rank, including by omitted entries."""
    user_kind = config.work_kinds_by_id.get(work_kind)
    shipped_kind = shipped.work_kinds_by_id.get(work_kind)
    if user_kind is None or shipped_kind is None:
        return ()
    shipped_order = shipped_kind.models
    user_order = user_kind.models
    promoted: List[str] = []
    for index, model_id in enumerate(user_order):
        if model_id in shipped_order:
            if index < shipped_order.index(model_id):
                promoted.append(model_id)
        elif index < len(shipped_order):
            promoted.append(model_id)
    return tuple(promoted)


def _guard_decision(guard: Path, operation: str, model_id: str) -> bool:
    status, stdout = _run_guard(guard, operation, model_id, statuses=(0, 1))
    if stdout != "":
        raise PoolConfigError(f"{_PREFIX}guard {operation}: expected empty stdout")
    return status == 0


def _review_model_can_run(model_id: str, guard: Path) -> bool:
    if not re.fullmatch(r"claude-[a-z0-9][a-z0-9.-]*(?:\[1m\])?", model_id):
        if not _guard_decision(guard, "model_selector_drivable", model_id):
            return False
    return _guard_decision(guard, "model_selection_check", model_id)


def row_assurance(
    config: PoolConfig,
    shipped: Optional[PoolConfig],
    work_kind: str,
    builder_model: str,
    unavailable_pools: Tuple[str, ...] = (),
    *,
    model_selection_guard: Union[str, Path, None] = None,
) -> Assurance:
    """Advisory independence and promotion checks against the effective baseline.

    An absent baseline cannot prove promotion absence. Broken guard contracts
    raise; reduced assurance alone never denies a valid configuration.
    """
    guard = _guard_path(model_selection_guard)
    resolve_eligible_models(config, work_kind)
    reasons: List[str] = []
    builder_family = model_family(builder_model, model_selection_guard=guard)
    outside: List[str] = []
    for kind in REVIEW_KINDS:
        if kind not in config.work_kinds_by_id:
            continue
        for model_id in resolve_eligible_models(config, kind):
            if config.models_by_id[model_id].pool in unavailable_pools or not _review_model_can_run(model_id, guard):
                continue
            family = model_family(model_id, model_selection_guard=guard)
            if builder_family != UNKNOWN_FAMILY and family not in (builder_family, UNKNOWN_FAMILY):
                outside.append(model_id)
            break
    if not outside:
        if builder_family == UNKNOWN_FAMILY:
            safe_builder = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", builder_model)
            reasons.append(f"builder {safe_builder} has an unknown model family")
        else:
            reasons.append(
                f"no review model outside the {builder_family} family can run"
            )
    if shipped is None:
        reasons.append("promotion assurance unavailable without a configured baseline")
        promoted = ()
    else:
        promoted = _promoted_models(config, shipped, work_kind)
    if promoted:
        safe_ids = (re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", " ", model_id) for model_id in promoted)
        reasons.append(
            f"{', '.join(safe_ids)} ranked above the shipped {work_kind} order"
        )
    return Assurance(bool(reasons), tuple(reasons))


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pool_config.py",
        description=(
            "Print the eligible model order for one work kind, most preferred "
            "first."
        ),
    )
    parser.add_argument(
        "--work-kind",
        required=True,
        help="the work kind to resolve, as declared in work_kinds[]",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="explicit overlay merged over the instance baseline and neutral seed",
    )
    parser.add_argument(
        "--model-selection-guard",
        help="caller-supplied guard exporting retired policy and model identity",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        config = (
            load_pool_config(model_selection_guard=args.model_selection_guard)
            if args.config is None
            else load_pool_config(args.config, model_selection_guard=args.model_selection_guard)
        )
        for model_id in resolve_eligible_models(config, args.work_kind):
            print(model_id)
    except PoolConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    sys.exit(main())
