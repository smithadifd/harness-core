#!/usr/bin/env python3
"""Register seat-created worktrees and print policy-approved removal plans.

``register`` records a linked checkout. ``--adopt-legacy`` also requires
cleanliness, recoverability and approval of the prospective registry row.
``transfer`` copies predecessor claims regardless of location, preserving
conflicts and recording successor provenance. Exit 1 means committed with
conflicts; 2 means incomplete. ``--reclaim-predecessor`` asserts the caller
has independently confirmed retirement. With ``--accepted``, transfer first
requires the predecessor's lifecycle to record its handoff to exactly that
successor (see ``require_acceptance``) and refuses before opening either
registry otherwise. ``reconcile-gone`` and transfer
with ``--volume-proof`` discharge only verified absent, unregistered paths.
These are metadata transitions, never authority to remove a tree. ``plan``
prints commands for separate execution and never changes ownership. Only
``close`` and ``reconcile``, below, remove a tree.
``record-lane-scratch`` writes only the seat's own ``lane-scratches.tsv``
beside its registry (see ``record_lane_scratch``); it never writes the
registry.
Each worktree ``plan`` keeps is also appended, with its reason, as one
timestamped line to ``cleanup.log`` beside the registry (or at
``--cleanup-log``); a line that cannot be written
is dropped and changes nothing else. A row whose path no longer exists on
disk is reported (and logged) as ``gone <path>``; plan never writes the
registry, so the row stays until reconciliation.

``record-context`` binds the observed generation, not historical creation.
``lifecycle`` records use releases and selects obligations. ``prepare-remove``
reserves one attempt; ONLY the owner issues the literal Git call, immediately
while users remain quiescent. ``finish-remove`` records that result and
independently checks both absences. No lock excludes external editors.
``close`` and ``reconcile`` are the one exception to that owner rule.

``record-root`` writes the dispatcher's own creation record,
``<scratch>/row-roots.tsv``, for a tree it has just created, and a nonce in the
tree's admin folder. ``close --row ID`` and ``reconcile`` (every row) take
candidates from that record alone. They remove a tree, with git's own non-force
command, only when its path, identity, repository and branch match the record,
no lane or process is using it, its ledger item reads closed, its one pull
request is merged and holds HEAD, and the installed rails guard accepts that
exact command through a private one-row registry. The checks that can change
meanwhile are made again after the guard accepts, and last of all the tree must
hold the same untracked and ignored files as before the guard ran. Any other
tree is kept, with the reason on its line; nothing is retried and nothing is
asked. ``--dry-run`` makes every check and removes nothing. Exit 2 means a
refusal before any tree is judged (an invalid root or a malformed record), or
an error that stopped the run part way, when the lines already printed stand;
3 means the time budget ran out.

Context input (v1): volume {root,id}, repository, branch, purpose,
review_id, pr, coverage, consumers. The private owner descriptor is an
output, not a grant. Event IDs identify release evidence. After a denial
the owner must resolve the cause, rebind and submit a fresh event. An
interrupted result means the owner has stopped the attempt; age never
cancels it. Exit 1 retains obligations, 2 means accounting is incomplete.

``report`` inventories both volumes' lane directories without contacting a
remote or changing any files. A removals record and a removal reservation
beside a registry are metadata, not artifacts, and the reservation does not
make the inventory incomplete. Exit 1 means unowned trees or artifacts, 2
means incomplete. Byte totals exclude unknown sizes and symbolic links.
"""
from __future__ import annotations

import argparse
from collections import defaultdict, namedtuple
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
LIFECYCLE_FIELDS = 13
JOURNAL = "cleanup-registry-txn.json"
OUTCOMES = "cleanup-transitions.jsonl"
REMOVALS = "cleanup-removals.jsonl"
RESERVATION = "cleanup-removal-pending.json"
EVENTS = ("builder-handback", "pr-merge", "abandon", "seat-retire", "lane-close")
REASONS = frozenset("""
context_missing owner_mismatch identity_changed volume_unverified use_active use_unknown
dirty in_progress locked ignored_unknown nested_protected open_pr abandonment_missing
unpushed pr_unknown git_unknown guard_denied guard_unavailable git_refused
git_metadata_remaining unknown_data postverify_failed execution_unrecorded
persistence_failed recovery_required
""".split())
INHERITED_ROOTS_BASENAME = "inherited-roots.tsv"
INHERITED_ROOTS_HEADER = "path\tfrom\trow\tcreated_at"
LANE_SCRATCHES_BASENAME = "lane-scratches.tsv"
LANE_SCRATCHES_HEADER = "path\tcreated_at"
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
    listing = report_git(repo, "worktree", "list", "--porcelain", "-z")
    require(listing.endswith("\0\0"), "incomplete inventory")
    return {r.partition("\0")[0].removeprefix("worktree ") for r in listing[:-2].split("\0\0")}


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


def reject_journal(registry):
    try:
        os.lstat(Path(registry).with_name(JOURNAL))
    except FileNotFoundError:
        return
    raise Refused("recovery_required: pending registry transaction")


def reject_pending(registry):
    reject_reservation(registry)
    reject_journal(registry)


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


