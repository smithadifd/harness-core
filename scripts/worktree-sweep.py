#!/usr/bin/env python3
"""Register seat-created worktrees and print policy-approved removal plans.

``register`` records a linked checkout. ``--adopt-legacy`` also requires
cleanliness, recoverability and approval of the prospective registry row.
``transfer`` copies predecessor claims regardless of location, preserving
conflicts and recording successor provenance. Exit 1 means committed with
conflicts; 2 means incomplete. ``--reclaim-predecessor`` asserts the caller
has independently confirmed retirement. ``reconcile-gone`` and transfer
with ``--volume-proof`` discharge only verified absent, unregistered paths.
These are metadata transitions, never authority to remove a tree. ``plan``
prints commands for separate execution and never changes ownership.
Each worktree ``plan`` keeps is also appended, with its reason, as one
timestamped line to ``cleanup.log`` beside the registry (or at
``--cleanup-log``); a line that cannot be written
is dropped and changes nothing else. A row whose path no longer exists on
disk is reported (and logged) as ``gone <path>``; plan never writes the
registry, so the row stays until reconciliation.

``report`` inventories both volumes' lane directories without contacting a
remote or changing any files. Exit 1 means unowned trees or artifacts, 2
means incomplete. Byte totals exclude unknown sizes and symbolic links.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import ExitStack, contextmanager
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.parse
import uuid
from xml.parsers.expat import ExpatError

HEADER = "repo\tpath\tkind\tseat\trow\tcreated_at"
STAMP = re.compile(r"\A\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
SEAT_LABEL = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
ROW_KIND = re.compile(r"\A[a-z][a-z0-9_-]*\Z")
REGISTRY_BASENAME = "cleanup-items.tsv"
LANE_ROOTS_BASENAME = "lane-roots.tsv"
LANE_ROOTS_HEADER = "path\trepo\tbranch\tcreated_at"
LIFECYCLE_BASENAME = "seat-lifecycle.tsv"
JOURNAL = "cleanup-registry-txn.json"
OUTCOMES = "cleanup-transitions.jsonl"
INHERITED_ROOTS_BASENAME = "inherited-roots.tsv"
INHERITED_ROOTS_HEADER = "path\tfrom\trow\tcreated_at"
GH_TIMEOUT_SECONDS = 2.0
GUARD_TIMEOUT_SECONDS = 10.0
GIT_REMOTE_TIMEOUT_SECONDS = 15.0
LOCK_TIMEOUT_SECONDS = 5.0


class Refused(ValueError):
    pass


def field(value: str, name: str) -> str:
    if not value or any(char in value for char in "\0\t\r\n"):
        raise Refused(f"{name} must be non-empty and free of tabs and newlines")
    return value


def absolute_real(value: str, name: str) -> str:
    field(value, name)
    if not os.path.isabs(value):
        raise Refused(f"{name} must be absolute")
    return field(os.path.realpath(value), name)


def registry_path(value: str) -> str:
    field(value, "registry")
    if not os.path.isabs(value):
        raise Refused("registry must be absolute")
    parent = os.path.realpath(os.path.dirname(value))
    return os.path.join(parent, os.path.basename(value))


def git(path: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", path, *args], capture_output=True, text=True, check=False
    )


def listed_worktrees(repo: str) -> set[str]:
    result = git(repo, "worktree", "list", "--porcelain")
    if result.returncode != 0:
        return set()
    return {
        os.path.realpath(line.removeprefix("worktree "))
        for line in result.stdout.splitlines()
        if line.startswith("worktree ")
    }


def is_linked_worktree(repo: str, path: str) -> bool:
    if path not in listed_worktrees(repo):
        return False
    top = git(path, "rev-parse", "--show-toplevel")
    git_dir = git(path, "rev-parse", "--path-format=absolute", "--git-dir")
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    repo_common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if any(item.returncode != 0 for item in (top, git_dir, common, repo_common)):
        return False
    return (
        os.path.realpath(top.stdout.strip()) == path
        and os.path.realpath(git_dir.stdout.strip())
        != os.path.realpath(common.stdout.strip())
        and os.path.realpath(common.stdout.strip())
        == os.path.realpath(repo_common.stdout.strip())
    )


def check_reader(registry, fd):
    if not os.path.samestat(os.fstat(fd), os.lstat(registry)):
        raise Refused("registry identity_changed")
    reject_pending(registry)


def reject_pending(registry):
    try:
        os.lstat(Path(registry).with_name(JOURNAL))
    except FileNotFoundError:
        return
    raise Refused("recovery_required: pending registry transaction")


def read_registry(registry: str) -> list[tuple[str, str, str, str, str, str]]:
    try:
        descriptor = os.open(registry, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise Refused(f"cannot read registry: {exc.strerror or exc}") from exc
    try:
        lock_registry(descriptor, fcntl.LOCK_SH, registry)
        check_reader(registry, descriptor)
        return parse_transfer_registry(read_descriptor(descriptor, registry), registry)
    except (OSError, UnicodeError) as exc:
        raise Refused(f"cannot read registry: {exc}") from exc
    finally:
        os.close(descriptor)


def register(args: argparse.Namespace) -> int:
    registry = registry_path(args.registry)
    root = os.path.dirname(registry)
    os.makedirs(root, mode=0o700, exist_ok=True)
    if os.path.islink(root) or os.path.islink(registry):
        raise Refused("registry and its directory must not be symlinks")
    os.chmod(root, 0o700)
    repo = absolute_real(args.repo, "repo")
    path = absolute_real(args.path, "path")
    seat = field(args.seat, "seat")
    row = field(args.row, "row")
    if args.kind != "worktree":
        raise Refused("kind must be worktree")
    if not is_linked_worktree(repo, path):
        raise Refused("worktree path is not a linked worktree of repo")
    created = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if not os.path.exists(registry):
        reject_pending(registry)
    descriptor = os.open(
        registry, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
    )
    try:
        lock_registry(descriptor, fcntl.LOCK_EX, registry)
        check_reader(registry, descriptor)
        os.fchmod(descriptor, 0o600)
        existing = read_descriptor(descriptor, registry)
        prior = parse_transfer_registry(existing or HEADER, registry)
        if any(item[1] == path for item in prior):
            raise Refused("duplicate path")
        prefix = "" if existing.endswith("\n") or not existing else "\n"
        if not existing:
            prefix = HEADER + "\n"
        record = "\t".join((repo, path, "worktree", seat, row, created)) + "\n"
        append_block(descriptor, (prefix + record).encode(), registry)
    finally:
        os.close(descriptor)
    return 0


def gh_rows(repo: str, branch: str, state: str, fields: str) -> list[dict] | None:
    if shutil.which("gh") is None:
        return None
    try:
        result = subprocess.run(
            [
                "gh", "pr", "list", "--head", branch, "--state", state,
                "--json", fields,
            ],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
            timeout=GH_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        rows = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    return rows if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else None


def merged_pr_matches_head(repo: str, branch: str, head: str) -> bool | None:
    merged_rows = gh_rows(repo, branch, "merged", "number,headRefOid")
    if merged_rows is None:
        return None
    for row in merged_rows:
        number = row.get("number")
        oid = row.get("headRefOid")
        if type(number) is not int or number <= 0 or not isinstance(oid, str):
            return None
        if re.fullmatch(r"[0-9a-fA-F]{40,64}", oid) is None:
            return None
        if oid == head:
            return True
    return False


class ProbeFailed(Exception):
    """A git or gh read failed; the caller refuses with this reason (fail closed)."""


OID = re.compile(r"\A[0-9a-fA-F]{40,64}\Z")


def git_timed(path: str, *args: str) -> subprocess.CompletedProcess[str] | None:
    """Run a git read that may reach the remote, with a timeout and no prompts."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        return subprocess.run(
            ["git", "-C", path, *args],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=GIT_REMOTE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def is_ancestor(path: str, ancestor: str, descendant: str) -> bool:
    """``git merge-base --is-ancestor``: exit 0 yes, 1 no, anything else fails."""
    result = git(path, "merge-base", "--is-ancestor", ancestor, descendant)
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    raise ProbeFailed("git state unavailable")


NETWORK_SCHEMES = frozenset(
    {"ssh", "git", "http", "https", "ftp", "ftps", "git+ssh", "ssh+git"}
)
HELPER_URL = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9+.-]*::")
SCHEME_URL = re.compile(r"\A([A-Za-z][A-Za-z0-9+.-]*)://")


def remote_urls(path: str, remote: str) -> list[str]:
    """The fetch URLs of ``remote``, as ls-remote and fetch read them.

    ``git remote get-url --all`` applies ``url.<base>.insteadOf``. Push URLs
    are not read: a proof reads the remote through its fetch URL only. A name
    git does not know as a remote is itself the URL (an upstream may name a
    URL directly).
    """
    result = git(path, "remote", "get-url", "--all", remote)
    if result.returncode == 0:
        urls = [line for line in result.stdout.splitlines() if line]
        if urls:
            return urls
    return [remote]


