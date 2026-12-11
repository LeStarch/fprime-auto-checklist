"""Native-only fixtures: each line marked ``// flagged`` must be reported by the check, and no other."""

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "native" / "build" / "libFprimeTidy.so"
FIXTURES = ROOT / "native" / "test" / "fixtures"

#: fixture file -> the check it exercises
CASES = {
    "basic_int_auto.cpp": "fprime-basic-int-types",
    "magic_numbers_float_unit.cpp": "fprime-magic-numbers",
    "command_response_nonlocal_storage.cpp": "fprime-command-response",
}


def _clang_tidy():
    path_file = PLUGIN.parent / "clang-tidy-path.txt"
    if path_file.exists():
        return path_file.read_text(encoding="utf-8").strip()
    return shutil.which("clang-tidy")


def reported_lines(fixture: Path, check: str):
    # Analysed from a neutral directory: some checks skip files under a test directory.
    with tempfile.TemporaryDirectory(prefix="fac-native-") as directory:
        source = Path(directory) / fixture.name
        shutil.copyfile(fixture, source)
        proc = subprocess.run(
            [_clang_tidy(), f"--load={PLUGIN}", "--config={}", f"--checks=-*,{check}", "--quiet", str(source)]
            + ["--", "-std=c++14"],
            capture_output=True,
            text=True,
            check=False,
        )
    assert " error: " not in proc.stdout, proc.stdout
    pattern = rf"{re.escape(fixture.name)}:(\d+):\d+: warning: .*\[{re.escape(check)}\]"
    return {int(m.group(1)) for m in re.finditer(pattern, proc.stdout)}


@pytest.mark.skipif(not PLUGIN.exists() or not _clang_tidy(), reason="native plugin not built")
@pytest.mark.parametrize("name", sorted(CASES))
def test_fixture_reports_exactly_the_flagged_lines(name):
    fixture = FIXTURES / name
    lines = fixture.read_text(encoding="utf-8").splitlines()
    expected = {number for number, line in enumerate(lines, 1) if line.rstrip().endswith("// flagged")}
    assert expected, "a fixture needs negative cases"
    assert reported_lines(fixture, CASES[name]) == expected


def test_every_fixture_is_listed():
    assert {p.name for p in FIXTURES.glob("*.cpp")} - {"basic_int_external_api.cpp"} == set(CASES)
