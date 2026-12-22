# Public source binding

Public repository: harness-core.
Baseline commit: `9ef04d8ea87892f9ba204575d73b3f0cdcbd4b30`.
Paths in the source table are repository-relative; both source files have
Git mode 100644. Installed modes are listed in the [install manifest](#install-manifest).

| Artifact | Path | Blob at baseline | SHA-256 |
|---|---|---|---|
| Existing policy engine | `plugins/rails/hooks/destructive-command-guard.sh` | `15fd50ed628b3e078ea5e9a58b8fe04f678b2ea6` | `78555c7c88025fe2a59df4bd079259dbabcd979aff9b5fcc24334aa87f5d5bfd` |
| Historical adapter source | `plugins/rails/hooks/destructive-command-guard.omp-hook.mjs` | `b77276352e7a07aed2951ab29eefcb85d36cd57d` | `e5da5dae3904d2f03029cd068f2349a0c2d26b61ec12c8f91be24298a68a90cb` |
| Resulting optional adapter | `plugins/rails/adapters/omp/destructive-command-guard.mjs` | resulting implementation, not a baseline blob | `ffc3eaa60e6a77542676d74920b5fe6d634be25216994782115263bd0d8678cc` |
| Pinned policy engine | `plugins/rails/hooks/destructive-command-guard.sh` | `ab6e0ac4fbe2e7b6d375ff83fd61d7fad52d7159` | `5a2be2edf0b39608ed6993432a8ab4a79bf6985df3ee6be6315d1056e74e6c25` |

The adapter pins the engine named in the pinned policy engine row; the
existing policy engine row records the engine at the baseline. The engine
moved twice since the baseline: a registered cleanup removal's `-C` operand
may now reach the registered repository through a link or an unquoted
leading `~/`; and its persistent guard log records the denied command's outer
word (logging only: no verdict, reason, exit status or message changed). The
optional adapter's own audit record gained the same word in the same change,
so the resulting optional adapter row moved with it.

The historical adapter is a public source locator, not a second engine or a
claim of byte identity. Its row above records the historical copy at the
baseline; the copy has since moved once, to the paired private source revision
that adds the same guard log word, and `adapters/omp.json` pins its current
bytes. The optional adapter invokes only the existing public shell policy. LICENSE at the repository
root applies. The adapter, documentation and tests are repository-only,
registered in VENDORING.md; none is a vendored core file.

## Adaptation map

Line references below identify the historical adapter at the baseline.

| Source lines | Optional adapter |
|---|---|
| 1–46 | Deny-only coverage, explicit startup boundary and race limits; no raw capture or activation claim |
| 48–78 | One module-relative regular engine file, live SHA-256 admission on every guarded call; eight-second child budget |
| 79–120, 134–164 | No allow reason or fork-warning exception; fixed safe hints and generic unknown-code hint; current rm-root and cleanup log classes |
| 175–286 | Armed-only bounded Perl audit, denials only, no home fallback; the record adds the outer command word or `<unrecorded>`, derived the same way as the shell adapter; append only through a single-link regular descriptor owned by the effective uid; existing modes preserved |
| 299–349 | Explicit process-group cleanup outcomes and cycle-safe physical cwd metadata validation |
| 369–400 | Exact lowercase Bash classification, required-field snapshots and strict optional input-cwd grammar |
| 407–470 | Async bounded streams and group cleanup; privileged absolute Bash reads mode-0644 policy; anchored literal two-key verdict grammar |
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
| `plugins/rails/hooks/destructive-command-guard.sh` | `0755` | `5a2be2edf0b39608ed6993432a8ab4a79bf6985df3ee6be6315d1056e74e6c25` |
| `plugins/rails/adapters/omp/destructive-command-guard.mjs` | `0644` | `ffc3eaa60e6a77542676d74920b5fe6d634be25216994782115263bd0d8678cc` |
