#!/bin/bash
# The destructive-command guard's read-only pre-check (readonly_gate), through
# the engine's --policy mode. Rows:
#   A  accepted texts: a command that holds a removal word and that the hook
#      today denies gets no opinion (not_explicit_operation) with no stderr
#   R  refused texts, at least one per refused form of the grammar and per
#      leak class: the verdict and the stderr record equal the base hook's
#   S  static checks on readonly_gate, its wrapper and the run_policy line
#   D  dual-shell rows: accepted texts run under bash and zsh with stub
#      programs on a scratch PATH; both shells start the same programs, and
#      where a glob matches nothing zsh starts no program bash does not
#   T  timing: the gate adds under 0.5 s to a worst-case 6000-byte text
# The base hook is this hook with the run_policy line put back as it was
# before the pre-check (the gate's functions stay, uncalled), so a refused
# row must give the base hook's verdict byte for byte. Command strings are
# inert JSON data fed to the hook; only the D rows run a text in a shell,
# and only after the hook has accepted it, with every listed program a stub.
# READONLY_GATE_TEST_GUARD names another copy of the hook to test.
set -u
LC_ALL=C

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
GUARD="${READONLY_GATE_TEST_GUARD:-$HERE/../hooks/destructive-command-guard.sh}"
JQ="$(command -v jq)" || { printf 'FAIL: jq is not on PATH\n'; exit 1; }
TEST_ROOT="$(mktemp -d "$(cd /tmp && pwd -P)/destructive-guard-readonly.XXXXXX")" || exit 1
WORKTREE="$TEST_ROOT/worktree"
BASE_GUARD="$TEST_ROOT/guard-base.sh"
STDERR_FILE="$TEST_ROOT/stderr"

FAILURES=0
pass() { printf 'PASS: %s\n' "$1"; }
fail() { printf 'FAIL: %s\n' "$1"; FAILURES=$((FAILURES + 1)); }

mkdir -p "$WORKTREE" "$TEST_ROOT/githome" || exit 1
HOME="$TEST_ROOT/githome" git init -q "$WORKTREE" || exit 1
printf 'x\n' >"$WORKTREE/f.txt"

CHANGED_LINE='  if ! removal_word_in_text "$command_raw" || readonly_gate_accepts "$command_raw"; then'
BASE_LINE='  if ! removal_word_in_text "$command_raw"; then'
derive_base() {
  local line found=0
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
      '  if ! removal_word_in_text "$command_raw"'*'; then')
        found=$((found + 1))
        line="$BASE_LINE"
        ;;
    esac
    printf '%s\n' "$line"
  done <"$GUARD" >"$BASE_GUARD"
  [ "$found" -eq 1 ]
}
derive_base || { printf 'FAIL: the run_policy removal-word line is not in the hook exactly once\n'; exit 1; }

P_OUT=""
P_ERR=""
policy() { # HOOK TEXT: sets P_OUT, and P_ERR (stderr with each line's timestamp field removed)
  local line
  P_OUT="$("$JQ" -cn --arg cwd "$WORKTREE" --arg command "$2" '{cwd:$cwd,command:$command}' \
    | (cd "$WORKTREE" && HOME="$TEST_ROOT/githome" /usr/bin/env -u BASH_ENV -u ENV /bin/bash --noprofile --norc -p "$1" --policy 2>"$STDERR_FILE"))"
  P_ERR=""
  while IFS= read -r line || [ -n "$line" ]; do
    P_ERR="$P_ERR${line#* }"$'\n'
  done <"$STDERR_FILE"
}

