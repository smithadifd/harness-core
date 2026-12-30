"""The core's CI workflows: where their jobs run, when, and that no gate is skipped.

The workflow is read as text with a small parser for the one layout it uses
(two-space indents: job keys at 2, job fields at 4, steps at 6, step fields
at 8; a step's with: inputs at any one deeper indent), with no YAML
library, so the test runs on the runner's own python3. A layout the parser
does not know fails the test rather than pass it.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CI = ROOT / ".github" / "workflows" / "ci.yml"
IDENTITY = ROOT / ".github" / "workflows" / "commit-identity.yml"
RUNS_ON = "${{ fromJSON(vars.CORE_CI_RUNNER || '[\"ubuntu-latest\"]') }}"
# The one runs-on grammar: the CORE_CI_RUNNER override, else a JSON list
# literal of labels. Anything else is unparsed and fails.
RUNS_ON_SHAPE = re.compile(r"\$\{\{ fromJSON\(vars\.CORE_CI_RUNNER \|\| '(\[[^']*\])'\) \}\}")
HOSTED_DEFAULT = ["ubuntu-latest"]
# The suites run in two test jobs side by side, a third runs the vendored ones
# again on macOS, and the job pytest carries the check name the repository
# requires and passes only when all three concluded success.
SUITES_JOB = "pytest-suites"
RAILS_JOB = "pytest-rails"
MACOS_JOB = "pytest-macos"
GATE_JOB = "pytest"
REQUIRED_NAME = "pytest (vendored and repository-only tests, stand-alone)"
# The named per-job exceptions to the hosted default: the two test jobs fall
# back to ubuntu-24.04, whose stat is GNU coreutils: the rails guard reads a
# worktree's birth time to the nanosecond, and the uutils stat ubuntu-latest
# ships prints whole seconds. Every other job, the required pytest job
# included, keeps the hosted default, and any other exception fails.
RUNNER_EXCEPTIONS = {CI: {SUITES_JOB: ["ubuntu-24.04"], RAILS_JOB: ["ubuntu-24.04"]}}
# The one job with a fixed label: the override could move it off macOS.
FIXED_RUNNERS = {(CI, MACOS_JOB): "macos-15"}
PYTEST_RUNS_ON = "${{ fromJSON(vars.CORE_CI_RUNNER || '[\"ubuntu-24.04\"]') }}"
JOBS = [SUITES_JOB, RAILS_JOB, MACOS_JOB, GATE_JOB, "core-manifest", "no-person", "ledger-drift", "plugin-validate"]
# The one job-level if: in every workflow: the required pytest job runs
# whatever its test jobs concluded. Any other job-level if: fails.
JOB_CONDITIONS = {(CI, GATE_JOB): "always()"}
# The suites the one pytest job ran on main before the split, and the one
# test job each now runs in.
MAIN_SUITES = ["skills/_lib/tests", "skills/_lib/recall/tests", "skills/_lib/ledger/tests",
               "scripts/tests", "plugins/rails/tests"]
TEST_JOB_SUITES = {SUITES_JOB: MAIN_SUITES[:4], RAILS_JOB: MAIN_SUITES[4:]}
# Every workflow file and its jobs; a workflow file not listed here fails.
WORKFLOWS = {CI: JOBS, IDENTITY: ["commit-identity"]}
PULL_REQUEST_TYPES = ["opened", "synchronize", "reopened", "ready_for_review"]
DENY_FROM_SECRET = "          NO_PERSON_DENY: ${{ secrets.NO_PERSON_DENY }}"
# The deny list read from the vars context, in dot or index form.
DENY_FROM_VARS = re.compile(r"vars\s*(\.\s*NO_PERSON_DENY\b|\[\s*['\"]NO_PERSON_DENY['\"])")


def jobs(text: str) -> dict[str, list[str]]:
    """Job name -> the job's lines (indent 4 and deeper), in order."""
    lines = text.split("\n")
    assert lines.count("jobs:") == 1, "the workflow needs one top-level jobs: key"
    found: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines[lines.index("jobs:") + 1:]:
        if line == "" or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            raise AssertionError(f"a top-level key after jobs: {line!r}")
        match = re.fullmatch(r"  ([A-Za-z0-9_-]+):", line)
        if match:
            current = match.group(1)
            assert current not in found, f"job {current} twice"
            found[current] = []
            continue
        assert current is not None and line.startswith("    "), f"unparsed line {line!r}"
        found[current].append(line)
    return found


def field(job: list[str], key: str) -> list[str]:
    prefix = f"    {key}:"
    return [line[len(prefix):].strip() for line in job if line.startswith(prefix)]


def steps(job: list[str]) -> list[list[str]]:
    """The job's steps, each a list of its lines (the first starts '- ')."""
    found: list[list[str]] = []
    inside = False
    for line in job:
        if line == "    steps:":
            inside = True
            continue
        if not inside:
            continue
        if line.startswith("      - "):
            found.append([line])
        elif line.startswith("        ") and found:
            found[-1].append(line)
        else:
            raise AssertionError(f"unparsed step line {line!r}")
    return found


def runs(step: list[str]) -> str | None:
    for line in step:
        stripped = line.strip().removeprefix("- ")
        if stripped.startswith("run: "):
            return stripped[len("run: "):]
    return None


def step_keys(step: list[str]) -> dict[str, list[str]]:
    """The step's keys (at indent 8, the first after '      - ') -> the
    key's inline value ('' when it has none), then the lines nested under it."""
    found: dict[str, list[str]] = {}
    current: str | None = None
    for number, line in enumerate(step):
        text = "        " + line[len("      - "):] if number == 0 else line
        if text.startswith("         "):
            assert current is not None, f"unparsed step line {line!r}"
            found[current].append(line)
            continue
        match = re.fullmatch(r"        ([A-Za-z0-9_-]+):(?: (.*))?", text)
        assert match, f"unparsed step key line {line!r}"
        current = match.group(1)
        assert current not in found, f"step key {current} twice: {step[0]!r}"
        found[current] = [match.group(2) or ""]
    return found


def step_inputs(step: list[str]) -> dict[str, str]:
    """The step's with: block, input name -> its value as written. A with:
    that is not a block mapping of plain key: value lines, all at one indent,
    fails."""
    keys = step_keys(step)
    if "with" not in keys:
        return {}
    inline, *body = keys["with"]
    assert inline == "" and body, f"with: is not a block mapping: {step[0]!r}"
    indent = len(body[0]) - len(body[0].lstrip(" "))
    found: dict[str, str] = {}
    for line in body:
        match = re.fullmatch(" " * indent + r"([A-Za-z0-9_-]+): (\S.*)", line)
        assert match, f"unparsed with: line {line!r}"
        assert match.group(1) not in found, f"input {match.group(1)} twice"
        found[match.group(1)] = match.group(2)
    return found


def has_key(step: list[str], key: str) -> bool:
    return any(line.strip().removeprefix("- ").startswith(f"{key}:") for line in step)


def workflow() -> str:
    return CI.read_text(encoding="utf-8")


def workflow_files() -> list[Path]:
    found = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert found == sorted(WORKFLOWS), [path.name for path in found]
    return found


