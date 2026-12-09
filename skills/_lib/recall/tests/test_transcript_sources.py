"""Declared transcript sources; synthetic files only, never the user's home."""
from __future__ import annotations

import copy
import io
import json
import os
import subprocess
import sys
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from recall import extract, sources
from recall.sources import TranscriptSourceError
from test_recall_cli import invoke, ledger_db

from recall import index
from recall.guard import Guard
from recall_fixtures import claude_project, claude_user, write_jsonl


def storage(conn):
    return tuple(conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
                 for table in ("files", "records", "text_index"))


def test_unknown_source_is_retained_but_not_served(home, tmp_path):
    path = claude_project(home / ".claude" / "projects", home / "code" / "demo")
    write_jsonl(path / "s.jsonl", [claude_user("quartz", cwd=str(home / "code" / "demo"))])
    conn = index.open_index(tmp_path / "cache" / "recall.db", "home")
    try:
        guard = Guard(home, "home")
        index.refresh(conn, guard, index.default_sources(home))
        conn.execute("UPDATE files SET source = 'retired'")
        before = storage(conn)
        assert index.purge_refused(conn, guard) == 0
        assert storage(conn) == before, "clean unknown-source storage must survive purge"
        write_jsonl(path / "s.jsonl", [claude_user("changed quartz", cwd=str(home / "code" / "demo"))])
        stats = index.refresh(conn, guard, index.default_sources(home))
        assert storage(conn) == before, "clean unknown-source storage must survive refresh"
        assert stats.unknown_sources == 1
        assert index.search(conn, '"quartz"', limit=1) == ([], False)
    finally:
        conn.close()


@pytest.fixture
def table(supplied_table):
    """The supplied table: its parsed rows, its path in the configuration folder, a rewriter."""
    path = supplied_table
    data = json.loads(path.read_text(encoding="utf-8"))

    def install(value=data):
        sources.load_sources.cache_clear()
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    sources.load_sources.cache_clear()
    yield data, path, install


def refuses(code):
    return pytest.raises(TranscriptSourceError, match=f"^{code}$")


def test_shipped_paths_and_immutable_cache(home, monkeypatch):
    sources.load_sources.cache_clear()
    loaded = sources.load_sources()
    assert index.default_sources(home) == {
        "claude": home / ".claude" / "projects",
        "omp": home / ".omp" / "agent" / "sessions",
    }
    with pytest.raises(FrozenInstanceError):
        loaded[0].tag = "changed"
    with monkeypatch.context() as scoped:
        scoped.setattr(sources.os, "open", lambda *a, **k: pytest.fail("cached load reopened table"))
        assert sources.load_sources() is loaded
        # One snapshot per process: a changed configuration folder is not looked at again.
        scoped.setenv("XDG_CONFIG_HOME", str(home / "elsewhere"))
        assert sources.load_sources() is loaded


def test_shipped_tags_and_records(home, tmp_path):
    write_jsonl(claude_project(home / ".claude" / "projects", home / "code" / "demo") / "c.jsonl",
                [claude_user("quartz", cwd=str(home / "code" / "demo"))])
    write_jsonl(home / ".omp" / "agent" / "sessions" / "code-demo" / "o.jsonl",
                [{"type": "custom_message", "content": "quartz", "cwd": str(home / "code" / "demo")}])
    conn = index.open_index(tmp_path / "cache" / "recall.db", "home")
    try:
        index.refresh(conn, Guard(home, "home"), index.default_sources(home))
        assert conn.execute("SELECT source FROM files ORDER BY source").fetchall() == [("claude",), ("omp",)]
        assert sorted((h.source, h.kind, h.speaker) for h in index.search(conn, '"quartz"', limit=10)[0]) == [
            ("claude", "user", "unverified"), ("omp", "custom", "system")]
        assert index.SCHEMA_VERSION == "3"
    finally:
        conn.close()


def test_absent_table_refuses_without_caching_failure(table):
    _, path, install = table
    path.unlink()
    for _ in range(2):
        with refuses("transcript_source_table_absent") as caught:
            sources.load_sources()
        assert caught.value.path == path, "the refusal must name the supplied path it tried"
    install()
    assert sources.load_sources()


def test_package_holds_no_table():
    assert not Path(sources.__file__).with_name("transcript-sources.json").exists()


def test_table_under_a_linked_config_base_loads(table, tmp_path, monkeypatch):
    _, path, _ = table
    base = tmp_path / "linked-config"
    base.symlink_to(path.parent.parent, target_is_directory=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(base))
    sources.load_sources.cache_clear()
    assert [row.tag for row in sources.load_sources()] == ["claude", "omp"]