NO_OPINION='{"decision":"no_opinion","reason":"not_explicit_operation"}'
accepted() { # TEXT: 0 when the base hook denies TEXT and the hook gives no opinion with no stderr
  local base_out
  policy "$BASE_GUARD" "$1"
  base_out="$P_OUT"
  policy "$GUARD" "$1"
  case "$base_out" in '{"decision":"deny",'*) ;; *) ACCEPT_WHY="the row does not exercise the pre-check: the base hook gives ${base_out:-nothing}"; return 1 ;; esac
  if [ "$P_OUT" = "$NO_OPINION" ] && [ -z "$P_ERR" ]; then
    ACCEPT_WHY="base $base_out"
    return 0
  fi
  ACCEPT_WHY="expected $NO_OPINION with no stderr, got ${P_OUT:-nothing} stderr=${P_ERR//$'\n'/ } (base $base_out)"
  return 1
}
accept() { # ID TEXT
  if accepted "$2"; then pass "$1 accepted -> no opinion ($ACCEPT_WHY)"; else fail "$1: $ACCEPT_WHY"; fi
}
refuse() { # ID TEXT
  local base_out base_err
  policy "$BASE_GUARD" "$2"
  base_out="$P_OUT"
  base_err="$P_ERR"
  policy "$GUARD" "$2"
  case "$base_out" in
    '{"decision":"deny",'*) ;;
    *) fail "$1: the row does not exercise the pre-check: the base hook gives ${base_out:-nothing}"; return ;;
  esac
  if [ "$P_OUT" = "$base_out" ] && [ "$P_ERR" = "$base_err" ]; then
    pass "$1 refused -> the base hook's verdict $P_OUT"
  else
    fail "$1: the verdict differs from the base hook: got ${P_OUT:-nothing} stderr=${P_ERR//$'\n'/ }, base $base_out stderr=${base_err//$'\n'/ }"
  fi
}

printf '%s\n' '== A: accepted texts =='
accept A1 "grep -E 'a|rm' f.txt"
accept A2 "egrep 'a|rm' f.txt"
accept A3 "fgrep 'a;rm' f.txt"
accept A4 "cat f.txt | grep 'a|rm'"
accept A5 "head -n 5 f.txt | grep -c 'a|rm'"
accept A6 "tail -n 5 f.txt | grep 'a|rm'"
accept A7 "wc -l f.txt | grep 'a|rm'"
accept A8 "cut -d '|' -f 2 f.txt | grep -v 'rm -f'"
accept A9 "tr -d 'a|rm'"
accept A10 "ls -la | grep 'a|rm'"
accept A11 "echo 'a|rm'"
# A12 is retired: jq left the program table, so its text is R147.
accept A13 "pwd; echo 'a|rm'"
accept A14 "cd /tmp && grep -n 'a|rm' f.txt"
accept A15 "cd '/tmp/a dir'; grep 'a|rm' f.txt"
accept A16 'cd "/tmp" && grep '"'a|rm'"' f.txt'
accept A17 "cd /tmp; ls -la | grep 'a|rm'"
accept A18 "grep -E 'a;rm' f.txt"
accept A19 'grep "a|rm" f.txt'
accept A20 "grep 'a|rm' f.txt 2>/dev/null"
accept A21 "grep 'a|rm' f.txt 2>&1 | head -n 3"
accept A22 "grep 'a|rm' f.txt 2>&1|head -n 3"
accept A23 "egrep -c 'a|rm' f.txt 2>/dev/null; fgrep -n 'b;rm' f.txt 2>&1"
accept A24 'grep "$PATTERN" '"'a|rm'"' f.txt'
accept A25 'grep "x$HOME/y|rm" f.txt'
accept A26 'grep "$_x1|rm" f.txt'
accept A27 'echo "cost $ 5|rm"'
accept A28 'echo "a|rm$"'
accept A29 'echo "a$B"x '"'a|rm'"
accept A30 "grep -l 'a|rm' *.txt"
accept A31 "ls ?.txt | grep 'a|rm'"
accept A32 $'grep \'a|rm\' f.txt\n\nhead -n 1 f.txt'
accept A33 $'grep \'a|rm\' f.txt |\nhead -n 2'
accept A34 $'grep -q x f.txt &&\ngrep \'a|rm\' f.txt'
accept A35 $'grep -q x f.txt ||\n\ngrep \'a|rm\' f.txt'
accept A36 "grep 'a|rm' f.txt;"
accept A37 $'grep \'a|rm\' f.txt\n'
accept A38 'grep "a\.x|rm" f.txt'
accept A39 $'grep\t\'a|rm\'\tf.txt'
accept A40 $'echo \'a\trm|b\''
accept A41 $'echo \'a\nrm|b\''
accept A42 "echo ''=x 'a|rm'"
accept A43 "grep --color=never 'a|rm' f.txt"
accept A44 "ls /usr/bin/rmdir 'rm|x'"
accept A45 'grep "'"'a|rm'"'" f.txt'
accept A46 "cat f.txt | grep -o 'x\\|rm' | wc -l"
accept A47 "echo '~|rm'"
accept A48 "grep -e 'a|rm' -- f.txt"
accept A49 "cd /tmp && ls -la | grep 'a|rm'"

