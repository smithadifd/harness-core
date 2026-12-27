# Changelog

Each tag of this repository gets an entry: what changed in the vendored files,
and any pin move of the vendored ledger.

## v0.5.2

The default rules now tell a session what to do when a step is refused:
report it and continue with the rest of the work. A guard, classifier or
permission refusal is final, even for a read, and so is a person's no to a
permission prompt. Changing tools, splitting the command or handing it to
another session or subagent does not make it a different task. The only
exception is one specific command or form that the refusal's own text gives as
the way to proceed, and never a `!` command, a sandbox override, or a settings,
permission or allowlist change; a command or form it names only to forbid, and
general advice to use other tools, are no exception. Evidence gathered for the
refused purpose after a refusal, other than through that exception, does not
count.

A denial is a refusal whatever layer enforces it, a sandbox included. Only a
block that says nothing about permission, such as a path or a network address
outside the sandbox's envelope, lets the delegating session widen the sandbox
for that task or take the step itself. A block that enforces a deny rule or
protects a credential does not. When the delegating session cannot tell which
kind a block is, it treats it as a refusal. A block that may be widened is
never a reason to drop the task; after any other block, the session reports it
and continues with the rest of the work.

Two other limits protect a running session and its environment. Moving a
live checkout requires the operator's approval and green CI on main at the
target commit. Record the old commit first and check the result afterwards.
Never list environment variables, even by name. A check for one variable
reports only whether it is set.