def gh_rows(repo, branch, state, fields, repository=None):
    if shutil.which("gh") is None:
        return None
    try:
        result = subprocess.run(
            [
                "gh", "pr", "list", "--head", branch, "--state", state,
                "--json", fields, "--limit", "2", *(["--repo", repository] if repository else []),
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
        rows = strict_json(result.stdout)
    except ValueError:
        return None
    return rows if isinstance(rows, list) and all(isinstance(row, dict) for row in rows) else None


class ProbeFailed(Exception):
    """A git or gh read failed; the caller refuses with this reason (fail closed)."""


OID = re.compile(r"\A(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})\Z")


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


def gh_object(repo, *args):
    response = subprocess.run(["gh", *args], cwd=repo, timeout=GH_TIMEOUT_SECONDS,
                              capture_output=True, text=True, check=True)
    return strict_json(response.stdout)


def policy_reason(repo, path, binding=None, evidence=None):
    """Unbound legacy proposals can inspect a single matching PR. A bound
    removal must use its recorded number, never elect a historical PR."""
    evidence = {} if evidence is None else evidence
    branch_result = git(path, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = branch_result.stdout.strip()
    repository = pr = None
    if binding:
        if any(name in os.environ for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR",
                                               "GIT_INDEX_FILE", "GH_REPO")):
            return "git state unavailable"
        generation, context, abandoned = binding
        repository, pr = generation["repository"], context["pr"]
        if branch_result.returncode == 1:
            if context["purpose"] not in ("review", "temporary"):
                return "detached HEAD"
            branch = generation["branch"]
        if branch_result.returncode not in (0, 1) or branch != generation["branch"]:
            return "identity_changed"
    elif branch_result.returncode or not branch:
        return "detached HEAD"
    head_result = git(path, "rev-parse", "--verify", "HEAD")
    head = head_result.stdout.strip()
    if head_result.returncode or not OID.fullmatch(head):
        return "git state unavailable"
    try:
        if repository:
            actual = gh_object(repo, "repo", "view", "--json", "nameWithOwner")
            require(actual == {"nameWithOwner": repository})
        if pr:
            number = pr["number"]
            row = gh_object(repo, "pr", "view", str(number), "--repo", repository, "--json",
                            "number,state,isDraft,headRefName,headRefOid,url")
            shape(row, "number state isDraft headRefName headRefOid url")
            require(row["url"] == f"https://github.com/{repository}/pull/{number}"
                    and row["number"] == number and type(row["isDraft"]) is bool)
        else:
            opened = gh_rows(repo, branch, "open", "number", repository)
            require(opened is not None)
            if opened:
                number = opened[0].get("number")
                require(type(number) is int and number > 0)
                return f"open PR #{number}"
            rows = gh_rows(repo, branch, "all", "number,headRefOid,headRefName,state", repository)
            require(rows is not None and len(rows) <= 1 and not (binding and rows))
            row = rows[0] if rows else None
        if row is not None:
            final_head, state = row.get("headRefOid"), row.get("state")
            require(type(row.get("number")) is int and row["number"] > 0
                    and isinstance(final_head, str) and OID.fullmatch(final_head)
                    and state in ("OPEN", "CLOSED", "MERGED") and row.get("headRefName") == branch)
            if pr:
                evidence["pr"] = dict(pr, final_head=final_head)
            if state == "OPEN" or row.get("isDraft"):
                return f"open PR #{row['number']}"
            if state == "MERGED":
                ensure_commit(path, final_head, "merged PR head unavailable")
                head_is_covered = is_ancestor(path, head, final_head)
                return None if head_is_covered else "unpushed commits"
            if not pr:
                return "abandonment_missing"
        remote_preserved = remote_contains_head(path, head)
        evidence["remote"] = remote_preserved
        if pr and not (abandoned and remote_preserved):
            return "unpushed commits" if abandoned else "abandonment_missing"
        return None if remote_preserved else "unpushed commits"
    except ProbeFailed as exc:
        return str(exc)
    except (ValueError, OSError, subprocess.SubprocessError):
        return "gh unavailable"


def cleanup_guard():
    default = os.path.join("~", ".claude", "hooks", "destructive-command-guard.sh")
    return os.path.expanduser(os.environ.get("CLEANUP_GUARD", default))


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
        verdict = strict_json(result.stdout)
    except ValueError:
        return f"cleanup guard unavailable: {guard}"
    if verdict == {"decision": "allow", "reason": "accepted"}:
        return None
    if (
        isinstance(verdict, dict)
        and verdict.get("decision") in ("deny", "no_opinion")
        and isinstance(verdict.get("reason"), str)
    ):
        return f"cleanup guard {verdict['decision']}: {verdict['reason']}"
    return f"cleanup guard unavailable: {guard}"


def legacy_adoption_reason(repo: str, path: str, registry=None) -> str | None:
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

    binding = bound_policy(registry, repo, path) if registry else None
    reason = policy_reason(repo, path, binding)
    return "detached or missing branch" if reason == "detached HEAD" else reason


def adopt_legacy(args: argparse.Namespace) -> int:
    registry = registry_path(args.registry)
    reject_reservation(registry)
    if os.path.lexists(Path(registry).with_name(JOURNAL)):
        read_registry(registry)
    repo = absolute_real(args.repo, "repo")
    path = absolute_real(args.path, "path")
    seat = field(args.seat, "seat")
    row = field(args.row, "row")
    if args.kind != "worktree":
        raise Refused("kind must be worktree")

    reason = legacy_adoption_reason(repo, path, registry)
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
        reason = guard_reason(cleanup_guard(), candidate_registry, seat, repo, path, line)
        if reason is None:
            reason = legacy_adoption_reason(repo, path, registry)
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


def parse_lane_scratches(text: str) -> list[tuple[str, str]] | None:
    """The entries of a lane-scratch record, or ``None`` when malformed.

    ``lane-scratches.tsv`` sits beside a seat's registry
    (``<scratch>/watch-<label>/``); only ``record-lane-scratch`` writes it,
    under its own exclusive lock. Its grammar is exactly:

    - an empty file (created, never written): no entries; otherwise
    - the line ``path<TAB>created_at``, then one line per recorded lane
      scratch: ``<path>\t<created_at>``, where ``path`` is an absolute,
      normalised path (non-empty, no tab, CR or newline) and ``created_at``
      is a UTC ``YYYY-MM-DDTHH:MM:SSZ`` stamp;
    - every line, the last included, ends in a newline.

    Any other text (a torn last line, a wrong header, a line with another
    field count, a relative or unnormalised path, a bad stamp, a blank
    line) is malformed as a whole: ``None``.
    """
    if text == "":
        return []
    if not text.endswith("\n"):
        return None
    lines = text[:-1].split("\n")
    if lines[0] != LANE_SCRATCHES_HEADER:
        return None
    entries = []
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) != 2:
            return None
        path, created = parts
        try:
            field(path, "path")
        except Refused:
            return None
        if (
            not os.path.isabs(path)
            or os.path.normpath(path) != path
            or STAMP.fullmatch(created) is None
        ):
            return None
        entries.append((path, created))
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

    def sidecars(self, recovering=False, receipt=False):
        for key in (INHERITED_ROOTS_BASENAME, OUTCOMES, *((REMOVALS,) if receipt else ())):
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
            # v1 remains the exact phase-two grammar. Only a receipt
            # transaction (v2) includes a fourth, append-only image.
            receipt = isinstance(data, dict) and data.get("version") == 2
            if receipt:
                require(type(data["version"]) is int and exists(self.path.with_name(RESERVATION)))
            shape(dict(data, version=1) if receipt else data,
                  "version registry directory state transaction files checksum")
            require(data.pop("checksum") == digest(json.dumps(data)))
            require(data["registry"] == str(self.path) and valid_inode(data["directory"])
                    and data["directory"] == self.directory and data["state"] in ("prepared", "committed"))
            self.sidecars(recovering=True, receipt=receipt)
            images = data["files"]
            require(isinstance(images, dict) and images.keys() == self.files.keys())
            restore = []
            for key in images:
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
                elif key == REMOVALS:
                    require(receipt and new.startswith(old) and new.endswith("\n"))
                    entry = strict_json(new[len(old):])
                    check_record(entry, self.path)
                    pending = private_json(self.path.with_name(RESERVATION))
                    check_record(pending, self.path, pending=True)
                    require(entry["type"] == "outcome" and entry["data"]["state"] == "removed"
                            and entry["claim"] == pending["claim"] and entry["generation"] == pending["generation"]
                            and entry["data"]["attempt"] == pending["data"]["attempt"]
                            and pending["data"]["transaction"] == data["transaction"])
                else:
                    require(new.startswith(old) and new != old)
                    for _ in validate_outcomes(old):
                        pass
                    # Replay restores metadata images, not checkout state.
                    # Only a new transition needs fresh observations.
                    for item in validate_outcomes(new[len(old):]):
                        require(item["transaction"] == data["transaction"])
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
            if receipt:
                # The log returns to atomic publication outside the journal.
                self.files.pop(REMOVALS)
        except (OSError, ValueError, ProbeFailed) as exc:
            raise Refused(f"recovery_required: {exc}") from exc

    def finish(self):
        self.journal.unlink()
        sync_directory(self.path.parent)

    def commit(self, outcomes, successor, check, *, transaction=None, source=None, receipt=None):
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
        tx = transaction or uuid.uuid4().hex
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
        if receipt:
            check_record(receipt, self.path)
            self.sidecars(receipt=True)
            fd = self.files[REMOVALS]
            before = self.log.text
            require(read_descriptor(fd, REMOVALS) == before, "identity_changed")
            after = before + json.dumps(receipt) + "\n"
            images[REMOVALS] = dict(inode=inode(os.fstat(fd)), before=before, after=after,
                                    old_hash=digest(before), new_hash=digest(after))
            journal["version"] = 2
        if source:
            write_forward(source, self, carried, rows, tx)
        self.verify()
        if transaction is None:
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
        except (OSError, ValueError, ProbeFailed, subprocess.SubprocessError, ExpatError):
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
            reject_reservation(store.path)
        yield src, dst


def transition(src, dst, owned, volumes, successor=None, reclaim=False):
    if not owned:
        return []
    present = {row[1]: row for row in dst.rows} if dst else {}
    initial = {}
    source_log = Log(src.path)
    target_log = Log(dst.path) if dst else None
    outcomes = []
    for row in owned:
        target = present.get(row[1])
        state, reason = classify(row, target, successor, reclaim) if dst else ("retained", None)
        pending, evidence = observe(row, volumes, initial)
        if not reason and source_log.records(row, "context"):
            link = source_log.link(row, "source")
            generation = source_log.binding(row)[0]
            if dst and link and link["target_registry"] != str(dst.path):
                state, reason = "conflict", "owner_mismatch"
            elif target and (target_log.link(target, "source") or
                             target_log.records(target, "context") and
                             target_log.link(target, "target") != link):
                state, reason = "conflict", "owner_mismatch"
            elif target and target_log.records(target, "context") and not link:
                state, reason = "conflict", "identity_changed"
            elif pending == "verified_absent" and (
                    evidence["common"] != generation["common"] or
                    evidence["volume"] != [generation["volume"]["root"], generation["volume"]["id"]]
                    or exists(generation["admin"][0])):
                state, reason = "conflict" if dst else "retained", "identity_changed"
            elif dst and pending != "verified_absent" and (
                    evidence["tree"] != generation["checkout"][1:] or evidence["common"] != generation["common"]
                    or evidence["admin"] != [generation["admin"]]):
                state, reason = "conflict", "identity_changed"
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
    while not (dst or src).commit(outcomes, successor, check, source=src if dst else None):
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


def require_acceptance(scratch_root: str, predecessor: str, successor: str) -> None:
    """Refuse unless the lifecycle records the handoff to exactly ``successor``.

    ``<scratch_root>/seat-lifecycle.tsv`` (a regular file reached without a
    final symlink, UTF-8) must hold exactly one ``ack`` row for
    ``predecessor``, in the form the seat launcher writes it: 13
    tab-separated fields, a UTC stamp, ``ack``, the predecessor, seven ``-``
    fields, the successor, then two ``-`` fields. Any other ``ack`` row for
    the predecessor (another successor, another width, a field that is not
    ``-``) makes the acceptance ambiguous. Rows of other events and of
    other seats are not read.
    """
    lifecycle = os.path.join(scratch_root, LIFECYCLE_BASENAME)
    text = read_private_text(lifecycle)
    if text is None:
        raise Refused(f"acceptance not recorded: {lifecycle} unreadable")
    matches = 0
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 3 or parts[1] != "ack" or parts[2] != predecessor:
            continue
        if (
            len(parts) == LIFECYCLE_FIELDS
            and STAMP.fullmatch(parts[0]) is not None
            and all(value == "-" for value in parts[3:10])
            and parts[10] == successor
            and parts[11] == "-"
            and parts[12] == "-"
        ):
            matches += 1
            continue
        raise Refused(
            f"acceptance ambiguous: an ack row for {predecessor} in {lifecycle} "
            f"does not record the handoff to {successor}"
        )
    if matches == 0:
        raise Refused(
            f"acceptance not recorded: no ack row hands {predecessor} to {successor} in {lifecycle}"
        )
    if matches > 1:
        raise Refused(
            f"acceptance ambiguous: {matches} ack rows hand {predecessor} to {successor} in {lifecycle}"
        )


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
    if args.accepted:
        # No row moves before the handoff is recorded: checked before either
        # registry is opened, against the lifecycle the acceptance wrote.
        require_acceptance(os.path.realpath(args.scratch), predecessor, successor)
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


def record_lane_scratch(args: argparse.Namespace) -> int:
    """Record a lane scratch under the seat's own name, beside its registry.

    A dispatcher that creates a worktree for a seat under a lane scratch
    names that scratch here, so a consumer that derives a seat's roots from
    each recorded scratch's ``lane-roots.tsv`` can find it. ``transfer``
    here does not read the record: it carries every worktree row the
    predecessor holds, wherever the row's path lies. ``report`` counts the
    record as seat metadata, not an artifact.

    ``--registry`` must name the seat's own registry,
    ``<L>/watch-<seat>/cleanup-items.tsv`` (its directory resolved with
    realpath), and pass the guard's trust checks; ``--scratch`` must be an
    absolute path that is its own realpath and a directory. The record
    (``lane-scratches.tsv`` in the registry's directory, grammar in
    ``parse_lane_scratches``) is created 0600 when missing, held under an
    exclusive lock, and gains one line unless the scratch is already listed
    ("added" or "exists" on stdout). A malformed record is refused and
    nothing is written. The registry itself is never written.
    """
    seat = seat_label(args.seat, "seat")
    registry = registry_path(args.registry)
    if (
        os.path.basename(registry) != REGISTRY_BASENAME
        or os.path.basename(os.path.dirname(registry)) != f"watch-{seat}"
    ):
        raise Refused(
            f"registry {registry} is not the seat's own watch-{seat}/{REGISTRY_BASENAME}"
        )
    scratch = field(args.scratch, "lane scratch")
    if (
        not os.path.isabs(scratch)
        or os.path.realpath(scratch) != scratch
        or not os.path.isdir(scratch)
    ):
        raise Refused(f"lane scratch must be an absolute real directory: {scratch}")
    os.close(open_trusted_registry(registry, "seat", os.O_RDONLY))
    record = os.path.join(os.path.dirname(registry), LANE_SCRATCHES_BASENAME)
    name = f"lane-scratch record {record}"
    descriptor = open_metadata(record, name)
    try:
        lock_registry(descriptor, fcntl.LOCK_EX, name)
        text = read_descriptor(descriptor, name)
        entries = parse_lane_scratches(text)
        if entries is None:
            raise Refused(f"{name}: malformed record")
        if any(entry[0] == scratch for entry in entries):
            print("exists", flush=True)
            return 0
        created = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        header = LANE_SCRATCHES_HEADER + "\n" if text == "" else ""
        append_block(
            descriptor, (header + f"{scratch}\t{created}\n").encode("utf-8"), name
        )
    finally:
        os.close(descriptor)
    print("added", flush=True)
    return 0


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
    guard = cleanup_guard()
    log = Log(registry)
    for row in selected:
        repo, path, _, seat, _, _ = row
        if path_missing(path):
            # Already removed: report it, never as a kept tree. A path that
            # exists but is not a worktree still goes through the policy.
            print(f"gone {path}", flush=True)
            cleanup_log(log_path, f"plan gone {path}")
            continue
        if log.link(row, "source"):
            reason = "owner_mismatch"
        else:
            binding = log.binding(row) if log.records(row, "context") else None
            reason = policy_reason(repo, path, binding)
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
                LANE_ROOTS_BASENAME, LIFECYCLE_BASENAME, JOURNAL, OUTCOMES,
                REMOVALS, RESERVATION, LANE_SCRATCHES_BASENAME,
                ROW_ROOTS_BASENAME, ROW_ROOTS_LOCK_BASENAME}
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
        if file.name in (LIFECYCLE_BASENAME, JOURNAL, OUTCOMES, REMOVALS,
                         RESERVATION, LANE_SCRATCHES_BASENAME,
                         ROW_ROOTS_BASENAME, ROW_ROOTS_LOCK_BASENAME):
            continue
        before = len(errors)
        registry_rows = []
        with report_deadline(file, errors):
            if file.name in (REGISTRY_BASENAME, INHERITED_ROOTS_BASENAME):
                registry = file.with_name(REGISTRY_BASENAME)
                fd = os.open(registry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as stream:
                    lock_registry(stream.fileno(), fcntl.LOCK_SH, str(registry))
                    try:
                        check_reader(registry, stream.fileno())
                    except Refused as exc:
                        # The reservation is metadata this report owns.
                        # reject_pending raises it before the journal, so a
                        # swallowed reservation must not hide that check.
                        if str(exc) != "recovery_required: pending removal":
                            raise
                        reject_journal(registry)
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


def exists(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return False
    return True


def reject_reservation(registry):
    require(not exists(Path(registry).with_name(RESERVATION)), "recovery_required: pending removal")


def label(value):
    require(isinstance(value, str) and SEAT_LABEL.fullmatch(value), "invalid label")
    return value


def canonical(value):
    require(isinstance(value, str) and os.path.isabs(value) and os.path.normpath(value) == value
            and not value.startswith("//"))
    return field(value, "path")


def check_generation(g, claim):
    shape(g, "common admin checkout volume creation_id repository branch")
    for key in ("common", "admin", "checkout"):
        entry = g[key]
        require(isinstance(entry, list) and valid_inode(entry[1:]))
        canonical(entry[0])
    require(g["checkout"][0] == claim[1]
            and Path(g["admin"][0]).parent == Path(g["common"][0]) / "worktrees")
    v = g["volume"]
    shape(v, "root id")
    require(under(claim[1], canonical(v["root"])) and isinstance(v["id"], str) and v["id"].strip())
    require(g["creation_id"] is None or label(g["creation_id"]))
    require(isinstance(g["repository"], str)
            and re.fullmatch(r"[\w.-]+/[\w.-]+", g["repository"], re.ASCII))
    require(isinstance(g["branch"], str) and re.fullmatch(r"[\w./-]+", g["branch"])
            and not g["branch"].startswith(("-", "/")) and not g["branch"].endswith(("/", "."))
            and ".." not in g["branch"] and "//" not in g["branch"])


def check_pr(pr, g):
    if pr is not None:
        shape(pr, "repository number head_ref final_head")
        require(pr["repository"] == g["repository"] and pr["head_ref"] == g["branch"]
                and type(pr["number"]) is int and pr["number"] > 0
                and (pr["final_head"] is None or isinstance(pr["final_head"], str)
                     and OID.fullmatch(pr["final_head"])))


def check_context(data, g):
    shape(data, "purpose review_id pr coverage consumers")
    require(data["purpose"] in ("work", "temporary", "review")
            and data["coverage"] in ("complete", "unknown") and isinstance(data["consumers"], list))
    if data["purpose"] == "review" or data["review_id"] is not None:
        label(data["review_id"])
    check_pr(data["pr"], g)
    seen = set()
    for user in data["consumers"]:
        shape(user, "id state evidence")
        require(label(user["id"]) not in seen)
        seen.add(user["id"])
        require((user["state"] == "active" and user["evidence"] is None)
                or (user["state"] == "released" and isinstance(user["evidence"], str)
                    and user["evidence"].strip()))


def literal(claim):
    return ["git", "-C", claim[0], "worktree", "remove", claim[1]]


def check_execution(result, claim, attempt):
    shape(result, "version attempt argv cwd disposition exit_code diagnostic")
    require(result["attempt"] == attempt and result["argv"] == literal(claim)
            and result["cwd"] == claim[0] and isinstance(result["diagnostic"], str)
            and result["disposition"] in ("exited", "interrupted", "guard_denied", "sandbox_denied")
            and (type(result["exit_code"]) is int if result["disposition"] == "exited"
                 else result["exit_code"] is None), "execution_unrecorded")


def check_record(item, registry, pending=False):
    shape(item, "version type id at registry claim generation data")
    row, g, d = item["claim"], item["generation"], item["data"]
    validate_tuple(row)
    require(row[2] == "worktree" and label(row[3]) and item["registry"] == str(registry)
            and label(item["id"]) and isinstance(item["at"], str) and STAMP.fullmatch(item["at"]))
    check_generation(g, row)
    kind = item["type"]
    if pending:
        require(kind == "outcome")
    if kind == "context":
        check_context(d, g)
    elif kind == "forward":
        shape(d, "source target source_registry target_registry transaction")
        for side in ("source", "target"):
            validate_tuple(d[side])
            require(d[side][:3] == row[:3])
            canonical(d[side + "_registry"])
        require(label(d["transaction"]) and any(d[k] == row and d[k + "_registry"] == str(registry)
                                                for k in ("source", "target")))
    elif kind == "event":
        shape(d, "event event_id released abandonment")
        require(d["event"] in EVENTS and label(d["event_id"]) and isinstance(d["released"], list))
        require(len({label(x) for x in d["released"]}) == len(d["released"]))
        a = d["abandonment"]
        if a is not None:
            shape(a, "version generation evidence")
            require(d["event"] == "abandon" and a["generation"] == g
                    and isinstance(a["evidence"], str) and a["evidence"].strip())
    else:
        require(kind == "outcome")
        shape(d, "attempt event_id state reason evidence" +
              (" transaction registry_hash stream_hash head" if pending else ""))
        require(label(d["attempt"]) and label(d["event_id"]))
        if pending:
            require(d["state"] == "pending" and isinstance(d["transaction"], str)
                    and re.fullmatch("[0-9a-f]{32}", d["transaction"]))
            for key in ("head", "registry_hash", "stream_hash"):
                require(isinstance(d[key], str) and OID.fullmatch(d[key]))
        require((d["state"] in ("pending", "removed") and d["reason"] is None)
                or (d["state"] in ("kept", "failed") and isinstance(d["reason"], str)
                    and d["reason"] in REASONS))
        e = d["evidence"]
        shape(e, "pr remote guard execution verification")
        check_pr(e["pr"], g)
        require(e["remote"] is None or type(e["remote"]) is bool)
        require(e["guard"] is None or isinstance(e["guard"], str))
        if e["execution"] is not None:
            check_execution(e["execution"], row, d["attempt"])
        v = e["verification"]
        if v is not None:
            shape(v, "checkout_absent registration_absent volume common")
            require(type(v["checkout_absent"]) is bool and type(v["registration_absent"]) is bool
                    and v["volume"] == g["volume"] and v["common"] == g["common"])
        if d["state"] == "removed":
            require(v and v["checkout_absent"] and v["registration_absent"]
                    and e["execution"] and e["execution"]["exit_code"] == 0)


def record(registry, claim, generation, kind, data):
    return dict(version=1, registry=str(registry), claim=list(claim), generation=generation,
                id=uuid.uuid4().hex, type=kind, data=data,
                at=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))


def publish_private(path, payload):
    # Only replace sidecars, never the lock inode. A kill during a short
    # append cannot leave a torn tail that looks like a completed event.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        append_block(stream.fileno(), payload, str(path))
        os.fsync(stream.fileno())
    os.replace(stream.name, path)
    sync_directory(path.parent)


def stream_text(registry):
    path = Path(registry).with_name(REMOVALS)
    if not exists(path):
        return ""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600)
        return read_descriptor(fd, str(path))
    finally:
        os.close(fd)