printf '%s\n' '== R: refused texts keep the base verdict =='
# 3.1 bytes
refuse R1 $'grep \'\xc3\xa9|rm\' f.txt'
refuse R2 $'grep \'a|rm\' f.txt\r'
# 3.2 unquoted bytes
refuse R3 "grep x\\;grep 'a|rm' f.txt"
refuse R4 $'grep \'a|rm\' \\\ngrep f.txt'
refuse R5 "grep \$X 'a|rm'"
refuse R6 "grep \`id\` 'a|rm'"
refuse R7 "grep 'a|rm' (f.txt)"
refuse R8 "grep 'a|rm' {a,b}.txt"
refuse R9 "ls [ab].txt | grep 'a|rm'"
refuse R10 "grep 'a|rm' < f.txt"
refuse R11 "grep 'a|rm' f.txt > out.txt"
refuse R12 "! grep 'a|rm' f.txt"
refuse R13 "grep 'a|rm' f.txt # note"
refuse R14 "ls ~ | grep 'a|rm'"
refuse R15 "grep 'a|rm' ^x"
refuse R16 "grep 'a|rm' f.txt &"
refuse R17 "grep 'a|rm' f.txt & ls"
refuse R18 "grep =x 'a|rm'"
refuse R19 "grep \$'a|rm' f.txt"
refuse R20 "grep \$\"a|rm\" f.txt"
# 3.3 double quotes
refuse R21 'grep "`id`|rm" f.txt'
refuse R22 'grep "$(id)|rm" f.txt'
refuse R23 'grep "a!|rm" f.txt'
refuse R24 'grep "a\$|rm" f.txt'
refuse R25 'grep "a\`|rm" f.txt'
refuse R26 'grep "a\"|rm" f.txt'
refuse R27 'grep "a\\|rm" f.txt'
refuse R28 'grep "a\!|rm" f.txt'
refuse R29 $'grep "a\\\n|rm" f.txt'
refuse R30 'grep "${X}|rm" f.txt'
refuse R31 'grep "$X[1]|rm" f.txt'
refuse R32 'grep "$X:h|rm" f.txt'
refuse R33 'grep "$X{a}|rm" f.txt'
refuse R34 'grep "$X(a)|rm" f.txt'
refuse R35 'grep "$1|rm" f.txt'
refuse R36 'grep "$?|rm" f.txt'
refuse R37 'grep "$$|rm" f.txt'
refuse R38 'grep "$@|rm" f.txt'
refuse R39 'grep "$((1))|rm" f.txt'
refuse R40 'grep "$[1]|rm" f.txt'
refuse R41 "grep 'a|rm f.txt"
refuse R42 'grep "a|rm f.txt'
refuse R43 $'grep "a\t$\t|rm" f.txt'
# 3.4 separators
# R44 to R46 are refused twice over: by the look-ahead after ; and, with that
# look-ahead removed, by the empty-segment rule (an && || ; or | that ends a
# segment with no word) or, for ;&, by the lone-& rule. No text is refused by
# the look-ahead alone, so no row goes red when only it is removed.
refuse R44 "grep 'a|rm' f.txt ;; ls"
refuse R45 "grep 'a|rm' f.txt ;& ls"
refuse R46 "grep 'a|rm' f.txt ;| ls"
refuse R47 "grep 'a|rm' f.txt |& ls"
refuse R48 "grep 'a|rm' f.txt &| ls"
refuse R49 "grep 'a|rm' f.txt &! ls"
refuse R50 "grep 'a|rm' f.txt ; ; ls"
refuse R51 "; grep 'a|rm' f.txt"
refuse R52 "&& grep 'a|rm' f.txt"
refuse R53 "| grep 'a|rm' f.txt"
refuse R54 $'\ngrep \'a|rm\' f.txt'
refuse R55 "grep 'a|rm' f.txt &&"
refuse R56 "grep 'a|rm' f.txt ||"
refuse R57 "grep 'a|rm' f.txt |"
refuse R58 $'grep \'a|rm\' f.txt\n&& ls'
refuse R59 $'grep \'a|rm\' f.txt\n|| ls'
refuse R60 $'grep \'a|rm\' f.txt\n| ls'
# 3.5 redirections
refuse R61 "grep 'a|rm' f.txt >/tmp/x"
refuse R62 "grep 'a|rm' f.txt 2>/dev/nullx"
refuse R63 "grep 'a|rm' f.txt 2>/tmp/x"
refuse R64 "grep 'a|rm' f.txt 1>/dev/null"
refuse R65 "grep 'a|rm' f.txt 2>&2"
refuse R66 "grep 'a|rm' f.txt >&2"
refuse R67 "2>/dev/null grep 'a|rm' f.txt"
refuse R68 "grep 'a|rm' f.txt x2>&1"
refuse R69 "grep 'a|rm' f.txt 2>&1x"
refuse R70 "grep 'a|rm' f.txt 2>/dev/null2>&1"
# 3.6 segments: the command word
refuse R71 "\"grep\" 'a|rm' f.txt"
refuse R72 "g'r'ep 'a|rm' f.txt"
refuse R73 "gre? 'a|rm' f.txt"
refuse R74 "GREP 'a|rm' f.txt"
refuse R75 "sed -n 'a|rm' f.txt"
refuse R76 "find . -name 'a|rm'"
refuse R77 "sort 'a|rm'"
refuse R78 "git grep 'a|rm'"
refuse R79 "awk 'a|rm' f.txt"
refuse R80 "xargs grep 'a|rm'"
refuse R81 "time grep 'a|rm' f.txt"
refuse R82 "command grep 'a|rm' f.txt"
refuse R83 "builtin echo 'a|rm'"
refuse R84 "exec cat 'a|rm'"
refuse R85 "noglob ls 'a|rm'"
refuse R86 "nocorrect ls 'a|rm'"
refuse R87 "env grep 'a|rm' f.txt"
refuse R88 "X=1 grep 'a|rm' f.txt"
refuse R89 "grep 'a|rm' f.txt | sh"
refuse R90 "grep 'a|rm' f.txt | rm -f x"
# 3.7 cd
refuse R91 "cd && grep 'a|rm' f.txt"
refuse R92 "cd - && grep 'a|rm' f.txt"
refuse R93 "cd -P /tmp && grep 'a|rm' f.txt"
refuse R94 "cd -- /tmp && grep 'a|rm' f.txt"
refuse R95 "cd +1 && grep 'a|rm' f.txt"
refuse R96 "cd -1 && grep 'a|rm' f.txt"
refuse R97 "cd ~ && grep 'a|rm' f.txt"
refuse R98 "cd ~/x && grep 'a|rm' f.txt"
refuse R99 "cd \$X && grep 'a|rm' f.txt"
refuse R100 'cd "$X" && grep '"'a|rm'"' f.txt'
refuse R101 "cd x && grep 'a|rm' f.txt"
# R102 is refused twice over: by the per-argument count in a cd segment and,
# with that count removed, by the end-of-segment rule that a cd segment holds
# exactly two words. No text is refused by the per-argument count alone.
refuse R102 "cd /a /b && grep 'a|rm' f.txt"
refuse R103 "cd /tm* && grep 'a|rm' f.txt"
refuse R104 "cd /tmp 2>/dev/null && grep 'a|rm' f.txt"
refuse R105 "grep 'a|rm' f.txt && cd /tmp && grep x f.txt"
refuse R106 "cd /tmp && cd /var && grep 'a|rm' f.txt"
refuse R107 "chdir /tmp && grep 'a|rm' f.txt"
refuse R108 "pushd /tmp && grep 'a|rm' f.txt"
refuse R109 "popd && grep 'a|rm' f.txt"
refuse R110 "cd /tmp || grep 'a|rm' f.txt"
refuse R111 "cd /tmp | grep 'a|rm' f.txt"
refuse R112 $'cd /tmp\ngrep \'a|rm\' f.txt'
refuse R113 "cd '/a|rm'"
refuse R114 "cd '/a|rm';"
refuse R115 'cd "/a$" && grep '"'a|rm'"' f.txt'
refuse R116 "cd '~' && grep 'a|rm' f.txt"
refuse R117 "cd 'x' && grep 'a|rm' f.txt"
# 3.8 the literal removal test
refuse R118 "grep -n rm 'a|b' f.txt"
refuse R119 "grep -n RM 'a|b' f.txt"
refuse R120 "ls /bin/rm 'a|b'"
refuse R121 "ls /BIN/Rm 'a|b'"
refuse R122 "ls ./rm 'a|b'"
refuse R123 "grep worktree 'a|remove' f.txt"
refuse R124 "grep 'rm' 'a|b' f.txt"
refuse R125 'grep "WorkTree" '"'a|remove'"' f.txt'
# --libxo (wc's output-plugin option)
refuse R126 "wc --libxo=json 'a|rm' f.txt"
refuse R127 "wc --libxo 'a|rm' f.txt"
refuse R128 "ls --libxo=@x 'a|rm'"
refuse R129 "wc '--libxo=json' 'a|rm'"
refuse R130 "wc --LIBXO=json 'a|rm'"
# Leak classes (design section 7) not already covered above
refuse R131 "grep 'a|rm' <(ls)"
refuse R132 "grep 'a|rm' f.txt; export X=1"
refuse R133 "grep 'a|rm' f.txt; set -f"
refuse R134 "alias grep=ls; grep 'a|rm' f.txt"
refuse R135 "grep 'a|rm' f.txt; f() { ls; }"
refuse R136 "ls *(.) 'a|rm'"
refuse R137 "cat =(ls) 'a|rm'"
refuse R138 "grep 'a|rm' f.txt | jq -n input | bash"
refuse R139 "grep 'a|rm' f.txt; eval x"
refuse R140 "grep 'a|rm' f.txt; . ./x.sh"
refuse R141 "if grep 'a|rm' f.txt; then ls; fi"
refuse R142 "{ grep 'a|rm' f.txt; }"
refuse R143 "(grep 'a|rm' f.txt)"
refuse R144 "grep 'a|rm' f.txt; source x"
refuse R145 "grep 'a|rm' f.txt; \$CMD x"
refuse R146 "grep 'a|rm' f.txt; ls \${X}"
# jq is not a listed program (it was not checked on a Linux install).
refuse R147 "jq -r '.a | .b, \"rm -f\"' f.json"
# The cleanup registry's home-relative -C operand (a tilde, written \x7e
# here, then /r): a worktree removal is never accepted, alone or after a
# cd, so it keeps the base verdict.
refuse R148 $'git -C \x7e/r worktree remove /tmp/x'
refuse R149 $'cd /tmp && git -C \x7e/r worktree remove /tmp/x; echo \'a|b\''

