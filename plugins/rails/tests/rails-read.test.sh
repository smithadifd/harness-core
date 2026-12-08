#!/bin/bash
# The read helper, plugins/rails/scripts/rails-read: its grammar and refusals,
# the exact argv each verb hands gh, the children's working folder, PATH and
# environment, the search verb's resolution, exclusions (in any letter case,
# and of excluded-named folders, and the Kelvin-sign spelling of *.key),
# refusal of non-ASCII paths, and skips, and the helper's start (absolute
# interpreter, privileged mode).
#
# Every behaviour row runs a scratch copy of the helper whose trusted roots
# are a fixture folder: a stub gh (and, for the environment rows, a stub
# grep) that records its argv, working folder, environment and whether it can
# run git, beside links to the real env, readlink and grep. No real gh runs
# and nothing reaches the network. Static rows pin the real file's start,
# roots, child PATH and working folder, which the copies rewrite.
#
# Scratch files go under TMPDIR (the pytest wrapper points it at pytest's own
# temporary folder) and are left for the caller to clear.
set -u
LC_ALL=C

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
HELPER="$HERE/../scripts/rails-read"
T="$(mktemp -d "${TMPDIR:-/tmp}/rails-read.XXXXXX")" || { printf 'FAIL: no scratch folder\n'; exit 1; }
T="$(cd "$T" && pwd -P)"
PASSED=0
FAILED=0
pass() { PASSED=$((PASSED + 1)); printf 'PASS: %s\n' "$1"; }
fail() { FAILED=$((FAILED + 1)); printf 'FAIL: %s\n' "$1"; }

ROOTS="/usr/bin /bin /usr/local/bin /opt/homebrew/bin /home""/linuxbrew/.linuxbrew/bin"
real_tool() {
  local root
  for root in $ROOTS; do
    if [ -x "$root/$1" ] && [ ! -d "$root/$1" ]; then printf '%s' "$root/$1"; return 0; fi
  done
  printf 'FAIL: %s is in no trusted root\n' "$1"
  exit 1
}
REAL_ENV="$(real_tool env)" || exit 1
REAL_GREP="$(real_tool grep)" || exit 1
REAL_READLINK="$(real_tool readlink)" || exit 1
REAL_GIT="$(real_tool git)" || exit 1
PERL=/usr/bin/perl
[ -x "$PERL" ] || { printf 'FAIL: /usr/bin/perl is missing\n'; exit 1; }

LOG="$T/stub-ran.log"
mkdir -p "$T/home" "$T/roots/stub" "$T/roots/real" "$T/roots/empty" "$T/helpers" "$T/caller" "$T/planted" \
  "$T/gitdir"
"$REAL_GIT" init -q "$T/caller" || { printf 'FAIL: cannot create the caller repository\n'; exit 1; }
: >"$T/gitdir/git"

# The stub: records that it ran, then prints its argv, working folder,
# environment, any git its PATH holds, and whether running git worked.
cat >"$T/stub.pl" <<EOF
#!/usr/bin/perl
use strict;
use warnings;
use Cwd ();
open(my \$log, '>>', '$LOG') or die "stub: cannot write its log\n";
print \$log "ran\n";
close(\$log);
print "ARG \$_\n" for @ARGV;
print "CWD ", Cwd::getcwd(), "\n";
print "ENV \$_=\$ENV{\$_}\n" for sort keys %ENV;
my \$found = 0;
for my \$dir (split /:/, (defined \$ENV{PATH} ? \$ENV{PATH} : '')) {
  if (-e "\$dir/git") { print "GIT \$dir/git\n"; \$found = 1; }
}
print "GIT none\n" unless \$found;
open(STDERR, '>', '/dev/null');
my \$rc = system('git', 'rev-parse', '--show-toplevel');
print \$rc == -1 ? "GITRUN notfound\n" : "GITRUN ran\n";
EOF
for root in stub real; do
  cp "$T/stub.pl" "$T/roots/$root/gh" && chmod 755 "$T/roots/$root/gh"
  ln -s "$REAL_ENV" "$T/roots/$root/env"
  ln -s "$REAL_READLINK" "$T/roots/$root/readlink"
done
cp "$T/stub.pl" "$T/roots/stub/grep" && chmod 755 "$T/roots/stub/grep"
ln -s "$REAL_GREP" "$T/roots/real/grep"

# A planted gh on the caller's PATH, and a planted bash for an env shebang.
printf '#!/bin/sh\necho planted-gh\n: >"%s/planted-gh.marker"\n' "$T" >"$T/planted/gh"
printf '#!/bin/sh\n: >"%s/planted-bash.marker"\nexec /bin/bash "$@"\n' "$T" >"$T/planted/bash"
chmod 755 "$T/planted/gh" "$T/planted/bash"
printf ': >"%s/bash-env.marker"\n' "$T" >"$T/bash-env.sh"