class Log:
    def __init__(self, registry):
        self.registry = Path(registry)
        self.text = stream_text(registry)
        require(not self.text or self.text.endswith("\n"), "torn removal record")
        self.items = []
        seen = set()
        generations = {}
        for line in self.text.split("\n")[:-1]:
            item = strict_json(line)
            check_record(item, registry)
            require(item["id"] not in seen)
            seen.add(item["id"])
            require(generations.setdefault(tuple(item["claim"]), item["generation"]) == item["generation"],
                    "identity_changed")
            self.items.append(item)

    def append(self, items):
        if not items:
            return
        for item in items:
            check_record(item, self.registry)
        require(stream_text(self.registry) == self.text, "identity_changed")
        text = self.text + "".join(json.dumps(i) + "\n" for i in items)
        publish_private(self.registry.with_name(REMOVALS), text.encode())
        self.text = text
        self.items.extend(items)

    def records(self, row, kind=None):
        return [i for i in self.items if tuple(i["claim"]) == tuple(row)
                and (kind is None or i["type"] == kind)]

    def link(self, row, side):
        for i in reversed(self.records(row, "forward")):
            if i["data"][side + "_registry"] == str(self.registry):
                return i["data"]
        return None

    def binding(self, row):
        contexts = self.records(row, "context")
        require(contexts, "context_missing")
        info = contexts[-1]
        return (info["generation"], info["data"],
                bool(info["data"]["pr"]) and any(i["data"]["abandonment"] for i in self.records(row, "event")))


