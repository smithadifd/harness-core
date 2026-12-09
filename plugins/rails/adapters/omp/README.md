# Optional deny-only OMP destructive-command adapter

Available source, not activated protection. The Claude plugin does not install
this module. Opt-in activation is the next section. `../omp.json` and
the two historical hook copies remain inert and unchanged; this is a separate
adapter, not a compatibility claim for those copies.

## Opt-in activation

With `rails` installed at a tag that holds the adapter, set this before
launching a lane. The placeholder is an absolute path:

```
export ROLL_HOOK=<rails plugin root>/adapters/omp/destructive-command-guard.mjs
```

The lane launcher reads `ROLL_HOOK` into its hook path. When `ROLL_HOOK` is
unset or empty, that path is
`$HOME/.claude/hooks/destructive-command-guard.omp-hook.mjs`. A review lane
and a blind lane pass the path as `--hook`. If the path is not a regular file,
that launch writes `lane_launch_review_guard_missing` to stderr and exits 2. A
build lane does not pass `--hook` and does not check the path.

The adapter loads the guard script from the hooks folder two levels above
this file (`../../hooks/destructive-command-guard.sh`). Keep the rails folder
layout.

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

The adapter invokes `/bin/bash --noprofile --norc -p` with the non-executable
policy and `--policy`. Inherited environment is preserved, including registry
and repository selectors. The stdin object contains exactly `command` and
physical judged `cwd`; the child starts in the physical process directory.
Reviewed command text is never executed by the adapter.

## Verdict grammar and failures

Engine stdout is one ASCII object line, optionally followed by one LF, with
horizontal whitespace permitted around punctuation. Exactly two literal,
unescaped keys, `decision` and `reason`, occur once each, in either order.
Values are unescaped; reasons match `[a-z_]{1,64}`. Extra keys, duplicate keys,
multiple values, multiline output, CR, NUL, escapes, unknown decisions and
missing fields block `engine_output_invalid`.

| Engine result | Callback |
|---|---|
| `no_opinion/accepted`, empty stderr | `undefined` |
| `no_opinion/not_explicit_operation`, empty stderr | `undefined` |
| `no_opinion/accepted`, any stderr | block `engine_stderr_on_accept` |
| `no_opinion/not_explicit_operation`, any stderr | block `engine_failed` |
| `deny` with a valid reason | block with that code; bounded stderr is not echoed |
| `allow`, unknown reason pairing or malformed framing | block `engine_output_invalid` |

A block is exactly `{block:true,reason:<fixed template with validated code and
fixed hint>}`. Unknown valid denial codes receive a generic hint. No command,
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

- **Logging:** attended denials only, with an existing absolute `SEAT_SCRATCH`
  directory; `CLAUDE_SEAT_UNATTENDED=1` disables appends. No home fallback or raw
  capture. `guard.log` records exactly timestamp, deny event, code, class and
  cwd. Cwd is identifying local write authority. Absolute Perl runs with an
  empty environment, no-follow/nonblocking regular-file open and new-file
  mode 0600. After opening, the descriptor must have exactly one link and be
  owned by the effective uid; otherwise no append occurs. Existing modes
  persist. Internal 0.45/0.5-second bounds and a 500-ms caller/group bound limit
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
  check at adapter line 198 precedes Bash reopening its pathname at line 246;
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
own resolved HEAD. A pre-export lstat/byte comparison of adapter and engine
against that immutable commit refuses `package_candidate_uncommitted` with the
repository-relative path, including failed HEAD/blob lookup. The report binds
the commit and adapter/engine SHA-256 values; exported adapter bytes must match.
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