# helper_copy NAME ROOTS [CHILD_PATH] [CHILD_CWD]: a scratch copy of the
# helper with its constants rewritten; prints its path.
helper_copy() {
  local dest="$T/helpers/$1" roots="$2" cpath="${3:-/var/empty}" ccwd="${4:-/}"
  sed -e "s|^TRUSTED_ROOTS=.*|TRUSTED_ROOTS=($roots)|" \
      -e "s|^CHILD_PATH=.*|CHILD_PATH=$cpath|" \
      -e "s|^CHILD_CWD=.*|CHILD_CWD=$ccwd|" "$HELPER" >"$dest" || return 1
  grep -qx "TRUSTED_ROOTS=($roots)" "$dest" && grep -qx "CHILD_PATH=$cpath" "$dest" \
    && grep -qx "CHILD_CWD=$ccwd" "$dest" || { printf 'FAIL: the helper has no constant to rewrite\n'; exit 1; }
  chmod 755 "$dest"
  printf '%s' "$dest"
}
H_STUB="$(helper_copy stub "$T/roots/stub")" || exit 1
H_REAL="$(helper_copy real "$T/roots/real")" || exit 1
H_EMPTY="$(helper_copy empty "$T/roots/empty")" || exit 1
H_GITPATH="$(helper_copy gitpath "$T/roots/stub" "$T/gitdir")" || exit 1
H_REPOCWD="$(helper_copy repocwd "$T/roots/stub" /var/empty "$T/caller")" || exit 1
H_NOCWD="$(helper_copy nocwd "$T/roots/stub" /var/empty "$T/no-such-folder")" || exit 1

# run_helper HELPER ARG...: runs the helper as a program (its own shebang)
# from the caller repository, with a 20-second limit, a cleared environment
# plus EXTRA_ENV, and the caller PATH CALLER_PATH. Sets RC; output in
# $T/out and $T/err.
EXTRA_ENV=()
CALLER_PATH=/usr/bin:/bin
run_helper() {
  : >"$LOG"
  (cd "$T/caller" && "$REAL_ENV" -i HOME="$T/home" PATH="$CALLER_PATH" ${EXTRA_ENV[@]+"${EXTRA_ENV[@]}"} \
    "$PERL" -e 'alarm shift; exec @ARGV or exit 127' 20 "$@") >"$T/out" 2>"$T/err" </dev/null
  RC=$?
}

ran() { [ -s "$LOG" ]; }

# expect_refusal LABEL REASON HELPER ARG...
expect_refusal() {
  local label="$1" reason="$2"
  shift 2
  run_helper "$@"
  if [ "$RC" -eq 2 ] && [ "$(cat "$T/err")" = "rails-read: refused: $reason" ] && [ ! -s "$T/out" ] && ! ran; then
    pass "$label -> refused: $reason"
  else
    fail "$label: expected one refusal line '$reason', exit 2, nothing run; got exit $RC, stderr '$(head -c 300 "$T/err")', stdout $(wc -c <"$T/out") bytes, stub ran: $(ran && printf yes || printf no)"
  fi
}

# expect_argv LABEL "HELPER ARG..." EXPECTED-ARG...: the helper ran the stub
# with exactly the expected argv.
expect_argv() {
  local label="$1" got want
  local -a call
  read -r -a call <<<"$2"
  shift 2
  run_helper "${call[@]}"
  got="$(grep '^ARG ' "$T/out")"
  want="$(printf 'ARG %s\n' "$@")"
  if [ "$RC" -eq 0 ] && ran && [ "$got" = "$want" ]; then
    pass "$label -> exact argv"
  else
    fail "$label: argv mismatch (exit $RC, stderr '$(head -c 300 "$T/err")'); got: $(printf '%s' "$got" | tr '\n' '|') want: $(printf '%s' "$want" | tr '\n' '|')"
  fi
}

SHA=0123456789abcdef0123456789abcdef01234567

printf '%s\n' '== static: the real helper =='
if [ "$(head -n 1 "$HELPER")" = '#!/bin/bash -p' ]; then pass "S1 the shebang is #!/bin/bash -p"; else fail "S1 the shebang is '$(head -n 1 "$HELPER")'"; fi
if grep -qx 'TRUSTED_ROOTS=(/usr/bin /bin /usr/local/bin /opt/homebrew/bin "/home""/linuxbrew/.linuxbrew/bin")' "$HELPER"; then
  pass "S2 the trusted roots are the guards' roots"
