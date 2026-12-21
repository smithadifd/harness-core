"""Put ``skills/_lib`` on ``sys.path`` and provide the shared recall fixtures.

Every transcript here is invented. Nothing reads the real home directory: the
tests point ``HOME`` at a temporary folder, and library calls take ``home``
explicitly.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

_LIB = Path(__file__).resolve().parents[2]
if str(_LIB) not in sys.path:
    sys.path.insert(0, str(_LIB))

from recall import sources  # noqa: E402
from recall_fixtures import SOURCES_TABLE, Recorder  # noqa: E402


def _install_table(base: Path) -> Path:
    """Write the table the way an install does: a regular file in ``harness-core`` under ``base``."""
    folder = base / "harness-core"
    folder.mkdir()
    path = folder / "transcript-sources.json"
    path.write_text(SOURCES_TABLE, encoding="utf-8")
    return path


# The package carries no transcript-source table, and some test modules import tag
# names from ``recall.extract`` at module scope, which loads the table at collection
# time. A collection hook (not a fixture: fixtures run after collection) supplies the
# table for the length of each collection in this folder, then puts the environment back.
_collection_config: tempfile.TemporaryDirectory | None = None


@pytest.hookimpl(hookwrapper=True)
def pytest_make_collect_report(collector):
    global _collection_config
    if _collection_config is None:
        _collection_config = tempfile.TemporaryDirectory(prefix="recall-config-")
        _install_table(Path(_collection_config.name))
    saved = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = _collection_config.name
    sources.load_sources.cache_clear()
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = saved
        sources.load_sources.cache_clear()


def pytest_unconfigure(config):
    global _collection_config
    if _collection_config is not None:
        _collection_config.cleanup()
        _collection_config = None


@pytest.fixture(autouse=True)
def supplied_table(tmp_path_factory, monkeypatch) -> Path:
    """Supply the transcript-source table through a temporary configuration folder, per test."""
    base = tmp_path_factory.mktemp("config")
    path = _install_table(base)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(base))
    sources.load_sources.cache_clear()
    yield path
    sources.load_sources.cache_clear()


@pytest.fixture
def recorder(monkeypatch) -> Recorder:
    return Recorder(monkeypatch)


@pytest.fixture
def home(tmp_path) -> Path:
    path = tmp_path / "home"
    (path / ".claude" / "projects").mkdir(parents=True)
    (path / ".omp" / "agent" / "sessions").mkdir(parents=True)
    (path / "workspaces" / "home").mkdir(parents=True)
    (path / "code" / "demo").mkdir(parents=True)
    return path