def classify_url(path: str, url: str) -> tuple[str, list[str]]:
    """Classify ``url`` as git resolves it: network, local paths, or unknown.

    Returns ``("network", [])`` for an ssh, git, http(s) or ftp(s) URL or an
    scp-style ``host:path``; ``("local", candidates)`` for a path; and
    ``("unknown", [])`` for a remote-helper URL (``<helper>::...`` or an
    unknown scheme), whose reach cannot be told. Any ``file:`` URL is local
    whatever its authority (git reads ``file://<any host>/p`` as the path
    ``/p``); its path is taken both raw and percent-decoded. A relative path
    is relative to the directory git runs in (the worktree).
    """
    if url[:5].lower() == "file:":
        rest = url[5:]
        if rest.startswith("//"):
            slash = rest.find("/", 2)
            if slash == -1:
                return "local", []
            rest = rest[slash:]
        candidates = [rest, urllib.parse.unquote(rest)]
        return "local", [os.path.join(path, item) for item in candidates if item]
    if HELPER_URL.match(url):
        return "unknown", []
    scheme = SCHEME_URL.match(url)
    if scheme:
        if scheme.group(1).lower() in NETWORK_SCHEMES:
            return "network", []
        return "unknown", []
    colon, slash = url.find(":"), url.find("/")
    if colon != -1 and (slash == -1 or colon < slash):
        return "network", []
    return "local", [os.path.join(path, url)] if url else []


def is_self_remote(path: str, remote: str, unresolved: str) -> bool:
    """True when ``remote`` cannot prove a push: it may be this repository.

    Each fetch URL is classified as git resolves it (``classify_url``). A
    local URL (``.``, a path, any ``file:`` URL) is this repository when its
    realpath is this worktree, the main checkout, this worktree's git dir or
    the common git dir, or when ``git rev-parse --git-common-dir`` run there
    names our common git dir; its branches are then local refs. A URL that
    cannot be classified (a remote helper) is not a proof either. A local URL
    that resolves to no repository (a missing path, a bundle file) cannot be
    read as a repository, so it raises ProbeFailed(unresolved) and the caller
    refuses by name: this fails closed. Only a network URL, or a local URL
    naming a different repository, may prove a push.
    """
    common_result = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    git_dir_result = git(path, "rev-parse", "--path-format=absolute", "--git-dir")
    if common_result.returncode != 0 or git_dir_result.returncode != 0:
        raise ProbeFailed("git state unavailable")
    common = os.path.realpath(common_result.stdout.strip())
    targets = {
        os.path.realpath(path),
        common,
        os.path.realpath(git_dir_result.stdout.strip()),
    }
    if os.path.basename(common) == ".git":
        targets.add(os.path.dirname(common))
    for url in remote_urls(path, remote):
        kind, candidates = classify_url(path, url)
        if kind == "network":
            continue
        if kind == "unknown":
            return True
        resolved = False
        for candidate in candidates:
            real = os.path.realpath(candidate)
            if real in targets:
                return True
            found = git(real, "rev-parse", "--path-format=absolute", "--git-common-dir")
            if found.returncode == 0:
                if os.path.realpath(found.stdout.strip()) == common:
                    return True
                resolved = True
        if not resolved:
            raise ProbeFailed(unresolved)
    return False


def on_default_branch(path: str, head: str) -> bool:
    """True when HEAD is reachable from origin's default branch.

    The default branch and its live tip are both read from the remote in one
    ``git ls-remote --symref origin HEAD``, never assumed and never taken from
    the local tracking ref, which may be stale (the remote default may have
    been rewritten since this clone last fetched). The tip is fetched by oid
    when it is not in the local object store, and HEAD is tested against it.
    Any read failure, or a reply without exactly one branch symref and one
    tip, raises ProbeFailed. An origin that is this repository itself is no
    proof (False).
    """
    if is_self_remote(path, "origin", "git state unavailable"):
        return False
    result = git_timed(path, "ls-remote", "--symref", "origin", "HEAD")
    if result is None or result.returncode != 0:
        raise ProbeFailed("git state unavailable")
    defaults, tips = [], []
    for line in result.stdout.splitlines():
        if re.fullmatch(r"ref: refs/heads/\S+\tHEAD", line) is not None:
            defaults.append(line)
            continue
        oid, _, name = line.partition("\t")
        if name == "HEAD" and OID.fullmatch(oid) is not None:
            tips.append(oid)
    if len(defaults) != 1 or len(tips) != 1:
        raise ProbeFailed("git state unavailable")
    tip = tips[0]
    ensure_commit(path, tip, "git state unavailable")
    return is_ancestor(path, head, tip)


def have_commit(path: str, oid: str) -> bool:
    return git(path, "cat-file", "-e", f"{oid}^{{commit}}").returncode == 0


def fetch_by_oid(path: str, remote: str, oids: list[str]) -> None:
    """Fetch commits by oid from ``remote``, adding objects only.

    The fetch writes no ref and no FETCH_HEAD. Its result is not trusted:
    callers test afterwards which commits are present.
    """
    for start in range(0, len(oids), 256):
        git_timed(
            path, "-c", "gc.auto=0", "-c", "maintenance.auto=false", "fetch",
            "--quiet", "--no-tags", "--no-write-fetch-head",
            "--no-recurse-submodules", remote, *oids[start:start + 256],
        )


def ensure_commit(path: str, oid: str, reason: str) -> None:
    """Make sure commit ``oid`` is local, fetching it by oid from origin if not.

    The fetch adds objects only: it writes no ref and no FETCH_HEAD. If the
    commit still cannot be read, raise ProbeFailed(reason) (fail closed).
    """
    if have_commit(path, oid):
        return
    fetch_by_oid(path, "origin", [oid])
    if not have_commit(path, oid):
        raise ProbeFailed(reason)