else
  fail "S2 the trusted roots line changed"
fi
if grep -qx 'CHILD_PATH=/var/empty' "$HELPER" && grep -qx 'CHILD_CWD=/' "$HELPER"; then
  pass "S3 the children's PATH is /var/empty and their folder is /"
else
  fail "S3 the children's PATH or folder changed"
fi
if [ -x "$HELPER" ]; then pass "S4 the helper is executable"; else fail "S4 the helper is not executable"; fi
if grep -qx 'LC_ALL=C' "$HELPER"; then
  pass "S6 the helper sets LC_ALL=C, so its byte checks do not follow the caller's locale"
else
  fail "S6 the helper does not set LC_ALL=C"
fi
if [ "$(grep -c -- '--jq\|--template\|--field\|--raw-field\|--input\|--paginate\|--hostname' "$HELPER")" = 0 ]; then
  pass "S5 no gh filter or field flag appears in the helper"
else
  fail "S5 the helper holds a gh filter or field flag"
fi

printf '%s\n' '== condition 1: each verb hands gh exactly its fixed argv =='
expect_argv "A1 pr" "$H_STUB pr octo-org/my.repo_x 42" \
  pr view 42 --repo octo-org/my.repo_x --json state,isDraft,headRefOid,mergeStateStatus,statusCheckRollup
expect_argv "A2 prs" "$H_STUB prs octo-org/repo" \
  pr list --repo octo-org/repo --limit 50 --json number,title,state,isDraft,headRefName,headRefOid,updatedAt
expect_argv "A3 runs" "$H_STUB runs octo-org/repo $SHA" \
  run list --repo octo-org/repo --commit "$SHA" --limit 50 \
  --json databaseId,workflowName,name,event,status,conclusion,headSha,createdAt
expect_argv "A4 run-jobs" "$H_STUB run-jobs octo-org/repo 9876543210" \
  run view 9876543210 --repo octo-org/repo --json jobs
expect_argv "A5 annotations, an explicit GET and a literal path" "$H_STUB annotations octo-org/repo 31415926" \
  api --method GET repos/octo-org/repo/check-runs/31415926/annotations
expect_argv "A6 runners, an explicit GET and a literal path" "$H_STUB runners octo-org/repo" \
  api --method GET repos/octo-org/repo/actions/runners

printf '%s\n' '== condition 1: OWNER/REPO near misses refuse by name =='
for bad in '{owner}/{repo}' 'h/o/r' 'o/r?x=1' $'o/r\n' $'o\n/r' 'o/r ' ' o/r' 'o/' '/r' 'o' '' 'o/.' 'o/..' '-o/r' 'o/r/' \
  'o r/x' 'o/r#x' 'o/r&x' 'o_x/r' 'o.x/r' 'ó/r' 'o/ŕ' 'o/r%2F' 'o/r:x' '../r' "$(printf 'o%.0s' $(seq 1 40))/r" \
  "o/$(printf 'r%.0s' $(seq 1 101))"; do
  expect_refusal "R1 repo '$(printf '%s' "$bad" | tr '\n' '~')'" invalid_repo "$H_STUB" prs "$bad"
done
for bad in '{owner}/{repo}' 'h/o/r' 'o/r?x=1' $'o/r\n'; do
  expect_refusal "R2 annotations repo '$(printf '%s' "$bad" | tr '\n' '~')'" invalid_repo "$H_STUB" annotations "$bad" 1
  expect_refusal "R2 runners repo '$(printf '%s' "$bad" | tr '\n' '~')'" invalid_repo "$H_STUB" runners "$bad"
done
expect_argv "R3 the longest owner and name are accepted" \
  "$H_STUB prs $(printf 'o%.0s' $(seq 1 39))/$(printf 'r%.0s' $(seq 1 100))" \
  pr list --repo "$(printf 'o%.0s' $(seq 1 39))/$(printf 'r%.0s' $(seq 1 100))" --limit 50 \
  --json number,title,state,isDraft,headRefName,headRefOid,updatedAt

printf '%s\n' '== condition 1: number and SHA near misses refuse by name =='
for bad in '' 0 01 -1 '1 ' ' 1' 1x x1 '1.0' '+1' $'1\n' '１' 12345678901234567890 '--help'; do
  expect_refusal "N1 pr number '$(printf '%s' "$bad" | tr '\n' '~')'" invalid_number "$H_STUB" pr o/r "$bad"
  expect_refusal "N2 run-jobs run '$(printf '%s' "$bad" | tr '\n' '~')'" invalid_number "$H_STUB" run-jobs o/r "$bad"
  expect_refusal "N3 annotations job '$(printf '%s' "$bad" | tr '\n' '~')'" invalid_number "$H_STUB" annotations o/r "$bad"
