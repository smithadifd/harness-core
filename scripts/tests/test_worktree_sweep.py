from __future__ import annotations

import importlib.util
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
SWEEP = Path(os.environ.get("WORKTREE_SWEEP_TEST_SCRIPT", ROOT / "scripts" / "worktree-sweep.py"))
HEADER = "repo\tpath\tkind\tseat\trow\tcreated_at"


def run_git(path: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args], check=True, text=True, capture_output=True
    )
    return result.stdout.strip()


@pytest.fixture
def cleanup_case(tmp_path: Path):
    remote = tmp_path / "origin.git"
    repo = tmp_path / "repo"
    worktree = tmp_path / "feature"
    registry = tmp_path / "watch-seat" / "cleanup-items.tsv"
    bin_dir = tmp_path / "bin"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    subprocess.run(["git", "clone", "-q", str(remote), str(repo)], check=True)
    run_git(repo, "config", "user.name", "Fixture")
    run_git(repo, "config", "user.email", "fixture@example.invalid")
    (repo / "base.txt").write_text("base\n", encoding="utf-8")
    run_git(repo, "add", "base.txt")
    run_git(repo, "commit", "-q", "-m", "base")
    run_git(repo, "push", "-q", "origin", "main")
    run_git(repo, "worktree", "add", "-q", "-b", "feature", str(worktree), "origin/main")
    (worktree / "feature.txt").write_text("feature\n", encoding="utf-8")
    run_git(worktree, "add", "feature.txt")
    run_git(worktree, "commit", "-q", "-m", "feature")
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "state = 'view' if sys.argv[2]=='view' else sys.argv[sys.argv.index('--state') + 1]\n"
        "if os.environ.get('GH_FAIL') == '1': raise SystemExit(1)\n"
        "if os.environ.get('GH_MALFORMED') == state: print('{'); raise SystemExit(0)\n"
        "if sys.argv[1]=='repo': print(json.dumps({'nameWithOwner':'org/project'})); raise SystemExit\n"
        "if state == 'view':\n"
        "    assert sys.argv[3:6] == ['91','--repo','org/project']\n"
        "    print(os.environ['GH_VIEW']); raise SystemExit\n"
        "if state == 'open':\n"
        "    n = os.environ.get('GH_OPEN')\n"
        "    print(json.dumps([{'number': int(n)}] if n else []))\n"
        "else:\n"
        "    # One fixture PR (GH_MERGED*), listed only under its own state, as gh does.\n"
        "    n = os.environ.get('GH_MERGED')\n"
        "    oid = os.environ.get('GH_MERGED_HEAD')\n"
        "    pr_state = os.environ.get('GH_MERGED_STATE', 'MERGED')\n"
        "    branch = os.environ.get('GH_MERGED_BRANCH', 'feature')\n"
        "    fields = sys.argv[sys.argv.index('--json') + 1].split(',')\n"
        "    row = {'number': int(n) if n else 0, 'headRefOid': oid, 'headRefName': branch, 'state': pr_state}\n"
        "    # GH_MERGED_ANY_STATE=1 lists the PR under every query, whatever its state.\n"
        "    any_state = os.environ.get('GH_MERGED_ANY_STATE') == '1'\n"
        "    listed = bool(n) and (any_state or state in ('all', pr_state.lower()))\n"
        "    print(json.dumps([{k: row[k] for k in fields}] if listed else []))\n",
        encoding="utf-8",
    )
    gh.chmod(0o755)
    guard = bin_dir / "cleanup-guard"
    # Mirror destructive-command-guard.sh::trusted_cleanup_registry: its
    # CLEANUP_REGISTRY_BASENAME contract requires exactly cleanup-items.tsv.
    guard.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, shlex, stat, subprocess, sys, time\n"
        "payload=json.load(sys.stdin); command=payload['command']; words=shlex.split(command)\n"
        "log=os.environ.get('GUARD_LOG')\n"
        "if log: pathlib.Path(log).write_text(command + '\\n', encoding='utf-8')\n"
        "counter=os.environ.get('GUARD_CALL_COUNT'); count=0\n"
        "if counter:\n"
        "  counter_path=pathlib.Path(counter)\n"
        "  count=int(counter_path.read_text() or '0') + 1 if counter_path.exists() else 1\n"
        "  counter_path.write_text(str(count), encoding='utf-8')\n"
        "registry=pathlib.Path(os.environ['CLEANUP_ITEMS_REGISTRY'])\n"
        "seat=os.environ['CLEANUP_SEAT']; decision='allow'; reason='accepted'\n"
        "try:\n"
        "  trusted=(registry.name=='cleanup-items.tsv' and stat.S_IMODE(registry.stat().st_mode)==0o600 and stat.S_IMODE(registry.parent.stat().st_mode)==0o700)\n"
        "  rows=registry.read_text(encoding='utf-8').splitlines()[1:]\n"
        "  target=words[5]; repo=words[2]\n"
        "  owned=any(row.split('\\t')[:4]==[repo,target,'worktree',seat] for row in rows)\n"
        "except (OSError, IndexError): trusted=False; owned=False; target=''\n"
        "if words[:2] != ['git','-C'] or words[3:5] != ['worktree','remove'] or len(words)!=6 or '--force' in words: trusted=False\n"
        "allowed=os.environ.get('GUARD_ALLOWED_ROOT')\n"
        "outside=bool(allowed) and os.path.commonpath([os.path.realpath(target), os.path.realpath(allowed)]) != os.path.realpath(allowed)\n"
        "if os.environ.get('GUARD_DENY') == '1' or outside or not trusted or not owned:\n"
        "  decision='deny'; reason='unsafe_worktree_remove'\n"
        "elif subprocess.run(['git','-C',target,'status','--porcelain'],capture_output=True,text=True).stdout:\n"
        "  decision='deny'; reason='unsafe_worktree_remove'\n"
        "else:\n"
        "  cache=pathlib.Path(target)/'.pytest_cache'\n"
        "  if cache.exists() and any((p.name.lower() in {'head','refs','objects'}) for p in cache.rglob('*')):\n"
        "    decision='deny'; reason='unsafe_worktree_remove'\n"
        "if counter and count == int(os.environ.get('GUARD_SLEEP_CALL', '2')):\n"
        "  pathlib.Path(os.environ['GUARD_SLEEP_MARKER']).write_text('sleeping', encoding='utf-8')\n"
        "  release=os.environ.get('GUARD_SLEEP_RELEASE')\n"
        "  if release:\n"
        "    while not pathlib.Path(release).exists(): time.sleep(0.01)\n"
        "  else: time.sleep(float(os.environ['GUARD_SLEEP_SECONDS']))\n"
        "print(json.dumps({'decision':decision,'reason':reason}))\n",
        encoding="utf-8",
    )
    guard.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        CLEANUP_GUARD=str(guard),
        GUARD_LOG=str(tmp_path / "guard.log"),
    )
    return {
        "remote": remote.resolve(),
        "repo": repo.resolve(),
        "worktree": worktree.resolve(),
        "registry": registry.resolve(),
        "guard": guard.resolve(),
        "guard_log": tmp_path / "guard.log",
        "env": env,
        "tmp": tmp_path,
    }


def invoke(case, *args: str, env: dict[str, str] | None = None):
    return subprocess.run(
        [sys.executable, str(SWEEP), *args], text=True, capture_output=True, check=False,
        env=env or case["env"],
    )


def register(case, *, repo: Path | None = None, path: Path | None = None):
    return invoke(
        case, "register", "--registry", str(case["registry"]),
        "--repo", str(repo or case["repo"]), "--path", str(path or case["worktree"]),
        "--kind", "worktree", "--seat", "seat", "--row", "ROW",
    )


def adopt(
    case, *, repo: Path | None = None, path: Path | None = None,
    env: dict[str, str] | None = None,
):
    return invoke(
        case, "register", "--adopt-legacy", "--registry", str(case["registry"]),
        "--repo", str(repo or case["repo"]), "--path", str(path or case["worktree"]),
        "--kind", "worktree", "--seat", "seat", "--row", "ROW", env=env,
    )


def registry_rows(case) -> list[list[str]]:
    if not case["registry"].exists():
        return []
    lines = case["registry"].read_text(encoding="utf-8").splitlines()
    assert lines[0] == HEADER
    return [line.split("\t") for line in lines[1:]]


def plan(case, *, env: dict[str, str] | None = None):
    return invoke(
        case, "plan", "--registry", str(case["registry"]), "--row", "ROW", env=env,
    )


def pushed(case) -> None:
    run_git(case["worktree"], "push", "-q", "-u", "origin", "feature")


def test_adopt_legacy_accepts_a_clean_branch_merged_into_origin_main(cleanup_case):
    case = cleanup_case
    run_git(case["repo"], "merge", "-q", "--ff-only", "feature")
    run_git(case["repo"], "push", "-q", "origin", "main")

    result = adopt(case)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"adopted {case['worktree']}\n"
    assert [row[:5] for row in registry_rows(case)] == [[
        str(case["repo"]), str(case["worktree"]), "worktree", "seat", "ROW"
    ]]
    assert "--force" not in case["guard_log"].read_text(encoding="utf-8")


def test_adopt_legacy_accepts_a_squash_merged_branch_without_upstream(cleanup_case):
    case = cleanup_case
    env = case["env"].copy()
    env.update(
        GH_MERGED="91",
        GH_MERGED_HEAD=run_git(case["worktree"], "rev-parse", "HEAD"),
    )

    result = adopt(case, env=env)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"adopted {case['worktree']}\n"
    assert len(registry_rows(case)) == 1


def test_adopt_legacy_accepts_a_pushed_branch_without_origin_main(cleanup_case):
    case = cleanup_case
    pushed(case)
    run_git(case["repo"], "update-ref", "-d", "refs/remotes/origin/main")

    result = adopt(case)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"adopted {case['worktree']}\n"
    assert len(registry_rows(case)) == 1


def test_adopt_legacy_accepts_a_clean_pushed_branch_and_is_idempotent(cleanup_case):
    case = cleanup_case
    pushed(case)

    first = adopt(case)
    second = adopt(case)

    assert first.stdout == f"adopted {case['worktree']}\n"
    assert second.stdout == f"adopted {case['worktree']}: already registered\n"
    assert len(registry_rows(case)) == 1