def runner_default(expression: str) -> list[str]:
    """The fallback label list of a runs-on expression; an expression outside
    the one grammar, or a fallback that is not a JSON list of strings, fails."""
    match = RUNS_ON_SHAPE.fullmatch(expression)
    assert match, f"unparsed runs-on expression {expression!r}"
    try:
        value = json.loads(match.group(1))
    except ValueError:
        raise AssertionError(f"the runs-on fallback is not JSON: {expression!r}") from None
    assert isinstance(value, list) and value and all(isinstance(label, str) for label in value), (
        f"the runs-on fallback is not a list of labels: {expression!r}")
    return value


def runs_on_for(labels: list[str]) -> str:
    """The one runs-on expression whose fallback is labels."""
    return "${{ fromJSON(vars.CORE_CI_RUNNER || '" + json.dumps(labels) + "') }}"


def expected_labels(path: Path, name: str) -> list[str]:
    return RUNNER_EXCEPTIONS.get(path, {}).get(name, HOSTED_DEFAULT)


def runner_problems(path: Path, text: str) -> list[str]:
    """Each job of the workflow whose runs-on is not its fixed label or, for
    every other job, the override with its expected fallback (the hosted
    default, or its named exception), by name."""
    problems = []
    for name, job in jobs(text).items():
        want = FIXED_RUNNERS.get((path, name)) or runs_on_for(expected_labels(path, name))
        found = field(job, "runs-on")
        if found != [want]:
            problems.append(f"{path.name}: {name}: runs-on is {found!r}, not [{want!r}]")
    return problems


# J9: every job but the macOS one runs on the CORE_CI_RUNNER override, else a
# GitHub-hosted runner.

def test_j9_every_job_runs_on_the_runner_variable_with_the_hosted_default():
    for path in workflow_files():
        text = path.read_text(encoding="utf-8")
        found = jobs(text)
        assert sorted(found) == sorted(WORKFLOWS[path]), path.name
        assert runner_problems(path, text) == []
        for name, job in found.items():
            if (path, name) in FIXED_RUNNERS:
                continue
            assert runner_default(field(job, "runs-on")[0]) == expected_labels(path, name), (
                path.name, name)


def test_j9_the_runner_exceptions_are_the_two_test_jobs_on_ubuntu_24_04():
    """The two Linux test jobs are the only jobs off the hosted default, and
    their runs-on keeps the override grammar; the macOS job has its fixed
    label; every other job, in every workflow, the required pytest job
    included, is on the default."""
    assert FIXED_RUNNERS == {(CI, "pytest-macos"): "macos-15"}
    assert RUNNER_EXCEPTIONS == {CI: {"pytest-suites": ["ubuntu-24.04"], "pytest-rails": ["ubuntu-24.04"]}}
    assert HOSTED_DEFAULT == ["ubuntu-latest"]
    assert runs_on_for(["ubuntu-24.04"]) == PYTEST_RUNS_ON
    assert runs_on_for(HOSTED_DEFAULT) == RUNS_ON
    for path in workflow_files():
        for name, job in jobs(path.read_text(encoding="utf-8")).items():
            if (path, name) == (CI, "pytest-macos"):
                assert field(job, "runs-on") == ["macos-15"]
                continue
            pinned = path == CI and name in ("pytest-suites", "pytest-rails")
            assert field(job, "runs-on") == [PYTEST_RUNS_ON if pinned else RUNS_ON], (path.name, name)


DEFAULT_LINE = "    runs-on: " + RUNS_ON + "\n"
PINNED_LINE = "    runs-on: " + PYTEST_RUNS_ON + "\n"
# In ci.yml the default line is, in order, pytest's, core-manifest's,
# no-person's, ledger-drift's and plugin-validate's; the pinned line is
# pytest-suites' and then pytest-rails'.
RUNNER_NEAR_MISSES = [
    ("pytest-pinned", CI, lambda t: nth(t, DEFAULT_LINE, PINNED_LINE, 1),
     "ci.yml: pytest: runs-on is"),
    ("core-manifest-pinned", CI, lambda t: nth(t, DEFAULT_LINE, PINNED_LINE, 2),
     "ci.yml: core-manifest: runs-on is"),
    ("no-person-pinned", CI, lambda t: nth(t, DEFAULT_LINE, PINNED_LINE, 3),
     "ci.yml: no-person: runs-on is"),
    ("ledger-drift-pinned", CI, lambda t: nth(t, DEFAULT_LINE, PINNED_LINE, 4),
     "ci.yml: ledger-drift: runs-on is"),
    ("plugin-validate-pinned", CI, lambda t: nth(t, DEFAULT_LINE, PINNED_LINE, 5),
     "ci.yml: plugin-validate: runs-on is"),
    ("commit-identity-pinned", IDENTITY, lambda t: t.replace(DEFAULT_LINE, PINNED_LINE),
     "commit-identity.yml: commit-identity: runs-on is"),
    ("pytest-macos-override", CI,
     lambda t: t.replace("    runs-on: macos-15\n", "    runs-on: " + runs_on_for(["macos-15"]) + "\n"),
     "ci.yml: pytest-macos: runs-on is"),
    ("pytest-macos-on-linux", CI, lambda t: t.replace("    runs-on: macos-15\n", PINNED_LINE),
     "ci.yml: pytest-macos: runs-on is"),
]
for number, job in ((1, "pytest-suites"), (2, "pytest-rails")):
    RUNNER_NEAR_MISSES += [
        (f"{job}-no-override", CI,
         lambda t, n=number: nth(t, PINNED_LINE, "    runs-on: ${{ fromJSON('[\"ubuntu-24.04\"]') }}\n", n),
         f"ci.yml: {job}: runs-on is"),
        (f"{job}-other-variable", CI,
         lambda t, n=number: nth(t, PINNED_LINE, PINNED_LINE.replace("vars.CORE_CI_RUNNER", "vars.OTHER_RUNNER"), n),
         f"ci.yml: {job}: runs-on is"),
        (f"{job}-bare-label", CI, lambda t, n=number: nth(t, PINNED_LINE, "    runs-on: ubuntu-24.04\n", n),
         f"ci.yml: {job}: runs-on is"),
        (f"{job}-back-to-latest", CI, lambda t, n=number: nth(t, PINNED_LINE, DEFAULT_LINE, n),
         f"ci.yml: {job}: runs-on is"),
        (f"{job}-other-image", CI,
         lambda t, n=number: nth(t, PINNED_LINE, PINNED_LINE.replace("ubuntu-24.04", "ubuntu-22.04"), n),
         f"ci.yml: {job}: runs-on is"),
    ]


@pytest.mark.parametrize("path,change,expected", [case[1:] for case in RUNNER_NEAR_MISSES],
                         ids=[case[0] for case in RUNNER_NEAR_MISSES])
def test_j9_a_runner_near_miss_is_refused_by_name(path, change, expected):
    text = path.read_text(encoding="utf-8")
    changed = change(text)
    assert changed != text, "the change did something"
    problems = runner_problems(path, changed)
    assert [problem for problem in problems if problem.startswith(expected)] == problems != [], problems


