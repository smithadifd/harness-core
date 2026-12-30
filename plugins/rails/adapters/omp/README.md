# Optional deny-only OMP destructive-command adapter

Available source, not activated protection. Installing the `rails` Claude
plugin copies this module with the plugin's folder and does not load it. Opt-in
activation is the next section. `../omp.json` and
the two historical hook copies remain inert and unchanged; this is a separate
adapter, not a compatibility claim for those copies.

## Opt-in activation

These lines make this module the hook of a review or blind lane started by the
lane launcher, `lane-launch.sh`. This repository ships neither the launcher nor
a second-family engine.

### Prerequisites

- `rails` installed from tag `v0.3.11` or later, the first to hold the adapter.
- A second-family engine declaration at
  `${XDG_CONFIG_HOME:-$HOME/.config}/harness-core/second-family-engine.json`
  (a relative `XDG_CONFIG_HOME` is ignored). The launcher verifies it before
  the guard check; with none it refuses `lane_engine_unconfigured`, exit 2.
- `codex` on `PATH`. The launcher also looks for it before the guard check and
  refuses `lane_launch_codex_missing`, exit 69, without it.
- `omp` on `PATH`: the lane is an `omp -p` run inside `codex sandbox`. The
  guard check does not need it, so a `--dry-run` passes without it.
- Node 22 or later, the adapter's target (see Startup below). The launcher does
  not check for Node.

### Find the installed rails root

```sh
claude plugin list --json
```

The rails plugin root is the `installPath` value of the entry whose `id` is
`rails@harness-core`. The folder is named by the plugin version, so read it
again after an update.

### Set the hook

Set this in the shell that launches the lane. The placeholder is an absolute
path:

```
export ROLL_HOOK=<rails plugin root>/adapters/omp/destructive-command-guard.mjs
```

The lane launcher reads `ROLL_HOOK` into its hook path. When `ROLL_HOOK` is
unset or empty, that path is
`$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs`. A review lane
and a blind lane pass the path as `--hook`. If the path is not a regular file,
that launch writes `lane_launch_review_guard_missing` to stderr and exits 2. A
build lane does not pass `--hook` and does not check the path. A relative
`ROLL_HOOK` is refused earlier, as `lane_engine_request_invalid`.

That file test is all the launcher does with the module. It does not open or
load it, so an empty file at the path passes. A launch that passes the guard
check therefore does not show that the module loads in OMP or blocks a command.
Neither has been shown by a run in OMP.

To check the setting without starting a lane, add `--dry-run` to the launch
command. It runs the engine, `codex` and guard file checks, and the command it
prints carries `--hook` with the path.

The adapter loads the guard script from the hooks folder two levels above
this file (`../../hooks/destructive-command-guard.sh`). Keep the rails folder
layout.

### Remove

```sh
unset ROLL_HOOK
```

The hook path goes back to the default above. A review or blind lane then
refuses `lane_launch_review_guard_missing` unless a regular file is there, and
passes that file if one is.

## Pinned two-file install

