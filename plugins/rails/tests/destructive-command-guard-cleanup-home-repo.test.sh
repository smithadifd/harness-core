#!/bin/bash
# A registered cleanup removal whose -C operand reaches the registered
# repository through a link or an unquoted leading ~/, its refusals and its
# mutation audit. Guard inputs are inert JSON; every repository, link, home
# folder and registry is under mktemp.
set -u
LC_ALL=C

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
GUARD="$HERE/../hooks/destructive-command-guard.sh"
JQ="$(command -v jq)" || { printf 'FAIL: jq is not on PATH\n'; exit 1; }
TMP_BASE="$(mktemp -d)" || exit 1
TMP="$(cd "$TMP_BASE" && pwd -P)"
PRIMARY="$TMP/primary"
OTHER="$TMP/other"
NONREPO="$TMP/nonrepo"
GITHOME="$TMP/home"
# The HOME the guard runs with: it holds links to the two repositories.
LINK_HOME="$TMP/link-home"
REG_DIR="$TMP/seat/scratch"
REG="$REG_DIR/cleanup-items.tsv"
NO_TEMP_GUARD="$TMP/guard-no-temp-roots.sh"
sed 's|^TEMP_ROOTS=.*|TEMP_ROOTS=()|' "$GUARD" >"$NO_TEMP_GUARD" || exit 1
grep -q '^TEMP_ROOTS=()$' "$NO_TEMP_GUARD" || exit 1
FAILURES=0

cleanup_fixture() {
  chmod -R u+rwx "$TMP_BASE" 2>/dev/null || :
  rm -rf "$TMP_BASE"
}
trap cleanup_fixture EXIT

pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }
git_q() {
  HOME="$GITHOME" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
    git -c user.name=t -c user.email=t@example.invalid "$@"
}
new_repo() { # DIR
  mkdir -p "$1/sub" || exit 1
  git_q -C "$1" init -q --initial-branch=main || exit 1
  printf 'base\n' >"$1/f.txt"
  printf 'tracked\n' >"$1/sub/keep.txt"
  git_q -C "$1" add f.txt sub/keep.txt || exit 1
  git_q -C "$1" commit -qm base || exit 1
}

mkdir -p "$NONREPO" "$GITHOME" "$LINK_HOME" "$REG_DIR" "$TMP/trees"
chmod 700 "$REG_DIR"
new_repo "$PRIMARY"
new_repo "$OTHER"

WT_CLEAN="$TMP/trees/clean"
WT_E2E="$TMP/trees/end-to-end"
WT_UNREG="$TMP/trees/unregistered"
# A worktree of PRIMARY whose only registry row names OTHER.
WT_WRONG="$TMP/trees/wrong-repo"
for wt in "$WT_CLEAN" "$WT_E2E" "$WT_UNREG" "$WT_WRONG"; do
  git_q -C "$PRIMARY" worktree add -q --detach "$wt" HEAD || exit 1
done

ln -s "$PRIMARY" "$TMP/alias"
ln -s "$PRIMARY" "$LINK_HOME/primary-link"
ln -s "$OTHER" "$LINK_HOME/other-link"
ln -s "$LINK_HOME" "$TMP/home-alias"
ln -s "$WT_CLEAN" "$TMP/target-link"
# $TMP/dd-link/../primary: logically $PRIMARY, physically $TMP/dd/primary,
# another repository.
mkdir -p "$TMP/dd/inner"
new_repo "$TMP/dd/primary"
ln -s "$TMP/dd/inner" "$TMP/dd-link"
# $TMP/up/link/../primary: physically $PRIMARY, logically $TMP/up/primary,
# which does not exist.
mkdir -p "$TMP/up" "$TMP/anchor"
ln -s "$TMP/anchor" "$TMP/up/link"
# A ~ inside an absolute operand: $TMP/tl/~/primary-link reaches $PRIMARY.
mkdir -p "$TMP/tl/~"
ln -s "$PRIMARY" "$TMP/tl/~/primary-link"
# HOMEs whose own names hold a character the guard forbids but a file name
# allows. Each holds a link to the registered repository, so ~/primary-link
# under either one really reaches it: only the check of the expanded path,
# HOME included, refuses the removal.
STAR_HOME="$TMP/star*home"
BRACKET_HOME="$TMP/bracket[home"
for h in "$STAR_HOME" "$BRACKET_HOME"; do
  mkdir -p "$h" || exit 1
  ln -s "$PRIMARY" "$h/primary-link" || exit 1
