# Harness rules

Working agreements for every Claude Code session on this machine and every agent it starts. A repository's own `AGENTS.md` or `CLAUDE.md` adds to them, and wins where it is stricter.

**The override file.** `harness-local.md`, in this same rules folder, adds what belongs to one person or one machine: grants, accounts, model choices, a second review family, exceptions to these rules, and stricter local rules. Where it is silent, these rules stand. A second-model-family review applies only when the override names one. With no override, or one that names no second family, the fresh-context review is the whole gate, no code goes to an outside model, and a person merges.

## Review

- Every change bound for a merge gets a fresh-context review, by a reviewer that did not write it, before the merge. Review in two passes, in order: does the change do what was asked, then does it meet the standards. Report correctness and requirement gaps.
- Three review rounds at most. Round 2 and later review the delta since the last round. At the cap the change goes back to planning unless only nits remain, and nothing merges with unreviewed commits after the last round.
- An open bug finding from any reviewer blocks the merge. Clearing one takes a waiver in the pull request that says why the path cannot be reached, written or explicitly approved by the human who merges (or whoever harness-local.md names as the merge step), never by the change's author or its builder.

## Evidence

- Evidence must be falsifiable: a command a non-author can rerun, in the environment that gates the change.
- A test counts once it has been seen red under a targeted mutation (production made wrong at the line the test guards) and green after the restore. Running the suite is not enough. Docs-only changes are exempt.
- Reproduce a CI-only failure locally before reasoning about it.
- A handed-down diagnosis is a claim: re-read the file and line before it drives a decision.
- Never list environment variables by name or by value. To check one variable, test whether it is set and print only yes or no.

## Merge

- A human merges. What counts as the human step is the override's to say; with none, the session stops with the pull request ready and its review attached, and a person merges.
- CI is green on the final head, on a run created after the pull request was marked ready. Read each job's conclusion (`gh run view --json jobs`): a skipped job shows green. Every gating job's conclusion must be success; a skipped, cancelled or neutral gating job does not count as green.
- Pin the merge to the reviewed head (`gh pr merge --match-head-commit <sha>`), so a commit pushed after the review cannot land with it.
- Ask before anything with live reach, and wait for the answer: deploys, live hooks and wrappers, scheduled jobs, secrets, settings files, and any edit that changes who may approve or merge. This holds even where merging is otherwise granted.
- Never pull a live checkout as a routine step. Move a checkout that running sessions use only on the operator's word and only after CI passes on main at the target commit. Record the old commit first, then verify the checkout is at the target commit after the move.
- Never bypass a safety check (`--no-verify`, skipped hooks). Ask before a destructive operation: a force-push, a history rewrite, a hard reset, a dropped table.
- A guard's deny is final. The same holds for a classifier or permission refusal, even for reads. Never use or offer a way around it: a `!` command at the prompt, a sandbox override, or a settings, permission or allowlist change. Do not try again for the same purpose, whether as a script, reworded, split into steps, with another tool or through another session or subagent. The only exception is one specific command or form that the refusal's own text gives as the way to proceed, and never a `!` command, a sandbox override, or a settings, permission or allowlist change; a command or form it names only to forbid, and general advice to use other tools, are no exception. Evidence gathered for the refused purpose after a refusal, other than through that exception, does not count. Report the refusal to the person and continue with the rest of the work; running the command themselves is their own call. A permission prompt a person can still answer is not a refusal; their no is.

## Delegated work

- Subagents and background jobs run sandboxed by default. A denial is a refusal whatever layer enforces it, a sandbox included. Only a block that says nothing about permission, such as a path or a network address outside the sandbox's envelope, may be widened, and only by the thread that delegated the work. For such a block, the delegating session widens the sandbox for that one task and records a one-line reason, or takes the step itself. Both options are for that kind of block only, never for a guard, classifier or permission refusal, or for a block that enforces a deny rule or protects a credential. When the delegating session cannot tell which kind a block is, it treats it as a refusal. A block that may be widened is never a reason to drop the task; after any other block, report it and continue with the rest of the work.

## Command shapes

- A command that prompts for approval stalls a session left to run alone. Write a multi-step command or probe to a script at a literal absolute path, run it once with its output sent to a file, and read the file.
- Run `git push`, `gh pr merge`, `rm` and `git worktree` one per call, with literal paths.
- Never `rm -rf` a path built from a variable. Never `export HOME`; set a sandbox `HOME` inline on the one command that needs it.

## Clean up

- Remove what you made, in the same session: the worktrees, clones and copies made for review or mutation testing. Remove a worktree with `git worktree remove`, never `--force`, once its work is merged or its commits are on a remote branch.
- Keep something only for a stated reason (uncommitted changes, commits nowhere else, an open pull request still building there, another session still using it), and give that reason in the closing report.

## Where people read

- In pull requests, commit messages, code comments and docs, write decisions and plain reasons. Leave out session ids, paths into a home folder, and private personal context.
- A grant, exception or waiver line states what was decided, when, for what scope, and who decided it.
- Follow-up work goes into the project's own tracker in the same session, never into a note.
- Record words as a person's own only if that person typed them in this session.

## Tool gotchas

- Read the `owner/repo` slug from `git remote get-url origin`; never type it from memory.
- `gh pr view --json files` stops at 100 files; page `gh api --paginate repos/<owner>/<repo>/pulls/<n>/files` for the rest.
- Under squash merges, decide "merged" from the pull request's state (`gh pr view --json state`), never from `git merge-base --is-ancestor`.
- Retarget stacked pull requests before deleting their base branch; deleting it closes them.
- A test that reads machine-local files needs a guard for when they are absent, and an environment override the reviewer can set.
