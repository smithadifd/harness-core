"""Pin the independent model context-window table."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "skills" / "_lib"
MODEL_WINDOWS = LIB / "model-windows.tsv"
FABLE_52 = "claude-fable-5-2"
FABLE_52_WINDOW = 1000000
SONNET_55 = "claude-sonnet-5-5"
SONNET_55_WINDOW = 1000000
SONNET_5 = "claude-sonnet-5"
SONNET_5_WINDOW = 1000000
MODEL_ID_GRAMMAR = re.compile(r"^claude-[a-z0-9][a-z0-9.-]*$")
SUFFIX_KEY = "[1m]"




def _table_rows():
    """Parse model-windows.tsv: # comments skipped; model<TAB>id<TAB>window or suffix<TAB>suffix<TAB>window.

    Returns (line number, kind, key, window) for every row, suffix rows included.
    """
    assert MODEL_WINDOWS.is_file(), "missing shipped model windows: %s" % MODEL_WINDOWS
    parsed = []
    for number, line in enumerate(MODEL_WINDOWS.read_text(encoding="utf-8").splitlines(), start=1):
        if not line or line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 3:
            raise AssertionError("%s:%s: unparsable row %r" % (MODEL_WINDOWS, number, line))
        kind, key, window = fields
        if kind not in ("model", "suffix") or not window.isdigit():
            raise AssertionError("%s:%s: unparsable row %r" % (MODEL_WINDOWS, number, line))
        parsed.append((number, kind, key, int(window)))
    return parsed


def _model_rows():
    """The model rows of the shipped table as {id: window}."""
    rows = {}
    for number, kind, key, window in _table_rows():
        if kind != "model":
            continue
        if not key:
            raise AssertionError("%s:%s: missing id in a %s row" % (MODEL_WINDOWS, number, kind))
        if key in rows:
            raise AssertionError("%s:%s: duplicate model %r" % (MODEL_WINDOWS, number, key))
        rows[key] = window
    return rows




def test_shipped_windows_give_fable_52_a_million_token_window():
    rows = _model_rows()
    assert FABLE_52 in rows, "%s has no model row in model-windows.tsv" % FABLE_52
    assert rows[FABLE_52] == FABLE_52_WINDOW, (
        "%s window is %s, not %s" % (FABLE_52, rows[FABLE_52], FABLE_52_WINDOW)
    )


@pytest.mark.parametrize("model_id", ["claude-opus-5-6", "claude-sonnet-5-6"])
def test_shipped_windows_give_56_models_a_million_token_window(model_id):
    window = _model_rows().get(model_id)
    assert window == 1000000, f"{model_id} window is {window}, not 1000000"


def test_shipped_windows_give_sonnet_55_a_million_token_window():
    rows = _model_rows()
    assert SONNET_55 in rows, "%s has no model row in model-windows.tsv" % SONNET_55
    assert rows[SONNET_55] == SONNET_55_WINDOW, (
        "%s window is %s, not %s" % (SONNET_55, rows[SONNET_55], SONNET_55_WINDOW)
    )


def test_shipped_windows_give_sonnet_5_a_million_token_window():
    rows = _model_rows()
    assert SONNET_5 in rows, "%s has no model row in model-windows.tsv" % SONNET_5
    assert rows[SONNET_5] == SONNET_5_WINDOW, (
        "%s window is %s, not %s" % (SONNET_5, rows[SONNET_5], SONNET_5_WINDOW)
    )


def test_shipped_windows_name_only_primary_family_ids():
    """Every row names a primary-family model id or the [1m] suffix, and nothing else.

    A second-family model's window comes from that model's own catalog, never from
    this table, so a row for one here is a defect the test names by line.
    """
    rows = _table_rows()
    assert rows, "model-windows.tsv has no rows"
    outside = []
    for number, kind, key, window in rows:
        if kind == "model":
            if not MODEL_ID_GRAMMAR.fullmatch(key):
                outside.append("line %s: model id %r is not a claude-* id" % (number, key))
        elif key != SUFFIX_KEY:
            outside.append("line %s: suffix %r is not %s" % (number, key, SUFFIX_KEY))
    assert outside == [], "rows outside the primary family: %s" % "; ".join(outside)