def test_j9_no_job_falls_back_to_a_self_hosted_runner():
    for path in workflow_files():
        for name, job in jobs(path.read_text(encoding="utf-8")).items():
            for expression in field(job, "runs-on"):
                if expression == FIXED_RUNNERS.get((path, name)):
                    continue
                assert "self-hosted" not in runner_default(expression), (path.name, name)
        for number, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
            if not line.lstrip().startswith("#"):
                assert "self-hosted" not in line, f"{path.name}:{number}"


@pytest.mark.parametrize("expression", [
    "ubuntu-latest",
    "${{ fromJSON('[\"ubuntu-latest\"]') }}",
    "${{ fromJSON(vars.OTHER_RUNNER || '[\"ubuntu-latest\"]') }}",
    "${{ fromJSON(vars.CORE_CI_RUNNER || '[\"ubuntu-latest\"]')}}",
    "${{ fromJSON(vars.CORE_CI_RUNNER || '\"ubuntu-latest\"') }}",
    "${{ fromJSON(vars.CORE_CI_RUNNER || '[ubuntu-latest]') }}",
    "${{ fromJSON(vars.CORE_CI_RUNNER || '[]') }}",
    "${{ fromJSON(vars.CORE_CI_RUNNER || '[1]') }}",
], ids=["bare-label", "no-override", "other-variable", "missing-space", "not-a-list",
        "not-json", "empty-list", "not-a-string"])
def test_j9_an_unparsed_runs_on_expression_fails(expression):
    with pytest.raises(AssertionError):
        runner_default(expression)


def test_j9_no_python_download_anywhere_and_one_runs_on_per_job():
    for path in workflow_files():
        text = path.read_text(encoding="utf-8")
        for word in ("windows-latest", "macos-latest", "setup-python"):
            assert word not in text, (path.name, word)
        assert text.count("runs-on:") == len(WORKFLOWS[path]), path.name


def test_every_checkout_step_sets_persist_credentials_false():
    """No job leaves the token in the checkout's git configuration. Every
    job checks the repository out once, except the required pytest job,
    which reads only its test jobs' results and checks nothing out."""
    checkouts: dict[tuple[Path, str], int] = {}
    for path in workflow_files():
        for name, job in jobs(path.read_text(encoding="utf-8")).items():
            checkouts[(path, name)] = 0
            for step in steps(job):
                uses = step_keys(step).get("uses", [""])[0]
                if uses.startswith("actions/checkout@"):
                    checkouts[(path, name)] += 1
                    # An input, under with:; under env: the action ignores it.
                    inputs = step_inputs(step)
                    assert inputs.get("persist-credentials") == "false", (
                        path.name, name, step[0], inputs)
    assert checkouts == {(path, name): 0 if (path, name) == (CI, GATE_JOB) else 1
                         for path, names in WORKFLOWS.items() for name in names}


def test_the_workflow_runs_on_pull_requests_and_pushes_to_main():
    text = workflow()
    head = text.split("\npermissions:", 1)[0]
    assert ("\non:\n  pull_request:\n"
            "    types: [opened, synchronize, reopened, ready_for_review]\n"
            "  push:\n    branches: [main]\n") in head


def test_pull_requests_run_on_exactly_the_four_types_ready_for_review_included():
    """Marking a draft ready for review starts a run."""
    head = workflow().split("\npermissions:", 1)[0].split("\n")
    start = head.index("  pull_request:")
    types = [line for line in head[start + 1:] if line.startswith("    types:")]
    assert len(types) == 1, "pull_request needs one types: line"
    match = re.fullmatch(r"    types: \[([a-z_, ]+)\]", types[0])
    assert match, types[0]
    assert [item.strip() for item in match.group(1).split(",")] == PULL_REQUEST_TYPES


def condition_problems(path: Path, text: str) -> list[str]:
    """Each job-level if: or continue-on-error, and each step-level one, by
    name. The one exception is JOB_CONDITIONS: the required pytest job's
    if: always(), which must be there."""
    problems = []
    for name, job in jobs(text).items():
        want = [JOB_CONDITIONS[(path, name)]] if (path, name) in JOB_CONDITIONS else []
        if field(job, "if") != want:
            problems.append(f"{path.name}: {name}: the job's if: is {field(job, 'if')!r}, not {want!r}")
        if field(job, "continue-on-error"):
            problems.append(f"{path.name}: {name}: the job may fail")
        for step in steps(job):
            if has_key(step, "if") or has_key(step, "continue-on-error"):
                problems.append(f"{path.name}: {name}: step {step[0].strip()!r} is conditional or may fail")
    return problems


def test_no_gate_is_skipped_or_allowed_to_fail():
    assert JOB_CONDITIONS == {(CI, "pytest"): "always()"}
    for path in workflow_files():
        assert condition_problems(path, path.read_text(encoding="utf-8")) == [], path.name


CONDITION_NEAR_MISSES = [
    ("always-removed", lambda t: t.replace("    if: always()\n", ""),
     "ci.yml: pytest: the job's if: is [], not ['always()']"),
    ("success-not-always", lambda t: t.replace("    if: always()\n", "    if: success()\n"),
     "ci.yml: pytest: the job's if: is ['success()'], not ['always()']"),
    ("always-on-a-test-job", lambda t: t.replace("  pytest-rails:\n", "  pytest-rails:\n    if: always()\n"),
     "ci.yml: pytest-rails: the job's if: is ['always()'], not []"),
    ("always-on-a-gate-job", lambda t: t.replace("  core-manifest:\n", "  core-manifest:\n    if: always()\n"),
     "ci.yml: core-manifest: the job's if: is ['always()'], not []"),
    ("required-job-may-fail", lambda t: t.replace("    if: always()\n", "    if: always()\n    continue-on-error: true\n"),
     "ci.yml: pytest: the job may fail"),
]


@pytest.mark.parametrize("change,expected", [(case[1], case[2]) for case in CONDITION_NEAR_MISSES],
                         ids=[case[0] for case in CONDITION_NEAR_MISSES])
def test_a_job_condition_near_miss_is_refused_by_name(change, expected):
    changed = change(workflow())
    assert changed != workflow(), "the change did something"
    assert expected in condition_problems(CI, changed), condition_problems(CI, changed)


def test_each_gate_job_runs_its_check():
    found = jobs(workflow())
    assert [runs(step) for step in steps(found["core-manifest"])][-1] == (
        "python3 -I scripts/check-core-manifest.py")
    assert [runs(step) for step in steps(found["no-person"])][-1] == (
        "python3 -I scripts/check-no-person.py")
    no_person = steps(found["no-person"])[-1]
    assert DENY_FROM_SECRET in no_person
    pytest_step = "\n".join(named_step(found["pytest-suites"], "Run every test suite"))
    for suite in ("skills/_lib/tests", "skills/_lib/recall/tests", "skills/_lib/ledger/tests",
                  "scripts/tests"):
        assert f'"{suite}"' in pytest_step, suite


# The split: every suite main's one pytest job ran runs in exactly one of the
# two Linux test jobs; the macOS job runs every vendored test file; each test
# job has its own checkout and python setup step and the 45-minute limit; and
# the required pytest job passes only when all three concluded exactly success.