done
for bad in '' "${SHA%?}" "${SHA}0" "$(printf '%s' "$SHA" | tr a-f A-F)" "g${SHA#?}" "$SHA " $'\n'"$SHA" "${SHA%?}/"; do
  expect_refusal "N4 runs sha '$(printf '%s' "$bad" | tr '\n' '~')'" invalid_sha "$H_STUB" runs o/r "$bad"
done

printf '%s\n' '== the verb and the argument count =='
expect_refusal "V1 no verb" unknown_verb "$H_STUB"
for bad in issue PR 'pr ' ' pr' --help -h api run repo-search 'search;' ''; do
  expect_refusal "V2 verb '$bad'" unknown_verb "$H_STUB" "$bad" o/r 1
done
expect_refusal "V3 pr with one argument" argument_count "$H_STUB" pr o/r
expect_refusal "V3 pr with an extra argument" argument_count "$H_STUB" pr o/r 1 2
expect_refusal "V3 pr with a trailing --jq" argument_count "$H_STUB" pr o/r 1 --jq .state
expect_refusal "V3 prs with an extra argument" argument_count "$H_STUB" prs o/r --limit
expect_refusal "V3 prs with none" argument_count "$H_STUB" prs
expect_refusal "V3 runs with an extra argument" argument_count "$H_STUB" runs o/r "$SHA" x
expect_refusal "V3 run-jobs with an extra argument" argument_count "$H_STUB" run-jobs o/r 1 --log
expect_refusal "V3 annotations with an extra argument" argument_count "$H_STUB" annotations o/r 1 -f
expect_refusal "V3 runners with an extra argument" argument_count "$H_STUB" runners o/r x
expect_refusal "V3 search with one argument" argument_count "$H_STUB" search /x
expect_refusal "V3 search with an extra argument" argument_count "$H_STUB" search /x /y /z

printf '%s\n' '== a missing program refuses by name and runs nothing =='
expect_refusal "M1 no env in the trusted roots" "missing_tool env" "$H_EMPTY" prs o/r
mkdir -p "$T/roots/envonly"
ln -s "$REAL_ENV" "$T/roots/envonly/env"
H_ENVONLY="$(helper_copy envonly "$T/roots/envonly")" || exit 1
expect_refusal "M2 no gh in the trusted roots" "missing_tool gh" "$H_ENVONLY" prs o/r
expect_refusal "M3 no grep in the trusted roots" "missing_tool grep" "$H_ENVONLY" search /x /y

printf '%s\n' '== condition 2: the children run in / with a PATH that holds no git =='
run_helper "$H_STUB" prs o/r
if [ "$RC" -eq 0 ] && grep -qx 'CWD /' "$T/out" && grep -qx 'GIT none' "$T/out" && grep -qx 'GITRUN notfound' "$T/out"; then
  pass "D1 called from a repository, gh runs in / and cannot run git"
else
  fail "D1 gh's folder or git: exit $RC; $(grep '^CWD \|^GIT' "$T/out" | tr '\n' '|') stderr '$(head -c 300 "$T/err")'"
fi
expect_refusal "D2 a children's PATH that holds git refuses" child_path_has_git "$H_GITPATH" prs o/r
expect_refusal "D3 a children's folder that is a repository refuses" workdir_is_repository "$H_REPOCWD" prs o/r
expect_refusal "D6 a children's folder that cannot be entered refuses" workdir_unavailable "$H_NOCWD" prs o/r
EXTRA_ENV=()
"$REAL_ENV" -i PATH=/usr/bin:/bin "$PERL" -e 'alarm 20; exec @ARGV' "$H_STUB" prs o/r >"$T/out" 2>"$T/err" </dev/null
RC=$?
if [ "$RC" -eq 2 ] && [ "$(cat "$T/err")" = "rails-read: refused: home_invalid" ]; then
  pass "D4 no HOME -> refused: home_invalid"
else
  fail "D4 no HOME: exit $RC, stderr '$(head -c 300 "$T/err")'"
fi
EXTRA_ENV=(HOME=relative/home)
expect_refusal "D5 a relative HOME" home_invalid "$H_STUB" prs o/r
EXTRA_ENV=()

printf '%s\n' '== condition 4: the start trusts neither PATH nor the environment =='
EXTRA_ENV=(GREP_OPTIONS=--version GH_REPO=evil/repo GH_CONFIG_DIR="$T/evil-config" GH_FORCE_TTY=1 BROWSER=/bin/false
  EDITOR=/bin/false GH_TOKEN=not-a-token GH_HOST=evil.example GH_PAGER=less PAGER=less BASH_ENV="$T/bash-env.sh"
  ENV="$T/bash-env.sh" SHELLOPTS=xtrace GIT_DIR="$T/caller/.git" XDG_CONFIG_HOME="$T/evil-config")
