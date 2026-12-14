#!/usr/bin/env python3
"""Register seat-created worktrees and print policy-approved removal plans.

``create`` persists intent before a synchronous local Git add, then observes
and binds the generation. ``verify-registration`` verifies exact ownership;
both print one cleanup_registration JSON object or exit 2. ``validate-state``
checks the private store without recovery or output. Creation JSONL v1:
one immutable request per UUID, intent -> observed -> bound or explicit
legacy-observed -> bound, with failed observations retained. Only the
creating owner may explicitly adopt an unobserved intent as legacy-observed
or close it as abandoned on proven absence. Correcting a failed add closes
the absent attempt before a fresh intent. Neither action removes data.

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

``record-context`` binds the observed generation, not historical creation.
``lifecycle`` records use releases and selects obligations. ``prepare-remove``
reserves one attempt; ONLY the owner issues the literal Git call, immediately
while users remain quiescent. ``finish-remove`` records that result and
independently checks both absences. No lock excludes external editors.

Context input (v1): volume {root,id}, repository, branch, purpose,
review_id, pr, coverage, consumers. The private owner descriptor is an
output, not a grant. Event IDs identify release evidence. After a denial
the owner must resolve the cause, rebind and submit a fresh event. An
interrupted result means the owner has stopped the attempt; age never
cancels it. Exit 1 retains obligations, 2 means accounting is incomplete.

``closeout`` seals a finite, explicitly supplied lane inventory before
ownership changes. Repeat --input to checkpoint after separate owner calls;
--report only reads the agenda. cleanup-closeouts.jsonl v1 stores a seal
and per-entry references, never execution authority or a removal receipt.
Coverage lists lifecycle/tree/repository roots with volume, observed ID
and result. Observations name the event, volume proof and source snapshots
(registry identity, metadata hashes and a retirement finding with evidence).
Each entry names lane, repo, path, registry, claim, generation and owner;
unknown references are null. The retired backlog uses one fixed scope ID.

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
CREATIONS = "cleanup-creations.jsonl"
REMOVALS = "cleanup-removals.jsonl"
RESERVATION = "cleanup-removal-pending.json"
EVENTS = ("builder-handback", "pr-merge", "abandon", "seat-retire", "lane-close")
CLOSEOUTS = "cleanup-closeouts.jsonl"
BACKLOG = "WT-LANE-CLOSEOUT1-retired-v1"
REASONS = frozenset("""
context_missing owner_mismatch identity_changed volume_unverified use_active use_unknown
dirty in_progress locked ignored_unknown nested_protected open_pr abandonment_missing
unpushed pr_unknown git_unknown guard_denied guard_unavailable git_refused
git_metadata_remaining unknown_data postverify_failed execution_unrecorded
persistence_failed recovery_required
""".split())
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


def reject_pending(registry):
    reject_reservation(registry)
    try:
        os.lstat(Path(registry).with_name(JOURNAL))
    except FileNotFoundError:
        return
    raise Refused("recovery_required: pending registry transaction")


def plan_snapshot(registry):
    try:
        descriptor = os.open(registry, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as exc:
        raise Refused(f"cannot read registry: {exc.strerror or exc}") from exc
    try:
        lock_registry(descriptor, fcntl.LOCK_SH, registry)
        check_reader(registry, descriptor)
        rows = parse_transfer_registry(read_descriptor(descriptor, registry), registry)
        chains, claims = creation_state(stream_text(registry, CREATIONS), stream_text(registry, OUTCOMES))
        check_reader(registry, descriptor)
        return rows, chains, claims
    except (OSError, UnicodeError) as exc:
        raise Refused(f"cannot read registry: {exc}") from exc
    finally:
        os.close(descriptor)


def stamp():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check_attempt(value):
    require(isinstance(value, str) and str(uuid.UUID(value)) == value, "invalid creation UUID")


def file_identity(path, *, regular=False):
    info = os.lstat(path)
    require((stat.S_ISREG if regular else stat.S_ISDIR)(info.st_mode)
            and os.path.realpath(path) == str(path), "identity_unverified")
    birth = getattr(info, "st_birthtime_ns", None)
    if birth is None and hasattr(info, "st_birthtime"):
        birth = int(info.st_birthtime * 1_000_000_000)
    return dict(path=str(path), device=info.st_dev, inode=info.st_ino, birth=birth)


def check_file(value):
    shape(value, "path device inode birth")
    canonical(value["path"])
    require(type(value["device"]) is int and type(value["inode"]) is int
            and value["inode"] > 0 and (value["birth"] is None or type(value["birth"]) is int))


def destination(path):
    ancestor = Path(path).parent
    while not exists(ancestor):
        ancestor = ancestor.parent
    return dict(ancestor=file_identity(ancestor), relative=list(Path(path).relative_to(ancestor).parts))


def live_identity(row):
    path = row[1]
    g = generation_of(row, {"root": path}, None, None)
    result = {}
    for key in ("common", "checkout", "admin"):
        name, dev, ino = g[key]
        value = file_identity(name)
        require((value["device"], value["inode"]) == (dev, ino), "identity_changed")
        result[key] = value
    gitfile = Path(path) / ".git"
    admin = Path(g["admin"][0])
    backlink = (admin / "gitdir").read_text(encoding="utf-8").removesuffix("\n")
    require(os.path.normpath(admin / backlink) == str(gitfile), "identity_changed")
    return dict(result, gitfile=file_identity(gitfile, regular=True), admin_backlink=str(gitfile))


def parse_creations(text):
    """Closed v1 records. Only event, at, reason and the first observation may change."""
    require(not text or text.endswith("\n"), "torn creation record")
    chains = {}
    for line in text.split("\n")[:-1]:
        item = strict_json(line)
        shape(item, "version attempt event claim request repository destination identity reason at")
        attempt, row, event = item["attempt"], item["claim"], item["event"]
        check_attempt(attempt)
        validate_tuple(row)
        require(row[2] == "worktree" and isinstance(item["at"], str) and STAMP.fullmatch(item["at"]))
        label(row[3])
        request, dest = item["request"], item["destination"]
        shape(request, "branch base new_branch")
        require(type(request["new_branch"]) is bool and isinstance(request["branch"], str)
                and field(request["branch"], "branch") and isinstance(request["base"], str)
                and OID.fullmatch(request["base"]))
        check_file(item["repository"])
        shape(dest, "ancestor relative")
        check_file(dest["ancestor"])
        parts = dest["relative"]
        require(isinstance(parts, list) and parts and all(isinstance(p, str) and p not in ("", ".", "..")
                and "/" not in p for p in parts)
                and os.path.join(dest["ancestor"]["path"], *parts) == row[1])
        identity = item["identity"]
        if identity is not None:
            shape(identity, "common checkout admin gitfile admin_backlink")
            for key in ("common", "checkout", "admin", "gitfile"):
                check_file(identity[key])
            require(identity["common"] == item["repository"] and identity["checkout"]["path"] == row[1]
                    and Path(identity["admin"]["path"]).parent == Path(item["repository"]["path"]) / "worktrees"
                    and identity["admin_backlink"] == identity["gitfile"]["path"] == row[1] + "/.git")
        chain = chains.setdefault(attempt, [])
        if not chain:
            require((event == "intent" and identity is None and item["at"] == row[5])
                    or (event == "legacy-observed" and identity is not None and not request["new_branch"]))
        else:
            previous = chain[-1]
            require(previous["event"] not in ("bound", "abandoned") and all(item[k] == previous[k] for k in
                    ("claim", "request", "repository", "destination")), "invalid creation transition")
            if event == "abandoned":
                require(previous["identity"] is None and identity is None)
            elif event in ("observed", "legacy-observed"):
                require(previous["identity"] is None and identity is not None)
            else:
                require((event == "failed" or event == "bound" and identity is not None)
                        and identity == previous["identity"])
        if event == "failed":
            require(item["reason"] in ("git_add_failed", "creation_unbound", "identity_unverified",
                                       "identity_changed", "persistence_failed"))
        else:
            require(item["reason"] is None)
        chain.append(item)
    return chains


def creation_state(text, transitions, forwarded=None):
    attempts = parse_creations(text)
    associations = {}
    discharged = set()
    for outcome in validate_outcomes(transitions):
        link = outcome.get("creation")
        if link:
            chain = attempts.get(link["attempt"])
            require(chain and chain[0]["claim"][:3] == link["source_claim"][:3], "creation_unbound")
            if outcome["state"] == "forwarded":
                require(chain[-1]["event"] == "bound" and link["source_claim"] ==
                        associations.get(link["attempt"], chain[0]["claim"]), "creation_unbound")
                if forwarded is not None:
                    forwarded[link["attempt"]] = outcome["target_registry"]
                continue
            require((chain[-1]["event"] == "bound") == (outcome["state"] in CARRIED),
                    "invalid creation transition")
            associations[link["attempt"]] = link["target_claim"]
        if outcome["state"] == "gone":
            for claim in (outcome["source"], outcome["target"]):
                if claim:
                    discharged.add(tuple(claim))
    chains, claims = {}, {}
    for attempt, chain in attempts.items():
        if chain[-1]["event"] == "abandoned":
            continue
        row = associations.get(attempt, chain[0]["claim"])
        if tuple(row) in discharged and chain[-1]["event"] == "bound":
            continue
        require(row[1] not in chains, "duplicate creation path")
        chains[row[1]], claims[row[1]] = chain, row
    return chains, claims


def carry_creations(src, dst, outcomes, rows, successor):
    additions = []
    for item in outcomes:
        item.pop("creation", None)
        source = item["source"]
        path = source[1]
        chain = src.chains.get(path)
        if not chain or item["state"] not in (*CARRIED, "retained"):
            continue
        if item["state"] == "retained":
            if chain[-1]["event"] == "bound":
                continue
            target = (*source[:3], successor, *source[4:])
        else:
            target = rows[path]
        item["creation"] = dict(attempt=chain[0]["attempt"], source_claim=source, target_claim=target)
        if path not in dst.chains:
            additions.extend(json.dumps(event) + "\n" for event in chain)
    return "".join(additions)


def verify_identity(event, *, initial=False, adopting=False):
    row, request = event["claim"], event["request"]
    ancestor = event["destination"]["ancestor"]
    require(file_identity(ancestor["path"]) == ancestor, "identity_changed")
    require(live_identity(row) == event["identity"], "identity_changed")
    if initial:
        require(branch_head(row[1]) == (request["branch"], request["base"]), "identity_changed")
        if adopting or event["event"] != "legacy-observed":
            require(not report_git(row[1], "status", "--porcelain=v1", "-z", "--untracked-files=all"),
                    "identity_changed")


def managed_reason(row, chains, claims):
    chain = chains.get(row[1])
    if not chain:
        return None
    if chain[-1]["event"] != "bound" or claims[row[1]] != list(row):
        return "creation_unbound"
    try:
        verify_identity(chain[-1])
    except (OSError, ValueError, ProbeFailed):
        return "identity_changed"
    return None


def private_directory(path):
    require(path.resolve() == path, "noncanonical registry directory")
    if not exists(path):
        if not exists(path.parent):
            private_directory(path.parent)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        sync_directory(path.parent)
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o700, "untrusted registry directory")


def initialize_registry(path):
    private_directory(path.parent)
    if exists(path):
        return
    reject_pending(path)
    require(not any(exists(path.with_name(k)) for k in (CREATIONS, REMOVALS, OUTCOMES)),
            "missing registry")
    # Publish only a complete header. Never replace an existing lock inode.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write((HEADER + "\n").encode())
        stream.flush()
        os.fsync(stream.fileno())
    try:
        os.link(stream.name, path)
    except FileExistsError:
        pass
    finally:
        os.unlink(stream.name)
    sync_directory(path.parent)


@contextmanager
def registration_store(registry, mutate, *, recover=False):
    path = Path(canonical(registry))
    require(path.name == REGISTRY_BASENAME and path.resolve() == path, "noncanonical registry")
    if mutate:
        initialize_registry(path)
    with ExitStack() as stack:
        store = Registry(str(path), "registration", stack, readonly=not mutate)
        lock_registry(store.files[REGISTRY_BASENAME], fcntl.LOCK_EX if mutate else fcntl.LOCK_SH, registry)
        store.load(readonly=not recover)
        reject_reservation(path)
        store.log = Log(path)
        roots = stream_text(path, INHERITED_ROOTS_BASENAME)
        require(parse_inherited_roots(roots) is not None)
        metadata = {k: inode(path.with_name(k).lstat()) for k in
                    (CREATIONS, OUTCOMES, REMOVALS, INHERITED_ROOTS_BASENAME, CLOSEOUTS) if exists(path.with_name(k))}
        store.check_snapshot()
        yield store
        store.check_snapshot()
        require(all(inode(path.with_name(k).lstat()) == value for k, value in metadata.items())
                and stream_text(path, INHERITED_ROOTS_BASENAME) == roots, "identity_changed")
        require(stream_text(path, CREATIONS) == store.births and stream_text(path, OUTCOMES) == store.transitions
                and stream_text(path) == store.log.text, "identity_changed")
        reject_pending(path)


def branch_head(path):
    branch = report_git(path, "symbolic-ref", "-q", "HEAD", allowed=(0, 1)).rstrip("\n")
    return (branch.removeprefix("refs/heads/") or "HEAD",
            report_git(path, "rev-parse", "--verify", "HEAD").rstrip("\n"))


def creation_root(row, request, repository, identity=None):
    return dict(version=1, attempt=str(uuid.uuid4()), claim=list(row), request=request,
                repository=repository, destination=destination(row[1]), identity=identity,
                event="legacy-observed" if identity else "intent", reason=None,
                at=stamp() if identity else row[5])


def persist_intent(store, event):
    fd = store.creation_file()
    store.check_snapshot()
    require(read_descriptor(fd, CREATIONS) == store.births, "identity_changed")
    payload = json.dumps(event) + "\n"
    creation_state(store.births + payload, store.transitions)
    append_block(fd, payload.encode(), CREATIONS)
    os.fsync(fd)
    sync_directory(store.path.parent)
    store.births += payload


def bind_creation(store, event, *, legacy=False, existing=False):
    """Journal v3: append a bound event and its exact guard row as one unit."""
    row = event["claim"]
    adopting = legacy and row[1] in store.chains
    verify_identity(event, initial=True, adopting=adopting)
    fd = store.creation_file()
    births = store.births + (json.dumps(event) + "\n" if legacy else "")
    births += json.dumps(dict(event, event="bound", at=stamp(), reason=None)) + "\n"
    chains, claims = creation_state(births, store.transitions)
    require(row[1] in chains and claims[row[1]] == row, "creation_unbound")
    text = store.text
    if not existing:
        text += ("" if text.endswith("\n") else "\n") + "\t".join(row) + "\n"
    images = {}
    for key, before, after in ((CREATIONS, store.births, births), (REGISTRY_BASENAME, store.text, text)):
        descriptor = store.files[key]
        require(read_descriptor(descriptor, key) == before, "identity_changed")
        images[key] = dict(inode=inode(os.fstat(descriptor)), before=before, after=after,
                           old_hash=digest(before), new_hash=digest(after))
    journal = dict(version=3, state="prepared", transaction=event["attempt"], registry=str(store.path),
                   directory=store.directory, files=images)
    store.check_snapshot()
    reject_pending(store.path)
    publish_journal(store.journal, journal)
    for key, image in images.items():
        store.verify()
        require(read_descriptor(store.files[key], key) == image["before"], "identity_changed")
        if image["before"] != image["after"]:
            write_image(store.files[key], image["before"].encode(), image["after"].encode(), key)
    verify_identity(event, initial=True, adopting=adopting)
    store.verify()
    require(read_descriptor(fd, CREATIONS) == births
            and read_descriptor(store.files[REGISTRY_BASENAME], REGISTRY_BASENAME) == text, "identity_changed")
    journal["state"] = "committed"
    publish_journal(store.journal, journal)
    store.finish()
    store.text, store.births = text, births


def pending_owner(store, owner):
    path = owner[1]
    event = store.chains[path][-1]
    require(event["identity"] is None and not any(r[1] == path for r in store.rows), "creation_unbound")
    require(event["claim"][:5] == list(owner) and store.claims[path] == event["claim"], "owner_mismatch")
    return event


def abandon_absent(store, event):
    repo, path = event["claim"][:2]
    common, registrations = inventory(repo)
    require(path not in registrations and not exists(path), "creation_unbound")
    require(file_identity(common[0]) == event["repository"] and destination(path) == event["destination"]
            and [event["repository"]["device"], event["repository"]["inode"]] == common[1:],
            "identity_changed")
    persist_intent(store, dict(event, event="abandoned", at=stamp(), reason=None))


def register_observation(args, repo, path, observation=None, created=None, pending=None):
    owner = (repo, path, "worktree", seat_label(args.seat, "seat"), field(args.row, "row"))
    with registration_store(args.registry, True) as store:
        prior = next((r for r in store.rows if r[1] == path), None)
        if prior:
            require(args.adopt_legacy, "duplicate path")
            if prior[:5] != owner:
                print(f"refused {path}: already registered with different ownership", flush=True)
                return 0
        if pending:
            require(path in store.chains and pending_owner(store, owner) == pending, "creation_unbound")
            event = dict(pending, event="legacy-observed", at=stamp(), identity=observation, reason=None)
            bind_creation(store, event, legacy=True)
        elif path in store.chains:
            require(prior and not managed_reason(prior, store.chains, store.claims), "creation_unbound")
        else:
            identity = live_identity(owner)
            require(observation is None or identity == observation, "identity_changed")
            branch, base = branch_head(path)
            row = prior or (*owner, created or stamp())
            event = creation_root(row, dict(branch=branch, base=base, new_branch=False),
                                  identity["common"], identity)
            bind_creation(store, event, legacy=True, existing=bool(prior))
    if args.adopt_legacy:
        print(f"adopted {path}" + (": already registered" if prior else ""), flush=True)
    return 0


def run_add(row, request):
    # A synchronous waiter keeps the same flock alive even if our caller
    # kills this process mid-add. Neither Git nor hooks inherit descriptors.
    repo, path = row[:2]
    branch = request["branch"]
    args = (["-b", branch, "--", path, request["base"]] if request["new_branch"]
            else ["--", path, branch])
    pid = os.fork()
    if pid == 0:
        try:
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
            result = subprocess.run(["git", "-C", repo, "worktree", "add", *args],
                                    capture_output=True, env=env, close_fds=True)
            os._exit(int(result.returncode != 0))
        finally:
            os._exit(2)
    return os.waitpid(pid, 0)[1] == 0


def create_or_resume(store, args, owner, chain):
    repo, path = owner[:2]
    if chain:
        event = chain[-1]
        require(event["claim"][:5] == list(owner), "owner_mismatch")
        require(store.claims[path] == event["claim"], "owner_mismatch")
        # A completed add pins its own initial HEAD. Its base ref may have
        # moved while the binding transaction was interrupted.
        if event["identity"]:
            require(event["request"]["branch"] == args.branch and
                    event["request"]["new_branch"] == (args.new_branch is not None), "owner_mismatch")
            bind_creation(store, event)
            return event, False
    common, registrations = inventory(repo)
    require(not exists(path) and path not in registrations, "creation_unbound")
    repository = file_identity(common[0])
    require([repository["device"], repository["inode"]] == common[1:], "identity_changed")
    branch = field(args.branch, "branch")
    require(not branch.startswith("-") and branch != "HEAD", "invalid branch")
    report_git(repo, "check-ref-format", "refs/heads/" + branch)
    base = args.new_branch if args.new_branch is not None else "refs/heads/" + branch
    oid = report_git(repo, "rev-parse", "--verify", "--end-of-options", base + "^{commit}").strip()
    request = dict(branch=branch, base=oid, new_branch=args.new_branch is not None)
    if chain and event["reason"] == "git_add_failed" and event["request"] != request:
        abandon_absent(store, event)
        chain = None
    if not chain:
        event = creation_root((*owner, stamp()), request, repository)
        persist_intent(store, event)
    else:
        require(event["request"] == request and event["repository"] == repository, "identity_changed")
        os.fsync(store.creation_file(recovering=True))
        sync_directory(store.path.parent)
    current, registrations = inventory(repo)
    require(current == common and path not in registrations, "creation_unbound")
    store.check_snapshot()
    require(destination(path) == event["destination"] and not exists(path)
            and file_identity(common[0]) == repository, "identity_changed")
    row = event["claim"]
    reason = "git_add_failed"
    try:
        require(run_add(row, request), reason)
        reason = "identity_unverified"
        identity = live_identity(row)
        observed = dict(event, event="observed", at=stamp(), identity=identity, reason=None)
        reason = "identity_changed"
        verify_identity(observed, initial=True)
    except (OSError, ValueError, ProbeFailed, subprocess.SubprocessError):
        try:
            persist_intent(store, dict(event, event="failed", at=stamp(), reason=reason))
        except (OSError, ValueError) as exc:
            raise Refused(f"persistence_failed: {exc}") from exc
        raise
    fd = store.creation_file()
    require(read_descriptor(fd, CREATIONS) == store.births, "identity_changed")
    text = store.births + json.dumps(observed) + "\n"
    write_image(fd, store.births.encode(), text.encode(), CREATIONS)
    store.births = text
    bind_creation(store, observed)
    return observed, True


def registration_command(args):
    creating = args.command == "create"
    if args.command != "validate-state":
        repo, path = canonical(args.repo), canonical(args.path)
        require(os.path.realpath(repo) == repo and os.path.realpath(path) == path
                and not under(args.registry, path), "noncanonical destination")
        owner = (repo, path, "worktree", seat_label(args.seat, "seat"), field(args.row, "row"))
    with registration_store(args.registry, creating, recover=creating) as store:
        indexed = {r[1]: list(r) for r in store.rows}
        for name, chain in store.chains.items():
            expected = store.claims[name] if chain[-1]["event"] == "bound" else None
            require(indexed.get(name) == expected, "creation_unbound")
        if args.command == "validate-state":
            read_closeouts(store)
            return 0
        row = next((r for r in store.rows if r[1] == path), None)
        chain = store.chains.get(path)
        created = False
        if row:
            require(row[:5] == owner, "owner_mismatch")
            require(chain and not managed_reason(row, store.chains, store.claims), "creation_unbound")
            require(chain[0]["attempt"] not in store.forwarded and not store.log.link(row, "source"), "owner_mismatch")
            if creating:
                require(branch_head(path)[0] == args.branch, "identity_changed")
            event = next((item for item in chain if item["event"] == "legacy-observed"), chain[0])
        else:
            require(creating and (not chain or chain[-1]["event"] != "bound"), "creation_unbound")
            event, created = create_or_resume(store, args, owner, chain)
            row = event["claim"]
        provenance = "observed-legacy" if event["event"] == "legacy-observed" else "created"
        result = dict(version=1, attempt=event["attempt"], claim=row, created_this_call=created,
                      provenance=provenance)
    print("cleanup_registration:", json.dumps(result))
    return 0


def register(args: argparse.Namespace) -> int:
    repo = absolute_real(args.repo, "repo")
    path = absolute_real(args.path, "path")
    if args.kind != "worktree":
        raise Refused("kind must be worktree")
    if not is_linked_worktree(repo, path):
        raise Refused("worktree path is not a linked worktree of repo")
    return register_observation(args, repo, path)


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
    registry = canonical(args.registry)
    reject_pending(registry)
    repo = absolute_real(args.repo, "repo")
    path = absolute_real(args.path, "path")
    seat = field(args.seat, "seat")
    row = field(args.row, "row")
    if args.kind != "worktree":
        raise Refused("kind must be worktree")

    pending = None
    if exists(registry) and not exists(path):
        with registration_store(registry, True) as store:
            if path in store.chains and store.chains[path][-1]["identity"] is None:
                pending = pending_owner(store, (repo, path, "worktree", seat, row))
                abandon_absent(store, pending)
        if pending:
            print(f"abandoned {path}", flush=True)
            return 0

    reason = legacy_adoption_reason(repo, path, registry)
    if reason is not None:
        print(f"refused {path}: {reason}", flush=True)
        return 0

    root = os.path.dirname(registry)
    private_directory(Path(root))
    created = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    record = "\t".join((repo, path, "worktree", seat, row, created)) + "\n"

    observation = live_identity((repo, path))
    existing = ""
    if exists(registry):
        with registration_store(registry, False) as store:
            existing = store.text
            prior = next((r for r in store.rows if r[1] == path), None)
            if path in store.chains and store.chains[path][-1]["event"] != "bound":
                pending = pending_owner(store, (repo, path, "worktree", seat, row))
                record = "\t".join(pending["claim"]) + "\n"
        if prior:
            return register_observation(args, repo, path, observation)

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
            append_block(candidate_descriptor, (prospective + prefix + record).encode(), candidate_registry)
        finally:
            os.close(candidate_descriptor)

        line = shlex.join(("git", "-C", repo, "worktree", "remove", path))
        reason = guard_reason(cleanup_guard(), candidate_registry, seat, repo, path, line)
        if reason is None:
            reason = legacy_adoption_reason(repo, path, registry)
        if reason is not None:
            print(f"refused {path}: {reason}", flush=True)
            return 0

        return register_observation(args, repo, path, observation, created, pending)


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
        canonical_path = os.path.realpath(path)
        if canonical_path in registrations:
            raise ProbeFailed("duplicate inventory entry")
        registrations[canonical_path] = []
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
             "predecessor_row_mismatch", "retirement_unproven", "identity_changed", "generation_mismatch")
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
        linked = isinstance(item, dict) and "creation" in item
        outgoing = linked and item.get("state") == "forwarded"
        shape(item, "version transaction source target state reason evidence" + (" creation" if linked else "")
              + (" target_registry" if outgoing else ""))
        if linked:
            link = item["creation"]
            shape(link, "attempt source_claim target_claim")
            validate_tuple(link["source_claim"])
            check_attempt(link["attempt"])
            validate_tuple(link["target_claim"])
            if outgoing:
                canonical(item["target_registry"])
                require(item["target"] == link["target_claim"])
            require(link["source_claim"] == item["source"] and (outgoing or item["state"] in (*CARRIED, "retained"))
                    and link["target_claim"][:3] == item["source"][:3])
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
                or (outgoing and reason == "owner_mismatch")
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

    def __init__(self, path, role, stack, *, readonly=False):
        self.path = Path(path)
        self.role = role
        self.journal = self.path.with_name(JOURNAL)
        self.stack = stack
        self.directory = inode(self.path.parent.lstat())
        fd = open_trusted_registry(path, role, os.O_RDONLY if readonly else os.O_RDWR)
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

    def metadata_file(self, key, recovering=False):
        if key not in self.files:
            path = self.path.with_name(key)
            if recovering:
                path.lstat()
            fd = open_metadata(str(path), key)
            self.stack.callback(os.close, fd)
            self.files[key] = fd
            self.names[key] = key
        self.verify()
        return self.files[key]

    def creation_file(self, recovering=False):
        return self.metadata_file(CREATIONS, recovering)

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

    def load(self, readonly=False):
        self.verify()
        try:
            self.journal.lstat()
        except FileNotFoundError:
            pass
        else:
            require(not readonly, "recovery_required")
            self.recover()
        self.text = read_descriptor(self.files[REGISTRY_BASENAME], self.names[REGISTRY_BASENAME])
        self.rows = parse_transfer_registry(self.text, self.names[REGISTRY_BASENAME], claim=True)
        self.births = stream_text(self.path, CREATIONS)
        self.transitions = stream_text(self.path, OUTCOMES)
        self.forwarded = {}
        self.chains, self.claims = creation_state(self.births, self.transitions, self.forwarded)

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
        require(stream_text(self.path, CREATIONS) == self.births, "creation identity_changed")

    def recover(self):
        try:
            data = private_json(self.journal)
            require(isinstance(data, dict) and type(data.get("version")) is int
                    and data["version"] in (1, 2, 3, 4, 5))
            receipt = data["version"] == 2
            binding = data["version"] == 3
            handoff = data["version"] == 5
            if receipt:
                require(exists(self.path.with_name(RESERVATION)))
            shape(dict(data, version=1),
                  "version registry directory state transaction files checksum")
            require(data.pop("checksum") == digest(json.dumps(data)))
            require(data["registry"] == str(self.path) and valid_inode(data["directory"])
                    and data["directory"] == self.directory and data["state"] in ("prepared", "committed"))
            carrying = data["version"] == 4 or (handoff and isinstance(data["files"], dict)
                                                and CREATIONS in data["files"])
            if handoff:
                self.metadata_file(CLOSEOUTS, recovering=True)
            if not binding:
                self.sidecars(recovering=True, receipt=receipt)
            if binding or carrying:
                self.creation_file(recovering=True)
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
                elif key == CLOSEOUTS:
                    require(handoff and new.startswith(old) and new != old)
                    parse_closeouts(old)
                    parse_closeouts(new)
                elif key == CREATIONS:
                    require(new.startswith(old) and new != old)
                    for text in (old, new):
                        parse_creations(text)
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
                    require(new.startswith(old) and (handoff or new != old))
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
            if binding:
                creation = images[CREATIONS]
                added = creation["after"][len(creation["before"]):].splitlines()
                require(len(added) in (1, 2))
                bound = strict_json(added[-1])
                require(bound["event"] == "bound" and bound["attempt"] == data["transaction"])
                if len(added) == 2:
                    root = strict_json(added[0])
                    require(root["event"] == "legacy-observed" and root["attempt"] == bound["attempt"])
                registry = images[REGISTRY_BASENAME]
                before = registry["before"]
                prior = parse_transfer_registry(before, self.path, claim=True)
                if tuple(bound["claim"]) not in prior:
                    before += ("" if before.endswith("\n") else "\n") + "\t".join(bound["claim"]) + "\n"
                require(registry["after"] == before)
            if carrying:
                creation_state(images[CREATIONS]["after"], images[OUTCOMES]["after"])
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
            if binding or carrying:
                self.files.pop(CREATIONS)
            self.files.pop(CLOSEOUTS, None)
            for key in (INHERITED_ROOTS_BASENAME, OUTCOMES):
                self.files.pop(key, None)
        except (OSError, ValueError, ProbeFailed) as exc:
            raise Refused(f"recovery_required: {exc}") from exc

    def finish(self):
        self.journal.unlink()
        sync_directory(self.path.parent)

    def commit(self, outcomes, successor, check, *, transaction=None, source=None, receipt=None, handoff=None):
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
        additions = ""
        if source:
            additions = carry_creations(source, self, outcomes, rows, successor)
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
        if additions:
            fd = self.creation_file()
            require(read_descriptor(fd, CREATIONS) == self.births, "identity_changed")
            after = self.births + additions
            creation_state(after, history)
            images[CREATIONS] = dict(inode=inode(os.fstat(fd)), before=self.births, after=after,
                                     old_hash=digest(self.births), new_hash=digest(after))
            journal["version"] = 4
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
        if handoff:
            before, after, fence = handoff
            fd = self.metadata_file(CLOSEOUTS)
            require(read_descriptor(fd, CLOSEOUTS) == before, "identity_changed")
            images[CLOSEOUTS] = dict(inode=inode(os.fstat(fd)), before=before, after=after,
                                     old_hash=digest(before), new_hash=digest(after))
            journal["version"] = 5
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
            if source:
                # Fence the predecessor under the same transaction ID before
                # committing the target. A stop between the two commits leaves
                # only a retry to this destination possible, never two owners.
                outgoing = [dict(i, state="forwarded", reason="owner_mismatch",
                                 target=i["creation"]["target_claim"], target_registry=str(self.path))
                            for i in carried.values() if "creation" in i]
                if outgoing:
                    source.preflight()
                    source.check_snapshot()
                    source.commit(outgoing, None, lambda batch: True, transaction=tx)
                    source.history = source.transitions
                if handoff:
                    fence(tx)
            journal["state"] = "committed"
            publish_journal(self.journal, journal)
        except (OSError, ValueError, ProbeFailed, subprocess.SubprocessError, ExpatError):
            self.recover()
            raise
        self.finish()
        self.text = registry
        self.births += additions
        self.transitions = history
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


def transition(src, dst, owned, volumes, successor=None, reclaim=False, *, handoff=None):
    if not owned and not handoff:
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
        chain = src.chains.get(row[1])
        other = dst.chains.get(row[1]) if dst else None
        if dst and chain and (src.forwarded.get(chain[0]["attempt"], str(dst.path)) != str(dst.path)
                              or chain[0]["attempt"] in dst.forwarded):
            state, reason = "conflict", "owner_mismatch"
        if not reason and (other and (other != chain or target and dst.claims[row[1]] != list(target))
                           or chain and (src.claims[row[1]] != list(row)
                                         or target and chain[-1]["event"] != "bound")):
            state, reason = ("conflict", "generation_mismatch") if dst else ("retained", "identity_changed")
        if not reason and chain and chain[-1]["event"] != "bound":
            state, reason = "retained", "identity_changed"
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
    while not (dst or src).commit(outcomes, successor, check, source=src if dst else None, handoff=handoff):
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
        owned.extend(tuple(src.claims[p]) for p, chain in src.chains.items()
                     if chain[-1]["event"] != "bound" and src.claims[p][3] == predecessor
                     and not any(r[1] == p for r in src.rows))
        handoff = carry_closeout_refs(src, dst)
        outcomes = transition(src, dst, owned, volumes, successor, args.reclaim_predecessor, handoff=handoff)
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
    rows, chains, claims = plan_snapshot(registry)
    rows.extend(tuple(claims[p]) for p, chain in chains.items()
                if chain[-1]["event"] != "bound" and not any(r[1] == p for r in rows))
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
        reason = managed_reason(row, chains, claims)
        if reason == "identity_changed" and path_missing(path):
            reason = None
        if reason:
            print(f"kept {path}: {reason}", flush=True)
            cleanup_log(log_path, f"plan kept {path}: {reason}")
            continue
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
                current, live, owners = plan_snapshot(registry)
                if row not in current or chains.get(path) != live.get(path):
                    reason = "identity_changed"
                elif path in live:
                    reason = managed_reason(row, live, owners)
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


def stream_text(registry, key=REMOVALS):
    path = Path(registry).with_name(key)
    if not exists(path):
        return ""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) == 0o600)
        text = read_descriptor(fd, str(path))
        require(os.path.samestat(info, path.lstat()), "identity_changed")
        return text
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


def same_generation(row, g, chain):
    observed = generation_of(row, g["volume"], g["repository"], g["branch"])
    if g["creation_id"] is not None and chain:
        observed["creation_id"] = chain[0]["attempt"]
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
        require(not managed_reason(row, store.chains, store.claims), "identity_changed")
        contexts = store.log.records(row, "context")
        if not contexts or store.log.binding(row)[0]["creation_id"]:
            chain = store.chains.get(row[1])
            require(not contexts or chain, "identity_changed")
            if chain:
                g["creation_id"] = chain[0]["attempt"]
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
        scoped = closeout_retries(store, args.event_id, row, owner)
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
        selected = affected if scoped else affected | retry_claims
        if not selected:
            status("removed", [])
            return 0
        if any(i["data"]["event_id"] == args.event_id for i in log.records(row, "event")):
            if not scoped:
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
    if managed_reason(row, store.chains, store.claims):
        return "identity_changed"
    if not volume_ok(path, g["volume"], proof):
        return "volume_unverified"
    if (under(os.getcwd(), path) or under(repo, path) or under(str(store.path), path)
            or not same_generation(row, g, store.chains.get(path))):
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
        check_closeout_selection(store, args.event_id, row)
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


CLOSE_FILES = (REGISTRY_BASENAME, CREATIONS, OUTCOMES, REMOVALS, INHERITED_ROOTS_BASENAME)
CLOSE_REASONS = REASONS.union(CONFLICTS, PENDING, (
    "scope_unverified", "outside_scope", "unregistered", "unsupported_kind",
    "ownership_conflict", "creation_unbound"))


def check_hash(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value), "invalid hash")


def check_close_input(data):
    shape(data, "version scope_id manifest_hash coverage observations entries")
    scope = label(data["scope_id"])
    check_hash(data["manifest_hash"])
    coverage = data["coverage"]
    require(isinstance(coverage, list) and coverage, "scope_unverified")
    roots = {}
    for item in coverage:
        shape(item, "lane kind root volume observed result")
        lane, root, kind = label(item["lane"]), canonical(item["root"]), item["kind"]
        volume = item["volume"]
        shape(volume, "root id")
        require(kind in ("lifecycle", "tree", "repository") and item["result"] == "complete"
                and under(root, canonical(volume["root"])) and isinstance(volume["id"], str)
                and volume["id"].strip() and item["observed"] == volume["id"], f"scope_unverified: {root}")
        for other, groups in roots.items():
            for path in groups.get(kind, ()):
                require(path != root and (other == lane or kind == "repository"
                        or not (under(path, root) or under(root, path))), "ambiguous coverage")
        roots.setdefault(lane, {}).setdefault(kind, []).append(root)
    require((scope == BACKLOG or len(roots) == 1) and all(len(g) == 3 for g in roots.values()),
            "scope_unverified")
    obs = data["observations"]
    shape(obs, "event_id volume_proof sources")
    label(obs["event_id"])
    canonical(obs["volume_proof"])
    require(isinstance(obs["sources"], list) and isinstance(data["entries"], list))
    sources = {}
    for source in obs["sources"]:
        shape(source, "registry seat identity hashes retirement evidence")
        path = canonical(source["registry"])
        check_file(source["identity"])
        require(path not in sources and source["identity"]["path"] == path
                and Path(path).parts[-2:] == ("watch-" + label(source["seat"]), REGISTRY_BASENAME)
                and source["retirement"] in ("proven", "unknown", "contradicted")
                and isinstance(source["evidence"], str) and source["evidence"].strip()
                and any(under(path, r) for group in roots.values() for r in group["lifecycle"]),
                "scope_unverified")
        shape(source["hashes"], " ".join(CLOSE_FILES))
        for value in source["hashes"].values():
            check_hash(value)
        sources[path] = source
    seen = set()
    for e in data["entries"]:
        shape(e, "lane repo path registry claim generation owner")
        lane, repo, path = label(e["lane"]), canonical(e["repo"]), canonical(e["path"])
        row, registry, g, owner = e["claim"], e["registry"], e["generation"], e["owner"]
        require(lane in roots and repo in roots[lane]["repository"], "scope_unverified")
        if registry is None:
            require(row is None and g is None and owner is None)
        else:
            validate_tuple(row)
            require(canonical(registry) in sources and row[:2] == [repo, path]
                    and any(under(registry, r) for r in roots[lane]["lifecycle"]), "scope_unverified")
            if g is not None:
                require(row[2] == "worktree")
                check_generation(g, row)
            if owner is not None:
                shape(owner, "version registry claim generation")
                validate_tuple(owner["claim"])
                require(g and owner["generation"] == g and owner["claim"][:3] == row[:3])
                canonical(owner["registry"])
        key = (registry, repo, path)
        require(key not in seen, "duplicate closeout entry")
        seen.add(key)
    return roots, sources


def parse_closeouts(text):
    require(not text or text.endswith("\n"), "torn closeout record")
    scopes, ids = {}, set()
    for line in text.split("\n")[:-1]:
        rec = strict_json(line)
        shape(rec, "version id event_id scope_id manifest_hash stage inventory links at")
        scope, stage = label(rec["scope_id"]), rec["stage"]
        require(label(rec["id"]) not in ids and label(rec["event_id"])
                and isinstance(rec["at"], str) and STAMP.fullmatch(rec["at"]))
        ids.add(rec["id"])
        links = rec["links"]
        shape(links, "items forward")
        items, forward = links["items"], links["forward"]
        require(isinstance(items, list))
        history = scopes.setdefault(scope, [])
        if not history:
            data = rec["inventory"]
            check_close_input(data)
            require(stage == "inventoried" and not items and forward is None
                    and data["scope_id"] == scope and data["manifest_hash"] == rec["manifest_hash"]
                    and data["observations"]["event_id"] == rec["event_id"])
        else:
            previous = history[-1]
            require(rec["inventory"] is None and rec["manifest_hash"] == previous["manifest_hash"]
                    and not previous["links"]["forward"], "invalid closeout transition")
            if forward is not None:
                shape(forward, "registry transaction")
                canonical(forward["registry"])
                require(label(forward["transaction"]) and items == previous["links"]["items"]
                        and stage == previous["stage"])
            else:
                entries = history[0]["inventory"]["entries"]
                require(all(isinstance(i, dict) and type(i.get("terminal")) is bool for i in items))
                require(len(items) == len(entries) and previous["stage"] != "drained"
                        and (stage == "progress" or (previous["stage"] == "progress"
                             and previous["event_id"] == rec["event_id"]
                             and previous["links"] == links
                             and stage == ("drained" if all(i["terminal"] for i in items) else "accounted"))),
                        "invalid closeout transition")
                for e, item in zip(entries, items):
                    shape(item, "registry claim transaction outcome attempt reason terminal")
                    require(type(item["terminal"]) is bool and (item["reason"] is None or
                            isinstance(item["reason"], str) and item["reason"] in CLOSE_REASONS))
                    for key in ("transaction", "outcome", "attempt"):
                        if item[key] is not None:
                            label(item[key])
                    require((item["outcome"] is None) == (item["attempt"] is None)
                            and (not item["terminal"] or item["transaction"] and item["reason"] is None))
                    if item["claim"] is not None:
                        validate_tuple(item["claim"])
                        require(e["claim"] and item["claim"][:3] == e["claim"][:3])
                        require(not item["terminal"] or e["generation"] and item["claim"][2] == "worktree")
                        canonical(item["registry"])
                    else:
                        require(e["claim"] is None and item["registry"] is None and not item["terminal"])
        history.append(rec)
    return scopes


def read_closeouts(store):
    scopes = parse_closeouts(stream_text(store.path, CLOSEOUTS))
    evidence = {}
    for history in scopes.values():
        for entry, item in zip(history[0]["inventory"]["entries"], history[-1]["links"]["items"]):
            if item["terminal"]:
                check_terminal_link(entry, item, evidence)
    return scopes


def check_terminal_link(entry, item, evidence):
    """A cached stage cannot stand in for committed exact-claim evidence."""
    registry, claim = Path(item["registry"]), item["claim"]
    if registry not in evidence:
        require(registry.resolve() == registry and not exists(registry.with_name(JOURNAL)), "recovery_required")
        gone = {(t["transaction"], tuple(row)) for t in validate_outcomes(stream_text(registry, OUTCOMES))
                if t["state"] == "gone" for row in (t["source"], t["target"]) if row}
        evidence[registry] = gone, Log(registry)
    gone, log = evidence[registry]
    require((item["transaction"], tuple(claim)) in gone, "recovery_required")
    require(log.binding(claim)[0] == entry["generation"], "identity_changed")
    outcomes = log.records(claim, "outcome")
    if outcomes or item["outcome"]:
        require(outcomes and outcomes[-1]["id"] == item["outcome"]
                and outcomes[-1]["data"]["attempt"] == item["attempt"]
                and outcomes[-1]["data"]["state"] == "removed", "recovery_required")


def checkpoint(store, data, event, stage, items):
    rec = dict(version=1, id=uuid.uuid4().hex, at=stamp(), scope_id=data["scope_id"],
               manifest_hash=data["manifest_hash"], event_id=event, stage=stage,
               inventory=data if stage == "inventoried" else None, links=dict(items=items, forward=None))
    text = stream_text(store.path, CLOSEOUTS)
    payload = text + json.dumps(rec) + "\n"
    parse_closeouts(payload)
    store.check_snapshot()
    require(stream_text(store.path, CLOSEOUTS) == text, "identity_changed")
    publish_private(store.path.with_name(CLOSEOUTS), payload.encode())
    return rec


def carry_closeout_refs(src, dst):
    """Fence the old agenda before the target journal commits, including empty TSVs."""
    original = stream_text(src.path, CLOSEOUTS)
    scopes = parse_closeouts(original)
    if not scopes:
        return None
    before = stream_text(dst.path, CLOSEOUTS)
    target = parse_closeouts(before)
    after, pending = before, []
    for scope, history in scopes.items():
        last = history[-1]
        edge = last["links"]["forward"]
        if edge:
            require(edge["registry"] == str(dst.path), "owner_mismatch")
            history = history[:-1]
        if scope in target:
            require(edge and target[scope][:len(history)] == history, "closeout manifest conflict")
            continue
        after += "".join(json.dumps(r) + "\n" for r in history)
        if not edge:
            pending.append(last)
    if after == before:
        return None
    parse_closeouts(after)

    def fence(tx):
        if not pending:
            return
        require(stream_text(src.path, CLOSEOUTS) == original, "identity_changed")
        edge = dict(registry=str(dst.path), transaction=tx)
        text = original + "".join(json.dumps(dict(last, id=uuid.uuid4().hex, at=stamp(), inventory=None,
                                links=dict(last["links"], forward=edge))) + "\n" for last in pending)
        parse_closeouts(text)
        publish_private(src.path.with_name(CLOSEOUTS), text.encode())

    return before, after, fence


def check_discovery(data, roots, sources, stores):
    entries = data["entries"]
    supplied = {(e["lane"], e["repo"], e["path"]) for e in entries}
    for lane, groups in roots.items():
        for repo in groups["repository"]:
            _, registered = inventory(repo)
            for path in registered:
                if path != repo and any(under(path, r) for r in groups["tree"]):
                    require((lane, repo, path) in supplied, f"scope_unverified: {path}")
    for name, source in sources.items():
        store = stores[name]
        claims = set(store.rows) | {tuple(c) for c in store.claims.values()}
        require(claims == {tuple(e["claim"]) for e in entries if e["registry"] == name},
                f"scope_unverified: {name}")
        for key, expected in source["hashes"].items():
            require(digest(stream_text(name, key)) == expected, f"identity_changed: {name} {key}")
        store.check_snapshot()
    for e in entries:
        if e["registry"]:
            log = stores[e["registry"]].log
            if log.records(e["claim"], "context"):
                require(log.binding(e["claim"])[0] == e["generation"], "identity_changed")
            else:
                require(e["generation"] is None and e["owner"] is None, "context_missing")


@contextmanager
def closeout_stores(actor, sources, entries):
    # Follow only explicit descriptors. Reacquire the complete lock set in
    # canonical order when a further edge is discovered.
    names = {actor, *sources}
    while True:
        with ExitStack() as stack:
            stores = {}
            for name in sorted(names):
                store = Registry(name, "closeout", stack)
                lock_registry(store.files[REGISTRY_BASENAME], fcntl.LOCK_EX, name)
                store.load()
                store.log = Log(name)
                require(parse_inherited_roots(stream_text(name, INHERITED_ROOTS_BASENAME)) is not None)
                if name != actor:
                    reject_reservation(store.path)
                stores[name] = store
            queue = [(e["registry"], tuple(e["claim"])) for e in entries if e["claim"]]
            visited = set()
            while queue:
                name, row = queue.pop()
                if (name, row) in visited or name not in stores:
                    continue
                visited.add((name, row))
                edge = stores[name].log.link(row, "source")
                if edge:
                    names.add(edge["target_registry"])
                    queue.append((edge["target_registry"], tuple(edge["target"])))
            if names == stores.keys():
                yield stores
                return


def close_route(stores, entry):
    store, claim = stores[entry["registry"]], entry["claim"]
    route = []
    seen = set()
    while store.path not in seen:
        route.append((store, claim))
        seen.add(store.path)
        edge = store.log.link(claim, "source")
        if not edge:
            return route
        target = stores[edge["target_registry"]]
        if not any(i["transaction"] == edge["transaction"] and i["source"] == claim
                   and i["state"] in CARRIED for i in validate_outcomes(target.transitions)):
            return route  # Only P2 can restage an interrupted edge.
        claim = edge["target"]
        require(target.log.link(claim, "target") == edge
                and target.log.binding(claim)[0] == entry["generation"], "recovery_required")
        store = target
    raise Refused("owner_mismatch: forwarding cycle")


def close_reason(e, roots, sources, stores, actor, seat):
    path, row = e["path"], e["claim"]
    if row is None:
        return "unregistered"
    if row[2] != "worktree":
        return "unsupported_kind"
    if not any(under(path, root) for root in roots[e["lane"]]["tree"]):
        return "outside_scope"
    source = stores[e["registry"]]
    if path in source.chains and source.chains[path][-1]["event"] != "bound":
        return "creation_unbound"
    if not e["owner"] or not e["generation"]:
        return "context_missing"
    route = close_route(stores, e)
    if not any(str(s.path) == e["owner"]["registry"] and claim == e["owner"]["claim"] for s, claim in route):
        return "ownership_conflict"
    current, claim = route[-1]
    name = str(current.path)
    if current is not actor:
        if name not in sources or sources[name]["seat"] != claim[3]:
            return "ownership_conflict"
        if sources[name]["retirement"] != "proven":
            return "retirement_unproven"
    elif claim[3] != seat:
        return "owner_mismatch"
    if current.log.binding(claim)[0] != e["generation"]:
        return "identity_changed"
    return None


def gone_tx(store, claim):
    return next((i["transaction"] for i in validate_outcomes(store.transitions)
                 if i["state"] == "gone" and claim in (i["source"], i["target"])), None)


def resolve_close_entry(e, reason, stores, actor, proof):
    item = dict(registry=e["registry"], claim=e["claim"], transaction=None, outcome=None,
                attempt=None, reason=reason, terminal=False)
    if reason:
        return item
    route = close_route(stores, e)
    current, row = route[-1]
    item.update(registry=str(current.path), claim=row)
    edge = current.log.link(row, "target")
    if edge:
        item["transaction"] = edge["transaction"]
    outcomes = current.log.records(row, "outcome")
    if outcomes:
        last = outcomes[-1]
        item.update(outcome=last["id"], attempt=last["data"]["attempt"], reason=last["data"]["reason"])
    tx = gone_tx(current, row)
    if tuple(row) in current.rows:
        if outcomes and not exists(row[1]):
            item["reason"] = item["reason"] or "recovery_required"
        elif current is not actor or current.log.link(row, "source"):
            item["reason"] = "ownership_conflict"
        elif not exists(row[1]):
            item["reason"] = item["reason"] or "absence_unverified"
        elif (not volume_ok(row[1], e["generation"]["volume"], proof)
              or os.path.realpath(row[1]) != row[1]
              or not same_generation(row, e["generation"], current.chains.get(row[1]))
              or managed_reason(row, current.chains, current.claims)):
            item["reason"] = "identity_changed"
        return item
    verified_terminal = tx and (not outcomes or outcomes[-1]["data"]["state"] == "removed")
    if not verified_terminal:
        item["reason"] = "recovery_required"
        return item
    _, error = verify_removed(row, e["generation"], proof)
    if error:
        item["reason"] = error
        return item
    for old, claim in reversed(route[:-1]):
        if tuple(claim) in old.rows:
            result = transition(old, None, [tuple(claim)], proof)[0]
            old.load()
            if result["state"] != "gone":
                item["reason"] = result["reason"]
                return item
        require(gone_tx(old, claim), "recovery_required")
    item.update(terminal=True, reason=None, transaction=tx)
    return item


def account_closeout(data, roots, sources, stores, actor, seat, proof):
    entries = data["entries"]
    reasons = [close_reason(e, roots, sources, stores, actor, seat) for e in entries]
    groups = {}
    by_path = {}
    for n, e in enumerate(entries):
        if e["claim"]:
            by_path.setdefault(e["path"], []).append(n)
    for indices in by_path.values():
        owners = set()
        for n in indices:
            if not reasons[n]:
                current, row = close_route(stores, entries[n])[-1]
                owners.add((current.path, tuple(row)))
        if len(owners) > 1 or len(indices) > 1 and any(reasons[n] for n in indices):
            for n in indices:
                reasons[n] = "ownership_conflict"
            continue
        if owners:
            path, row = owners.pop()
            source = stores[str(path)]
            if row in source.rows:
                missing = not exists(row[1])
                if missing and source.log.records(row, "outcome"):
                    # P2 absence alone cannot complete an interrupted owner call.
                    continue
                if source is not actor:
                    groups.setdefault(source, {})[row] = indices
                elif missing:
                    transition(source, None, [row], proof)
                    source.load()
    for source in groups:
        observation = sources[str(source.path)]
        for key, expected in observation["hashes"].items():
            require(digest(stream_text(source.path, key)) == expected, "identity_changed")
    for source, batch in groups.items():
        results = transition(source, actor, list(batch), proof, seat, True)
        for store in (source, actor):
            store.load()
            store.log = Log(store.path)
        for result in results:
            if result["state"] not in (*CARRIED, "gone"):
                for n in batch[result["source"]]:
                    reasons[n] = result["reason"]
    return [resolve_close_entry(e, reason, stores, actor, proof) for e, reason in zip(entries, reasons)]


RELEASE = {
    "open_pr": "verify MERGED with final-head coverage",
    "abandonment_missing": "supply explicit abandonment evidence",
    "guard_denied": "director must resolve exact denial without bypass; rebind before retry",
    "use_active": "release named consumers and recheck coverage",
    "use_unknown": "supply complete released-use evidence",
    "volume_unverified": "mount expected volume and verify identity",
    "dirty": "save work then recheck all gates",
    "ownership_conflict": "reconcile conflicting owner claims before takeover",
    "retirement_unproven": "supply fresh generation-specific retirement evidence",
    "creation_unbound": "resolve creation intent and verify original generation",
    "context_missing": "supply verified generation and owner context",
    "unregistered": "establish ownership independently",
    "outside_scope": "obtain verified tree-root coverage",
    "unsupported_kind": "separate artifact retention decision",
}


def render_closeout(store, history, *, select=False):
    last, entries = history[-1], history[0]["inventory"]["entries"]
    links = last["links"]
    print("cleanup_closeout:", last["scope_id"], last["stage"], last["event_id"])
    if links["forward"]:
        print("cleanup_closeout_forward:", json.dumps(links["forward"]))
        return 2
    incomplete = last["stage"] not in ("accounted", "drained") or exists(store.path.with_name(RESERVATION))
    candidates = set()
    for n, e in enumerate(entries):
        item = links["items"][n] if links["items"] else {}
        if item.get("terminal"):
            print("cleanup_closeout_terminal:", json.dumps(item))
            continue
        row = item.get("claim", e["claim"])
        name = item.get("registry", e["registry"])
        reason = item.get("reason", "scope_unverified")
        state, diagnostic = "kept" if reason else "pending", None
        local = row and name == str(store.path) and e["generation"] and store.log.records(row, "context")
        if not local and row and e["generation"]:
            # A transferred snapshot still names its original owner. Only a
            # committed incoming edge can project it onto the current tuple.
            for target in store.rows:
                if target[:3] == tuple(row[:3]):
                    edge = store.log.link(target, "target")
                    if (edge and edge["source"] == row and edge["source_registry"] == name
                            and store.log.binding(target)[0] == e["generation"]
                            and any(t["transaction"] == edge["transaction"] and t["state"] in CARRIED
                                    for t in validate_outcomes(store.transitions))):
                        row, name, local = list(target), str(store.path), True
                    break
        if local:
            outcomes = store.log.records(row, "outcome")
            if outcomes:
                d = outcomes[-1]["data"]
                if d["state"] == "removed" and not reason:
                    reason, state = "recovery_required", "pending"
                    incomplete = True
                elif not reason or reason == d["reason"]:
                    reason, state = d["reason"], d["state"]
                    evidence = d["evidence"]
                    diagnostic = (evidence["execution"] or {}).get("diagnostic") or evidence["guard"]
                if d["event_id"] == last["event_id"] and d["reason"] in (
                        "guard_denied", "guard_unavailable", "git_unknown", "pr_unknown"):
                    incomplete = True
            denied = reason == "guard_denied" and next(
                i["type"] for i in reversed(store.log.records(row)) if i["type"] in ("outcome", "context")
            ) == "outcome"
            if (select and not denied and tuple(row) in store.rows and not store.log.link(row, "source")
                    and (not reason or outcomes and reason == outcomes[-1]["data"]["reason"])
                    and not any(i["data"]["event_id"] == last["event_id"] for i in outcomes)):
                candidates.add(row[1])
        release = RELEASE.get(reason, f"resolve {reason or 'pending owner checks'} and recheck all gates")
        print("cleanup_closeout_remaining:", json.dumps(dict(source=e, owner_registry=name, claim=row,
              resolver=row[3] if local and reason not in CONFLICTS else "director", state=state,
              reason=reason, diagnostic=diagnostic, release_condition=release, next_event="explicit lifecycle",
              report_only=reason in ("unsupported_kind", "unregistered"))))
    if incomplete:
        print("NEEDS-DIRECTOR")
        return 2
    for path in sorted(candidates, key=lambda p: (-p.count("/"), p)):
        print("cleanup_closeout_candidate:", path)
    return int(last["stage"] != "drained")


def check_closeout_selection(store, event, row, scopes=None):
    if scopes is None:
        scopes = read_closeouts(store)
    active = [h for h in scopes.values() if any(i["event_id"] == event for i in h)]
    if not active:
        return False
    for history in active:
        last = history[-1]
        if last["event_id"] != event or last["stage"] != "accounted" or last["links"]["forward"]:
            continue
        coverage = history[0]["inventory"]["coverage"]
        for e, item in zip(history[0]["inventory"]["entries"], last["links"]["items"]):
            if (item["registry"] == str(store.path) and item["claim"] == list(row)
                    and not item["terminal"] and e["generation"] == store.log.binding(row)[0]
                    and any(c["lane"] == e["lane"] and c["kind"] == "tree" and under(row[1], c["root"])
                            and os.path.realpath(c["root"]) == c["root"] and os.path.isdir(c["root"])
                            and mounted_id(c["volume"]["root"]) == c["volume"]["id"] for c in coverage)
                    and (not item["reason"] or item["outcome"] and any(
                        i["id"] == item["outcome"] and i["data"]["reason"] == item["reason"]
                        for i in store.log.records(row, "outcome")))):
                return True
    raise Refused("scope_unverified")


def closeout_retries(store, event, row, owner):
    scopes = read_closeouts(store)
    if owner:
        for history in scopes.values():
            if not history[-1]["links"]["forward"] and history[-1]["stage"] != "drained":
                render_closeout(store, history)
    return check_closeout_selection(store, event, row, scopes)


def closeout(args):
    name, event = canonical(args.registry), label(args.event_id)
    require(owner_identity(name, label(args.seat)) and os.path.realpath(name) == name
            and Path(name).parts[-2:] == ("watch-" + args.seat, REGISTRY_BASENAME), "owner_mismatch")
    if args.report:
        with ExitStack() as stack:
            actor = Registry(name, "closeout", stack, readonly=True)
            lock_registry(actor.files[REGISTRY_BASENAME], fcntl.LOCK_SH, name)
            actor.load(readonly=True)
            actor.log = Log(name)
            histories = [h for h in read_closeouts(actor).values() if any(i["event_id"] == event for i in h)]
            require(histories, "scope_unverified")
            return max(render_closeout(actor, h) for h in histories)
    data = private_json(args.input)
    roots, sources = check_close_input(data)
    obs = data["observations"]
    require(obs["event_id"] == event, "event identity_changed")
    proof = volume_manifest(obs["volume_proof"])
    require(set(proof) == {c["volume"]["root"] for c in data["coverage"]}, "scope_unverified")
    with closeout_stores(name, sources, data["entries"]) as stores:
        actor = stores[name]
        history = read_closeouts(actor).get(data["scope_id"])
        if history:
            original = history[0]["inventory"]["observations"]["sources"]
            require({s["registry"]: (s["identity"], s["seat"]) for s in original} ==
                    {k: (s["identity"], s["seat"]) for k, s in sources.items()}, "identity_changed")
            sealed = history[0]["inventory"]
            require(sealed["manifest_hash"] == data["manifest_hash"], "manifest identity_changed")
            require(sealed["coverage"] == data["coverage"] and sealed["entries"] == data["entries"]
                    and not history[-1]["links"]["forward"], "identity_changed")
            if history[-1]["stage"] == "drained":
                return render_closeout(actor, history)
            require(history[-1]["event_id"] == event or not any(r["event_id"] == event for r in history),
                    "stale closeout event")
            # A sealed inventory is not a fresh retirement observation. Keep
            # stale takeovers named; committed forward links need no takeover.
            unresolved = {i["registry"] for i in history[-1]["links"]["items"]
                          if not i["terminal"] and i["reason"] in CONFLICTS}
            for prior in original:
                key = prior["registry"]
                source = sources[key]
                if (source["retirement"] == "proven" and source["evidence"] == prior["evidence"]
                        and (prior["retirement"] != "proven" or key in unresolved
                             or event != sealed["observations"]["event_id"])):
                    sources[key] = dict(source, retirement="unknown")
        for root in data["coverage"]:
            path = root["root"]
            require(volume_ok(path, root["volume"], proof) and os.path.realpath(path) == path
                    and directory_id(path)[0] == directory_id(root["volume"]["root"])[0],
                    f"volume_unverified: {path}")
        for path, source in sources.items():
            require(file_identity(path, regular=True) == source["identity"], f"identity_changed: {path}")
        if not history:
            reject_reservation(actor.path)
            check_discovery(data, roots, sources, stores)
            require(private_json(args.input) == data and volume_manifest(obs["volume_proof"]) == proof,
                    "identity_changed")
            history = [checkpoint(actor, data, event, "inventoried", [])]
        if exists(actor.path.with_name(RESERVATION)):
            recover_attempt(actor, proof)
            reject_reservation(actor.path)
            actor.load()
            actor.log = Log(name)
        items = account_closeout(data, roots, sources, stores, actor, args.seat, proof)
        stage = "drained" if all(i["terminal"] for i in items) else "accounted"
        last = history[-1]
        if last["stage"] != stage or last["links"]["items"] != items or last["event_id"] != event:
            history.append(checkpoint(actor, data, event, "progress", items))
            history.append(checkpoint(actor, data, event, stage, items))
        return render_closeout(actor, history, select=True)


METADATA = {"closeout": closeout, "record-context": record_context, "lifecycle": lifecycle,
            "prepare-remove": prepare_remove, "finish-remove": finish_remove}


def parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    inventory = commands.add_parser("report", help="read-only lane inventory")
    inventory.add_argument("--root", type=Path, action="append",
                           help="scan this lane instead of both work/*-lane sets (repeatable)")
    for verb in ("create", "verify-registration", "validate-state"):
        command = commands.add_parser(verb, allow_abbrev=False)
        command.add_argument("--registry", required=True)
        if verb != "validate-state":
            for option in ("repo", "path", "seat", "row"):
                command.add_argument("--" + option, required=True)
        if verb == "create":
            command.add_argument("--branch", required=True)
            command.add_argument("--new-branch")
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
    for verb, options in (
        ("closeout", "registry seat event-id"),
        ("record-context", "registry seat path input"),
        ("lifecycle", "owner-file event-id"),
        ("prepare-remove", "registry seat path event-id volume-proof"),
        ("finish-remove", "registry seat attempt result volume-proof"),
    ):
        command = commands.add_parser(verb, allow_abbrev=False)
        for option in options.split():
            command.add_argument("--" + option, required=True)
        if verb == "closeout":
            mode = command.add_mutually_exclusive_group(required=True)
            mode.add_argument("--input")
            mode.add_argument("--report", action="store_true")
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
        if args.command in ("create", "verify-registration", "validate-state"):
            return registration_command(args)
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
        if args.command == "plan":
            return plan(args)
        raise Refused("unknown command")
    except (ValueError, OSError, ProbeFailed, subprocess.SubprocessError,
            ExpatError, plistlib.InvalidFileException) as exc:
        print(f"worktree-sweep: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
