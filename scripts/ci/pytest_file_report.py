"""A pytest plugin: one line per test file with its passed, failed, skipped and
not-run tests, printed at the end of the run.

    python3 -m pytest -p scripts.ci.pytest_file_report [options] SUITE...

Run from the repository root, which -m pytest puts on the import path. It is a
plugin, not a script that starts pytest, so the tests see the process they
always see: some of them read the program's name. It changes no outcome and no
exit code. The lines, in path order:

    file-report: system=Linux python=3.12.3 files=2
    file-report: passed=12 failed=0 skipped=3 not-run=0 skills/x/tests/test_a.py
    file-report: ABSENT skills/x/tests/test_b.py

A test counts once. It failed when any phase or subtest of it failed; else it
is skipped when any was skipped (an expected failure counts as skipped); else
it passed. A module that skips itself whole, or fails to import, is one skipped
or one failed test, with none passed. not-run counts tests pytest collected but
gave no outcome, such as a deselected one. ABSENT is a test_*.py or *_test.py
file under a SUITE that gave pytest no test at all.
"""
from __future__ import annotations

import os
import platform
from pathlib import Path

RANK = {"not-run": 0, "passed": 1, "skipped": 2, "failed": 3}


class FileReport:
    """Keeps the worst outcome of each test."""

    def __init__(self) -> None:
        self.outcomes: dict[str, str] = {}

    def record(self, nodeid: str, outcome: str) -> None:
        if RANK[outcome] >= RANK[self.outcomes.get(nodeid, "not-run")]:
            self.outcomes[nodeid] = outcome

    def pytest_itemcollected(self, item) -> None:
        self.record(item.nodeid, "not-run")

    def pytest_collectreport(self, report) -> None:
        if not report.passed:
            self.record(report.nodeid, report.outcome)

    def pytest_runtest_logreport(self, report) -> None:
        # A passed setup or teardown is not a passed test.
        if report.when == "call" or not report.passed:
            self.record(report.nodeid, report.outcome)

    def pytest_terminal_summary(self, terminalreporter, config) -> None:
        start = config.invocation_params.dir
        files: dict[str, dict[str, int]] = {}
        for nodeid, outcome in self.outcomes.items():
            # A test id starts with its file's path from pytest's root folder.
            path = relative(config.rootpath / nodeid.split("::", 1)[0], start)
            files.setdefault(path, dict.fromkeys(RANK, 0))[outcome] += 1
        terminalreporter.ensure_newline()
        terminalreporter.write_line(f"file-report: system={platform.system()} "
                                    f"python={platform.python_version()} files={len(files)}")
        for path in sorted(expected_files(config.args, start) | set(files)):
            if path in files:
                counts = " ".join(f"{key}={files[path][key]}"
                                  for key in ("passed", "failed", "skipped", "not-run"))
                terminalreporter.write_line(f"file-report: {counts} {path}")
            else:
                terminalreporter.write_line(f"file-report: ABSENT {path}")


def relative(path: Path, start: Path) -> str:
    return Path(os.path.relpath(path, start)).as_posix()


def expected_files(suites: list[str], start: Path) -> set[str]:
    """Every test file the suites hold, as a path from the folder start."""
    found: set[Path] = set()
    for suite in suites:
        path = start / suite.split("::", 1)[0]
        if path.is_dir():
            found.update(path.rglob("test_*.py"), path.rglob("*_test.py"))
        else:
            found.add(path)
    return {relative(path, start) for path in found}


def pytest_configure(config) -> None:
    config.pluginmanager.register(FileReport(), "file-report")