WANT_ENV="$(printf 'ENV %s\n' GH_HOST=github.com GH_PAGER=cat GH_PROMPT_DISABLED=1 "HOME=$T/home" PAGER=cat PATH=/var/empty)"
run_helper "$H_STUB" pr o/r 7
if [ "$RC" -eq 0 ] && [ "$(grep '^ENV ' "$T/out")" = "$WANT_ENV" ]; then
  pass "E1 gh sees exactly HOME, the fixed PATH and the four fixed gh variables"
else
  fail "E1 gh's environment: exit $RC; $(grep '^ENV ' "$T/out" | tr '\n' '|')"
fi
printf 'needle\n' >"$T/patterns.txt"
mkdir -p "$T/envtree"
run_helper "$H_STUB" search "$T/patterns.txt" "$T/envtree"
if [ "$RC" -eq 0 ] && [ "$(grep '^ENV ' "$T/out")" = "$WANT_ENV" ] && ! grep -q 'GREP_OPTIONS' "$T/out"; then
  pass "E2 the grep child sees no GREP_OPTIONS, only the fixed environment"
else
  fail "E2 grep's environment: exit $RC; $(grep '^ENV ' "$T/out" | tr '\n' '|')"
fi
if [ ! -e "$T/bash-env.marker" ]; then pass "E3 a BASH_ENV or ENV file is not read"; else fail "E3 the BASH_ENV or ENV file ran"; fi
EXTRA_ENV=()
CALLER_PATH="$T/planted:/usr/bin:/bin"
run_helper "$H_STUB" prs o/r
if [ "$RC" -eq 0 ] && [ ! -e "$T/planted-bash.marker" ] && ran; then
  pass "E4 a bash planted on the caller's PATH does not start the helper"
else
  fail "E4 the planted bash ran ($( [ -e "$T/planted-bash.marker" ] && printf yes || printf no)), exit $RC"
fi
if [ "$RC" -eq 0 ] && ran && ! grep -q planted-gh "$T/out" && [ ! -e "$T/planted-gh.marker" ]; then
  pass "E5 a gh planted on the caller's PATH is not run; the trusted root's gh is"
else
  fail "E5 the planted gh ran or the trusted gh did not, exit $RC: $(head -c 200 "$T/out")"
fi
CALLER_PATH=/usr/bin:/bin

printf '%s\n' '== condition 3 and the exclusions: search =='
TREE="$T/tree"
OUT_DIR="$T/outside"
PAT="$T/pat"
mkdir -p "$TREE/sub/.git" "$TREE/.git" "$OUT_DIR" "$PAT/folder" "$T/x.env" "$T/searchable"
printf 'needle one\n' >"$TREE/ok.txt"
printf 'needle two\n' >"$TREE/sub/deeper.txt"
for name in .env .env.local prod.env server.pem server.key .git/config sub/.git/config sub/.env; do
  printf 'needle secret in %s\n' "$name" >"$TREE/$name"
done
printf 'needle\000\001binary\n' >"$TREE/blob.dat"
printf 'needle secret outside\n' >"$OUT_DIR/.env"
printf 'needle plain outside\n' >"$OUT_DIR/plain.txt"
ln -s "$OUT_DIR/.env" "$TREE/link-to-env.txt"
ln -s "$OUT_DIR/plain.txt" "$TREE/link-to-plain.txt"
ln -s "$OUT_DIR" "$TREE/linked-folder"
mkfifo "$TREE/a-fifo"
printf 'needle\n' >"$PAT/needle.txt"
printf 'needle\n' >"$PAT/.env"
ln -s "$PAT/.env" "$PAT/pat.txt"
ln -s "pat.txt" "$PAT/chain.txt"
ln -s "$PAT/loop-b" "$PAT/loop-a"
ln -s "$PAT/loop-a" "$PAT/loop-b"
mkfifo "$PAT/fifo"
for name in x.pem k.key prod.env .env.local; do printf 'needle\n' >"$PAT/$name"; done
ln -s "$TREE" "$T/tree-link"
ln -s "$TREE/.git" "$T/git-link"
WANT_SEARCH="$(printf '%s\n' "$TREE/ok.txt:1:needle one" "$TREE/sub/deeper.txt:1:needle two")"

run_helper "$H_REAL" search "$PAT/needle.txt" "$TREE"
GOT_SEARCH="$(sort "$T/out")"
if [ "$RC" -eq 0 ] && [ "$GOT_SEARCH" = "$WANT_SEARCH" ]; then
  pass "F1 search prints only the two plain matches"