def bound_policy(registry, repo, path):
    log = Log(registry)
    for i in reversed(log.items):
        if i["claim"][:2] == [repo, path] and i["type"] == "context":
            require(not log.link(i["claim"], "source"), "owner_mismatch")
            return log.binding(i["claim"])
    return None


def committed(store, link):
    return any(i["transaction"] == link["transaction"] and i["state"] in CARRIED
               and i["source"] == link["source"] for i in validate_outcomes(store.history))


def write_forward(src, dst, carried, rows, tx):
    # Stage both edges before the phase-two commit. Neither side can use
    # an uncommitted edge; replaying transfer restages a rolled-back edge.
    if not carried:
        return
    old, new = Log(src.path), Log(dst.path)
    outgoing, incoming = [], []
    for path, item in carried.items():
        row, target = item["source"], rows[path]
        if not old.records(row, "context"):
            continue
        g, _, _ = old.binding(row)
        previous = old.link(row, "source")
        if previous:
            require(previous["target_registry"] == str(dst.path), "owner_mismatch")
            if committed(dst, previous):
                require(previous["target"] == list(target), "identity_changed")
                require(new.link(target, "target") == previous, "recovery_required")
                continue
        link = dict(source=list(row), target=list(target), source_registry=str(src.path),
                    target_registry=str(dst.path), transaction=tx)
        outgoing.append(record(src.path, row, g, "forward", link))
        incoming.append(record(dst.path, target, g, "forward", link))
        for entry in old.records(row):
            if entry["type"] != "forward":
                incoming.append(record(dst.path, target, g, entry["type"], entry["data"]))
    old.append(outgoing)
    new.append(incoming)


def owner_identity(registry, seat):
    return (os.environ.get("CLEANUP_SEAT") == seat
            and os.environ.get("CLEANUP_ITEMS_REGISTRY") == str(registry))


@contextmanager
def routed(registry, row, *, path=None):
    """Discover explicit links only. Recheck both ends under ordered locks."""
    paths = {str(registry)}
    while True:
        with ExitStack() as stack:
            stores = {}
            for name in sorted(paths):
                store = Registry(name, "owner", stack)
                lock_registry(store.files[REGISTRY_BASENAME], fcntl.LOCK_EX, name)
                store.load()
                store.log = Log(name)
                stores[name] = store
            start = stores[str(registry)]
            if path is not None:
                row = next((r for r in start.rows if r[1] == path), None)
            claim = tuple(row) if row else None
            if not claim:
                yield start, None
                return
            current = start
            visited = set()
            while current.path not in visited:
                visited.add(current.path)
                incoming = current.log.link(claim, "target")
                if not incoming:
                    # Direct requests have no predecessor descriptor. A carried
                    # row must not become a local original by losing its edge.
                    current.preflight()
                    require(not any(e[0] == claim[1] and e[2] == claim[4] for e in current.entries),
                            "recovery_required")
                if incoming:
                    name = incoming["source_registry"]
                    if name not in stores:
                        paths.add(name)
                        break
                    current.preflight()
                    predecessor = stores[name]
                    require(committed(current, incoming)
                            and predecessor.log.link(incoming["source"], "source") == incoming
                            and predecessor.log.binding(incoming["source"])[0] == current.log.binding(claim)[0],
                            "recovery_required")
                edge = current.log.link(claim, "source")
                if path is not None:
                    require(not edge, "owner_mismatch")
                if not edge:
                    yield current, claim
                    return
                name = edge["target_registry"]
                if name not in stores:
                    paths.add(name)
                    break
                target = stores[name]
                target.preflight()
                require(committed(target, edge)
                        and target.log.link(edge["target"], "target") == edge
                        and current.log.binding(claim)[0] == target.log.binding(edge["target"])[0],
                        "recovery_required")
                current, claim = target, tuple(edge["target"])
            else:
                raise Refused("owner_mismatch: forwarding cycle")


def current_claim(store, args):
    require(owner_identity(store.path, args.seat), "owner_mismatch")
    row = next((r for r in store.rows if r[1:4] == (args.path, "worktree", args.seat)), None)
    require(row and not store.log.link(row, "source"), "owner_mismatch")
    require(not any(i["data"]["state"] == "removed" for i in store.log.records(row, "outcome")),
            "identity_changed")
    return row


def volume_ok(path, volume, proof):
    root = volume["root"]
    return (max((r for r in proof if under(path, r)), key=len, default=None) == root
            and proof[root] == volume["id"] and mounted_id(root) == volume["id"]
            and os.path.realpath(root) == root)


def generation_of(row, volume, repository, branch):
    repo, path = row[:2]
    require(os.path.realpath(path) == path and os.path.realpath(repo) == repo
            and stat.S_ISREG(os.lstat(Path(path) / ".git").st_mode), "identity_changed")
    common, registrations = inventory(repo)
    admins = registrations.get(path)
    require(admins and len(admins) == 1 and path != repo and path in listed_worktrees(repo)
            and report_git(path, "rev-parse", "--show-toplevel") == path + "\n"
            and report_git(path, "rev-parse", "--absolute-git-dir") == admins[0][0] + "\n"
            and report_git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
            == common[0] + "\n"
            and directory_id(path)[0] == directory_id(volume["root"])[0], "identity_changed")
    return dict(common=common, admin=admins[0], checkout=[path, *directory_id(path)],
                volume=volume, creation_id=None, repository=repository, branch=branch)


def same_generation(row, g):
    observed = generation_of(row, g["volume"], g["repository"], g["branch"])
    return observed == g


def record_context(args):
    data = private_json(args.input)
    shape(data, "version volume repository branch purpose review_id pr coverage consumers")
    data.pop("version")
    volume = data.pop("volume")
    shape(volume, "root id")
    root = canonical(volume["root"])
    with routed(args.registry, None, path=args.path) as (store, _):
        reject_reservation(store.path)
        row = current_claim(store, args)
        require(volume_ok(row[1], volume, {root: volume["id"]}), "volume_unverified")
        g = generation_of(row, volume, data.pop("repository"), data.pop("branch"))
        check_generation(g, row)
        check_context(data, g)
        require(git(row[1], "check-ref-format", "refs/heads/" + g["branch"]).returncode == 0,
                "identity_changed")
        require(report_git(row[1], "symbolic-ref", "--quiet", "--short", "HEAD", allowed=(0, 1))
                in ("", g["branch"] + "\n"), "identity_changed")
        if store.log.records(row, "context"):
            old, previous, _ = store.log.binding(row)
            require(not any(i["data"]["abandonment"] for i in store.log.records(row, "event"))
                    or previous["pr"] == data["pr"], "identity_changed")
            require(old == g and (not previous["pr"] or previous["pr"] == data["pr"])
                    and previous["purpose"] == data["purpose"] and previous["review_id"] == data["review_id"]
                    and all(u in data["consumers"] for u in previous["consumers"]), "identity_changed")
        store.check_snapshot()
        store.log.append([record(store.path, row, g, "context", data)])
        if args.owner_file:
            descriptor = dict(version=1, registry=str(store.path), claim=list(row), generation=g)
            path = Path(canonical(args.owner_file))
            require(path.resolve() == path and not under(str(path), row[1]))
            if exists(path):
                require(private_json(path) == descriptor, "identity_changed")
            else:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    append_block(fd, json.dumps(descriptor).encode(), str(path))
                    os.fsync(fd)
                finally:
                    os.close(fd)
                sync_directory(path.parent)
    return 0