printf '%s\n' '== S: static checks on readonly_gate =='
FUNCTION_RE='^([A-Za-z_][A-Za-z0-9_]*)\(\) *\{'
LOCAL_RE='^[[:space:]]*local[[:space:]]+(.*)$'
ASSIGN_RE='(^|[[:space:];&|(])([A-Za-z_][A-Za-z0-9_]*)\+?=(.*)$'
ARITH_RE='\(\([[:space:]]*([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*([-+*/%]?=|\+\+|--)(.*)$'
BUILTIN_RE='(^|[[:space:];&|(])(exit|eval|source|read|declare|typeset|export|readonly|let|mapfile|readarray|trap|set|shopt|cd|exec)([[:space:];]|$)'
# A case arm's pattern list (the gate's program table among them) is a list
# of words to match, not a command: S2 reads each line after it.
CASE_ARM_RE='^[[:space:]]*[^[:space:]]+\)([[:space:]].*)?$'
DOT_RE='(^|[[:space:];&|(])\.([[:space:]]|$)'
PRINTF_V_RE='printf[[:space:]]+-v'
GATE_BODY=""
GATE_DEFS=0
FUNCTION_NAMES=()
in_gate=0
while IFS= read -r line || [ -n "$line" ]; do
  if [[ "$line" =~ $FUNCTION_RE ]]; then
    FUNCTION_NAMES+=("${BASH_REMATCH[1]}")
    if [ "${BASH_REMATCH[1]}" = readonly_gate ]; then
      GATE_DEFS=$((GATE_DEFS + 1))
      in_gate=1
      continue
    fi
  fi
  if [ "$in_gate" -eq 1 ]; then
    if [ "$line" = '}' ]; then in_gate=2; continue; fi
    GATE_BODY="$GATE_BODY$line"$'\n'
  fi