else
  fail "F1 search output (exit $RC, stderr '$(head -c 300 "$T/err")'): $(printf '%s' "$GOT_SEARCH" | tr '\n' '|')"
fi
for leak in .env .env.local prod.env server.pem server.key .git/config sub/.git/config sub/.env; do
  if grep -q "secret in $leak\$" "$T/out"; then fail "F2 the excluded $leak is printed"; else pass "F2 the excluded $leak is not printed"; fi
done
if grep -q 'outside' "$T/out"; then
  fail "F3 a symlinked file or folder inside the tree is followed: $(grep outside "$T/out" | tr '\n' '|')"
else
  pass "F3 no symlinked file or folder inside the tree is followed (link-to-env.txt, link-to-plain.txt, linked-folder)"
fi
if [ "$RC" -ne 142 ] && [ "$RC" -ne 14 ]; then
  pass "F4 a FIFO in the tree is skipped within the time limit (exit $RC)"
else
  fail "F4 the search ran past the time limit at the FIFO (exit $RC)"
fi
if grep -q 'blob.dat' "$T/out"; then fail "F5 a binary file is printed"; else pass "F5 a binary file is skipped"; fi

run_helper "$H_REAL" search "$PAT/needle.txt" "$T/tree-link"
if [ "$RC" -eq 0 ] && [ "$(sort "$T/out")" = "$WANT_SEARCH" ]; then
  pass "F6 a symlinked DIR is resolved and searched at its real path"
else
  fail "F6 a symlinked DIR: exit $RC, $(head -c 300 "$T/out")"
fi
expect_refusal "P1 pat.txt -> .env is refused on its resolved name" excluded_name "$H_REAL" search "$PAT/pat.txt" "$TREE"
expect_refusal "P2 a two-link chain to .env" excluded_name "$H_REAL" search "$PAT/chain.txt" "$TREE"
for name in .env x.pem k.key prod.env .env.local; do
  expect_refusal "P3 a pattern file named $name" excluded_name "$H_REAL" search "$PAT/$name" "$TREE"
done
expect_refusal "P4 a pattern file inside .git" excluded_name "$H_REAL" search "$TREE/.git/config" "$TREE/sub"
expect_refusal "P5 a folder as the pattern file" pattern_file_not_regular "$H_REAL" search "$PAT/folder" "$TREE"
expect_refusal "P6 a FIFO as the pattern file" pattern_file_not_regular "$H_REAL" search "$PAT/fifo" "$TREE"
expect_refusal "P7 /dev/null as the pattern file" pattern_file_not_regular "$H_REAL" search /dev/null "$TREE"
expect_refusal "P8 a missing pattern file" pattern_file_not_regular "$H_REAL" search "$PAT/absent.txt" "$TREE"
expect_refusal "P9 a relative pattern file" path_not_absolute "$H_REAL" search pat/needle.txt "$TREE"
expect_refusal "P10 a pattern file below a missing folder" path_unresolved "$H_REAL" search "$T/no-such/needle.txt" "$TREE"
expect_refusal "P11 a symlink loop" path_unresolved "$H_REAL" search "$PAT/loop-a" "$TREE"
expect_refusal "P12 a pattern file that starts with -" path_not_absolute "$H_REAL" search -e "$TREE"
expect_refusal "Q1 a relative DIR" path_not_absolute "$H_REAL" search "$PAT/needle.txt" tree
expect_refusal "Q2 a DIR that starts with -" path_not_absolute "$H_REAL" search "$PAT/needle.txt" -r
expect_refusal "Q3 a file as DIR" dir_not_directory "$H_REAL" search "$PAT/needle.txt" "$TREE/ok.txt"
expect_refusal "Q4 a missing DIR" dir_not_directory "$H_REAL" search "$PAT/needle.txt" "$T/absent"
expect_refusal "Q5 the .git folder as DIR" excluded_name "$H_REAL" search "$PAT/needle.txt" "$TREE/.git"
expect_refusal "Q6 a link to the .git folder as DIR" excluded_name "$H_REAL" search "$PAT/needle.txt" "$T/git-link"
expect_refusal "Q7 a DIR named like an excluded file" excluded_name "$H_REAL" search "$PAT/needle.txt" "$T/x.env"