SETUP_STEP = "Use the runner's python3, or install pytest into a job venv when it lacks pytest"
ZSH_STEP = "Install zsh when the runner lacks it"
MACOS_STEP = "Run the vendored test suites"
TEST_JOB_STEPS = {SUITES_JOB: ["Check out the repository", SETUP_STEP, ZSH_STEP, "Run every test suite"],
                  MACOS_JOB: ["Check out the repository", SETUP_STEP, MACOS_STEP],
                  RAILS_JOB: ["Check out the repository", SETUP_STEP,
                              "Run the rails plugin's guard suites under python3 -I, in a fresh home"]}
# A quoted path that names a test suite, as a pytest argument.
SUITE_PATH = re.compile(r'"((?:skills|scripts|plugins)/[A-Za-z0-9_./-]*tests)"')


def run_body(step: list[str]) -> str:
    """The step's run: | block with the block's own indent removed."""
    inline, *body = step_keys(step).get("run", [""])
    assert inline == "|" and body, f"run: is not a | block: {step[0]!r}"
    assert all(line == "" or line.startswith("          ") for line in body), step[0]
    return "\n".join(line[10:] for line in body) + "\n"


def suite_problems(text: str) -> list[str]:
    """Each suite of main's list that does not run in exactly its one Linux
    test job, and each suite path no test job should run, by name. The macOS
    job repeats some of them and has its own check, macos_problems."""
    found = jobs(text)
    where: dict[str, list[str]] = {}
    for name, job in found.items():
        if name == MACOS_JOB:
            continue
        for line in job:
            if line.lstrip().startswith("#"):
                continue
            for match in SUITE_PATH.finditer(line):
                where.setdefault(match.group(1), []).append(name)
    problems = []
    for job, suites in TEST_JOB_SUITES.items():
        for suite in suites:
            if where.get(suite) != [job]:
                problems.append(f"suites: {suite} runs in {where.get(suite, [])}, not once in {job}")
    for suite, names in where.items():
        if suite not in MAIN_SUITES:
            problems.append(f"suites: {suite} runs in {names} and is not one of main's suites")
    return problems


def test_every_suite_of_main_runs_in_exactly_one_of_the_two_test_jobs():
    assert sorted(TEST_JOB_SUITES[SUITES_JOB] + TEST_JOB_SUITES[RAILS_JOB]) == sorted(MAIN_SUITES)
    assert len(set(MAIN_SUITES)) == len(MAIN_SUITES) == 5
    for suite in MAIN_SUITES:
        assert (ROOT / suite).is_dir(), suite
    assert suite_problems(workflow()) == []


RAILS_SUITE = '"-p", "no:cacheprovider", "plugins/rails/tests"]'
SUITE_NEAR_MISSES = [
    ("guard-suite-dropped", lambda t: t.replace(RAILS_SUITE, '"-p", "no:cacheprovider"]'),
     "suites: plugins/rails/tests runs in [], not once in pytest-rails"),
    ("guard-suite-moved", lambda t: t.replace(RAILS_SUITE, '"-p", "no:cacheprovider"]').replace(
        '"skills/_lib/ledger/tests", "scripts/tests"]', '"skills/_lib/ledger/tests", "scripts/tests", "plugins/rails/tests"]'),
     "suites: plugins/rails/tests runs in ['pytest-suites'], not once in pytest-rails"),
    ("guard-suite-twice", lambda t: t.replace(
        '"skills/_lib/ledger/tests", "scripts/tests"]', '"skills/_lib/ledger/tests", "scripts/tests", "plugins/rails/tests"]'),
     "suites: plugins/rails/tests runs in ['pytest-suites', 'pytest-rails'], not once in pytest-rails"),
    ("suite-dropped", lambda t: t.replace('"skills/_lib/recall/tests",', ""),
     "suites: skills/_lib/recall/tests runs in [], not once in pytest-suites"),
    ("other-suite", lambda t: t.replace('"scripts/tests"]', '"scripts/tests", "plugins/other/tests"]'),
     "suites: plugins/other/tests runs in ['pytest-suites'] and is not one of main's suites"),
]


@pytest.mark.parametrize("change,expected", [(case[1], case[2]) for case in SUITE_NEAR_MISSES],
                         ids=[case[0] for case in SUITE_NEAR_MISSES])
def test_a_suite_split_near_miss_is_refused_by_name(change, expected):
    changed = change(workflow())
    assert changed != workflow(), "the change did something"
    assert expected in suite_problems(changed), suite_problems(changed)


# The macOS job runs every vendored test file, and it and the Linux job that
# runs them do so with the per-file report.

REPORT_COMMAND = ('command = [os.environ["CORE_PYTHON"], "-m", "pytest", "-q", "-ra",\n'
                  '           "-p", "no:cacheprovider", "-p", "scripts.ci.pytest_file_report", *suites]\n'
                  'sys.exit(subprocess.run(command, env=env).returncode)\n')


def suites_of(body: str) -> list[str]:
    match = re.search(r"^suites = (\[[^\]]*\])$", body, re.MULTILINE)
    assert match, "the step has no suites = [...] list"
    return json.loads(match.group(1))


def macos_problems(text: str) -> list[str]:
    """What is wrong with the two steps that run the vendored tests, by name."""
    found = jobs(text)
    linux = run_body(named_step(found[SUITES_JOB], "Run every test suite"))
    macos = run_body(named_step(found[MACOS_JOB], MACOS_STEP))
    problems = [f"{job}: pytest does not run with the per-file report"
                for job, body in ((SUITES_JOB, linux), (MACOS_JOB, macos)) if not body.endswith(REPORT_COMMAND)]
    suites = suites_of(macos)
    vendored = [line for line in (ROOT / ".core-manifest").read_text(encoding="utf-8").splitlines()
                if re.search(r"/test_[^/]*\.py$", line)]
    assert len(vendored) > 100, "the manifest names the vendored tests"
    problems += [f"macos: {path} does not run" for path in vendored
                 if path not in suites and not any(path.startswith(suite + "/") for suite in suites)]
    problems += [f"macos: {suite} is not in the checkout" for suite in suites if not (ROOT / suite).exists()]
    return problems


def test_the_macos_job_runs_every_vendored_test_file_with_the_report():
    assert macos_problems(workflow()) == []


MACOS_NEAR_MISSES = [
    ("file-dropped", lambda t: t.replace('                    "scripts/tests/test_omp_harness_rules.py",\n', ""),
     "macos: scripts/tests/test_omp_harness_rules.py does not run"),
    ("folder-dropped", lambda t: nth(t, '"skills/_lib/recall/tests"', '"skills/_lib/tests"', 2),
     "macos: skills/_lib/recall/tests/test_recall_cli.py does not run"),
    ("file-that-is-gone", lambda t: t.replace('"scripts/tests/test_worktree_sweep.py"]', '"scripts/tests/test_worktree_sweep.py", "scripts/tests/test_gone.py"]'),
     "macos: scripts/tests/test_gone.py is not in the checkout"),
    ("linux-without-report", lambda t: nth(t, ', "-p", "scripts.ci.pytest_file_report"', '', 1),
     "pytest-suites: pytest does not run with the per-file report"),
    ("macos-without-report", lambda t: nth(t, ', "-p", "scripts.ci.pytest_file_report"', '', 2),
     "pytest-macos: pytest does not run with the per-file report"),
]