done

HEADER=$'repo\tpath\tkind\tseat\trow\tcreated_at'
{
  printf '%s\n' "$HEADER"
  printf '%s\t%s\tworktree\tseat-test\tCLN1\t2026-12-01T00:00:00Z\n' "$PRIMARY" "$WT_CLEAN"
  printf '%s\t%s\tworktree\tseat-test\tCLN1\t2026-12-01T00:00:00Z\n' "$PRIMARY" "$WT_E2E"
  printf '%s\t%s\tworktree\tseat-test\tCLN1\t2026-12-01T00:00:00Z\n' "$OTHER" "$WT_WRONG"
} >"$REG"
chmod 600 "$REG"

LAST_OUTPUT=""
# SEAT, HOME and REGISTRY take __UNSET__ to leave that variable out.
run_policy() { # GUARD CWD COMMAND [SEAT] [HOME] [REGISTRY]
  local guard="$1" cwd="$2" command_data="$3" seat="${4-seat-test}" home="${5-$LINK_HOME}"
  local registry="${6-$REG}" input
  local -a env_args=(-u LANE_ROOTS_REGISTRY -u CLEANUP_SEAT -u HOME -u CLEANUP_ITEMS_REGISTRY)
  input="$($JQ -cn --arg cwd "$cwd" --arg command "$command_data" '{cwd:$cwd,command:$command}')"
  [ "$seat" = __UNSET__ ] || env_args+=("CLEANUP_SEAT=$seat")
  [ "$home" = __UNSET__ ] || env_args+=("HOME=$home")
  [ "$registry" = __UNSET__ ] || env_args+=("CLEANUP_ITEMS_REGISTRY=$registry")
  LAST_OUTPUT="$(printf '%s' "$input" | env "${env_args[@]}" \
    /bin/bash --noprofile --norc -p "$guard" --policy 2>/dev/null)"
}

# The verdict without the failed check's name: this suite's rows pin the decision
# and the reason of every removal, and test_destructive_guard_removal_detail.py
# pins the names. Only a refused worktree removal may carry one, so a detail on
# any other verdict stays and fails the exact comparison.
bare_verdict() { # VERDICT
  printf '%s' "$1" | "$JQ" -c 'if .decision == "deny" and .reason == "unsafe_worktree_remove" then del(.detail) else . end' 2>/dev/null
}

expect_policy() { # LABEL DECISION REASON GUARD CWD COMMAND [SEAT] [HOME] [REGISTRY]
  local label="$1" decision="$2" reason="$3" guard="$4" cwd="$5" command_data="$6"
  local want got
  run_policy "$guard" "$cwd" "$command_data" "${7-seat-test}" "${8-$LINK_HOME}" "${9-$REG}"
  # With the registry not armed the output is compared byte for byte.
  got="$LAST_OUTPUT"
  [ "${9-$REG}" = __UNSET__ ] || got="$(bare_verdict "$LAST_OUTPUT")"
  want="{\"decision\":\"$decision\",\"reason\":\"$reason\"}"
  if [ "$got" = "$want" ]; then pass "$label -> $decision/$reason"; else fail "$label: got '$LAST_OUTPUT', want '$want'"; fi
}
accepted() { # LABEL GUARD CWD COMMAND [SEAT] [HOME] [REGISTRY]
  expect_policy "$1" no_opinion accepted "$2" "$3" "$4" "${5-seat-test}" "${6-$LINK_HOME}" "${7-$REG}"
}
denied() { # LABEL GUARD CWD COMMAND [SEAT] [HOME] [REGISTRY]
  expect_policy "$1" deny unsafe_worktree_remove "$2" "$3" "$4" "${5-seat-test}" "${6-$LINK_HOME}" "${7-$REG}"
}