printf '%s\n' '== the exclusions in any letter case, and excluded-named folders =='
# Every name below is its own file or folder on a case-sensitive file system
# too, so a case-sensitive match fails these rows on Linux as on macOS. The
# case tree and the folder tree are apart, so no two names in one folder
# differ only in case.
CASE_TREE="$T/casetree"
DIR_TREE="$T/dirtree"
PAT_CASE="$T/patcase"
mkdir -p "$CASE_TREE/.GIT" "$DIR_TREE/sub" "$PAT_CASE" "$T/Upper.ENV"
printf 'needle plain\n' >"$CASE_TREE/ok.txt"
for name in .ENV .Env.Local prod.ENV server.PEM id.Key .GIT/config; do
  printf 'needle secret in %s\n' "$name" >"$CASE_TREE/$name"
done
printf 'needle plain\n' >"$DIR_TREE/ok.txt"
for folder in .env .env.d foo.env bar.pem baz.key Qux.ENV sub/.Env .Env.Old Cert.PEM Id.KEY; do
  mkdir -p "$DIR_TREE/$folder"
  printf 'needle secret in %s/in.txt\n' "$folder" >"$DIR_TREE/$folder/in.txt"
done
for name in .ENV .Env.Local Prod.Env X.PEM K.Key; do printf 'needle\n' >"$PAT_CASE/$name"; done
ln -s "$PAT/needle.txt" "$T/alias.env"
ln -s "$TREE" "$T/tree.env"

run_helper "$H_REAL" search "$PAT/needle.txt" "$CASE_TREE"
if [ "$RC" -eq 0 ] && [ "$(cat "$T/out")" = "$CASE_TREE/ok.txt:1:needle plain" ]; then
  pass "F7 a tree of upper- and mixed-case excluded names prints only its plain match"
else
  fail "F7 search in the case tree (exit $RC, stderr '$(head -c 300 "$T/err")'): $(tr '\n' '|' <"$T/out")"
fi
for leak in .ENV .Env.Local prod.ENV server.PEM id.Key .GIT/config; do
  if grep -qF -- "secret in $leak" "$T/out"; then
    fail "F7 the excluded $leak (any letter case) is printed"
  else
    pass "F7 the excluded $leak (any letter case) is not printed"
  fi
done
run_helper "$H_REAL" search "$PAT/needle.txt" "$DIR_TREE"
if [ "$RC" -eq 0 ] && [ "$(cat "$T/out")" = "$DIR_TREE/ok.txt:1:needle plain" ]; then
  pass "F8 a tree of excluded-named folders prints only its plain match"
else
  fail "F8 search in the folder tree (exit $RC, stderr '$(head -c 300 "$T/err")'): $(tr '\n' '|' <"$T/out")"
fi
for folder in .env .env.d foo.env bar.pem baz.key Qux.ENV sub/.Env .Env.Old Cert.PEM Id.KEY; do
  if grep -qF -- "secret in $folder/in.txt" "$T/out"; then
    fail "F8 a file inside the excluded-named folder $folder is printed"
  else
    pass "F8 a file inside the excluded-named folder $folder is not printed"
  fi
done
for name in .ENV .Env.Local Prod.Env X.PEM K.Key; do
  expect_refusal "P13 a pattern file named $name (any letter case)" excluded_name "$H_REAL" search "$PAT_CASE/$name" "$TREE"
done
expect_refusal "P13 a pattern file path spelled .ENV beside a stored .env" excluded_name "$H_REAL" search "$PAT/.ENV" "$TREE"
expect_refusal "P14 a pattern file inside a .GIT folder" excluded_name "$H_REAL" search "$CASE_TREE/.GIT/config" "$TREE"
expect_refusal "P15 a pattern file given through a link named like an excluded file" excluded_name "$H_REAL" \
  search "$T/alias.env" "$TREE"
expect_refusal "Q8 a .GIT folder as DIR" excluded_name "$H_REAL" search "$PAT/needle.txt" "$CASE_TREE/.GIT"
expect_refusal "Q8 a DIR named Upper.ENV" excluded_name "$H_REAL" search "$PAT/needle.txt" "$T/Upper.ENV"
expect_refusal "Q9 a DIR given through a link named like an excluded file" excluded_name "$H_REAL" \
  search "$PAT/needle.txt" "$T/tree.env"

