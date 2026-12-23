"""The sweep's ``close`` against the real destructive-command guard.

Repository-only: the sweep's own tests are vendored to places that do not hold
the guard, so they use a stub. The guard here is a copy of the shipped file
with its temp roots emptied, since every fixture lives in a temp folder.
"""
from __future__ import annotations

import re

import pytest

from test_worktree_sweep import (  # noqa: F401 (the fixtures are used by name)
    FILES_CHANGED, ROOT, cleanup_case, closing, run_git, unrecorded,
)

GUARD = ROOT / "plugins" / "rails" / "hooks" / "destructive-command-guard.sh"
DENIED = "cleanup guard deny: unsafe_worktree_remove"


def use_real_guard(c):
    text, found = re.subn(r"(?m)^TEMP_ROOTS=.*$", "TEMP_ROOTS=()", GUARD.read_text(encoding="utf-8"))
    assert found == 1, "the guard has no single TEMP_ROOTS line to empty"
    c.guard.write_text(text, encoding="utf-8")
    c.guard.chmod(0o644)
    return c


@pytest.fixture
def guarded(closing):  # noqa: F811
    return use_real_guard(closing)


def test_the_real_guard_accepts_a_closed_rows_recorded_tree(guarded):
    guarded.assert_removed()
    assert run_git(guarded.repo, "rev-parse", "--verify", "refs/heads/row-one")


def test_the_callers_registry_does_not_reach_the_real_guard(guarded):
    c = guarded
    registry = c.case["registry"]
    registry.parent.mkdir(mode=0o700)
    registry.write_text(
        "repo\tpath\tkind\tseat\trow\tcreated_at\n"
        f"{c.repo}\t{c.tree}\tworktree\tanother-seat\tROW1\t2026-10-01T00:00:00Z\n", encoding="utf-8")
    registry.chmod(0o600)
    c.patch.setenv("CLEANUP_ITEMS_REGISTRY", str(registry))
    c.patch.setenv("CLEANUP_SEAT", "a-third-seat")
    c.assert_removed()


def test_a_record_made_through_a_linked_tree_still_passes_the_real_guard(unrecorded):  # noqa: F811
    c = use_real_guard(unrecorded)
    assert c.record(repo=c.case["worktree"])[0] == 0
    c.assert_removed()


@pytest.mark.parametrize("form", ["untracked", "modified", "ignored"])
def test_the_real_guard_keeps_a_tree_that_holds_anything_unsaved(guarded, form):
    c = guarded
    if form == "ignored":
        # Git alone would remove this one: only the guard keeps it.
        c.ignore("node_modules/")
        path = c.tree / "node_modules" / "package.json"
        path.parent.mkdir()
    else:
        path = c.tree / ("base.txt" if form == "modified" else "note.txt")
    path.write_text("unsaved\n", encoding="utf-8")
    c.assert_kept(DENIED)
    assert path.read_text(encoding="utf-8") == "unsaved\n"


def test_an_ignored_file_written_after_the_real_guard_accepts_is_kept(guarded):
    c = guarded
    c.ignore("draft.txt")
    draft, verdicts = c.tree / "draft.txt", []
    asked = c.sweep.close_guard_reason

    def asking(*args):
        verdicts.append(asked(*args))
        draft.write_text("unsaved\n", encoding="utf-8")
        return verdicts[-1]

    c.patch.setattr(c.sweep, "close_guard_reason", asking)
    c.assert_kept(FILES_CHANGED)
    assert verdicts == [None]
    assert draft.read_text(encoding="utf-8") == "unsaved\n"