# The command words below are data for the guard: a ~ inside a double-quoted
# string is never expanded by this script.
printf '%s\n' '== a linked or home-relative repository reaches the registered row =='
accepted "linked REPO accepted" "$GUARD" "$NONREPO" "git -C $TMP/alias worktree remove $WT_CLEAN"
accepted "quoted linked REPO accepted" "$GUARD" "$NONREPO" "git -C \"$TMP/alias\" worktree remove $WT_CLEAN"
accepted "~/link accepted" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_CLEAN"
accepted "~/ naming the repository directly accepted" "$GUARD" "$NONREPO" \
  "git -C ~/primary worktree remove $WT_CLEAN" seat-test "$TMP"
accepted "~/ under a HOME reached through a link accepted" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "$TMP/home-alias"
accepted "tab-separated ~/ command accepted" "$GUARD" "$NONREPO" \
  "git	-C	~/primary-link	worktree	remove	$WT_CLEAN"
accepted "end-to-end ~/ removal accepted" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_E2E"
if git_q -C "$LINK_HOME/primary-link" worktree remove "$WT_E2E" && [ ! -e "$WT_E2E" ]; then
  pass "the accepted command removes its clean fixture worktree"
else
  fail "the accepted command did not remove its clean fixture worktree"
fi

printf '%s\n' '== the target is unchanged =='
denied "linked TARGET denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $TMP/target-link"
denied "linked TARGET with an absolute REPO denied" "$GUARD" "$NONREPO" "git -C $PRIMARY worktree remove $TMP/target-link"
denied "~ TARGET denied" "$GUARD" "$NONREPO" "git -C $PRIMARY worktree remove ~/clean" seat-test "$TMP/trees"
denied "~ TARGET with a ~ REPO denied" "$GUARD" "$NONREPO" "git -C ~/primary worktree remove ~/trees/clean" seat-test "$TMP"
denied "trailing-slash TARGET denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_CLEAN/"

printf '%s\n' '== only a bare leading ~/ of the -C operand =='
denied "quoted ~ denied" "$GUARD" "$NONREPO" "git -C \"~/primary-link\" worktree remove $WT_CLEAN"
denied "single-quoted ~ denied" "$GUARD" "$NONREPO" "git -C '~/primary-link' worktree remove $WT_CLEAN"
denied "escaped ~ denied" "$GUARD" "$NONREPO" "git -C \\~/primary-link worktree remove $WT_CLEAN"
denied "~ inside an absolute REPO denied" "$GUARD" "$NONREPO" "git -C $TMP/tl/~/primary-link worktree remove $WT_CLEAN"
denied "bare ~ denied" "$GUARD" "$NONREPO" "git -C ~ worktree remove $WT_CLEAN" seat-test "$PRIMARY"
denied "~user denied" "$GUARD" "$NONREPO" "git -C ~root/primary-link worktree remove $WT_CLEAN"
denied "a second ~ in the operand denied" "$GUARD" "$NONREPO" "git -C ~/~/primary-link worktree remove $WT_CLEAN"
# HOME is the registered repository, so ~/ alone would reach it: the
# operand is refused because ~/ with nothing after it is not admitted.
denied "~/ with nothing after it denied" "$GUARD" "$NONREPO" "git -C ~/ worktree remove $WT_CLEAN" seat-test "$PRIMARY"
denied "relative REPO denied" "$GUARD" "$TMP" "git -C primary worktree remove $WT_CLEAN"
denied "\$HOME REPO denied" "$GUARD" "$NONREPO" "git -C \$HOME/primary-link worktree remove $WT_CLEAN"
denied "\${HOME} REPO denied" "$GUARD" "$NONREPO" "git -C \${HOME}/primary-link worktree remove $WT_CLEAN"