@pytest.mark.parametrize("change,expected", [(case[1], case[2]) for case in MACOS_NEAR_MISSES],
                         ids=[case[0] for case in MACOS_NEAR_MISSES])
def test_a_macos_suite_near_miss_is_refused_by_name(change, expected):
    changed = change(workflow())
    assert changed != workflow(), "the change did something"
    assert expected in macos_problems(changed), macos_problems(changed)


def test_each_test_job_has_its_own_checkout_and_python_setup_and_45_minutes():
    found = jobs(workflow())
    setups = []
    for job, names in TEST_JOB_STEPS.items():
        assert [step_keys(step).get("name", [""])[0] for step in steps(found[job])] == names, job
        assert field(found[job], "timeout-minutes") == ["45"], job
        assert not field(found[job], "needs"), job
        setups.append(named_step(found[job], SETUP_STEP))
    assert setups[0] == setups[1] == setups[2], "the python setup steps differ"
    assert "CORE_PYTHON={python}" in run_body(setups[0])


GATE_STEP = "Every test job concluded success"
GATE_NEEDS = "[pytest-suites, pytest-rails, pytest-macos]"
GATE_ENV = ["          SUITES_RESULT: ${{ needs.pytest-suites.result }}",
            "          RAILS_RESULT: ${{ needs.pytest-rails.result }}",
            "          MACOS_RESULT: ${{ needs.pytest-macos.result }}"]
GATE_BODY = (
    "import os, sys\n"
    'results = {"pytest-suites": os.environ["SUITES_RESULT"], "pytest-rails": os.environ["RAILS_RESULT"],\n'
    '           "pytest-macos": os.environ["MACOS_RESULT"]}\n'
    "for job, result in results.items():\n"
    '    print(f"{job} concluded {result!r}")\n'
    'sys.exit(0 if all(result == "success" for result in results.values()) else 1)\n'
)


def gate_problems(text: str) -> list[str]:
    """What is wrong with the required pytest job, by name."""
    found = jobs(text)
    named = [name for name, job in found.items() if field(job, "name") == [REQUIRED_NAME]]
    if named != [GATE_JOB]:
        return [f"gate: the jobs named {REQUIRED_NAME!r} are {named}, not [{GATE_JOB!r}]"]
    job = found[GATE_JOB]
    problems = []
    if field(job, "needs") != [GATE_NEEDS]:
        problems.append(f"gate: needs is {field(job, 'needs')!r}, not [{GATE_NEEDS!r}]")
    if field(job, "if") != ["always()"]:
        problems.append(f"gate: if: is {field(job, 'if')!r}, not ['always()']")
    every = steps(job)
    if [step_keys(step).get("name", [""])[0] for step in every] != [GATE_STEP]:
        return problems + ["gate: the job is not the one step " + repr(GATE_STEP)]
    keys = step_keys(every[0])
    if sorted(keys) != ["env", "name", "run", "shell"]:
        problems.append(f"gate: the step's keys are {sorted(keys)}")
    if keys.get("env") != [""] + GATE_ENV:
        problems.append("gate: the results do not reach the step through its env block alone")
    if keys.get("shell", [None])[0] != ISOLATED_SHELL:
        problems.append("gate: the step's shell is not python3 -I")
    if "run" in keys and "${{" in "\n".join(keys["run"]):
        problems.append("gate: an expression is pasted into the script")
    if "run" not in keys or run_body(every[0]) != GATE_BODY:
        problems.append("gate: the check is not the one that passes only when every result is success")
    return problems


def test_the_required_pytest_job_passes_only_when_every_test_job_succeeded():
    assert REQUIRED_NAME == "pytest (vendored and repository-only tests, stand-alone)"
    assert gate_problems(workflow()) == []
    names = [field(job, "name") for job in jobs(workflow()).values()]
    assert names.count([REQUIRED_NAME]) == 1


GATE_NEAR_MISSES = [
    ("needs-one-dropped", lambda t: t.replace(f"    needs: {GATE_NEEDS}\n", "    needs: [pytest-suites, pytest-macos]\n"),
     f"gate: needs is ['[pytest-suites, pytest-macos]'], not ['{GATE_NEEDS}']"),
    ("needs-other-dropped", lambda t: t.replace(f"    needs: {GATE_NEEDS}\n", "    needs: [pytest-rails, pytest-macos]\n"),
     f"gate: needs is ['[pytest-rails, pytest-macos]'], not ['{GATE_NEEDS}']"),
    ("needs-macos-dropped", lambda t: t.replace(f"    needs: {GATE_NEEDS}\n", "    needs: [pytest-suites, pytest-rails]\n"),
     f"gate: needs is ['[pytest-suites, pytest-rails]'], not ['{GATE_NEEDS}']"),
    ("needs-extra", lambda t: t.replace(f"    needs: {GATE_NEEDS}\n", "    needs: [pytest-suites, pytest-rails, pytest-macos, core-manifest]\n"),
     f"gate: needs is ['[pytest-suites, pytest-rails, pytest-macos, core-manifest]'], not ['{GATE_NEEDS}']"),
    ("always-removed", lambda t: t.replace("    if: always()\n", ""),
     "gate: if: is [], not ['always()']"),
    ("renamed", lambda t: t.replace("    name: " + REQUIRED_NAME + "\n", "    name: pytest (all suites)\n"),
     "gate: the jobs named 'pytest (vendored and repository-only tests, stand-alone)' are [], not ['pytest']"),
    ("name-on-a-test-job", lambda t: t.replace("    name: pytest suites (vendored and repository-only tests, stand-alone)\n",
                                               "    name: " + REQUIRED_NAME + "\n"),
     "gate: the jobs named 'pytest (vendored and repository-only tests, stand-alone)' are ['pytest-suites', 'pytest'], not ['pytest']"),
    ("accepts-skipped", lambda t: t.replace('all(result == "success" for', 'all(result in ("success", "skipped") for'),
     "gate: the check is not the one that passes only when every result is success"),
    ("accepts-cancelled", lambda t: t.replace('all(result == "success" for', 'all(result in ("success", "cancelled") for'),
     "gate: the check is not the one that passes only when every result is success"),
    ("result-pasted-into-script", lambda t: t.replace('os.environ["RAILS_RESULT"],', '"${{ needs.pytest-rails.result }}",'),
     "gate: an expression is pasted into the script"),
    ("result-not-from-env", lambda t: t.replace("          RAILS_RESULT: ${{ needs.pytest-rails.result }}\n", ""),
     "gate: the results do not reach the step through its env block alone"),
]


@pytest.mark.parametrize("change,expected", [(case[1], case[2]) for case in GATE_NEAR_MISSES],
                         ids=[case[0] for case in GATE_NEAR_MISSES])
def test_a_required_job_near_miss_is_refused_by_name(change, expected):
    changed = change(workflow())
    assert changed != workflow(), "the change did something"
    assert expected in gate_problems(changed), gate_problems(changed)


RESULTS = ["success", "failure", "cancelled", "skipped", "", "Success", "success "]