- **Stand-in engines in the guard tests read their input before they exit**
  (#119). Tests only.

`.core-manifest` is unchanged from v0.5.1. One file it lists changed:
`scripts/tests/test_worktree_sweep.py` (#119), so a consumer that vendors the
listed files re-copies that one test file. The other files of #119 are under
`plugins/rails/tests/`, which is repository-only, outside the manifest: a
consumer copying the rails files takes the changed tests and stand-in engines
there. The guards themselves are unchanged.

`harness` moves from 0.2.0 to 0.2.1. `rails` stays at 0.4.1. The `sdlc` pin
stays at skills `v1.7.0`. The `ledger-hooks` pin and the vendored ledger stay
at `v0.8.1`. To update an existing install, follow "Update to a newer tag"
in the README with `v0.5.2`.

## v0.5.1

Two changes to the destructive-command guard since v0.5.0, and one to test
fixtures. One guard change refuses more, the other refuses less. Tagging this
release installs nothing; installing it is a separate step, described at the end
of this entry.

- **The guard judges some commands in one more reading.** A command that holds a
  removal word and a `${ }` or `$[ ]` expansion with a quote, a blank or a
  separator in its text, or a `$'...'` string with an escaped `'`, is judged as
  it stands and again as bash and zsh group its words. A deny in any reading
  denies the command, and a later reading never lifts one, so this change only
  adds denials, with the existing reason codes.
- **The guard no longer refuses some plain reads as `hidden_separator`.** A
  search pattern or a jq filter often holds a `|` inside quotes beside text that
  reads as a removal word, and the guard refused the read. It now gives no
  opinion when the whole command is one of these, with listed options only:
  `grep`; `git grep` and `git log`, each with at most one `-C`; `gh pr view`,
  `gh pr list`, `gh run view`, `gh run list` and `gh release view`, each with
  `--json`; and `gh api` reading one `repos/` endpoint.
  - No opinion is not an allow: Claude Code's own permission step still decides.
  - Every other check still runs first and can deny such a command. An option, a
    value or a character that is not listed is refused as before, and so is a
    pipe, a redirection, a second command or an assignment in front.
- `KNOWN-LIMITS.md` describes both rules. The optional OMP adapter pins the new
  guard's hash, so take the guard and the adapter from the same tag: the adapter
  from an earlier tag, put beside this guard, refuses every Bash command, with
  the reason code `dependency_incompatible`.
- **A generic name in the recall guard's test fixtures** (#115). Tests only.

`.core-manifest` is unchanged from v0.5.0. One file it lists changed:
`skills/_lib/recall/tests/test_recall_guard.py` (#115), so a consumer that
vendors the listed files re-copies that one test file. The rails files are
repository-only, outside the manifest: a consumer copying them takes the changed
guard `plugins/rails/hooks/destructive-command-guard.sh`,
`plugins/rails/adapters/` and the new and changed tests under
`plugins/rails/tests/`. Claude hook registration is unchanged.

To install this release, move an existing install by the steps in the README's
"Update to a newer tag", with `v0.5.1` as the tag, and install `rails` again if
you had it. Until then an install stays on the tag it was added at. Files you
copied out of the repository change only when you copy them again.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0, and `rails`
moves from 0.4.0 to 0.4.1. The `ledger-hooks` pin and the vendored ledger stay
at `v0.8.1`. The README's named current tag moves to `v0.5.1`.

## v0.5.0

Two changes since v0.4.0. Tagging this release installs nothing; installing it
is a separate step, described at the end of this entry. If you arm the cleanup
registry, read the change to registered worktree removals (#112) before you take
it: the guard now accepts removals that delete git-ignored files it used to
refuse over, and refuses a few it used to accept.

- **A registered worktree removal accepts rebuildable ignored files** (#112).
  This applies only while `CLEANUP_ITEMS_REGISTRY` is set, to the command
  `git -C REPO worktree remove TARGET` for a clean tree that a registry row names
  for this seat. Until now the only git-ignored files such a tree could hold were
  Python caches. No other removal is judged differently.
  - It now also accepts these git-ignored files, and the removal deletes them:
    - a ruff cache: in a `.ruff_cache` folder whose `CACHEDIR.TAG` starts with
      the standard cache-folder signature, that tag, the folder's `.gitignore`
      and the numbered cache files in its version folders;
    - a top-level `.mut` folder whose only file is a `.gitignore` that holds the
      single line `*`;
    - files below a folder named `node_modules`, `dist`, `.astro` or `.next`;
    - files named `next-env.d.ts` or ending in `.tsbuildinfo`.
  - For the last two kinds the name is the only proof, as it already was for a
    Python cache. A file you made by hand there, for example a patch saved in
    `node_modules`, is lost without warning.
  - Some files refuse the removal even inside those folders: a `.env*` file, a
    database by its file ending (`README.md` lists the endings), any other file
    in a `.mut` folder (a mutation copy), a repository, and a file whose name git
    prints in quotes, such as one with a letter outside plain ASCII.
  - A few trees that were accepted are now refused. The rules for `.env*` files,
    databases and `.mut` folders also cover a Python cache, so a `.env` file
    inside `__pycache__` now refuses. A `packed-refs` file, or a `HEAD` beside
    `objects`, `refs`, `commondir` or `gitdir`, now refuses anywhere below the
    four folders, even when git tracks it.
  - The other checks are as they were: a changed tracked file, an untracked file
    or a commit that no branch keeps still refuses.
  - A very large tree on a busy machine can run past the guard's time limits,
    and is then refused.
  - No reason code, check name or verdict key changes. The sentences printed for
    the checks `ignored_path` and `nested_repository` are reworded, in the guard,
    the optional OMP adapter and the inert OMP copy in `plugins/rails/hooks/`.
  - The optional OMP adapter pins the new guard's hash, so take the guard and the
    adapter from the same tag: the adapter from an earlier tag, put beside this
    guard, refuses every Bash command, with the reason code
    `dependency_incompatible`. `adapters/omp.json` pins the inert copy's new
    digest.
  - `README.md` and `KNOWN-LIMITS.md` describe the kinds and their limits, and a
    new test file, `plugins/rails/tests/test_destructive_guard_cleanup_kinds.py`,
    covers them.
- The rails guard suites run in a CI job of their own, beside the other suites
  (#108). The `pytest` check keeps its name and passes only when both test jobs
  concluded success. Repository-only.

`.core-manifest` is unchanged from v0.4.0, and so is every file it lists: a
consumer that vendors the listed files re-copies nothing. The rails files are
repository-only, outside the manifest: a consumer copying them takes the changed
guard `plugins/rails/hooks/destructive-command-guard.sh`,
`plugins/rails/adapters/`, the inert OMP copy
`plugins/rails/hooks/destructive-command-guard.omp-hook.mjs`, and the new and
changed tests under `plugins/rails/tests/`. Claude hook registration is
unchanged.

To install this release, move an existing install by the steps in the README's
"Update to a newer tag", with `v0.5.0` as the tag, and install `rails` again if
you had it. Until then an install stays on the tag it was added at. Files you
copied out of the repository change only when you copy them again.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0, and `rails`
moves from 0.3.0 to 0.4.0. The `ledger-hooks` pin and the vendored ledger stay
at `v0.8.1`. The README's named current tag moves to `v0.5.0`.

## v0.4.0

Five changes since v0.3.16. Tagging this release installs nothing; installing it
is a separate step, described at the end of this entry. Read the default log
change (#106) before you take it: after it, the destructive-command guard writes
a small file in your state folder unless you turn that off. If you arm the
cleanup registry and read the guard's verdicts with code of your own, read the
change to refused worktree removals (#109) too.

- **The destructive-command guard keeps a log of its denials by default**
  (#106). Until now a denial was logged only when `SEAT_SCRATCH` named an
  existing folder. Now, without one, each denial adds one line to
  `harness-rails/guard-denials.jsonl` in your state folder: `$XDG_STATE_HOME`
  when that is an absolute path, else `.local/state` in your home folder.
  - A line holds exactly `timestamp`, `code`, `word` and `session`, in that
    order: the UTC time, the reason code, the denied command's first word
    without its folder (or `<unrecorded>`), and the Claude Code session id,
    empty when there is none. It holds no argument, no working folder and no
    other text of the command. The word is not a secrecy measure: a private
    executable name reaches the log. Nothing sends the file anywhere. #109,
    below, adds a last field, `detail`, to one kind of line.
  - To turn it off, set `RAILS_GUARD_LOG` to exactly `off` in the environment
    Claude Code starts in, or in the `env` block of `settings.json`. A session
    with `CLAUDE_SEAT_UNATTENDED=1` writes no line, as before.
  - With `SEAT_SCRATCH` set to an existing absolute folder, the line still goes
    to `guard.log` there, and not to the default file. This change leaves the
    fields of that line as they were. `RAILS_GUARD_LOG` does not affect that
    log.
  - The log folder is created 0700 and the file 0600. A line that would take the
    file past 1 MiB first renames it to `guard-denials.jsonl.1`, replacing the
    older one. The log is best effort, so its count is a floor: a line is
    dropped, with nothing printed, when the folder or file is a link, belongs to
    another account or is open to group or others, or when the write does not
    finish in about half a second.
  - The log changes no verdict, reason code, exit status or message. The git
    guard has no default file and is unchanged.
  - The optional OMP adapter writes the same default log, with `session` always
    empty.
  - `KNOWN-LIMITS.md` records the log's limits, and a new test file,
    `plugins/rails/tests/test_destructive_guard_default_log.py`, covers it.
- **A refused worktree removal names the check that failed** (#109). This applies
  only while `CLEANUP_ITEMS_REGISTRY` is set. With it unset or empty, no name is
  printed or logged.
  - The message gains `Refused by check NAME: SENTENCE.` after the hint. It
    names the first check that failed. The name and the sentence come from a
    fixed list, which has `unnamed` for a refusal with no single check to name.
    Neither holds a path or a file name.
  - The guard's `--policy` verdict for that denial gains a third key, `detail`,
    and the denial's line in either log gains a last field of the same name. A
    caller of your own that accepts exactly `decision` and `reason` has to
    accept the new key.
  - No decision or reason code changes.
  - The Claude adapter, the optional OMP adapter and the inert OMP copy in
    `plugins/rails/hooks/` all read the new key. An OMP module that does not
    read it, such as the inert copy from an earlier tag, still denies that
    removal, with the reason code `engine_output_invalid`.
    The optional OMP adapter from an earlier tag, put beside the new guard,
    refuses every Bash command, with the reason code
    `dependency_incompatible`, because it pins the guard's hash.
  - The inert destructive-command copy is now ahead of the private source it was
    copied from, so it is no longer a byte-exact copy, and `adapters/omp.json`
    pins its new digest. `adapters/README.md` says what that means for the
    private copy. The git module is unchanged.
  - `README.md` and `KNOWN-LIMITS.md` describe the names, and a new test file,
    `plugins/rails/tests/test_destructive_guard_removal_detail.py`, covers them.
  - The optional adapter changes in both #106 and #109, so its pinned guard
    digest and the two-file install manifest in its `PROVENANCE.md` move too:
    take the guard and the adapter from the same tag.
- **The worktree sweep's `report` treats removal records as its own** (#105). A
  `cleanup-removals.jsonl` or `cleanup-removal-pending.json` beside a registry is
  no longer listed as an unowned artifact, and a pending reservation no longer
  makes the report incomplete. A pending registry transaction still does, exit
  2, even when a reservation sits beside it, and any other stray `cleanup-*`
  file is still reported as unowned, exit 1. The
  sweep's other verbs are unchanged.
- The README's parts table lists `lanes` as the eighth public part and says that
  it has no working install line yet (#104). Docs only.
- The stand-alone pytest job in CI has 45 minutes instead of 30 (#107).
  Repository-only.

`.core-manifest` is unchanged from v0.3.16. A consumer that vendors the listed
files re-copies `scripts/worktree-sweep.py` and
`scripts/tests/test_worktree_sweep.py`; other manifest-listed files, including
the vendored ledger, need no re-copy. The rails files are repository-only,
outside the manifest: a consumer copying them takes the changed guard
`plugins/rails/hooks/destructive-command-guard.sh`, `plugins/rails/adapters/`,
the inert OMP copy `plugins/rails/hooks/destructive-command-guard.omp-hook.mjs`,
and the new and changed tests under `plugins/rails/tests/`. Claude hook
registration is unchanged.

To install this release, move an existing install by the steps in the README's
"Update to a newer tag", with `v0.4.0` as the tag, and install `rails` again if
you had it. Until then an install stays on the tag it was added at. Files you
copied out of the repository change only when you copy them again.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0, and `rails`
moves from 0.2.2 to 0.3.0. The `ledger-hooks` pin and the vendored ledger stay
at `v0.8.1`. The README's named current tag moves to `v0.4.0`.

## v0.3.16

One change since v0.3.15: the ledger pin move (#102). Tagging this release
installs nothing; installing the plugins from this tag installs what the
marketplace pins.

The pin and the vendored ledger:

- The marketplace's `ledger-hooks` pin, and `ledger-vendor.pin` with the
  vendored `skills/_lib/ledger` copy, move from ledger `v0.7.0` to `v0.8.1`
  (commit `7c22f88005dae89e57504e5ac2ed87c4fe9e656e`). The plugin list version
  of `ledger-hooks` becomes 0.8.1.
- No new SQL migration, verified from the ledger diff `v0.7.0..v0.8.1` (no
  file under `ledger/migrations` changes).
- The search index format is 4 in both v0.7.0 and v0.8.1, verified from the
  same diff (`INDEX_FORMAT` stays 4).
- The plugin manifest's only change in that diff is its version, 0.7.0 to
  0.8.1, so its hooks and options are unchanged and there is no new hook.

New in the ledger since v0.7.0:

- The `reclaim-handoff` verb, which recovers a session hand-off whose seat is
  lost, and the reserved `loop.reclaimed` event kind it writes.
- `claim` checks the item's revision and its holder.
- `query` and `ready` give each item's `spec_version` and take `--has-spec`
  and `--missing-spec`.
- A verb about one item reads that item alone, not every item.
- `doctor` points a stale session hand-off at `reclaim-handoff` rather than
  printing a release command.
- The credential scan excuses one known test placeholder.

Why v0.8.1 and not v0.8.0: v0.8.0's credential scan module listed the five
Slack token prefixes as whole strings in its own prefix table, and this
repository's public secret-shape check reads two of them as a token. v0.8.1
writes them in pieces, with no change to what the scan finds. The vendored
copy is a byte copy, so the fix was taken at the source.

A consumer that vendors the ledger folder re-copies every file under
`skills/_lib/ledger` at this tag, including four new files, which
`.core-manifest` now lists: `verbs/reclaim_handoff.py` and the tests
`tests/test_lease_read_one_item.py`, `tests/test_loop_reclaim_handoff.py` and
`tests/test_spec_version_filter.py`.

Upgrade readers before the writer. A copy of the ledger at 0.7.0 or earlier
refuses a database or export that holds a `loop.reclaimed` event (`verify`
stops with `unknown-kind:loop.reclaimed`). Nothing writes one until a recovery
runs. Every copy of the ledger that reads a given database (a vendored copy and
the `ledger-hooks` plugin included) must be at 0.8.0 or later before any seat
runs `reclaim-handoff` against it, and until every copy is, nobody runs it.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0 and `rails`
at 0.2.2. The README's named current tag moves to `v0.3.16`.

## v0.3.15

Three changes since v0.3.14. Tagging this release installs nothing.

- **Context windows for Claude 5.6 (#100).** `skills/_lib/model-windows.tsv` gains
  exact-id rows giving `claude-opus-5-6` and `claude-sonnet-5-6` a
  1000000-token window, the figure Anthropic's model pages list for both ids.
  Until a consumer takes this file, a seat on either id reads the 200000
  fallback. A new test in `scripts/tests/test_core_model_registry.py` checks
  each id against the shipped table. The file is in `.core-manifest`, so a
  consumer that vendors it re-copies it at this tag.
- **Friction records under the old field name (#96).**
  `skills/_lib/onboarding_friction.py` now reads friction records written under
  the old field name, with new tests in `skills/_lib/tests/test_onboarding_friction.py`.
  The module and its test are both in `.core-manifest`, so a consumer that
  vendors them re-copies both at this tag.
- **Setup lock test (#97).** A repository-only test now waits for the setup
  lock after an apply-point SIGKILL. Nothing in the manifest changes.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0 and `rails`
at 0.2.2. The `ledger-hooks` pin and the vendored ledger stay at `v0.7.0`. The
README's named current tag moves to `v0.3.15`.

## v0.3.14

Eleven changes since v0.3.13. Tagging this release installs nothing; installing
it is a separate step, described at the end of this entry. Read the guard log
change (#92) and the worktree sweep changes (#85, #86) before you take it.

- The README's parts table gives the `review-gate` install lines from that
  part's own README (#80). Docs only.
- The README and the optional OMP adapter's README document the opt-in
  `ROLL_HOOK` line (#81). Docs only.
- The adapter's README completes the activation steps: the prerequisites, how to
  find the installed `rails` folder, how to check the setting and how to remove
  it (#82). It says that no run in OMP has shown the module loading or blocking a
  command. Docs only; nothing is activated.
- `scripts/worktree-sweep.py` gains a `report` verb (#84): a read-only inventory
  of lane worktrees, with each tree's owner, lifecycle, eligibility and reason,
  last recorded refusal, volume and size. Unregistered trees and leftover
  folders print in their own sections. It reads the `work/*-lane` folders under
  the home folder and on each mounted volume, or the folders given with
  `--root`, makes no network call and changes no file. It exits 0 when the scan
  is complete with nothing unowned, 1 when it finds unowned trees or folders,
  and 2 when the scan is incomplete.
- **Breaking for consumers of the worktree sweep's `transfer`** (#85).
  `transfer` now carries every `worktree` claim the predecessor holds, wherever
  its path lies; rows outside the predecessor's own folders are no longer
  skipped, and the `transfer_foreign_row:` line is gone. One conflicting path no
  longer refuses the whole batch: each row prints a `cleanup_transfer_result:`
  JSON line with its state and reason, exit 1 means committed with conflicts and
  exit 2 means incomplete. `--reclaim-predecessor` asserts that the predecessor
  is retired and moves a successor-registry row that is still an exact copy of
  the predecessor's. The new `reconcile-gone` verb, and `transfer` with
  `--volume-proof`, drop claims only for trees verified gone; neither removes a
  tree. That verification uses `diskutil`, so it works on macOS only, and
  elsewhere the claims stay. Registry changes are journaled beside the registry
  (`cleanup-registry-txn.json`, `cleanup-transitions.jsonl`), and `register` and
  `plan` refuse `recovery_required` while a journal is pending.
- **Breaking for consumers of the worktree sweep's removal rule** (#86). `plan`
  and `register --adopt-legacy` now judge a tree that has no recorded context by
  one pull-request rule. An open pull request keeps it, as before. A single
  merged pull request allows removal only when `HEAD` is that pull request's
  final head or an ancestor of it; a remote branch holding `HEAD` is no longer
  enough. A single closed, unmerged pull request keeps the tree
  (`abandonment_missing`), even when its commits are pushed. A branch with more
  than one merged or closed pull request is kept, reported as `gh unavailable`.
  With no pull request, a remote branch that holds `HEAD` is enough. The other
  checks of the two verbs, the removal guard among them, still apply. The sweep
  also gains `record-context`, `lifecycle`, `prepare-remove`
  and `finish-remove` for a removal with a receipt: `prepare-remove` prints the
  literal `git -C REPO worktree remove PATH` command and never runs it, and
  `finish-remove` takes the result and drops the claim only after checking that
  both the checkout and git's registration of it are gone. While a removal is
  pending, `register`, `plan`, `transfer` and `reconcile-gone` refuse on that
  registry. This receipt path confirms the volume with `diskutil`, so it works
  on macOS only.
- The adapter's README documents a pinned two-file install of the optional OMP
  adapter and the guard it runs, with their modes and digests in the adapter's
  `PROVENANCE.md`, and a new test holds that manifest to the files (#89).
  Nothing is activated.
- The repository's own no-person check has one hard personal term, the
  work-email one: a name or account handle is no longer on its deny list, and
  the allowance rows for the handle are gone (#91). Repository-only.
- `transfer` gains `--accepted`, which refuses before opening either registry
  unless the predecessor's lifecycle file records the handoff to exactly that
  successor (#94). The new `record-lane-scratch` verb records a lane scratch
  folder in `lane-scratches.tsv` beside the seat's registry and never writes the
  registry.
- The README prints the newest tag with one command and says how the plain tag
  listing sorts and why the Releases page can lag the tags. It also says where
  the consent code is, gives the shell forms of `update` and of the first
  uninstall step, says how to go back to an older tag (untested) and what can be
  lost, and brings the parts table in line with the parts' READMEs (#93). Docs
  only.
- **The destructive-command guard's deny records gain a `word` field** (#92), so
  each line now holds, in order, `timestamp`, `event`, `code`, `class`, `cwd` and
  `word`. The word is the basename of the command's first literal word, such as
  `rm` or `git`, or `<unrecorded>` when that word is quoted, escaped, assigned,
  redirected, reserved or otherwise unsupported, or does not end within the first
  4096 characters. No argument is copied. It is not a secrecy measure: the name
  of an executable, or the basename of a `./name` or `/path/name` command,
  reaches the log even when that name is private. A wrapper records itself
  (`env`, `sudo`, `xargs`), not the program it runs, and a `hidden_separator`
  denial names the command's first word, not the removal it mentions. The Claude
  hook and the optional OMP adapter write the field to `guard.log` in
  `SEAT_SCRATCH`; the inert OMP copy in `plugins/rails/hooks/` writes it too,
  there or to `$HOME/.local/state/guard/guard.jsonl`. Older lines lack the field,
  so a reader that expects exactly the earlier fields needs updating. When a
  record is written does not change, and no verdict, reason code, exit status or
  message changes. The git guard and its records are unchanged. The guard's bytes
  changed, so the optional adapter's pinned digest and the two-file install
  manifest move with it: take both files from the same tag.
- `.core-manifest` is unchanged from v0.3.13. A consumer that vendors the listed
  files re-copies `scripts/worktree-sweep.py` and
  `scripts/tests/test_worktree_sweep.py`; other manifest-listed files, including
  the vendored ledger, need no re-copy. The rails files are repository-only,
  outside the manifest: a consumer copying them takes the changed guard
  `plugins/rails/hooks/destructive-command-guard.sh`, its inert OMP copy
  `destructive-command-guard.omp-hook.mjs` beside it, `plugins/rails/adapters/`
  and the new and changed tests under `plugins/rails/tests/`. Claude hook
  registration is unchanged.

To install this release, move an existing install by the steps in the README's
"Update to a newer tag": remove the marketplace, add it again at `v0.3.14`,
install `harness` again, and install `rails` again if you had it. Until then an
install stays on the tag it was added at. Files you copied out of the repository
change only when you copy them again.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0, and `rails`
moves from 0.2.1 to 0.2.2. The `ledger-hooks` pin and the vendored ledger stay
at `v0.7.0`. The README's named current tag moves to `v0.3.14`.

## v0.3.13

One change to the recall package:

- **Breaking for consumers of recall.** The transcript-source table is now
  supplied data, not a packaged file. `skills/_lib/recall/transcript-sources.json`
  is gone, and `recall.sources` reads `transcript-sources.json` from the shared
  configuration folder, `harness-core` under `$XDG_CONFIG_HOME` or `$HOME/.config`,
  through `overrides.toolkit_override_path`. With no file there, loading
  refuses `transcript_source_table_absent`; a linked, unreadable, malformed or
  schema-invalid file refuses with the same codes as before. `load_sources()`
  keeps its signature, and a table byte-identical to the old packaged file gives
  every recall reader the same answers. The error gains a `path` attribute (its
  text is still the bare code), and `ledger recall` prints the path after the
  code. As before, a failed load is never cached, and a process keeps the one
  snapshot of its first successful load. The new
  `install-profiles/transcript-sources.example.json` is a starting table with
  the `claude` source only; the README's new "Supplying the recall transcript
  sources" section says how to install it. Put the table in place before
  taking this tag, or every recall command refuses.
- `.core-manifest` drops `skills/_lib/recall/transcript-sources.json`. A consumer
  that vendors the recall folder re-copies `sources.py`, `ledger_verb.py`,
  `__init__.py` and the recall tests (`conftest.py`, `recall_fixtures.py` and
  `test_transcript_sources.py`) at this tag and removes the packaged table.
  `skills/_lib/overrides.py` is unchanged, and recall now imports it. The
  example and its test are repository-only, outside the manifest.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0 and `rails`
at 0.2.1. The `ledger-hooks` pin and the vendored ledger stay at `v0.7.0`. The
README's named current tag moves to `v0.3.13`.

## v0.3.12

One change since v0.3.11:

- `skills/_lib/model-windows.tsv` drops the 18 `gemini-*` rows that v0.3.7
  added. The table now holds only the `[1m]` suffix and the six `claude-*`
  models, each at the window it had before. The table no longer answers for a
  non-Claude model id: a consumer that needs such a window takes it from that
  model's own catalog. A Claude id that is not in the table keeps the 200,000
  default. The Gemini window test in `scripts/tests/test_core_model_registry.py`
  is replaced by `test_shipped_windows_name_only_primary_family_ids`, which
  checks every row: a model key must match `^claude-[a-z0-9][a-z0-9.-]*$` and a
  suffix key must be `[1m]`.
- `.core-manifest` is unchanged from v0.3.11. A consumer that vendors the file
  re-copies `skills/_lib/model-windows.tsv`; other
  manifest-listed files need no re-copy.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0 and `rails`
at 0.2.1. The `ledger-hooks` pin and the vendored ledger stay at `v0.7.0`. The
README's named current tag moves to `v0.3.12`.

## v0.3.11

Seven changes since v0.3.10:

- Rails gains an optional deny-only OMP adapter in
  `plugins/rails/adapters/omp/`, with its provenance record, its limits in
  `KNOWN-LIMITS.md` and callback and relocated-package tests (#69). It hands
  each `bash` call to the existing destructive-command guard and returns a
  block or no objection, never an allow, and it blocks when the guard's bytes
  do not match its pinned digest. It is available, not activated:
  `hooks/hooks.json` does not load it, `adapters/omp.json` does not declare it,
  and the two inert copies from v0.3.10 are unchanged.
- The destructive-command guard's dependencies suite isolates its two
  missing-`stat` cases from the running account's rm-roots file (#54). Test
  only.
- **Breaking for consumers of the pool inventory** (#70).
  `skills/_lib/pool-defaults.json` is now a neutral version 1 seed: eight
  work-kind names and no pools or models. Inventory comes from an optional
  baseline `pool-defaults.json` and overlay `pool-config.json` in the shared
  config folder, or from explicit file arguments; with none configured, loading
  refuses `pool_config_unconfigured` (the CLI exits 2 with empty stdout). A
  configured inventory needs a caller-supplied model-selection guard
  (`model_selection_guard`, or `--model-selection-guard` on the CLI), which now
  answers what the module used to hold: the retired pools and a model's
  training family. A review model that is not a Claude model must also pass the
  guard's selector check. `validate_document` now requires
  `retired_pool_patterns`, `model_family` requires the guard, loaded
  configurations record each file read with its SHA-256, and duplicate JSON
  keys and non-finite numbers refuse. Take these files only when your callers
  and your guard are ready together; the README's "Explicit pool inventory"
  section gives the contract.
- `skills/_lib/ticket_source.py` gains an optional planner-read capability
  (#71). A caller opts in by supplying both `planner_reader` and
  `taxonomy_loader`. It reads the `Ready` lane only, validates the whole batch
  and each taxonomy result, and refuses an over-limit value instead of
  truncating it. The base read and write methods never call these callbacks,
  and the work-tracker stub reports the capability unavailable.
- The test of a dangling trackers override refusing write-back moves from
  `test_overrides.py` to `test_ticket_source.py` (#74). Test only.
- The destructive-command guard accepts two more spellings of the repository in
  a cleanup-registry removal, `git -C REPO worktree remove TARGET` (#75): REPO
  may reach the registered repository through a symlink, or start with an
  unquoted `~/`, taken from `HOME`. Both were denied before. TARGET must still
  be the tree's own literal path, and the row, seat and clean-tree checks stay.
  The optional OMP adapter's pinned digest and provenance move to the new guard.
- Rails gains `plugins/rails/scripts/rails-read`, a read-only helper that is not
  a hook (#73). It runs seven fixed reads (`pr`, `prs`, `runs`, `run-jobs`,
  `annotations`, `runners` and `search`) with plain-word arguments and refuses
  anything else with exit 2. `search` leaves out files and folders by name
  (`.env`, `*.pem`, `*.key`, `.git` and the like), which is not a secrets
  boundary. Neither guard hook names it or treats it differently.
- `.core-manifest` is unchanged from v0.3.10. A consumer that vendors the shared
  library re-copies `skills/_lib/pool-defaults.json`,
  `skills/_lib/pool_config.py`, `skills/_lib/ticket_source.py`, the nine files
  in `skills/_lib/tests/fixtures/pool_config/`, and `test_overrides.py`,
  `test_pool_config.py`, `test_pool_config_assurance.py`,
  `test_pool_config_billing.py` and `test_ticket_source.py` in
  `skills/_lib/tests/`. Other manifest-listed files, including the vendored
  ledger, need no re-copy. The rails files are repository-only, outside the
  manifest: a consumer copying them takes the changed guard
  `plugins/rails/hooks/destructive-command-guard.sh`,
  `plugins/rails/adapters/`, `plugins/rails/scripts/rails-read` and their new
  and changed tests under `plugins/rails/tests/`. Claude hook registration is
  unchanged.

The `sdlc` pin stays at skills `v1.7.0`. `harness` stays at 0.2.0, and `rails`
moves from 0.2.0 to 0.2.1. The `ledger-hooks` pin and the vendored ledger stay
at `v0.7.0`. The README's named current tag moves to `v0.3.11`.

## v0.3.10

Four changes since v0.3.9:

- The docstring in `skills/_lib/harness_root.py` uses neutral delivery and
  second-harness export wording (#61). No runtime behavior changes.
- Recall counts retained files from retired sources as unchanged, without
  reading or reindexing them (#62). The text summary reports their count once
  as `unknown source=N`; JSON keeps `unknown_sources`.
- Rails gains pinned, byte-exact copies of the destructive-command and git OMP
  guard adapters, their declaration in `plugins/rails/adapters/omp.json`,
  documentation and callback tests (#66). These copies are inert: nothing
  loads them until a later, separately approved caller switch, and
  `hooks/hooks.json` stays Claude-only. The pairs are not ready for that
  switch: the destructive adapter expects an executable policy and a different
  acceptance protocol, and the git adapter omits the three option arguments
  the rails policy requires. The documented parity gaps block a caller switch,
  not this inert copy.
- Shared override selection now checks entry presence, including a dangling
  final symlink (#67). An entry in the current `harness-core` config folder
  wins over one in the previous folder even when its target is missing; a
  dangling entry in the previous folder also remains selected when there is
  no current entry. Reading a dangling entry raises `OverrideError` naming
  that path even with `missing_ok=True`, instead of treating it as an absent
  optional file and returning defaults. A genuinely absent optional file
  still returns `None`.
- `.core-manifest` is unchanged from v0.3.9. A consumer that vendors the shared
  library re-copies `skills/_lib/harness_root.py`, `skills/_lib/overrides.py`,
  `skills/_lib/tests/test_overrides.py` and the `skills/_lib/recall/` folder
  at this tag. Other manifest-listed files, including the vendored ledger,
  need no re-copy. The new OMP adapter files are repository-only, outside the
  manifest: a consumer copying those takes `plugins/rails/adapters/`, the two
  `plugins/rails/hooks/*.omp-hook.mjs` modules and the three new adapter test
  files under `plugins/rails/tests/`, without enabling them. Existing rails
  shell policies and Claude hook registration are unchanged and need no
  re-copy.

The `sdlc` pin stays at skills `v1.7.0`. `harness` and `rails` stay at 0.2.0.
The `ledger-hooks` pin and the vendored ledger stay at `v0.7.0`. The README's
named current tag moves to `v0.3.10`.

## v0.3.9

One change to the recall package, plus one test file:

- The recall package now reads its transcript sources from one table instead of
  from constants in code (#59). `skills/_lib/recall/transcript-sources.json`
  (version 1) declares each source's tag, reader, session folder under the home
  folder and folder layout, and the new `skills/_lib/recall/sources.py` loads
  it. The table is loaded lazily, validated without following symlinks and
  cached for the process. A missing or invalid table refuses refresh and search
  before the index is opened. Readers stay in code, and sources may share a
  reader. The shipped table declares the same two sources as before, with the
  same tags (`claude` and `omp`), so a fresh index looks the same and the index
  schema version stays `3`. `extract.CLAUDE` and `extract.OMP` still resolve, to
  the tag of the first declared source for that reader.
- Removing a declaration from the table keeps that source's clean indexed files
  and their text, and still rechecks their stored working folders on every run.
  They are counted as `scan.unknown_sources` (`unknown source=N` in the text
  summary), never served by search and never counted toward search truncation.
  Rebuild the index on purpose to discard them.
- `.core-manifest` lists the three new files: `sources.py`,
  `transcript-sources.json` and `tests/test_transcript_sources.py`. A consumer
  that vendors the recall folder re-copies it at this tag; the vendored ledger
  pin does not move.
- A new test in `scripts/tests/test_harness_install.py` covers the changelog
  entries for v0.3.6 through v0.3.8 (#58).

The `sdlc` pin stays at skills `v1.7.0`. `harness` and `rails` stay at 0.2.0.
The `ledger-hooks` pin and the vendored ledger stay at `v0.7.0`. The README's
named current tag moves to `v0.3.9`.

## v0.3.8

Wording only in the recall package, plus one test file; nothing runs differently:

- Docstrings and comments in `skills/_lib/recall/__init__.py`, `classify.py`,
  `extract.py`, `guard.py`, `index.py` and `ledger_verb.py` describe the
  transcript sources without naming one person's tools or home-folder paths.
  No identifier, string value, regular expression, default or message changes.
  A consumer that vendors the recall folder re-copies it at this tag; the
  vendored ledger pin does not move.
- The window-table tests in `scripts/tests/test_core_model_registry.py` now
  also check the Sonnet and Gemini rows that v0.3.7 added (#55).

The `sdlc` pin stays at skills `v1.7.0`. `harness` and `rails` stay at 0.2.0.
The `ledger-hooks` pin and the vendored ledger stay at `v0.7.0`. The README's
named current tag moves to `v0.3.8`.

## v0.3.7

The model window table changes, and five changes that were already on main
since v0.3.6 ride in this tag:

- `skills/_lib/model-windows.tsv` now lists `claude-sonnet-5-5` and
  `claude-sonnet-5` at their native 1,000,000-token windows (they were
  200,000), and carries 18 rows for the Gemini 4 models (`gemini-4-neon`,
  `gemini-4-carbon`, `gemini-4-argon` and `gemini-4-hydrogen`, each at its
  effort levels) and the Gemini 3.8 Flash model, all at 1,000,000. A consumer
  that vendors the file re-copies it at this tag; the toolkit had edited its
  copy past the pinned one, so its drift check failed until now.
- Shared overrides are read from the `harness-core` folder under the config
  base, where they were read from the folder the unpublished source repository
  used (#51). The commit is marked breaking. For this release only, the old
  folder is still read file by file:
  a file in `harness-core` always wins, and nothing moves, copies or deletes a
  user file. The code says the fallback is removed in the release after this
  one, so move your override files before then.
- The recall guard fixtures name a neutral project and one allowance row goes
  (#50).
- The README lists the seven public parts by rung with what each needs and its
  install line (#52).
- Public-terms wording passes over docs, comments, standards text and a few
  strings in scripts, CI and tests (#47, #49). #49 restores the trust-ladder
  meaning the first pass had lost.

The `sdlc` pin stays at skills `v1.7.0`. `harness` and `rails` stay at 0.2.0.
The `ledger-hooks` pin and the vendored ledger stay at `v0.7.0`. The README's
named current tag moves to `v0.3.7`.

## v0.3.6

Three changes to the files this repository ships:

- Setup apply now needs the plan's consent code (#43). The setup plan ends with
  a four-character code built from the plan. Apply rebuilds the plan and
  refuses before it opens the setup tree or takes its lock unless `--consent`
  matches that code (case-insensitive). The setup skill asks for the code with
  the files approval, and both executable apply templates in the README carry
  `--consent '<code>'`. Optional items keep their own approval without a code.
- The worktree cleanup script gains the toolkit's caller registry, report
  paths and `plan --path` (#46), ported byte-equal from the toolkit with its
  tests. Transfer takes `--caller-registry` (refuses before writing when the
  caller's registry does not rebuild as the canonical path) and
  `--report-paths`. `plan --path` is repeatable and intersects the selected
  seat or row, so a path cannot admit a foreign seat's rows.
- The xai-oauth pool's choice for mechanical builds and second reviews moves
  to its 4.7 model (#45). The 4.6 model stays declared as inventory and is
  preferred for no work kind. A new pool-config test keeps that inventory
  entry; the toolkit takes it at its next vendor pin.

The `sdlc` pin stays at skills `v1.7.0`. `harness` and `rails` stay at 0.2.0.
The `ledger-hooks` pin and the vendored ledger stay at `v0.7.0`. The README's
named current tag moves to `v0.3.6`.

## v0.3.5

The marketplace's `sdlc` pin moves from skills `v1.6.1` to `v1.7.0`
(the `sdlc` plugin at 0.17.0, commit `f6f6cb27d22952dc0f4c258e8ab34bf4a9ee3261`).
The pin names the commit the annotated tag peels to, not the tag object.
v1.7.0 requires a plan or outward go in the ticket skill to name the ticket id
or the pass id's last four characters; the build and closing cards say which
steps CI must prove, warn on a runtime pin mismatch and note locked worktrees.

`harness` and `rails` stay at 0.2.0. The `ledger-hooks` pin and the
vendored ledger stay at `v0.7.0`. The README's named current tag moves to
`v0.3.5`, and its skills release and commit match the new pin.

## v0.3.4

The marketplace's `sdlc` pin moves from skills `v1.6.0` to `v1.6.1`
(the `sdlc` plugin at 0.16.1, commit `610af6a5f87a4b7380edee2544ff7cc0b69d0bd6`).
The pin names the commit the annotated tag peels to, not the tag object.
v1.6.1 fixes the ticket skill's module load that a strict-root scanner refused.

`harness` and `rails` stay at 0.2.0. The `ledger-hooks` pin and the
vendored ledger stay at `v0.7.0`. The README's named current tag moves to
`v0.3.4`, and its skills release and commit match the new pin.

## v0.3.3

The marketplace's `sdlc` pin moves from skills `v1.5.0` to `v1.6.0`
(the `sdlc` plugin at 0.16.0, commit `b0c751a12e7c93f8b7f37e835bcdd2f1fb06244d`).
The pin names the commit the annotated tag peels to, not the tag object.

`harness` and `rails` stay at 0.2.0. The `ledger-hooks` pin and the
vendored ledger stay at `v0.7.0`. The README's named current tag moves to
`v0.3.3`, and its skills release and commit match the new pin.

## v0.3.2

Everything merged since v0.3.1. Neither plugin moves, so a machine that
installed v0.3.1 keeps the same plugin builds when it moves to this tag:
`harness` and `rails` stay at 0.2.0. The marketplace's `ledger-hooks` pin
moves from ledger `v0.6.3` to `v0.7.0`, and `ledger-vendor.pin` and the
vendored `skills/_lib/ledger` copy move from `v0.6.3` to `v0.7.0`. The
marketplace's `sdlc` pin stays at skills `v1.5.0`.

The pin and the vendored ledger:

- Installing this tag gets ledger `v0.7.0` for `ledger-hooks` (plugin list
  version 0.7.0) and for the copy under `skills/_lib/ledger`. The three
  plugin options are unchanged, and v0.7.0 adds no new hook. No new SQL
  migration: schema 10 in both v0.6.3 and v0.7.0, verified from the ledger
  diff `v0.6.3..v0.7.0` (no file under `ledger/migrations` changes).
- The search index format is 4 in both v0.6.3 and v0.7.0, verified from the
  same diff (`INDEX_FORMAT` stays 4). An index built at v0.6.3 stays current.
- The plugin manifest's only change in that diff is its version, 0.6.3 to
  0.7.0.
- A hand-off is a `loop.intent` of payload version 2 that names the build's
  controller and its seams. `claim_operation` takes `controller` and `seams`
  with `hand_off=True` on a `build` operation, and `open_hand_off` returns
  the item's one open hand-off. Without the fields `claim_operation` writes
  version 1 exactly as before. No new verb, flag or hook.
- A loop-managed item's pull request link has a reserved writer:
  `link_pull_request` writes an ordinary `item.linked` with rel `pr`, payload
  version 1, through one capability-checked door in the store. The generic
  writers are still refused on a managed item. No new kind, payload version,
  verb or flag.

Upgrade readers before the writer. A copy of the ledger at 0.6.3 or earlier
that reads a database or export holding a hand-off refuses it with
`unknown-version:loop.intent:2`: `verify`, `verify_export` and `restore
--accept-loop-events` stop, and `export --commit` refuses the record, so a
scheduled `export --commit` fails. Move every copy that reads the database (a
vendored copy and the `ledger-hooks` plugin included) to v0.7.0 before
anything writes a hand-off. Nothing changes until one is written. The pull
request link needs no upgrade first: an older copy reads it as any other `pr`
link.

No plugin change:

- The README's named current tag moves to `v0.3.2`.
- The README documents setup without a chat session: locate the installed
  script and ledger command, then run `plan`, `apply`, `ledger-init` and
  `doctor`. The shell example leaves every optional settings change out;
  the script and its existing-file refusals are unchanged.

## v0.3.1

Everything merged since v0.3.0. Neither plugin moves, so a machine that
installed v0.3.0 keeps the same plugin builds when it moves to this tag:
`harness` and `rails` stay at 0.2.0. The marketplace's `ledger-hooks` pin
moves from ledger `v0.6.1` to `v0.6.3`, and `ledger-vendor.pin` and the
vendored `skills/_lib/ledger` copy move from `v0.6.1` to `v0.6.3`. The
marketplace's `sdlc` pin stays at skills `v1.5.0`.

The pin and the vendored ledger:

- Installing this tag gets ledger `v0.6.3` for `ledger-hooks` (plugin list
  version 0.6.3) and for the copy under `skills/_lib/ledger`. The three
  plugin options are unchanged, and v0.6.2 and v0.6.3 add no new hook. No
  new SQL migration: schema 10 in both v0.6.1 and v0.6.3, verified from the
  ledger diff `v0.6.1..v0.6.3` (no file under `ledger/migrations` changes).
- The search index format is 4 in both v0.6.1 and v0.6.3, verified from the
  same diff (`INDEX_FORMAT` stays 4). An index built at v0.6.1 stays current.
- Ledger v0.6.2: `card`, `query`, `ready` and children rows show the newest
  spec title (the same version `spec show` prints). An item with no usable
  spec title still prints the created title. `card --full` names each child's
  newest `item.spec` event in `source_event_ids`. No new verb, flag or hook.
- Ledger v0.6.3: `context` related-item clip notes cite the spec event that
  holds the printed title (`full text in event <spec>`) instead of the
  created event. An item with no usable spec title still cites
  `item.created`. `links --json` `data.title` and `resume --item` keep
  printing the newest spec title. No new verb, flag or hook.

No plugin change:

- The README's named current tag moves to `v0.3.1`.

## v0.3.0

Everything merged since v0.2.0. Neither plugin moves, so a machine that
installed v0.2.0 keeps the same plugin builds when it moves to this tag:
`harness` and `rails` stay at 0.2.0. The marketplace's `ledger-hooks` pin
moves from ledger `v0.4.0` to `v0.6.1`, and `ledger-vendor.pin` and the
vendored `skills/_lib/ledger` copy move from `v0.1.13` to `v0.6.1`. The
marketplace's `sdlc` pin stays at skills `v1.5.0`.

The pin and the vendored ledger (#29):

- Installing this tag gets ledger `v0.6.1` for `ledger-hooks` (plugin list
  version 0.6.1) and for the copy under `skills/_lib/ledger`. The three
  plugin options are unchanged, and v0.6.1 adds no new hook. No new SQL
  migration: first open of an existing database still applies only
  migrations already present at `v0.1.13`.
- The search index format is 4. An index built by an earlier version reads
  as stale; the next `search`, `index` or `doctor` rebuilds it. `doctor`
  now brings the index up to date before it reports it.
- Generic writers refuse these reserved event kinds: `review.receipt` and
  `review.grant-cite` (review rounds), and `review.merge-intent` and
  `review.merge-done` (merge write-ahead). `review.recorded` stays an
  ordinary kind.
- The vendored copy ships new verbs including `claim-system`, `capture`,
  `contract`, `doc`, `links`, `ask-display`, `search-miss` and
  `search-audit`.

No plugin change:

- `scripts/check-no-person.py` allows one tokenized `os.open` of the
  document-root home attribute in the vendored ledger's `verbs/doc.py` (#29).
- The core window and pool tables register Fable 5.2 (#30).
- The README's named current tag moves to `v0.3.0`.

## v0.2.0

Everything merged since v0.1.6. Both plugins move, so a machine that installed
an earlier tag picks up the new builds when it moves to this tag: `harness`
from 0.1.1 to 0.2.0 and `rails` from 0.1.1 to 0.2.0. No pin move: the
marketplace's `sdlc` pin stays at skills `v1.5.0` and its `ledger-hooks` pin
at ledger `v0.4.0`, and `ledger-vendor.pin` is unchanged.

`harness` 0.2.0:

- Setup proposes turning off Claude Code's prompt suggestions (#21). A new
  optional item, `prompt-suggestions`, sets the user setting
  `promptSuggestionEnabled` to `false`, so an empty prompt stays empty instead
  of holding a grey suggested reply that Enter would send. It is applied only
  on a yes, only when the person has not set that key, and uninstall takes it
  out again. The setup skill says what it is for when it asks, and the README
  lists it with the other optional settings changes.
- `plan`, `apply` and `ledger-init` take `--db <absolute path>` for a person
  who already keeps a ledger database at another path (#24). The plan lists
  that path, apply stores it as the ledger's database option, and a database
  already there is used as it is: setup never makes a second one. A relative
  path is refused. The setup skill passes the same path to all three commands
  and never chooses a path for the person.
- The rules default placed by setup gains one line: a guard's deny is final,
  and nobody uses or offers a way around it (#22).

`rails` 0.2.0:

- The destructive-command guard accepts an `rm -f` of a regular file under a
  folder listed in the account's `.claude/rails/rm-roots` file (#26). The file
  is optional and guard-owned: the guard finds it in the home folder the
  account's password entry names, never from `HOME`, another variable or the
  command text. The rule applies only from a working folder in no git
  repository, to a file strictly below a listed folder that is outside every
  git repository, with no recursive flag. With no file, every verdict is
  unchanged. A file that is not trusted (not a regular file, a symlink,
  not owned by the user, or writable by the group or others) denies every
  judged `rm` as `rm_roots_untrusted`; a malformed one denies as
  `rm_roots_malformed`. `hooks.json` and `plugin.json` options are unchanged.
- Both guards' deny messages end with a fixed sentence that the deny is final
  and that nobody uses or offers a way around it, and the hints no longer
  invite one (for example the git guard's option hints now say the option is
  the person's to set) (#22). Which commands deny, ask or pass is unchanged.

No plugin change:

- The README opens with why the harness exists, what a person gets and how it
  fits together (#23); the named current tag moves to `v0.2.0` and the version
  column text to 0.2.0, which tests tie to this file and the manifests.
- `skills/_lib/standards/release.md`, the release standard, is mirrored in
  (#25), with its `.core-manifest` line.
- The sol lane's pool pin in `skills/_lib/pool-defaults.json` moves to GPT-6.1
  Sol, with the previous pin kept as available inventory (#27).
- `KNOWN-LIMITS.md` follows #22, #24 and #26: guard line references, the
  `--db` wording and the rm-roots limit.

## v0.1.6

README fixes from the third fresh-home walk. Docs only: no plugin changes
(`harness` and `rails` stay at 0.1.1), no skill or script change and no pin
move.

- Setup's plan: the README no longer says the plan can be read without
  expanding anything. In Claude Code 2.1.326 the reply can be one line with
  the plan collapsed under "Ran 1 shell command"; the README now says so and
  says ctrl+o shows it, before the question about the files.
- Ending a session with `/exit` while a build is running: the README names
  Claude Code's "Background work is running" dialog, says to choose "Exit
  and stop tasks", and says why.
- Resume: the README no longer says the skill asks the person to confirm the
  old session is gone and to choose release and resume. It says what resume
  does at the pinned skills release: after a session ended with `/exit` it
  reopens the ticket by its id and carries on, with no question; if the
  earlier session crashed, the skill still asks the person to confirm that
  session is gone before it releases the old claim. The skill is unchanged.
- Close: the README says a diff side panel may open on its own as a ticket
  closes, and that `/diff` closes it.
- Uninstall: the README says `/harness:setup uninstall` asks a yes or no
  question before it removes anything.
- The version column of `claude plugin list`: the README now also says what
  `ledger-hooks` shows, 0.4.0, the ledger release `v0.4.0` at the pinned
  commit. A test ties the number to the marketplace pin.
- The README's named current tag moves to `v0.1.6`.

## v0.1.5

README fixes from the second fresh-home walk, and a correction to the v0.1.4
notes. No plugin changes: `harness` and `rails` stay at 0.1.1.

- The install block says which tag to use: the README names the current
  release tag (`v0.1.5`), says each release moves it, and gives one
  `git ls-remote --tags` command, and the Tags page, for reading the newest.
  A test ties the named tag to the top entry of this file.
- Asking a session for a `ledger` command: the README now says to ask the
  session to paste the command's output into its reply, because Claude Code
  collapses a tool's output and a session can say the output is above when it
  cannot be seen.
- The prerequisites name a git `user.name` and `user.email`: the ticket
  skill makes commits, and without them git signs each with an address it
  makes up from the machine's name.
- The README says what to answer to the optional settings changes: the
  sandbox switch (no is safe, and what saying no gives up) and the six deny
  rules (yes is recommended, and no is safe).
- The README explains the version column of `claude plugin list`: it shows
  each plugin's own version, so `harness` and `rails` show 0.1.1 at this
  repository's tag and `sdlc` shows 0.15.0, the skills release `v1.5.0` at
  the pinned commit. A test ties the numbers to the two plugin manifests, the
  marketplace pin and this file.
- Uninstall: the README gives the one command that confirms the two rules
  files are gone, and marks `search.db` in the leftovers table as present
  only if `ledger search` ever ran.
- Correction to the v0.1.4 notes below: they said `KNOWN-LIMITS.md` "drops
  one line". That line was added and removed after v0.1.3, so against v0.1.3
  the file only gained the five lines from the rails fix.

## v0.1.4

- The `rails` git guard runs on a plain install, headless and interactive. At
  v0.1.3 its one hook read all three options, and Claude Code skips such a
  hook until every option is stored, so with nothing stored the git guard did
  not run in `claude -p` and, in an interactive session, failed and blocked
  every Bash command. `plugins/rails/hooks/hooks.json` now runs the guard
  twice: a floor hook with the defaults written in (`ask`, `ask`, `off`),
  which references no option and keeps `"onFailure": "block"`, and a hook with
  the stored options and the new `--tighten-only` argument, which speaks only
  where a stored option is stricter than its default and has no
  `onFailure`. No environment variable, and so no project setting, sets an
  option. `push_to_main` and `force_push` now take `ask` or `deny` only: `off`
  is gone, and an `off` stored from v0.1.3 now reads as `ask`. `commit_style`
  keeps `off`, `ask` and `deny`. The `rails` plugin's version moves from 0.1.0
  to 0.1.1. Someone who installed v0.1.3 moves to the new tag and installs
  `rails` again (README, "If you installed v0.1.3").
- The destructive-command guard now names `unsafe_rm`, with its hint, when it
  denies an rm that holds a home-folder spelling it does not expand (`~`,
  `~/x`, `~user/x`, `$HOME`, `$HOME/x`, `${HOME}`, `${HOME}/x`), as the
  README says. It named `unsupported_syntax`, whose hint speaks of an
  over-long or unbalanced command, which read as a misfire. The dollar
  spellings deny as `unsafe_rm` quoted or not; a quoted tilde is a literal
  name, judged like any other relative path. Only the reason changes: every
  command that denied still denies, and no silent command changes. When a
  segment that fails to parse holds any word that is a home spelling, the
  deny names `unsafe_rm`; otherwise it keeps `unsupported_syntax`. The
  `rails` plugin's version moves to 0.1.1.
- README and setup-skill fixes from the first fresh-home walk. The install
  and update lines carry the real repository URL, not a placeholder owner.
  The setup skill copies the plan into its own reply (a Bash result is
  collapsed in the terminal and goes unread) and asks for the operator name
  as a plain question the person types, never with a picker, whose
  free-text choice dismisses the question in Claude Code 2.1.326. The
  README gains a "First use" section (file an item and work it with the
  `ticket` skill, stop and resume, and the `ledger` subcommands a person
  needs) and says where the `ledger` command runs: on the PATH of a Claude
  Code session, not of the person's own shell. It explains that auto mode is
  the default permission mode in Claude Code 2.1.326, so a command that is
  said to ask can simply run, and how to reach the manual mode. It says
  that the first-run trust question highlights "No, exit". Uninstall now
  says what the remove command's output names and what it does not, counts
  `rails` among the plugins removed with the marketplace, and lists the two
  extra ledger leftovers (`search.db` and the `ledger.db.session-models`
  folder). The rails install in the README stores all three options at
  their defaults and says why: with nothing stored the git guard still
  guards, but an interactive session shows a non-blocking "Plugin option
  push_to_main isn't set" hook error. The git guard section says that in
  Claude Code's default auto mode a push was seen to run after a guard ask
  with no recorded answer, that this is not yet confirmed on a hands-off
  run, and that `deny` is the hard stop. Because the setup skill changed,
  the `harness` plugin's version moves from 0.1.0 to 0.1.1, so that a
  user's copy of the folder plugin changes with the tag.
- The marketplace's `sdlc` pin moves from skills `v1.3.0` to `v1.5.0` (the
  `sdlc` plugin at 0.15.0, commit `5abfc37a5cac57f454ab3fbae7bd407b3f7f7b33`),
  and the README's status paragraph names it; the new "First use" section
  describes the `ticket` skill from that plugin.
- `KNOWN-LIMITS.md` drops one line: the one about a project's own
  `PreToolUse` hook that returns allow for a git push, which said the git
  guard's floor holds against it only if Claude Code takes the strictest of
  several hooks' verdicts, and told the reader to assume otherwise until a
  live check showed it.

## v0.1.3

- The `rails` plugin, a second plugin in the `harness-core` marketplace
  (`plugins/rails/`), with its first hook, the destructive-command guard
  (`plugins/rails/hooks/destructive-command-guard.sh`): a `PreToolUse` hook on
  every Bash call that never allows and never asks. It prints one deny line
  with a named reason, or exits 0 with nothing on stdout and leaves the command
  to Claude Code's own permission flow. A missing program, an engine crash,
  malformed engine output, any engine stderr, an adapter fault or a signal each
  deny by name. The hook runs in exec form with `"onFailure": "block"` and a
  10-second timeout. The guard's test suites and fixtures move here from a
  private repository and run under pytest, in a new step of the CI `pytest` job
  after a preflight that fails by name when a program the guard needs is
  missing. `harness` does not depend on `rails` yet.
- The git guard in the `rails` plugin (`plugins/rails/hooks/git-guard.sh`), a
  second `PreToolUse` hook on every Bash call: it asks before a push that
  updates main or master and before a force, delete, mirror or prune push,
  and, when commit style is on, checks the first line of a commit message.
  Three options: `push_to_main` and `force_push` (default `ask`) and
  `commit_style` (default `off`), each `ask`, `deny` or `off`. It never allows;
  a push it cannot read is presumed to be both kinds, and a missing tool or a
  fault denies by name.
- The instance folder template moves into the `harness` plugin, at
  `plugins/harness/files/instance/` (a README, a `.gitignore` and a README each
  for `roadmaps/`, `decisions/` and `standards/`), and the setup skill offers it
  as an optional step: a new folder of the person's choosing, made a local git
  repository. `setup.py` gains `instance-plan` and `instance-create`, and the
  skill gains `/harness:setup instance`. The template's text changes in one
  respect: the instance folder holds markdown only, because the default tier
  keeps the ledger database under the local share folder, so the workspace
  settings walkthrough is gone. The folder is the person's: it is not in the
  setup record, and `doctor` and uninstall never touch it.
- The marketplace's `ledger-hooks` pin moves from `v0.3.1` to `v0.4.0`, and the
  README's status paragraph follows. Version `v0.3.1` declared no plugin options
  and shipped no `ledger` command, so `/harness:setup` stopped at its first
  step, `claude plugin configure`; `v0.4.0` declares `ledger_db`,
  `ledger_operator` and `ledger_harness` and ships the `ledger` command. A new
  test ties the README's named pin to the manifest.
- The setup skill in the `harness` plugin (`/harness:setup`, with `doctor` and
  `uninstall`), driving `plugins/harness/setup.py`, which gains two verbs:
  `ledger-init` makes the first ledger write, which creates the database file
  when it is absent, and `doctor` reports the placed files, the settings items,
  the stored ledger options and the database file, and writes nothing. The plan
  now also lists the lock file, the database and the first ledger write. The
  ledger options are stored under the names the ledger plugin declares
  (`ledger_db`, `ledger_operator`, `ledger_harness`); the earlier names would be
  refused by Claude Code. The CI parts of the four install tests run in the
  `scripts/tests` suite with no model, and the README now carries a newcomer
  through install, setup, check and uninstall.
- The rules default and the override starter in the `harness` plugin:
  `plugins/harness/files/harness.md` is rewritten as a person-neutral default
  (review, evidence, merge, delegated work, command shapes, cleanup, where
  people read, tool gotchas), and `plugins/harness/files/harness-local.md` now
  explains what goes in that file. A second review family applies only when the
  override names one. New tests pin the properties of both files: the starter
  is comment-only and holds no grant-shaped word, the default trips no
  no-person shape rule and names no private word, stays under a byte ceiling
  and states its core rules.
- `plugins/harness/setup.py`, the plan, apply and remove script for the
  default-tier setup: places the rules default and the override starter,
  proposes deny rules and the sandbox switch, records each addition, and
  removes exactly what it recorded. Apply and remove each hold a lock; an
  apply that fails in-process rolls back from memory; after a hard stop the
  next run refuses by name, and `KNOWN-LIMITS.md` states the promise and
  how to recover by hand. Fixture-home tests cover it, with a SIGKILL and
  an injected exception at every step.
- The marketplace's `--source` tag check (`scripts/check-marketplace.py`) asks
  the GitHub REST API which commit each external plugin's release tag names,
  with no token, instead of running `git ls-remote`, so repository-local git
  config, inherited `GIT_CONFIG_*` and a bare repository above the working
  folder can no longer steer the check. An annotated tag is followed at most 4
  hops; a tag naming a blob or tree is refused; redirects are not followed; in
  CI a proxy or CA override, or a missing `--expect-owner`, is refused before
  any request. Every python3 gate step in the CI workflow now runs under
  `python3 -I`. This change also carries the `harness-core` marketplace
  manifest, the `harness` plugin skeleton, the README install, update and
  uninstall sections and the CI `plugin-validate` job.
- `scripts/probe-default-tier-load.sh`, a read-only probe of where a rules
  file, a general-purpose subagent, a compaction and plugin options reach a
  live session, with its test; no vendored file changed. The README says
  how to run it. Load B's verdict reads the value from the subagent's own
  Bash result, and load C's ledger-call log is created before the first
  manifest and compared like any other file.
- `KNOWN-LIMITS.md`, a list of known limits that are out of scope for the
  current stage, one per line.
- Alpha preparation, no vendored file changed: an MIT `LICENSE` at the root,
  the same license as the vendored ledger; the no-person check exempts
  exactly the MIT copyright line of that file from its deny list and nothing
  else; every CI job runs on the GitHub-hosted `ubuntu-latest` runner unless
  the repository variable `CORE_CI_RUNNER` names another; the README opens
  with an alpha status block.
- First tree: 158 vendored files (27 core files,
  33 tests and fixtures, 98 ledger files) carved
  without history from commit `5d2c033e6ddd86d4ea61f7e97dd69a8b4618923c`, with `.core-manifest`, the vendored
  ledger's pin and drift check, and the commit identity check. See
  `VENDORING.md` for the carve record.