done <"$GUARD"
if [ "$GATE_DEFS" -eq 1 ] && [ -n "$GATE_BODY" ]; then pass "S1 readonly_gate is defined once"; else fail "S1 readonly_gate is defined $GATE_DEFS times"; fi

GATE_CODE=""
while IFS= read -r line || [ -n "$line" ]; do
  if [[ "$line" =~ $CASE_ARM_RE ]]; then line="${BASH_REMATCH[1]}"; fi
  GATE_CODE="$GATE_CODE$line"$'\n'
done <<<"$GATE_BODY"
called=""
for name in ${FUNCTION_NAMES[@]+"${FUNCTION_NAMES[@]}"}; do
  if [[ "$GATE_CODE" =~ (^|[^A-Za-z0-9_])$name([^A-Za-z0-9_]|$) ]]; then called="$called $name"; fi
done
if [ -z "$called" ]; then pass "S2 readonly_gate calls no function defined in the hook (${#FUNCTION_NAMES[@]} checked)"; else fail "S2 readonly_gate names a function defined in the hook:$called"; fi

declared=" "
assigned=""
while IFS= read -r line || [ -n "$line" ]; do
  if [[ "$line" =~ $LOCAL_RE ]]; then
    for word in ${BASH_REMATCH[1]}; do declared="$declared${word%%=*} "; done
  fi
  rest="$line"
  while [[ "$rest" =~ $ASSIGN_RE ]]; do
    assigned="$assigned ${BASH_REMATCH[2]}"
    rest="${BASH_REMATCH[3]}"
  done
  rest="$line"
  while [[ "$rest" =~ $ARITH_RE ]]; do
    assigned="$assigned ${BASH_REMATCH[1]}"
    rest="${BASH_REMATCH[3]}"
  done