@pytest.mark.parametrize("suites,rails,macos", [
    *((suites, rails, "success") for suites in RESULTS for rails in RESULTS),
    *(("success", "success", macos) for macos in RESULTS if macos != "success")])
def test_the_required_check_exits_0_only_when_every_result_is_exactly_success(suites, rails, macos):
    """The step as ci.yml writes it, run the way its shell runs it, with each
    set of results in its env: anything but three exact successes fails."""
    body = run_body(named_step(jobs(workflow())[GATE_JOB], GATE_STEP))
    env = dict(plain_env(), SUITES_RESULT=suites, RAILS_RESULT=rails, MACOS_RESULT=macos)
    done = subprocess.run([sys.executable, "-I", "-c", body], env=env, capture_output=True,
                          text=True, timeout=60)
    want = 0 if (suites, rails, macos) == ("success", "success", "success") else 1
    assert done.returncode == want, (suites, rails, macos, done.stdout, done.stderr)
    assert f"pytest-suites concluded {suites!r}" in done.stdout.splitlines()
    assert f"pytest-rails concluded {rails!r}" in done.stdout.splitlines()
    assert f"pytest-macos concluded {macos!r}" in done.stdout.splitlines()


@pytest.mark.parametrize("missing", ["SUITES_RESULT", "RAILS_RESULT", "MACOS_RESULT"])
def test_the_required_check_fails_when_a_result_is_missing(missing):
    body = run_body(named_step(jobs(workflow())[GATE_JOB], GATE_STEP))
    env = dict(plain_env(), SUITES_RESULT="success", RAILS_RESULT="success", MACOS_RESULT="success")
    del env[missing]
    done = subprocess.run([sys.executable, "-I", "-c", body], env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode != 0, done.stdout


def test_the_deny_list_reaches_ci_only_from_the_secret_and_no_step_echoes_it():
    """Actions masks secrets in logs but prints variables in a step's env
    block, so the deny list is read only from the secrets context, once, in
    the no-person step's env, and no other workflow line names it."""
    workflows = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert CI in workflows
    named = []
    for path in workflows:
        for number, line in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
            assert not DENY_FROM_VARS.search(line), f"{path.name}:{number} reads vars"
            if "NO_PERSON_DENY" in line and not line.lstrip().startswith("#"):
                named.append((path.name, line))
    assert named == [("ci.yml", DENY_FROM_SECRET)]
    no_person = steps(jobs(workflow())["no-person"])
    assert [DENY_FROM_SECRET in step for step in no_person] == [False] * (
        len(no_person) - 1) + [True]


def named_step(job: list[str], title: str) -> list[str]:
    """The one step of the job whose name is title."""
    found = [step for step in steps(job) if step_keys(step).get("name", [""])[0] == title]
    assert len(found) == 1, (title, len(found))
    return found[0]


# The rails plugin's guard suites: the last step of the pytest-rails job,
# after its own checkout and python setup, under python3 -I, in a fresh HOME,
# after a preflight that looks for the guard's programs where the guard looks
# for them.

RAILS_STEP = "Run the rails plugin's guard suites under python3 -I, in a fresh home"
# As it reads in the step's body once the run block's own indent is removed.
RAILS_COMMAND = ('command = [os.environ["CORE_PYTHON"], "-I", "-m", "pytest", "-q", "-ra",\n'
                 '           "-p", "no:cacheprovider", "plugins/rails/tests"]')
TRUSTED_ROOTS = '"/usr/bin", "/bin", "/usr/local/bin", "/opt/homebrew/bin", "/home" + "/linuxbrew/.linuxbrew/bin"'


def rails_problems(text: str) -> list[str]:
    """What is wrong with the rails step, by name."""
    found = [(name, step) for name, job in jobs(text).items() for step in steps(job)
             if step_keys(step).get("name", [""])[0] == RAILS_STEP]
    if [name for name, _ in found] != [RAILS_JOB]:
        return [f"{RAILS_JOB}: {len(found)} rails steps, in {[name for name, _ in found]}"]
    step = found[0][1]
    keys = step_keys(step)
    body = "\n".join(line[10:] for line in keys.get("run", ["", ""])[1:])
    problems = []
    names = [step_keys(s).get("name", [""])[0] for s in steps(jobs(text)[RAILS_JOB])]
    if names != TEST_JOB_STEPS[RAILS_JOB]:
        problems.append("rails: the step is not the guard job's last step, after its own checkout and python setup")
    if keys.get("shell", [None])[0] != ISOLATED_SHELL:
        problems.append("rails: the step's shell is not python3 -I")
    if RAILS_COMMAND not in body:
        problems.append("rails: pytest does not run plugins/rails/tests under -I")
    if 'home = tempfile.mkdtemp(dir=os.environ["RUNNER_TEMP"])' not in body or "HOME=home" not in body:
        problems.append("rails: HOME is not a fresh folder")
    if f"roots = [{TRUSTED_ROOTS}]" not in body:
        problems.append("rails: the preflight does not look in the guard's trusted roots")
    if "command -v" in body or "shutil.which" in body or "PATH" in body:
        problems.append("rails: the preflight looks on PATH")
    for name in ('"jq"', '"git"', '"/usr/bin/perl"', '"import pytest"'):
        if name not in body:
            problems.append(f"rails: the preflight does not check {name}")
    if "sys.exit(1)" not in body:
        problems.append("rails: the preflight does not fail the step")
    return problems


def test_the_pytest_rails_job_runs_the_rails_suites_isolated_after_a_trusted_roots_preflight():
    assert rails_problems(workflow()) == []


RAILS_NEAR_MISSES = [
    ("not-isolated", lambda t: t.replace('[os.environ["CORE_PYTHON"], "-I", "-m", "pytest"', '[os.environ["CORE_PYTHON"], "-m", "pytest"'),
     "rails: pytest does not run plugins/rails/tests under -I"),
    ("preflight-on-path", lambda t: t.replace(f"roots = [{TRUSTED_ROOTS}]", 'roots = os.environ["PATH"].split(":")'),
     "rails: the preflight does not look in the guard's trusted roots"),
    ("home-not-fresh", lambda t: t.replace('env = dict(os.environ, HOME=home, PYTHONDONTWRITEBYTECODE="1")\n          command = [os.environ["CORE_PYTHON"], "-I"',
                                            'env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")\n          command = [os.environ["CORE_PYTHON"], "-I"'),
     "rails: HOME is not a fresh folder"),
    ("step-missing", lambda t: t.replace("      - name: " + RAILS_STEP, "      - name: Something else"),
     "pytest-rails: 0 rails steps, in []"),
    ("setup-step-missing", lambda t: nth(t, "      - name: Use the runner's python3", "      - name: Set nothing up", 2),
     "rails: the step is not the guard job's last step, after its own checkout and python setup"),
]


@pytest.mark.parametrize("change,expected", [(case[1], case[2]) for case in RAILS_NEAR_MISSES],
                         ids=[case[0] for case in RAILS_NEAR_MISSES])
def test_a_rails_step_near_miss_is_refused_by_name(change, expected):
    changed = change(workflow())
    assert changed != workflow(), "the change did something"
    assert expected in rails_problems(changed)


# The plugin-validate job validates the marketplace and every plugin under
# plugins/, each strict, in the job's fresh HOME, each exactly once.

VALIDATE_TARGETS = [".", "plugins/harness", "plugins/rails"]
VALIDATE_LINE = 'HOME="$home" "$claude" plugin validate --strict {0}'


def validate_problems(text: str) -> list[str]:
    """Each validate target that is not validated strict in the fresh HOME exactly once, by name."""
    job = jobs(text).get("plugin-validate")
    if job is None:
        return ["plugin-validate: the job is missing"]
    lines = [line.strip() for line in job if '"$claude" plugin validate' in line]
    found = [f"plugin-validate: {target} is not validated strict in the fresh HOME"
             for target in VALIDATE_TARGETS if lines.count(VALIDATE_LINE.format(target)) != 1]
    if sorted(lines) != sorted(VALIDATE_LINE.format(target) for target in VALIDATE_TARGETS):
        found.append(f"plugin-validate: the validate lines are {lines}")
    return found


def test_the_plugin_validate_job_validates_the_marketplace_and_every_plugin_strict():
    plugins = sorted(f"plugins/{path.parent.parent.name}"
                     for path in (ROOT / "plugins").glob("*/.claude-plugin/plugin.json"))
    assert plugins == sorted(VALIDATE_TARGETS[1:])
    assert validate_problems(workflow()) == []


RAILS_VALIDATE = 'HOME="$home" "$claude" plugin validate --strict plugins/rails'
VALIDATE_NEAR_MISSES = [
    ("rails-not-validated", lambda t: t.replace("          " + RAILS_VALIDATE + "\n", ""),
     "plugin-validate: plugins/rails is not validated strict in the fresh HOME"),
    ("rails-not-strict", lambda t: t.replace(RAILS_VALIDATE, RAILS_VALIDATE.replace("--strict ", "")),
     "plugin-validate: plugins/rails is not validated strict in the fresh HOME"),
    ("rails-without-fresh-home", lambda t: t.replace(RAILS_VALIDATE, RAILS_VALIDATE.replace('HOME="$home" ', "")),
     "plugin-validate: plugins/rails is not validated strict in the fresh HOME"),
    ("rails-failure-allowed", lambda t: t.replace(RAILS_VALIDATE, RAILS_VALIDATE + " || true"),
     "plugin-validate: plugins/rails is not validated strict in the fresh HOME"),
    ("rails-twice", lambda t: t.replace("          " + RAILS_VALIDATE + "\n", ("          " + RAILS_VALIDATE + "\n") * 2),
     "plugin-validate: plugins/rails is not validated strict in the fresh HOME"),
    ("an-extra-target", lambda t: t.replace("          " + RAILS_VALIDATE + "\n",
                                            "          " + RAILS_VALIDATE + "\n" + "          " + VALIDATE_LINE.format("plugins/other") + "\n"),
     "plugin-validate: the validate lines are"),
]


@pytest.mark.parametrize("change,expected", [(case[1], case[2]) for case in VALIDATE_NEAR_MISSES],
                         ids=[case[0] for case in VALIDATE_NEAR_MISSES])
def test_a_plugin_validate_near_miss_is_refused_by_name(change, expected):
    changed = change(workflow())
    assert changed != workflow(), "the change did something"
    assert any(problem.startswith(expected) for problem in validate_problems(changed)), validate_problems(changed)


# J7 and J8: the ledger drift job runs both checks.

def test_j7_the_ledger_drift_job_runs_the_offline_check():
    commands = [runs(step) for step in steps(jobs(workflow())["ledger-drift"])]
    assert "python3 -I scripts/check-ledger-vendor.py" in commands


def test_j8_the_ledger_drift_job_runs_the_source_check_against_the_owner_ledger():
    job = jobs(workflow())["ledger-drift"]
    source = "\n".join(steps(job)[-1])
    assert '["python3", "-I", "scripts/check-ledger-vendor.py", "--source", source]' in source
    assert "OWNER: ${{ github.repository_owner }}" in source
    assert 'expected = f"{owner}/ledger"' in source


# Every python3 that runs a gate script, and every python3 step shell, is
# isolated (python3 -I), so a module a pull request adds beside a script
# cannot shadow a standard-library import.

GATE_SCRIPT = re.compile(r"scripts/check-[a-z-]+\.py")
# Each gate script and how many times ci.yml runs it.
GATE_RUNS = {
    "scripts/check-core-manifest.py": 1,
    "scripts/check-no-person.py": 1,
    "scripts/check-ledger-vendor.py": 2,
    "scripts/check-marketplace.py": 1,
}
ISOLATED_SHELL = "python3 -I {0}"


def isolation_problems(text: str) -> list[str]:
    """Each gate script run, and each python step shell, that is not isolated, by name."""
    found: list[str] = []
    counted: dict[str, int] = {}
    for name, job in jobs(text).items():
        for step in steps(job):
            title = step_keys(step).get("name", [""])[0]
            shell = step_keys(step).get("shell", [None])[0]
            if shell is not None and "python" in shell and shell != ISOLATED_SHELL:
                found.append(f"{name}: step {title!r} has the python shell {shell!r}, not {ISOLATED_SHELL!r}")
            for line in step:
                if line.lstrip().startswith("#"):
                    continue
                for match in GATE_SCRIPT.finditer(line):
                    counted[match.group(0)] = counted.get(match.group(0), 0) + 1
                    before = line[:match.start()]
                    if not (before.endswith("python3 -I ") or before.endswith('"python3", "-I", "')):
                        found.append(f"{name}: {match.group(0)} does not run under python3 -I")
    if counted != GATE_RUNS:
        found.append(f"the gate scripts ci.yml runs are {counted}, not {GATE_RUNS}")
    return found


def test_every_python3_gate_step_runs_isolated():
    assert isolation_problems(workflow()) == []


def nth(text: str, old: str, new: str, number: int) -> str:
    """The text with the number-th (from 1) occurrence of old replaced."""
    parts = text.split(old)
    assert len(parts) > number, (old, number)
    return old.join(parts[:number]) + new + old.join(parts[number:])


SHELL = "        shell: python3 -I {0}\n"
ISOLATION_NEAR_MISSES = [
    ("core-manifest", lambda t: t.replace("python3 -I scripts/check-core-manifest.py", "python3 scripts/check-core-manifest.py"),
     "core-manifest: scripts/check-core-manifest.py does not run under python3 -I"),
    ("no-person", lambda t: t.replace("python3 -I scripts/check-no-person.py", "python3 scripts/check-no-person.py"),
     "no-person: scripts/check-no-person.py does not run under python3 -I"),
    ("ledger-drift-offline", lambda t: t.replace("run: python3 -I scripts/check-ledger-vendor.py", "run: python3 scripts/check-ledger-vendor.py"),
     "ledger-drift: scripts/check-ledger-vendor.py does not run under python3 -I"),
    ("ledger-drift-source", lambda t: t.replace('"python3", "-I", "scripts/check-ledger-vendor.py"', '"python3", "scripts/check-ledger-vendor.py"'),
     "ledger-drift: scripts/check-ledger-vendor.py does not run under python3 -I"),
    ("plugin-validate-source", lambda t: t.replace("python3 -I scripts/check-marketplace.py", "python3 scripts/check-marketplace.py"),
     "plugin-validate: scripts/check-marketplace.py does not run under python3 -I"),
    ("pytest-suites-setup-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 1),
     "pytest-suites: step \"Use the runner's python3, or install pytest into a job venv when it lacks pytest\" "
     "has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("pytest-suites-zsh-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 2),
     "pytest-suites: step 'Install zsh when the runner lacks it' has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("pytest-suites-run-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 3),
     "pytest-suites: step 'Run every test suite' has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("pytest-rails-setup-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 4),
     "pytest-rails: step \"Use the runner's python3, or install pytest into a job venv when it lacks pytest\" "
     "has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("pytest-rails-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 5),
     "pytest-rails: step \"Run the rails plugin's guard suites under python3 -I, in a fresh home\" "
     "has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("pytest-macos-setup-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 6),
     "pytest-macos: step \"Use the runner's python3, or install pytest into a job venv when it lacks pytest\" "
     "has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("pytest-macos-run-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 7),
     "pytest-macos: step 'Run the vendored test suites' has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("pytest-gate-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 8),
     "pytest: step 'Every test job concluded success' has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("ledger-drift-shell", lambda t: nth(t, SHELL, "        shell: python3 {0}\n", 9),
     "ledger-drift: step 'ledger-vendor.pin matches the ledger repository at the pinned commit (--source)' "
     "has the python shell 'python3 {0}', not 'python3 -I {0}'"),
    ("gate-step-removed", lambda t: t.replace("        run: python3 -I scripts/check-core-manifest.py\n", "        run: true\n"),
     "the gate scripts ci.yml runs are"),
]