For a standalone copy, resolve a trusted harness-core release to its full
commit ID (`<provider-commit>`). Pin that ID and both rows of the
[install manifest](PROVENANCE.md#install-manifest) from the same commit.
Use a fresh directory under a root you control:

```text
<root>/<provider-commit>/plugins/rails/
  hooks/destructive-command-guard.sh             0755
  adapters/omp/destructive-command-guard.mjs     0644
```

Copy the two blobs from that commit at their repository-relative paths.
Set the installed modes explicitly: Git stores both files as 100644.
Before importing the module, verify both regular files, their modes and
their SHA-256 values against the pin. Reject the entire install on any
difference. If interrupted, start in a fresh directory; do not update a
live pair in place or allow concurrent writers.

Copying does not activate the guard. Import alone does not check the shell
file: the first guarded Bash call resolves it relative to the module.
The adapter checks the shell digest, not its execute bit or the module's
own digest. `test_omp_guard_install_layout.py` checks the installed pair
and exercises that lookup from outside the install.

### Offline release verifier

The release also carries `adapters/omp/verify_release.py` and
`adapters/omp/release-manifest.json`. Copy them from the same approved commit
to the same relative paths, each mode 0644. The JSON manifest has exactly
`version: 1` and `artifacts`, with exactly `module` and `policy`; each entry
has exactly `path`, `mode` and lowercase SHA-256 `sha256`. Paths and modes are
the literal values in the install table. Both payload source blobs remain
Git 100644; the installed policy is intentionally 0755.

An independently approved, root-owned regular authority file at
`/Library/Application Support/harness-core/guard-release.json` has exactly:

```json
{
  "schema": "guard-release/v1",
  "provider_commit": "<40 lowercase hex>",
  "manifest_sha256": "<64 lowercase hex>",
  "verifier_sha256": "<64 lowercase hex>",
  "source_root": "<canonical absolute local repository directory>",
  "install_root": "<canonical absolute directory ending in provider_commit>"
}
```

This is a separate contract; it changes neither `toolkit.commit` nor
`installation.json`. No file here provisions that authority. Its file and
ancestors must be root-owned, non-symlinked and not writable by group, world
or the effective caller. Extended ACLs and unavailable ACL inspection refuse.
Run as a non-root caller; root has write access and is refused.

```text
python3 -I <install_root>/plugins/rails/adapters/omp/verify_release.py
```

No arguments or environment-selected authority are accepted. Both documents
are strict UTF-8 objects of at most 16 KiB: no BOM, duplicate decoded keys at
any depth, unknown/missing keys, nonfinite numbers, trailing values or wrong
types. Key order and JSON whitespace are immaterial; version is an integer,
not a boolean or float. Roots have no symlinks, empty, dot or parent
components, or trailing slash.

The verifier stably reads authority first, checks its own digest, rehashes
raw local commit/tree/blob objects, binds verifier and manifest to those
objects and the authority, validates the authenticated manifest, then checks
installed bytes and exact modes with non-following descriptors. Inherited
Git selectors, replacement objects, global/system configuration and lazy
fetch are disabled; reads have ten-second deadlines, with a 1 MiB commit
and 16 MiB tree/blob limit. Local objects are evidence, not authority.
Authority and opened metadata are rechecked before success. No success is
cached, no network or payload execution occurs, and nothing is repaired.

Success is exit 0 and stdout `guard_release_verified` followed by LF:
installation consistency only, **not launch readiness**. Refusals are exit 2,
empty stdout, and exactly one fixed stderr name followed by LF; the first
failing stage wins:

| Name | Stage |
|---|---|
| `guard_release_request_invalid` | arguments |
| `guard_release_anchor_unverified` | authority grammar, metadata, ACL or stability |
| `guard_release_verifier_unverified` | verifier identity |
| `guard_release_object_unverified` | local object provenance or authority/blob digest binding |
| `guard_release_manifest_invalid` | authenticated manifest grammar |
| `guard_release_install_invalid` | installed structure, modes or stability |
| `guard_release_artifact_drift` | installed module or policy bytes |
| `guard_release_internal_error` | unexpected failure, without traceback |

Self-checks cannot authenticate code already executing. A later independently
trusted consumer must authenticate and dispatch the **same verifier buffer
before execution**. This release adds no consumer, admission claim, activation
or protection against replacement after the check. Offline tests cannot prove
owner approval, real authority/ACL provisioning, public Release visibility,
actual OMP loading/composition/startup or post-check replacement immunity.
The verifier only reads: interruption has no durable step to resume, reruns
read all inputs again, and concurrent writers cause refusal when observed.
Keep releases immutable; post-check races remain outside this proof.

## Contract

The default export registers a `tool_call` callback. Only exact lowercase
`bash` is judged. Well-shaped other tools return `undefined` before Bash-only
fields are read. Malformed events and callback faults block. Import and
registration failures remain visible to the consumer, outside callback coverage.

The callback snapshots required fields, physically resolves the process cwd
on each call, validates optional `input.cwd`, and checks other enumerable
cwd-like metadata against the session directory. Input cwd is printable ASCII,
absolute, 1–1024 bytes, not all slashes and without dot or dot-dot segments;
symlink aliases and doubled or trailing slashes resolve natively. Other judged
directories do not turn a non-denial into explicit permission. Commands remain
inert data, including empty strings and controls, for the existing policy.

Only the module-relative `../../hooks/destructive-command-guard.sh` is used.
Each guarded call requires a readable regular final entry, never a symlink,
with the [pinned digest](PROVENANCE.md). No successful identity is cached.
Missing or unreadable files block `dependency_missing`; nonregular entries and
digest mismatches block `dependency_incompatible`. There is no alternate engine,
configuration override, home lookup or PATH fallback. Keep the rails layout.

The adapter invokes `/bin/bash --noprofile --norc -p` with the
policy and `--policy`; it does not require the execute bit. Inherited
environment is preserved, including registry
and repository selectors. The stdin object contains exactly `command` and
physical judged `cwd`; the child starts in the physical process directory.
Reviewed command text is never executed by the adapter.

## Verdict grammar and failures

Engine stdout is one ASCII object line, optionally followed by one LF, with
horizontal whitespace permitted around punctuation. Exactly two literal,
unescaped keys, `decision` and `reason`, occur once each, in either order.
Values are unescaped; reasons match `[a-z_]{1,64}`. One longer form is read: a
`deny` for `unsafe_worktree_remove` may add `detail`, the name of the check
that refused the removal, from the closed list in the module's `CHECKS` table.
Its keys stand in the policy's own order: `decision`, `reason`, `detail`. An
unknown name, a `detail` on any other verdict, any other key (a `path`
included), duplicate keys, multiple values, multiline output, CR, NUL, escapes,
unknown decisions and missing fields block `engine_output_invalid`.

| Engine result | Callback |
|---|---|
| `no_opinion/accepted`, empty stderr | `undefined` |
| `no_opinion/not_explicit_operation`, empty stderr | `undefined` |
| `no_opinion/accepted`, any stderr | block `engine_stderr_on_accept` |
| `no_opinion/not_explicit_operation`, any stderr | block `engine_failed` |
| `deny` with a valid reason | block with that code; bounded stderr is not echoed |
| `deny/unsafe_worktree_remove` with a valid `detail` | block with that code, its hint, then `Refused by check <name>: <sentence>.` |
| `allow`, unknown reason pairing or malformed framing | block `engine_output_invalid` |

A block is exactly `{block:true,reason:<fixed template with validated code and
fixed hint>}`, with the failed check's fixed sentence after the hint when the
policy named one. Unknown valid denial codes receive a generic hint. No command,
ID, cwd, stderr, caught message or stack is included in the outward reason.
`undefined` means no objection, not permission or proof that another guard ran.
The adapter never returns explicit allow or `block:false`.

Each child stream is capped at 16384 bytes before decoding. Overflow blocks
`engine_output_invalid`; spawn, pipe, stream, nonzero exit (including 124) and
signal faults block `engine_failed`. The launch deadline is 8000 ms, including
partial-output hangs, and blocks `engine_timeout`. Direct exit kills the
process group before waiting for EOF. Every completion/fault destroys streams,
cancels timers and kills the group, with at most 100 ms reap/drain grace.
ESRCH is normal; other kill errors change a non-denial to
`engine_cleanup_failed` but preserve an existing denial or fault. Late events
cannot settle or append twice.

## Logging and residuals

- **Logging:** attended denials only, never raw capture;
  `CLAUDE_SEAT_UNATTENDED=1` disables appends. With `SEAT_SCRATCH` an existing
  absolute directory, `guard.log` there records exactly timestamp, deny event,
  code, class, cwd and word, in that order. Otherwise the default log,
  `harness-rails/guard-denials.jsonl` below an absolute `XDG_STATE_HOME`, else
  below `.local/state` in an absolute `HOME`, records exactly timestamp, code,
  word and session; `RAILS_GUARD_LOG` set to exactly `off` disables it. In
  either log, a refused worktree removal whose failed check the policy named
  adds that name as a last field, `detail`. The shell adapter's
  `hidden_separator` lines may also end with `chain_read`, `yes` or `no`; this
  adapter never computes it, so its lines never hold that field. The
  session is always empty here: an OMP tool call names none. The default log's
  writer is the shell adapter's own program, with its checks (a private folder
  and file owned by the effective uid, one link, no symlink at either), its
  1 MiB limit with one older file, and its lock; it reads the environment at
  each append. The word is the basename of the command's first
  complete unquoted literal word (`[A-Za-z0-9_./+-]` ended by a space, tab,
  LF, `;`, `&` or `|`, read from at most the first 4096 characters), 1–128
  characters starting with `[A-Za-z0-9_]`, or `<unrecorded>` for anything else:
  a quoted, escaped, assigned, redirected or reserved head, a non-ASCII or
  other character, or a block before the command is read. It is the outer
  word, never a later argument: `env A=x rm` records `env`. The word comes from
  the one command snapshot the policy judges; the writer refuses any other
  value. Older records in `guard.log` may lack the field. Cwd is identifying
  local write authority. Absolute Perl runs with an
  empty environment, no-follow/nonblocking regular-file open and new-file
  mode 0600. After opening, the descriptor must have exactly one link and be
  owned by the effective uid; otherwise no append occurs. Existing modes of
  `guard.log` persist. Internal 0.45/0.5-second bounds and a 500-ms caller/group bound limit
  the writer. Writer faults never change a denial; parent symlinks and
  filesystem races remain.
