# OMP adapter index

## Inert source copies

`omp.json` declares two OMP hook modules, their source commit in the
private configuration repository and their SHA-256 digests here, and the
colocated rails shell policies. The git module is a byte-exact copy of that
source. The destructive module is ahead of it by one change (below). Module and policy paths are relative to the installed rails
root, not this folder.

These are inert copies. Nothing loads them until a later, separately approved
change switches a caller. `hooks/hooks.json` stays Claude-only: OMP loads hook
modules through argv, not Claude's PreToolUse registration. Copying the git
module does not enable it for callers that only load the destructive guard.

The private configuration repository keeps its copies and delivery until
their consumers retire.
An intentional update changes both copies and both pins together; never edit
a copied module alone. A partial update fails the drift check. The source
revision and digests are pinned in `tests/test_omp_adapter.py` too. A concurrent
update must recheck the final bytes; a stopped update reruns the same checks.
The destructive module was last updated this way to add the guard log's
outer command word (logging only); the git module's bytes and digest did
not change, and its pin is rechecked at the new revision.

Since then the destructive module alone changed here, without its private
copy: the shell policy's verdict for a refused worktree removal gained the
name of the failed check, and a module that does not read it would answer
`engine_output_invalid` for that denial. The declared source commit is
therefore the last paired revision, and its bytes do not hash to the declared
destructive digest until the private copy takes the same change and both pins
move together. A private copy beside this policy still denies in the
meantime, under that other code. Two of the sentences it prints for that name
were reworded here since, when the policy began to accept more kinds of
rebuildable ignored file.

No caller switch, remote write or branch deletion is part of this copy.

From a clone of the private configuration repository, recompute the source
hashes with these exact commands (the destructive one differs from the declared
digest until the paired update above):

```sh
git show 5d49774f4d99f97d8b94b7260d64d01f92d92901:dot_claude/hooks/destructive-command-guard.omp-hook.mjs | shasum -a 256
git show 5d49774f4d99f97d8b94b7260d64d01f92d92901:dot_claude/hooks/git-guard.omp-hook.mjs | shasum -a 256
```

From harness-core, hash the copies:

```sh
shasum -a 256 plugins/rails/hooks/destructive-command-guard.omp-hook.mjs
shasum -a 256 plugins/rails/hooks/git-guard.omp-hook.mjs
python3 -I -m pytest -q -ra -rP -p no:cacheprovider plugins/rails/tests/test_omp_adapter.py
```

The pytest wrapper runs the Node callback and failure suites in fresh homes;
Node must be available, and absence fails rather than omitting those checks.
The shell policies are not presumed identical to those in the private
configuration repository. The suites
print `PARITY-GAP` records for verdicts and reason codes that differ from the
source fixtures. The destructive suite also runs an executable scratch copy
of the policy, so the installed file mode cannot hide a policy fault. Its
accepted-output exemption requires a source allow or `cwd_mismatch`, a callback
deny with `engine_output_invalid`, stdout exactly
`{"decision":"no_opinion","reason":"accepted"}` followed by LF, and zero raw
stderr bytes. Each serial call resets both captures; the observer forwards
stdout and stderr byte-for-byte on their original channels and preserves the
policy exit status. Missing or unreadable captures fail.

Empty stderr is only exemption eligibility, not universal stream parity:
valid `no_opinion/not_explicit_operation` with permitted retry warnings retains
source semantics, explicit allow with stderr denies, and other or mixed stderr
fails closed. Only the documented protocol and configuration incompatibilities
stay informational; new mismatches in that copy and looser git verdicts fail.
Recorded gaps block a later caller switch, not this inert copy. These checks
do not establish whole-boundary equality. The command above shows successful
suites' output too; review it before proposing any switch.

The current pairs are not ready for a caller switch. The destructive module
executes its policy directly, but rails ships the shell file non-executable;
even an executable scratch copy uses a different acceptance protocol
(`no_opinion/accepted`, not `allow/accepted`). The git module invokes the
policy without the three option arguments rails requires. Neither issue is
fixed by these copies. Do not enable them without a separate approved change.

## Optional deny-only destructive-command adapter

The separate [deny-only adapter](omp/README.md) invokes the existing public
rails policy and never returns explicit permission. Its
[provenance](omp/PROVENANCE.md) binds the public source identities, adaptation
and digests. It is available, not activated or declared by `omp.json`.
The Claude plugin copies it but does not load it. These artifacts do not
authorize a caller switch or establish installed OMP protection.