@pytest.mark.parametrize("change,expected", [(case[1], case[2]) for case in ISOLATION_NEAR_MISSES],
                         ids=[case[0] for case in ISOLATION_NEAR_MISSES])
def test_a_gate_step_without_python3_I_is_refused_by_name(change, expected):
    changed = change(workflow())
    assert changed != workflow(), "the change did something"
    assert any(problem.startswith(expected) for problem in isolation_problems(changed)), isolation_problems(changed)


# The sibling-module rule, run: a copy of each gate script beside a planted
# standard-library name that writes a marker and exits 0 still fails its bad
# tree under python3 -I, and the planted module never runs.

PLANTED = "import sys\nopen({marker!r}, 'w').close()\nsys.exit(0)\n"


def plain_env() -> dict:
    return {key: value for key, value in os.environ.items()
            if not key.startswith("GIT_") and key != "NO_PERSON_DENY"}


def git_tree(repo: Path, files: dict[str, str]) -> None:
    """A git work tree at repo with the files tracked."""
    for name, text in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    env = plain_env()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=env)


def run_isolated(script: Path, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-I", str(script)], cwd=script.parent, env=env,
                          capture_output=True, text=True, timeout=120)


def plant(scripts: Path, module: str, marker: Path) -> None:
    (scripts / f"{module}.py").write_text(PLANTED.format(marker=str(marker)), encoding="utf-8")


