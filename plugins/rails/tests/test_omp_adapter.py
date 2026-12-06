"""The inert OMP declaration is a closed grammar over the installed rails tree.

Read bytes at use time, never a cached marker. No source checkout is needed in
CI: the immutable source revision and its independently checked digests are
pinned here as well as in the declaration.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

RAILS = Path(__file__).resolve().parents[1]
SOURCE_COMMIT = "dd21c8f51d5ff54d9658323ccceca5ecd1289a57"
DIGESTS = {
    "destructive": "e5da5dae3904d2f03029cd068f2349a0c2d26b61ec12c8f91be24298a68a90cb",
    "git": "abff49dd006cdb67222176417425a618bf3785da1e57038af96836d054e5bd57",
}
NAMES = {"destructive": "destructive-command-guard", "git": "git-guard"}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        assert key not in result, f"duplicate declaration key: {key}"
        result[key] = value
    return result


def exact_keys(value, keys, where):
    assert type(value) is dict, f"{where}: expected object"
    assert set(value) == set(keys), f"{where}: extra or missing keys: {set(value) ^ set(keys)}"


def check_declaration(root):
    declaration = json.loads((root / "adapters/omp.json").read_text(encoding="utf-8"),
                             object_pairs_hook=unique_object)
    exact_keys(declaration, ("schema", "source", "modules"), "declaration")
    assert declaration["schema"] == "rails-omp-adapter/v1", "wrong schema"
    source = declaration["source"]
    exact_keys(source, ("repository", "commit"), "source")
    assert source["repository"] == "private-config", "wrong source repository"
    assert type(source["commit"]) is str and re.fullmatch(r"[0-9a-f]{40}", source["commit"]), "malformed source commit"
    assert source["commit"] == SOURCE_COMMIT, "wrong immutable source commit"
    exact_keys(declaration["modules"], NAMES, "modules")
    for key, name in NAMES.items():
        entry = declaration["modules"][key]
        exact_keys(entry, ("module", "policy", "source_path", "sha256"), key)
        assert entry["module"] == f"hooks/{name}.omp-hook.mjs", f"{key}: wrong module path"
        assert entry["policy"] == f"hooks/{name}.sh", f"{key}: wrong policy path"
        assert entry["source_path"] == f"dot_claude/hooks/{name}.omp-hook.mjs", f"{key}: wrong source path"
        digest = entry["sha256"]
        assert type(digest) is str and re.fullmatch(r"[0-9a-f]{64}", digest), f"{key}: malformed sha256"
        assert digest == DIGESTS[key], f"{key}: wrong pinned sha256"
        for field in ("module", "policy"):
            file = root / entry[field]
            assert file.is_file() and not file.is_symlink(), f"{key}: {field} is not a regular file"
            assert file.resolve().is_relative_to(root.resolve()), f"{key}: {field} escapes rails"
        actual = hashlib.sha256((root / entry["module"]).read_bytes()).hexdigest()
        assert actual == digest, f"{key}: module digest mismatch: {actual} != {digest}"


def test_omp_declaration():
    check_declaration(RAILS)


def test_hooks_remain_claude_only():
    text = (RAILS / "hooks/hooks.json").read_text(encoding="utf-8")
    json.loads(text, object_pairs_hook=unique_object)
    assert ".omp-hook.mjs" not in text, "Claude hooks.json registers an OMP module"


@pytest.mark.parametrize("suite", ["destructive-command-guard-omp-hook.test.mjs", "git-guard-omp-hook.test.mjs"])
def test_omp_suite(suite, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "TMPDIR": str(tmp_path), "LC_ALL": "C",
           "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    done = subprocess.run(["node", str(RAILS / "tests" / suite)], cwd=tmp_path,
                          env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, timeout=600)
    print(done.stdout, end="")
    assert done.returncode == 0, f"{suite} exited {done.returncode}\n{done.stdout}"
    assert "PASS:" in done.stdout, f"{suite}: no assertions\n{done.stdout}"
    assert not any(line.startswith("FAIL:") for line in done.stdout.splitlines()), done.stdout