done <<<"$GATE_BODY"
undeclared=""
for name in $assigned; do
  case "$declared" in *" $name "*) ;; *) undeclared="$undeclared $name" ;; esac
done
if [ -n "$assigned" ] && [ -z "$undeclared" ]; then pass "S3 every name readonly_gate assigns is declared local"; else fail "S3 readonly_gate assigns a name it does not declare local:${undeclared:- (no assignment found)}"; fi

forbidden=""
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in *'$('*) forbidden="$forbidden \$(" ;; esac
  if [[ "$line" =~ $BUILTIN_RE ]]; then
    forbidden="$forbidden ${BASH_REMATCH[2]}"
  fi
  if [[ "$line" =~ $DOT_RE ]]; then forbidden="$forbidden ."; fi
  if [[ "$line" =~ $PRINTF_V_RE ]]; then forbidden="$forbidden printf-v"; fi
done <<<"$GATE_BODY"
if [ -z "$forbidden" ]; then pass "S4 readonly_gate holds no exit, eval, source, ., \$( or other state-changing builtin"; else fail "S4 readonly_gate holds:$forbidden"; fi

last_statement="$(printf '%s' "$GATE_BODY" | /usr/bin/tail -n 1)"
if [ "$last_statement" = "  printf '%s' accept" ]; then pass "S5 readonly_gate prints accept as its last statement"; else fail "S5 readonly_gate's last statement is: $last_statement"; fi

line_count() { # TEXT: how many lines of the hook equal TEXT
  local line n=0
  while IFS= read -r line || [ -n "$line" ]; do [ "$line" != "$1" ] || n=$((n + 1)); done <"$GUARD"
  printf '%s' "$n"
}
n="$(line_count "$CHANGED_LINE")"
if [ "$n" = 1 ]; then pass "S6 run_policy asks the gate only after the removal-word test, with ||"; else fail "S6 the run_policy line is not the design's line (found $n)"; fi
n="$(line_count '  gate_out="$(readonly_gate "$1" 2>/dev/null)" || return 1')"
m="$(line_count '  [ "$gate_out" = accept ]')"
if [ "$n" = 1 ] && [ "$m" = 1 ]; then pass "S7 the gate runs in a command substitution with its stderr discarded, and only accept counts"; else fail "S7 the gate's wrapper is not the design's ($n, $m)"; fi

