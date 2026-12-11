"""fprime-basic-int-types: a basic int is accepted only where a known external API dictates it."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "native" / "build" / "libFprimeTidy.so"
FIXTURE = ROOT / "native" / "test" / "fixtures" / "basic_int_external_api.cpp"


def _clang_tidy():
    path_file = PLUGIN.parent / "clang-tidy-path.txt"
    if path_file.exists():
        return path_file.read_text(encoding="utf-8").strip()
    return shutil.which("clang-tidy")


@pytest.mark.skipif(not PLUGIN.exists() or not _clang_tidy(), reason="native plugin not built")
def test_only_declarations_not_dictated_by_an_external_api_are_reported():
    expected = {
        number
        for number, line in enumerate(FIXTURE.read_text(encoding="utf-8").splitlines(), 1)
        if "// flagged" in line
    }
    proc = subprocess.run(
        [
            _clang_tidy(),
            f"--load={PLUGIN}",
            "--config={}",
            "--checks=-*,fprime-basic-int-types",
            "--quiet",
            str(FIXTURE),
            "--",
            "-std=c++14",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    reported = {int(m.group(1)) for m in re.finditer(r"\.cpp:(\d+):\d+: warning: .*basic integral type", proc.stdout)}
    assert expected and reported == expected