def status(state, rows, reason=None):
    print("cleanup_status:", state, json.dumps(dict(count=len(rows), remaining=rows, reason=reason)))


def remaining(store, event_id, seat):
    return [r for r in store.rows if r[3] == seat and not store.log.link(r, "source")
            and any(i["data"]["event_id"] == event_id for i in store.log.records(r, "event"))]


def lifecycle(args):
    descriptor = private_json(args.owner_file)
    shape(descriptor, "version registry claim generation")
    validate_tuple(descriptor["claim"])
    check_generation(descriptor["generation"], descriptor["claim"])
    with routed(canonical(descriptor["registry"]), descriptor["claim"]) as (store, row):
        log = store.log
        g, context, _ = log.binding(row)
        require(g == descriptor["generation"], "identity_changed")
        owner = owner_identity(store.path, row[3])
        require(owner or (args.event == "pr-merge" and not args.release and not args.abandonment
                          and os.environ.get("CLEANUP_SEAT") and os.environ.get("CLEANUP_ITEMS_REGISTRY")),
                "owner_mismatch")
        print("cleanup_owner:", row[3], store.path)
        if exists(store.path.with_name(RESERVATION)):
            require(owner and args.volume_proof, "recovery_required")
            recovered = recover_attempt(store, volume_manifest(args.volume_proof))
            if exists(store.path.with_name(RESERVATION)):
                return recovered
            store.load()
            store.log = log = Log(store.path)
        if row not in store.rows:
            require(any(i["data"]["state"] == "removed" for i in log.records(row, "outcome")),
                    "owner_mismatch")
            if not owner:
                status("removed", [])
                return 0
        require(set(args.release) <= {u["id"] for u in context["consumers"]}, "use_unknown")
        require((args.event == "abandon") == bool(args.abandonment), "abandonment_missing")
        require(not args.abandonment or context["pr"], "abandonment_missing")
        abandonment = private_json(args.abandonment) if args.abandonment else None
        affected = {row} if row in store.rows else set()
        retry_claims = {r for r in store.rows if owner and r[3] == row[3]
                        and log.records(r, "event") and not log.link(r, "source")}
        selected = affected | retry_claims
        if not selected:
            status("removed", [])
            return 0
        if any(i["data"]["event_id"] == args.event_id for i in log.records(row, "event")):
            selected = set(remaining(store, args.event_id, row[3]))
        candidates = sorted(selected, key=lambda r: (-r[1].count("/"), r[1]))
        batch = []
        for r in candidates:
            generation, _, _ = log.binding(r)
            data = dict(event=args.event, event_id=args.event_id, released=args.release if r == row else [],
                        abandonment=abandonment if r == row else None)
            prior = [i for i in log.records(r, "event") if i["data"]["event_id"] == args.event_id]
            if prior:
                if r == row:
                    require(prior[-1]["data"] == data, "event identity_changed")
            else:
                batch.append(record(store.path, r, generation, "event", data))
        store.check_snapshot()
        log.append(batch)
        print("owner_action_required")
        status("pending", candidates)
        return 1


def has_protected_child(path):
    def fail(error):
        raise error
    device = directory_id(path)[0]
    for root, dirs, files in os.walk(path, onerror=fail):
        if (".git" in dirs or root != path and ".git" in files
                or {"refs", "objects"} <= set(dirs) and "HEAD" in files
                or any(os.lstat(os.path.join(root, d)).st_dev != device for d in dirs)):
            return True
    return False


def local_safety_reason(store, row, g, context, proof):
    repo, path = row[:2]
    if not volume_ok(path, g["volume"], proof):
        return "volume_unverified"
    if (under(os.getcwd(), path) or under(repo, path) or under(str(store.path), path)
            or not same_generation(row, g)):
        return "identity_changed"
    admin = Path(g["admin"][0])
    if exists(admin / "locked"):
        return "locked"
    if any(exists(admin / name) for name in ("rebase-apply", "rebase-merge", "MERGE_HEAD",
            "sequencer", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "index.lock")):
        return "in_progress"
    protected_child = has_protected_child(path)
    if protected_child or any(under(r[1], path) and r != row for r in store.rows):
        return "nested_protected"
    changes = report_git(path, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                         "--ignored", "--ignore-submodules=none")
    if changes:
        return "ignored_unknown" if changes.startswith("!!") else "dirty"
    if any(x.startswith("S ") or x[:1].islower()
           for x in report_git(path, "ls-files", "-v", "-z").split("\0")):
        return "unknown_data"
    releases = {name for i in store.log.records(row, "event") for name in i["data"]["released"]}
    released = [u["state"] == "released" or u["id"] in releases for u in context["consumers"]]
    coverage_complete = context["coverage"] == "complete" and bool(released)
    all_released = coverage_complete and all(released)
    if not all_released:
        return "use_active" if coverage_complete else "use_unknown"
    return None


def save_pending(store, pending):
    check_record(pending, store.path, pending=True)
    publish_private(store.path.with_name(RESERVATION), json.dumps(pending).encode())


def prepare_remove(args):
    proof = volume_manifest(args.volume_proof)
    with routed(args.registry, None, path=args.path) as (store, _):
        reject_reservation(store.path)
        row = current_claim(store, args)
        store.preflight()
        log = store.log
        binding = log.binding(row)
        g, context, _ = binding
        events = log.records(row, "event")
        require(events and events[-1]["data"]["event_id"] == args.event_id, "recovery_required")
        for prior in reversed(log.records(row)):
            if prior["type"] == "context":
                break
            if prior["type"] == "outcome" and prior["data"]["reason"] == "guard_denied":
                status("kept", remaining(store, args.event_id, row[3]), "guard_denied")
                return 2 if prior["data"]["event_id"] == args.event_id else 1
        for item in log.items:
            d = item["data"]
            if item["type"] == "outcome" and d["event_id"] == args.event_id:
                require(d["reason"] != "guard_denied" and item["claim"] != list(row),
                        d["reason"] or "recovery_required")
        repo, path = row[:2]
        line = shlex.join(literal(row))
        evidence = dict(pr=None, remote=None, guard=None, execution=None, verification=None)
        try:
            reason = local_safety_reason(store, row, g, context, proof)
            head = report_git(path, "rev-parse", "--verify", "HEAD").strip() if not reason else None
            branch = report_git(path, "symbolic-ref", "-q", "HEAD", allowed=(0, 1)) if not reason else None
            if not reason:
                policy = policy_reason(repo, path, binding, evidence)
                if policy:
                    reason = ("open_pr" if policy.startswith("open PR") else {
                        "unpushed commits": "unpushed", "no remote": "unpushed",
                        "detached HEAD": "context_missing", "identity_changed": "identity_changed",
                        "abandonment_missing": "abandonment_missing", "gh unavailable": "pr_unknown",
                    }.get(policy, "git_unknown"))
            if not reason:
                denial = guard_reason(cleanup_guard(), str(store.path), args.seat, repo, path, line)
                evidence["guard"] = denial or "accepted"
                if denial:
                    reason = "guard_denied" if denial.startswith("cleanup guard deny:") else "guard_unavailable"
                else:
                    reason = local_safety_reason(store, row, g, context, proof)
                    if (report_git(path, "rev-parse", "--verify", "HEAD").strip() != head
                            or report_git(path, "symbolic-ref", "-q", "HEAD", allowed=(0, 1)) != branch):
                        reason = "identity_changed"
        except (OSError, ProbeFailed, Refused):
            reason = "identity_changed"
        except (subprocess.TimeoutExpired, plistlib.InvalidFileException, ExpatError):
            reason = "volume_unverified"
        store.check_snapshot()
        require(owner_identity(store.path, args.seat) and stream_text(store.path) == log.text,
                "identity_changed")
        attempt = uuid.uuid4().hex
        data = dict(attempt=attempt, event_id=args.event_id, state="kept" if reason else "pending",
                    reason=reason, evidence=evidence)
        item = record(store.path, row, g, "outcome", data)
        if reason:
            log.append([item])
            status("kept", remaining(store, args.event_id, row[3]), reason)
            return 2 if reason in ("guard_unavailable", "git_unknown", "pr_unknown") else 1
        pending = dict(item, data=dict(data, transaction=uuid.uuid4().hex, registry_hash=digest(store.text),
                                       stream_hash=digest(log.text), head=head))
        save_pending(store, pending)
        log.append([item])
        print("cleanup_attempt:", attempt)
        status("pending", remaining(store, args.event_id, row[3]))
        print(line)
        return 0


def verify_removed(row, g, proof):
    repo, path = row[:2]
    if not volume_ok(path, g["volume"], proof):
        return None, "volume_unverified"
    if os.path.realpath(path) != path or os.path.realpath(repo) != repo:
        return None, "identity_changed"
    common, registered = inventory(repo)
    admin = g["admin"][0]
    if common != g["common"] or os.path.realpath(admin) != admin:
        return None, "identity_changed"
    checkout_absent = absent_parent(path, g["volume"]["root"]) is not None
    registration_absent = path not in registered and not exists(admin)
    verification = dict(checkout_absent=checkout_absent, registration_absent=registration_absent,
                        volume=g["volume"], common=common)
    if checkout_absent and registration_absent:
        return verification, None
    if not checkout_absent and registration_absent:
        return verification, "unknown_data"
    if (exists(path) and directory_id(path) != g["checkout"][1:]
            or exists(admin) and directory_id(admin) != g["admin"][1:]):
        return verification, "identity_changed"
    return verification, "git_metadata_remaining" if checkout_absent else "postverify_failed"