printf '%s\n' '== D: dual-shell rows (bash and zsh, stub programs) =='
ZSH_BIN="$(command -v zsh)" || ZSH_BIN=""
SHELL_ROOT="$TEST_ROOT/shells"
SCR="$SHELL_ROOT/scratch"
STUBS="$SHELL_ROOT/stubs"
mkdir -p "$SCR" "$STUBS" || exit 1
SCR="$(cd "$SCR" && pwd -P)"
printf 'a\n' >"$SCR/a.txt"
printf 'b\n' >"$SCR/b.txt"
printf '{}\n' >"$SCR/c.json"
for name in grep egrep fgrep cat head tail wc cut tr ls echo pwd; do
  {
    printf '#!/bin/sh\n'
    printf 'printf %s %s "$#" >>"$RG_LOG"\n' "'%s %s\\n'" "$name"
  } >"$STUBS/$name"
  chmod +x "$STUBS/$name"
done
DUAL_NAMES=""
run_shell() { # bash|zsh ROW: sets DUAL_NAMES to the programs the shell started, in order
  local log="$SHELL_ROOT/log-$1" script="$SHELL_ROOT/row-$1.sh" line
  : >"$log"
  if [ "$1" = bash ]; then
    printf 'enable -n echo pwd\n%s\n' "$2" >"$script"
    (cd "$SCR" && /usr/bin/env -i PATH="$STUBS" HOME="$SCR" RG_LOG="$log" PATTERN=a /bin/bash --norc --noprofile "$script" </dev/null >/dev/null 2>&1)
  else
    printf 'disable echo pwd\n%s\n' "$2" >"$script"
    (cd "$SCR" && /usr/bin/env -i PATH="$STUBS" HOME="$SCR" RG_LOG="$log" PATTERN=a "$ZSH_BIN" -f "$script" </dev/null >/dev/null 2>&1)
  fi
  DUAL_NAMES=""
  while IFS= read -r line || [ -n "$line" ]; do DUAL_NAMES="$DUAL_NAMES ${line%% *}"; done <"$log"
}
sorted_words() { # WORDS
  printf '%s\n' $1 | LC_ALL=C /usr/bin/sort | while IFS= read -r w; do printf ' %s' "$w"; done
}
is_subsequence() { # SHORT LONG: 0 when every word of SHORT appears in LONG in order
  local -a short=($1) long=($2)
  local i=0 j=0
  while [ "$i" -lt "${#short[@]}" ]; do
    while [ "$j" -lt "${#long[@]}" ] && [ "${long[$j]}" != "${short[$i]}" ]; do j=$((j + 1)); done
    [ "$j" -lt "${#long[@]}" ] || return 1
    i=$((i + 1)); j=$((j + 1))
  done
  return 0
}
dual() { # ID MODE ROW; MODE: same (same order), unordered (a pipeline: same programs), nomatch (zsh starts no program bash does not)
  local bash_names zsh_names
  if ! accepted "$3"; then fail "$1: the row is not an accepted text, so it is not run: $ACCEPT_WHY"; return; fi
  run_shell bash "$3"
  bash_names="$DUAL_NAMES"
  run_shell zsh "$3"
  zsh_names="$DUAL_NAMES"
  case "$2" in
    same)
      if [ -n "$bash_names" ] && [ "$bash_names" = "$zsh_names" ]; then pass "$1 both shells start:$bash_names"; else fail "$1: bash started:$bash_names; zsh started:$zsh_names"; fi ;;
    unordered)
      if [ -n "$bash_names" ] && [ "$(sorted_words "$bash_names")" = "$(sorted_words "$zsh_names")" ]; then pass "$1 both shells start:$(sorted_words "$bash_names")"; else fail "$1: bash started:$bash_names; zsh started:$zsh_names"; fi ;;
    nomatch)
      if [ -n "$bash_names" ] && is_subsequence "$zsh_names" "$bash_names"; then pass "$1 zsh starts no program bash does not (bash:$bash_names; zsh:$zsh_names)"; else fail "$1: zsh started a program bash did not (bash:$bash_names; zsh:$zsh_names)"; fi ;;
  esac
}
if [ -z "$ZSH_BIN" ]; then
  fail "D0: zsh is not on PATH; the dual-shell rows need both bash and zsh"