printf '%s\n' '== the expanded operand is checked before it is resolved =='
denied "~/ with a trailing slash denied" "$GUARD" "$NONREPO" "git -C ~/primary-link/ worktree remove $WT_CLEAN"
denied "~// denied" "$GUARD" "$NONREPO" "git -C ~//primary-link worktree remove $WT_CLEAN"
denied "~/. component denied" "$GUARD" "$NONREPO" "git -C ~/./primary-link worktree remove $WT_CLEAN"
denied "~/.. component denied" "$GUARD" "$NONREPO" "git -C ~/../link-home/primary-link worktree remove $WT_CLEAN"
denied "HOME with a trailing slash denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "$LINK_HOME/"
denied "HOME with a .. component denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "$TMP/trees/../link-home"
denied "HOME whose name holds * denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "$STAR_HOME"
denied "HOME whose name holds [ denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "$BRACKET_HOME"
denied "relative HOME denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "link-home"
# The hook runs with $TMP as its working folder here, so link-home/primary-link
# really reaches the registered repository: only the check that HOME is
# absolute refuses it.
SUITE_PWD="$PWD"
cd "$TMP" || exit 1
denied "relative HOME that resolves from the hook's working folder denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "link-home"
cd "$SUITE_PWD" || exit 1
denied "HOME unset denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test __UNSET__
denied "HOME empty denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test ""
denied "~/ that does not exist denied" "$GUARD" "$NONREPO" "git -C ~/absent worktree remove $WT_CLEAN"
denied "/dir/link/../repo whose logical path is the registered repo denied" "$GUARD" "$NONREPO" \
  "git -C $TMP/dd-link/../primary worktree remove $WT_CLEAN"
denied "/dir/link/../repo whose physical path is the registered repo denied" "$NO_TEMP_GUARD" "$NONREPO" \
  "git -C $TMP/up/link/../primary worktree remove $WT_CLEAN"

printf '%s\n' '== registry row, seat and repository =='
denied "unregistered target via ~/ denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_UNREG"
# The same tree with an absolute -C is accepted by the temp-root rule: the
# denial above is the ~/ operand's, not the fixture's.
accepted "unregistered temp-root target via absolute REPO accepted by the temp-root rule" "$GUARD" "$NONREPO" \
  "git -C $PRIMARY worktree remove $WT_UNREG"
denied "unregistered target via linked REPO denied" "$NO_TEMP_GUARD" "$NONREPO" "git -C $TMP/alias worktree remove $WT_UNREG"
denied "other seat's row denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_CLEAN" seat-other
denied "other seat's row via linked REPO denied" "$GUARD" "$NONREPO" "git -C $TMP/alias worktree remove $WT_CLEAN" seat-other
expect_policy "CLEANUP_SEAT unset denies by name" deny cleanup_seat_missing "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" __UNSET__
denied "registry not armed denied" "$GUARD" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "$LINK_HOME" __UNSET__
denied "wrong-repository link denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_WRONG"
denied "wrong-repository linked REPO denied" "$NO_TEMP_GUARD" "$NONREPO" "git -C $TMP/alias worktree remove $WT_WRONG"
denied "row's repository reached by a link to it, tree of another repository, denied" "$GUARD" "$NONREPO" \
  "git -C ~/other-link worktree remove $WT_WRONG"

printf '%s\n' '== force, extra words and compound commands =='
denied "--force before target denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove --force $WT_CLEAN"
denied "--force after target denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_CLEAN --force"
denied "-f denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove -f $WT_CLEAN"
denied "two targets denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_CLEAN $WT_UNREG"
denied "compound command denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_CLEAN && echo done"
denied "redirected command denied" "$GUARD" "$NONREPO" "git -C ~/primary-link worktree remove $WT_CLEAN 2>/dev/null"
denied "git option before -C denied" "$GUARD" "$NONREPO" "git -c core.fsmonitor=false -C ~/primary-link worktree remove $WT_CLEAN"
denied "command wrapper denied" "$GUARD" "$NONREPO" "command git -C ~/primary-link worktree remove $WT_CLEAN"
denied "upper-case GIT denied" "$GUARD" "$NONREPO" "GIT -C ~/primary-link worktree remove $WT_CLEAN"
# One segment, but the segment judged is not the typed one: the leading !
# is stripped, or the git word is rewritten from its absolute spelling.
denied "negated command denied" "$GUARD" "$NONREPO" "! git -C ~/primary-link worktree remove $WT_CLEAN"
denied "absolute git spelling denied" "$GUARD" "$NONREPO" "/usr/bin/git -C ~/primary-link worktree remove $WT_CLEAN"

printf '%s\n' '== rm keeps refusing ~ =='
expect_policy "rm -rf ~/x denied" deny unsafe_rm "$GUARD" "$PRIMARY" "rm -rf ~/sub" seat-test "$PRIMARY"

