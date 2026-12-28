"""The rails plugin's destructive-command guard suites, run under pytest.

Each shell suite runs as ``/bin/bash <suite>`` with only a fresh HOME under
pytest's temporary folder, ``LC_ALL=C`` and the job's PATH in its
environment, and a 600-second timeout. A suite passes when it exits 0, prints
at least one ``PASS`` line and no line that starts with ``FAIL``, and writes
no state folder below that HOME (the guard's default log goes there unless the
suite moves it). The suite
list is pinned here, so a suite that is deleted or renamed fails instead of
vanishing.

When a suite fails, the message also names the host's stat (the first line
of its --version answer, or that it rejects the flag), because the guard's
registry and identity checks depend on which stat the host has.

The plugin's manifest and hooks file, which now also carry the git guard,
are checked in test_rails_manifest.py.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
PLUGIN = TESTS.parent
SUITES = [
    "destructive-command-guard.test.sh",
    "destructive-command-guard-carriers.test.sh",
    "destructive-command-guard-cleanup-worktree.test.sh",
    "destructive-command-guard-cleanup-home-repo.test.sh",
    "destructive-command-guard-compound.test.sh",
    "destructive-command-guard-dependencies.test.sh",
    "destructive-command-guard-dormant.test.sh",
    "destructive-command-guard-git-forms.test.sh",
    "destructive-command-guard-home-spelling.test.sh",
    "destructive-command-guard-lane-remove.test.sh",
    "destructive-command-guard-linked-worktree.test.sh",
    "destructive-command-guard-merged-remove.test.sh",
    "destructive-command-guard-never-allow.test.sh",
    "destructive-command-guard-pins.test.sh",
    "destructive-command-guard-reasons.test.sh",
    "destructive-command-guard-redirect.test.sh",
    "destructive-command-guard-rm-roots.test.sh",
    "destructive-command-guard-scope.test.sh",
    "destructive-command-guard-unavailable-temp.test.sh",
    "destructive-command-guard-workspace-cwd.test.sh",
    "destructive-command-guard-wrappers.test.sh",
]


def host_stat_banner():
    """The host stat's --version answer, for a failing suite's message."""
    for path in ("/usr/bin/stat", "/bin/stat"):
        if os.access(path, os.X_OK) and not os.path.isdir(path):
            done = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=30)
            first = (done.stdout.splitlines() or [""])[0]
            return f"{path} --version exits {done.returncode}: {first!r}"
    return "no /usr/bin/stat or /bin/stat"


def test_the_suite_list_is_exactly_the_suites_on_disk():
    found = sorted(path.name for path in TESTS.glob("destructive-command-guard*.test.sh"))
    assert found == sorted(SUITES)


@pytest.mark.parametrize("suite", SUITES)
def test_suite_passes(suite, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "LC_ALL": "C", "PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    done = subprocess.run(["/bin/bash", str(TESTS / suite)], cwd=tmp_path, env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, timeout=600)
    lines = done.stdout.splitlines()
    failed = [line for line in lines if line.startswith("FAIL")]
    passed = [line for line in lines if line.startswith("PASS")]
    tail = "\n".join(lines[-40:])
    assert done.returncode == 0, f"{suite} exited {done.returncode} (host stat: {host_stat_banner()})\n{tail}"
    assert not failed, f"host stat: {host_stat_banner()}\n" + "\n".join(failed[:40])
    assert passed, f"{suite} printed no PASS line\n{tail}"
    assert not (home / ".local").exists(), f"{suite} wrote its caller's state folder"
