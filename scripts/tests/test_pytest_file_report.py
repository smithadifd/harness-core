"""The per-file test report CI prints: every count, a file that skips whole, an
absent file, and an unchanged pytest run, each against a scratch suite."""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1] / "ci" / "pytest_file_report.py"

MIXED = """
import pytest
def test_passes(): pass
def test_passes_too(): pass
def test_skips(): pytest.skip("no tool")
@pytest.mark.xfail
def test_expected_failure(): assert False
"""
MODULE_SKIP = """
import pytest
pytest.skip("no tool", allow_module_level=True)
def test_never_collected(): pass
"""
MARKED_SKIP = """
import pytest
pytestmark = pytest.mark.skipif(True, reason="no tool")
def test_one(): pass
def test_two(): pass
"""
FAILS = """
import pytest
@pytest.fixture
def broken_teardown():
    yield
    raise RuntimeError("teardown")
@pytest.fixture
def broken_setup():
    raise RuntimeError("setup")
def test_passes(): pass
def test_fails(): assert False
def test_teardown_error(broken_teardown): pass
def test_setup_error(broken_setup): pass
"""


def run(root: Path, files: dict[str, str], *arguments: str) -> tuple[int, list[str], str]:
    """The exit code, the report's lines without their prefix, and the output
    of a run that loads the plugin the way ci.yml does."""
    (root / "scripts" / "ci").mkdir(parents=True)
    shutil.copyfile(PLUGIN, root / "scripts" / "ci" / "pytest_file_report.py")
    for name, text in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "-p", "scripts.ci.pytest_file_report", *arguments],
                          cwd=root, env=env, capture_output=True, text=True, timeout=120)
    prefix = "file-report: "
    return done.returncode, [line[len(prefix):] for line in done.stdout.splitlines()
                             if line.startswith(prefix)], done.stdout + done.stderr


def test_a_green_run_lists_every_file_with_its_counts(tmp_path):
    code, lines, output = run(tmp_path, {
        "suite/test_mixed.py": MIXED,
        "suite/deep/test_marked.py": MARKED_SKIP,
        "suite/test_module.py": MODULE_SKIP,
        "suite/other_test.py": "def test_one(): pass\n",
        "suite/helper.py": "",
    }, "suite")
    assert code == 0, output
    assert lines == [
        f"system={platform.system()} python={platform.python_version()} files=4",
        "passed=0 failed=0 skipped=2 not-run=0 suite/deep/test_marked.py",
        "passed=1 failed=0 skipped=0 not-run=0 suite/other_test.py",
        "passed=2 failed=0 skipped=2 not-run=0 suite/test_mixed.py",
        "passed=0 failed=0 skipped=1 not-run=0 suite/test_module.py",
    ]


def test_a_file_that_gives_pytest_no_test_is_absent(tmp_path):
    code, lines, output = run(tmp_path, {
        "suite/conftest.py": "collect_ignore = ['test_ignored.py']\n",
        "suite/test_ignored.py": "def test_one(): pass\n",
        "suite/test_empty.py": "",
        "suite/test_here.py": "def test_one(): pass\n",
    }, "suite")
    assert code == 0, output
    assert lines[1:] == [
        "ABSENT suite/test_empty.py",
        "passed=1 failed=0 skipped=0 not-run=0 suite/test_here.py",
        "ABSENT suite/test_ignored.py",
    ]


def test_a_failed_run_keeps_its_exit_code_and_counts_each_test_once(tmp_path):
    code, lines, output = run(tmp_path, {"suite/test_fails.py": FAILS}, "suite")
    assert code == 1, output
    assert lines[1:] == ["passed=1 failed=3 skipped=0 not-run=0 suite/test_fails.py"]


def test_a_test_that_skips_after_its_call_passed_is_skipped(tmp_path):
    code, lines, output = run(tmp_path, {
        "suite/test_late.py": "import pytest\n@pytest.fixture\ndef late():\n    yield\n    pytest.skip('late')\n"
                              "def test_one(late): pass\n",
    }, "suite")
    assert code == 0, output
    assert lines[1:] == ["passed=0 failed=0 skipped=1 not-run=0 suite/test_late.py"]


def test_a_file_that_does_not_import_is_one_failure(tmp_path):
    code, lines, output = run(tmp_path, {
        "suite/test_broken.py": "import no_such_module_here\n",
        "suite/test_here.py": "def test_one(): pass\n",
    }, "suite")
    assert code == 2, output
    assert lines[1:] == [
        "passed=0 failed=1 skipped=0 not-run=0 suite/test_broken.py",
        "passed=0 failed=0 skipped=0 not-run=1 suite/test_here.py",
    ]


def test_a_deselected_test_is_not_run(tmp_path):
    code, lines, output = run(tmp_path, {
        "suite/test_two.py": "def test_kept(): pass\ndef test_dropped(): pass\n",
    }, "--deselect=suite/test_two.py::test_dropped", "suite")
    assert code == 0, output
    assert lines[1:] == ["passed=1 failed=0 skipped=0 not-run=1 suite/test_two.py"]


def test_a_test_counts_for_the_file_that_collects_it(tmp_path):
    """A test a file inherits from another module is that file's own."""
    code, lines, output = run(tmp_path, {
        "suite/shared_cases.py": "class Cases:\n    def test_one(self): pass\n",
        "suite/test_user.py": "from shared_cases import Cases\nclass TestUser(Cases): pass\n",
    }, "suite/test_user.py")
    assert code == 0, output
    assert lines[1:] == ["passed=1 failed=0 skipped=0 not-run=0 suite/test_user.py"]


@pytest.mark.parametrize("arguments,code", [(["suite/test_gone.py"], 4), (["suite"], 5)],
                         ids=["no-such-file", "no-tests"])
def test_a_run_with_no_test_fails(tmp_path, arguments, code):
    found, lines, output = run(tmp_path, {"suite/test_empty.py": ""}, *arguments)
    assert found == code, output
    assert not re.search(r"passed=[1-9]", "\n".join(lines))


def test_the_tests_see_the_program_name_of_a_plain_pytest_run(tmp_path):
    code, lines, output = run(tmp_path, {
        "suite/test_name.py": "import sys\nfrom pathlib import Path\n"
                              "def test_name(): assert Path(sys.argv[0]).parts[-2:] == ('pytest', '__main__.py')\n",
    }, "suite")
    assert code == 0, output
    assert lines[1:] == ["passed=1 failed=0 skipped=0 not-run=0 suite/test_name.py"]
