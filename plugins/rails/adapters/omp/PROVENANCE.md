# Public source binding

Public repository: harness-core.
Baseline commit: `9ef04d8ea87892f9ba204575d73b3f0cdcbd4b30`.
Paths in the source table are repository-relative; both source files have
Git mode 100644. Installed modes are listed in the [install manifest](#install-manifest).

| Artifact | Path | Blob at baseline | SHA-256 |
|---|---|---|---|
| Existing policy engine | `plugins/rails/hooks/destructive-command-guard.sh` | `15fd50ed628b3e078ea5e9a58b8fe04f678b2ea6` | `78555c7c88025fe2a59df4bd079259dbabcd979aff9b5fcc24334aa87f5d5bfd` |
| Historical adapter source | `plugins/rails/hooks/destructive-command-guard.omp-hook.mjs` | `b77276352e7a07aed2951ab29eefcb85d36cd57d` | `e5da5dae3904d2f03029cd068f2349a0c2d26b61ec12c8f91be24298a68a90cb` |
| Resulting optional adapter | `plugins/rails/adapters/omp/destructive-command-guard.mjs` | resulting implementation, not a baseline blob | `d3cb93fe847bc702b07c9cb563054e1f6cb9521daa36d5973eed9180370eb794` |
| Pinned policy engine | `plugins/rails/hooks/destructive-command-guard.sh` | `168053cfdbe1c9c995b7eefd6d563a775305a145` | `1db862a4c13c6da9730a5244e1c5a494a96ae38b884c975f9a667f4aad9a1a38` |

The adapter pins the engine named in the pinned policy engine row; the
existing policy engine row records the engine at the baseline. The engine
moved eight times since the baseline: a registered cleanup removal's `-C`
operand may now reach the registered repository through a link or an unquoted
leading `~/`; its persistent guard log records the denied command's outer
word; a denial with no `SEAT_SCRATCH` folder now leaves a line in a default
log; while the cleanup registry is armed, a refused worktree removal names
the check that failed; a registered cleanup removal now accepts a few more
kinds of rebuildable ignored file; a command that is, as a whole, one plain
read from a fixed list now gets no opinion where a quoted separator denied it;
a command that holds a `${ }` or `$[ ]`
expansion with a quote, a blank or a separator in its text, or a `$'...'` string
with an escaped `'`, is judged again with each of those read whole; and the
log line of a `hidden_separator` denial now says, in `chain_read`, whether the
command is a chain of plain reads.
The second, third and eighth are logging only: no verdict,
reason, exit status or message changed. The fourth changes no decision or
reason code; it adds `detail` to that one verdict, a sentence to
its message and the name to its log line. The fifth turns some refusals of that
one removal into acceptances and rewords two of its sentences. The sixth turns
some `hidden_separator` denials into silence and changes no other code or text.
The seventh only adds denials, with the existing reason codes.
The optional adapter's own audit
record gained the same word, the same default log and the same name, and its
verdict grammar the same key, in the same changes, and its copy of the two
sentences moved with the fifth, so the resulting optional adapter row moved with them.
With the eighth its copy of the default log's writer takes the new field, which
it never passes, so its own lines did not change.

The historical adapter is a public source locator, not a second engine or a
claim of byte identity. Its row above records the historical copy at the
baseline; the copy has since moved twice: to the paired private source revision
that adds the same guard log word, then, ahead of that source, to read and
print the failed check of a refused worktree removal, two of whose sentences
were later reworded. `adapters/omp.json` pins
its current bytes. The optional adapter invokes only the existing public shell policy. LICENSE at the repository
root applies. The adapter, documentation and tests are repository-only,
registered in VENDORING.md; none is a vendored core file.

## Adaptation map

Line references below identify the historical adapter at the baseline.

| Source lines | Optional adapter |
|---|---|
| 1–46 | Deny-only coverage, explicit startup boundary and race limits; no raw capture or activation claim |
| 48–78 | One module-relative regular engine file, live SHA-256 admission on every guarded call; eight-second child budget |
| 79–120, 134–164 | No allow reason or fork-warning exception; fixed safe hints and generic unknown-code hint; current rm-root and cleanup log classes |
| 175–286 | Bounded Perl audit, denials only, to `SEAT_SCRATCH` or else to the default log, whose writer is the shell adapter's program; the `SEAT_SCRATCH` record adds the outer command word or `<unrecorded>`, derived the same way as the shell adapter; append only through a single-link regular descriptor owned by the effective uid; existing modes preserved |
| 299–349 | Explicit process-group cleanup outcomes and cycle-safe physical cwd metadata validation |
| 369–400 | Exact lowercase Bash classification, required-field snapshots and strict optional input-cwd grammar |
| 407–470 | Async bounded streams and group cleanup; privileged absolute Bash reads mode-0644 policy; anchored literal two-key verdict grammar, and one longer form for a refused worktree removal that names its failed check |
| 472–540 | Callback returns undefined or block only; no explicit-allow cwd branch, public configuration override or helper exports |

The only public export is the default registration factory. Tests inject Node
built-ins in an isolated VM; normally imported package cases use the actual
engine and module-relative layout. No production test switches or alternate
policy paths are provided.

## Updating the binding

Engine identity is checked from current bytes on every call, not a cached
success or a revision label. An engine update requires an intentional adapter
pin update, provenance update and fresh callback/package evidence. Recompute
SHA-256 from the final module bytes; this document is not part of its digest.
An intentional change to the historical copies follows their separate paired
update rule in the [index](../README.md).

Package exports bind the wrapper's own resolved commit and compare both working
files with immutable blobs before archiving. Failed resolution, nonregular
lstat entries and byte differences refuse by name rather than mixing sources.
The result report records commit and exported adapter hash. Concurrent changes
after comparison can race the working tree, but cannot alter the already
resolved archive commit. A rerun resolves and checks again; no mutable marker
proves the export. Digest binding is not signature verification and does not
protect against editing both payload and pin or replacing parent directories.

[Contract and limits](README.md) distinguish availability from activation,
callback coverage from startup admission, and package behavior from confinement.

The machine-readable `release-manifest.json` contains exactly the two payload
rows below, including installed modes; it contains no commit or verifier
self-reference. `verify_release.py` and the manifest are additional installed
regular files at their repository-relative paths, both mode 0644. Their hashes
come from the independently approved authority, not this table. Package export
checks also bind these two files to the resolved commit.

## Install manifest

| Installed path relative to `<root>/<provider-commit>/` | Mode | SHA-256 |
|---|---|---|
| `plugins/rails/hooks/destructive-command-guard.sh` | `0755` | `1db862a4c13c6da9730a5244e1c5a494a96ae38b884c975f9a667f4aad9a1a38` |
| `plugins/rails/adapters/omp/destructive-command-guard.mjs` | `0644` | `d3cb93fe847bc702b07c9cb563054e1f6cb9521daa36d5973eed9180370eb794` |
