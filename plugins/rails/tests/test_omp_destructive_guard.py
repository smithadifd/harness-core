"""Optional adapter evidence: working-tree callbacks and immutable HEAD packages."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[3]
A = "plugins/rails/adapters/omp/destructive-command-guard.mjs"
E = "plugins/rails/hooks/destructive-command-guard.sh"
V = "plugins/rails/adapters/omp/verify_release.py"
M = "plugins/rails/adapters/omp/release-manifest.json"


def run(args, *, env, cwd, timeout=10):
    return subprocess.run(args, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=timeout)


def prerequisites(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "TMPDIR": str(tmp_path), "LC_ALL": "C",
           "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
           "GIT_TERMINAL_PROMPT": "0"}
    node = shutil.which("node", path=env["PATH"])
    observed = "unavailable"
    try:
        assert node is not None
        probe = run([node, "-p", "process.versions.node"], env=env, cwd=tmp_path)
        observed = probe.stdout.decode("ascii", errors="replace").strip()
        match = re.fullmatch(r"([0-9]+)\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?", observed)
        assert probe.returncode == 0 and match and int(match[1]) >= 22
    except (OSError, subprocess.TimeoutExpired, AssertionError):
        pytest.fail(f"Node >= 22 required (observed={observed})", pytrace=False)
    try:
        capability = run([node, "--experimental-vm-modules", "-e",
                          'process.exit(typeof require("node:vm").SourceTextModule === "function" ? 0 : 1)'],
                         env=env, cwd=tmp_path)
        assert capability.returncode == 0
    except (OSError, subprocess.TimeoutExpired, AssertionError):
        pytest.fail("Node VM modules required", pytrace=False)
    print(f"Node {observed}; VM modules available; platform={os.uname().sysname}")
    return node, env


def digest(data):
    return hashlib.sha256(data).hexdigest()


def candidate_failure(path):
    pytest.fail(f"package_candidate_uncommitted: {path}", pytrace=False)


def committed_package(tmp_path, env):
    try:
        head = run(["git", "-C", str(ROOT), "rev-parse", "--verify", "HEAD"], env=env, cwd=tmp_path)
        sha = head.stdout.decode("ascii").strip()
        if head.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", sha):
            candidate_failure(A)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        candidate_failure(A)
    blobs = {}
    for relative in (A, E, V, M):
        try:
            entry = ROOT / relative
            if not stat.S_ISREG(entry.lstat().st_mode):
                candidate_failure(relative)
            blob = run(["git", "-C", str(ROOT), "show", f"{sha}:{relative}"], env=env, cwd=tmp_path)
            if blob.returncode != 0 or entry.read_bytes() != blob.stdout:
                candidate_failure(relative)
            blobs[relative] = blob.stdout
        except (OSError, subprocess.TimeoutExpired):
            candidate_failure(relative)
    archive = run(["git", "-C", str(ROOT), "archive", sha, "plugins/rails", "LICENSE"],
                  env=env, cwd=tmp_path, timeout=30)
    assert archive.returncode == 0, "package archive failed"
    package = tmp_path / "package"
    package.mkdir()
    extraction = subprocess.run(["tar", "-xf", "-", "-C", str(package)], input=archive.stdout,
                                env=env, cwd=tmp_path, capture_output=True, timeout=30)
    assert extraction.returncode == 0, "package extraction failed"
    for relative, data in blobs.items():
        assert (package / relative).read_bytes() == data, f"package blob mismatch: {relative}"
    print(f"source=committed-head commit={sha} " +
          " ".join(f"{path}_sha256={digest(data)}" for path, data in blobs.items()))
    return package


def suite(node, env, path, tmp_path):
    done = run([node, "--experimental-vm-modules", "--test", "--test-concurrency=1", str(path)],
               env=env, cwd=tmp_path, timeout=840)
    output = (done.stdout + done.stderr).decode("utf-8", errors="replace")
    print(output, end="")
    assert done.returncode == 0, f"{path.name} exited {done.returncode}\n{output}"
    assert not (Path(env["HOME"]) / ".local").exists(), f"{path.name} wrote its caller's state folder"


def test_callback_contract(tmp_path):
    node, env = prerequisites(tmp_path)
    print(f"source=working-tree adapter_sha256={digest((ROOT / A).read_bytes())} engine_sha256={digest((ROOT / E).read_bytes())}")
    suite(node, env, ROOT / "plugins/rails/tests/omp-destructive-command-guard.test.mjs", tmp_path)


def test_relocated_package(tmp_path):
    node, env = prerequisites(tmp_path)
    package = committed_package(tmp_path, env)
    suite(node, env, package / "plugins/rails/tests/omp-destructive-command-guard-package.test.mjs", tmp_path)
