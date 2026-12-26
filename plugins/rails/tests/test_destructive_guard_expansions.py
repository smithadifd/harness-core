"""The destructive-command guard reads a ${ } or $[ ] expansion whole.

The text of an expansion belongs to one word in bash and zsh, whatever quotes,
blanks or separators it holds. A command with such an expansion is judged as it
stands and again with the expansion read whole, as each shell reads it; a deny
in any reading denies the command, and a later reading never lifts one. A
$'...' string with an escaped apostrophe is read whole the same way.

Each row goes to the engine's --policy entry point as JSON, and the first ones
through the hook as hooks.json runs it too. Command strings are data and never
run.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

ENGINE = Path(__file__).resolve().parents[1] / "hooks/destructive-command-guard.sh"
X = "/etc/hosts"

# id: (command, reason)
DENIED = {
    "plain assignment before env's command": (f'env X=1 rm -rf {X}', "unsafe_rm"),
    "quoted separator in a quoted expansion": (f'env X="${{x//";"/}}" rm -rf {X}', "unsupported_syntax"),
    "assignment with no env": (f'X="${{x//";"/}}" rm -rf {X}', "path_repointing_assignment"),
    "quoted pipe": (f'env X="${{x//"|"/}}" rm -rf {X}', "unsupported_syntax"),
    "quoted ampersand": (f'env X="${{x//"&"/}}" rm -rf {X}', "unsupported_syntax"),
    "quoted newline": (f'env X="${{x//"\n"/}}" rm -rf {X}', "unsupported_syntax"),
    "quoted blank": (f'env X="${{x//" "/}}" rm -rf {X}', "unsupported_syntax"),
    "bare separator": (f'env X=${{x//;/}} rm -rf {X}', "unsupported_syntax"),
    "bare blank": (f'env X=${{x// /}} rm -rf {X}', "unsupported_syntax"),
    "default value": (f'env X="${{x:-";"}}" rm -rf {X}', "unsupported_syntax"),
    "prefix removal": (f'env X="${{x#";"}}" rm -rf {X}', "unsupported_syntax"),
    "suffix removal": (f'env X="${{x%%";"}}" rm -rf {X}', "unsupported_syntax"),
    "expansion in an expansion": (f'env X="${{x:-${{y:-";"}}}}" rm -rf {X}', "unsupported_syntax"),
    "arithmetic": (f'env X=$[1 | 2] rm -rf {X}', "unsupported_syntax"),
    "arithmetic with an index": (f'env X=$[a[1] | 2] rm -rf {X}', "unsupported_syntax"),
    "wrapper option value": (f'timeout "${{x//";"/}}" rm -rf {X}', "unsupported_syntax"),
    "assignment with a bare blank": (f'X=${{x// /}} rm -rf {X}', "unsupported_syntax"),
    "after a control word": (f'if true; then env X="${{x//";"/}}" rm -rf {X}; fi', "unsafe_rm"),
    "worktree removal": ('env X="${x//";"/}" git worktree remove --force /etc', "unsafe_worktree_remove"),
    "repointing before a removal": ('env X="${x//";"/}" ln -sfn /etc build/l; rm -rf build/l/x', "path_repointing_ln"),
    "env split option": (f"env -u \"${{x//\";\"/}}\" -S'rm -rf {X}'", "removal_beside_env_split"),
    "pattern command word": ('env X="${x//";"/}" {rm,-rf,/etc}', "removal_beside_variable_command"),
    # Where bash and zsh read the text differently, each reading alone denies.
    "bash: a brace in the text": (f'env X=${{x//{{;/}} rm -rf {X}', "unsupported_syntax"),
    "bash: an apostrophe quotes": (f"env X=\"${{x//'\"'/ }}\" rm -rf {X}", "unsupported_syntax"),
    "zsh: an apostrophe is text": (f"env X=\"${{x:-it's\";\"}}\" rm -rf {X}", "unsupported_syntax"),
    "zsh: a brace nests": (f'env X=${{x:-{{a}} ;}} rm -rf {X}', "unsupported_syntax"),
    # Quotes and escapes in and before the expansion.
    "escaped brace": (f'env X=${{x//\\}}/ }} rm -rf {X}', "unsupported_syntax"),
    "escaped quote": (f'env X="${{x//"\\"}}"/ }}" rm -rf {X}', "unsupported_syntax"),
    "ANSI-C quote in the text": (f"env X=${{x//$'\\'}}'/ }} rm -rf {X}", "unsupported_syntax"),
    "a quote in quotes before it": (f"env Y='\"' X=\"${{x:-it's\";\"}}\" rm -rf {X}", "unsupported_syntax"),
    "an ANSI-C string before it": (f"env Y=$'\"' X=\"${{x//\" \"/}}\" rm -rf {X}", "unsupported_syntax"),
    "an ANSI-C string with an escaped apostrophe": (f"env Y=$'it\\'s' rm -rf {X}", "unsupported_syntax"),
    "both, one after the other": (f"env Y=$'\\'\"' X=\"${{x//\" \"/}}\" rm -rf {X}", "unsupported_syntax"),
    "an escaped quote before it": (f"env Y=\\\" X=\"${{x:-it's\";\"}}\" rm -rf {X}", "unsupported_syntax"),
    # A later reading never lifts the first one's deny.
    "removal text in the expansion": (f'echo "${{x//"; rm -rf {X}; "/}}"', "unsafe_rm"),
    # Rule G holds in every reading.
    "a quoted separator after it": ("rm -rf build; echo \"${x//\"'\"/}\" 'a;b'", "hidden_separator"),
}
SILENT = {
    "accepted removal after a quoted separator": 'echo "${x//";"/_}"; rm -rf build',
    "accepted removal before a quoted separator": 'rm -rf build; echo "${x//";"/_}"',
    "accepted removal after a blank": '[ -n "${x// /}" ] && rm -rf build',
    "accepted removal in a loop": "for f in ${x//;/ }; do rm -rf build; done",
    "accepted removal after a default value": 'echo "${x:-"y"}"; rm -rf build',
    "accepted removal after an apostrophe": "echo \"${x:-it's}\"; rm -rf build",
    "accepted removal after arithmetic": "echo $[1 + 2]; rm -rf build",
    "accepted removal after a quoted brace": 'echo "${x//"}"/_}"; rm -rf build',
    "accepted removal after an ANSI-C quoted brace": "echo ${x//$'\\'}'/_}; rm -rf build",
    "accepted removal after an escaped apostrophe": "echo $'it\\'s'; rm -rf build",
    "an expansion that never closes": "echo ${x; rm -rf build",
    "the word as an argument": 'echo "${x//";"/}" rm',
    "no removal word": 'env X="${x//";"/}" make build',
}


@pytest.fixture(scope="module")
def place(tmp_path_factory):
    base = tmp_path_factory.mktemp("expansions").resolve()
    tree = base / "tree"
    (tree / "build").mkdir(parents=True)
    env = {"HOME": str(base), "LC_ALL": "C", "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "XDG_STATE_HOME": str(base / "state")}
    subprocess.run(["git", "init", "-q", str(tree)], check=True, env=env)
    return tree, env


def run(place, data, *args):
    tree, env = place
    done = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-p", str(ENGINE), *args], input=json.dumps(data),
                          cwd=tree, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


def verdict(place, command):
    got = json.loads(run(place, {"cwd": str(place[0]), "command": command}, "--policy"))
    return got["decision"], got["reason"]


@pytest.mark.parametrize("row", DENIED)
def test_denied(row, place):
    command, reason = DENIED[row]
    assert verdict(place, command) == ("deny", reason)


@pytest.mark.parametrize("row", SILENT)
def test_no_opinion(row, place):
    assert verdict(place, SILENT[row])[0] == "no_opinion"


@pytest.mark.parametrize("row", list(DENIED)[:3])
def test_denied_through_the_hook(row, place):
    command, reason = DENIED[row]
    out = run(place, {"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                      "cwd": str(place[0])})
    answer = json.loads(out)["hookSpecificOutput"]
    assert answer["permissionDecision"] == "deny"
    assert f"(reason={reason})" in answer["permissionDecisionReason"]