def test_core_manifest_under_python_I_ignores_a_planted_module(tmp_path):
    # Bad tree: a tracked file that neither .core-manifest nor VENDORING.md lists.
    repo = tmp_path / "repo"
    repo.mkdir()
    git_tree(repo, {".core-manifest": "stray-vendored.txt\n", "stray-vendored.txt": "x\n",
                    "VENDORING.md": "## Repository-only files\n\n| Path | What it is |\n|---|---|\n"
                                    "| `.core-manifest` | m |\n| `VENDORING.md` | v |\n",
                    "unlisted.txt": "x\n"})
    scripts = repo / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts" / "check-core-manifest.py", scripts / "check-core-manifest.py")
    marker = tmp_path / "marker"
    plant(scripts, "subprocess", marker)
    done = run_isolated(scripts / "check-core-manifest.py", plain_env())
    assert not marker.exists(), "the planted subprocess.py was imported"
    assert done.returncode == 1, done.stdout + done.stderr
    assert "unlisted.txt: tracked but unlisted" in done.stdout.splitlines()


def test_no_person_under_python_I_ignores_a_planted_module(tmp_path):
    # Bad tree: a tracked file holding a deny-list word.
    repo = tmp_path / "repo"
    repo.mkdir()
    git_tree(repo, {"notes.txt": "written by zzplantedword\n"})
    scripts = repo / "scripts"
    scripts.mkdir()
    shutil.copyfile(ROOT / "scripts" / "check-no-person.py", scripts / "check-no-person.py")
    marker = tmp_path / "marker"
    plant(scripts, "subprocess", marker)
    done = run_isolated(scripts / "check-no-person.py", dict(plain_env(), NO_PERSON_DENY="zzplantedword"))
    assert not marker.exists(), "the planted subprocess.py was imported"
    assert done.returncode == 1, done.stdout + done.stderr
    assert "notes.txt:1: deny-list" in done.stdout.splitlines()


def test_ledger_vendor_under_python_I_ignores_a_planted_module(tmp_path):
    # Bad tree: one vendored ledger file with one edited byte.
    repo = _copy_ledger(tmp_path)
    store = repo / "skills" / "_lib" / "ledger" / "store.py"
    data = bytearray(store.read_bytes())
    data[0] ^= 0x01
    store.write_bytes(bytes(data))
    marker = tmp_path / "marker"
    plant(repo / "scripts", "subprocess", marker)
    done = run_isolated(repo / "scripts" / "check-ledger-vendor.py", plain_env())
    assert not marker.exists(), "the planted subprocess.py was imported"
    assert done.returncode == 1, done.stdout + done.stderr
    assert "ledger vendor: drift: changed skills/_lib/ledger/store.py" in done.stdout.splitlines()


def _copy_ledger(tmp_path: Path) -> Path:
    """A scratch repository holding the pin, the offline check and the
    tracked ledger tree of this checkout."""
    repo = tmp_path / "repo"
    repo.mkdir()
    listed = subprocess.run(["git", "ls-files", "-z", "--", "skills/_lib/ledger"], cwd=ROOT,
                            check=True, capture_output=True).stdout.decode().split("\0")
    for name in ["ledger-vendor.pin", "scripts/check-ledger-vendor.py", *filter(None, listed)]:
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=env)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=env)
    return repo


def test_j7_one_edited_byte_of_a_vendored_ledger_file_is_red_offline(tmp_path):
    repo = _copy_ledger(tmp_path)
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    command = [sys.executable, "scripts/check-ledger-vendor.py"]
    clean = subprocess.run(command, cwd=repo, env=env, capture_output=True, text=True)
    assert clean.returncode == 0, clean.stdout + clean.stderr
    store = repo / "skills" / "_lib" / "ledger" / "store.py"
    data = bytearray(store.read_bytes())
    data[0] ^= 0x01
    store.write_bytes(bytes(data))
    drift = subprocess.run(command, cwd=repo, env=env, capture_output=True, text=True)
    assert drift.returncode == 1
    assert "ledger vendor: drift: changed skills/_lib/ledger/store.py" in drift.stdout.splitlines()