def finish_remove(args):
    result = private_json(args.result)
    shape(result, "version attempt argv cwd disposition exit_code diagnostic")
    with routed(args.registry, None) as (store, _):
        require(owner_identity(store.path, args.seat), "owner_mismatch")
        return recover_attempt(store, volume_manifest(args.volume_proof), args.attempt, result)


def recover_attempt(store, proof, attempt=None, result=None):
    path = store.path.with_name(RESERVATION)
    pending = private_json(path) if exists(path) else None
    if pending:
        check_record(pending, store.path, pending=True)
        data = pending["data"]
        require(attempt is None or data["attempt"] == attempt, "recovery_required")
        attempt = data["attempt"]
        if result is not None:
            check_execution(result, pending["claim"], attempt)
    log = store.log
    for item in reversed(log.items):
        d = item["data"]
        if item["type"] == "outcome" and d["attempt"] == attempt and d["state"] != "pending":
            if result is not None:
                check_execution(result, item["claim"], attempt)
            require(owner_identity(store.path, item["claim"][3])
                    and (result is None or result == d["evidence"]["execution"]), "owner_mismatch")
            if pending:
                path.unlink()
                sync_directory(path.parent)
            rows = remaining(store, d["event_id"], item["claim"][3])
            status(d["state"], rows, d["reason"])
            return int(bool(rows) or d["state"] != "removed")
    require(pending, "recovery_required")
    row, g = tuple(pending["claim"]), pending["generation"]
    require(owner_identity(store.path, row[3]) and log.binding(row)[0] == g
            and not log.link(row, "source"), "owner_mismatch")
    # A stop before publishing the pending line cannot have exposed a
    # command. Only cancellation can complete that prefix.
    if digest(log.text) == data["stream_hash"]:
        require(result is None or result["disposition"] == "interrupted", "recovery_required")
    else:
        prefix = log.text.rstrip("\n").rpartition("\n")[0] + "\n"
        require(log.items and digest(prefix) == data["stream_hash"]
                and log.items[-1]["id"] == pending["id"] and log.items[-1]["claim"] == list(row)
                and log.items[-1]["data"]["attempt"] == attempt
                and log.items[-1]["data"]["state"] == "pending", "identity_changed")
    store.preflight()
    require(row in store.rows and digest(store.text) == data["registry_hash"], "identity_changed")
    evidence = data["evidence"]
    execution = evidence["execution"]
    if result is not None:
        require(not execution or result == execution, "execution_unrecorded")
        if not execution:
            evidence["execution"] = execution = result
            save_pending(store, pending)
    if not execution and (not volume_ok(row[1], g["volume"], proof)
                          or absent_parent(row[1], g["volume"]["root"]) is None):
        status("pending", [row], "recovery_required")
        return 1
    state, reason = "failed", None
    if not execution or execution["disposition"] == "interrupted":
        reason = "execution_unrecorded"
    elif execution["disposition"] != "exited":
        reason = "guard_denied"
    elif execution["exit_code"] != 0:
        reason = "git_refused"
    else:
        verification, reason = verify_removed(row, g, proof)
        evidence["verification"] = verification
        if reason in ("unknown_data", "identity_changed"):
            state = "kept"
        if not reason:
            checkout_absent = verification["checkout_absent"]
            registration_absent = verification["registration_absent"]
            if checkout_absent and registration_absent:
                observed, facts = observe(row, proof, {})
                require(observed == "verified_absent" and facts["common"] == g["common"], "postverify_failed")
                gone = dict(source=row, target=None, state="gone", reason=observed, evidence=facts)
                state = "removed"
            else:
                reason = "postverify_failed"
    terminal = dict(event_id=data["event_id"], attempt=attempt, state=state, reason=reason, evidence=evidence)
    outcome = record(store.path, row, g, "outcome", terminal)
    if state == "removed":
        def check(_):
            store.check_snapshot()
            require(verify_removed(row, g, proof) == (verification, None), "postverify_failed")
            return True
        store.commit([gone], None, check, transaction=data["transaction"], receipt=outcome)
        store.rows.remove(row)
    else:
        log.append([outcome])
    path.unlink()
    sync_directory(path.parent)
    rows = remaining(store, data["event_id"], row[3])
    status(state, rows, reason)
    return int(bool(rows) or state != "removed")


# --- record-root, close and reconcile ---------------------------------------
#
# The one place this module removes a tree. Ownership rests on the creation
# record, the path shape, the identity stamp and the closed row. The guard
# reads a registry row this code wrote, so its acceptance is a check of the
# command, the binding and the tree's contents, never a proof of ownership.

ROW_ROOTS_BASENAME = "row-roots.tsv"
ROW_ROOTS_LOCK_BASENAME = "row-roots.lock"
ROW_ROOTS_HEADER = "row\tpath\trepo\tbranch\tino\tnonce\tcreated_at"
ROOT_NONCE_BASENAME = "harness-root-nonce"
LAUNCHES_BASENAME = "lane-launches.tsv"
CLOSE_SEAT = "harness-close"
RAILS_PLUGIN = "rails@harness-core"
GUARD_ACCEPTED = '{"decision":"no_opinion","reason":"accepted"}'
ROW_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,79}\Z")
ROOT_INO = re.compile(r"\A[1-9][0-9]*\Z")
ROOT_NONCE = re.compile(r"\A[0-9a-f]{32}\Z")
CLOSE_BUDGET_SECONDS = 60
LSOF_SECONDS = 5.0
PS_SECONDS = 5.0
LEDGER_READ_SECONDS = 10.0
# The variables the guard refuses, the two that rewrite ancestry, and gh's own.
SELECTING_ENVIRONMENT = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
    "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM",
    "GIT_GRAFT_FILE", "GIT_SHALLOW_FILE", "GH_REPO",
)
LEDGER_LIB = os.path.join(
    os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "skills", "_lib"
)
# The ledger's own query verb, with its writable open replaced by the ledger's
# read-only one, so this read can neither create nor migrate a database.
LEDGER_READ = """\
import sys
sys.path.insert(0, sys.argv.pop(1))
from ledger import cli
from ledger.store import open_ledger_readonly
from ledger.verbs import query
query.open_db = lambda ctx, *, write: open_ledger_readonly(ctx.db)
raise SystemExit(cli.main(sys.argv[1:]))
"""

RowRoot = namedtuple("RowRoot", ROW_ROOTS_HEADER.split("\t"))


