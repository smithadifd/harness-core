"""The shipped transcript-source example: it loads, and it declares the one source named for."""
from __future__ import annotations

import dataclasses
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / "skills" / "_lib"
EXAMPLE = ROOT / "install-profiles" / "transcript-sources.example.json"


def test_example_declares_exactly_the_claude_source(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(LIB))
    from recall import sources

    folder = tmp_path / "harness-core"
    folder.mkdir()
    supplied = folder / "transcript-sources.json"
    supplied.write_bytes(EXAMPLE.read_bytes())
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    sources.load_sources.cache_clear()
    try:
        loaded = sources.load_sources()
    finally:
        sources.load_sources.cache_clear()
    # Fields in declaration order: tag, reader, home parts, discover, folder name, label.
    assert [dataclasses.astuple(row) for row in loaded] == [
        ("claude", "claude-jsonl", (".claude", "projects"), "subagents-only", "as-is", "Claude")]
    assert "omp" not in EXAMPLE.read_text(encoding="utf-8").lower()