@pytest.mark.parametrize("state", ["symlink", "unreadable", "directory", "fifo"])
def test_unreadable_table(table, monkeypatch, state):
    _, path, _ = table
    if state == "symlink":
        target = path.with_suffix(".target")
        path.rename(target)
        path.symlink_to(target)
    elif state == "unreadable":
        def denied(*args, **kwargs):
            raise PermissionError("synthetic denied open")
        monkeypatch.setattr(sources.os, "open", denied)
    else:
        path.unlink()
        if state == "directory":
            path.mkdir()
        else:
            os.mkfifo(path)
    with refuses("transcript_source_unreadable") as caught:
        sources.load_sources()
    assert caught.value.path == path


@pytest.mark.parametrize("value", [
    b"{", b"[]", b"null", b"\xef\xbb\xbf{}", b"\xff",
    b'{"version":1,"version":1,"sources":[]}',
], ids=["json", "array", "null", "bom", "utf8", "duplicate-key"])
def test_malformed_table(table, value):
    _, path, _ = table
    path.write_bytes(value)
    with refuses("transcript_source_malformed") as caught:
        sources.load_sources()
    assert caught.value.path == path


@pytest.mark.parametrize("version", [2, None, 1.0, True], ids=["two", "missing", "float", "bool"])
def test_table_version(table, version):
    data, path, install = table
    if version is None:
        del data["version"]
    else:
        data["version"] = version
    install(data)
    with refuses("transcript_source_version") as caught:
        sources.load_sources()
    assert caught.value.path == path


@pytest.mark.parametrize("case,code", [
    ("top-extra", "malformed"), ("top-missing", "malformed"),
    ("rows-empty", "row"), ("rows-object", "row"), ("row-object", "row"),
    ("row-extra", "row"), ("row-missing", "row"), ("layout-extra", "row"),
    ("layout-missing", "row"), ("layout-object", "row"),
    ("discover", "row"), ("folder-name", "row"), ("label-empty", "row"), ("label-type", "row"),
    ("duplicate-tag", "duplicate"), ("duplicate-folder", "duplicate"),
    ("reader", "reader_unknown"), ("reader-type", "reader_unknown"),
], ids=lambda value: value)
def test_closed_grammar(table, case, code):
    data, _, install = table
    row = data["sources"][0]
    if case == "top-extra":
        data["extra"] = 0
    elif case == "top-missing":
        del data["sources"]
    elif case == "rows-empty":
        data["sources"] = []
    elif case == "rows-object":
        data["sources"] = {}
    elif case == "row-object":
        data["sources"][0] = []
    elif case == "row-extra":
        row["extra"] = 0
    elif case == "row-missing":
        del row["label"]
    elif case == "layout-extra":
        row["layout"]["extra"] = 0
    elif case == "layout-missing":
        del row["layout"]["folder_name"]
    elif case == "layout-object":
        row["layout"] = []
    elif case == "discover":
        row["layout"]["discover"] = "recursive"
    elif case == "folder-name":
        row["layout"]["folder_name"] = "relative"
    elif case == "label-empty":
        row["label"] = ""
    elif case == "label-type":
        row["label"] = 1
    elif case == "duplicate-tag":
        data["sources"][1]["tag"] = row["tag"]
    elif case == "duplicate-folder":
        data["sources"][1]["home_parts"] = row["home_parts"]
    elif case == "reader":
        row["reader"] = "missing-jsonl"
    else:
        row["reader"] = []
    install(data)
    with refuses("transcript_source_" + code):
        sources.load_sources()


@pytest.mark.parametrize("parts", [
    [], "", [""], ["."], [".."], ["a/b"], ["a\\b"], ["a\x00b"], [1],
], ids=["empty-list", "not-list", "empty", "dot", "dotdot", "slash", "backslash", "nul", "type"])
def test_home_segments(table, parts):
    data, _, install = table
    data["sources"][0]["home_parts"] = parts
    install(data)
    with refuses("transcript_source_row"):
        sources.load_sources()


@pytest.mark.parametrize("tag", ["Claude", "1tag", "a" * 33, "", None])
def test_tag_grammar(table, tag):
    data, _, install = table
    data["sources"][0]["tag"] = tag
    install(data)
    with refuses("transcript_source_row"):
        sources.load_sources()