def without_git_environment():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def close_git(path, *args):
    env = without_git_environment()
    env.update(LC_ALL="C", GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.run(["git", "-C", path, *args], env=env, capture_output=True, text=True,
                          errors="surrogateescape", check=False, timeout=GIT_REMOTE_TIMEOUT_SECONDS)


def close_read(path, *args):
    result = close_git(path, *args)
    if result.returncode != 0:
        raise ProbeFailed("git state unavailable")
    return result.stdout.removesuffix("\n")


def git_folder(path, which):
    return os.path.realpath(close_read(path, "rev-parse", "--path-format=absolute", which))


def checked_out_branch(path):
    """The branch checked out at ``path``, or ``None`` when HEAD is detached."""
    result = close_git(path, "symbolic-ref", "--quiet", "HEAD")
    if result.returncode == 1:
        return None
    ref = result.stdout.removesuffix("\n")
    if result.returncode != 0 or not ref.startswith("refs/heads/"):
        raise ProbeFailed("git state unavailable")
    return ref.removeprefix("refs/heads/")


def harness_temp_roots():
    roots = {"/tmp", "/private/tmp", "/var/folders", "/private/var/folders"}
    if os.environ.get("TMPDIR"):
        roots.add(os.path.realpath(os.environ["TMPDIR"]))
    return roots


def harness_root(value):
    """The declared root as an absolute path, or a refusal of the whole run."""
    root = os.path.abspath(field(value, "scratch"))
    reason = None
    if root.startswith("//") or os.path.realpath(root) != root or not os.path.isdir(root):
        reason = "not a real directory, or reached through a symlink"
    elif under(os.path.realpath(os.path.expanduser("~")), root):
        reason = "at or above the home folder"
    elif any(under(root, temp) for temp in harness_temp_roots()):
        reason = "at or under a temp root"
    else:
        found = close_git(root, "rev-parse", "--git-dir")
        if found.returncode == 0 or "not a git repository" not in found.stderr:
            reason = "inside a git repository, or git could not say"
    if reason:
        raise Refused(f"worktree_sweep_root_invalid: {root}: {reason}")
    return root


def trusted_text(path):
    """The text of this user's private 0600 regular file; anything else refuses."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(descriptor)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                and stat.S_IMODE(info.st_mode) == 0o600, f"{path}: not a private regular file")
        return read_descriptor(descriptor, str(path))
    finally:
        os.close(descriptor)


def parse_row_roots(text):
    """The creation record, or a refusal of the whole file.

    The header, then one line per tree: ``row``, ``path``, ``repo`` (the
    primary clone), ``branch``, ``ino`` (decimal), ``nonce`` (32 lowercase hex)
    and ``created_at`` (UTC ``YYYY-MM-DDTHH:MM:SSZ``), all non-empty and
    separated by single tabs. Every line ends in a newline and no path appears
    twice. A path of another shape is well formed here; ``close`` keeps it.
    """
    lines = text.split("\n")
    if lines[0] != ROW_ROOTS_HEADER or lines[-1] != "":
        raise Refused("row_roots_malformed: header or last line")
    items, seen = [], set()
    for number, line in enumerate(lines[1:-1], start=2):
        parts = line.split("\t")
        if len(parts) != len(RowRoot._fields) or not all(parts) or "\r" in line or "\0" in line:
            raise Refused(f"row_roots_malformed: line {number}: fields")
        item = RowRoot(*parts)
        if (not ROW_ID.fullmatch(item.row) or not os.path.isabs(item.path)
                or not os.path.isabs(item.repo) or not ROOT_INO.fullmatch(item.ino)
                or not ROOT_NONCE.fullmatch(item.nonce) or not STAMP.fullmatch(item.created_at)):
            raise Refused(f"row_roots_malformed: line {number}: value")
        if item.path in seen:
            raise Refused(f"row_roots_malformed: line {number}: duplicate path")
        seen.add(item.path)
        items.append(item)
    return items


@contextmanager
def row_roots_locked(scratch, operation):
    """Hold the sidecar lock. The record is replaced by rename, so a lock on
    the record itself would not stop a writer waiting on the old file."""
    lock = os.path.join(scratch, ROW_ROOTS_LOCK_BASENAME)
    name = f"row-roots lock {lock}"
    descriptor = open_metadata(lock, name)
    try:
        lock_registry(descriptor, operation, name)
        yield os.path.join(scratch, ROW_ROOTS_BASENAME)
    finally:
        os.close(descriptor)


def load_row_roots(scratch):
    # The record is never removed, so its absence means nothing was recorded.
    if path_missing(os.path.join(scratch, ROW_ROOTS_BASENAME)):
        return []
    with row_roots_locked(scratch, fcntl.LOCK_SH) as record_path:
        return parse_row_roots(trusted_text(record_path))


def identity_changed(item):
    """True unless the tree is the one recorded.

    The nonce lives in the tree's admin folder, which git deletes with the
    tree, so a tree added again at the same path never matches. Neither value
    depends on how the volume is mounted.
    """
    try:
        nonce = os.path.join(git_folder(item.path, "--git-dir"), ROOT_NONCE_BASENAME)
        return (str(os.lstat(item.path).st_ino) != item.ino
                or trusted_text(nonce) != item.nonce + "\n")
    except (OSError, ValueError, ProbeFailed, subprocess.SubprocessError):
        return True


def record_root(args):
    """Record one tree its dispatcher just created. The record removes nothing."""
    scratch = harness_root(args.scratch)
    if any(name in os.environ for name in SELECTING_ENVIRONMENT):
        raise Refused("repository-selecting environment")
    row = args.row
    if not ROW_ID.fullmatch(row):
        raise Refused("row id is malformed")
    repo = absolute_real(args.repo, "repo")
    path = absolute_real(args.path, "path")
    if not is_linked_worktree(repo, path):
        raise Refused("worktree path is not a linked worktree of repo")
    common = git_folder(path, "--git-common-dir")
    if os.path.basename(common) != ".git":
        raise Refused(f"row_root_repo_unsupported: {common} is not a primary clone's .git")
    branch = checked_out_branch(path)
    if branch is None:
        raise Refused("worktree HEAD is detached")
    with row_roots_locked(scratch, fcntl.LOCK_EX) as record_path:
        items = [] if path_missing(record_path) else parse_row_roots(trusted_text(record_path))
        prior = next((item for item in items if item.path == path), None)
        if prior and not identity_changed(prior):
            if prior.row != row:
                raise Refused(f"row_root_other_row: {path} is recorded for {prior.row}")
            print("exists", flush=True)
            return 0
        item = RowRoot(row, path, os.path.dirname(common), branch, str(os.lstat(path).st_ino),
                       os.urandom(16).hex(),
                       dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        # Nonce first: a stop between the two writes leaves a tree no record
        # row matches, which is kept, and a rerun records it afresh.
        publish_private(Path(git_folder(path, "--git-dir")) / ROOT_NONCE_BASENAME,
                        (item.nonce + "\n").encode())
        text = "".join("\t".join(line) + "\n" for line in
                       [ROW_ROOTS_HEADER.split("\t"), *(i for i in items if i.path != path), item])
        parse_row_roots(text)
        publish_private(Path(record_path), text.encode())
    print("replaced" if prior else "recorded", flush=True)
    return 0


def repository_reason(item):
    if (not is_linked_worktree(item.repo, item.path)
            or os.path.realpath(os.path.join(item.repo, ".git"))
            != git_folder(item.path, "--git-common-dir")):
        return "not a linked worktree of the recorded repository"
    branch = checked_out_branch(item.path)
    if branch is None:
        return "detached HEAD"
    return None if branch == item.branch else "branch changed"


def launch_reason(scratch, row):
    """Keep the tree while any launch of ``row`` has no done file.

    ``lane-launches.tsv`` holds ``token``, ``id``, ``kind``, ``round`` and
    ``model`` per line, tab separated. A line of another form keeps the tree.
    """
    path = os.path.join(scratch, LAUNCHES_BASENAME)
    if path_missing(path):
        return None
    text = read_private_text(path)
    if text is None or (text and not text.endswith("\n")):
        return "launch record unreadable"
    for line in text.split("\n")[:-1]:
        parts = line.split("\t")
        if len(parts) != 5 or not ROW_KIND.fullmatch(parts[2]) or not ROW_ID.fullmatch(parts[3]):
            return "launch record malformed"
        if parts[1] != row:
            continue
        done = f"{row}-{parts[2]}-r{parts[3]}.done"
        if not any(regular_file(os.path.join(folder, done))
                   for folder in (os.path.join(scratch, row), scratch)):
            return f"live lane: {parts[2]} r{parts[3]}"
    return None


def regular_file(path):
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def required_processes():
    """The processes a complete listing must hold: this one and its ancestors.

    A restricted session is shown only part of the process table, and lsof
    still succeeds. An ancestor of another user is skipped, since lsof need not
    show it, and the walk goes on above it. Raises when the chain is not whole.
    """
    listing = subprocess.run([shutil.which("ps") or "ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "uid="],
                             capture_output=True, text=True, check=True, timeout=PS_SECONDS)
    parents = {}
    for line in listing.stdout.splitlines():
        pid, parent, owner = map(int, line.split())
        parents[pid] = parent, owner
    pid = os.getpid()
    required = {pid}
    while pid:
        # Taken out as it is read, so a chain that loops is not whole either.
        parent, owner = parents.pop(pid)
        if owner == os.geteuid():
            required.add(pid)
        pid = parent
    return required


def process_reason(path):
    """Keep the tree unless lsof lists working folders and none is in it.

    The listing must hold every process ``required_processes`` names.
    """
    unknown = "working folders unreadable"
    lsof = shutil.which("lsof")
    # lsof escapes other characters, so such a path could not be matched.
    if lsof is None or not path.isascii() or not path.isprintable():
        return unknown
    try:
        required = required_processes()
        result = subprocess.run([lsof, "-a", "-d", "cwd", "-Fn"], capture_output=True, text=True,
                                errors="replace", check=False, timeout=LSOF_SECONDS)
        names, listed, pid = [], set(), None
        for line in result.stdout.splitlines():
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n"):
                names.append(line[1:])
                listed.add(pid)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return unknown
    # lsof's stderr is no fault: an unreachable mount makes it warn on every run.
    if result.returncode != 0 or not required <= listed:
        return unknown
    # A name may carry a trailing note after a space.
    if any(name == path or name.startswith((path + "/", path + " ")) for name in names):
        return "a process is working in the tree"
    return None


def ledger_reason(row):
    """Keep the tree unless the row's ledger item reads exactly ``closed``."""
    database = os.environ.get("LEDGER_DB")
    if not database:
        return "ledger unreadable"
    for name in (f"rm-{row}", row):
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-c", LEDGER_READ, LEDGER_LIB, "--json",
                 f"--db={database}", "query", f"--item={name}"],
                capture_output=True, text=True, check=False, timeout=LEDGER_READ_SECONDS)
            reply = strict_json(result.stdout)
            if result.returncode == 1 and reply["ok"] is False and reply["error"]["code"] == "empty":
                continue
            (item,) = reply["data"]["items"]
            require(result.returncode == 0 and reply["ok"] is True and item["item_id"] == name
                    and isinstance(item["status"], str))
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            return "ledger unreadable"
        return None if item["status"] == "closed" else "row open"
    return "ledger unknown"


def merged_reason(item):
    """Keep the tree unless its one pull request is merged and holds HEAD.

    ``policy_reason`` also passes a branch with no pull request whose HEAD a
    remote holds; it sets ``remote`` in the evidence only on that path, and
    pushed work alone does not close a row.
    """
    evidence = {}
    reason = policy_reason(item.repo, item.path, None, evidence)
    return "no merged pull request" if reason is None and "remote" in evidence else reason


def rails_guard():
    """The installed rails plugin's guard, or ``None`` when it is not certain.

    There is no fallback, and no environment variable names another guard.
    """
    plugins = os.path.join(os.path.expanduser("~"), ".claude", "plugins")
    try:
        record = strict_json(read_private_text(os.path.join(plugins, "installed_plugins.json")) or "")
        (entry,) = record["plugins"][RAILS_PLUGIN]
        guard = os.path.join(entry["installPath"], "hooks", "destructive-command-guard.sh")
    except (ValueError, TypeError, KeyError):
        return None
    return guard if os.path.isabs(guard) and regular_file(guard) else None