- **Cleanup:** only the existing public policy decides. Removed merged/pushed
  cleanup and lane-symlink routes are not restored. Registries remain dormant
  unless inherited environment arms them; account removal-root policy is
  unchanged.
- **Network:** no network operations are added. This is not a network sandbox;
  configuration and trusted executables remain trust boundaries.
- **Tool lookup:** Bash and Perl are absolute; the existing policy uses its
  fixed roots and dependency denials. Account-writable trusted roots remain
  trusted. Missing prerequisites fail, with no install or private fallback.
- **Coverage:** listed shell/eval carriers beside removal deny without their
  bodies being interpreted. Arbitrary scripts, interpreters, aliases, unlisted
  wrappers, other deleters and independent eval tools remain outside coverage.
  This is not historical source-policy parity.
- **Races/bounds:** cwd and payload can change after checks. The engine digest
  check at adapter line 340 precedes Bash reopening its pathname at line 400;
  a replacement between hash and run can execute unchecked bytes. No fd-bound
  engine execution or control over OMP's eventual spawn is provided. New
  sessions/groups can escape group kills; the policy has a separate cleanup
  bound. Synchronous I/O, uninterruptible processes, event-loop stalls and host
  death prevent a universal callback deadline. Eight seconds bounds the child
  runner only.