else
  pass "D0 shells: /bin/bash and $ZSH_BIN"
  dual D1 same "grep -E 'a|rm' a.txt"
  dual D2 unordered "cat a.txt | grep 'x|rm' | wc -l"
  dual D3 unordered "cd '$SCR' && ls *.txt | grep -c 'a|rm'"
  dual D4 same "cd \"$SCR\"; head -n 1 ?.txt; tail -n 1 'b.txt' 2>/dev/null; grep 'a;rm' a.txt"
  dual D5 same 'echo "$HOME|rm" && pwd'
  dual D6 same "grep 'a|rm' a.txt || fgrep 'b;rm' b.txt"
  dual D7 same $'egrep \'a|rm\' a.txt\n\nhead -n 1 c.json\ncut -d \'|\' -f 1 a.txt &&\ntr \'a|rm\' \'b\' 2>&1'
  dual D8 unordered "ls 2>&1 | grep 'a|rm'; echo done"
  dual D9 same "grep \"\$PATTERN\" 'a|rm' a.txt b.txt; wc -c *.json"
  dual D10 same "fgrep -c 'a|rm' \"a.txt\"; cut -f 1 'a b' *.t?t"
  dual N1 nomatch "cd '$SCR' && ls *.none; grep 'a|rm' a.txt"
  dual N2 nomatch "grep 'a|rm' ?.none && wc -l a.txt"
  dual N3 nomatch $'echo \'x|rm\'\nls *.none\ngrep \'a|rm\' a.txt'
fi

printf '%s\n' '== T: timing of the gate on 6000-byte texts =='
pad() { # PREFIX FILLER SUFFIX: PREFIX, FILLER repeated, then SUFFIX, 6000 bytes in all
  local s="$1"
  while [ $(( ${#s} + ${#2} + ${#3} )) -le 6000 ]; do s="$s$2"; done
  while [ $(( ${#s} + ${#3} )) -lt 6000 ]; do s="${s}x"; done
  PADDED="$s$3"
}
run_ms() { # HOOK TEXT: sets MS to one run's wall time, in milliseconds
  local t
  TIMEFORMAT=%3R
  { time policy "$1" "$2" ; } 2>"$TEST_ROOT/time"
  t="$(<"$TEST_ROOT/time")"
  t="${t//./}"
  MS=$((10#$t))
}
timing() { # ID TEXT: TEXT is refused only at its last byte, so the gate reads all of it
  # Three interleaved pairs (base, then this hook); the smallest difference
  # counts, so load that slows one run does not, and a gate cost slows every
  # pair.
  local k base_ms base_out delta best="" best_base=""
  if [ "${#2}" -ne 6000 ]; then fail "$1: the text is ${#2} bytes, not 6000"; return; fi
  for k in 1 2 3; do
    run_ms "$BASE_GUARD" "$2"
    base_ms="$MS"
    base_out="$P_OUT"
    run_ms "$GUARD" "$2"
    if [ "$P_OUT" != "$base_out" ]; then fail "$1: the verdict differs from the base hook: $P_OUT, base $base_out"; return; fi
    delta=$((MS - base_ms))
    if [ -z "$best" ] || [ "$delta" -lt "$best" ]; then best="$delta"; best_base="$base_ms"; fi
  done
  if [ "$best" -lt 500 ]; then pass "$1 the gate adds $best ms (base ${best_base} ms)"; else fail "$1: the gate adds $best ms (base ${best_base} ms), 500 ms or more"; fi
}
pad "grep 'rm|" "xxxxxxxxxx" "' f &"
timing T1 "$PADDED"
pad "grep 'a|rm' f" ";grep x f" " &"
timing T2 "$PADDED"
pad 'grep "rm|' '$NAME' '" f &'
timing T3 "$PADDED"

if [ "$FAILURES" -eq 0 ]; then
  printf 'ALL READ-ONLY PRE-CHECK TESTS PASSED\n'
  exit 0
fi
printf '%s TEST(S) FAILED\n' "$FAILURES"
exit 1