printf '%s\n' '== mutation audit =='
MUT_DIR="$TMP/mutations"
mkdir -p "$MUT_DIR"
python3 -I - "$GUARD" "$MUT_DIR" <<'PY'
import pathlib
import sys

source = pathlib.Path(sys.argv[1]).read_text()
out = pathlib.Path(sys.argv[2])

def emit(name, old, new):
    if source.count(old) != 1:
        raise SystemExit(f"mutation {name}: target occurs {source.count(old)} times")
    path = out / f"{name}.sh"
    path.write_text(source.replace(old, new, 1))
    path.chmod(0o700)

emit('repo-resolution-removed',
     '  resolved="$(cd -P -- "$path" 2>/dev/null && pwd -P)" || return 2\n',
     '  resolved="$path"\n')
emit('tilde-expansion-removed',
     '      path="$home/${word#\\~/}"\n',
     '      path="$word"\n')
emit('quoted-tilde-raw-check-dropped',
     '      [ "$raw" = "$word" ] || return 1\n      case "$home" in',
     '      case "$home" in')
emit('row-repository-compare-dropped',
     '    [ "${TSV_FIELDS[0]}" = "$want_repo" ] || continue\n'
     '    [ "${TSV_FIELDS[1]}" = "$want_path" ] || continue\n'
     '    [ "${TSV_FIELDS[2]}" = worktree ] || continue\n'
     '    [ "$require_seat" -eq 0 ]',
     '    [ "${TSV_FIELDS[1]}" = "$want_path" ] || continue\n'
     '    [ "${TSV_FIELDS[2]}" = worktree ] || continue\n'
     '    [ "$require_seat" -eq 0 ]')
emit('target-link-check-dropped',
     '  has_symlink_component "$raw" && return 1\n'
     '  resolved="$(canonical_dir "$raw")" || return 2\n'
     '  [ "$resolved" = "$raw" ] || return 1\n',
     '  resolved="$(canonical_dir "$raw")" || return 2\n')
emit('tilde-admitted-in-any-word',
     r"""          '$'|'`'|"$backslash"|'~'|'*'|'?'|'['|']'|'{'|'}'|'('|')'|'<'|'>'|'|'|'&'|';'|'!'|'#'|$'\n'|$'\r') return 1 ;;""",
     r"""          '~')
            if [ "$in_word" -eq 0 ] && [ "${input:$((i + 1)):1}" = / ]; then word="${HOME:-}"; in_word=1; else return 1; fi
            ;;
          '$'|'`'|"$backslash"|'*'|'?'|'['|']'|'{'|'}'|'('|')'|'<'|'>'|'|'|'&'|';'|'!'|'#'|$'\n'|$'\r') return 1 ;;""")
emit('dot-component-refusal-dropped',
     '  case "/$path/" in */../*|*/./*) return 1 ;; esac\n',
     '')
emit('lane-rule-fed-expanded-repo',
     '      case "$repo_arg" in /*) ;; *) return 1 ;; esac\n      repo="$(canonical_dir "$repo_arg")" || return 1\n',
     '      case "$repo_arg" in \'~/\'*) repo_arg="$HOME/${repo_arg#\\~/}" ;; esac\n'
     '      case "$repo_arg" in /*) ;; *) return 1 ;; esac\n      repo="$(canonical_dir "$repo_arg")" || return 1\n')
emit('expanded-path-forbidden-chars-dropped',
     r"""  case "$path" in */|*//*|*[\*\?\[\]\{\}\$\`\\\~\!\;\&\|\<\>\(\)\#]*) return 1 ;; esac""" + '\n',
     '  case "$path" in */|*//*) return 1 ;; esac\n')
emit('home-absolute-check-dropped',
     '      case "$home" in /*) ;; *) return 1 ;; esac\n      path="$home/',
     '      path="$home/')
emit('seat-compare-dropped',
     '    [ "$require_seat" -eq 0 ] || [ "${TSV_FIELDS[3]}" = "$seat" ] || continue\n',
     '')
emit('raw-segment-dropped',
     '    elif judge_worktree_segment "$segment" "$raw_segment"; then\n',
     '    elif judge_worktree_segment "$segment" "$segment"; then\n')