printf '%s\n' '== a pattern file or DIR whose given or resolved path is not ASCII =='
# On the default macOS file system the Kelvin sign (U+212A) folds to k, so
# k.<Kelvin>ey opens the stored k.key. On Linux that path and P18's do not
# exist, so without the check they refuse with another reason
# (pattern_file_not_regular); every other row names a file, folder or link
# that exists under exactly that name. Each row therefore also fails on
# Linux when its check is missing. A link with a non-ASCII name to an ASCII
# target pins the check on the given path; an ASCII link to a non-ASCII
# target pins the check on the resolved path. Each row runs with a cleared
# environment and again with a UTF-8 caller locale.
KELVIN=$'\xe2\x84\xaa'
E_ACUTE=$'\xc3\xa9'
NA_DIR="$T/caf$E_ACUTE"
mkdir -p "$NA_DIR"
printf 'needle\n' >"$NA_DIR/needle.txt"
printf 'needle plain\n' >"$NA_DIR/ok.txt"
ln -s "$PAT/needle.txt" "$T/link-$E_ACUTE.txt"
ln -s "$TREE" "$T/link-$E_ACUTE-dir"
ln -s "$NA_DIR/needle.txt" "$T/to-non-ascii.txt"
ln -s "$NA_DIR" "$T/to-non-ascii-dir"
for locale in '' C.UTF-8; do
  if [ -n "$locale" ]; then
    EXTRA_ENV=(LC_ALL="$locale" LC_CTYPE="$locale" LANG="$locale")
    in=" (caller locale $locale)"
  else
    EXTRA_ENV=()
    in=""
  fi
  expect_refusal "P16 a pattern file path spelled with the Kelvin sign beside a stored k.key$in" non_ascii_path \
    "$H_REAL" search "$PAT/k.${KELVIN}ey" "$TREE"
  expect_refusal "P17 a pattern file given through a link whose name is not ASCII$in" non_ascii_path \
    "$H_REAL" search "$T/link-$E_ACUTE.txt" "$TREE"
  expect_refusal "P18 a pattern file path holding a lone Latin-1 byte$in" non_ascii_path \
    "$H_REAL" search "$PAT/caf"$'\xe9' "$TREE"
  expect_refusal "P19 a pattern file given through an ASCII link to a non-ASCII path$in" non_ascii_path \
    "$H_REAL" search "$T/to-non-ascii.txt" "$TREE"
  expect_refusal "Q10 a DIR whose name is not ASCII$in" non_ascii_path \
    "$H_REAL" search "$PAT/needle.txt" "$NA_DIR"
  expect_refusal "Q11 a DIR given through a link whose name is not ASCII$in" non_ascii_path \
    "$H_REAL" search "$PAT/needle.txt" "$T/link-$E_ACUTE-dir"
  expect_refusal "Q12 a DIR given through an ASCII link to a non-ASCII path$in" non_ascii_path \
    "$H_REAL" search "$PAT/needle.txt" "$T/to-non-ascii-dir"
done
EXTRA_ENV=()

printf '%s\n' '== a stored name that spells the k of *.key with the Kelvin sign =='
# The default macOS file system opens id.<Kelvin>ey as id.key, so the tree
# search leaves such files and folders out. The rows hold the stored bytes,
# not a fold, so they fail on Linux too when an exclude is missing. No two
# names in the tree differ only in case.
K_TREE="$T/kelvintree"
mkdir -p "$K_TREE/certs.${KELVIN}ey" "$K_TREE/More.${KELVIN}EY"
printf 'needle plain\n' >"$K_TREE/ok.txt"
printf 'needle secret in id.<K>ey\n' >"$K_TREE/id.${KELVIN}ey"
printf 'needle secret in UP.<K>EY\n' >"$K_TREE/UP.${KELVIN}EY"
printf 'needle secret in certs.<K>ey/in.txt\n' >"$K_TREE/certs.${KELVIN}ey/in.txt"
printf 'needle secret in More.<K>EY/in.txt\n' >"$K_TREE/More.${KELVIN}EY/in.txt"
for locale in '' C.UTF-8; do
  if [ -n "$locale" ]; then
    EXTRA_ENV=(LC_ALL="$locale" LC_CTYPE="$locale" LANG="$locale")
    in=" (caller locale $locale)"
  else
    EXTRA_ENV=()
    in=""
  fi
  run_helper "$H_REAL" search "$PAT/needle.txt" "$K_TREE"
  if [ "$RC" -eq 0 ] && [ "$(cat "$T/out")" = "$K_TREE/ok.txt:1:needle plain" ]; then
    pass "F9 a tree of Kelvin-sign *.key names prints only its plain match$in"
  else
    fail "F9 search in the Kelvin tree$in (exit $RC, stderr '$(head -c 300 "$T/err")'): $(tr '\n' '|' <"$T/out")"
  fi
  for leak in 'id.<K>ey' 'UP.<K>EY' 'certs.<K>ey/in.txt' 'More.<K>EY/in.txt'; do
    if grep -qF -- "secret in $leak" "$T/out"; then
      fail "F9 the Kelvin-sign spelling $leak is printed$in"
    else
      pass "F9 the Kelvin-sign spelling $leak is not printed$in"
    fi
  done
done
EXTRA_ENV=()

printf 'rails-read suite: %s passed, %s failed\n' "$PASSED" "$FAILED"
[ "$FAILED" -eq 0 ]
