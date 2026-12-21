#!/bin/bash
# The read helper and the guard hooks: each helper-shaped call gets no
# opinion from the destructive-command guard and the git guard in their
# --policy mode, and neither hook file names the helper. The helper is a
# first choice for reads, never something a hook treats differently.
# Command strings are inert JSON data and are never executed.
set -u
LC_ALL=C

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
DCG="$HERE/../hooks/destructive-command-guard.sh"
GG="$HERE/../hooks/git-guard.sh"
HELPER="$HERE/../scripts/rails-read"
T="$(mktemp -d "${TMPDIR:-/tmp}/rails-read-pin.XXXXXX")" || { printf 'FAIL: no scratch folder\n'; exit 1; }
T="$(cd "$T" && pwd -P)"
JQ=""
for root in /usr/bin /bin /usr/local/bin /opt/homebrew/bin "/home""/linuxbrew/.linuxbrew/bin"; do
  if [ -x "$root/jq" ] && [ ! -d "$root/jq" ]; then JQ="$root/jq"; break; fi
done
[ -n "$JQ" ] || { printf 'FAIL: jq is in no trusted root\n'; exit 1; }
PASSED=0
FAILED=0
pass() { PASSED=$((PASSED + 1)); printf 'PASS: %s\n' "$1"; }
fail() { FAILED=$((FAILED + 1)); printf 'FAIL: %s\n' "$1"; }

mkdir -p "$T/home" "$T/plain" "$T/repo"
git init -q "$T/repo" || { printf 'FAIL: cannot create the fixture repository\n'; exit 1; }
SHA=0123456789abcdef0123456789abcdef01234567

CALLS=()
for prefix in "$HELPER" rails-read; do
  CALLS+=("$prefix pr octo-org/repo 12"
          "$prefix prs octo-org/repo"
          "$prefix runs octo-org/repo $SHA"
          "$prefix run-jobs octo-org/repo 9876543210"
          "$prefix annotations octo-org/repo 31415926"
          "$prefix runners octo-org/repo"
          "$prefix search $T/patterns.txt $T/repo")
done

# policy GUARD CWD COMMAND [OPTION...]: the guard's --policy verdict.
policy() {
  local guard="$1" cwd="$2" command="$3" input
  shift 3
  input="$("$JQ" -cn --arg cwd "$cwd" --arg command "$command" '{cwd:$cwd,command:$command}')"
  (cd "$T" && printf '%s' "$input" | /usr/bin/env -i HOME="$T/home" PATH="$PATH" \
    /bin/bash --noprofile --norc -p "$guard" --policy "$@" 2>/dev/null)
}

printf '%s\n' '== each helper-shaped call: no opinion in --policy mode =='
for cwd in "$T/plain" "$T/repo"; do
  for call in "${CALLS[@]}"; do
    out="$(policy "$DCG" "$cwd" "$call")"
    decision="$(printf '%s' "$out" | "$JQ" -er '.decision' 2>/dev/null || printf invalid)"
    if [ "$decision" = no_opinion ]; then
      pass "H1 destructive-command guard, $call (cwd ${cwd##*/}) -> no_opinion"
    else
      fail "H1 destructive-command guard, $call (cwd ${cwd##*/}): expected no_opinion, got $out"
    fi
    for options in "ask ask off" "deny deny deny"; do
      set -- $options
      out="$(policy "$GG" "$cwd" "$call" --push-to-main "$1" --force-push "$2" --commit-style "$3")"
      decision="$(printf '%s' "$out" | "$JQ" -er '.decision' 2>/dev/null || printf invalid)"
      if [ "$decision" = no_opinion ]; then
        pass "H2 git guard ($options), $call (cwd ${cwd##*/}) -> no_opinion"
      else
        fail "H2 git guard ($options), $call (cwd ${cwd##*/}): expected no_opinion, got $out"
      fi
    done
  done
done

printf '%s\n' '== neither hook names the helper =='
for guard in "$DCG" "$GG" "$HERE/../hooks/hooks.json"; do
  if grep -q 'rails-read' "$guard"; then fail "H3 ${guard##*/} names the helper"; else pass "H3 ${guard##*/} does not name the helper"; fi
done

printf 'rails-read hook-pin suite: %s passed, %s failed\n' "$PASSED" "$FAILED"
[ "$FAILED" -eq 0 ]