def local_commits(path: str, oids: list[str]) -> set[str]:
    """The subset of ``oids`` that are commits in the local object store."""
    if not oids:
        return set()
    try:
        result = subprocess.run(
            [
                "git", "-C", path, "cat-file",
                "--batch-check=%(objectname) %(objecttype)",
            ],
            input="".join(f"{oid}\n" for oid in oids),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        raise ProbeFailed("git state unavailable") from exc
    if result.returncode != 0:
        raise ProbeFailed("git state unavailable")
    found = set()
    for line in result.stdout.splitlines():
        oid, _, kind = line.partition(" ")
        if kind == "commit":
            found.add(oid)
    return found


def live_heads(path: str, remote: str, reason: str, *patterns: str) -> list[tuple[str, str]]:
    """The branches ``remote`` holds now, as ``(oid, refname)``, read by ls-remote.

    Never read from a local tracking ref, which may be stale (the remote may
    have been force-pushed since this clone last fetched). A remote that
    cannot be read (error, timeout, an option-like name) or a malformed reply
    raises ProbeFailed(reason).
    """
    if not remote or remote.startswith("-"):
        raise ProbeFailed(reason)
    result = git_timed(path, "ls-remote", "--heads", remote, *patterns)
    if result is None or result.returncode != 0:
        raise ProbeFailed(reason)
    heads = []
    for line in result.stdout.splitlines():
        oid, sep, name = line.partition("\t")
        if not sep or OID.fullmatch(oid) is None or not name.startswith("refs/heads/"):
            raise ProbeFailed(reason)
        heads.append((oid.lower(), name))
    return heads


def contained_in(path: str, head: str, tips: list[str]) -> bool:
    """True when ``head`` is an ancestor of (or equal to) at least one tip.

    ``git rev-list --count HEAD --not <tips>`` is 0 exactly when HEAD is
    reachable from some tip. Every tip must be a local commit.
    """
    if not tips:
        return False
    result = git(path, "rev-list", "--count", head, "--not", *tips)
    count = result.stdout.strip()
    if result.returncode != 0 or not count.isdigit():
        raise ProbeFailed("git state unavailable")
    return count == "0"


def upstream_holds_head(path: str, branch: str, head: str) -> bool:
    """True when the branch's upstream, read live from its remote, is HEAD.

    The upstream is ``branch.<branch>.remote`` and ``branch.<branch>.merge``;
    its tip is read with ``git ls-remote``, never from the local tracking ref.
    No upstream, a local-branch upstream (remote ``.``), or an upstream the
    remote no longer holds is not a proof (False). An upstream remote that
    cannot be read raises ProbeFailed (fail closed).
    """
    remote = git(path, "config", "--get", f"branch.{branch}.remote")
    merge = git(path, "config", "--get", f"branch.{branch}.merge")
    if remote.returncode == 1 or merge.returncode == 1:
        return False
    if remote.returncode != 0 or merge.returncode != 0:
        raise ProbeFailed("git state unavailable")
    name, ref = remote.stdout.strip(), merge.stdout.strip()
    if name == "." or not ref.startswith("refs/heads/"):
        return False
    if not name.startswith("-") and is_self_remote(
        path, name, "upstream remote unavailable"
    ):
        return False
    heads = live_heads(path, name, "upstream remote unavailable", ref)
    return any(oid == head.lower() and refname == ref for oid, refname in heads)


def remote_contains_head(path: str, head: str) -> bool:
    """True when a branch some remote holds now contains HEAD.

    Each configured remote's branch tips are read live (``git ls-remote
    --heads``), never from ``refs/remotes/``, which may be stale. Tips already
    in the local object store are tested first; the rest are fetched by oid
    (objects only, no ref written) and tested. A remote that is this
    repository itself is skipped as a proof. With no proof, an unreadable
    remote or a tip that could not be fetched raises ProbeFailed("remote
    unavailable"), and a repository with no remote raises ProbeFailed("no
    remote"): unreadable means not pushed.
    """
    listed = git(path, "remote")
    if listed.returncode != 0:
        raise ProbeFailed("git state unavailable")
    remotes = listed.stdout.split()
    if not remotes:
        raise ProbeFailed("no remote")
    head = head.lower()
    unavailable = False
    for remote in remotes:
        # A remote that is this repository holds only local refs: skip it.
        try:
            if is_self_remote(path, remote, "remote unavailable"):
                continue
        except ProbeFailed:
            unavailable = True
            continue
        try:
            tips = sorted({oid for oid, _ in live_heads(path, remote, "remote unavailable")})
        except ProbeFailed:
            unavailable = True
            continue
        if head in tips:
            return True
        present = local_commits(path, tips)
        if contained_in(path, head, sorted(present)):
            return True
        missing = [oid for oid in tips if oid not in present]
        if not missing:
            continue
        fetch_by_oid(path, remote, missing)
        fetched = local_commits(path, missing)
        if len(fetched) != len(missing):
            unavailable = True
        if contained_in(path, head, sorted(fetched)):
            return True
    if unavailable:
        raise ProbeFailed("remote unavailable")
    return False


def merged_pr_contains_head(repo: str, path: str, branch: str, head: str) -> bool:
    """True when HEAD is an ancestor of (or equal to) a merged PR's final head.

    The PR is looked up by the tree's branch (``gh pr list --head <branch>
    --state merged``), and a row counts only if its ``state`` is ``MERGED`` and
    its ``headRefName`` is that branch. When the PR's ``headRefOid`` is not in
    the local object store (the remote branch was deleted after the merge), it
    is fetched by oid from origin with no ref written; if it still is not
    present, the proof fails closed. Any gh or git read failure raises
    ProbeFailed.
    """
    rows = gh_rows(repo, branch, "merged", "number,headRefOid,headRefName,state")
    if rows is None:
        raise ProbeFailed("gh unavailable")
    candidates = []
    for row in rows:
        number = row.get("number")
        oid = row.get("headRefOid")
        if type(number) is not int or number <= 0 or not isinstance(oid, str):
            raise ProbeFailed("gh unavailable")
        if OID.fullmatch(oid) is None:
            raise ProbeFailed("gh unavailable")
        if row.get("state") == "MERGED" and row.get("headRefName") == branch:
            candidates.append(oid)
    for oid in candidates:
        ensure_commit(path, oid, "merged PR head unavailable")
        if is_ancestor(path, head, oid):
            return True
    return False


def policy_reason(repo: str, path: str, *, adopting: bool = False) -> str | None:
    branch_result = git(path, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = branch_result.stdout.strip()
    if branch_result.returncode != 0 or not branch:
        return "detached HEAD"
    open_rows = gh_rows(repo, branch, "open", "number")
    if open_rows is None:
        return "gh unavailable"
    numbers = [row.get("number") for row in open_rows]
    if not all(type(number) is int and number > 0 for number in numbers):
        return "gh unavailable"
    if numbers:
        return f"open PR #{numbers[0]}"
    head_result = git(path, "rev-parse", "--verify", "HEAD")
    head = head_result.stdout.strip()
    if head_result.returncode != 0 or OID.fullmatch(head) is None:
        return "git state unavailable"
    # Pushed: a branch some remote holds now contains HEAD, read live; a stale
    # refs/remotes/ entry is never a proof, and an unreadable remote refuses.
    try:
        if remote_contains_head(path, head):
            return None
    except ProbeFailed as exc:
        return str(exc)
    if adopting:
        # register --adopt-legacy: a HEAD that is an ancestor of a merged PR's
        # final head (update-branch, then squash merge) has its commits on the
        # remote. plan keeps the exact-head test below.
        try:
            merged = merged_pr_contains_head(repo, path, branch, head)
        except ProbeFailed as exc:
            return str(exc)
        return None if merged else "unpushed commits"
    merged = merged_pr_matches_head(repo, branch, head)
    if merged is None:
        return "gh unavailable"
    return None if merged else "unpushed commits"


def guard_reason(
    guard: str, registry: str, seat: str, repo: str, path: str, line: str
) -> str | None:
    if not os.path.isfile(guard):
        return f"cleanup guard absent: {guard}"
    env = os.environ.copy()
    env.update(CLEANUP_ITEMS_REGISTRY=registry, CLEANUP_SEAT=seat)
    payload = json.dumps({"command": line, "cwd": repo}, separators=(",", ":")) + "\n"
    try:
        result = subprocess.run(
            [guard, "--policy"],
            input=payload,
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=GUARD_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return f"cleanup guard unavailable: {guard}"
    if result.returncode != 0:
        return f"cleanup guard unavailable: {guard}"
    try:
        verdict = json.loads(result.stdout)
    except json.JSONDecodeError:
        return f"cleanup guard unavailable: {guard}"
    if verdict == {"decision": "allow", "reason": "accepted"}:
        return None
    if (
        isinstance(verdict, dict)
        and verdict.get("decision") in {"deny", "no_opinion"}
        and isinstance(verdict.get("reason"), str)
    ):
        return f"cleanup guard {verdict['decision']}: {verdict['reason']}"
    return f"cleanup guard unavailable: {guard}"


def legacy_adoption_reason(repo: str, path: str) -> str | None:
    listed = listed_worktrees(repo)
    if path not in listed:
        return "not a listed worktree of repo"
    top = git(path, "rev-parse", "--show-toplevel")
    git_dir = git(path, "rev-parse", "--path-format=absolute", "--git-dir")
    common = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    repo_common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if any(item.returncode != 0 for item in (top, git_dir, common, repo_common)):
        return "git state unavailable"
    if os.path.realpath(top.stdout.strip()) != path:
        return "not a worktree root"
    if os.path.realpath(common.stdout.strip()) != os.path.realpath(
        repo_common.stdout.strip()
    ):
        return "not a linked worktree of repo"
    if os.path.realpath(git_dir.stdout.strip()) == os.path.realpath(common.stdout.strip()):
        return "main worktree"

    status = git(path, "status", "--porcelain=v1", "--untracked-files=all")
    if status.returncode != 0:
        return "git state unavailable"
    if status.stdout:
        return "dirty worktree"

    branch_result = git(path, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = branch_result.stdout.strip()
    head_result = git(path, "rev-parse", "--verify", "HEAD")
    head = head_result.stdout.strip()
    if (
        branch_result.returncode != 0
        or not branch
        or head_result.returncode != 0
        or not head
    ):
        return "detached or missing branch"

    try:
        # Pushed: the upstream's live tip on its remote is HEAD.
        if upstream_holds_head(path, branch, head):
            return None
        # Pushed: HEAD is reachable from origin's default branch; no upstream needed.
        if on_default_branch(path, head):
            return None
        # Merged by PR: HEAD is an ancestor of a merged PR's final head.
        if merged_pr_contains_head(repo, path, branch, head):
            return None
    except ProbeFailed as exc:
        return str(exc)
    return "branch is neither merged by PR nor pushed to its upstream"


def adopt_legacy(args: argparse.Namespace) -> int:
    registry = registry_path(args.registry)
    if os.path.lexists(Path(registry).with_name(JOURNAL)):
        read_registry(registry)
    repo = absolute_real(args.repo, "repo")
    path = absolute_real(args.path, "path")
    seat = field(args.seat, "seat")
    row = field(args.row, "row")
    if args.kind != "worktree":
        raise Refused("kind must be worktree")

    reason = legacy_adoption_reason(repo, path)
    if reason is None:
        reason = policy_reason(repo, path, adopting=True)
    if reason is not None:
        print(f"refused {path}: {reason}", flush=True)
        return 0

    root = os.path.dirname(registry)
    os.makedirs(root, mode=0o700, exist_ok=True)
    if os.path.islink(root) or os.path.islink(registry):
        raise Refused("registry and its directory must not be symlinks")
    os.chmod(root, 0o700)
    created = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    record = "\t".join((repo, path, "worktree", seat, row, created)) + "\n"

    try:
        descriptor = os.open(registry, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        existing = ""
    else:
        try:
            lock_registry(descriptor, fcntl.LOCK_SH, registry)
            check_reader(registry, descriptor)
            existing = read_descriptor(descriptor, registry)
        finally:
            os.close(descriptor)
    prior = parse_transfer_registry(existing or HEADER, registry)
    matches = [item for item in prior if item[1] == path]
    if matches:
        if matches[0][:5] == (repo, path, "worktree", seat, row):
            print(f"adopted {path}: already registered", flush=True)
        else:
            print(f"refused {path}: already registered with different ownership", flush=True)
        return 0

    prospective = existing or HEADER + "\n"
    prefix = "" if prospective.endswith("\n") else "\n"
    with tempfile.TemporaryDirectory(prefix=".cleanup-items-adopt-", dir=root) as candidate_dir:
        os.chmod(candidate_dir, 0o700)
        candidate_registry = os.path.join(candidate_dir, "cleanup-items.tsv")
        candidate_descriptor = os.open(
            candidate_registry,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
        )
        try:
            os.write(
                candidate_descriptor,
                (prospective + prefix + record).encode("utf-8"),
            )
        finally:
            os.close(candidate_descriptor)

        line = shlex.join(("git", "-C", repo, "worktree", "remove", path))
        guard = os.path.expanduser(
            os.environ.get(
                "CLEANUP_GUARD",
                os.path.join("~", ".claude", "hooks", "destructive-command-guard.sh"),
            )
        )
        reason = guard_reason(guard, candidate_registry, seat, repo, path, line)
        if reason is None:
            reason = legacy_adoption_reason(repo, path)
        if reason is not None:
            print(f"refused {path}: {reason}", flush=True)
            return 0

        if not os.path.exists(registry):
            reject_pending(registry)
        descriptor = os.open(
            registry, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600
        )
        try:
            lock_registry(descriptor, fcntl.LOCK_EX, registry)
            check_reader(registry, descriptor)
            os.fchmod(descriptor, 0o600)
            current = read_descriptor(descriptor, registry)
            current_prior = parse_transfer_registry(current or HEADER, registry)
            current_matches = [item for item in current_prior if item[1] == path]
            if current_matches:
                if current_matches[0][:5] == (repo, path, "worktree", seat, row):
                    print(f"adopted {path}: already registered", flush=True)
                else:
                    print(
                        f"refused {path}: already registered with different ownership",
                        flush=True,
                    )
                return 0
            current_prefix = "" if current.endswith("\n") or not current else "\n"
            if not current:
                current_prefix = HEADER + "\n"
            append_block(descriptor, (current_prefix + record).encode(), registry)
        finally:
            os.close(descriptor)
    print(f"adopted {path}", flush=True)
    return 0


def seat_label(value: str, role: str) -> str:
    if SEAT_LABEL.fullmatch(value) is None:
        raise Refused(f"{role} label invalid: {value!r}")
    return value


def seat_registry(scratch: str, label: str, role: str) -> str:
    """Derive a seat's registry from its lifecycle scratch, as launch-seat does."""
    field(scratch, f"{role} scratch")
    if not os.path.isabs(scratch):
        raise Refused(f"{role} scratch must be absolute")
    return os.path.join(
        os.path.realpath(scratch), f"watch-{label}", REGISTRY_BASENAME
    )


def open_trusted_registry(registry: str, role: str, flags: int) -> int:
    """Open a registry only if it passes the cleanup guard's trust checks."""
    name = f"{role} registry {registry}"
    if os.path.basename(registry) != REGISTRY_BASENAME:
        raise Refused(f"{name}: basename must be {REGISTRY_BASENAME}")
    if not os.path.isabs(registry) or os.path.realpath(registry) != registry:
        raise Refused(f"{name}: not an absolute canonical path (symlink component)")
    uid = os.getuid()
    try:
        parent = os.lstat(os.path.dirname(registry))
    except OSError as exc:
        raise Refused(f"{name}: directory unreadable: {exc.strerror or exc}") from exc
    if not stat.S_ISDIR(parent.st_mode):
        raise Refused(f"{name}: parent is not a directory")
    if parent.st_uid != uid:
        raise Refused(f"{name}: directory not owned by the current user")
    if stat.S_IMODE(parent.st_mode) != 0o700:
        raise Refused(
            f"{name}: directory mode {stat.S_IMODE(parent.st_mode):04o}, expected 0700"
        )
    try:
        descriptor = os.open(registry, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        raise Refused(f"{name}: missing") from exc
    except OSError as exc:
        raise Refused(f"{name}: cannot open: {exc.strerror or exc}") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Refused(f"{name}: not a regular file")
        if info.st_uid != uid:
            raise Refused(f"{name}: not owned by the current user")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise Refused(
                f"{name}: mode {stat.S_IMODE(info.st_mode):04o}, expected 0600"
            )
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def lock_registry(descriptor: int, operation: int, name: str) -> None:
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    while True:
        try:
            fcntl.flock(descriptor, operation | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise Refused(f"{name}: lock busy") from None
            time.sleep(0.05)


def read_descriptor(descriptor: int, name: str) -> str:
    os.lseek(descriptor, 0, os.SEEK_SET)
    chunks = []
    while True:
        chunk = os.read(descriptor, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    try:
        return b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Refused(f"{name}: not UTF-8") from exc


def validate_other_row(parts, *, claim=False):
    """Lifecycle claims keep their recorded spelling if a symlink appears later.

    A changed path is never followed for absence proof. Plan still checks
    live canonical paths before consulting policy.
    """
    repo, path, kind, seat, row, created = parts
    for value, label in zip(
        parts, ("repo", "path", "kind", "seat", "row", "created_at")
    ):
        field(value, label)
    if ROW_KIND.fullmatch(kind) is None:
        raise Refused("kind is malformed")
    if not os.path.isabs(repo) or os.path.realpath(repo) != repo:
        raise Refused("repo must be an absolute realpath")
    canonical = os.path.normpath if claim and kind == "worktree" else os.path.realpath
    if not os.path.isabs(path) or canonical(path) != path or path.startswith("//"):
        raise Refused("path must be an absolute realpath")
    if STAMP.fullmatch(created) is None:
        raise Refused("created_at must be UTC YYYY-MM-DDTHH:MM:SSZ")
    return repo, path, kind, seat, row, created


def parse_transfer_registry(
    text: str, name: str, *, claim=False
) -> list[tuple[str, str, str, str, str, str]]:
    """Validate all kinds and reject duplicate paths before selection."""
    body = text[:-1] if text.endswith("\n") else text
    lines = body.split("\n")
    if lines[0] != HEADER:
        raise Refused(f"{name}: malformed registry header")
    rows = []
    for number, line in enumerate(lines[1:], start=2):
        parts = line.split("\t")
        try:
            if len(parts) != 6:
                raise Refused("registry row must have six TSV fields")
            rows.append(validate_other_row(parts, claim=claim))
        except Refused as exc:
            raise Refused(f"{name}: line {number}: {exc}") from exc
    seen: set[str] = set()
    for item in rows:
        if item[1] in seen:
            raise Refused(f"{name}: duplicate path {item[1]}")
        seen.add(item[1])
    return rows


def under(path: str, root: str) -> bool:
    """True when ``path`` is ``root`` or lies below it.

    Both are resolved (symlink-free, absolute) paths; the prefix must end at
    a path-component boundary, so ``/a/b`` is not under ``/a/bc``.
    """
    if path == root:
        return True
    base = root if root.endswith(os.sep) else root + os.sep
    return path.startswith(base)


def read_private_text(path: str) -> str | None:
    """The text of a regular file read without following a final symlink.

    A missing, symlinked, non-regular or unreadable file gives ``None``.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        with os.fdopen(os.dup(descriptor), encoding="utf-8") as stream:
            return stream.read()
    except (OSError, UnicodeError):
        return None
    finally:
        os.close(descriptor)


def parse_inherited_roots(text: str) -> list[tuple[str, str, str, str]] | None:
    """The entries of an inherited-roots record, or ``None`` when malformed.

    ``inherited-roots.tsv`` sits beside a seat's registry
    (``<scratch>/watch-<label>/``); lifecycle writers hold the exclusive
    registry lock. Its grammar is exactly:

    - an empty file (created, never written): no entries; otherwise
    - the line ``path<TAB>from<TAB>row<TAB>created_at``, then one line per
      carried row: ``<path>\t<from>\t<row>\t<created_at>``, where ``path``
      is the absolute, normalised path of a row an earlier transfer carried
      to this seat, ``from`` is the seat label it came from, ``row`` is the
      row id (non-empty, no tab or newline) and ``created_at`` is a UTC
      ``YYYY-MM-DDTHH:MM:SSZ`` stamp;
    - every line, the last included, ends in a newline.

    Any other text (a torn last line, a wrong header, a line with another
    field count or a bad field) is malformed as a whole: ``None``.
    """
    if text == "":
        return []
    if not text.endswith("\n"):
        return None
    lines = text[:-1].split("\n")
    if lines[0] != INHERITED_ROOTS_HEADER:
        return None
    entries = []
    seen = set()
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) != 4:
            return None
        path, origin, row, created = parts
        try:
            for value, name in zip(parts, ("path", "from", "row", "created_at")):
                field(value, name)
        except Refused:
            return None
        if (
            not os.path.isabs(path)
            or os.path.normpath(path) != path
            or path in seen
            or SEAT_LABEL.fullmatch(origin) is None
            or STAMP.fullmatch(created) is None
        ):
            return None
        entries.append((path, origin, row, created))
        seen.add(path)
    return entries


def open_metadata(path: str, name: str) -> int:
    """Create or open a private sidecar beside a locked registry."""
    try:
        descriptor = os.open(
            path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
    except FileExistsError:
        descriptor = None
    except OSError as exc:
        raise Refused(f"{name}: cannot create: {exc.strerror or exc}") from exc
    if descriptor is not None:
        try:
            os.fchmod(descriptor, 0o600)
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        raise Refused(f"{name}: cannot open: {exc.strerror or exc}") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise Refused(f"{name}: not a regular file")
        if info.st_uid != os.getuid():
            raise Refused(f"{name}: not owned by the current user")
        if stat.S_IMODE(info.st_mode) != 0o600:
            raise Refused(
                f"{name}: mode {stat.S_IMODE(info.st_mode):04o}, expected 0600"
            )
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def append_block(descriptor: int, payload: bytes, name: str) -> int:
    """Append ``payload`` in one write and return the size before it.

    A short or failed write is cut back to that size, so nothing is appended.
    """
    size = os.lseek(descriptor, 0, os.SEEK_END)
    try:
        written = os.write(descriptor, payload)
    except OSError:
        os.ftruncate(descriptor, size)
        raise
    if written != len(payload):
        os.ftruncate(descriptor, size)
        raise Refused(f"{name}: short write; nothing appended")
    return size


def require(condition, reason="invalid metadata"):
    if not condition:
        raise Refused(reason)


def strict_json(text):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON key")
        return obj

    try:
        return json.loads(text, object_pairs_hook=unique)
    except (ValueError, RecursionError) as exc:
        raise Refused("invalid metadata JSON") from exc


def shape(value, keys):
    require(isinstance(value, dict) and value.keys() == set(keys.split()))
    if "version" in value:
        require(type(value["version"]) is int and value["version"] == 1)


def private_json(path):
    require(os.path.isabs(path) and os.path.realpath(path) == str(path), "noncanonical metadata path")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600,
                "untrusted metadata file")
        return strict_json(read_descriptor(fd, str(path)))
    finally:
        os.close(fd)


def volume_manifest(path):
    if path is None:
        return {}
    data = private_json(path)
    shape(data, "version volumes")
    require(isinstance(data["volumes"], list))
    volumes = {}
    for entry in data["volumes"]:
        shape(entry, "root id")
        root, expected = entry["root"], entry["id"]
        require(isinstance(root, str) and absolute_real(root, "root") == root
                and root not in volumes and isinstance(expected, str) and expected.strip(),
                "invalid volume proof")
        volumes[root] = field(expected, "volume id")
    return volumes


def mounted_id(root):
    if sys.platform != "darwin":
        return None
    result = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", root],
                            capture_output=True, timeout=5)
    if result.returncode == 0:
        info = plistlib.loads(result.stdout)
        if isinstance(info, dict) and info.get("MountPoint") == root:
            return info.get("VolumeUUID")
    return None


def inode(info):
    return [info.st_dev, info.st_ino]


def directory_id(path):
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ProbeFailed("not a directory")
    return inode(info)


def inventory(repo):
    """Strict local inventory plus admin entries Git can omit from a listing."""
    if report_git(repo, "rev-parse", "--show-toplevel") != repo + "\n":
        raise ProbeFailed("repository unavailable")
    common = report_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\n")
    if not os.path.isabs(common) or os.path.realpath(common) != common:
        raise ProbeFailed("invalid common directory")
    identity = [common, *directory_id(common)]
    listing = report_git(repo, "worktree", "list", "--porcelain", "-z")
    if not listing.endswith("\0\0"):
        raise ProbeFailed("incomplete inventory")
    registrations = {}
    for record in listing[:-2].split("\0\0"):
        path = record.partition("\0")[0].removeprefix("worktree ")
        if not record.startswith("worktree ") or not os.path.isabs(path):
            raise ProbeFailed("invalid inventory")
        registrations[os.path.realpath(path)] = []
    admins = Path(common) / "worktrees"
    try:
        directory_id(admins)
    except FileNotFoundError:
        return identity, registrations
    for admin in admins.iterdir():
        admin_id = directory_id(admin)
        link = admin / "gitdir"
        if not stat.S_ISREG(link.lstat().st_mode):
            raise ProbeFailed("invalid admin pointer")
        pointer = link.read_text(encoding="utf-8").removesuffix("\n")
        if not pointer.endswith("/.git") or "\n" in pointer:
            raise ProbeFailed("invalid admin pointer")
        path = os.path.realpath(admin / os.path.dirname(pointer))
        registrations.setdefault(path, []).append([str(admin), *admin_id])
    return identity, registrations


def absent_parent(path, root):
    """Require a reachable parent on the expected mount; never follow a link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open("/", flags)
        stack.callback(os.close, fd)
        device = os.fstat(fd).st_dev if root == "/" else None
        current = Path("/")
        for component in Path(path).parent.parts[1:]:
            current /= component
            fd = os.open(component, flags, dir_fd=fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if str(current) == root:
                device = info.st_dev
            if device is not None and info.st_dev != device:
                return None
        if device is not None:
            try:
                os.stat(os.path.basename(path), dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return inode(os.fstat(fd))
    return None


def observe(row, volumes, cache):
    repo, path = row[:2]
    root = max((r for r in volumes if under(path, r)), key=len, default=None)
    evidence = dict(common=None, admin=None, tree=None, volume=None, parent=None)
    try:
        evidence["tree"] = inode(os.lstat(path))
    except FileNotFoundError:
        pass
    except OSError:
        return "absence_unverified", evidence
    if repo not in cache:
        try:
            cache[repo] = inventory(repo)
        except (OSError, ValueError, ProbeFailed):
            cache[repo] = None
    if cache[repo] is not None:
        common, registered = cache[repo]
        evidence.update(common=common, admin=registered.get(path))
    try:
        if root is None or mounted_id(root) != volumes[root]:
            return "volume_unverified", evidence
    except (OSError, subprocess.TimeoutExpired, plistlib.InvalidFileException, ExpatError, ValueError):
        return "volume_unverified", evidence
    evidence["volume"] = [root, volumes[root]]
    try:
        evidence["parent"] = absent_parent(path, root)
    except OSError:
        return "absence_unverified", evidence
    if evidence["parent"] is None or evidence["tree"] is not None:
        return "absence_unverified", evidence
    if evidence["common"] is None:
        return "inventory_unknown", evidence
    if evidence["admin"] is not None:
        return "git_metadata_remaining", evidence
    return "verified_absent", evidence


CARRIED = ("carried", "held", "reseated")
CONFLICTS = ("repository_mismatch", "kind_mismatch", "owner_mismatch",
             "predecessor_row_mismatch", "retirement_unproven", "identity_changed")
PENDING = ("volume_unverified", "absence_unverified", "inventory_unknown", "git_metadata_remaining")


def classify(source, existing, successor, reclaim):
    if existing is None:
        return "carried", None
    if existing[0] != source[0]:
        return "conflict", "repository_mismatch"
    if existing[2] != source[2]:
        return "conflict", "kind_mismatch"
    if existing[3] == successor:
        return "held", None
    if existing[3] != source[3]:
        return "conflict", "owner_mismatch"
    if existing != source:
        return "conflict", "predecessor_row_mismatch"
    if not reclaim:
        return "conflict", "retirement_unproven"
    return "reseated", None


def validate_tuple(row):
    require(isinstance(row, list) and len(row) == 6 and all(isinstance(x, str) for x in row))
    for value in row:
        field(value, "row field")
    require(all(os.path.isabs(p) and os.path.normpath(p) == p for p in row[:2])
            and ROW_KIND.fullmatch(row[2]) and STAMP.fullmatch(row[5]))


def valid_inode(value):
    return isinstance(value, list) and len(value) == 2 and all(type(n) is int for n in value)


def validate_outcomes(text):
    require(not text or text.endswith("\n"), "torn transition record")
    seen = set()
    for line in text.split("\n")[:-1]:
        item = strict_json(line)
        shape(item, "version transaction source target state reason evidence")
        tx, row, target = item["transaction"], item["source"], item["target"]
        require(isinstance(tx, str) and re.fullmatch("[0-9a-f]{32}", tx))
        validate_tuple(row)
        require(row[2] == "worktree" and (tx, row[1]) not in seen)
        seen.add((tx, row[1]))
        if target is not None:
            validate_tuple(target)
            require(row[1] == target[1])
        state, reason = item["state"], item["reason"]
        require((state == "gone" and reason == "verified_absent")
                or (state == "conflict" and reason in CONFLICTS)
                or (state in (*CARRIED, "retained") and reason in (*PENDING, "identity_changed")))
        e = item["evidence"]
        shape(e, "tree common admin volume parent")
        for key in ("tree", "parent"):
            require(e[key] is None or valid_inode(e[key]))
        if e["volume"] is not None:
            v = e["volume"]
            require(isinstance(v, list) and len(v) == 2 and all(isinstance(x, str) and x for x in v)
                    and os.path.isabs(v[0]) and under(row[1], v[0]))
        require(e["admin"] is None or isinstance(e["admin"], list))
        for entry in (e["admin"] or []) + ([e["common"]] if e["common"] is not None else []):
            require(isinstance(entry, list) and len(entry) == 3 and isinstance(entry[0], str)
                    and os.path.isabs(entry[0]) and valid_inode(entry[1:]))
        if state == "gone":
            require(e["volume"] and e["parent"] and e["common"]
                    and e["tree"] is None and e["admin"] is None)
        yield item


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish_journal(path, journal):
    # Only the journal is replaced. The registry inode is the lock.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(json.dumps(dict(journal, checksum=digest(json.dumps(journal)))).encode())
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)
    sync_directory(path.parent)


def write_image(fd, before, after, name):
    if after.startswith(before):
        append_block(fd, after[len(before):], name)
    else:
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        if os.write(fd, after) != len(after):
            raise Refused(f"{name}: short rewrite")
    os.fsync(fd)


class Registry:
    """One registry transaction. All descriptors live until both seats finish."""

    def __init__(self, path, role, stack):
        self.path = Path(path)
        self.role = role
        self.journal = self.path.with_name(JOURNAL)
        self.stack = stack
        self.directory = inode(self.path.parent.lstat())
        fd = open_trusted_registry(path, role, os.O_RDWR)
        stack.callback(os.close, fd)
        self.files = {REGISTRY_BASENAME: fd}
        self.names = {REGISTRY_BASENAME: f"{role} registry {path}"}

    def verify(self):
        parent = self.path.parent.lstat()
        require(self.directory == inode(parent) and parent.st_uid == os.getuid()
                and stat.S_IMODE(parent.st_mode) == 0o700 and self.path.resolve() == self.path,
                "registry directory identity_changed")
        for key, fd in self.files.items():
            info = os.fstat(fd)
            require(os.path.samestat(info, self.path.with_name(key).lstat())
                    and info.st_nlink == 1 and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o600, "registry identity_changed")

    def sidecars(self, recovering=False):
        for key in (INHERITED_ROOTS_BASENAME, OUTCOMES):
            if key in self.files:
                continue
            path = self.path.with_name(key)
            if recovering:
                path.lstat()
            label = "inherited-roots record" if key == INHERITED_ROOTS_BASENAME else key
            self.names[key] = f"{self.role} {label} {path}"
            fd = open_metadata(str(path), self.names[key])
            self.stack.callback(os.close, fd)
            self.files[key] = fd
        self.verify()

    def load(self):
        self.verify()
        try:
            self.journal.lstat()
        except FileNotFoundError:
            pass
        else:
            self.recover()
        self.text = read_descriptor(self.files[REGISTRY_BASENAME], self.names[REGISTRY_BASENAME])
        self.rows = parse_transfer_registry(self.text, self.names[REGISTRY_BASENAME], claim=True)

    def preflight(self):
        self.sidecars()
        self.roots = read_descriptor(self.files[INHERITED_ROOTS_BASENAME], self.names[INHERITED_ROOTS_BASENAME])
        self.entries = parse_inherited_roots(self.roots)
        require(self.entries is not None, self.names[INHERITED_ROOTS_BASENAME] + ": malformed record")
        self.history = read_descriptor(self.files[OUTCOMES], OUTCOMES)
        for _ in validate_outcomes(self.history):
            pass

    def check_snapshot(self):
        self.verify()
        require(read_descriptor(self.files[REGISTRY_BASENAME], self.path) == self.text,
                "registry identity_changed")

    def recover(self):
        try:
            data = private_json(self.journal)
            shape(data, "version registry directory state transaction files checksum")
            require(data.pop("checksum") == digest(json.dumps(data)))
            require(data["registry"] == str(self.path) and valid_inode(data["directory"])
                    and data["directory"] == self.directory and data["state"] in ("prepared", "committed"))
            self.sidecars(recovering=True)
            images = data["files"]
            require(isinstance(images, dict) and images.keys() == self.files.keys())
            restore = []
            for key in (INHERITED_ROOTS_BASENAME, REGISTRY_BASENAME, OUTCOMES):
                fd, image = self.files[key], images[key]
                shape(image, "inode before after old_hash new_hash")
                require(valid_inode(image["inode"]) and image["inode"] == inode(os.fstat(fd)))
                old, new = image["before"], image["after"]
                require(isinstance(old, str) and isinstance(new, str)
                        and digest(old) == image["old_hash"] and digest(new) == image["new_hash"])
                if key == REGISTRY_BASENAME:
                    for text in (old, new):
                        parse_transfer_registry(text, self.names[key], claim=True)
                elif key == INHERITED_ROOTS_BASENAME:
                    require(all(parse_inherited_roots(text) is not None for text in (old, new)))
                else:
                    require(new.startswith(old) and new != old)
                    for _ in validate_outcomes(old):
                        pass
                    cache = {}
                    for item in validate_outcomes(new[len(old):]):
                        require(item["transaction"] == data["transaction"])
                        e = item["evidence"]
                        volumes = dict([e["volume"]]) if e["volume"] else {}
                        if item["state"] in (*CARRIED, "gone"):
                            require(observe(item["source"], volumes, cache)[1] == e)
                current = os.pread(fd, os.fstat(fd).st_size, 0)
                before, after = old.encode(), new.encode()
                if after.startswith(before):
                    require(current.startswith(before) and after.startswith(current))
                else:
                    require(before.startswith(current) or after.startswith(current))
                desired = after if data["state"] == "committed" else before
                if current != desired:
                    restore.append((fd, current, desired, self.names[key]))
            self.verify()
            for args in restore:
                fd, current, desired, name = args
                if current.startswith(desired):
                    os.ftruncate(fd, len(desired))
                else:
                    write_image(fd, current, desired, name)
            for fd in self.files.values():
                os.fsync(fd)
            self.finish()
        except (OSError, ValueError, ProbeFailed) as exc:
            raise Refused(f"recovery_required: {exc}") from exc

    def finish(self):
        self.journal.unlink()
        sync_directory(self.path.parent)

    def commit(self, outcomes, successor, check):
        """Record provenance first, then claims, then outcomes; recover on retry."""
        gone = {i["source"][1] for i in outcomes if i["state"] == "gone"
                and (successor is None or i["target"] is not None)}
        carried = {i["source"][1]: i for i in outcomes if i["state"] in CARRIED}
        stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = {row[1]: row for row in self.rows if row[1] not in gone}
        discharged = {(row[1], row[4]) for row in self.rows if row[1] in gone}
        entries = {e[0]: e for e in self.entries if (e[0], e[2]) not in discharged}
        for path, item in carried.items():
            src = item["source"]
            if item["state"] != "held":
                created = stamp if item["state"] == "carried" else src[5]
                rows[path] = (*src[:3], successor, src[4], created)
            row_id = rows[path][4]
            if path not in entries or entries[path][1:3] != (src[3], row_id):
                entries[path] = (path, src[3], row_id, stamp)
        registry = "\n".join([HEADER, *("\t".join(row) for row in rows.values())])
        if self.text.endswith("\n") or any(i["state"] == "carried" for i in outcomes):
            registry += "\n"
        roots = self.roots
        if entries or self.entries:
            roots = INHERITED_ROOTS_HEADER + "\n" + "".join("\t".join(e) + "\n" for e in entries.values())
        tx = uuid.uuid4().hex
        history = self.history + "".join(json.dumps(dict(i, version=1, transaction=tx)) + "\n"
                                         for i in outcomes)
        images = {}
        for key, before, after in ((INHERITED_ROOTS_BASENAME, self.roots, roots),
                                   (REGISTRY_BASENAME, self.text, registry),
                                   (OUTCOMES, self.history, history)):
            fd = self.files[key]
            require(read_descriptor(fd, self.names[key]) == before, "identity_changed")
            images[key] = dict(inode=inode(os.fstat(fd)), before=before, after=after,
                               old_hash=digest(before), new_hash=digest(after))
        journal = dict(version=1, state="prepared", transaction=tx, registry=str(self.path),
                       directory=self.directory, files=images)
        self.verify()
        reject_pending(self.path)
        publish_journal(self.journal, journal)
        try:
            # Check immediately before exposing claims, after provenance
            # is durable. A swap rolls back only our own provenance bytes.
            for key, image in images.items():
                if key == REGISTRY_BASENAME and not check(outcomes):
                    roots_image = images[INHERITED_ROOTS_BASENAME]
                    if roots_image["before"] != roots_image["after"]:
                        fd = self.files[INHERITED_ROOTS_BASENAME]
                        self.verify()
                        require(read_descriptor(fd, self.path) == roots_image["after"], "identity_changed")
                        if roots.startswith(self.roots):
                            os.ftruncate(fd, len(self.roots.encode()))
                            os.fsync(fd)
                        else:
                            write_image(fd, roots.encode(), self.roots.encode(),
                                        self.names[INHERITED_ROOTS_BASENAME])
                    self.finish()
                    return False
                if image["before"] != image["after"]:
                    self.verify()
                    require(read_descriptor(self.files[key], self.names[key]) == image["before"],
                            "identity_changed")
                    write_image(self.files[key], image["before"].encode(),
                                image["after"].encode(), self.names[key])
            self.verify()
            for key, image in images.items():
                require(read_descriptor(self.files[key], self.names[key]) == image["after"],
                        "identity_changed")
            journal["state"] = "committed"
            publish_journal(self.journal, journal)
        except (OSError, Refused):
            self.recover()
            raise
        self.finish()
        self.text = registry
        return True


@contextmanager
def locked_registries(source, target=None):
    with ExitStack() as stack:
        src = Registry(source, "predecessor" if target else "source", stack)
        dst = Registry(target, "successor", stack) if target else None
        stores = [src, dst] if dst else [src]
        for store in sorted(stores, key=lambda s: s.path):
            lock_registry(store.files[REGISTRY_BASENAME], fcntl.LOCK_EX, store.names[REGISTRY_BASENAME])
        for store in stores:
            store.load()
        yield src, dst


def transition(src, dst, owned, volumes, successor=None, reclaim=False):
    if not owned:
        return []
    present = {row[1]: row for row in dst.rows} if dst else {}
    initial = {}
    outcomes = []
    for row in owned:
        target = present.get(row[1])
        state, reason = classify(row, target, successor, reclaim) if dst else ("retained", None)
        pending, evidence = observe(row, volumes, initial)
        if not reason:
            reason = pending
            if pending == "verified_absent":
                state = "gone"
        outcomes.append(dict(source=row, target=target, state=state, reason=reason, evidence=evidence))
    (dst or src).preflight()
    if dst and any(i["state"] == "gone" for i in outcomes):
        src.preflight()

    def check(batch):
        src.check_snapshot()
        if dst:
            dst.check_snapshot()
        current = {}
        unchanged = True
        for item in batch:
            if (item["state"] in (*CARRIED, "gone")
                    and observe(item["source"], volumes, current)[1] != item["evidence"]):
                item.update(state="conflict" if dst else "retained", reason="identity_changed")
                unchanged = False
        return unchanged

    # Target first: a stop between commits leaves the source available for
    # retry. Never retire the only remaining claim on an incomplete target.
    # Each retry converts at least one changing path to a retained conflict.
    while not (dst or src).commit(outcomes, successor, check):
        continue
    if dst:
        gone = [i for i in outcomes if i["state"] == "gone"]
        if gone:
            while not src.commit(gone, None, check):
                # A replacement after the target committed must not inherit
                # its absence proof. Record the conflict and keep the source.
                pass
    return outcomes


def reconcile(args):
    volumes = volume_manifest(args.volume_proof)
    paths = set(args.path or ())
    for path in paths:
        require(os.path.isabs(path), "path must be absolute")
    field(args.seat or args.row or "", "selector")
    with locked_registries(args.registry) as (src, _):
        selected = [r for r in src.rows if r[2] == "worktree" and (r[3] == args.seat or r[4] == args.row)
                    and (not paths or r[1] in paths)]
        outcomes = transition(src, None, selected, volumes)
    for item in outcomes:
        print("cleanup_reconcile_result:", json.dumps(item))
    return int(any(i["state"] != "gone" for i in outcomes))


def transfer_rows(args: argparse.Namespace) -> int:
    predecessor = seat_label(args.from_label, "predecessor")
    successor = seat_label(args.to_label, "successor")
    if predecessor == successor:
        raise Refused("predecessor and successor are the same seat")
    source = seat_registry(args.scratch, predecessor, "predecessor")
    target = seat_registry(
        args.successor_scratch or args.scratch, successor, "successor"
    )
    caller_registry = getattr(args, "caller_registry", None)
    if caller_registry is not None:
        field(caller_registry, "caller registry")
        if target != caller_registry or os.path.realpath(caller_registry) != caller_registry:
            raise Refused("caller registry does not rebuild from its scratch and seat (canonical path required)")
    if source == target:
        raise Refused("predecessor and successor share one registry")
    volumes = volume_manifest(args.volume_proof)
    with locked_registries(source, target) as (src, dst):
        owned = [item for item in src.rows if item[2] == "worktree" and item[3] == predecessor]
        outcomes = transition(src, dst, owned, volumes, successor, args.reclaim_predecessor)
    for item in outcomes:
        print("cleanup_transfer_result:", json.dumps(item))
    count = sum(i["state"] == "carried" for i in outcomes)
    print(f"cleanup_transfer: {count} rows from {predecessor} to {successor}")
    if args.report_paths:
        for item in outcomes:
            if item["state"] in CARRIED:
                print("cleanup_transfer_path:", item["source"][1])
    return int(any(i["state"] == "conflict" for i in outcomes))


def transfer(args: argparse.Namespace) -> int:
    try:
        return transfer_rows(args)
    except Refused as exc:
        raise Refused(f"cleanup_transfer refused: {exc}") from exc


def cleanup_log(path: str, text: str) -> None:
    """Append one timestamped line to the cleanup log, dropping it on any failure.

    The log only records: a line that cannot be written (an unwritable
    directory, a path that is a directory, a symlink or a fifo with no reader,
    a full disk) is dropped, and the plan's output and exit code do not change.

    As in the merge tool's refusal log, the log is never shortened: the
    whole line is written (looping on partial writes), and on a failure that
    cannot be finished past (a short write, EFBIG past a file-size limit) the
    write stops and the fragment stays. Before writing, the log's last byte is
    read (pread; the log is opened read-write), and if the log is not empty
    and does not end in a newline a newline is written first, so a torn tail
    is closed off and this line starts on its own. A torn fragment can remain
    as one unparseable line; no other writer's line is ever lost. SIGXFSZ is
    ignored (CPython already ignores it at startup; this keeps it so), so a
    file-size limit fails the write instead of killing the sweep. Appenders
    take a non-blocking flock and drop the line when it is busy. Only a
    regular file is written.
    """
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    text = text.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n")
    data = f"{stamp} worktree-sweep {text}\n".encode("utf-8")
    flags = (
        os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        | os.O_CLOEXEC
    )
    try:
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        handle = os.open(path, flags, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(handle).st_mode):
                raise OSError("not a regular file")
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Nothing here ever shortens the log. A torn tail left by an earlier
            # writer is closed off with a newline, so this line starts on its own.
            size = os.fstat(handle).st_size
            if size and os.pread(handle, 1, size - 1) != b"\n":
                data = b"\n" + data
            done = 0
            while done < len(data):
                written = os.write(handle, data[done:])
                if written <= 0:
                    raise OSError("short write")
                done += written
        finally:
            os.close(handle)
    except Exception:
        pass


def path_missing(path: str) -> bool:
    """True only when ``path`` does not exist on disk.

    A path that exists but cannot be inspected (a permission error, say) is
    not missing: it keeps the policy's normal refusal.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def plan(args: argparse.Namespace) -> int:
    registry = registry_path(args.registry)
    # The seat's scratch holds its registry (`<scratch>/watch-<label>/`), so
    # the log defaults to that directory; the landing step names its own scratch.
    log_path = args.cleanup_log or os.path.join(
        os.path.dirname(registry), "cleanup.log"
    )
    rows = read_registry(registry)
    paths = set(args.path) if args.path is not None else None
    selected = [
        item
        for item in rows
        if item[2] == "worktree" and ((args.row is not None and item[4] == args.row)
            or (args.seat is not None and item[3] == args.seat))
        and (paths is None or item[1] in paths)
    ]
    guard = os.path.expanduser(
        os.environ.get(
            "CLEANUP_GUARD",
            os.path.join("~", ".claude", "hooks", "destructive-command-guard.sh"),
        )
    )
    for repo, path, _, seat, _, _ in selected:
        if path_missing(path):
            # Already removed: report it, never as a kept tree. A path that
            # exists but is not a worktree still goes through the policy.
            print(f"gone {path}", flush=True)
            cleanup_log(log_path, f"plan gone {path}")
            continue
        reason = policy_reason(repo, path)
        line = shlex.join(("git", "-C", repo, "worktree", "remove", path))
        if reason is None:
            reason = guard_reason(guard, registry, seat, repo, path, line)
        if reason is None:
            print(line, flush=True)
        else:
            print(f"kept {path}: {reason}", flush=True)
            cleanup_log(log_path, f"plan kept {path}: {reason}")
    return 0


REPORT_SECONDS = 5.0
VOLUMES_ROOT = Path("/Volumes")


def external_work_roots():
    """The work folder of every mounted external volume (one level under the volumes folder; a symlinked entry is skipped)."""
    try:
        return sorted(v / "work" for v in VOLUMES_ROOT.iterdir() if not v.is_symlink() and (v / "work").is_dir())
    except OSError:
        return []


def volume_label(path):
    """The mounted volume's name for a path under the volumes folder, else home."""
    if path.is_relative_to(VOLUMES_ROOT):
        return path.relative_to(VOLUMES_ROOT).parts[0]
    return "home"


@contextmanager
def report_deadline(path, errors):
    """Bound filesystem reads as well as Git. Never nest these timers."""
    def expired(*_):
        raise ProbeFailed("deadline exceeded")

    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, REPORT_SECONDS)
        yield
    except (OSError, ValueError, ProbeFailed) as exc:
        errors.append(f"{path}: {exc}")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def report_git(path, *args, allowed=(0,)):
    # No index refresh, lazy object retrieval, fsmonitor or transport.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    result = subprocess.run(
        ["git", "-C", str(path), "-c", "core.fsmonitor=false",
         "-c", "core.hooksPath=/dev/null", *args],
        env=env, capture_output=True, text=True, errors="surrogateescape",
    )
    if result.returncode not in allowed:
        raise ProbeFailed(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def report_eligibility(path):
    if not report_git(path, "symbolic-ref", "--quiet", "--short", "HEAD", allowed=(0, 1)):
        return "keep: detached HEAD"
    report_git(path, "rev-parse", "--verify", "HEAD")
    # Even status can execute a configured clean filter (for example LFS).
    if report_git(path, "config", "--name-only", "--get-regexp",
                  r"^filter\..*\.(clean|process)$", allowed=(0, 1)):
        return "unverified: configured filter"
    if report_git(path, "status", "--porcelain=v1", "--untracked-files=all",
                  "--ignore-submodules=all"):
        return "keep: dirty worktree"
    return "unverified: push, merge and open PR"


def report_size(path, boundaries):
    pending = [path]
    total = 0
    while pending:
        item = pending.pop()
        info = item.lstat()
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
        elif stat.S_ISDIR(info.st_mode):
            pending.extend(child for child in item.iterdir() if child not in boundaries)
    return total


def report_inputs(roots, errors):
    """Keep maximal artifact subtrees, not every file in a handback."""
    metadata = {REGISTRY_BASENAME, INHERITED_ROOTS_BASENAME, "cleanup.log",
                LANE_ROOTS_BASENAME, LIFECYCLE_BASENAME, JOURNAL, OUTCOMES}
    records, trees, children = set(), set(), {}
    pending = list(roots)
    while pending:
        path = pending.pop()
        if path in children:
            continue
        with report_deadline(path, errors):
            entries = set(path.iterdir())
            if path / ".git" in entries:
                trees.add(path)
                continue
            children[path] = entries
        for entry in sorted(children.get(path, ())):
            with report_deadline(entry, errors):
                if stat.S_ISDIR(entry.lstat().st_mode):
                    pending.append(entry)
                elif entry.name in metadata:
                    records.add(entry)

    containers = set(roots)
    for path in records | trees:
        for parent in path.parents:
            if parent in containers:
                break
            containers.add(parent)
    known = containers | records | trees
    artifacts = {entry for parent in containers for entry in children.get(parent, ())
                 if entry not in known}
    return records, trees, artifacts


def report_records(records, errors):
    claims = defaultdict(dict)
    inherited = {}
    refusals = {}
    repos = set()
    complete = True
    for file in sorted(records):
        if file.name in (LIFECYCLE_BASENAME, JOURNAL, OUTCOMES):
            continue
        before = len(errors)
        registry_rows = []
        with report_deadline(file, errors):
            if file.name in (REGISTRY_BASENAME, INHERITED_ROOTS_BASENAME):
                registry = file.with_name(REGISTRY_BASENAME)
                fd = os.open(registry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    lock_registry(stream.fileno(), fcntl.LOCK_SH, str(registry))
                    check_reader(registry, stream.fileno())
                    text = read_private_text(str(file))
            else:
                text = read_private_text(str(file))
            if text is None:
                raise ProbeFailed("unreadable record")
            if file.name == INHERITED_ROOTS_BASENAME:
                entries = parse_inherited_roots(text)
                if entries is None:
                    raise ProbeFailed("malformed inherited roots")
                for path, source, row, _ in entries:
                    inherited[file.parent, Path(path), row] = source
                    claims.setdefault(Path(path), {})
            elif file.name == "cleanup.log":
                for line in text.splitlines():
                    _, marker, rest = line.partition(" worktree-sweep plan kept ")
                    if marker and ": " in rest:
                        path = Path(rest.partition(": ")[0])
                        if line[:20] >= refusals.get(path, "")[:20]:
                            refusals[path] = line
            elif file.name == LANE_ROOTS_BASENAME:
                header, *lines = text.splitlines()
                if header != LANE_ROOTS_HEADER:
                    raise ProbeFailed("malformed lane roots")
                for line in lines:
                    path, repo, _, _ = line.split("\t")
                    claims.setdefault(Path(absolute_real(path, "path")), {})
                    repos.add(Path(absolute_real(repo, "repo")))
            else:
                lines = text.splitlines()
                if not lines or lines[0] != HEADER:
                    raise ProbeFailed("malformed registry header")
                registry_rows = lines[1:]
        for number, line in enumerate(registry_rows, 2):
            with report_deadline(f"{file}:{number}", errors):
                repo, path, kind, seat, row, _ = validate_other_row(line.split("\t"))
                repos.add(Path(repo))
                if kind == "worktree":
                    claims[Path(path)][Path(repo), seat] = (file.parent, row)
        if file.name == REGISTRY_BASENAME and len(errors) != before:
            complete = False
    return repos, claims, inherited, refusals, complete


def report_owner(path, claims, inherited, listed):
    # Transfer retains the predecessor's row. Remove sources, not simply
    # the oldest stamp: an idempotent transfer can reuse a successor row.
    owners = set()
    sources = set()
    transferred = set()
    for (repo, seat), (directory, row) in claims.items():
        if listed is not None and repo not in listed:
            continue
        owners.add(seat)
        source = inherited.get((directory, path, row))
        if source:
            sources.add(source)
            transferred.add(seat)
    remaining = owners - sources
    if owners and len(remaining) != 1:
        raise ProbeFailed("ambiguous ownership")
    if not remaining:
        return "-", "unregistered"
    seat = remaining.pop()
    return seat, "transferred" if seat in transferred else "registered"


def report(args):
    errors = []
    roots = set()
    if args.root:
        for path in args.root:
            with report_deadline(path, errors):
                roots.add(path.resolve())
    else:
        for work in (Path.home() / "work", *external_work_roots()):
            with report_deadline(work, errors):
                if not path_missing(work):
                    roots.update(p.resolve() for p in work.iterdir() if p.name.endswith("-lane"))
    records, trees, artifacts = report_inputs(roots, errors)
    repos, claims, inherited, refusals, complete = report_records(records, errors)
    listed = defaultdict(set)
    common_dirs = {}
    for repo in sorted(repos):
        with report_deadline(repo, errors):
            common = report_git(repo, "rev-parse", "--path-format=absolute",
                                "--git-common-dir")
            listing = report_git(repo, "worktree", "list", "--porcelain", "-z")
            for entry in listing.split("\0"):
                if entry.startswith("worktree "):
                    path = Path(entry[9:])
                    if path in claims or any(path.is_relative_to(root) for root in roots):
                        listed[path].add(repo)
            common_dirs[repo] = common

    sections = {"owned": [], "unregistered": [], "artifacts": []}
    totals = defaultdict(lambda: [0, 0, 0])
    for root in roots:
        totals[volume_label(root)]
    if not roots:
        totals["home"] = [0, 0, 0]
    paths = trees | claims.keys() | listed.keys() | artifacts
    for path in sorted(paths):
        volume = volume_label(path)
        row_claims = claims.get(path, {})
        section = "unverified"
        owner, state, reason, size = "-", "unverified", "unverified", "size_unknown"
        with report_deadline(path, errors):
            # Keep the registry claim if probing the tree fails. Only a
            # successful repository check can disprove a path match.
            owner, _ = report_owner(path, row_claims, inherited, None)
            if owner != "-":
                section = "owned"
            elif path in artifacts:
                section = "artifacts"
            elif complete:
                section = "unregistered"
            missing = path_missing(path)
            if section == "artifacts":
                state, reason = "artifact", "keep: not a worktree"
            elif missing:
                state, reason = "gone", "keep: missing"
            elif path_missing(path / ".git"):
                reason = "unverified: missing .git"
            elif all(repo in common_dirs for repo, _ in row_claims):
                if path.resolve(strict=True) != path:
                    raise ProbeFailed("noncanonical worktree path")
                common = report_git(path, "rev-parse", "--path-format=absolute",
                                    "--git-common-dir")
                matching = {repo for repo in listed.get(path, ()) if common_dirs.get(repo) == common}
                owner, lifecycle = report_owner(path, row_claims, inherited, matching)
                if owner == "-":
                    section = "unregistered" if complete else "unverified"
                reason = report_eligibility(path)
                if section != "unverified":
                    state = lifecycle
            size = 0 if missing else report_size(path, paths)
        counts = totals[volume]
        counts[0] += 1
        if isinstance(size, int):
            counts[1] += size
        else:
            counts[2] += 1
        sections.setdefault(section, []).append(
            f"path={path}\towner={owner}\tlifecycle={state}\teligibility={reason}"
            f"\tremote=unverified\trefusal={refusals.get(path, '-')}\tvolume={volume}\tbytes={size}"
        )
    for section, lines in sections.items():
        print(f"[{section}]")
        for line in lines:
            print(line.replace("\n", "\\n").replace("\r", "\\r"))
    for error in sorted(errors):
        print(f"incomplete: {error}")
    for volume, (count, size, unknown) in sorted(totals.items()):
        print(f"summary volume={volume} count={count} bytes={size} size_unknown={unknown}")
    return 2 if errors else int(bool(sections["unregistered"] or sections["artifacts"]))


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("report", help="read-only lane inventory")
    inventory.add_argument("--root", type=Path, action="append",
                           help="scan this lane instead of both work/*-lane sets (repeatable)")
    add = commands.add_parser("register")
    add.add_argument("--registry", required=True)
    add.add_argument("--repo", required=True)
    add.add_argument("--path", required=True)
    add.add_argument("--kind", required=True, choices=("worktree",))
    add.add_argument("--seat", required=True)
    add.add_argument("--row", required=True)
    add.add_argument("--adopt-legacy", action="store_true")
    show = commands.add_parser("plan")
    show.add_argument("--registry", required=True)
    select = show.add_mutually_exclusive_group(required=True)
    select.add_argument("--row")
    select.add_argument("--seat")
    show.add_argument("--cleanup-log")
    show.add_argument("--path", action="append", help="limit selected rows to these exact paths (repeatable)")
    gone = commands.add_parser("reconcile-gone", allow_abbrev=False)
    gone.add_argument("--registry", required=True)
    selector = gone.add_mutually_exclusive_group(required=True)
    selector.add_argument("--row")
    selector.add_argument("--seat")
    gone.add_argument("--path", action="append")
    gone.add_argument("--volume-proof", required=True)
    move = commands.add_parser("transfer", allow_abbrev=False)
    move.add_argument("--reclaim-predecessor", action="store_true",
                      help="assert independently confirmed retirement for exact predecessor rows")
    move.add_argument("--volume-proof")
    move.add_argument("--scratch", required=True)
    move.add_argument("--successor-scratch")
    move.add_argument("--from", dest="from_label", required=True)
    move.add_argument("--to", dest="to_label", required=True)
    move.add_argument("--caller-registry", help="require the rebuilt target to equal this canonical caller registry")
    move.add_argument("--report-paths", action="store_true", help="report every carried path, including already-present rows")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse(argv)
        if args.command == "report":
            return report(args)
        if args.command == "register":
            return adopt_legacy(args) if args.adopt_legacy else register(args)
        if args.command == "transfer":
            return transfer(args)
        if args.command == "reconcile-gone":
            return reconcile(args)
        if args.command == "plan":
            return plan(args)
        raise Refused("unknown command")
    except (Refused, OSError) as exc:
        print(f"worktree-sweep: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