- **Startup:** target POSIX macOS/Linux, Node >= 22 with VM modules and rails
  prerequisites. The consumer must separately prove actual OMP callback and
  composition semantics, module loading, registration and fail-closed startup
  before admission. Callback tests are not installed-host evidence.

## Focused evidence

The two pytest nodes in `../../tests/test_omp_destructive_guard.py` run callback
VM cases and normally imported relocated-package cases. Both enforce
`Node >= 22 required` and `Node VM modules required` with separate bounded
probes; newer Node majors are not rejected. Missing prerequisites never skip.
VM tests replace built-ins, not production policy paths or admission checks.

Package evidence exports only `plugins/rails` and `LICENSE` at the wrapper's
own resolved HEAD. A pre-export lstat/byte comparison of adapter, engine,
verifier and manifest against that immutable commit refuses
`package_candidate_uncommitted` with the repository-relative path, including
failed HEAD/blob lookup. The report binds the commit and all four SHA-256
values; all four exported blobs must match.
Working-tree callback evidence is labelled separately. Uncommitted mutations
cannot count as package evidence.

Relocation uses minimal credential-free environments, known inert input text,
and a real fixture linked worktree for the armed-registry case. It does not
claim filesystem isolation, network confinement, or installed OMP support.
Tests never execute the reviewed removal strings or read account removal roots.
The retained core guard suites own broader policy behavior in disposable CI.

Policy updates must update the digest binding and evidence together; see
[provenance and the adaptation map](PROVENANCE.md). Concurrent edits require
rechecking final bytes. A stopped callback has no durable permission state to
resume; rerunning judges live inputs again. Audit records are independent
append-only best effort, not exactly-once across separate callback invocations.
The package owner controls parent directories; editing both module and policy
can replace the binding. No caller switch, remote write or branch deletion is
part of these artifacts.