@pytest.mark.parametrize("bad", ["absent", "malformed"])
def test_fresh_import_and_help_are_lazy(tmp_path, bad):
    config = tmp_path / "config"
    (config / "harness-core").mkdir(parents=True)
    table_path = config / "harness-core" / "transcript-sources.json"
    if bad == "absent":
        code = "transcript_source_table_absent"
    else:
        table_path.write_text("{", encoding="utf-8")
        code = "transcript_source_malformed"
    script = '''
import recall.extract, recall.index, recall.ledger_verb
from recall.sources import TranscriptSourceError
from ledger.cli import main
from pathlib import Path
from recall.guard import Guard
print("imports succeeded")
try:
    main(["--help"], plugin_modules=(recall.ledger_verb,))
except SystemExit as exc:
    assert exc.code == 0
for action in (
    lambda: recall.index.refresh(None, Guard(Path.home(), "home"), {}),
    lambda: recall.index.purge_refused(None, Guard(Path.home(), "home")),
    lambda: recall.index.search(None, '"quartz"', limit=1),
):
    try:
        action()
    except TranscriptSourceError as exc:
        assert exc.code == CODE and str(exc.path) == PATH, exc
    else:
        raise AssertionError("operation accepted unavailable source table")
print("operations refused")
'''
    env = dict(os.environ, HOME=str(tmp_path), XDG_CONFIG_HOME=str(config), PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=str(Path(index.__file__).parents[1]))
    result = subprocess.run([sys.executable, "-c",
                             "CODE = " + repr(code) + "\nPATH = " + repr(str(table_path)) + "\n" + script],
                            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "imports succeeded" in result.stdout and "operations refused" in result.stdout
    assert "recall" in result.stdout


@pytest.mark.parametrize("bad", ["absent", "malformed"])
@pytest.mark.parametrize("args", [[], ["quartz"], ["--no-refresh", "quartz"]])
def test_cli_refuses_before_open(table, home, tmp_path, monkeypatch, ledger_db, bad, args):
    _, path, _ = table
    if bad == "absent":
        path.unlink()
        code = "transcript_source_table_absent"
    else:
        path.write_text("{", encoding="utf-8")
        code = "transcript_source_malformed"
    index_path = tmp_path / "cache" / "recall.db"
    conn = index.open_index(index_path, "home")
    conn.close()
    for suffix in ("-wal", "-shm"):
        Path(str(index_path) + suffix).write_bytes(b"untouched sidecar")
    before = {p.name: p.read_bytes() for p in index_path.parent.iterdir()}
    result, _, err = invoke(monkeypatch, home, ["--db", ledger_db, "recall", "--index", str(index_path), *args])
    assert result == 3 and f"{code}: {path}" in err, err
    assert {p.name: p.read_bytes() for p in index_path.parent.iterdir()} == before, "database or sidecars changed"
    new_path = tmp_path / "new-cache" / "recall.db"
    result, _, err = invoke(monkeypatch, home, ["--db", ledger_db, "recall", "--index", str(new_path), *args])
    assert result == 3 and f"{code}: {path}" in err, err
    assert not new_path.parent.exists(), "CLI opened the index before loading sources"


def test_compatibility_exports_choose_first_reader(table):
    data, _, install = table
    assert (extract.CLAUDE, extract.OMP) == ("claude", "omp")
    for row in data["sources"]:
        row["tag"] += "-renamed"
    extra = copy.deepcopy(data["sources"][0])
    extra.update(tag="additional", home_parts=[".additional"])
    data["sources"].append(extra)
    install(data)
    assert (extract.CLAUDE, extract.OMP) == ("claude-renamed", "omp-renamed")
    data["sources"].pop(0)
    install(data)
    assert extract.CLAUDE == "additional"
    data["sources"] = data["sources"][:1]
    install(data)
    with refuses("transcript_source_reader_unknown"):
        getattr(extract, "CLAUDE")


def test_extraction_uses_reader_for_noncompatibility_tags(table):
    data, _, install = table
    data["sources"][0]["tag"] = "first-format"
    data["sources"][1]["tag"] = "second-format"
    extra = copy.deepcopy(data["sources"][0])
    extra.update(tag="additional", home_parts=[".additional"])
    data["sources"].append(extra)
    install(data)
    assert "CLAUDE" not in vars(extract)
    # No literal \"message\" token in this custom record: hints must select its dialect.
    custom = {"type": "custom_message", "content": "custom quartz"}
    assert '"message"' not in json.dumps(custom)
    for tag in ("first-format", "additional"):
        records = list(extract.read_records(io.StringIO(json.dumps(claude_user("user quartz"))), tag, agent_file=False))
        assert [(r.text, r.speaker) for r in records] == [("user quartz", "unverified")]
    records = list(extract.read_records(io.StringIO(json.dumps(custom)), "second-format", agent_file=False))
    assert [(r.text, r.kind, r.speaker) for r in records] == [("custom quartz", "custom", "system")]
    with refuses("transcript_source_row"):
        list(extract.read_records(io.StringIO(json.dumps(custom)), "undeclared", agent_file=False))


@pytest.mark.parametrize("tag", ["claude", "omp"])
def test_shipped_discovery_layout(home, tag):
    guard = Guard(home, "home")
    root = index.default_sources(home)[tag]
    name = "-code-demo" if tag == "omp" else str(claude_project(Path(), home / "code" / "demo"))
    folder = root / name
    direct = write_jsonl(folder / "direct.jsonl", [])
    sub = write_jsonl(folder / "session" / "subagents" / "agent-a.jsonl", [])
    nested = write_jsonl(folder / "session" / "other" / "nested.jsonl", [])
    found = index.discover(guard, {tag: root})
    expected = {str(direct), str(sub)}
    if tag == "omp":
        expected.add(str(nested))
    assert {tf.path for tf in found.files} == expected, "discovery did not honor the declared layout"
    from recall.guard import encode
    encoded = index._encoded(guard, tag, name)
    assert encoded == encode(str(home / "code" / "demo")), "folder-name encoding drifted"
    refused_name = "--" + str(home / "rooms" / "x").strip("/").replace("/", "-") + "--"
    assert index._refusal(guard, "omp", refused_name) is not None
    assert index._encoded(guard, "omp", refused_name) == encode(str(home / "rooms" / "x"))


def test_unknown_source_cwd_rechecked_without_transcript(home, tmp_path, monkeypatch):
    cwd = home / "alias"
    cwd.symlink_to(home / "code" / "demo", target_is_directory=True)
    write_jsonl(claude_project(home / ".claude" / "projects", home / "code" / "demo") / "s.jsonl",
                [claude_user("quartz", cwd=str(cwd))])
    conn = index.open_index(tmp_path / "cache" / "recall.db", "home")
    try:
        guard = Guard(home, "home")
        index.refresh(conn, guard, index.default_sources(home))
        conn.execute("UPDATE files SET source = 'retired'")
        assert all(storage(conn))
        cwd.unlink()
        cwd.symlink_to(home / "rooms" / "x", target_is_directory=True)
        monkeypatch.setattr(index, "_open_transcript", lambda *a: pytest.fail("purge reopened transcript"))
        assert index.purge_refused(conn, guard) == 1, "unknown tag bypassed stored-cwd recheck"
        assert storage(conn) == ([], [], [])
    finally:
        conn.close()


def test_retired_source_survives_two_refreshes_then_is_purged(table, home, tmp_path, monkeypatch, ledger_db):
    data, path, install = table
    cwd = home / "alias"
    cwd.symlink_to(home / "code" / "demo", target_is_directory=True)
    write_jsonl(claude_project(home / ".claude" / "projects", home / "code" / "demo") / "s.jsonl",
                [claude_user("quartz", cwd=str(cwd))])
    write_jsonl(home / ".omp" / "agent" / "sessions" / "code-demo" / "o.jsonl",
                [{"type": "custom_message", "content": "quartz", "cwd": str(home / "code" / "demo")}])
    index_path = tmp_path / "cache" / "recall.db"
    conn = index.open_index(index_path, "home")
    try:
        guard = Guard(home, "home")
        index.refresh(conn, guard, index.default_sources(home))
        before = storage(conn)
        data["sources"].pop(0)
        install(data)  # a fresh cache snapshot of the edited table
        # The edited table is supplied through the configuration folder; the child process
        # reads it from there, and the package carries no table to edit.
        script = '''
import json, sys
from pathlib import Path
from recall import index
from recall.guard import Guard
home, db = map(Path, sys.argv[1:])
conn = index.open_index(db, "home")
stats = index.refresh(conn, Guard(home, "home"), index.default_sources(home))
rows = [conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
        for table in ("files", "records", "text_index")]
conn.close()
print(json.dumps([stats.files_removed, stats.unknown_sources, rows]))
'''
        env = dict(os.environ, HOME=str(home), XDG_CONFIG_HOME=str(path.parent.parent),
                   PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(Path(index.__file__).parents[1]))
        for _ in range(2):
            result = subprocess.run([sys.executable, "-c", script, str(home), str(index_path)],
                                    cwd=tmp_path, env=env, text=True, capture_output=True, timeout=15)
            assert result.returncode == 0, result.stdout + result.stderr
            removed, unknown, rows = json.loads(result.stdout)
            assert removed == 0, "retiring a source deleted clean rows"
            assert unknown == 1
            assert rows == json.loads(json.dumps(before)), "retired storage changed"
        for args in ([], ["--no-refresh"]):
            result, out, err = invoke(monkeypatch, home, ["--db", ledger_db, "--json", "recall",
                                                        "--index", str(index_path), *args])
            assert result == 0, err
            assert json.loads(out)["data"]["scan"]["unknown_sources"] == 1
        result, out, err = invoke(monkeypatch, home, ["--db", ledger_db, "recall", "--no-refresh",
                                                    "--index", str(index_path)])
        assert result == 0 and "unknown source=1" in out, err
        cwd.unlink()
        cwd.symlink_to(home / "rooms" / "x", target_is_directory=True)
        stats = index.refresh(conn, guard, index.default_sources(home))
        assert stats.files_removed == 1 and stats.unknown_sources == 0
        assert len(storage(conn)[0]) == len(storage(conn)[1]) == len(storage(conn)[2]) == 1
    finally:
        conn.close()


def test_search_membership_precedes_limit(home, tmp_path, monkeypatch, ledger_db):
    folder = claude_project(home / ".claude" / "projects", home / "code" / "demo")
    write_jsonl(folder / "declared.jsonl", [claude_user("quartz", cwd=str(home / "code" / "demo"))])
    write_jsonl(folder / "unknown.jsonl", [claude_user("quartz", ts="2026-11-01T00:00:00Z",
                                                   cwd=str(home / "code" / "demo"))])
    index_path = tmp_path / "cache" / "recall.db"
    conn = index.open_index(index_path, "home")
    try:
        index.refresh(conn, Guard(home, "home"), index.default_sources(home))
        conn.execute("UPDATE files SET source = 'retired' WHERE session = 'unknown'")
        before = storage(conn)
        hits, truncated = index.search(conn, '"quartz"', limit=1, recent=True)
        assert [h.session for h in hits] == ["declared"], "unknown source occupied the search window"
        assert not truncated, "unknown source affected truncation"
        result, out, err = invoke(monkeypatch, home, ["--db", ledger_db, "--json", "recall", "--no-refresh",
                                                    "--recent", "--limit", "1", "--index", str(index_path), "quartz"])
        assert result == 0, err
        data = json.loads(out)["data"]
        assert [h["session"] for h in data["hits"]] == ["declared"] and not data["truncated"]
        assert data["scan"]["unknown_sources"] == 1
        assert storage(conn) == before
    finally:
        conn.close()


def test_shared_reader_indexes_declared_tag(table, home, tmp_path):
    data, _, install = table
    extra = copy.deepcopy(data["sources"][0])
    extra.update(tag="additional", home_parts=[".additional", "sessions"])
    data["sources"].append(extra)
    install(data)
    assert len(sources.load_sources()) == 3
    root = index.default_sources(home)["additional"]
    write_jsonl(claude_project(root, home / "code" / "demo") / "s.jsonl",
                [claude_user("quartz", cwd=str(home / "code" / "demo"))])
    conn = index.open_index(tmp_path / "cache" / "recall.db", "home")
    try:
        index.refresh(conn, Guard(home, "home"), index.default_sources(home))
        assert conn.execute("SELECT source FROM files").fetchall() == [("additional",)]
        assert [h.source for h in index.search(conn, '"quartz"', limit=1)[0]] == ["additional"]
        assert (extract.CLAUDE, extract.OMP) == ("claude", "omp")
    finally:
        conn.close()


def test_unknown_source_uses_both_folder_interpretations(home, tmp_path):
    write_jsonl(home / ".omp" / "agent" / "sessions" / "-code-demo" / "s.jsonl",
                [{"type": "custom_message", "content": "quartz"}])
    conn = index.open_index(tmp_path / "cache" / "recall.db", "home")
    try:
        guard = Guard(home, "home")
        index.refresh(conn, guard, index.default_sources(home))
        conn.execute("UPDATE files SET source = 'retired'")
        assert all(storage(conn))
        (home / "rooms" / "x").mkdir(parents=True)
        (home / "code" / "demo").rmdir()
        (home / "code" / "demo").symlink_to(home / "rooms" / "x", target_is_directory=True)
        assert index.purge_refused(conn, guard) == 1, "unknown tag skipped the absolute-encoded interpretation"
        assert storage(conn) == ([], [], [])
        assert index._refusal(guard, "retired", "-workspaces-work") is not None
    finally:
        conn.close()