PY
GENERATION_STATUS=$?
MUTANTS_READY=1
if [ "$GENERATION_STATUS" -ne 0 ]; then
  fail "mutation generation"
  MUTANTS_READY=0
fi

ALLOW_JSON='{"decision":"no_opinion","reason":"accepted"}'
DENY_JSON='{"decision":"deny","reason":"unsafe_worktree_remove"}'
# A mutant is caught only when it returns the exact verdict the dropped check
# exists to prevent. A missing or crashing mutant prints nothing and fails.
expect_mutant() { # LABEL MUTANT WANT CWD COMMAND [SEAT] [HOME]
  local label="$1" mutant="$2" want="$3"
  run_policy "$MUT_DIR/$mutant.sh" "$4" "$5" "${6-seat-test}" "${7-$LINK_HOME}"
  if [ "$(bare_verdict "$LAST_OUTPUT")" = "$want" ]; then
    printf 'RED: %s\n' "$label"
    pass "$label was caught"
  else
    fail "$label mutant did not return '$want' (got '$LAST_OUTPUT')"
  fi
}

# Without every mutant the audit is not run; the failure above is counted and
# the summary line still prints.
if [ "$MUTANTS_READY" -eq 1 ]; then
expect_mutant "raw segment dropped accepts negated primary-link command" raw-segment-dropped "$ALLOW_JSON" "$NONREPO" \
  "! git -C ~/primary-link worktree remove $WT_CLEAN"
expect_mutant "REPO resolution removed" repo-resolution-removed "$DENY_JSON" "$NONREPO" \
  "git -C $TMP/alias worktree remove $WT_CLEAN"
expect_mutant "~/ expansion removed" tilde-expansion-removed "$DENY_JSON" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN"
expect_mutant "quoted-tilde raw check dropped" quoted-tilde-raw-check-dropped "$ALLOW_JSON" "$NONREPO" \
  "git -C \"~/primary-link\" worktree remove $WT_CLEAN"
expect_mutant "row compare skips the repository" row-repository-compare-dropped "$ALLOW_JSON" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_WRONG"
expect_mutant "link check dropped for TARGET" target-link-check-dropped "$ALLOW_JSON" "$NONREPO" \
  "git -C ~/primary-link worktree remove $TMP/target-link"
expect_mutant "~ admitted in any word: rm -rf ~/x" tilde-admitted-in-any-word "$ALLOW_JSON" "$PRIMARY" \
  "rm -rf ~/sub" seat-test "$PRIMARY"
expect_mutant "~ admitted in any word: ~/x TARGET" tilde-admitted-in-any-word "$ALLOW_JSON" "$NONREPO" \
  "git -C $PRIMARY worktree remove ~/clean" seat-test "$TMP/trees"
expect_mutant ". and .. refusal dropped" dot-component-refusal-dropped "$ALLOW_JSON" "$NONREPO" \
  "git -C $TMP/up/link/../primary worktree remove $WT_CLEAN"
expect_mutant "lane rule fed the expanded REPO" lane-rule-fed-expanded-repo "$ALLOW_JSON" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_UNREG"
expect_mutant "seat compare dropped" seat-compare-dropped "$ALLOW_JSON" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-other
expect_mutant "forbidden characters dropped from the expanded path: * in HOME" \
  expanded-path-forbidden-chars-dropped "$ALLOW_JSON" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "$STAR_HOME"
expect_mutant "forbidden characters dropped from the expanded path: [ in HOME" \
  expanded-path-forbidden-chars-dropped "$ALLOW_JSON" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "$BRACKET_HOME"
cd "$TMP" || exit 1
expect_mutant "HOME-absolute check dropped: relative HOME" home-absolute-check-dropped "$ALLOW_JSON" "$NONREPO" \
  "git -C ~/primary-link worktree remove $WT_CLEAN" seat-test "link-home"
cd "$SUITE_PWD" || exit 1
fi

if [ "$FAILURES" -eq 0 ]; then
  printf '%s\n' 'ALL CLEANUP HOME-REPO TESTS PASSED'
  exit 0
fi
printf '%s TEST(S) FAILED\n' "$FAILURES"
exit 1