def test_concurrent_adopters_register_the_same_worktree_once(cleanup_case):
    case = cleanup_case
    pushed(case)
    marker = case["tmp"] / "first-adopter-in-guard"
    release = case["tmp"] / "release-first-adopter"
    env = case["env"].copy()
    env.update(
        GUARD_CALL_COUNT=str(case["tmp"] / "guard-count"),
        GUARD_SLEEP_CALL="1",
        GUARD_SLEEP_MARKER=str(marker),
        GUARD_SLEEP_RELEASE=str(release),
    )
    command = [
        sys.executable, str(SWEEP), "register", "--adopt-legacy",
        "--registry", str(case["registry"]),
        "--repo", str(case["repo"]),
        "--path", str(case["worktree"]),
        "--kind", "worktree", "--seat", "seat", "--row", "ROW",
    ]
    first = subprocess.Popen(
        command, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    deadline = time.monotonic() + 3
    while not marker.exists() and first.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists(), "the first adopter must be held inside the guard"

    try:
        second = subprocess.run(
            command, text=True, capture_output=True, check=False, env=env, timeout=3,
        )
    finally:
        release.write_text("released\n", encoding="utf-8")
    first_stdout, first_stderr = first.communicate(timeout=3)

    assert first.returncode == 0, first_stderr
    assert second.returncode == 0, second.stderr
    outputs = [first_stdout, second.stdout]
    assert outputs.count(f"adopted {case['worktree']}\n") == 1, outputs
    assert outputs.count(
        f"adopted {case['worktree']}: already registered\n"
    ) == 1, outputs
    assert [row[1] for row in registry_rows(case)] == [str(case["worktree"])]


def test_adopt_legacy_refuses_an_open_pr(cleanup_case):
    case = cleanup_case
    pushed(case)
    env = case["env"].copy()
    env["GH_OPEN"] = "42"

    result = adopt(case, env=env)

    assert result.stdout == f"refused {case['worktree']}: open PR #42\n"
    assert not case["registry"].exists()


def test_adopt_legacy_refuses_a_local_upstream_that_was_never_pushed(cleanup_case):
    case = cleanup_case
    run_git(case["worktree"], "branch", "local-upstream", "HEAD")
    run_git(
        case["worktree"],
        "branch", "--set-upstream-to", "local-upstream", "feature",
    )

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: unpushed commits\n"
    assert not case["registry"].exists()


def test_adopt_legacy_refuses_a_dirty_worktree_by_name(cleanup_case):
    case = cleanup_case
    pushed(case)
    (case["worktree"] / "feature.txt").write_text("changed\n", encoding="utf-8")

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: dirty worktree\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_an_untracked_file_by_name(cleanup_case):
    case = cleanup_case
    pushed(case)
    (case["worktree"] / "untracked.txt").write_text("new\n", encoding="utf-8")

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: dirty worktree\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_an_unmerged_unpushed_branch_by_name(cleanup_case):
    case = cleanup_case

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: unpushed commits\n"
    assert registry_rows(case) == []


def update_branch_and_squash_merge(case, *, fetch_final_head: bool) -> str:
    """Push feature, update-branch it on the remote, squash-merge it, delete it.

    Mirrors a GitHub PR that was update-branched (a merge commit on top of the
    seat's head) and then squash-merged with its branch deleted. The final head
    stays reachable on the remote as refs/pull/91/head, as on GitHub. Returns
    that final head; the worktree's HEAD is its strict ancestor.
    """
    pushed(case)
    remote, other = case["remote"], case["tmp"] / "other"
    run_git(remote, "config", "uploadpack.allowReachableSHA1InWant", "true")
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
    run_git(other, "config", "user.name", "Fixture")
    run_git(other, "config", "user.email", "fixture@example.invalid")
    (other / "main.txt").write_text("main moves\n", encoding="utf-8")
    run_git(other, "add", "main.txt")
    run_git(other, "commit", "-q", "-m", "main moves")
    run_git(other, "push", "-q", "origin", "main")
    run_git(other, "checkout", "-q", "-b", "feature", "origin/feature")
    run_git(other, "merge", "-q", "--no-ff", "-m", "update branch", "origin/main")
    run_git(other, "push", "-q", "origin", "feature")
    final_head = run_git(other, "rev-parse", "HEAD")
    if fetch_final_head:
        run_git(case["repo"], "fetch", "-q", "origin")
    run_git(other, "checkout", "-q", "main")
    run_git(other, "merge", "-q", "--squash", "feature")
    run_git(other, "commit", "-q", "-m", "feature (#91)")
    run_git(other, "push", "-q", "origin", "main")
    run_git(remote, "update-ref", "refs/pull/91/head", final_head)
    run_git(other, "push", "-q", "origin", "--delete", "feature")
    run_git(case["repo"], "fetch", "-q", "--prune", "origin")
    head = run_git(case["worktree"], "rev-parse", "HEAD")
    assert head != final_head
    subprocess.run(
        ["git", "-C", str(case["repo"]), "merge-base", "--is-ancestor", head, final_head],
        capture_output=True, check=fetch_final_head,
    )
    upstream = subprocess.run(
        ["git", "-C", str(case["worktree"]), "rev-parse", "--verify", "@{upstream}"],
        capture_output=True, check=False,
    )
    assert upstream.returncode != 0, "the upstream branch must be gone"
    return final_head


def merged_env(case, final_head: str, **extra: str) -> dict[str, str]:
    env = case["env"].copy()
    env.update(GH_MERGED="91", GH_MERGED_HEAD=final_head, **extra)
    return env


def has_commit(path: Path, oid: str) -> bool:
    return subprocess.run(
        ["git", "-C", str(path), "cat-file", "-e", f"{oid}^{{commit}}"],
        capture_output=True, check=False,
    ).returncode == 0


def test_adopt_legacy_accepts_an_ancestor_of_a_merged_prs_final_head(cleanup_case):
    case = cleanup_case
    final_head = update_branch_and_squash_merge(case, fetch_final_head=True)

    result = adopt(case, env=merged_env(case, final_head))

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"adopted {case['worktree']}\n"
    assert [row[:5] for row in registry_rows(case)] == [[
        str(case["repo"]), str(case["worktree"]), "worktree", "seat", "ROW"
    ]]


def test_adopt_legacy_fetches_a_merged_prs_final_head_it_does_not_have(cleanup_case):
    case = cleanup_case
    final_head = update_branch_and_squash_merge(case, fetch_final_head=False)
    assert not has_commit(case["repo"], final_head)

    result = adopt(case, env=merged_env(case, final_head))

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"adopted {case['worktree']}\n"
    assert has_commit(case["repo"], final_head)
    assert run_git(case["repo"], "for-each-ref", "--contains", final_head) == ""


def test_adopt_legacy_refuses_when_the_merged_prs_head_cannot_be_read(cleanup_case):
    case = cleanup_case
    update_branch_and_squash_merge(case, fetch_final_head=False)

    result = adopt(case, env=merged_env(case, "f" * 40))

    assert result.stdout == f"refused {case['worktree']}: merged PR head unavailable\n"
    assert registry_rows(case) == []


@pytest.mark.parametrize("pr_state", ["CLOSED", "OPEN"])
def test_adopt_legacy_does_not_count_a_pr_that_was_not_merged(cleanup_case, pr_state):
    case = cleanup_case
    final_head = update_branch_and_squash_merge(case, fetch_final_head=True)
    # The merged query itself returns the row, so the state check is what refuses it.
    env = merged_env(
        case, final_head, GH_MERGED_STATE=pr_state, GH_MERGED_ANY_STATE="1"
    )

    result = adopt(case, env=env)

    reason = "open PR #91" if pr_state == "OPEN" else "abandonment_missing"
    assert result.stdout == f"refused {case['worktree']}: {reason}\n"
    assert registry_rows(case) == []


def test_adopt_legacy_does_not_count_a_merged_pr_of_another_branch(cleanup_case):
    case = cleanup_case
    final_head = update_branch_and_squash_merge(case, fetch_final_head=True)

    result = adopt(case, env=merged_env(case, final_head, GH_MERGED_BRANCH="other"))

    assert result.stdout == f"refused {case['worktree']}: gh unavailable\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_a_gh_failure_on_a_merged_ancestor(cleanup_case):
    case = cleanup_case
    final_head = update_branch_and_squash_merge(case, fetch_final_head=True)

    result = adopt(case, env=merged_env(case, final_head, GH_FAIL="1"))

    assert result.stdout == f"refused {case['worktree']}: gh unavailable\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_a_dirty_merged_ancestor(cleanup_case):
    case = cleanup_case
    final_head = update_branch_and_squash_merge(case, fetch_final_head=True)
    (case["worktree"] / "feature.txt").write_text("changed\n", encoding="utf-8")

    result = adopt(case, env=merged_env(case, final_head))

    assert result.stdout == f"refused {case['worktree']}: dirty worktree\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_a_local_only_commit_as_owner_policy(cleanup_case):
    case = cleanup_case
    final_head = update_branch_and_squash_merge(case, fetch_final_head=True)
    (case["worktree"] / "local.txt").write_text("local only\n", encoding="utf-8")
    run_git(case["worktree"], "add", "local.txt")
    run_git(case["worktree"], "commit", "-q", "-m", "local only")

    result = adopt(case, env=merged_env(case, final_head))

    assert result.stdout == f"refused {case['worktree']}: unpushed commits\n"
    assert registry_rows(case) == []


def default_branch_case(case, default: str) -> None:
    """Land feature on the remote's default branch, move it on, drop the upstream."""
    run_git(case["worktree"], "push", "-q", "origin", f"feature:{default}")
    if default != "main":
        run_git(case["remote"], "symbolic-ref", "HEAD", f"refs/heads/{default}")
    run_git(case["repo"], "fetch", "-q", "origin")
    run_git(case["repo"], "checkout", "-q", "-B", "later", f"origin/{default}")
    (case["repo"] / "later.txt").write_text("later\n", encoding="utf-8")
    run_git(case["repo"], "add", "later.txt")
    run_git(case["repo"], "commit", "-q", "-m", "later")
    run_git(case["repo"], "push", "-q", "origin", f"later:{default}")
    run_git(case["repo"], "fetch", "-q", "origin")
    run_git(case["worktree"], "branch", "--unset-upstream")


@pytest.mark.parametrize("default", ["main", "trunk"])
def test_adopt_legacy_accepts_a_head_on_the_default_branch_without_upstream(
    cleanup_case, default
):
    case = cleanup_case
    default_branch_case(case, default)
    head = run_git(case["worktree"], "rev-parse", "HEAD")
    assert head != run_git(case["repo"], "rev-parse", f"origin/{default}")

    result = adopt(case)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"adopted {case['worktree']}\n"
    assert len(registry_rows(case)) == 1


def test_adoption_plan_and_prepare_share_push_policy(cleanup_case, monkeypatch, capsys):
    case = cleanup_case
    default_branch_case(case, "trunk")
    # HEAD is on origin/trunk only; the remote's default is main again.
    run_git(case["remote"], "symbolic-ref", "HEAD", "refs/heads/main")

    result = adopt(case)

    assert result.stdout.startswith("adopted ")
    assert plan(case).stdout.startswith("git -C ")
    owner = Owner(case, monkeypatch, capsys)
    owner.bind()
    owner.event()
    owner.prepare()


def push_from_another_clone(case, *, orphan: bool) -> str:
    """Move the remote's main without this clone fetching; return the new tip."""
    other = case["tmp"] / "other-pusher"
    subprocess.run(["git", "clone", "-q", str(case["remote"]), str(other)], check=True)
    run_git(other, "config", "user.name", "Fixture")
    run_git(other, "config", "user.email", "fixture@example.invalid")
    if orphan:
        run_git(other, "checkout", "-q", "--orphan", "rewritten")
        run_git(other, "rm", "-rq", "--cached", ".")
    (other / "moved.txt").write_text("moved\n", encoding="utf-8")
    run_git(other, "add", "moved.txt")
    run_git(other, "commit", "-q", "-m", "rewritten" if orphan else "moved on")
    run_git(other, "push", "-q", "--force", "origin", "HEAD:main")
    return run_git(other, "rev-parse", "HEAD")


def test_adopt_legacy_refuses_a_head_dropped_from_a_rewritten_default_branch(
    cleanup_case,
):
    case = cleanup_case
    default_branch_case(case, "main")
    stale = run_git(case["repo"], "rev-parse", "refs/remotes/origin/main")
    tip = push_from_another_clone(case, orphan=True)
    # This clone has not fetched: its tracking ref still holds HEAD.
    assert run_git(case["repo"], "rev-parse", "refs/remotes/origin/main") == stale
    head = run_git(case["worktree"], "rev-parse", "HEAD")
    run_git(case["repo"], "merge-base", "--is-ancestor", head, stale)

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: unpushed commits\n"
    assert registry_rows(case) == []
    assert has_commit(case["repo"], tip)


def test_adopt_legacy_fetches_the_live_default_tip_it_does_not_have(cleanup_case):
    case = cleanup_case
    default_branch_case(case, "main")
    tip = push_from_another_clone(case, orphan=False)
    assert not has_commit(case["repo"], tip)

    result = adopt(case)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"adopted {case['worktree']}\n"
    assert has_commit(case["repo"], tip)
    assert run_git(case["repo"], "for-each-ref", "--contains", tip) == ""


def test_adopt_legacy_refuses_when_the_remote_cannot_be_read(cleanup_case):
    case = cleanup_case
    default_branch_case(case, "main")
    run_git(case["repo"], "remote", "set-url", "origin", str(case["tmp"] / "missing.git"))

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: remote unavailable\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_the_main_worktree_by_name(cleanup_case):
    case = cleanup_case

    result = adopt(case, path=case["repo"])

    assert result.stdout == f"refused {case['repo']}: main worktree\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_a_detached_worktree_by_name(cleanup_case):
    case = cleanup_case
    pushed(case)
    run_git(case["worktree"], "checkout", "-q", "--detach")

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: detached or missing branch\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_a_tree_outside_guard_allowed_roots(cleanup_case):
    case = cleanup_case
    pushed(case)
    env = case["env"].copy()
    env["GUARD_ALLOWED_ROOT"] = str(case["tmp"] / "allowed")

    result = adopt(case, env=env)

    assert result.stdout == (
        f"refused {case['worktree']}: cleanup guard deny: unsafe_worktree_remove\n"
    )
    assert registry_rows(case) == []
    assert not case["registry"].exists()
    assert list(case["registry"].parent.iterdir()) == []


def test_adopt_legacy_refuses_if_the_worktree_becomes_dirty_during_guard(cleanup_case):
    case = cleanup_case
    pushed(case)
    marker = case["tmp"] / "guard-snapshotted-clean-tree"
    env = case["env"].copy()
    env.update(
        GUARD_CALL_COUNT=str(case["tmp"] / "guard-count"),
        GUARD_SLEEP_CALL="1",
        GUARD_SLEEP_MARKER=str(marker),
        GUARD_SLEEP_SECONDS="1",
    )
    process = subprocess.Popen(
        [
            sys.executable, str(SWEEP), "register", "--adopt-legacy",
            "--registry", str(case["registry"]),
            "--repo", str(case["repo"]),
            "--path", str(case["worktree"]),
            "--kind", "worktree", "--seat", "seat", "--row", "ROW",
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    deadline = time.monotonic() + 3
    while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists(), "the guard must snapshot the clean tree before the mutation"
    (case["worktree"] / "dirty-during-guard.txt").write_text(
        "dirty\n", encoding="utf-8"
    )

    stdout, stderr = process.communicate(timeout=3)

    assert process.returncode == 0, stderr
    assert stdout == f"refused {case['worktree']}: dirty worktree\n"
    assert not case["registry"].exists()


def creation(c, verb="create", branch="build", seat="seat", path=None):
    args = [verb, "--registry", str(c["registry"])]
    if verb != "validate-state":
        args += ["--repo", str(c["repo"]), "--path", str(path or c["repo"].parent / branch),
                 "--seat", seat, "--row", "ROW"]
    if verb == "create":
        args += ["--branch", branch, "--new-branch", "main"]
    return args


def births(c):
    return c["registry"].with_name("cleanup-creations.jsonl")


def events(c):
    return [json.loads(line) for line in births(c).read_text().splitlines()]


def registration(result, created=False, provenance="created"):
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("cleanup_registration: ")
    data = json.loads(result.stdout.split(": ", 1)[1])
    assert data == dict(version=1, attempt=data["attempt"], claim=data["claim"],
                        created_this_call=created, provenance=provenance)
    return data


def pause_add(c):
    marker, release = c["tmp"] / "entered", c["tmp"] / "release"
    wrapper = c["tmp"] / "bin/git"
    wrapper.write_text(f"""#!{sys.executable}
import os, sys, time, pathlib
if 'worktree' in sys.argv and 'add' in sys.argv:
    pathlib.Path({str(marker)!r}).touch()
    for _ in range(1500):
        if pathlib.Path({str(release)!r}).exists(): break
        time.sleep(.01)
    else: sys.exit(1)
os.execv({shutil.which('git')!r}, sys.argv)
""")
    wrapper.chmod(0o700)
    child = subprocess.Popen([sys.executable, str(SWEEP), *creation(c)], env=c["env"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for _ in range(500):
        if marker.exists():
            return child, release
        assert child.poll() is None, child.communicate()
        time.sleep(.01)
    pytest.fail("add never entered")


def pending_add(c, monkeypatch, *, checkout=True):
    s = load_sweep()
    with monkeypatch.context() as m:
        if checkout:
            m.setattr(s, "live_identity", lambda row: (_ for _ in ()).throw(OSError("stop")))
        else:
            m.setattr(s, "run_add", lambda *args: False)
        assert s.main(creation(c)) == 2
    assert not registry_rows(c)
    return c["repo"].parent / "build"


@pytest.mark.parametrize("case", ["match", "owner", "branch", "head", "guard"])
def test_adopt_interrupted_add(cleanup_case, monkeypatch, case):
    c = cleanup_case
    tree = pending_add(c, monkeypatch)
    before = births(c).read_bytes()
    if case == "branch":
        run_git(tree, "branch", "-m", "different")
    if case == "head":
        run_git(tree, "commit", "--allow-empty", "-m", "changed")
        run_git(tree, "push", "-u", "origin", "build")
    if case == "guard":
        c["env"]["GUARD_DENY"] = "1"
    args = creation(c, "verify-registration", seat="foreign" if case == "owner" else "seat")
    result = invoke(c, "register", "--adopt-legacy", "--kind", "worktree", *args[1:])
    if case == "match":
        assert result.stdout.startswith("adopted "), "matching intent not adopted"
        data = registration(invoke(c, *args), provenance="observed-legacy")
        assert registry_rows(c) == [data["claim"]] and births(c).read_bytes().startswith(before)
    else:
        assert not registry_rows(c) and before == births(c).read_bytes(), f"adopted despite {case}"
        assert tree.exists()


@pytest.mark.parametrize("case", ["absent", "registered", "foreign", "ancestor"])
def test_abandon_interrupted_add(cleanup_case, monkeypatch, case):
    c = cleanup_case
    tree = pending_add(c, monkeypatch, checkout=case == "registered")
    if case == "registered":
        tree.rename(tree.with_name("saved"))
    if case == "ancestor":
        entries = events(c)
        for entry in entries:
            entry["destination"]["ancestor"]["inode"] += 1
        births(c).write_text("".join(json.dumps(e) + "\n" for e in entries))
    before = births(c).read_bytes()
    args = creation(c, "verify-registration", seat="foreign" if case == "foreign" else "seat")
    result = invoke(c, "register", "--adopt-legacy", "--kind", "worktree", *args[1:])
    assert not registry_rows(c) and not tree.exists()
    if case != "absent":
        assert births(c).read_bytes() == before, f"abandoned despite {case}"
        return
    assert result.stdout.startswith("abandoned "), "absent intent not abandoned"
    target = seat_registry_file(tree.parent, "next")
    assert run_transfer(tree.parent, pred="seat", succ="next").returncode == 0
    assert not births(dict(c, registry=target)).exists(), "abandoned attempt carried"
    registration(invoke(c, *creation(c)), True)


@pytest.mark.parametrize("case", ["corrected", "foreign", "changed"])
def test_correct_failed_add(cleanup_case, case):
    c = cleanup_case
    run_git(c["repo"], "branch", "build")
    assert invoke(c, *creation(c)).returncode == 2
    assert events(c)[-1]["reason"] == "git_add_failed"
    if case == "changed":
        common = c["repo"] / ".git"
        common.rename(c["repo"] / "saved")
        shutil.copytree(c["repo"] / "saved", common)
    before = births(c).read_bytes()
    result = invoke(c, *creation(c, seat="other" if case == "foreign" else "seat")[:-2])
    if case == "corrected":
        assert result.returncode == 0, "corrected add blocked"
        data = registration(result, True)
        assert registry_rows(c) == [data["claim"]] and births(c).read_bytes().startswith(before)
        assert not events(c)[-1]["request"]["new_branch"]
    else:
        assert result.returncode == 2 and births(c).read_bytes() == before, f"retried despite {case}"
        assert not (c["tmp"] / "build").exists()


@pytest.mark.parametrize("case", ["dirty", "head", "branch"])
def test_post_checkout_change(cleanup_case, case):
    c = cleanup_case
    hook = c["repo"] / ".git/hooks/post-checkout"
    hook.write_text("#!/bin/sh\n" + {"dirty": "touch unexpected", "head": "git commit --allow-empty -m changed",
                                     "branch": "git branch -m changed"}[case] + "\n")
    hook.chmod(0o700)
    result = invoke(c, *creation(c))
    assert result.returncode == 2 and "identity_changed" in result.stderr, f"accepted {case} hook"
    assert (c["tmp"] / "build").exists() and not registry_rows(c)


def test_git_add_closes_inheritable_lock(cleanup_case, monkeypatch):
    c, s = cleanup_case, load_sweep()
    lock = s.lock_registry

    def inheritable(fd, *args):
        lock(fd, *args)
        os.set_inheritable(fd, True)

    monkeypatch.setattr(s, "lock_registry", inheritable)
    wrapper = c["tmp"] / "bin/git"
    wrapper.write_text(f"""#!{sys.executable}
import os, sys
if 'add' in sys.argv:
    for fd in range(3, 1024):
        try:
            info = os.fstat(fd)
        except OSError:
            continue
        if os.path.samestat(info, os.stat({str(c['registry'])!r})):
            sys.exit(71)
os.execv({shutil.which('git')!r}, sys.argv)
""")
    wrapper.chmod(0o700)
    monkeypatch.setenv("PATH", c["env"]["PATH"])
    assert s.main(creation(c)) == 0, "Git inherited registry lock"


def test_creation_destination_rechecked(cleanup_case, monkeypatch):
    c, s = cleanup_case, load_sweep()
    persist = s.persist_intent

    def race(store, event):
        persist(store, event)
        Path(event["claim"][1]).mkdir()

    monkeypatch.setattr(s, "persist_intent", race)
    assert s.main(creation(c)) == 2, "occupied destination reached add"
    assert not run_git(c["repo"], "branch", "--list", "build")


def test_validate_unrelated_missing_claim(cleanup_case):
    c = cleanup_case
    registration(invoke(c, *creation(c)), True)
    c["registry"].write_text(HEADER + "\n")
    assert invoke(c, *creation(c, "validate-state")).returncode == 2, "orphan binding validated"


def test_reuse_checks_live_branch(cleanup_case):
    c = cleanup_case
    registration(invoke(c, *creation(c)), True)
    run_git(c["tmp"] / "build", "branch", "-m", "changed")
    assert invoke(c, *creation(c)).returncode == 2, "wrong branch reused"


def test_creation_backlink_alias(cleanup_case):
    c = cleanup_case
    registration(invoke(c, *creation(c)), True)
    alias = c["tmp"] / "alias"
    alias.symlink_to(c["tmp"] / "build")
    (c["repo"] / ".git/worktrees/build/gitdir").write_text(str(alias / ".git") + "\n")
    result = invoke(c, *creation(c, "verify-registration"))
    assert result.returncode == 2, "noncanonical backlink verified"


def test_backlink_race(cleanup_case, monkeypatch):
    c, sweep = cleanup_case, load_sweep()
    registration(invoke(c, *creation(c)), True)
    observe = sweep.generation_of

    def swap(*args):
        generation = observe(*args)
        pointer = Path(generation["admin"][0]) / "gitdir"
        pointer.write_text(str(c["worktree"] / ".git") + "\n")
        return generation

    monkeypatch.setattr(sweep, "generation_of", swap)
    assert sweep.main(creation(c, "verify-registration")) == 2, "backlink swap after inventory accepted"


def test_local_safety_rechecks_binding(cleanup_case):
    c, s = cleanup_case, load_sweep()
    registration(invoke(c, *creation(c)), True)
    with s.registration_store(str(c["registry"]), False) as store:
        row, = store.rows
        gitfile = Path(row[1]) / ".git"
        gitfile.rename(gitfile.with_name("saved"))
        gitfile.write_bytes(gitfile.with_name("saved").read_bytes())
        g = {"volume": {"root": row[1], "id": "fixture"}}
        assert s.local_safety_reason(store, row, g, {}, {}) == "identity_changed", "binding not rechecked"


def test_create_intent_is_durable_before_git(cleanup_case):
    c = cleanup_case
    child, release = pause_add(c)
    try:
        assert births(c).exists(), "missing pre-add intent"
        intent, = events(c)
        assert intent["event"] == "intent" and intent["identity"] is None
        assert not registry_rows(c) and not (c["tmp"] / "build").exists()
        assert not (c["repo"] / ".git/worktrees/build").exists()
        assert not run_git(c["repo"], "branch", "--list", "build")
    finally:
        release.touch()
        out, err = child.communicate(timeout=10)
    result = subprocess.CompletedProcess([], child.returncode, out, err)
    assert registration(result, True)["claim"] == intent["claim"]


@pytest.mark.parametrize("fault", ["intent-write", "intent-sync", "observation", "binding", "tsv", "sync"])
def test_create_bind_failure_never_succeeds(cleanup_case, monkeypatch, capsys, fault):
    c, s = cleanup_case, load_sweep()
    tree = c["tmp"] / "build"
    write, sync = os.write, os.fsync

    def fail_write(fd, data):
        if fault == "intent-write" and b'"event": "intent"' in data:
            return write(fd, data[:8])
        if (fault == "binding" and b'"event": "bound"' in data or
                fault == "tsv" and b"\tworktree\t" in data):
            raise OSError("write failed")
        return write(fd, data)

    def fail_sync(fd):
        target = births(c) if fault == "intent-sync" else c["registry"]
        if (fault in ("intent-sync", "sync") and target.exists()
                and os.path.samestat(target.stat(), os.fstat(fd)) and target.stat().st_size
                and (fault == "intent-sync" or tree.exists())):
            raise OSError("sync failed")
        sync(fd)

    with monkeypatch.context() as m:
        m.setattr(os, "write", fail_write)
        m.setattr(os, "fsync", fail_sync)
        if fault == "observation":
            m.setattr(s, "generation_of", lambda *a: (_ for _ in ()).throw(OSError("unknown")))
        assert s.main(creation(c)) == 2, "registration failure returned success"
        assert not capsys.readouterr().out
    if fault.startswith("intent"):
        assert not tree.exists() and not run_git(c["repo"], "branch", "--list", "build"), "add before durable intent"
    else:
        assert tree.is_dir() and events(c)[0]["event"] == "intent"
        retry = invoke(c, *creation(c))
        if fault == "observation":
            assert retry.returncode == 2 and "creation_unbound" in retry.stderr
        else:
            assert registration(retry)["attempt"] == events(c)[0]["attempt"]
            assert len(registry_rows(c)) == 1


@pytest.mark.parametrize("boundary", ["before", "added", "observed", "tsv", "bound", "committed"])
def test_creation_recovers_each_boundary(cleanup_case, boundary):
    c = cleanup_case
    pid = os.fork()
    if pid == 0:
        s = load_sweep()
        original, writer, publisher = s.run_add, s.write_image, s.publish_journal

        def add(*args):
            if boundary == "before":
                os._exit(71)
            result = original(*args)
            if boundary == "added":
                os._exit(71)
            return result

        def image(fd, before, after, name):
            writer(fd, before, after, name)
            if (boundary == "tsv" and b"\tworktree\t" in after or
                    boundary == "bound" and b'"event": "bound"' in after or
                    boundary == "observed" and b'"event": "observed"' in after
                    and b'"event": "bound"' not in after):
                os._exit(71)

        def publish(path, data):
            publisher(path, data)
            if boundary == "committed" and data["state"] == "committed":
                os._exit(71)

        s.run_add, s.write_image, s.publish_journal = add, image, publish
        os._exit(s.main(creation(c)))
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 71
    attempt = events(c)[0]["attempt"]
    if boundary == "observed":
        run_git(c["repo"], "commit", "--allow-empty", "-m", "advance base")
    retry = invoke(c, *creation(c))
    if boundary == "added":
        assert retry.returncode == 2 and "creation_unbound" in retry.stderr, "unobserved checkout acquired"
        assert not registry_rows(c)
    else:
        assert registration(retry, boundary == "before")["attempt"] == attempt
        assert registry_rows(c) == [events(c)[0]["claim"]]
        assert len(events(c)) == 3


@pytest.mark.parametrize("part", ["checkout", "admin", "common", "parent", "stale"])
def test_generation_swap_and_normal_commit(cleanup_case, part):
    c = cleanup_case
    tree = c["repo"].parent / "nested/build"
    tree.parent.mkdir()
    create = creation(c, path=tree)
    verify = creation(c, "verify-registration", path=tree)
    first = registration(invoke(c, *create), True)
    run_git(tree, "commit", "--allow-empty", "-m", "progress")
    assert registration(invoke(c, *verify))["attempt"] == first["attempt"]
    target = dict(checkout=tree, admin=Path(run_git(tree, "rev-parse", "--absolute-git-dir")),
                  common=c["repo"] / ".git", parent=tree.parent, stale=tree)[part]
    old = target.with_name("saved")
    target.rename(old)
    if part == "parent":
        target.mkdir()
        (old / tree.name).rename(tree)
    elif part != "stale":
        shutil.copytree(old, target)
    for args in (verify, create):
        assert invoke(c, *args).returncode == 2, "same-path replacement accepted"
    assert old.exists() and tree.exists() == (part != "stale")


def test_creation_rechecks_inventory_after_intent(cleanup_case, monkeypatch):
    c, s = cleanup_case, load_sweep()
    other = dict(c, registry=c["repo"].parent / "other/cleanup-items.tsv")
    persist = s.persist_intent
    tree = c["repo"].parent / "build"

    def contender(store, event):
        persist(store, event)
        if event["event"] == "intent":
            registration(invoke(other, *creation(other, branch="winner", path=tree)), True)
            tree.rename(tree.with_name("saved"))

    monkeypatch.setattr(s, "persist_intent", contender)
    monkeypatch.setattr(s, "run_add", lambda *args: pytest.fail("add despite competing admin"))
    assert s.main(creation(c)) == 2
    assert not registry_rows(c) and len(registry_rows(other)) == 1
    assert events(c)[0]["event"] == "intent"


@pytest.mark.parametrize("case", ["race", "busy", "replacement", "inventory"])
def test_creation_trust_and_concurrency(cleanup_case, monkeypatch, case):
    c, s = cleanup_case, load_sweep()
    if case == "inventory":
        original = s.report_git

        def missing(repo, *args, **kwargs):
            if args[:2] == ("worktree", "list"):
                return ""
            return original(repo, *args, **kwargs)

        monkeypatch.setattr(s, "report_git", missing)
        assert s.main(creation(c)) == 2
        assert not (c["tmp"] / "build").exists() and not births(c).exists()
        return
    child, release = pause_add(c)
    try:
        if case == "race":
            second = subprocess.Popen([sys.executable, str(SWEEP), *creation(c)], env=c["env"],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        elif case == "busy":
            child.kill()
            child.wait()
            s.LOCK_TIMEOUT_SECONDS = .05
            assert s.main(creation(c)) == 2
            assert not (c["tmp"] / "build").exists()
        else:
            registry = c["registry"]
            registry.rename(registry.with_suffix(".saved"))
            registry.write_text(HEADER + "\n")
            registry.chmod(0o600)
    finally:
        release.touch()
        out, err = child.communicate(timeout=10)
    if case == "replacement":
        assert child.returncode == 2 and not out, "replaced registry accepted"
        assert not registry_rows(c)
    elif case == "busy":
        assert invoke(c, *creation(c)).returncode == 2
    else:
        assert child.returncode == 0, err
        out, err = second.communicate(timeout=10)
        assert second.returncode == 0 and '"created_this_call": false' in out, err
        assert len(registry_rows(c)) == 1
        other = dict(c, registry=c["repo"].parent / "other/cleanup-items.tsv")
        assert invoke(c, *creation(other)).returncode == 2 and not registry_rows(other)


@pytest.mark.parametrize("bad", ["tsv", "duplicate-path", "json", "duplicate-key", "version",
                                 "extra", "transition", "mode", "symlink", "directory"])
def test_registration_corrupt_state(cleanup_case, bad):
    c = cleanup_case
    registration(invoke(c, *creation(c)), True)
    registry, log = c["registry"], births(c)
    if bad == "directory":
        registry.parent.chmod(0o755)
    elif bad == "mode":
        log.chmod(0o644)
    elif bad == "symlink":
        log.rename(log.with_suffix(".real"))
        log.symlink_to(log.with_suffix(".real"))
    elif bad in ("tsv", "duplicate-path"):
        with registry.open("a") as stream:
            stream.write("bad\n" if bad == "tsv" else registry.read_text().splitlines(True)[1])
    else:
        text = log.read_text()
        log.write_text({"json": text[:-1], "duplicate-key": text.replace("{", '{"version":1,', 1),
                        "version": text.replace('"version": 1', '"version": 2'),
                        "extra": text.replace("{", '{"extra":1,', 1),
                        "transition": text + text}[bad])
    for verb in ("validate-state", "create"):
        assert invoke(c, *creation(c, verb, branch="second")).returncode == 2, bad
    assert not (c["tmp"] / "second").exists()


@pytest.mark.parametrize("wrong", ["seat", "row", "repo", "kind", "missing", "pending"])
def test_verify_requires_exact_claim(cleanup_case, wrong):
    c = cleanup_case
    run_git(c["repo"], "branch", "build")
    registration(invoke(c, *creation(c)[:-2]), True)
    args = creation(c, "verify-registration")
    registry, log = c["registry"], births(c)
    if wrong in ("seat", "row", "repo"):
        args[args.index("--" + wrong) + 1] = str(c["worktree"]) if wrong == "repo" else "wrong"
    elif wrong == "pending":
        log.write_text(log.read_text().splitlines(True)[0])
    elif wrong == "kind":
        registry.write_text(registry.read_text().replace("\tworktree\t", "\tcopy\t"))
    else:
        registry.write_text(HEADER + "\n")
    snapshot = registry.read_bytes(), log.read_bytes()
    assert invoke(c, *args).returncode == 2, f"accepted wrong {wrong}"
    assert snapshot == (registry.read_bytes(), log.read_bytes())


@pytest.mark.parametrize("legacy", [register, adopt])
def test_registration_legacy_and_plan_compatibility(cleanup_case, legacy):
    c = cleanup_case
    pushed(c)
    assert legacy(c).returncode == 0
    assert events(c)[0]["event"] == "legacy-observed"
    before = births(c).read_bytes()
    args = creation(c, "verify-registration", path=c["worktree"])
    registration(invoke(c, *args), provenance="observed-legacy")
    assert births(c).read_bytes() == before
    assert register(c).returncode == 2
    assert invoke(c, *creation(c, "validate-state")).returncode == 0
    assert "worktree remove" in plan(c).stdout
    births(c).write_text(births(c).read_text().splitlines(True)[0])
    result = plan(c)
    assert "kept " in result.stdout and "worktree remove" not in result.stdout, "pending plan actionable"


def test_register_creates_the_guard_trusted_private_registry(cleanup_case):
    case = cleanup_case
    result = register(case)
    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(case["registry"].parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(case["registry"].stat().st_mode) == 0o600
    lines = case["registry"].read_text(encoding="utf-8").splitlines()
    assert lines[0] == HEADER
    assert lines[1].split("\t")[:5] == [
        str(case["repo"]), str(case["worktree"]), "worktree", "seat", "ROW"
    ]
    refused = invoke(
        case, "register", "--registry", str(case["registry"]),
        "--repo", str(case["repo"]), "--path", str(case["worktree"]),
        "--kind", "copy", "--seat", "seat", "--row", "ROW",
    )
    assert refused.returncode == 2


def test_clean_pushed_worktree_prints_exact_nonforce_guarded_line(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    result = plan(case)
    expected = f"git -C {case['repo']} worktree remove {case['worktree']}"
    assert result.returncode == 0
    assert result.stdout.splitlines() == [expected]
    assert case["guard_log"].read_text(encoding="utf-8").strip() == expected
    assert "--force" not in result.stdout


def test_each_decided_plan_line_is_flushed_before_a_later_guard_stalls(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0

    second = case["tmp"] / "feature-two"
    run_git(case["repo"], "worktree", "add", "-q", "-b", "feature-two", str(second), "origin/main")
    (second / "second.txt").write_text("second\n", encoding="utf-8")
    run_git(second, "add", "second.txt")
    run_git(second, "commit", "-q", "-m", "second")
    run_git(second, "push", "-q", "-u", "origin", "feature-two")
    assert register(case, path=second).returncode == 0

    marker = case["tmp"] / "second-guard-started"
    env = case["env"].copy()
    env.pop("PYTHONUNBUFFERED", None)
    env.update(
        GUARD_CALL_COUNT=str(case["tmp"] / "guard-count"),
        GUARD_SLEEP_MARKER=str(marker),
        GUARD_SLEEP_SECONDS="30",
    )
    process = subprocess.Popen(
        [
            sys.executable, str(SWEEP), "plan", "--registry", str(case["registry"]),
            "--row", "ROW",
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    deadline = time.monotonic() + 3
    while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert marker.exists(), "the second guard invocation must reach its sleep"
    plan_limit = 0.25
    try:
        process.communicate(timeout=plan_limit)
    except subprocess.TimeoutExpired:
        process.kill()
    stdout, stderr = process.communicate(timeout=2)

    expected = f"git -C {case['repo']} worktree remove {case['worktree']}"
    assert stdout.splitlines() == [expected], stderr


def test_dirty_worktree_is_kept_when_the_guard_denies(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    (case["worktree"] / "dirty.txt").write_text("dirty\n", encoding="utf-8")
    result = plan(case)
    assert result.stdout == f"kept {case['worktree']}: cleanup guard deny: unsafe_worktree_remove\n"
    assert "worktree remove" not in result.stdout


def test_unpushed_worktree_is_kept_before_the_guard_is_consulted(cleanup_case):
    case = cleanup_case
    assert register(case).returncode == 0
    result = plan(case)
    assert result.stdout == f"kept {case['worktree']}: unpushed commits\n"
    assert not case["guard_log"].exists()


def test_detached_head_is_kept_before_the_guard_is_consulted(cleanup_case):
    case = cleanup_case
    pushed(case)
    run_git(case["worktree"], "checkout", "-q", "--detach")
    assert register(case).returncode == 0

    result = plan(case)

    assert result.stdout == f"kept {case['worktree']}: detached HEAD\n"
    assert not case["guard_log"].exists()


def test_open_pr_keeps_even_a_pushed_worktree(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    env = case["env"].copy()
    env["GH_OPEN"] = "42"
    result = plan(case, env=env)
    assert result.stdout == f"kept {case['worktree']}: open PR #42\n"
    assert not case["guard_log"].exists()


def test_merged_pr_must_match_the_current_unpushed_head(cleanup_case):
    case = cleanup_case
    assert register(case).returncode == 0
    env = case["env"].copy()
    env.update(GH_MERGED="91", GH_MERGED_HEAD="0" * 40)
    kept = plan(case, env=env)
    assert kept.stdout == f"kept {case['worktree']}: merged PR head unavailable\n"
    env["GH_MERGED_HEAD"] = run_git(case["worktree"], "rev-parse", "HEAD")
    allowed = plan(case, env=env)
    assert allowed.stdout.startswith("git -C ")


def test_stub_guard_denial_never_prints_a_removal_line(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    env = case["env"].copy()
    env["GUARD_DENY"] = "1"
    result = plan(case, env=env)
    assert result.stdout == f"kept {case['worktree']}: cleanup guard deny: unsafe_worktree_remove\n"
    assert not any(line.startswith("git ") for line in result.stdout.splitlines())


def test_symlinked_repo_input_prints_canonical_paths(cleanup_case):
    case = cleanup_case
    pushed(case)
    repo_link = case["tmp"] / "repo-link"
    worktree_link = case["tmp"] / "worktree-link"
    repo_link.symlink_to(case["repo"], target_is_directory=True)
    worktree_link.symlink_to(case["worktree"], target_is_directory=True)
    assert register(case, repo=repo_link, path=worktree_link).returncode == 0
    result = plan(case)
    assert result.stdout == f"git -C {case['repo']} worktree remove {case['worktree']}\n"
    assert str(repo_link) not in result.stdout and str(worktree_link) not in result.stdout


def test_world_readable_registry_is_kept_by_the_guard(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    case["registry"].chmod(0o644)
    result = plan(case)
    assert result.stdout == f"kept {case['worktree']}: cleanup guard deny: unsafe_worktree_remove\n"
    assert "\ngit " not in "\n" + result.stdout


def test_bare_repository_inside_ignored_cache_is_kept_by_the_guard(cleanup_case):
    case = cleanup_case
    (case["worktree"] / ".gitignore").write_text(".pytest_cache/\n", encoding="utf-8")
    run_git(case["worktree"], "add", ".gitignore")
    run_git(case["worktree"], "commit", "-q", "-m", "ignore cache")
    pushed(case)
    subprocess.run(
        ["git", "init", "-q", "--bare", str(case["worktree"] / ".pytest_cache" / "nested.git")],
        check=True,
    )
    assert register(case).returncode == 0
    result = plan(case)
    assert result.stdout == f"kept {case['worktree']}: cleanup guard deny: unsafe_worktree_remove\n"


def test_absent_guard_is_named_and_no_line_is_printed(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    env = case["env"].copy()
    missing = case["tmp"] / "missing-cleanup-guard"
    env["CLEANUP_GUARD"] = str(missing)
    result = plan(case, env=env)
    assert result.stdout == f"kept {case['worktree']}: cleanup guard absent: {missing}\n"


# --- "pushed" is read from the live remote, never a stale tracking ref -----


def force_push_feature_away(case) -> str:
    """Force-push the remote's feature off HEAD from another clone; no local fetch.

    Returns the new remote tip. This clone's refs/remotes/origin/feature still
    names the worktree's HEAD, so only a live read sees the rewrite.
    """
    other = case["tmp"] / "force-pusher"
    subprocess.run(["git", "clone", "-q", str(case["remote"]), str(other)], check=True)
    run_git(other, "config", "user.name", "Fixture")
    run_git(other, "config", "user.email", "fixture@example.invalid")
    run_git(other, "checkout", "-q", "-B", "feature", "origin/main")
    (other / "replacement.txt").write_text("replacement\n", encoding="utf-8")
    run_git(other, "add", "replacement.txt")
    run_git(other, "commit", "-q", "-m", "replacement")
    run_git(other, "push", "-q", "--force", "origin", "feature")
    return run_git(other, "rev-parse", "HEAD")


def stale_feature_case(case) -> tuple[str, str]:
    pushed(case)
    head = run_git(case["worktree"], "rev-parse", "HEAD")
    tip = force_push_feature_away(case)
    assert tip != head
    # The clone has not fetched: its tracking ref and upstream still read HEAD.
    assert run_git(case["repo"], "rev-parse", "refs/remotes/origin/feature") == head
    assert run_git(case["worktree"], "rev-parse", "@{upstream}") == head
    return head, tip


def test_adopt_legacy_refuses_an_upstream_force_pushed_away_from_head(cleanup_case):
    case = cleanup_case
    head, _ = stale_feature_case(case)

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: unpushed commits\n"
    assert registry_rows(case) == []
    # The live read wrote no ref: the tracking ref is still the stale one.
    assert run_git(case["repo"], "rev-parse", "refs/remotes/origin/feature") == head


def test_plan_keeps_a_tree_whose_upstream_was_force_pushed_away(cleanup_case):
    case = cleanup_case
    head, tip = stale_feature_case(case)
    assert register(case).returncode == 0

    result = plan(case)

    # refs/remotes/origin/feature still contains HEAD; the live remote does not.
    assert result.stdout == f"kept {case['worktree']}: unpushed commits\n"
    assert not case["guard_log"].exists()
    # The live tip was fetched by oid to test containment, writing no ref.
    assert has_commit(case["repo"], tip)
    assert run_git(case["repo"], "for-each-ref", "--contains", tip) == ""
    assert run_git(case["repo"], "rev-parse", "refs/remotes/origin/feature") == head


def drop_tracking_refs(case) -> None:
    """Delete this clone's refs/remotes/ so only a live read can prove a push."""
    refs = run_git(
        case["repo"], "for-each-ref", "--format=%(refname)", "refs/remotes/"
    ).splitlines()
    assert refs
    for ref in refs:
        run_git(case["repo"], "update-ref", "-d", ref)


def test_adopt_legacy_accepts_an_upstream_the_remote_still_holds(cleanup_case):
    case = cleanup_case
    pushed(case)
    drop_tracking_refs(case)

    result = adopt(case)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"adopted {case['worktree']}\n"
    assert len(registry_rows(case)) == 1


def test_plan_removes_a_tree_whose_head_the_remote_still_holds(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    drop_tracking_refs(case)

    result = plan(case)

    assert result.stdout == f"git -C {case['repo']} worktree remove {case['worktree']}\n"


def test_adopt_legacy_refuses_an_unreachable_upstream_remote(cleanup_case):
    case = cleanup_case
    pushed(case)
    run_git(case["repo"], "remote", "set-url", "origin", str(case["tmp"] / "missing.git"))

    result = adopt(case)

    assert result.stdout == (
        f"refused {case['worktree']}: remote unavailable\n"
    )
    assert registry_rows(case) == []


def test_plan_keeps_a_tree_whose_remote_cannot_be_read(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    run_git(case["repo"], "remote", "set-url", "origin", str(case["tmp"] / "missing.git"))

    result = plan(case)

    assert result.stdout == f"kept {case['worktree']}: remote unavailable\n"
    assert not case["guard_log"].exists()


# --- a remote that is this repository is never a push proof --------------


def self_remote_url(case, kind: str) -> str:
    if kind == "dot":
        return "."
    if kind == "common-dir":
        return run_git(
            case["worktree"], "rev-parse", "--path-format=absolute", "--git-common-dir"
        )
    if kind == "other-linked-worktree":
        # Neither this worktree, the main checkout nor a git dir by path: only
        # its common git dir shows it is this repository.
        other = case["tmp"] / "other-linked"
        run_git(case["repo"], "worktree", "add", "-q", "--detach", str(other), "origin/main")
        return str(other)
    return f"file://{case['repo']}"


@pytest.mark.parametrize(
    "kind", ["dot", "common-dir", "file-url-main-checkout", "other-linked-worktree"]
)
def test_plan_keeps_a_tree_whose_only_remote_is_this_repository(cleanup_case, kind):
    case = cleanup_case
    assert register(case).returncode == 0
    run_git(case["repo"], "remote", "set-url", "origin", self_remote_url(case, kind))

    result = plan(case)

    # The local feature ref holds HEAD, but a self remote is no proof.
    assert result.stdout == f"kept {case['worktree']}: unpushed commits\n"
    assert not case["guard_log"].exists()


@pytest.mark.parametrize(
    "kind", ["dot", "common-dir", "file-url-main-checkout", "other-linked-worktree"]
)
def test_adopt_legacy_refuses_an_upstream_on_this_repository(cleanup_case, kind):
    case = cleanup_case
    run_git(case["repo"], "remote", "set-url", "origin", self_remote_url(case, kind))
    run_git(case["repo"], "config", "branch.feature.remote", "origin")
    run_git(case["repo"], "config", "branch.feature.merge", "refs/heads/feature")

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: unpushed commits\n"
    assert registry_rows(case) == []


def test_adopt_legacy_refuses_a_head_only_on_this_repositorys_default_branch(
    cleanup_case,
):
    case = cleanup_case
    run_git(case["repo"], "merge", "-q", "--ff-only", "feature")
    run_git(case["repo"], "remote", "set-url", "origin", ".")

    result = adopt(case)

    assert result.stdout == f"refused {case['worktree']}: unpushed commits\n"
    assert registry_rows(case) == []


@pytest.mark.parametrize(
    "authority", ["LOCALHOST", "localhost.", "127.0.0.1", "[::1]", "example.invalid"]
)
def test_plan_keeps_a_tree_whose_remote_is_a_file_url_of_this_repository_on_any_host(
    cleanup_case, authority
):
    case = cleanup_case
    assert register(case).returncode == 0
    # git reads file://<any host>/<path> as the local path <path>.
    run_git(case["repo"], "remote", "set-url", "origin", f"file://{authority}{case['repo']}")

    result = plan(case)

    assert result.stdout == f"kept {case['worktree']}: unpushed commits\n"
    assert not case["guard_log"].exists()


def test_plan_keeps_a_tree_whose_remote_is_a_bundle_of_this_repository(cleanup_case):
    case = cleanup_case
    assert register(case).returncode == 0
    bundle = case["tmp"] / "repo.bundle"
    run_git(case["repo"], "bundle", "create", "-q", str(bundle), "--all")
    # A local path that is no repository (git still reads the bundle's refs)
    # cannot be resolved, so it is no proof and refuses by name.
    run_git(case["repo"], "remote", "set-url", "origin", str(bundle))

    result = plan(case)

    assert result.stdout == f"kept {case['worktree']}: remote unavailable\n"
    assert not case["guard_log"].exists()


@pytest.mark.parametrize("prefix", ["nohelper::", "nohelper://"])
def test_a_remote_helper_url_is_skipped_as_unclassifiable(cleanup_case, prefix):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    run_git(case["repo"], "remote", "set-url", "origin", f"{prefix}{case['remote']}")

    result = plan(case)

    # Skipped as no proof, rather than read and found unavailable.
    assert result.stdout == f"kept {case['worktree']}: unpushed commits\n"
    assert not case["guard_log"].exists()


def test_a_pushurl_on_this_repository_does_not_discard_the_fetch_proof(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    run_git(case["repo"], "remote", "set-url", "--push", "origin", ".")

    planned = plan(case)
    adopted = adopt(case)

    # ls-remote reads the fetch URL (the separate bare remote), which holds HEAD.
    assert planned.stdout == f"git -C {case['repo']} worktree remove {case['worktree']}\n"
    assert adopted.stdout == f"adopted {case['worktree']}: already registered\n"


def test_a_self_remote_is_skipped_and_another_remote_still_proves(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    run_git(case["repo"], "remote", "set-url", "origin", ".")
    run_git(case["repo"], "remote", "add", "mirror", f"file://{case['remote']}")

    result = plan(case)

    assert result.stdout == f"git -C {case['repo']} worktree remove {case['worktree']}\n"


def test_the_separate_bare_remote_by_file_url_still_proves(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    run_git(case["repo"], "remote", "set-url", "origin", f"file://{case['remote']}")

    planned = plan(case)
    adopted = adopt(case)

    assert planned.stdout == f"git -C {case['repo']} worktree remove {case['worktree']}\n"
    assert adopted.stdout == f"adopted {case['worktree']}: already registered\n"


def test_plan_keeps_a_tree_with_no_remote(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    run_git(case["repo"], "remote", "remove", "origin")
    env = case["env"].copy()

    result = plan(case, env=env)

    assert result.stdout == f"kept {case['worktree']}: no remote\n"
    assert not case["guard_log"].exists()


# --- cleanup.log: each worktree the plan keeps, with its reason ----------

CLEANUP_LINE = re.compile(
    r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z worktree-sweep plan kept (.+)\Z"
)


def kept_lines(log: Path) -> list[str]:
    """The `<path>: <reason>` of each cleanup.log line, every line checked."""
    if not log.exists():
        return []
    found = []
    for line in log.read_text(encoding="utf-8").splitlines():
        match = CLEANUP_LINE.fullmatch(line)
        assert match, line
        found.append(match.group(1))
    return found


def test_a_removed_worktree_is_reported_gone_not_kept(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    run_git(case["repo"], "worktree", "remove", str(case["worktree"]))
    assert not case["worktree"].exists()

    result = plan(case)

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"gone {case['worktree']}\n"
    assert not any(line.startswith("kept ") for line in result.stdout.splitlines())
    assert not case["guard_log"].exists()
    log = (case["registry"].parent / "cleanup.log").read_text(encoding="utf-8")
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z worktree-sweep plan gone "
        + re.escape(str(case["worktree"])) + "\n",
        log,
    ), log
    # plan never writes the registry: the row stays.
    assert [row[1] for row in registry_rows(case)] == [str(case["worktree"])]


def test_a_path_that_exists_but_is_not_a_worktree_is_still_kept(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    run_git(case["repo"], "worktree", "remove", str(case["worktree"]))
    case["worktree"].mkdir()

    result = plan(case)

    assert result.stdout == f"kept {case['worktree']}: identity_changed\n"
    assert kept_lines(case["registry"].parent / "cleanup.log") == [
        f"{case['worktree']}: identity_changed"
    ]


def test_kept_worktree_is_logged_in_the_registrys_directory(cleanup_case):
    case = cleanup_case
    assert register(case).returncode == 0
    result = plan(case)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"kept {case['worktree']}: unpushed commits\n"
    log = case["registry"].parent / "cleanup.log"
    assert kept_lines(log) == [f"{case['worktree']}: unpushed commits"]


def test_guard_refusal_is_logged_with_its_reason(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    env = case["env"].copy()
    env["GUARD_DENY"] = "1"
    result = plan(case, env=env)
    assert result.stdout == f"kept {case['worktree']}: cleanup guard deny: unsafe_worktree_remove\n"
    assert kept_lines(case["registry"].parent / "cleanup.log") == [
        f"{case['worktree']}: cleanup guard deny: unsafe_worktree_remove"
    ]


def test_cleanup_log_option_names_the_log(cleanup_case):
    case = cleanup_case
    assert register(case).returncode == 0
    log = case["tmp"] / "roll-scratch" / "cleanup.log"
    log.parent.mkdir()
    result = invoke(
        case, "plan", "--registry", str(case["registry"]), "--row", "ROW",
        "--cleanup-log", str(log),
    )
    assert result.stdout == f"kept {case['worktree']}: unpushed commits\n"
    assert kept_lines(log) == [f"{case['worktree']}: unpushed commits"]
    assert not (case["registry"].parent / "cleanup.log").exists()


def test_removable_worktree_writes_no_cleanup_line(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    result = plan(case)
    assert result.stdout == f"git -C {case['repo']} worktree remove {case['worktree']}\n"
    assert not (case["registry"].parent / "cleanup.log").exists()


@pytest.mark.parametrize("spoil", ["directory", "parent-is-a-file", "read-only-file", "symlink"])
def test_unwritable_cleanup_log_changes_nothing(cleanup_case, spoil):
    case = cleanup_case
    assert register(case).returncode == 0
    working = case["tmp"] / "working.log"
    bad = case["tmp"] / "bad.log"
    target = case["tmp"] / "symlink-target.log"
    if spoil == "directory":
        bad.mkdir()
    elif spoil == "parent-is-a-file":
        (case["tmp"] / "not-a-directory").write_text("", encoding="utf-8")
        bad = case["tmp"] / "not-a-directory" / "cleanup.log"
    elif spoil == "read-only-file":
        bad.write_text("", encoding="utf-8")
        bad.chmod(0o444)
    else:
        target.write_text("", encoding="utf-8")
        bad.symlink_to(target)

    def run(log: Path):
        return invoke(
            case, "plan", "--registry", str(case["registry"]), "--row", "ROW",
            "--cleanup-log", str(log),
        )

    logged = run(working)
    dropped = run(bad)
    assert kept_lines(working) == [f"{case['worktree']}: unpushed commits"]
    assert (dropped.returncode, dropped.stdout, dropped.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )
    if spoil == "directory":
        assert list(bad.iterdir()) == []
    elif spoil == "read-only-file":
        assert bad.read_text(encoding="utf-8") == ""
    elif spoil == "symlink":
        assert target.read_text(encoding="utf-8") == ""


def test_a_torn_tail_is_closed_by_the_next_line(cleanup_case):
    """A file-size limit lets only part of the line land: Linux stops the write
    at the limit's offset, macOS caps a fresh append descriptor's write at the
    limit's byte count, and either way the next write fails with EFBIG. The
    log is never shortened, so the fragment stays; the next line closes it
    with a newline first. The sweep is the writer, so the limit covers its
    whole run."""
    import resource

    case = cleanup_case
    assert register(case).returncode == 0
    log = case["tmp"] / "cleanup.log"
    prefix = b"2026-01-01T00:00:00Z worktree-sweep plan kept /pad: pad\n"
    limit = len(prefix) + 8
    hard = resource.getrlimit(resource.RLIMIT_FSIZE)[1]

    def run(*, limited: bool):
        return subprocess.run(
            [sys.executable, str(SWEEP), "plan", "--registry", str(case["registry"]), "--row", "ROW",
             "--cleanup-log", str(log)],
            text=True, capture_output=True, check=False, env=case["env"],
            preexec_fn=(
                (lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard)))
                if limited else None
            ),
        )

    log.write_bytes(prefix)
    logged = run(limited=False)
    assert logged.stdout == f"kept {case['worktree']}: unpushed commits\n"
    full = log.read_bytes()[len(prefix):]
    # The line cannot fit under the limit, from either end.
    assert len(full) > limit

    log.write_bytes(prefix)
    short = run(limited=True)
    assert (short.returncode, short.stdout, short.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )
    # The fragment stays after the prior content, with no newline. Where the
    # limit bites differs by platform (Linux stops at the limit's offset, macOS
    # at its byte count), so only its shape is pinned: non-empty, and the
    # leading bytes of the line the unlimited run wrote, timestamp masked.
    torn = log.read_bytes()
    assert torn.startswith(prefix)
    fragment = torn[len(prefix):]
    assert fragment and b"\n" not in fragment, torn

    def masked(raw: bytes) -> bytes:
        return re.sub(rb"\d", b"0", raw[:20]) + raw[20:]

    assert masked(full).startswith(masked(fragment)), (fragment, full)

    # The next append closes the torn tail: prior content, the fragment, a
    # newline, then exactly one well-formed line.
    again = run(limited=False)
    assert (again.returncode, again.stdout, again.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )
    body = log.read_bytes()
    assert body.startswith(torn + b"\n"), body
    record = body[len(torn) + 1:]
    assert record.endswith(b"\n") and record.count(b"\n") == 1, body
    match = CLEANUP_LINE.fullmatch(record[:-1].decode("utf-8"))
    assert match, record
    assert match.group(1) == f"{case['worktree']}: unpushed commits"


# --- handoff transfer of worktree cleanup rows ---------------------------

PRED = "seat-a"
SUCC = "seat-b"
STAMP_RE = r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z"


def seat_registry_file(scratch: Path, label: str, rows=()) -> Path:
    watch = scratch / f"watch-{label}"
    watch.mkdir(parents=True)
    watch.chmod(0o700)
    registry = watch / "cleanup-items.tsv"
    registry.write_text(
        HEADER + "\n" + "".join("\t".join(item) + "\n" for item in rows),
        encoding="utf-8",
    )
    registry.chmod(0o600)
    return registry


def run_transfer(scratch: Path, *, pred: str = PRED, succ: str = SUCC,
                 successor_scratch: Path | None = None, caller_registry: str | None = None,
                 report_paths: bool = False, env=None, reclaim=False):
    argv = [sys.executable, str(SWEEP), "transfer", "--scratch", str(scratch), "--from", pred, "--to", succ]
    if reclaim:
        argv.append("--reclaim-predecessor")
    if successor_scratch is not None:
        argv.extend(["--successor-scratch", str(successor_scratch)])
    if caller_registry is not None:
        argv.append(f"--caller-registry={caller_registry}")
    if report_paths:
        argv.append("--report-paths")
    return subprocess.run(
        argv, text=True, capture_output=True, check=False, env=env or os.environ.copy()
    )


@pytest.fixture
def transfer_case(tmp_path: Path):
    scratch = (tmp_path / "scratch").resolve()
    scratch.mkdir()
    base = tmp_path.resolve()
    repo = str(base / "repo")
    stamp = "2026-10-01T00:00:00Z"
    # The predecessor's worktrees lie under its scratch, one of its own roots.
    owned = [
        (repo, str(scratch / "wt-one"), "worktree", PRED, "ROW1", stamp),
        (repo, str(scratch / "wt-two"), "worktree", PRED, "ROW2", stamp),
    ]
    other = (repo, str(base / "copy-dir"), "copy", PRED, "ROW3", stamp)
    pred = seat_registry_file(scratch, PRED, [owned[0], other, owned[1]])
    succ = seat_registry_file(scratch, SUCC)
    return {"scratch": scratch, "pred": pred, "succ": succ, "owned": owned, "base": base}


def transferred_rows(registry: Path) -> list[list[str]]:
    lines = registry.read_text(encoding="utf-8").splitlines()
    assert lines[0] == HEADER
    return [line.split("\t") for line in lines[1:]]


@pytest.mark.parametrize("boundary", ["normal", "prepared", "source", "committed"])
def test_transfer_revokes_creation_owner(cleanup_case, boundary):
    c = cleanup_case
    root = c["repo"].parent
    first = registration(invoke(c, *creation(c)), True)
    other = dict(c, registry=seat_registry_file(root, "next"))
    move = ["transfer", "--scratch", str(root), "--from", "seat", "--to", "next"]
    if boundary != "normal":
        interrupt(dict(reconcile=move), "committed" if boundary == "source" else boundary,
                  c["registry"] if boundary == "source" else other["registry"])
    if boundary == "committed":
        registration(invoke(other, *creation(other, seat="next")))
    else:
        assert invoke(c, *move).returncode == 0
    for verb in ("verify-registration", "create"):
        result = invoke(c, *creation(c, verb))
        assert result.returncode == 2 and "owner_mismatch" in result.stderr, "predecessor still verifies"
    data = registration(invoke(other, *creation(other, "verify-registration", seat="next")))
    assert data["attempt"] == first["attempt"]
    outgoing = json.loads(c["registry"].with_name(OUTCOMES).read_text().splitlines()[-1])
    incoming = json.loads(other["registry"].with_name(OUTCOMES).read_text().splitlines()[-1])
    assert outgoing["transaction"] == incoming["transaction"], "transfer transaction split"
    assert outgoing["creation"]["attempt"] == first["attempt"], "missing outgoing association"
    seat_registry_file(root, "third")
    assert run_transfer(root, pred="seat", succ="third").returncode == 1, "second successor acquired"


def test_transferred_pending_cannot_resume_as_creator(cleanup_case, monkeypatch):
    c = cleanup_case
    root = pending_add(c, monkeypatch, checkout=False).parent
    other = dict(c, registry=seat_registry_file(root, "next"))
    assert run_transfer(root, pred="seat", succ="next").returncode == 0
    result = invoke(other, *creation(other))
    assert result.returncode == 2 and "owner_mismatch" in result.stderr, "pending association ignored"
    assert not (root / "build").exists()


@pytest.mark.parametrize("case", ["resume", "source", "foreign", "adopt", "abandon", "replay", "branch"])
def test_pending_handoff(cleanup_case, monkeypatch, case):
    c = cleanup_case
    tree = pending_add(c, monkeypatch, checkout=case in ("adopt", "replay", "branch"))
    root = tree.parent
    other = dict(c, registry=seat_registry_file(root, "next"))
    assert run_transfer(root, pred="seat", succ="next").returncode == 0
    before = births(c).read_bytes()
    verify = creation(other, "verify-registration", seat="next")
    adopt_args = ["register", "--adopt-legacy", "--kind", "worktree"]
    if case in ("resume", "source", "foreign", "branch"):
        if case == "branch":
            run_git(tree, "branch", "-m", "different")
            args = adopt_args + verify[1:]
        elif case == "resume":
            args = creation(c)
        else:
            args = adopt_args + creation(c if case == "source" else other, "verify-registration")[1:]
        result = invoke(c, *args)
        reason = "identity_changed" if case == "branch" else "owner_mismatch"
        assert result.returncode == 2 and reason in result.stderr, f"wrong pending decision: {case}"
        assert births(c).read_bytes() == births(other).read_bytes() == before
        assert tree.exists() == (case == "branch")
        return
    if case == "replay":
        for key in ("PATH", "CLEANUP_GUARD", "GUARD_LOG"):
            monkeypatch.setenv(key, c["env"][key])
        interrupt(dict(reconcile=adopt_args + verify[1:]), "committed", other["registry"])
        registration(invoke(other, *creation(other, seat="next")), provenance="observed-legacy")
    else:
        result = invoke(other, *adopt_args, *verify[1:])
        assert result.stdout.startswith("abandoned " if case == "abandon" else "adopted "), \
            f"successor could not resolve: {case}"
    assert births(c).read_bytes() == before and births(other).read_bytes().startswith(before)
    last = dict(c, registry=seat_registry_file(root, "last"))
    assert run_transfer(root, pred="next", succ="last", report_paths=True).returncode == 0
    if case == "abandon":
        assert not births(last).exists() and not registry_rows(last), "abandoned intent forwarded"
    else:
        data = registration(invoke(last, *creation(last, "verify-registration", seat="last")),
                            provenance="observed-legacy")
        assert data["attempt"] == events(c)[0]["attempt"] and registry_rows(other)[0][3] == "next"
        assert events(last)[-1]["event"] == "bound", "resolved intent still pending"


@pytest.mark.parametrize("kind", ["carried", "held", "reseated", "conflict"])
def test_transfer_preserves_creation_generation(cleanup_case, kind):
    c = cleanup_case
    root = c["repo"].parent
    first = registration(invoke(c, *creation(c)), True)
    row = first["claim"]
    pending = registration(invoke(c, *creation(c, branch="pending")), True)["claim"]
    log = births(c)
    log.write_text("".join(log.read_text().splitlines(True)[:4]))
    unknown = [row[0], str(root / "legacy"), "worktree", "seat", "OLD", row[-1]]
    c["registry"].write_text(HEADER + "\n" + "\t".join(row) + "\n" + "\t".join(unknown) + "\n")
    before = log.read_bytes()
    target = seat_registry_file(root, "next", [] if kind in ("carried", "conflict") else [
        row if kind == "reseated" else [*row[:3], "next", "ROW", row[-1]]])
    other = dict(c, registry=target)
    if kind == "conflict":
        assert invoke(c, "register", "--registry", str(target), "--repo", row[0], "--path", row[1],
                      "--seat", "next", "--row", "ROW", "--kind", "worktree").returncode == 0
    for _ in range(2):
        result = run_transfer(root, pred="seat", succ="next", reclaim=True, report_paths=True)
        assert result.returncode == int(kind == "conflict"), result.stderr
        assert ("generation_mismatch" in result.stdout) == (kind == "conflict")
        assert "cleanup_transfer_path: " + pending[1] not in result.stdout
    assert log.read_bytes() == before
    if kind != "conflict":
        last = seat_registry_file(root, "last")
        assert run_transfer(root, pred="next", succ="last").returncode == 0
        other = dict(c, registry=last)
        assert events(other) == events(c), "birth or pending evidence lost"
        data = registration(invoke(c, *creation(other, "verify-registration", seat="last")))
        assert data["attempt"] == first["attempt"]
    assert {r[1] for r in registry_rows(other)} == {row[1], unknown[1]}


def test_creation_rejects_malformed_transfer_source(cleanup_case):
    c = cleanup_case
    root = c["repo"].parent
    registration(invoke(c, *creation(c)), True)
    target = seat_registry_file(root, "next")
    assert run_transfer(root, pred="seat", succ="next").returncode == 0
    history = target.with_name(OUTCOMES)
    item = json.loads(history.read_text())
    item["source"] = item["creation"]["source_claim"] = None
    history.write_text(json.dumps(item) + "\n")
    result = invoke(c, "validate-state", "--registry", str(target))
    assert result.returncode == 2 and "invalid metadata" in result.stderr, "malformed source not refused"


def test_transfer_reseats_only_worktree_rows_and_is_idempotent(transfer_case):
    case = transfer_case
    before_pred = case["pred"].read_bytes()
    result = run_transfer(case["scratch"])
    assert result.returncode == 0, result.stderr
    assert f"cleanup_transfer: 2 rows from {PRED} to {SUCC}\n" in result.stdout
    rows = transferred_rows(case["succ"])
    assert [item[:5] for item in rows] == [
        [repo, path, "worktree", SUCC, row] for repo, path, _, _, row, _ in case["owned"]
    ], rows
    assert all(re.fullmatch(STAMP_RE, item[5]) for item in rows), rows
    # Append-only: the predecessor keeps its own rows untouched.
    assert case["pred"].read_bytes() == before_pred
    assert stat.S_IMODE(case["succ"].stat().st_mode) == 0o600

    after_first = case["succ"].read_bytes()
    again = run_transfer(case["scratch"])
    assert again.returncode == 0, again.stderr
    assert f"cleanup_transfer: 0 rows from {PRED} to {SUCC}\n" in again.stdout
    assert case["succ"].read_bytes() == after_first


def test_transfer_follows_a_chain_of_handoffs(transfer_case):
    case = transfer_case
    assert run_transfer(case["scratch"]).returncode == 0
    third = seat_registry_file(case["scratch"], "seat-c")
    result = run_transfer(case["scratch"], pred=SUCC, succ="seat-c")
    assert result.returncode == 0, result.stderr
    assert f"cleanup_transfer: 2 rows from {SUCC} to seat-c\n" in result.stdout
    assert [item[:5] for item in transferred_rows(third)] == [
        [repo, path, "worktree", "seat-c", row] for repo, path, _, _, row, _ in case["owned"]
    ]


def test_transfer_skips_rows_the_predecessor_does_not_own(tmp_path: Path):
    scratch = (tmp_path / "scratch").resolve()
    scratch.mkdir()
    base = tmp_path.resolve()
    stamp = "2026-10-01T00:00:00Z"
    seat_registry_file(scratch, PRED, [
        (str(base / "repo"), str(base / "foreign"), "worktree", "someone-else", "ROWX", stamp),
    ])
    succ = seat_registry_file(scratch, SUCC)
    before = succ.read_bytes()
    result = run_transfer(scratch)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"cleanup_transfer: 0 rows from {PRED} to {SUCC}\n"
    assert succ.read_bytes() == before


def results(output):
    return [json.loads(line.partition(": ")[2]) for line in output.splitlines()
            if line.startswith("cleanup_transfer_result: ")]


def selectors(output):
    return [line.partition(": ")[2] for line in output.splitlines()
            if line.startswith("cleanup_transfer_path: ")]


def test_transfer_held_path_carries_rest(transfer_case):
    c = transfer_case
    row = c["owned"][1]
    _append(c["succ"], *row[:3], SUCC, "OTHER", "2024-01-01T00:00:00Z")
    source, held = c["pred"].read_bytes(), c["succ"].read_bytes()
    for state in ("carried", "held"):
        done = run_transfer(c["scratch"], report_paths=True)
        assert done.returncode == 0, done.stderr
        assert [r["state"] for r in results(done.stdout)] == [state, "held"]
        assert selectors(done.stdout) == [r[1] for r in c["owned"]]
        assert c["succ"].read_bytes().startswith(held)
        assert len(transferred_rows(c["succ"])) == 2
        assert c["pred"].read_bytes() == source
        if state == "carried":
            first = c["succ"].read_bytes()
        else:
            assert c["succ"].read_bytes() == first


@pytest.mark.parametrize("mode,mismatch", [(True, False), (False, False), (True, True)])
def test_predecessor_repair_requires_exact_source_and_mode(transfer_case, mode, mismatch):
    c = transfer_case
    row = list(c["owned"][0])
    if mismatch:
        row[5] = "2020-02-01T00:00:00Z"
    _append(c["succ"], *row)
    source = c["pred"].read_bytes()
    repair = mode and not mismatch
    for attempt in range(2):
        call = run_transfer(c["scratch"], reclaim=mode, report_paths=True)
        assert call.returncode == (0 if repair else 1), call.stderr
        result = results(call.stdout)[0]
        if repair:
            assert result["state"] == ("held" if attempt else "reseated")
            row[3] = SUCC
        else:
            assert result["reason"] == ("predecessor_row_mismatch" if mismatch else "retirement_unproven")
        assert selectors(call.stdout) == [r[1] for r in c["owned"][int(not repair):]]
        rows = transferred_rows(c["succ"])
        assert len(rows) == 2 and rows[0] == row and rows[1][3] == SUCC
        assert c["pred"].read_bytes() == source


def _mode_0644(case):
    case["pred"].chmod(0o644)
    return f"predecessor registry {case['pred']}: mode 0644, expected 0600"


def _symlinked_file(case):
    real = case["base"] / "elsewhere" / "cleanup-items.tsv"
    real.parent.mkdir(mode=0o700)
    real.write_bytes(case["pred"].read_bytes())
    real.chmod(0o600)
    case["pred"].unlink()
    case["pred"].symlink_to(real)
    return f"predecessor registry {case['pred']}: not an absolute canonical path"


def _bad_header(case):
    text = case["pred"].read_text(encoding="utf-8")
    case["pred"].write_text(text.replace("created_at", "created", 1), encoding="utf-8")
    return f"predecessor registry {case['pred']}: malformed registry header"


def _dir_mode_0755(case):
    case["pred"].parent.chmod(0o755)
    return f"predecessor registry {case['pred']}: directory mode 0755, expected 0700"


def _malformed_row(case):
    with case["pred"].open("a", encoding="utf-8") as stream:
        stream.write("only\tfour\tfields\there\n")
    return f"predecessor registry {case['pred']}: line 5: registry row must have six TSV fields"


def _successor_mode_0644(case):
    case["succ"].chmod(0o644)
    return f"successor registry {case['succ']}: mode 0644, expected 0600"


def _successor_missing(case):
    case["succ"].unlink()
    return f"successor registry {case['succ']}: missing"


@pytest.mark.parametrize(
    "spoil",
    [_mode_0644, _symlinked_file, _bad_header, _dir_mode_0755, _malformed_row,
     _successor_mode_0644, _successor_missing],
    ids=lambda spoil: spoil.__name__.lstrip("_"),
)
def test_transfer_refuses_an_untrusted_registry_by_name(transfer_case, spoil):
    case = transfer_case
    expected = spoil(case)
    before = case["succ"].read_bytes() if case["succ"].exists() else None
    result = run_transfer(case["scratch"])
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == ""
    assert f"worktree-sweep: cleanup_transfer refused: {expected}" in result.stderr, result.stderr
    after = case["succ"].read_bytes() if case["succ"].exists() else None
    assert after == before


def test_transferred_row_matches_the_guard_grammar_and_plans_for_the_successor(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    scratch = case["registry"].parent.parent
    # cleanup_case's registry is <tmp>/watch-seat/cleanup-items.tsv, owned by seat "seat".
    case["registry"].parent.chmod(0o700)
    succ = seat_registry_file(scratch, "seat-next")
    before = invoke(case, "plan", "--registry", str(succ), "--seat", "seat-next")
    assert before.returncode == 0 and before.stdout == "", before.stdout + before.stderr

    result = run_transfer(scratch, pred="seat", succ="seat-next", env=case["env"])
    assert result.returncode == 0, result.stderr
    assert "cleanup_transfer: 1 rows from seat to seat-next\n" in result.stdout
    lines = succ.read_text(encoding="utf-8").split("\n")
    assert lines[0] == HEADER and lines[-1] == "" and len(lines) == 3, lines
    fields = lines[1].split("\t")
    assert len(fields) == 6, fields
    repo, path, kind, seat, row, created = fields
    assert os.path.isabs(repo) and os.path.realpath(repo) == repo == str(case["repo"])
    assert os.path.isabs(path) and os.path.realpath(path) == path == str(case["worktree"])
    assert kind == "worktree"
    assert seat == "seat-next"
    assert row == "ROW"
    assert re.fullmatch(STAMP_RE, created), created

    # The successor's own plan now lists the inherited worktree, and the
    # fixture guard (which mirrors the installed guard's registry match)
    # admits the removal under the successor's registry and seat.
    planned = invoke(case, "plan", "--registry", str(succ), "--seat", "seat-next")
    expected = f"git -C {case['repo']} worktree remove {case['worktree']}"
    assert planned.returncode == 0, planned.stderr
    assert planned.stdout.splitlines() == [expected]


def test_transfer_matching_caller_registry_reports_all_carried_paths(transfer_case):
    case = transfer_case
    source = case["pred"].read_bytes()
    for count in (2, 0):
        result = run_transfer(
            case["scratch"], caller_registry=str(case["succ"]), report_paths=True,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.splitlines()[-3:] == [
            f"cleanup_transfer: {count} rows from {PRED} to {SUCC}",
            *(f"cleanup_transfer_path: {row[1]}" for row in case["owned"]),
        ]
    assert [row[:5] for row in transferred_rows(case["succ"])] == [
        [repo, path, "worktree", SUCC, row]
        for repo, path, _, _, row, _ in case["owned"]
    ]
    assert case["pred"].read_bytes() == source


@pytest.mark.parametrize("form", [
    "wrong-label", "wrong-basename", "relative", "dotdot", "symlink",
    "symlink-watch-dir",
])
def test_transfer_refuses_non_rebuilding_caller_registry(transfer_case, form):
    case = transfer_case
    scratch = case["scratch"]
    caller = str(case["succ"])
    if form == "wrong-label":
        caller = caller.replace(f"watch-{SUCC}", "watch-other")
    elif form == "wrong-basename":
        caller = caller.replace("cleanup-items.tsv", "other.tsv")
    elif form == "relative":
        caller = os.path.relpath(caller)
    elif form == "dotdot":
        caller = str(scratch / ".." / "scratch" / f"watch-{SUCC}" / "cleanup-items.tsv")
    elif form == "symlink":
        link = case["base"] / "scratch-link"
        link.symlink_to(scratch, target_is_directory=True)
        caller = str(link / f"watch-{SUCC}" / "cleanup-items.tsv")
    else:
        watch = case["succ"].parent
        target = scratch / "real-watch"
        watch.rename(target)
        watch.symlink_to(target, target_is_directory=True)
    before = case["pred"].read_bytes(), case["succ"].read_bytes()

    result = run_transfer(scratch, caller_registry=caller)

    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == ""
    assert result.stderr == (
        "worktree-sweep: cleanup_transfer refused: caller registry does not rebuild "
        "from its scratch and seat (canonical path required)\n"
    ), result.stderr
    assert (case["pred"].read_bytes(), case["succ"].read_bytes()) == before
    assert not list(scratch.rglob("inherited-roots.tsv"))


def test_plan_path_selector_intersects_seat_and_accepts_repeated_paths(cleanup_case):
    case = cleanup_case
    pushed(case)
    assert register(case).returncode == 0
    gone = case["tmp"].resolve() / "gone-selected"
    unrelated = case["tmp"].resolve() / "gone-unrelated"
    foreign = case["tmp"].resolve() / "gone-foreign"
    with case["registry"].open("a") as stream:
        for path, seat, row in [
            (gone, "seat", "GONE"), (unrelated, "seat", "OTHER"),
            (foreign, "other-seat", "FOREIGN"),
        ]:
            stream.write("\t".join((
                str(case["repo"]), str(path), "worktree", seat, row,
                "2026-01-01T00:00:00Z",
            )) + "\n")

    result = invoke(
        case, "plan", "--registry", str(case["registry"]), "--seat", "seat",
        "--path", str(case["worktree"]), "--path", str(gone), "--path", str(foreign),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"git -C {case['repo']} worktree remove {case['worktree']}", f"gone {gone}",
    ], "path selection must intersect seat ownership and exclude unselected rows"


@pytest.mark.parametrize("index,value,reason", [
    (0, "/different", "repository_mismatch"), (2, "copy", "kind_mismatch"),
    (3, "unrelated", "owner_mismatch"), (4, "wrong", "predecessor_row_mismatch"),
])
@pytest.mark.parametrize("position", range(3))
@pytest.mark.parametrize("reverse", [False, True])
def test_transfer_isolates_each_conflict(transfer_case, index, value, reason, position, reverse):
    c = transfer_case
    rows = c["owned"]
    rows.append((rows[0][0], str(c["scratch"] / "third"), *rows[0][2:]))
    collision = list(rows[position])
    collision[index] = value
    if reverse:
        rows.reverse()
    c["pred"].write_text(HEADER + "\n" + "".join("\t".join(row) + "\n" for row in rows))
    _append(c["succ"], *collision)
    source, target = c["pred"].read_bytes(), c["succ"].read_bytes()
    done = run_transfer(c["scratch"], report_paths=True, reclaim=True)
    assert done.returncode == 1, done.stderr
    safe = [r[1] for r in rows if r[1] != collision[1]]
    assert selectors(done.stdout) == safe
    assert [r[1] for r in transferred_rows(c["succ"])] == [collision[1], *safe]
    assert c["pred"].read_bytes() == source and c["succ"].read_bytes().startswith(target)
    outcomes = results(done.stdout)
    assert [r["source"] for r in outcomes] == list(map(list, rows))
    assert [(r["target"], r["reason"]) for r in outcomes if r["state"] == "conflict"] == [(collision, reason)]


def test_partial_selectors_and_mixed_kind_plan(transfer_case):
    c = transfer_case
    a, b = c["owned"]
    _append(c["succ"], *a[:3], SUCC, *a[4:])
    _append(c["succ"], *b)
    for name in ("new", "collision"):
        add_owned_row(c, c["base"] / name)
    _append(c["succ"], a[0], str(c["base"] / "collision"), "copy", SUCC, *a[4:])
    done = run_transfer(c["scratch"], report_paths=True, reclaim=True)
    assert done.returncode == 1, done.stderr
    expected = [a[1], b[1], str(c["base"] / "new")]
    assert selectors(done.stdout) == expected
    plan_result = subprocess.run([sys.executable, str(SWEEP), "plan", "--registry", str(c["succ"]),
                                  "--seat", SUCC], text=True, capture_output=True, check=True)
    assert plan_result.stdout.splitlines() == ["gone " + p for p in expected]
    c["pred"].write_text(HEADER + "\n")
    add_owned_row(c, c["base"] / "collision")
    assert selectors(run_transfer(c["scratch"], report_paths=True).stdout) == []


def _append(registry: Path, *fields: str) -> None:
    with registry.open("a", encoding="utf-8") as stream:
        stream.write("\t".join(fields) + "\n")


def _worktree_relative_repo(case):
    _append(case["pred"], "repo", str(case["base"] / "wt-three"), "worktree", PRED,
            "ROW4", "2026-10-01T00:00:00Z")
    return f"predecessor registry {case['pred']}: line 5: repo must be an absolute realpath"


def _copy_relative_path(case):
    _append(case["pred"], str(case["base"] / "repo"), "copy-rel", "copy", PRED,
            "ROW4", "2026-10-01T00:00:00Z")
    return f"predecessor registry {case['pred']}: line 5: path must be an absolute realpath"


def _copy_dotdot_repo(case):
    base = case["base"]
    _append(case["pred"], f"{base}/x/../repo", str(base / "copy-dotdot"), "copy", PRED,
            "ROW4", "2026-10-01T00:00:00Z")
    return f"predecessor registry {case['pred']}: line 5: repo must be an absolute realpath"


def _copy_symlinked_parent_path(case):
    base = case["base"]
    (base / "real-parent").mkdir()
    (base / "link-parent").symlink_to(base / "real-parent")
    _append(case["pred"], str(base / "repo"), str(base / "link-parent" / "copy-target"),
            "copy", PRED, "ROW4", "2026-10-01T00:00:00Z")
    return f"predecessor registry {case['pred']}: line 5: path must be an absolute realpath"


def _successor_copy_relative_repo(case):
    _append(case["succ"], "repo", str(case["base"] / "other-copy"), "copy", SUCC,
            "ROW8", "2026-10-01T00:00:00Z")
    return f"successor registry {case['succ']}: line 2: repo must be an absolute realpath"


def _duplicate_worktree_path(case):
    repo, path, _, _, _, stamp = case["owned"][0]
    _append(case["pred"], repo, path, "worktree", "someone-else", "ROW4", stamp)
    return f"predecessor registry {case['pred']}: duplicate path {path}"


def _duplicate_path_across_kinds(case):
    repo, path, _, _, _, stamp = case["owned"][0]
    _append(case["pred"], repo, path, "copy", PRED, "ROW4", stamp)
    return f"predecessor registry {case['pred']}: duplicate path {path}"


def _successor_duplicate_path(case):
    stamp = "2026-10-01T00:00:00Z"
    path = str(case["base"] / "unrelated")
    _append(case["succ"], str(case["base"] / "repo"), path, "copy", SUCC, "ROW7", stamp)
    _append(case["succ"], str(case["base"] / "repo"), path, "worktree", SUCC, "ROW8", stamp)
    return f"successor registry {case['succ']}: duplicate path {path}"


@pytest.mark.parametrize(
    "spoil",
    [_worktree_relative_repo, _copy_relative_path, _copy_dotdot_repo,
     _copy_symlinked_parent_path, _successor_copy_relative_repo,
     _duplicate_worktree_path, _duplicate_path_across_kinds, _successor_duplicate_path],
    ids=lambda spoil: spoil.__name__.lstrip("_"),
)
def test_transfer_refuses_a_malformed_row_of_any_kind_by_name(transfer_case, spoil):
    case = transfer_case
    expected = spoil(case)
    before = case["succ"].read_bytes()
    result = run_transfer(case["scratch"])
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == ""
    assert f"worktree-sweep: cleanup_transfer refused: {expected}\n" == result.stderr, result.stderr
    assert case["succ"].read_bytes() == before


TXN = "cleanup-registry-txn.json"
OUTCOMES = "cleanup-transitions.jsonl"


def private(path, text):
    path.write_text(text)
    path.chmod(0o600)
    return path


@pytest.fixture
def lifecycle(cleanup_case, monkeypatch):
    c = cleanup_case
    root = c["tmp"].resolve()
    sweep = load_sweep()
    monkeypatch.setattr(sweep, "mounted_id", lambda root: "expected")
    proof = private(root / "volumes", json.dumps(
        {"version": 1, "volumes": [{"root": str(root), "id": "expected"}]}))
    gone = root / "vanished"
    run_git(c["repo"], "worktree", "add", "--detach", str(gone))
    run_git(c["repo"], "worktree", "remove", str(gone))
    row = (str(c["repo"]), str(gone), "worktree", "seat", "ROW", "2025-01-01T00:00:00Z")
    keep = (row[0], str(root / "other"), "copy", *row[3:])
    src = seat_registry_file(root, "seat", [row, keep])
    provenance = private(src.parent / "inherited-roots.tsv", INHERITED_HEADER +
                         "".join("\t".join((r[1], PRED, *r[4:])) + "\n" for r in (row, keep)))
    dst = seat_registry_file(root, SUCC, [(*row[:3], SUCC, *row[4:])])
    reconcile = ["reconcile-gone", "--registry", str(src), "--row", "ROW", "--path", str(gone),
                 "--volume-proof", str(proof)]
    transfer = ["transfer", "--scratch", str(root), "--from", "seat", "--to", SUCC,
                "--report-paths", "--volume-proof", str(proof)]
    admin = Path(run_git(c["worktree"], "rev-parse", "--git-dir"))
    def snapshot():
        return (admin.stat().st_ino, (admin / "gitdir").read_bytes(),
                run_git(c["repo"], "worktree", "list", "--porcelain"))
    before = snapshot()
    yield dict(c, sweep=sweep, proof=proof, row=row, keep=keep, dst=dst, gone=gone,
               provenance=provenance, reconcile=reconcile, transfer=transfer, admin=admin)
    assert snapshot() == before
    assert (c["worktree"] / "feature.txt").read_text() == "feature\n"


@pytest.mark.parametrize("verb", ["transfer", "reconcile"])
def test_reconcile_gone_discharges_exact_claim_and_reruns(lifecycle, verb, capsys):
    c = lifecycle
    src = c["registry"]
    before = src.read_bytes()
    assert plan(c).stdout == f"gone {c['gone']}\n"
    assert src.read_bytes() == before
    for _ in range(2):
        assert c["sweep"].main(c[verb]) == 0
        assert not selectors(capsys.readouterr().out)
        assert transferred_rows(src) == [list(c["keep"])]
        assert str(c["gone"]) not in c["provenance"].read_text()
        assert c["keep"][1] in c["provenance"].read_text()
        outcomes = (src.parent / OUTCOMES).read_text().splitlines()
        assert len(outcomes) == 1
        record = json.loads(outcomes[0])
        assert record["source"] == list(c["row"]) and record["state"] == "gone"
        if verb == "transfer":
            assert transferred_rows(c["dst"]) == []


def test_verified_absence_preserves_owner_conflict(lifecycle, capsys):
    c = lifecycle
    src, dst = c["registry"], c["dst"]
    dst.write_text(dst.read_text().replace(f"\t{SUCC}\t", "\tother\t"))
    before = src.read_bytes(), dst.read_bytes()
    status = c["sweep"].main(c["transfer"])
    assert (src.read_bytes(), dst.read_bytes()) == before, "owner conflict lost a claim"
    assert status == 1
    output = capsys.readouterr().out
    assert not selectors(output)
    assert results(output)[0]["reason"] == "owner_mismatch"


def test_reconcile_seat_keeps_copy(lifecycle):
    c = lifecycle
    assert c["sweep"].main(["reconcile-gone", "--registry", str(c["registry"]),
                            "--seat", "seat", "--volume-proof", str(c["proof"])]) == 0
    assert transferred_rows(c["registry"]) == [list(c["keep"])], "seat reconciliation lost copy"


def test_source_rechecks_absence_after_target_commit(lifecycle, monkeypatch, capsys):
    c = lifecycle
    sweep = c["sweep"]
    before = c["registry"].read_bytes(), c["provenance"].read_bytes()
    publish = sweep.publish_journal

    def reinstate(path, data):
        publish(path, data)
        if data["registry"] == str(c["dst"]) and data["state"] == "committed":
            c["gone"].mkdir()

    monkeypatch.setattr(sweep, "publish_journal", reinstate)
    status = sweep.main(c["transfer"])
    assert c["gone"].is_dir()
    assert (c["registry"].read_bytes(), c["provenance"].read_bytes()) == before, "source lost a row"
    assert status == 1
    output = capsys.readouterr().out
    assert not selectors(output)
    assert results(output)[0]["reason"] == "identity_changed"


def test_reconcile_refuses_nested_device(lifecycle, monkeypatch, capsys):
    c = lifecycle
    nested = c["gone"].parent / "nested"
    nested.mkdir()
    path = str(nested / "missing")
    _append(c["registry"], c["row"][0], path, *c["row"][2:])
    before = c["registry"].read_bytes()
    parent = nested.stat()
    fstat = os.fstat

    def nested_device(fd):
        info = fstat(fd)
        if os.path.samestat(info, parent):
            return os.stat_result((*info[:2], info.st_dev + 1, *info[3:]))
        return info

    monkeypatch.setattr(os, "fstat", nested_device)
    args = [path if arg == str(c["gone"]) else arg for arg in c["reconcile"]]
    status = c["sweep"].main(args)
    assert c["registry"].read_bytes() == before, "outer volume authorized nested discharge"
    assert status == 1
    assert "absence_unverified" in capsys.readouterr().out


@pytest.mark.parametrize("fault", ["missing", "offline", "wrong", "prefix", "error"])
def test_gone_requires_expected_volume_identity(lifecycle, fault, monkeypatch, capsys):
    c = lifecycle
    args = c["transfer"]
    if fault == "missing":
        args = args[:-2]
    elif fault == "prefix":
        proof = c["proof"]
        proof.write_text(proof.read_text().replace(str(proof.parent), str(proof.parent)[:-1]))
    else:
        def observe(root):
            if fault == "error":
                raise OSError("unavailable")
            return None if fault == "offline" else "replacement"
        monkeypatch.setattr(c["sweep"], "mounted_id", observe)
    c["dst"].write_text(HEADER + "\n")
    before = c["registry"].read_bytes()
    assert c["sweep"].main(args) == 0
    output = capsys.readouterr().out
    assert results(output)[0]["reason"] == "volume_unverified"
    assert selectors(output) == [str(c["gone"])]
    assert transferred_rows(c["dst"])[0][3] == SUCC
    assert c["registry"].read_bytes() == before


def test_gone_keeps_claim_on_malformed_mount_observation(lifecycle, monkeypatch, capsys):
    c = lifecycle
    sweep = load_sweep()
    run = subprocess.run

    def malformed(command, **kwargs):
        if command[0] == "/usr/sbin/diskutil":
            return subprocess.CompletedProcess(command, 0, b"<?xml version='1.0'?><plist>")
        return run(command, **kwargs)

    before = c["registry"].read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(sweep.sys, "platform", "darwin")
        patch.setattr(sweep.subprocess, "run", malformed)
        assert sweep.main(c["reconcile"]) == 1
    assert "volume_unverified" in capsys.readouterr().out
    assert c["registry"].read_bytes() == before


@pytest.mark.parametrize("fault,reason", [
    ("registered", "git_metadata_remaining"), ("inventory", "inventory_unknown"),
    ("denied", "absence_unverified"), ("symlink", "absence_unverified"),
    ("file", "absence_unverified"), ("present", "absence_unverified"),
])
def test_gone_keeps_metadata_or_unknown_filesystem_state(lifecycle, fault, reason, monkeypatch, capsys):
    c = lifecycle
    path, sweep = c["gone"], c["sweep"]
    if fault == "registered":
        path = c["worktree"]
        src = c["registry"]
        src.write_text(src.read_text().replace(str(c["gone"]), str(path)))
        c["reconcile"][6] = str(path)
        path.rename(c["gone"])
    elif fault == "inventory":
        real = sweep.report_git
        def fail(repo, *args):
            if args[0] == "worktree":
                raise sweep.ProbeFailed("inventory")
            return real(repo, *args)
        monkeypatch.setattr(sweep, "report_git", fail)
    elif fault == "denied":
        real_stat = os.stat
        def denied(name, *args, **kwargs):
            if name == path.name and "dir_fd" in kwargs:
                raise PermissionError()
            return real_stat(name, *args, **kwargs)
        monkeypatch.setattr(os, "stat", denied)
    elif fault == "symlink":
        path.symlink_to(path.parent / "missing")
    elif fault == "file":
        path.touch()
        src = c["registry"]
        src.write_text(src.read_text().replace(str(path), str(path / "child")))
        c["reconcile"][6] = str(path / "child")
    else:
        path.mkdir()
    before = c["registry"].read_bytes()
    try:
        assert sweep.main(c["reconcile"]) == 1
        assert reason in capsys.readouterr().out
        assert c["registry"].read_bytes() == before
    finally:
        if fault == "registered":
            assert (c["admin"] / "gitdir").is_file()
            c["gone"].rename(path)


@pytest.mark.parametrize("bad", [
    '{"version":1,"volumes":[],"volumes":[]}', '{"version":true,"volumes":[]}',
    '{"version":2,"volumes":[]}', '{"version":1,"volumes":[],"extra":1}',
    '{"version":1,"volumes":[{"root":"/","id":""}]}',
    '{"version":1,"volumes":[{"root":"/","id":"a"},{"root":"/","id":"b"}]}',
    '{"version":1,"volumes":[{"root":"relative","id":"a"}]}',
])
def test_volume_manifest_is_closed(lifecycle, bad, capsys):
    c = lifecycle
    c["proof"].write_text(bad)
    before = c["registry"].read_bytes()
    assert c["sweep"].main(c["transfer"]) == 2
    assert not capsys.readouterr().out and c["registry"].read_bytes() == before


@pytest.mark.parametrize("pending", [False, True])
def test_admin_swap_isolates_only_changed_claim(lifecycle, monkeypatch, capsys, pending):
    c = lifecycle
    sweep, admin = c["sweep"], c["admin"]
    _append(c["registry"], c["row"][0], str(c["worktree"]), *c["row"][2:])
    saved = c["tmp"] / "old-admin"
    original = sweep.publish_journal
    args = c["transfer"][:-2]

    def swap():
        if not saved.exists():
            admin.rename(saved)
            admin.mkdir()
            for child in saved.iterdir():
                child.rename(admin / child.name)

    def after_prepare(path, data):
        original(path, data)
        swap()

    try:
        if pending:
            interrupt(dict(c, reconcile=args), "prepared")
            before = c["registry"].read_bytes(), c["dst"].read_bytes()
            swap()
            assert sweep.main(args) == 0
            assert selectors(capsys.readouterr().out) == [str(c["gone"]), str(c["worktree"])]
            assert c["registry"].read_bytes() == before[0]
            assert c["dst"].read_bytes().startswith(before[1])
            assert not (c["dst"].parent / TXN).exists()
            return
        monkeypatch.setattr(sweep, "publish_journal", after_prepare)
        assert sweep.main(args) == 1
        output = capsys.readouterr().out
        assert selectors(output) == [str(c["gone"])]
        assert results(output)[1]["reason"] == "identity_changed"
        assert transferred_rows(c["dst"])[0][1] == str(c["gone"])
        assert len(transferred_rows(c["dst"])) == 1
    finally:
        for child in admin.iterdir():
            child.rename(saved / child.name)
        admin.rename(c["tmp"] / "replacement")
        saved.rename(admin)


def test_completed_registration_survives_concurrent_reconcile(lifecycle):
    c = lifecycle
    args = [sys.executable, str(SWEEP), "register", "--registry", str(c["registry"]),
            "--repo", str(c["repo"]), "--path", str(c["worktree"]), "--kind", "worktree",
            "--seat", "seat", "--row", "live"]
    with subprocess.Popen(args, env=c["env"]) as writer:
        assert c["sweep"].main(c["reconcile"]) == 0
        assert writer.wait() == 0
    assert [r[1] for r in transferred_rows(c["registry"])] == [c["keep"][1], str(c["worktree"])]


@pytest.mark.parametrize("fault", ["short", "error"])
def test_rewrite_write_failure_preserves_claim(lifecycle, monkeypatch, fault):
    c = lifecycle
    src = c["registry"]
    before = src.read_bytes(), c["provenance"].read_bytes()
    real = os.write
    def torn(fd, data):
        if os.path.samestat(os.fstat(fd), src.stat()) and b"vanished" not in data:
            n = real(fd, data[:7])
            if fault == "error":
                raise OSError("interrupted")
            return n
        return real(fd, data)
    with monkeypatch.context() as patch:
        patch.setattr(os, "write", torn)
        assert c["sweep"].main(c["reconcile"]) == 2
    assert (src.read_bytes(), c["provenance"].read_bytes()) == before
    assert c["sweep"].main(c["reconcile"]) == 0


@pytest.mark.parametrize("fault", ["duplicate", "malformed", TXN, OUTCOMES, "busy", "unsafe"])
def test_infrastructure_failure_is_not_path_isolation(transfer_case, fault, capsys):
    c = transfer_case
    sweep = load_sweep()
    target = c["succ"]
    with target.open() as handle:
        if fault == "duplicate":
            _successor_duplicate_path(c)
        elif fault == "malformed":
            _successor_copy_relative_repo(c)
        elif fault == "busy":
            sweep.fcntl.flock(handle, sweep.fcntl.LOCK_EX)
            sweep.LOCK_TIMEOUT_SECONDS = 0
        elif fault == "unsafe":
            (target.parent / OUTCOMES).mkdir()
        else:
            private(target.parent / fault, '{"version":1,"version":1}\n')
        before = c["pred"].read_bytes(), target.read_bytes()
        assert sweep.main(["transfer", "--scratch", str(c["scratch"]), "--from", PRED,
                           "--to", SUCC, "--report-paths"]) == 2
        assert capsys.readouterr().out == ""
        assert (c["pred"].read_bytes(), target.read_bytes()) == before


def interrupt(c, boundary, registry=None):
    child = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("sweep", sys.argv[1])
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
s.mounted_id = lambda root: "expected"
at = sys.argv[2]
publish, write = s.publish_journal, s.write_image
def journal(*args):
    publish(*args)
    if args[-1]["state"] == at and (not sys.argv[3] or args[-1]["registry"] == sys.argv[3]):
        os._exit(42)
def image(fd, before, after, name):
    if at == "partial" and "registry" in name:
        def partial(handle, data):
            os.pwrite(handle, data[:9], 0)
            os._exit(42)
        os.write = partial
    write(fd, before, after, name)
    if at in name:
        os._exit(42)
s.publish_journal, s.write_image = journal, image
sys.exit(s.main(sys.argv[4:]))
"""
    result = subprocess.run([sys.executable, "-c", child, str(SWEEP), boundary, registry or "", *c["reconcile"]])
    assert result.returncode == 42


@pytest.mark.parametrize("boundary", ["prepared", "committed"])
def test_transfer_recovers_after_checkout_removed(lifecycle, boundary):
    c = lifecycle
    tree = c["gone"].parent / "temporary"
    run_git(c["repo"], "worktree", "add", "--detach", str(tree))
    _append(c["registry"], c["row"][0], str(tree), *c["row"][2:])
    source = c["registry"].read_bytes()
    dst = c["dst"]
    before = dst.read_bytes()
    args = c["transfer"][:-2]  # No volume proof: retry must carry the missing claim.
    interrupt(dict(c, reconcile=args), boundary)
    journal = dst.parent / TXN
    assert journal.is_file()
    run_git(c["repo"], "worktree", "remove", str(tree))

    assert c["sweep"].main(args) == 0, "checkout removal wedged transfer recovery"
    assert not journal.exists()
    assert c["registry"].read_bytes() == source
    carried = transferred_rows(dst)[-1]
    assert re.fullmatch(STAMP_RE, carried[-1])
    expected = "\t".join((c["row"][0], str(tree), "worktree", SUCC, "ROW", carried[-1]))
    assert dst.read_bytes() == before + (expected + "\n").encode()

    successor = dict(c, registry=dst)
    planned = plan(successor)
    assert planned.returncode == 0
    assert planned.stdout == f"gone {c['gone']}\ngone {tree}\n"
    pushed(c)
    assert register(successor).returncode == 0
    registered = dst.read_bytes()
    result = adopt(successor)
    assert result.returncode == 0 and "already registered" in result.stdout
    assert dst.read_bytes() == registered
    assert c["registry"].read_bytes() == source


@pytest.mark.parametrize("boundary", ["prepared", "inherited-roots", "partial", OUTCOMES, "committed"])
def test_rewrite_recovers_after_each_interruption(lifecycle, boundary):
    c = lifecycle
    src = c["registry"]
    def identity():
        return [(p.stat().st_ino, p.stat().st_mode) for p in (src, c["provenance"])]
    before = identity()
    interrupt(c, boundary)
    assert (src.parent / TXN).is_file()
    assert c["sweep"].main(c["reconcile"]) == 0
    assert identity() == before and not (src.parent / TXN).exists()
    assert transferred_rows(src) == [list(c["keep"])]
    assert json.loads((src.parent / OUTCOMES).read_text())["state"] == "gone"
    assert str(c["gone"]) not in c["provenance"].read_text()


@pytest.mark.parametrize("fault", ["pending", "registry", "ancestor", "bytes", "journal", "hash", "state"])
def test_pending_or_replaced_transaction_fails_closed(lifecycle, fault, capsys):
    c = lifecycle
    src = c["registry"]
    interrupt(c, "prepared")
    if fault in ("hash", "state"):
        journal = src.parent / TXN
        data = json.loads(journal.read_text())
        if fault == "hash":
            data["files"][src.name]["old_hash"] = "0" * 64
        else:
            data["state"] = "committed"
        journal.write_text(json.dumps(data))
        assert c["sweep"].main(c["transfer"]) == 2
        assert "recovery_required" in capsys.readouterr().err
        assert transferred_rows(src) == [list(c["row"]), list(c["keep"])]
        return
    if fault == "pending":
        for action in (plan, register, adopt):
            refused = action(c)
            assert refused.returncode == 2 and "recovery_required" in refused.stderr
        assert c["sweep"].main(c["reconcile"]) == 0
        return
    if fault == "registry":
        old = src.rename(src.with_suffix(".old"))
        private(src, old.read_text())
    elif fault == "ancestor":
        old = src.parent.rename(src.parent.with_name("previous"))
        src.parent.mkdir(mode=0o700)
        for path in old.iterdir():
            path.rename(src.parent / path.name)
    elif fault == "journal":
        with (src.parent / TXN).open("a") as stream:
            stream.write("!")
    else:
        _append(src, "unexpected")
    before = src.read_bytes()
    assert c["sweep"].main(c["transfer"]) == 2
    output = capsys.readouterr()
    assert not output.out and "recovery_required" in output.err
    assert src.read_bytes() == before


def add_owned_row(case, path: Path, row: str = "ROWF") -> str:
    """Append a worktree row the predecessor owns, as an inherited registry would."""
    _append(case["pred"], str(case["base"] / "repo"), str(path), "worktree", PRED,
            row, "2026-10-01T00:00:00Z")
    return str(path)


def write_launch_row(scratch: Path, label: str, cwd: Path | str) -> None:
    fields = ("2026-10-01T00:00:00Z", "launch", label, "claude", str(cwd),
              "workspace:1", "-", "123", "workspace", "-", "-", "-", "-")
    with (scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
        stream.write("\t".join(fields) + "\n")


def successor_paths(case) -> list[str]:
    return [item[1] for item in transferred_rows(case["succ"])]


def owned_paths(case) -> list[str]:
    return [path for _, path, _, _, _, _ in case["owned"]]


def test_transfer_carries_external_and_nested_claims(cleanup_case):
    case = cleanup_case
    base = case["tmp"].resolve()
    scratch = base / "scratch"
    outer = base / "external" / "builder"
    paths = [outer, outer / "dispatch" / "nested", base / "scratch-sibling" / "tree"]
    for path in paths:
        run_git(case["repo"], "worktree", "add", "--detach", str(path))
    def snapshot():
        return [(p.stat().st_ino, (p / ".git").read_bytes(), (p / "base.txt").read_bytes(),
                 Path(run_git(p, "rev-parse", "--git-dir")).stat().st_ino) for p in paths]
    before = snapshot()
    seat_registry_file(scratch, PRED, [
        (str(case["repo"]), str(p), "worktree", PRED if p in paths else "other",
         p.name, "2025-10-01T00:00:00Z") for p in [*paths, case["worktree"]]])
    target = seat_registry_file(scratch, SUCC)
    write_launch_row(scratch, "another", outer)
    done = run_transfer(scratch, report_paths=True)
    assert done.returncode == 0, done.stderr
    assert [r[1] for r in transferred_rows(target)] == selectors(done.stdout) == list(map(str, paths))
    assert snapshot() == before and case["worktree"].is_dir()


def test_transfer_resolves_a_symlinked_scratch_before_matching(transfer_case):
    """The scratch named through a symlink is the same root: rows under its
    real path are the seat's own."""
    case = transfer_case
    alias = case["base"] / "scratch-alias"
    alias.symlink_to(case["scratch"], target_is_directory=True)
    result = run_transfer(alias)
    assert result.returncode == 0, result.stderr
    assert f"cleanup_transfer: 2 rows from {PRED} to {SUCC}\n" in result.stdout
    assert successor_paths(case) == owned_paths(case)


# --- carried rows keep their provenance across handoffs ------------------

INHERITED_HEADER = "path\tfrom\trow\tcreated_at\n"


def followed_scratch(scratch: Path, label: str) -> Path:
    """The scratch of a seat launched with ``--scratch <scratch>/watch-<label>``;
    its own registry is the canonical watch child of that scratch."""
    followed = scratch / f"watch-{label}"
    seat_registry_file(followed, label)
    return followed


def inherited_record(scratch: Path, label: str) -> Path:
    return scratch / f"watch-{label}" / "inherited-roots.tsv"


def owned_rows(case, seat: str) -> list[list[str]]:
    return [[repo, path, "worktree", seat, row] for repo, path, _, _, row, _ in case["owned"]]


def hop(scratch: Path, pred: str, succ: str) -> tuple[Path, subprocess.CompletedProcess]:
    """Hand ``pred`` (whose scratch is ``scratch``) off to ``succ``, launched
    in the followed layout under it."""
    successor = followed_scratch(scratch, succ)
    return successor, run_transfer(scratch, pred=pred, succ=succ, successor_scratch=successor)


def test_followed_chain_survives_missing_source_provenance(transfer_case):
    case = transfer_case
    a = case["owned"][0]
    external = add_owned_row(case, case["base"] / "outside")
    case["owned"].append((a[0], external, *a[2:4], "ROWF", a[5]))
    b = followed_scratch(case["scratch"], SUCC)
    _append(b / f"watch-{SUCC}" / "cleanup-items.tsv", *a[:3], SUCC, *a[4:])
    first = run_transfer(case["scratch"], successor_scratch=b)
    assert first.returncode == 0, first.stderr
    record = inherited_record(b, SUCC)
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    lines = record.read_text(encoding="utf-8").split("\n")
    assert lines[0] + "\n" == INHERITED_HEADER and lines[-1] == "", lines
    entries = [line.split("\t") for line in lines[1:-1]]
    assert [item[:3] for item in entries] == [
        [path, PRED, row] for _, path, _, _, row, _ in case["owned"]
    ]
    assert all(len(item) == 4 and re.fullmatch(STAMP_RE, item[3]) for item in entries)
    record.unlink()

    c, second = hop(b, SUCC, "seat-c")
    assert second.returncode == 0, second.stderr
    assert f"cleanup_transfer: 3 rows from {SUCC} to seat-c\n" in second.stdout
    c_registry = c / "watch-seat-c" / "cleanup-items.tsv"
    assert [item[:5] for item in transferred_rows(c_registry)] == owned_rows(case, "seat-c")

    d, third = hop(c, "seat-c", "seat-d")
    assert third.returncode == 0, third.stderr
    assert "cleanup_transfer: 3 rows from seat-c to seat-d\n" in third.stdout
    assert [s.split("\t")[0] for s in inherited_record(d, "seat-d").read_text().splitlines()[1:]] == owned_paths(case)
    d_registry = d / "watch-seat-d" / "cleanup-items.tsv"
    assert [item[:5] for item in transferred_rows(d_registry)] == owned_rows(case, "seat-d")


def _record_symlinked(record: Path, base: Path) -> None:
    real = base / "planted-record.tsv"
    real.write_bytes(record.read_bytes())
    real.chmod(0o600)
    record.unlink()
    record.symlink_to(real)


def _record_mode_0644(record: Path, base: Path) -> None:
    record.chmod(0o644)


def _record_bad_header(record: Path, base: Path) -> None:
    text = record.read_text(encoding="utf-8")
    record.write_text(text.replace("created_at", "created", 1), encoding="utf-8")


def _record_torn_tail(record: Path, base: Path) -> None:
    record.write_text(record.read_text(encoding="utf-8")[:-1], encoding="utf-8")


def _record_extra_field(record: Path, base: Path) -> None:
    with record.open("a", encoding="utf-8") as stream:
        stream.write(f"{base}/x\tseat-a\tROW9\t2026-10-01T00:00:00Z\textra\n")


def _record_relative_path(record: Path, base: Path) -> None:
    with record.open("a", encoding="utf-8") as stream:
        stream.write("wt-one\tseat-a\tROW9\t2026-10-01T00:00:00Z\n")


def _record_bad_stamp(record: Path, base: Path) -> None:
    with record.open("a", encoding="utf-8") as stream:
        stream.write(f"{base}/x\tseat-a\tROW9\t2026-10-01\n")


def _record_bad_label(record: Path, base: Path) -> None:
    with record.open("a", encoding="utf-8") as stream:
        stream.write(f"{base}/x\t-seat\tROW9\t2026-10-01T00:00:00Z\n")


def _record_not_utf8(record: Path, base: Path) -> None:
    with record.open("ab") as stream:
        stream.write(b"\xff\n")


def _record_missing(record: Path, base: Path) -> None:
    record.unlink()


RECORD_SPOILS = [
    _record_symlinked, _record_mode_0644, _record_bad_header, _record_torn_tail,
    _record_extra_field, _record_relative_path, _record_bad_stamp, _record_bad_label,
    _record_not_utf8, _record_missing,
]


@pytest.mark.parametrize("spoil", RECORD_SPOILS, ids=lambda spoil: spoil.__name__.lstrip("_"))
def test_source_provenance_is_not_transfer_authority(transfer_case, spoil):
    case = transfer_case
    b, first = hop(case["scratch"], PRED, SUCC)
    assert first.returncode == 0, first.stderr
    spoil(inherited_record(b, SUCC), case["base"])
    c, second = hop(b, SUCC, "seat-c")
    assert second.returncode == 0, second.stderr
    assert [r[:5] for r in transferred_rows(c / "watch-seat-c" / "cleanup-items.tsv")] == owned_rows(case, "seat-c")


def _target_symlinked(record: Path, base: Path) -> str:
    real = base / "planted-record.tsv"
    real.write_text("", encoding="utf-8")
    real.chmod(0o600)
    record.symlink_to(real)
    return "cannot open"


def _target_mode_0644(record: Path, base: Path) -> str:
    record.write_text(INHERITED_HEADER, encoding="utf-8")
    record.chmod(0o644)
    return "mode 0644, expected 0600"


def _target_malformed(record: Path, base: Path) -> str:
    record.write_text("path\tfrom\trow\n", encoding="utf-8")
    record.chmod(0o600)
    return "malformed record"


def _target_directory(record: Path, base: Path) -> str:
    record.mkdir()
    return "cannot open"


@pytest.mark.parametrize(
    "spoil",
    [_target_symlinked, _target_mode_0644, _target_malformed, _target_directory],
    ids=lambda spoil: spoil.__name__.lstrip("_"),
)
def test_transfer_refuses_an_untrusted_successor_record_and_appends_nothing(
    transfer_case, spoil
):
    case = transfer_case
    record = case["succ"].parent / "inherited-roots.tsv"
    reason = spoil(record, case["base"])
    before = case["succ"].read_bytes()
    result = run_transfer(case["scratch"])
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == ""
    assert result.stderr.startswith(
        f"worktree-sweep: cleanup_transfer refused: successor inherited-roots record "
        f"{record}: {reason}"
    ), result.stderr
    assert case["succ"].read_bytes() == before


def test_transfer_refuses_the_same_seat_as_predecessor_and_successor(transfer_case):
    case = transfer_case
    before = case["pred"].read_bytes()
    result = run_transfer(case["scratch"], pred=PRED, succ=PRED)
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stdout == ""
    assert result.stderr == (
        "worktree-sweep: cleanup_transfer refused: predecessor and successor are the same seat\n"
    )
    assert case["pred"].read_bytes() == before


def load_sweep():
    spec = importlib.util.spec_from_file_location("worktree_sweep_under_test", SWEEP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def transfer_in_process(case, capsys):
    sweep = load_sweep()
    code = sweep.main(
        ["transfer", "--scratch", str(case["scratch"]), "--from", PRED, "--to", SUCC]
    )
    return code, capsys.readouterr()


def test_transfer_refuses_a_registry_directory_owned_by_another_user(
    transfer_case, monkeypatch, capsys
):
    case = transfer_case
    before = case["succ"].read_bytes()
    real_uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real_uid + 1)
    code, captured = transfer_in_process(case, capsys)
    assert code == 2
    assert captured.out == ""
    assert captured.err == (
        f"worktree-sweep: cleanup_transfer refused: predecessor registry {case['pred']}: "
        "directory not owned by the current user\n"
    )
    assert case["succ"].read_bytes() == before


def test_transfer_refuses_a_registry_file_owned_by_another_user(
    transfer_case, monkeypatch, capsys
):
    case = transfer_case
    before = case["succ"].read_bytes()
    real_fstat = os.fstat

    def foreign_fstat(descriptor):
        info = real_fstat(descriptor)
        values = list(info[:10])
        values[4] = info.st_uid + 1
        return os.stat_result(values)

    monkeypatch.setattr(os, "fstat", foreign_fstat)
    code, captured = transfer_in_process(case, capsys)
    assert code == 2
    assert captured.out == ""
    assert captured.err == (
        f"worktree-sweep: cleanup_transfer refused: predecessor registry {case['pred']}: "
        "not owned by the current user\n"
    )
    assert case["succ"].read_bytes() == before


@pytest.mark.parametrize("failure", ["short", "error"])
def test_transfer_cuts_a_torn_append_back_to_the_original_registry(
    transfer_case, monkeypatch, capsys, failure
):
    case = transfer_case
    before = case["succ"].read_bytes()
    real_write = os.write

    # Match the registry bytes, not the JSON-escaped journal image.
    def torn_write(descriptor, data):
        if f"\tworktree\t{SUCC}\t".encode() not in bytes(data):
            return real_write(descriptor, data)
        written = real_write(descriptor, bytes(data)[:7])
        if failure == "error":
            raise OSError(28, "No space left on device")
        return written

    # An external claim is subject to the same rollback.
    add_owned_row(case, case["base"] / "pytest-fixture" / "wt")
    monkeypatch.setattr(os, "write", torn_write)
    code, captured = transfer_in_process(case, capsys)
    assert code == 2
    assert captured.out == ""
    if failure == "short":
        assert captured.err == (
            f"worktree-sweep: cleanup_transfer refused: successor registry {case['succ']}: "
            "short write; nothing appended\n"
        )
    else:
        assert captured.err == "worktree-sweep: [Errno 28] No space left on device\n"
    assert case["succ"].read_bytes() == before
    # The inherited-roots record written before the registry append is cut
    # back with it: created empty here, and empty again.
    assert (case["succ"].parent / "inherited-roots.tsv").read_bytes() == b""


@pytest.mark.parametrize("failure", ["short", "error"])
def test_transfer_appends_no_row_when_the_inherited_record_write_fails(
    transfer_case, monkeypatch, capsys, failure
):
    case = transfer_case
    record = case["succ"].parent / "inherited-roots.tsv"
    record.write_text("path\tfrom\trow\tcreated_at\n", encoding="utf-8")
    record.chmod(0o600)
    before = case["succ"].read_bytes()
    before_record = record.read_bytes()
    real_write = os.write

    def torn_write(descriptor, data):
        if f"\t{PRED}\tROW1\t".encode() not in bytes(data):
            return real_write(descriptor, data)
        written = real_write(descriptor, bytes(data)[:7])
        if failure == "error":
            raise OSError(28, "No space left on device")
        return written

    monkeypatch.setattr(os, "write", torn_write)
    code, captured = transfer_in_process(case, capsys)
    assert code == 2
    assert captured.out == ""
    if failure == "short":
        assert captured.err == (
            "worktree-sweep: cleanup_transfer refused: successor inherited-roots record "
            f"{record}: short write; nothing appended\n"
        )
    else:
        assert captured.err == "worktree-sweep: [Errno 28] No space left on device\n"
    assert case["succ"].read_bytes() == before
    assert record.read_bytes() == before_record


# A seam for the sweep, run in front of it. It does nothing unless SEAM_LOG
# names one of its arguments; then it runs the sweep in-process with one patch,
# chosen by SEAM_MODE:
#  - foreign-append: the first write to the log lands half the line, a second
#    appender that takes no lock then adds SEAM_RECORD, and the next write
#    fails, leaving a complete record after the fragment.
#  - flock-as-linux: flock on a non-regular file succeeds, as it does on
#    Linux. macOS refuses flock on a FIFO, which would hide the regular-file
#    check behind the lock.
SEAM_SHIM = """#!{python}
import errno, fcntl, os, runpy, stat, sys
real = {real!r}
argv = sys.argv[1:]
log, mode = os.environ.get("SEAM_LOG"), os.environ.get("SEAM_MODE")
if not (log and mode and log in argv):
    os.execv(real, [real] + argv)
if mode == "foreign-append":
    target = os.stat(log)
    real_write = os.write
    calls = []

    def write(fd, data):
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != (target.st_dev, target.st_ino):
            return real_write(fd, data)
        calls.append(fd)
        if len(calls) > 1:
            raise OSError(errno.EFBIG, "File too large")
        written = real_write(fd, bytes(data[: len(data) // 2]))
        other = os.open(log, os.O_WRONLY | os.O_APPEND)
        try:
            real_write(other, os.environ["SEAM_RECORD"].encode())
        finally:
            os.close(other)
        return written

    os.write = write
else:
    real_flock = fcntl.flock

    def flock(fd, operation):
        try:
            return real_flock(fd, operation)
        except OSError as exc:
            if exc.errno not in (errno.ENOTSUP, errno.EOPNOTSUPP):
                raise
            if stat.S_ISREG(os.fstat(fd).st_mode):
                raise

    fcntl.flock = flock
if "-c" in argv:
    at = argv.index("-c")
    sys.argv = ["-c"] + argv[at + 2:]
    exec(compile(argv[at + 1], "<string>", "exec"), {{"__name__": "__main__"}})
else:
    sys.argv = argv
    runpy.run_path(argv[0], run_name="__main__")
"""


def _plan_with_log(case, log: Path, seam: dict[str, str] | None = None):
    args = ["plan", "--registry", str(case["registry"]), "--row", "ROW",
            "--cleanup-log", str(log)]
    if seam is None:
        return invoke(case, *args)
    shim = case["tmp"] / "seam.py"
    shim.write_text(
        SEAM_SHIM.format(python=sys.executable, real=shutil.which("python3")),
        encoding="utf-8",
    )
    return subprocess.run(
        [sys.executable, str(shim), str(SWEEP), *args], text=True,
        capture_output=True, check=False,
        env={**case["env"], "SEAM_LOG": str(log), **seam},
    )


def test_a_foreign_append_during_a_failed_write_survives(cleanup_case):
    """A writer that skips the lock appends a whole line after this writer's
    half line, then this writer's write fails. Nothing is cut: the prior
    content, this writer's fragment and the other line all stay."""
    case = cleanup_case
    assert register(case).returncode == 0
    log = case["tmp"] / "cleanup.log"
    prefix = b"2026-01-01T00:00:00Z worktree-sweep plan kept /pad: pad\n"
    foreign = "2026-01-01T00:00:00Z worktree-sweep plan kept /foreign: foreign\n"
    logged = _plan_with_log(case, case["tmp"] / "working.log")
    assert logged.stdout == f"kept {case['worktree']}: unpushed commits\n"
    log.write_bytes(prefix)
    raced = _plan_with_log(
        case, log, {"SEAM_MODE": "foreign-append", "SEAM_RECORD": foreign}
    )
    assert (raced.returncode, raced.stdout, raced.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )
    body = log.read_bytes()
    assert body.startswith(prefix)
    assert body.endswith(foreign.encode())
    # This writer's half line is still there, between the two whole lines.
    fragment = body[len(prefix):-len(foreign)]
    assert b" worktree-sweep " in fragment and b"\n" not in fragment


def test_a_busy_log_lock_drops_the_line(cleanup_case):
    """Another appender holds the lock: the line is dropped, nothing waits,
    and exit code, stdout and stderr match the unlocked run."""
    import fcntl

    case = cleanup_case
    assert register(case).returncode == 0
    log = case["tmp"] / "cleanup.log"
    logged = _plan_with_log(case, log)
    assert kept_lines(log) == [f"{case['worktree']}: unpushed commits"]
    before = log.read_bytes()
    holder = os.open(log, os.O_RDONLY)
    try:
        fcntl.flock(holder, fcntl.LOCK_EX)
        busy = _plan_with_log(case, log)
    finally:
        os.close(holder)
    assert log.read_bytes() == before
    assert (busy.returncode, busy.stdout, busy.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )


def test_a_fifo_log_with_a_reader_gets_nothing(cleanup_case):
    """A FIFO with a reader opens without error, so this reaches the
    regular-file check. The writer opens with O_NONBLOCK, so the open never
    waits on a FIFO; the reader is open first all the same."""
    case = cleanup_case
    assert register(case).returncode == 0
    logged = _plan_with_log(case, case["tmp"] / "working.log")
    assert logged.stdout == f"kept {case['worktree']}: unpushed commits\n"
    fifo = case["tmp"] / "cleanup.fifo"
    os.mkfifo(fifo)
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        dropped = _plan_with_log(case, fifo, {"SEAM_MODE": "flock-as-linux"})
        try:
            got = os.read(reader, 65536)
        except BlockingIOError:
            got = b""
    finally:
        os.close(reader)
    assert got == b""
    assert (dropped.returncode, dropped.stdout, dropped.stderr) == (
        logged.returncode, logged.stdout, logged.stderr
    )


@pytest.fixture
def fleet(cleanup_case):
    case = cleanup_case
    root = case["tmp"].resolve() / "lane"
    repo = case["repo"]
    tree = root / "build" / "one"
    tree.parent.mkdir(parents=True)
    run_git(repo, "worktree", "move", str(case["worktree"]), str(tree))
    stamp = "2026-10-01T00:00:00Z"
    row = (str(repo), str(tree), "worktree", PRED, "ROW", stamp)
    seat_registry_file(root, PRED, [row, (
        str(repo), str(root / "old"), "worktree", PRED, "OLD", stamp,
    )])
    seat_registry_file(root, SUCC, [
        (*row[:3], SUCC, "ROW", stamp),
        (str(repo), str(root / "removed"), "worktree", SUCC, "OLD", stamp),
    ])
    inherited_record(root, SUCC).write_text(INHERITED_HEADER + f"{tree}\t{PRED}\tROW\t{stamp}\n")
    (root / "cleanup.log").write_text(
        f"{stamp} worktree-sweep plan kept {tree}: first\n"
        f"{stamp} worktree-sweep plan kept {tree}: last\n"
    )
    return case, root, tree


def test_report_owned(fleet):
    case, root, tree = fleet
    result = invoke(case, "report", "--root", str(root))
    assert result.returncode == 0, result.stderr
    assert f"path={tree}\towner=seat-b\tlifecycle=transferred" in result.stdout
    assert "eligibility=unverified" in result.stdout
    assert "plan kept " + str(tree) + ": last" in result.stdout
    assert f"path={root}/removed\towner=seat-b\tlifecycle=gone" in result.stdout
    assert f"path={root}/old\towner=seat-a\tlifecycle=gone" in result.stdout
    assert "count=3" in result.stdout


def test_report_inventory(fleet):
    case, root, tree = fleet
    other = root.parent / "other"
    other.mkdir()
    stray = other / "loose"
    run_git(case["repo"], "worktree", "add", "-q", "--detach", str(stray))
    handback = other / "handback"
    handback.mkdir()
    (handback / "note").write_bytes(b"abc")
    (handback / "link").symlink_to(tree)
    result = invoke(case, "report", "--root", str(root), "--root", str(other))
    assert result.returncode == 1, result.stderr
    owned, rest = result.stdout.split("[unregistered]")
    loose, artifacts = rest.split("[artifacts]")
    assert str(tree) in owned
    assert f"path={stray}\towner=-\tlifecycle=unregistered" in loose
    assert "detached HEAD" in loose
    assert f"path={handback}\t" in artifacts
    assert "\tbytes=3\n" in artifacts
    assert "count=5" in artifacts


def test_report_list_only(fleet):
    case, root, tree = fleet
    stray = root / "stale"
    run_git(case["repo"], "worktree", "add", "-q", "--detach", str(stray))
    stray.rename(root.parent / "moved")
    result = invoke(case, "report", "--root", str(root))
    assert result.returncode == 1, result.stderr
    assert f"path={stray}\towner=-\tlifecycle=gone" in result.stdout.split("[unregistered]")[1]


def test_report_volumes(tmp_path, monkeypatch, capsys):
    sweep = load_sweep()
    volumes = tmp_path / "volumes"
    scratch = volumes / "ext1" / "work"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sweep, "VOLUMES_ROOT", volumes.resolve())
    for work in (tmp_path / "work", scratch):
        lane = work / "la-lane"
        lane.mkdir(parents=True)
        (lane / "events").write_bytes(b"abc")
    assert sweep.main(["report"]) == 1
    output = capsys.readouterr().out
    assert "summary volume=home count=1 bytes=3" in output
    assert "summary volume=ext1 count=1 bytes=3" in output


def test_report_read_only(fleet, monkeypatch):
    case, root, tree = fleet
    sweep = load_sweep()
    run = subprocess.run

    def local_only(argv, **kwargs):
        assert argv[0] == "git" and not {"fetch", "remote", "ls-remote", "push"}.intersection(argv)
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == ""
        return run(argv, **kwargs)

    def snapshot():
        return {p: hashlib.sha256(p.read_bytes()).digest()
                for p in case["tmp"].rglob("*") if p.is_file()}

    (tree / "base.txt").write_text("dirty")
    monkeypatch.setattr(subprocess, "run", local_only)
    before = snapshot()
    assert sweep.main(["report", "--root", str(root)]) == 0
    assert snapshot() == before


def test_report_deadline(fleet, monkeypatch, capsys):
    _, root, tree = fleet
    sweep = load_sweep()
    size = sweep.report_size

    def slow(path, *args):
        if path == tree:
            time.sleep(1)
        return size(path, *args)

    monkeypatch.setattr(sweep, "report_size", slow)
    monkeypatch.setattr(sweep, "REPORT_SECONDS", 0.4)
    assert sweep.main(["report", "--root", str(root)]) == 2
    output = capsys.readouterr().out
    assert f"{tree}: deadline" in output
    assert "bytes=size_unknown" in output
    assert "lifecycle=gone" in output


def test_report_claim_beats_artifact(fleet):
    case, root, _ = fleet
    plain = root / "old"
    plain.mkdir()
    result = invoke(case, "report", "--root", str(root))
    owned = result.stdout.partition("[unregistered]")[0]
    assert f"path={plain}\towner=seat-a\tlifecycle=unverified" in owned, "lost plain directory claim"
    assert result.returncode == 0, result.stdout


def test_report_claim_survives_git_deadline(fleet, monkeypatch, capsys):
    _, root, tree = fleet
    sweep = load_sweep()
    git = sweep.report_git

    def slow(path, *args, **kwargs):
        if path == tree:
            time.sleep(2)
        return git(path, *args, **kwargs)

    monkeypatch.setattr(sweep, "report_git", slow)
    monkeypatch.setattr(sweep, "REPORT_SECONDS", 1)
    assert sweep.main(["report", "--root", str(root)]) == 2
    output = capsys.readouterr().out
    assert f"{tree}: deadline" in output
    owned = output.partition("[unregistered]")[0]
    assert f"path={tree}\towner=seat-b\tlifecycle=unverified" in owned, "lost successor on timeout"


def test_report_claim_survives_failed_listing(fleet, monkeypatch, capsys):
    _, root, tree = fleet
    sweep = load_sweep()
    git = sweep.report_git

    def failed_listing(path, *args, **kwargs):
        if args[0] == "worktree":
            raise sweep.ProbeFailed("listing failed")
        return git(path, *args, **kwargs)

    monkeypatch.setattr(sweep, "report_git", failed_listing)
    assert sweep.main(["report", "--root", str(root)]) == 2
    owned = capsys.readouterr().out.partition("[unregistered]")[0]
    assert f"path={tree}\towner=seat-b\tlifecycle=unverified" in owned, "lost claim on listing error"


def test_report_unreadable_registry(cleanup_case):
    case = cleanup_case
    root = case["tmp"].resolve() / "lane"
    root.mkdir()
    tree = root / "wt"
    run_git(case["repo"], "worktree", "move", str(case["worktree"]), str(tree))
    (root / "cleanup-items.tsv").symlink_to(case["registry"])
    result = invoke(case, "report", "--root", str(root))
    assert result.returncode == 2
    unknown = result.stdout.partition("[unverified]")[2]
    assert f"path={tree}\towner=-\tlifecycle=unverified" in unknown, "ownership not established"


def test_report_disables_fsmonitor(fleet):
    case, root, tree = fleet
    marker = case["tmp"] / "monitor-ran"
    monitor = case["tmp"] / "monitor"
    monitor.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\n")
    monitor.chmod(0o755)
    run_git(tree, "config", "core.fsmonitor", str(monitor))
    result = invoke(case, "report", "--root", str(root))
    assert not marker.exists(), "report ran fsmonitor"
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("driver", ["clean", "process"])
def test_report_refuses_configured_filter(fleet, driver):
    case, root, tree = fleet
    marker = case["tmp"] / "filter-ran"
    (tree / ".gitattributes").write_text("base.txt filter=fixture\n")
    (tree / "base.txt").write_text("edit\n")
    os.utime(tree / "base.txt", (1, 1))
    run_git(tree, "config", f"filter.fixture.{driver}", f"touch {shlex.quote(str(marker))}")
    result = invoke(case, "report", "--root", str(root))
    assert not marker.exists(), "report ran configured filter"
    assert "eligibility=unverified: configured filter" in result.stdout, "missing filter warning"
    assert result.returncode == 0, result.stdout


class Owner:
    """Disposable external caller. Only call() executes the proposed Git operation."""

    def __init__(self, c, patch, capture):
        self.c, self.capture, self.s = c, capture, load_sweep()
        self.root, self.registry = c["tmp"].resolve(), c["registry"]
        self.path, self.repo = c["worktree"], c["repo"]
        self.admin = Path(run_git(self.path, "rev-parse", "--git-dir"))
        self.file = self.root / "owner"
        self.volume = {"root": str(self.root), "id": "expected"}
        self.proof = private(self.root / "volumes", json.dumps(dict(version=1, volumes=[self.volume])))
        self.patch = patch
        patch.setattr(self.s, "mounted_id", lambda root: "expected")
        for key in ("PATH", "CLEANUP_GUARD", "GUARD_LOG"):
            patch.setenv(key, c["env"][key])
        self.actor("seat", self.registry)
        self.context = dict(version=1, volume=self.volume, repository="org/project", branch="feature",
                            purpose="work", review_id=None, pr=None, coverage="complete",
                            consumers=[dict(id="builder", state="active", evidence=None)])
        self.argv = ["git", "-C", str(self.repo), "worktree", "remove", str(self.path)]

    def actor(self, seat, registry):
        self.patch.setenv("CLEANUP_SEAT", seat)
        self.patch.setenv("CLEANUP_ITEMS_REGISTRY", str(registry))
        self.reg = ["--registry", str(registry), "--seat", seat]

    def run(self, code, *args):
        actual = self.s.main(list(map(str, args)))
        out, err = self.capture.readouterr()
        assert actual == code, (out, err)
        if code:
            assert "git -C " not in out
        return out + err

    def bind(self, code=0):
        data = private(self.root / "input", json.dumps(self.context))
        return self.run(code, "record-context", *self.reg, "--path", self.path,
                        "--input", data, "--owner-file", self.file)

    def event(self, event="builder-handback", key="start", release=("builder",), extra=(), code=1):
        return self.run(code, "lifecycle", "--owner-file", self.file, "--event", event,
                        "--event-id", key, *(x for name in release for x in ("--release", name)),
                        "--volume-proof", self.proof, *extra)

    def prepare(self, code=0, key="start"):
        out = self.run(code, "prepare-remove", *self.reg, "--path", self.path,
                       "--event-id", key, "--volume-proof", self.proof)
        if not code:
            assert shlex.join(self.argv) in out.splitlines()
            self.attempt = json.loads(self.pending.read_text())["data"]["attempt"]
        return out

    @property
    def pending(self):
        return self.registry.with_name("cleanup-removal-pending.json")

    def records(self):
        return [json.loads(x) for x in self.registry.with_name("cleanup-removals.jsonl").read_text().splitlines()]

    def receipts(self):
        return [r for r in self.records() if r["type"] == "outcome" and r["data"]["state"] == "removed"]

    def call(self):
        assert self.pending.exists()
        subprocess.run(self.argv, cwd=self.repo, check=True)
        assert not self.path.exists() and not self.admin.exists()

    def finish(self, code=0, **kw):
        result = dict(version=1, attempt=self.attempt, argv=self.argv, cwd=str(self.repo),
                      disposition="exited", exit_code=0, diagnostic="")
        result.update(kw)
        data = private(self.root / "result", json.dumps(result))
        return self.run(code, "finish-remove", *self.reg, "--attempt", self.attempt,
                        "--volume-proof", self.proof, "--result", data)


@pytest.fixture
def owner(cleanup_case, monkeypatch, capsys):
    pushed(cleanup_case)
    assert register(cleanup_case).returncode == 0
    return Owner(cleanup_case, monkeypatch, capsys)


def test_removal_lifecycle_requires_external_call(owner):
    o = owner
    o.bind()
    o.event()
    o.prepare()
    assert o.path.exists() and o.admin.exists() and registry_rows(o.c) and not o.receipts()
    assert "postverify_failed" in o.finish(1)
    assert o.path.exists() and o.admin.exists() and registry_rows(o.c) and not o.receipts()
    o.event(key="retry")
    o.prepare(key="retry")
    o.call()
    assert "removed" in o.finish()
    assert not registry_rows(o.c) and not o.pending.exists()
    o.finish()
    assert [r["data"]["attempt"] for r in o.receipts()] == [o.attempt]


def named(o, **overrides):
    o.context["pr"] = dict(repository="org/project", number=91, head_ref="feature", final_head=None)
    pr = dict(number=91, state="MERGED", isDraft=False, headRefName="feature",
              headRefOid=run_git(o.path, "rev-parse", "HEAD"), url="https://github.com/org/project/pull/91")
    pr.update(overrides)
    o.patch.setenv("GH_VIEW", json.dumps(pr))


@pytest.mark.parametrize("case", ["equal", "ancestor", "later", "repository", "number", "branch",
                                   "OPEN", "draft", "CLOSED", "failure", "malformed"])
def test_named_pr_squash_final_head_policy(cleanup_case, monkeypatch, capsys, case):
    c = cleanup_case
    final = update_branch_and_squash_merge(c, fetch_final_head=False)
    o = Owner(c, monkeypatch, capsys)
    assert register(c).returncode == 0
    if case == "equal":
        run_git(o.repo, "fetch", "origin", final)
        run_git(o.path, "merge", "--ff-only", final)
    if case == "later":
        run_git(o.path, "commit", "--allow-empty", "-m", "later")
    if case == "failure":
        monkeypatch.setenv("GH_FAIL", "1")
    changes = {"repository": dict(url="https://github.com/org/other/pull/91"), "number": dict(number=92),
               "branch": dict(headRefName="other"), "draft": dict(isDraft=True),
               "OPEN": dict(state="OPEN"), "CLOSED": dict(state="CLOSED"), "malformed": dict(isDraft=0)}
    named(o, headRefOid=final, **changes.get(case, {}))
    o.bind()
    o.event()
    code = 0 if case in ("equal", "ancestor") else 1 if case in ("later", "OPEN", "draft", "CLOSED") else 2
    assert plan(c, env=os.environ).stdout.startswith("git -C ") == (code == 0)
    assert adopt(c, env=os.environ).stdout.startswith("adopted ") == (code == 0)
    o.prepare(code)


@pytest.mark.parametrize("case", ["closed", "abandoned", "pushed", "stale", "self", "local"])
def test_abandonment_and_no_pr_require_live_preservation(owner, case):
    o = owner
    if case in ("closed", "abandoned"):
        named(o, state="CLOSED")
    if case == "stale":
        force_push_feature_away(o.c)
    if case == "self":
        run_git(o.path, "remote", "set-url", "origin", str(o.repo))
    if case == "local":
        run_git(o.path, "commit", "--allow-empty", "-m", "local")
    o.bind()
    if case == "abandoned":
        data = dict(version=1, generation=json.loads(o.file.read_text())["generation"], evidence="returned")
        o.event("abandon", extra=["--abandonment", private(o.root / "abandon", json.dumps(data))])
    else:
        o.event()
    o.prepare(0 if case in ("abandoned", "pushed") else 1)


@pytest.mark.parametrize("fault", ["staged", "unstaged", "untracked", "conflict", "locked", "rebase-merge",
                                   "MERGE_HEAD", "sequencer", "ignored", "nested", "callback"])
def test_preparation_protects_unsaved_and_in_progress_work(owner, fault):
    o = owner
    o.bind()
    o.event()
    payload = o.path / "feature.txt"
    if fault in ("staged", "unstaged", "untracked", "ignored"):
        if fault in ("untracked", "ignored"):
            payload = o.path / "scratch"
        if fault == "ignored":
            (o.repo / ".git/info/exclude").write_text("scratch\n")
        payload.write_text("mine")
        if fault == "staged":
            run_git(o.path, "add", ".")
    elif fault == "conflict":
        oid = run_git(o.path, "rev-parse", "HEAD:feature.txt")
        subprocess.run(["git", "-C", str(o.path), "update-index", "--index-info"], check=True,
                       input=f"0 {'0'*40}\tfeature.txt\n100644 {oid} 2\tfeature.txt\n", text=True)
    elif fault == "nested":
        run_git(o.path, "init", "-q", "child")
    elif fault == "callback":
        o.patch.setattr(o.s, "guard_reason", lambda *a: (o.path / "late").touch())
    else:
        (o.admin / fault).touch()
    before = payload.read_bytes()
    if fault != "callback":
        o.patch.setattr(o.s, "guard_reason", lambda *a: None)
    output = o.prepare(1)
    if fault == "ignored":
        assert "ignored_unknown" in output
    if fault == "nested":
        assert "nested_protected" in output
    assert payload.read_bytes() == before and o.admin.exists() and registry_rows(o.c)


@pytest.mark.parametrize("case", ["review", "temporary", "work", "active", "unknown", "open", "missing"])
def test_use_release_and_detached_context(owner, case):
    o = owner
    run_git(o.path, "switch", "--detach")
    o.context.update(purpose="temporary" if case == "temporary" else "work" if case == "work" else "review",
                     review_id="review-1")
    if case == "active":
        o.context["consumers"].append(dict(id="reader", state="active", evidence=None))
    if case == "unknown":
        o.context["coverage"] = "unknown"
    if case == "open":
        named(o, state="OPEN")
    if case == "missing":
        assert "context_missing" in o.prepare(2)
        return
    o.bind()
    o.event()
    o.prepare(0 if case in ("review", "temporary") else 1)


@pytest.mark.parametrize("fault", ["offline", "wrong", "permission", "symlink", "ancestor", "file",
                                   "checkout", "admin", "common", "repo", "current", "cwd"])
def test_identity_volume_and_path_reuse_fail_closed(owner, fault):
    o = owner
    if fault in ("ancestor", "file"):
        o = second_tree(o, o.root / "container" / "linked")
    o.bind()
    o.event()
    if fault in ("offline", "wrong"):
        o.patch.setattr(o.s, "mounted_id", lambda root: None if fault == "offline" else fault)
    elif fault == "permission":
        def denied(*args):
            raise PermissionError
        o.patch.setattr(o.s, "inventory", denied)
    elif fault in ("current", "cwd"):
        child = o.path / "child"
        child.mkdir()
        o.patch.chdir(o.path if fault == "current" else child)
    elif fault in ("ancestor", "file"):
        o.path.parent.rename(o.root / "original")
        if fault == "ancestor":
            o.path.parent.symlink_to(o.root / "original")
        else:
            o.path.parent.touch()
    else:
        target = {"admin": o.admin, "common": o.repo / ".git", "repo": o.repo}.get(fault, o.path)
        original = o.root / "original"
        target.rename(original)
        if fault == "symlink":
            target.symlink_to(original)
        else:
            shutil.copytree(original, target)
    o.prepare(1)
    assert registry_rows(o.c) and not o.receipts()


@pytest.mark.parametrize("fault", ["deny", "absent", "no_opinion", "malformed", "guard_denied",
                                   "sandbox_denied", "git_refused"])
def test_guard_denial_and_git_refusal_never_retry(owner, fault):
    o = owner
    o.bind()
    o.event()
    if fault in ("deny", "absent", "no_opinion", "malformed"):
        if fault == "deny":
            o.patch.setenv("GUARD_DENY", "1")
        elif fault == "absent":
            o.patch.setenv("CLEANUP_GUARD", str(o.root / "missing"))
        else:
            o.c["guard"].write_text("#!/bin/sh\ncat >/dev/null\necho '" + json.dumps(dict(decision=fault, reason="stop")) + "'\n")
        o.prepare(1 if fault == "deny" else 2)
        assert o.records()[-1]["data"]["reason"] == ("guard_denied" if fault == "deny" else "guard_unavailable")
    else:
        o.prepare()
        if fault == "git_refused":
            o.call()
            o.finish(1, exit_code=1, diagnostic="stop")
        else:
            o.finish(1, disposition=fault, exit_code=None, diagnostic="stop")
        assert o.records()[-1]["data"]["evidence"]["execution"]["diagnostic"] == "stop"
    o.prepare(2)
    assert registry_rows(o.c) and not o.receipts()


@pytest.mark.parametrize("fault", ["noop", "admin", "folder", "listing", "offline", "replacement"])
def test_postverification_requires_both_absences(owner, fault):
    o = owner
    o.bind()
    o.event()
    o.prepare()
    if fault == "admin":
        o.path.rename(o.root / "saved")
    elif fault != "noop":
        o.call()
        if fault == "folder":
            o.path.mkdir()
        if fault == "listing":
            read = o.s.report_git
            def incomplete(repo, *args, **kwargs):
                if args[:2] == ("worktree", "list"):
                    return ""
                return read(repo, *args, **kwargs)
            o.patch.setattr(o.s, "report_git", incomplete)
        if fault == "offline":
            o.patch.setattr(o.s, "mounted_id", lambda root: None)
        if fault == "replacement":
            run_git(o.repo, "worktree", "add", "--detach", str(o.path))
    output = o.finish(2 if fault == "listing" else 1)
    if fault in ("admin", "folder"):
        assert ("git_metadata_remaining" if fault == "admin" else "unknown_data") in output
    assert registry_rows(o.c) and not o.receipts()


def second_tree(o, path):
    run_git(o.repo, "worktree", "add", "--detach", str(path))
    assert register(o.c, path=path).returncode == 0
    child = Owner(dict(o.c, worktree=path), o.patch, o.capture)
    child.file = o.root / "second"
    child.context["purpose"] = "temporary"
    child.bind()
    return child


def test_retry_is_owner_event_scoped(owner):
    o = owner
    o.bind()
    o.event()
    before = o.records()
    o.event()
    assert o.records() == before
    o.patch.setenv("GH_OPEN", "4")
    assert "open_pr" in o.prepare(1)
    o.patch.delenv("GH_OPEN")
    o.prepare(2)
    other = second_tree(o, o.root / "second-tree")
    _append(o.registry, str(o.repo), str(o.root / "unrelated"), "worktree", "seat", "ROW", "2025-01-01T00:00:00Z")
    out = other.event("lane-close", "next")
    assert str(o.path) in out and "unrelated" not in out
    o.prepare(key="next")
    o.call()
    assert str(other.path) in o.finish(1)
    assert other.path.exists()


def test_nested_candidates_protect_parent(owner):
    o = owner
    o.bind()
    o.event()
    child = second_tree(o, o.path / "nested")
    out = child.event(key="nested")
    assert out.index(str(child.path) + '"') < out.index(str(o.path) + '"')
    assert "nested_protected" in o.prepare(1, "nested")
    child.prepare(key="nested")
    child.call()
    assert str(o.path) in child.finish(1)
    assert o.path.exists()
    run_git(o.path, "init", "-q", "unknown")
    o.event(key="again")
    assert "nested_protected" in o.prepare(1, "again")


@pytest.mark.parametrize("verb", ["plan", "record-context", "prepare-remove"])
@pytest.mark.parametrize("kind", ["bound", "legacy", "recovered", "context"])
def test_source_refuses_after_transfer(owner, kind, verb):
    o = owner
    if kind == "legacy":
        births(o.c).rename(o.root / "unused")
    if kind == "context":
        o.bind()
        o.event()
    dest = seat_registry_file(o.root, SUCC)
    move = ["transfer", "--scratch", str(o.root), "--from", "seat", "--to", SUCC]
    if kind == "recovered":
        interrupt(dict(reconcile=move), "committed", dest)
        other = dict(o.c, registry=dest)
        registration(invoke(other, *creation(other, branch="feature", seat=SUCC, path=o.path)),
                     provenance="observed-legacy")
    else:
        o.run(0, *move)
    if verb == "plan":
        result = invoke(o.c, "plan", *o.reg)
        assert result.returncode == 2 and "owner_mismatch" in result.stderr, "source still plans"
        assert "worktree remove" not in result.stdout
        assert not o.c["guard_log"].exists(), "forwarded claim reached guard"
    elif verb == "record-context":
        assert "owner_mismatch" in o.bind(2), "source can record context"
    else:
        assert "owner_mismatch" in o.prepare(2), "prepare did not check ownership"
        assert not o.pending.exists()


def test_source_cannot_readopt_after_transfer(owner):
    o = owner
    seat_registry_file(o.root, SUCC)
    o.run(0, "transfer", "--scratch", o.root, "--from", "seat", "--to", SUCC)
    result = adopt(o.c)
    assert result.returncode == 2 and "owner_mismatch" in result.stderr, "source re-adopted"


def test_plan_rechecks_transfer_after_guard(owner):
    o = owner
    seat_registry_file(o.root, SUCC)
    guard = o.s.guard_reason

    def transfer(*args):
        reason = guard(*args)
        assert run_transfer(o.root, pred="seat", succ=SUCC).returncode == 0
        return reason

    o.patch.setattr(o.s, "guard_reason", transfer)
    assert "owner_mismatch" in o.run(2, "plan", *o.reg)


@pytest.mark.parametrize("kind", ["carried", "held", "reseated"])
def test_transfer_forwards_context_without_dual_authority(owner, kind):
    o = owner
    o.bind()
    o.event()
    o.patch.setenv("GH_OPEN", "1")
    o.prepare(1)
    o.patch.delenv("GH_OPEN")
    row = registry_rows(o.c)[0]
    dest = seat_registry_file(o.root, SUCC, [] if kind == "carried" else [
        row if kind == "reseated" else [*row[:3], SUCC, "HELD", row[5]]])
    o.run(0, "transfer", "--scratch", o.root, "--from", "seat", "--to", SUCC, "--reclaim-predecessor")
    o.prepare(2)
    o.actor("other", o.root / "elsewhere")
    o.event("pr-merge", "merged", ("builder",), code=2)
    assert SUCC in o.event("pr-merge", "merged", ())
    o.actor(SUCC, dest)
    o.registry = dest
    assert any(i["data"].get("reason") == "open_pr" for i in o.records())
    o.prepare(key="merged")
    o.call()
    o.finish()
    assert transferred_rows(dest) == [] and registry_rows(o.c) == [row]


def test_reservation_blocks_writers_and_stale_execution(owner):
    o = owner
    o.bind()
    o.event()
    o.prepare()
    before = o.pending.read_bytes()
    other = o.root / "other"
    run_git(o.repo, "worktree", "add", "--detach", str(other))
    assert register(o.c, path=other).returncode == adopt(o.c).returncode == 2
    seat_registry_file(o.root, SUCC)
    o.run(2, "transfer", "--scratch", o.root, "--from", "seat", "--to", SUCC)
    o.bind(2)
    o.event(key="retry")
    assert o.pending.read_bytes() == before and o.path.exists()
    o.finish(2, argv=[*o.argv, "--force"])
    o.finish(1, disposition="interrupted", exit_code=None)
    assert not o.pending.exists() and registry_rows(o.c)


@pytest.mark.parametrize("fault", ["short", "space", "sync", "prepared", "partial", OUTCOMES,
                                   "committed", "receipt", "missing", "cleanup-removals.jsonl"])
def test_receipt_and_discharge_recover_each_interruption(owner, fault):
    o = owner
    _append(o.registry, str(o.repo), str(o.root / "other"), "copy", "seat", "OTHER", "2025-01-01T00:00:00Z")
    keep = o.registry.read_bytes().splitlines(keepends=True)[-1]
    ino = o.registry.stat().st_ino
    o.bind()
    o.event()
    if fault in ("short", "space", "sync"):
        def fail(*args):
            if fault == "short":
                return 0
            raise OSError(28, "full")
        with o.patch.context() as p:
            p.setattr(os, "fsync" if fault == "sync" else "write", fail)
            o.prepare(2)
        assert o.path.exists() and not o.receipts()
    o.prepare()
    o.call()
    if fault == "missing":
        assert "execution_unrecorded" in o.event(key="again")
        assert not o.receipts() and len(registry_rows(o.c)) == 2
        return
    if fault == "receipt":
        write = o.s.write_image
        def fail_receipt(fd, before, after, name):
            if o.s.REMOVALS in name:
                raise OSError(28, "full")
            write(fd, before, after, name)
        with o.patch.context() as p:
            p.setattr(o.s, "write_image", fail_receipt)
            o.finish(2)
        assert o.pending.exists() and not o.receipts() and len(registry_rows(o.c)) == 2
        assert "removed" in o.event(key="recover", code=0)
    elif fault not in ("short", "space", "sync"):
        result = dict(version=1, attempt=o.attempt, argv=o.argv, cwd=str(o.repo),
                      disposition="exited", exit_code=0, diagnostic="")
        data = private(o.root / "execution", json.dumps(result))
        interrupt(dict(reconcile=["finish-remove", *o.reg, "--attempt", o.attempt,
                                  "--result", str(data), "--volume-proof", str(o.proof)]), fault)
    o.finish()
    o.finish()
    assert len(o.receipts()) == 1 and o.registry.stat().st_ino == ino
    assert o.registry.read_bytes() == (HEADER + "\n").encode() + keep


def test_plain_plan_never_executes_or_discharges(owner):
    o = owner
    o.bind()
    before = o.registry.read_bytes(), o.records()
    for _ in range(2):
        assert plan(o.c).stdout.strip() == shlex.join(o.argv)
    assert o.path.exists() and o.admin.exists() and before == (o.registry.read_bytes(), o.records())


@pytest.mark.parametrize("fault", ["key", "duplicate", "version", "consumer", "pr", "type", "torn", "actor"])
def test_removal_records_reject_near_misses(owner, fault):
    o = owner
    if fault == "torn":
        o.bind()
        with o.registry.with_name(o.s.REMOVALS).open("a") as stream:
            stream.write("{")
        assert "torn removal record" in o.event(code=2)
        return
    if fault == "actor":
        o.patch.setenv("CLEANUP_SEAT", "another")
    if fault == "key":
        o.context["extra"] = 1
    if fault == "consumer":
        o.context["consumers"][0]["id"] = "review "
    if fault == "pr":
        named(o)
        o.context["pr"]["final_head"] = "a" * 41
    if fault == "type":
        o.context["consumers"] = False
    if fault in ("duplicate", "version"):
        data = json.dumps(o.context)
        data = '{"version":1,' + data[1:] if fault == "duplicate" else data.replace('"version": 1', '"version": 2')
        o.run(2, "record-context", *o.reg, "--path", o.path, "--input", private(o.root / "bad", data))
    else:
        o.bind(2)
    assert not o.pending.exists() and not o.registry.with_name(o.s.REMOVALS).exists()


@pytest.mark.parametrize("fault", ["missing", "uncommitted", "cycle", "changed"])
def test_forward_requires_matching_committed_links(owner, fault):
    o = owner
    o.bind()
    o.event()
    dest = seat_registry_file(o.root, SUCC)
    o.run(0, "transfer", "--scratch", o.root, "--from", "seat", "--to", SUCC)
    stream = dest.with_name(o.s.REMOVALS)
    records = [json.loads(x) for x in stream.read_text().splitlines()]
    if fault == "missing":
        records = [r for r in records if r["type"] != "forward"]
    elif fault == "uncommitted":
        private(dest.with_name(OUTCOMES), "")
    elif fault == "cycle":
        backward = dict(records[0], id="loop")
        d = backward["data"].copy()
        d["source"], d["target"] = d["target"], d["source"]
        d["source_registry"], d["target_registry"] = d["target_registry"], d["source_registry"]
        records.append(dict(backward, data=d))
    else:
        for r in records:
            r["generation"]["checkout"][2] += 1
    private(stream, "".join(json.dumps(r) + "\n" for r in records))
    o.event("pr-merge", "merge", (), code=2)
    if fault == "missing":
        o.actor(SUCC, dest)
        assert "recovery_required" in o.prepare(2)
    assert registry_rows(o.c) and transferred_rows(dest) and o.path.exists()


def test_denial_stops_remaining_attempts_and_needs_owner_resolution(owner):
    o = owner
    o.bind()
    o.event()
    child = second_tree(o, o.root / "another")
    child.event(key="batch")
    o.prepare(key="batch")
    o.finish(1, disposition="guard_denied", exit_code=None, diagnostic="stop")
    assert "guard_denied" in child.prepare(2, "batch")
    o.event(key="next")
    assert "guard_denied" in o.prepare(1, "next")
    assert child.path.exists() and not o.receipts()


@pytest.mark.parametrize("boundary", ["before", "reserved", "published"])
def test_prepare_interrupted_before_call(owner, boundary):
    o = owner
    o.bind()
    o.event()
    child = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location('sweep', sys.argv[1])
s = importlib.util.module_from_spec(spec)
spec.loader.exec_module(s)
s.mounted_id = lambda root: 'expected'
publish = s.publish_private
def stop(path, payload):
    if sys.argv[2] == 'before':
        os._exit(42)
    publish(path, payload)
    if path.name == s.REMOVALS or sys.argv[2] == 'reserved':
        os._exit(42)
s.publish_private = stop
sys.exit(s.main(sys.argv[3:]))
"""
    result = subprocess.run([sys.executable, "-c", child, str(SWEEP), boundary, "prepare-remove",
                             *o.reg, "--path", str(o.path), "--event-id", "start",
                             "--volume-proof", str(o.proof)], capture_output=True)
    assert result.returncode == 42 and not result.stdout
    if boundary == "before":
        o.prepare()
    else:
        o.attempt = json.loads(o.pending.read_text())["data"]["attempt"]
        o.prepare(2)
    o.finish(1, disposition="interrupted", exit_code=None)
    assert o.path.exists() and registry_rows(o.c) and not o.pending.exists()


@pytest.mark.parametrize("boundary", ["prepared", "committed"])
def test_cross_seat_squash_after_interrupted_transfer(cleanup_case, monkeypatch, capsys, boundary):
    c = cleanup_case
    final = update_branch_and_squash_merge(c, fetch_final_head=False)
    o = Owner(c, monkeypatch, capsys)
    assert register(c).returncode == 0
    named(o, state="OPEN", headRefOid=final)
    o.bind()
    o.event()
    assert "open_pr" in o.prepare(1)
    dest = seat_registry_file(o.root, SUCC)
    move = ["transfer", "--scratch", str(o.root), "--from", "seat", "--to", SUCC]
    interrupt(dict(reconcile=move), boundary)
    o.run(0, *move)
    o.actor("merge", o.root / "foreign" / "cleanup-items.tsv")
    named(o, headRefOid=final)
    assert SUCC in o.event("pr-merge", "confirmed", ())
    o.prepare(2, "confirmed")
    o.actor(SUCC, dest)
    o.registry = dest
    o.prepare(key="confirmed")
    o.call()
    o.finish()
    assert o.receipts()[0]["data"]["evidence"]["pr"]["final_head"] == final
    assert not (o.root / "foreign").exists()


def test_owner_claims_isolate_transfer_conflicts(owner):
    o = owner
    o.bind()
    o.event()
    other = second_tree(o, o.root / "collision")
    other.event(key="second")
    conflict = registry_rows(o.c)[1]
    conflict[3] = "different"
    dest = seat_registry_file(o.root, SUCC, [conflict])
    out = o.run(1, "transfer", "--scratch", o.root, "--from", "seat", "--to", SUCC, "--report-paths")
    assert selectors(out) == [str(o.path)]
    other.prepare(key="second")
    other.finish(1, disposition="interrupted", exit_code=None)
    o.actor(SUCC, dest)
    o.registry = dest
    o.prepare(key="second")
    o.call()
    o.finish()
    assert transferred_rows(dest) == [conflict] and other.path.exists()


@pytest.mark.parametrize("fault", ["wrong_repo", "primary", "spoof", "unknown_user", "stale_abandonment"])
def test_context_requires_exact_owner_repository_and_generation(owner, fault):
    o = owner
    if fault == "wrong_repo":
        o.context["repository"] = "org/wrong"
    if fault == "primary":
        _append(o.registry, str(o.repo), str(o.repo), "worktree", "seat", "MAIN", "2025-01-01T00:00:00Z")
        o.path = o.repo
        o.bind(2)
    else:
        if fault == "stale_abandonment":
            named(o, state="CLOSED")
        o.bind()
        if fault == "unknown_user":
            assert "use_unknown" in o.event(release=("other",), code=2)
        elif fault == "stale_abandonment":
            g = json.loads(o.file.read_text())["generation"]
            g["admin"][2] += 1
            data = private(o.root / "bad", json.dumps(dict(version=1, generation=g, evidence="done")))
            o.event("abandon", extra=["--abandonment", data], code=2)
        else:
            o.event()
            if fault == "spoof":
                o.patch.setenv("CLEANUP_ITEMS_REGISTRY", str(o.root / "other"))
            o.prepare(2)
    assert not o.pending.exists() and registry_rows(o.c) and o.path.exists()


def test_bound_reconciliation_requires_original_volume(owner):
    o = owner
    o.bind()
    o.event()
    o.prepare()
    o.call()
    o.event(key="missing-result")
    other = dict(o.volume, id="replacement")
    private(o.proof, json.dumps(dict(version=1, volumes=[other])))
    o.patch.setattr(o.s, "mounted_id", lambda root: "replacement")
    result = o.run(1, "reconcile-gone", *o.reg, "--volume-proof", o.proof)
    assert "identity_changed" in result and registry_rows(o.c) and not o.receipts()


# --- lane scratches recorded under the seat's own name -------------------

LANE_STAMP = "2026-10-01T00:00:00Z"


def record_lane_scratch(registry: Path, seat: str, scratch: Path | str):
    return subprocess.run(
        [sys.executable, str(SWEEP), "record-lane-scratch", "--registry", str(registry),
         "--seat", seat, "--scratch", str(scratch)],
        text=True, capture_output=True, check=False, env=os.environ.copy(),
    )


def lane_record(case) -> Path:
    return case["pred"].parent / "lane-scratches.tsv"


def write_lane_record(case, text: str | bytes, mode: int = 0o600) -> Path:
    record = lane_record(case)
    if isinstance(text, bytes):
        record.write_bytes(text)
    else:
        record.write_text(text, encoding="utf-8")
    record.chmod(mode)
    return record


def record_state(record: Path):
    """What a refused write must leave unchanged: the bytes behind the name,
    or the fact that the name is a directory or absent."""
    if record.is_dir():
        return "directory"
    if not record.exists():
        return None
    return record.read_bytes()


def _valid(lanes: Path) -> str:
    return f"path\tcreated_at\n{lanes}\t{LANE_STAMP}\n"


def test_record_lane_scratch_writes_one_private_line_per_scratch(transfer_case):
    case = transfer_case
    lanes = case["base"] / "lanes"
    lanes.mkdir()
    registry_before = case["pred"].read_bytes()
    first = record_lane_scratch(case["pred"], PRED, lanes)
    assert first.returncode == 0, first.stderr
    assert first.stdout == "added\n"
    again = record_lane_scratch(case["pred"], PRED, lanes)
    assert again.returncode == 0, again.stderr
    assert again.stdout == "exists\n"
    record = lane_record(case)
    body = record.read_text(encoding="utf-8")
    assert re.fullmatch(
        "path\tcreated_at\n" + re.escape(str(lanes)) + r"\t\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\n",
        body,
    ), body
    assert stat.S_IMODE(record.stat().st_mode) == 0o600
    # The registry the guard reads is never written.
    assert case["pred"].read_bytes() == registry_before


def test_record_lane_scratch_reads_back_a_record_in_the_documented_form(transfer_case):
    """A record in exactly the documented form is read back: its scratch
    exists, and a second scratch is appended below it without a new header."""
    case = transfer_case
    lanes = case["base"] / "lanes"
    lanes.mkdir()
    other = case["base"] / "lanes-other"
    other.mkdir()
    record = write_lane_record(case, _valid(lanes))
    again = record_lane_scratch(case["pred"], PRED, lanes)
    assert (again.returncode, again.stdout) == (0, "exists\n"), again.stderr
    assert record.read_text(encoding="utf-8") == _valid(lanes)
    added = record_lane_scratch(case["pred"], PRED, other)
    assert (added.returncode, added.stdout) == (0, "added\n"), added.stderr
    lines = record.read_text(encoding="utf-8").splitlines()
    assert lines[:2] == ["path\tcreated_at", f"{lanes}\t{LANE_STAMP}"]
    assert len(lines) == 3 and lines[2].startswith(f"{other}\t"), lines


@pytest.mark.parametrize(
    "form, named",
    [
        ("another-seats-registry", "is not the seat's own watch-seat-b/cleanup-items.tsv"),
        ("not-the-registry-name", "is not the seat's own watch-seat-a/cleanup-items.tsv"),
        ("relative", "lane scratch must be an absolute real directory"),
        ("symlinked", "lane scratch must be an absolute real directory"),
        ("unnormalised", "lane scratch must be an absolute real directory"),
        ("not-a-directory", "lane scratch must be an absolute real directory"),
        ("missing", "lane scratch must be an absolute real directory"),
        ("registry-mode-0644", "mode 0644, expected 0600"),
        ("malformed-record", "malformed record"),
        ("record-mode-0644", "mode 0644, expected 0600"),
    ],
)
def test_record_lane_scratch_refuses_by_name_and_writes_nothing(transfer_case, form, named):
    case = transfer_case
    base = case["base"]
    lanes = base / "lanes"
    lanes.mkdir()
    registry, seat, scratch = case["pred"], PRED, str(lanes)
    record = lane_record(case)
    if form == "another-seats-registry":
        seat = SUCC
    elif form == "not-the-registry-name":
        registry = case["pred"].with_name("other-items.tsv")
        registry.write_bytes(case["pred"].read_bytes())
        registry.chmod(0o600)
    elif form == "relative":
        scratch = "lanes"
    elif form == "symlinked":
        alias = base / "lanes-link"
        alias.symlink_to(lanes, target_is_directory=True)
        scratch = str(alias)
    elif form == "unnormalised":
        scratch = f"{lanes}/."
    elif form == "not-a-directory":
        plain = base / "lanes-file"
        plain.write_text("x\n")
        scratch = str(plain)
    elif form == "missing":
        scratch = str(base / "nowhere")
    elif form == "registry-mode-0644":
        case["pred"].chmod(0o644)
    elif form == "malformed-record":
        write_lane_record(case, f"path\tcreated_at\nlanes\t{LANE_STAMP}\n")
    elif form == "record-mode-0644":
        write_lane_record(case, "", mode=0o644)
    before = record_state(record)
    registry_before = case["pred"].read_bytes()
    result = record_lane_scratch(registry, seat, scratch)
    assert result.returncode == 2, result.stdout + result.stderr
    assert named in result.stderr, result.stderr
    assert result.stdout == ""
    assert record_state(record) == before
    assert case["pred"].read_bytes() == registry_before


@pytest.mark.parametrize(
    "spoil, named",
    [
        ("symlinked", "cannot open"),
        ("mode-0644", "mode 0644, expected 0600"),
        ("directory", "cannot open"),
        ("not-utf8", "not UTF-8"),
        ("upper-case-header", "malformed record"),
        ("short-header", "malformed record"),
        ("torn-tail", "malformed record"),
        ("extra-field", "malformed record"),
        ("space-separated", "malformed record"),
        ("bullet", "malformed record"),
        ("relative-path", "malformed record"),
        ("unnormalised-path", "malformed record"),
        ("bad-stamp", "malformed record"),
        ("blank-line", "malformed record"),
        ("fenced", "malformed record"),
        ("carriage-return", "malformed record"),
    ],
)
def test_record_lane_scratch_refuses_an_untrusted_record_and_writes_nothing(
    transfer_case, spoil, named
):
    """Every near miss of the record's grammar, and every record the trust
    checks refuse, is refused by name; nothing is appended to it."""
    case = transfer_case
    lanes = case["base"] / "lanes"
    lanes.mkdir()
    other = case["base"] / "lanes-other"
    other.mkdir()
    record = lane_record(case)
    valid = _valid(lanes)
    texts = {
        "upper-case-header": valid.replace("path\tcreated_at", "PATH\tcreated_at"),
        "short-header": valid.replace("path\tcreated_at\n", "path\n"),
        "torn-tail": valid[:-1],
        "extra-field": valid[:-1] + "\textra\n",
        "space-separated": f"path\tcreated_at\n{lanes} {LANE_STAMP}\n",
        "bullet": f"path\tcreated_at\n- {lanes}\t{LANE_STAMP}\n",
        "relative-path": f"path\tcreated_at\nlanes\t{LANE_STAMP}\n",
        "unnormalised-path": f"path\tcreated_at\n{lanes}/.\t{LANE_STAMP}\n",
        "bad-stamp": f"path\tcreated_at\n{lanes}\t2026-10-01 00:00:00\n",
        "blank-line": f"path\tcreated_at\n\n{lanes}\t{LANE_STAMP}\n",
        "fenced": f"```\npath\tcreated_at\n{lanes}\t{LANE_STAMP}\n```\n",
        "carriage-return": f"path\tcreated_at\n{lanes}\r\t{LANE_STAMP}\n",
    }
    if spoil == "symlinked":
        real = case["base"] / "planted-record.tsv"
        real.write_text(valid, encoding="utf-8")
        real.chmod(0o600)
        record.symlink_to(real)
    elif spoil == "mode-0644":
        write_lane_record(case, valid, mode=0o644)
    elif spoil == "directory":
        record.mkdir()
    elif spoil == "not-utf8":
        write_lane_record(case, b"path\tcreated_at\n\xff\t" + LANE_STAMP.encode() + b"\n")
    else:
        write_lane_record(case, texts[spoil])
    before = record_state(record)
    result = record_lane_scratch(case["pred"], PRED, other)
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stderr.startswith(
        f"worktree-sweep: lane-scratch record {record}: {named}"
    ), result.stderr
    assert result.stdout == ""
    assert record_state(record) == before


def test_concurrent_lane_scratch_records_each_land_once(transfer_case):
    case = transfer_case
    scratches = []
    for number in range(5):
        lanes = case["base"] / f"lanes-{number}"
        lanes.mkdir()
        scratches.append(lanes)
    argv = [sys.executable, str(SWEEP), "record-lane-scratch",
            "--registry", str(case["pred"]), "--seat", PRED, "--scratch"]
    procs = [
        subprocess.Popen(argv + [str(lanes)], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
        for lanes in scratches + scratches
    ]
    outs = [(proc.communicate(timeout=60), proc.returncode) for proc in procs]
    assert all(code == 0 for _, code in outs), outs
    assert sorted(out for (out, _), _ in outs) == ["added\n"] * 5 + ["exists\n"] * 5
    entries = lane_record(case).read_text(encoding="utf-8").splitlines()
    assert entries[0] == "path\tcreated_at"
    assert sorted(line.split("\t")[0] for line in entries[1:]) == sorted(map(str, scratches))


@pytest.mark.parametrize("holder", ["LOCK_EX", "LOCK_SH"])
def test_record_lane_scratch_waits_for_an_exclusive_lock_on_the_record(
    transfer_case, monkeypatch, capsys, holder
):
    """While another descriptor holds the record's lock, shared or exclusive,
    the writer gives up as busy and writes nothing; once released, it writes."""
    case = transfer_case
    lanes = case["base"] / "lanes"
    lanes.mkdir()
    other = case["base"] / "lanes-other"
    other.mkdir()
    record = write_lane_record(case, _valid(lanes))
    before = record.read_bytes()
    sweep = load_sweep()
    monkeypatch.setattr(sweep, "LOCK_TIMEOUT_SECONDS", 0.1)
    argv = ["record-lane-scratch", "--registry", str(case["pred"]),
            "--seat", PRED, "--scratch", str(other)]
    with record.open("rb") as handle:
        sweep.fcntl.flock(handle, getattr(sweep.fcntl, holder))
        code = sweep.main(argv)
        refused = capsys.readouterr()
    assert (code, refused.out, refused.err) == (
        2, "", f"worktree-sweep: lane-scratch record {record}: lock busy\n"
    )
    assert record.read_bytes() == before
    assert sweep.main(argv) == 0
    assert capsys.readouterr().out == "added\n"


@pytest.mark.parametrize("record", ["absent", "recorded", "malformed"])
def test_transfer_carries_a_lane_worktree_whatever_its_scratch_record_says(transfer_case, record):
    """Transfer carries every worktree row the predecessor holds, wherever
    its path lies; the lane-scratch record is not a transfer input, so a
    lane worktree outside the predecessor's scratch is carried whether its
    scratch is recorded, unrecorded or the record is malformed."""
    case = transfer_case
    lanes = case["base"] / "lanes"
    lanes.mkdir()
    lane = add_owned_row(case, case["base"] / "lane-trees" / "ROWL", row="ROWL")
    if record == "recorded":
        assert record_lane_scratch(case["pred"], PRED, lanes).returncode == 0
    elif record == "malformed":
        write_lane_record(case, "not a record\n")
    result = run_transfer(case["scratch"])
    assert result.returncode == 0, result.stderr
    assert f"cleanup_transfer: 3 rows from {PRED} to {SUCC}\n" in result.stdout
    assert result.stderr == ""
    assert successor_paths(case) == owned_paths(case) + [lane]


def test_report_counts_a_lane_scratch_record_as_seat_metadata(fleet):
    """The record beside a seat's registry is seat metadata: report neither
    lists it as an artifact nor reads it as a registry."""
    case, root, tree = fleet
    registry = root / f"watch-{PRED}" / "cleanup-items.tsv"
    recorded = record_lane_scratch(registry, PRED, root / "build")
    assert recorded.returncode == 0, recorded.stderr
    assert (registry.parent / "lane-scratches.tsv").is_file()
    result = invoke(case, "report", "--root", str(root))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "lane-scratches.tsv" not in result.stdout
    assert "incomplete:" not in result.stdout
    assert f"path={tree}\towner=seat-b\tlifecycle=transferred" in result.stdout



def registry_metadata_folder(tmp: Path) -> Path:
    """A folder whose only entry is a header-only registry."""
    folder = tmp / "registry-metadata"
    folder.mkdir()
    folder.chmod(0o700)
    registry = folder / "cleanup-items.tsv"
    registry.write_text(HEADER + "\n", encoding="utf-8")
    registry.chmod(0o600)
    return folder


def test_report_owns_a_removals_file_beside_the_registry(cleanup_case):
    """A registry folder with a removals file reports no unowned artifact
    and exits 0. The file is metadata, not a registry the report parses."""
    case = cleanup_case
    folder = registry_metadata_folder(case["tmp"])
    sweep = load_sweep()
    removals = folder / sweep.REMOVALS
    removals.write_text('{"id":"removal"}\n', encoding="utf-8")
    removals.chmod(0o600)
    result = invoke(case, "report", "--root", str(folder))
    assert result.returncode == 0, result.stdout + result.stderr
    assert sweep.REMOVALS not in result.stdout
    assert "incomplete:" not in result.stdout
    assert result.stdout.split("[artifacts]\n", 1)[1].startswith("summary ")


def test_report_owns_a_creations_file_beside_the_registry(cleanup_case):
    """A registry folder whose creations file a real create wrote reports no
    unowned artifact and exits 0. The file is metadata, not a registry."""
    case = cleanup_case
    registration(invoke(case, *creation(case)), created=True)
    assert events(case), "create must have written the creations file"
    result = invoke(case, "report", "--root", str(case["registry"].parent))
    assert result.returncode == 0, result.stdout + result.stderr
    assert births(case).name not in result.stdout
    assert "incomplete:" not in result.stdout
    assert f"path={case['tmp'] / 'build'}\towner=seat\tlifecycle=registered" in result.stdout
    assert result.stdout.split("[artifacts]\n", 1)[1].startswith("summary ")


def test_report_owns_a_reservation_file_beside_the_registry(cleanup_case):
    """A registry folder with a reservation file reports no unowned artifact
    and exits 0. A pending removal is metadata, not an incomplete read."""
    case = cleanup_case
    folder = registry_metadata_folder(case["tmp"])
    sweep = load_sweep()
    reservation = folder / sweep.RESERVATION
    reservation.write_text('{"version":1}\n', encoding="utf-8")
    reservation.chmod(0o600)
    result = invoke(case, "report", "--root", str(folder))
    assert result.returncode == 0, result.stdout + result.stderr
    assert sweep.RESERVATION not in result.stdout
    assert "incomplete:" not in result.stdout
    assert "recovery_required" not in result.stdout
    assert result.stdout.split("[artifacts]\n", 1)[1].startswith("summary ")


def test_report_still_reports_an_unknown_cleanup_file_as_unowned(cleanup_case):
    """A stray cleanup-* file beside the removal records is still an unowned
    artifact, and the report exits 1."""
    case = cleanup_case
    folder = registry_metadata_folder(case["tmp"])
    sweep = load_sweep()
    removals = folder / sweep.REMOVALS
    removals.write_text('{"id":"removal"}\n', encoding="utf-8")
    removals.chmod(0o600)
    reservation = folder / sweep.RESERVATION
    reservation.write_text('{"version":1}\n', encoding="utf-8")
    reservation.chmod(0o600)
    stray = folder / "cleanup-stray.txt"
    stray.write_text("not metadata\n", encoding="utf-8")
    result = invoke(case, "report", "--root", str(folder))
    assert result.returncode == 1, result.stdout + result.stderr
    artifacts = result.stdout.split("[artifacts]\n", 1)[1]
    assert f"path={stray}\towner=-\tlifecycle=artifact" in artifacts
    assert "incomplete:" not in result.stdout


def test_report_stays_incomplete_when_a_reservation_and_journal_both_sit_beside_the_registry(cleanup_case):
    """A registry folder holding both the removal reservation and a registry
    transaction journal is still reported incomplete and exits 2. Swallowing
    the reservation must not hide the pending transaction."""
    case = cleanup_case
    folder = registry_metadata_folder(case["tmp"])
    sweep = load_sweep()
    reservation = folder / sweep.RESERVATION
    reservation.write_text('{"version":1}\n', encoding="utf-8")
    reservation.chmod(0o600)
    journal = folder / sweep.JOURNAL
    journal.write_text('{"state":"prepared"}\n', encoding="utf-8")
    journal.chmod(0o600)
    result = invoke(case, "report", "--root", str(folder))
    assert result.returncode == 2, result.stdout + result.stderr
    registry = folder / "cleanup-items.tsv"
    assert (
        f"incomplete: {registry}: recovery_required: pending registry transaction"
        in result.stdout
    ), result.stdout
    assert "recovery_required: pending removal" not in result.stdout
    artifacts = result.stdout.split("[artifacts]\n", 1)[1]
    assert f"path={reservation}" not in artifacts
    assert f"path={journal}" not in artifacts
    assert "incomplete:" in result.stdout


# --- transfer --accepted: the recorded handoff ---------------------------


def ack_fields(succ: str = SUCC, pred: str = PRED) -> list[str]:
    return [LANE_STAMP, "ack", pred, "-", "-", "-", "-", "-", "-", "-", succ, "-", "-"]


def write_lifecycle_rows(scratch: Path, *rows: list[str]) -> None:
    with (scratch / "seat-lifecycle.tsv").open("a", encoding="utf-8") as stream:
        for fields in rows:
            stream.write("\t".join(fields) + "\n")


def run_accepted_transfer(scratch: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SWEEP), "transfer", "--scratch", str(scratch),
         "--from", PRED, "--to", SUCC, "--accepted"],
        text=True, capture_output=True, check=False, env=os.environ.copy(),
    )


def test_accepted_transfer_moves_rows_once_the_handoff_is_recorded(transfer_case):
    case = transfer_case
    write_launch_row(case["scratch"], PRED, case["base"])
    write_lifecycle_rows(case["scratch"], ack_fields("seat-c", pred="seat-other"), ack_fields())
    result = run_accepted_transfer(case["scratch"])
    assert result.returncode == 0, result.stderr
    assert f"cleanup_transfer: 2 rows from {PRED} to {SUCC}\n" in result.stdout
    assert successor_paths(case) == owned_paths(case)


def _replace(fields: list[str], index: int, value: str) -> list[str]:
    copy = list(fields)
    copy[index] = value
    return copy


@pytest.mark.parametrize(
    "rows, reason",
    [
        ([], "acceptance not recorded: no ack row hands seat-a to seat-b"),
        ([ack_fields("seat-c")], "acceptance ambiguous: an ack row for seat-a"),
        ([ack_fields(), ack_fields()], "acceptance ambiguous: 2 ack rows hand seat-a to seat-b"),
        ([ack_fields(), ack_fields("seat-c")], "acceptance ambiguous: an ack row for seat-a"),
        ([ack_fields()[:12]], "acceptance ambiguous: an ack row for seat-a"),
        ([ack_fields() + ["-"]], "acceptance ambiguous: an ack row for seat-a"),
        ([_replace(ack_fields(), 5, "x")], "acceptance ambiguous: an ack row for seat-a"),
        ([_replace(ack_fields(), 0, "2026-10-01 00:00:00")], "acceptance ambiguous: an ack row for seat-a"),
        ([_replace(ack_fields(), 10, "seat-b ")], "acceptance ambiguous: an ack row for seat-a"),
        ([_replace(ack_fields(), 11, "x")], "acceptance ambiguous: an ack row for seat-a"),
        ([_replace(ack_fields(), 12, "1")], "acceptance ambiguous: an ack row for seat-a"),
        ([_replace(ack_fields(), 1, "ACK")], "acceptance not recorded: no ack row hands seat-a to seat-b"),
        ([ack_fields(pred="seat-a2")], "acceptance not recorded: no ack row hands seat-a to seat-b"),
    ],
    ids=["none", "other-successor", "twice", "two-successors", "short-row", "long-row",
         "field-not-dash", "bad-stamp", "padded-successor", "eleventh-field", "trailing-field",
         "upper-case-event", "other-predecessor"],
)
def test_accepted_transfer_refuses_without_the_recorded_handoff(transfer_case, rows, reason):
    case = transfer_case
    write_launch_row(case["scratch"], PRED, case["base"])
    write_lifecycle_rows(case["scratch"], *rows)
    before = case["succ"].read_bytes()
    result = run_accepted_transfer(case["scratch"])
    assert result.returncode == 2, result.stdout + result.stderr
    assert f"cleanup_transfer refused: {reason}" in result.stderr, result.stderr
    assert result.stdout == ""
    assert case["succ"].read_bytes() == before
    assert not inherited_record(case["scratch"], SUCC).exists()


@pytest.mark.parametrize("form", ["missing", "symlinked", "directory", "not-utf8"])
def test_accepted_transfer_refuses_an_unreadable_lifecycle(transfer_case, form):
    case = transfer_case
    lifecycle = case["scratch"] / "seat-lifecycle.tsv"
    if form == "symlinked":
        real = case["base"] / "planted-lifecycle.tsv"
        real.write_text("\t".join(ack_fields()) + "\n", encoding="utf-8")
        lifecycle.symlink_to(real)
    elif form == "directory":
        lifecycle.mkdir()
    elif form == "not-utf8":
        lifecycle.write_bytes(("\t".join(ack_fields()) + "\n").encode() + b"\xff\n")
    before = case["succ"].read_bytes()
    result = run_accepted_transfer(case["scratch"])
    assert result.returncode == 2, result.stdout + result.stderr
    assert f"cleanup_transfer refused: acceptance not recorded: {lifecycle} unreadable" in result.stderr
    assert result.stdout == ""
    assert case["succ"].read_bytes() == before


def test_accepted_transfer_refuses_before_opening_either_registry(transfer_case):
    """With no recorded handoff the refusal names the acceptance, not the
    predecessor registry the transfer would have refused next."""
    case = transfer_case
    case["pred"].chmod(0o644)
    result = run_accepted_transfer(case["scratch"])
    assert result.returncode == 2, result.stdout + result.stderr
    assert result.stderr.startswith(
        "worktree-sweep: cleanup_transfer refused: acceptance not recorded: "
    ), result.stderr
    assert "0644" not in result.stderr
