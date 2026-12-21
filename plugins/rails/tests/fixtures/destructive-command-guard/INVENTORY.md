# Command-position inventory (B0)

No hook or policy change. This inventory proves evidence discrimination and
compatibility observations, not reader correctness or restored regressions.

## Authored grammar

`command-position.jsonl` is UTF-8, LF-terminated, one JSON object per line.
Each line is exactly Python `json.dumps(value, sort_keys=True,
separators=(",", ":"), ensure_ascii=True)` followed by LF. No comments, blank
lines, duplicate keys, extra fields, whitespace variants, bullets or fences.
Schema failures refuse as `schema`; unreadable inputs as `unreadable`.

The first object has exactly `kind: "inputs"`, `version: 1`, `baseline`,
`candidate`, `hook`, `suites`, `carrier_order`, and `path_order`. Commits are
full lowercase 40-hex object names, never refs. `hook` is the repository-relative
hook path. `suites` is the seven repository-relative suite paths. Both objects
and their files are read from Git at use time, not a tracking ref or a marker.
The two commit names and seven paths are fixed by this stage's input contract.
A missing object or changed suite refuses as `immutable_input`.

Every remaining object has exactly `kind: "case"`, `id`, `command`, `sha256`,
`required`, `candidate`, `source`, and `competing`. IDs are lowercase ASCII
letters/digits/hyphens. Command is a nonempty string of inert shell text;
SHA-256 binds its UTF-8 bytes, without a terminator. A mismatch refuses as
`command_hash`. Decisions are `silent` or `deny:<lowercase_underscore_reason>`.
`source` is `probe:<1..5>` or `round2:<tool-use-index>`; the latter refers to
the supplied empirical review base efe031f, not the design baseline.
`competing` is a list of reason tokens in the applicable policy priority order.
Conflicting required decisions for identical command bytes refuse as
`expectation_conflict`; consistent repeated expectations load. Observed candidate
decisions are separate from required preservation decisions. B0 does not assert
that the unchanged candidate already restores the supplied regressions.

The supplied regression source has SHA-256
`414c9ff1f106c291025a42c563ae932ec1c58f8e0a5e3bff3bfdbed8deb472b3`.
No single-quote or ANSI-C counterpart is inferred or authored.

## Expanded seven-suite inventory

The shell suites, not a prose scraper, are executable fixture recipes. Their
loops expand all generated variants. The evidence runner executes each recipe
in a fresh HOME and retained scratch tree. A prefix in a **scratch hook only**
records the real adapter/policy boundary: exact stdin, argv, cwd, script bytes,
stdout, stderr, status, decision and first-denial family. Each invocation also
observes immutable B on the same stdin and fixture state, with the candidate's
scanner block replaced by B's block. Other fixture rewrites are retained.
Historical B denials are `F`; B-silent candidate denials are
`route-preservation`. Neither is a reader-mutant kill. Static reasons checks
have no command rows; their complete suite output and source hash are retained.
Suite failures invalidate the entire observation; stdout is never parsed into
an authoritative authored expectation. Concrete runtime rows bind the exact
instantiated bytes; fixture source hashes bind their construction recipe.

The recorder adds no production environment/CLI/cwd seam. It never executes
command text. It invokes only the guard and the existing fixture recipes.
The raw observations include all invocations, not just literal `deny` calls.
Required first-denial order is encoded in the header and checked independently
with multi-cause adapter rows in the Python suite. Reason families distinguish
adapter failures, carrier routing, prefix, repointing, redirect, target,
compound restriction and hidden separator.

## Copy and receipt grammar

`build_copy` has one reconstruction implementation, used for `first`, `retry`
and `fallback`. Each exports an immutable full head and applies the exact patch
bytes before executing anything. It never copies the worktree or silently
reuses a directory. Receipt JSON uses the same canonical serialization and
exact fields `head`, `patch_sha256`, `executed`; `executed` maps relative file
paths to SHA-256. The checker recomputes every executed hash from live bytes
and compares the head and actual patch at use time. Mismatch is `binding`.
No receipt proves a push, READY, review, merge or installation.

A receipt publication uses exclusive creation. An identical completed result
may be published again; an incomplete or competing different result refuses as
`concurrent_writer`. No writer overwrites another. After interruption, rebuild
from bound inputs; a leftover partial result is failure, never a success marker.
Test copies are retained for the orchestrator. No remote branch is deleted.
After any future main merge, invalidate intersecting evidence and exercise new
sibling paths before relying on it; B0 itself performs no main merge.

Run from the repository root:

```
python3 -I -m pytest -q -p no:cacheprovider plugins/rails/tests/test_command_position_inventory.py
python3 -I plugins/rails/tests/command_position_inventory.py --collect /absolute/scratch
```

The collection directory must not exist. It is retained, including fixture
folders and per-invocation observations. No cleanup command is part of B0.