def close_guard_reason(scratch, item):
    """Ask the guard about the exact command, through a private one-row registry.

    A registry folder left by a hard stop grants nothing: no process holds its
    path in its environment.
    """
    guard = rails_guard()
    if guard is None:
        return "cleanup guard absent: the rails plugin's guard is not resolvable"
    unavailable = "cleanup guard unavailable"
    command = shlex.join(("git", "-C", item.repo, "worktree", "remove", item.path))
    row = (item.repo, item.path, "worktree", CLOSE_SEAT, item.row, item.created_at)
    folder = tempfile.mkdtemp(prefix=".harness-close-", dir=scratch)
    registry = os.path.join(folder, REGISTRY_BASENAME)
    try:
        descriptor = os.open(registry, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            append_block(descriptor, (HEADER + "\n" + "\t".join(row) + "\n").encode(), registry)
        finally:
            os.close(descriptor)
        env = without_git_environment()
        env.pop("LANE_ROOTS_REGISTRY", None)
        env.update(CLEANUP_ITEMS_REGISTRY=registry, CLEANUP_SEAT=CLOSE_SEAT)
        # As the plugin starts it: the installed file is not executable.
        result = subprocess.run(
            ["/usr/bin/env", "-u", "BASH_ENV", "-u", "ENV", "/bin/bash", "--noprofile", "--norc",
             "-p", guard, "--policy"],
            input=json.dumps({"cwd": scratch, "command": command}), env=env, cwd=scratch,
            capture_output=True, text=True, check=False, timeout=GUARD_TIMEOUT_SECONDS)
        if result.returncode != 0:
            return unavailable
        # The guard notes every denial on stderr; beside an accept it is a fault.
        if result.stdout.removesuffix("\n") == GUARD_ACCEPTED:
            return unavailable if result.stderr else None
        verdict = strict_json(result.stdout)
        return f"cleanup guard {verdict['decision']}: {verdict['reason']}"
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return unavailable
    finally:
        for discard, target in ((os.unlink, registry), (os.rmdir, folder)):
            try:
                discard(target)
            except OSError:
                pass


def other_files(path):
    """Every untracked and ignored file, or ``None`` when git could not list all."""
    result = close_git(path, "-c", "core.fsmonitor=false", "ls-files", "--others", "-z")
    # Git exits 0 past a folder it cannot open, and says so on stderr only.
    return None if result.returncode != 0 or result.stderr else result.stdout


def keep_reason(scratch, item):
    """The first reason to keep the tree, or ``None`` when every check passed."""
    if any(name in os.environ for name in SELECTING_ENVIRONMENT):
        return "repository-selecting environment"
    if any(under(item.path, temp) for temp in harness_temp_roots()):
        return "temp root"
    if identity_changed(item):
        return "identity changed"
    reason = repository_reason(item)
    if reason:
        return reason
    head = close_read(item.path, "rev-parse", "--verify", "HEAD")
    reason = (launch_reason(scratch, item.row) or process_reason(item.path)
              or ledger_reason(item.row) or merged_reason(item))
    if reason:
        return reason
    files_changed = "untracked or ignored files changed, or could not be listed"
    files = other_files(item.path)
    if files is None:
        return files_changed
    # The verdict is about the tree as it stood, so what can change is read again.
    reason = (close_guard_reason(scratch, item) or launch_reason(scratch, item.row)
              or ledger_reason(item.row) or process_reason(item.path))
    if reason:
        return reason
    if (identity_changed(item) or checked_out_branch(item.path) != item.branch
            or close_read(item.path, "rev-parse", "--verify", "HEAD") != head):
        return "identity changed"
    # Last, because git's removal deletes ignored files without a word.
    return None if other_files(item.path) == files else files_changed


def remove_tree(scratch, item):
    """Git's own non-force removal, run once, then checked. The branch stays.

    It has no time limit: stopping git part way would leave half a tree.
    """
    result = subprocess.run(
        ["git", "-C", item.repo, "worktree", "remove", item.path], cwd=scratch,
        env=without_git_environment(), capture_output=True, text=True, errors="replace", check=False)
    if result.returncode != 0:
        said = result.stderr.strip().splitlines()
        return f"git refused: {said[0] if said else f'exit {result.returncode}'}"
    try:
        unlisted = item.path not in listed_worktrees(item.repo)
    except (OSError, ValueError, ProbeFailed):
        unlisted = False
    return None if unlisted and path_missing(item.path) else "removal unverified"


def close_item(scratch, item, dry_run):
    """Judge one recorded tree, remove it if every check passes, return its line."""
    if path_missing(item.path):
        return f"gone {item.path}"
    shapes = (os.path.join(scratch, item.row, "worktree"), os.path.join(scratch, item.row))
    if item.path not in shapes or os.path.realpath(item.path) != item.path:
        return f"kept {item.path}: shape"
    try:
        reason = keep_reason(scratch, item)
    except (OSError, ValueError, ProbeFailed, subprocess.SubprocessError):
        reason = "a check could not be completed"
    if reason is None:
        if dry_run:
            return f"would remove {item.path}"
        reason = remove_tree(scratch, item)
    return f"kept {item.path}: {reason}" if reason else f"removed {item.path}"


@contextmanager
def no_replace_objects():
    """Stop a replace ref from faking ancestry in every git this run starts."""
    name = "GIT_NO_REPLACE_OBJECTS"
    before = os.environ.get(name)
    os.environ[name] = "1"
    try:
        yield
    finally:
        if before is None:
            del os.environ[name]
        else:
            os.environ[name] = before


def close_rows(args):
    """``close`` judges one row's recorded trees, ``reconcile`` every row's."""
    scratch = harness_root(args.scratch)
    items = load_row_roots(scratch)
    if args.command == "close":
        if not ROW_ID.fullmatch(args.row):
            raise Refused("row id is malformed")
        items = [item for item in items if item.row == args.row]
    started = time.monotonic()
    with no_replace_objects():
        for index, item in enumerate(items):
            # Between trees only: a tree that is started is finished.
            if time.monotonic() - started >= args.budget_seconds:
                print(f"deferred {len(items) - index}", flush=True)
                return 3
            line = close_item(scratch, item, args.dry_run)
            print(line.replace("\r", "\\r").replace("\n", "\\n"), flush=True)
            if not args.dry_run:
                cleanup_log(os.path.join(scratch, "cleanup.log"), f"{args.command} {line}")
    return 0


def budget_seconds(value):
    if not re.fullmatch(r"[0-9]{1,6}", value):
        raise argparse.ArgumentTypeError("must be a whole number of seconds")
    return int(value)


METADATA = {"record-context": record_context, "lifecycle": lifecycle,
            "prepare-remove": prepare_remove, "finish-remove": finish_remove}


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
    move.add_argument("--accepted", action="store_true",
                      help="require the lifecycle to record the handoff to the successor first")
    lanes = commands.add_parser("record-lane-scratch", allow_abbrev=False)
    lanes.add_argument("--registry", required=True)
    lanes.add_argument("--seat", required=True)
    lanes.add_argument("--scratch", required=True)
    root = commands.add_parser("record-root", allow_abbrev=False,
                               help="record a tree its dispatcher just created")
    for option in ("scratch", "row", "repo", "path"):
        root.add_argument("--" + option, required=True)
    for verb, summary in (("close", "remove a closed row's recorded trees"),
                          ("reconcile", "remove every closed row's recorded trees")):
        closing = commands.add_parser(verb, allow_abbrev=False, help=summary)
        closing.add_argument("--scratch", required=True)
        if verb == "close":
            closing.add_argument("--row", required=True)
        closing.add_argument("--dry-run", action="store_true",
                             help="make every check, print would remove, remove and log nothing")
        closing.add_argument("--budget-seconds", type=budget_seconds, default=CLOSE_BUDGET_SECONDS,
                             help="stop starting new trees after this long (exit 3)")
    for verb, options in (
        ("record-context", "registry seat path input"),
        ("lifecycle", "owner-file event-id"),
        ("prepare-remove", "registry seat path event-id volume-proof"),
        ("finish-remove", "registry seat attempt result volume-proof"),
    ):
        command = commands.add_parser(verb, allow_abbrev=False)
        for option in options.split():
            command.add_argument("--" + option, required=True)
        if verb == "record-context":
            command.add_argument("--owner-file")
        if verb == "lifecycle":
            command.add_argument("--event", choices=EVENTS, required=True)
            command.add_argument("--release", action="append", default=[])
            command.add_argument("--abandonment")
            command.add_argument("--volume-proof")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse(argv)
        if args.command in METADATA:
            try:
                return METADATA[args.command](args)
            except (OSError, ValueError, ProbeFailed, subprocess.SubprocessError,
                    ExpatError, plistlib.InvalidFileException):
                print("cleanup_status: incomplete")
                raise
        if args.command == "report":
            return report(args)
        if args.command == "register":
            return adopt_legacy(args) if args.adopt_legacy else register(args)
        if args.command == "transfer":
            return transfer(args)
        if args.command == "reconcile-gone":
            return reconcile(args)
        if args.command == "record-lane-scratch":
            return record_lane_scratch(args)
        if args.command == "plan":
            return plan(args)
        if args.command == "record-root":
            return record_root(args)
        if args.command in ("close", "reconcile"):
            return close_rows(args)
        raise Refused("unknown command")
    except (ValueError, OSError, ProbeFailed, subprocess.SubprocessError,
            ExpatError, plistlib.InvalidFileException) as exc:
        print(f"worktree-sweep: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
