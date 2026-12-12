"""U4: the leak check runs the unit tests through ``fprime-util check`` and reads CTest's results."""

import json
import os
import stat

import pytest

from fprime_auto_checklist.checks import check_leaks

HEADER = """[INFO] Running CTest with context: ['{names}']
test 1
    Start 1: {first}

1: Test command: /proj/build-fprime-automatic-native-ut/bin/Linux/{first}
1: Working Directory: /proj/Lib/Comp
"""
PASSED = "1: [  PASSED  ] 3 tests.\n1/1 Test #1: Lib_Comp_ut_exe ...............   Passed    0.31 sec\n"
LEAK = """1: [  PASSED  ] 3 tests.
1: =================================================================
1: ==4242==ERROR: LeakSanitizer: detected memory leaks
1: Direct leak of 48 byte(s) in 1 object(s) allocated from:
1: SUMMARY: AddressSanitizer: 48 byte(s) leaked in 1 allocation(s).
1/1 Test #1: Lib_Comp_ut_exe ...............***Failed    0.33 sec
"""
TEST_FAILURE = """1: /proj/Lib/Comp/test/ut/Main.cpp:11: Failure
1: Expected equality of these values:
1: [  FAILED  ] Planted.Failure (0 ms)
1/1 Test #1: Lib_Comp_ut_exe ...............***Failed    0.30 sec
"""
ABORT = """1: Assert: "Comp.cpp:12"
1/1 Test #1: Lib_Comp_ut_exe ...............Subprocess aborted***Exception:   0.30 sec
"""
USE_AFTER_FREE = """1: ==7==ERROR: AddressSanitizer: heap-use-after-free on address 0x602000000010
1: SUMMARY: AddressSanitizer: heap-use-after-free Comp.cpp:9 in f()
1/1 Test #1: Lib_Comp_ut_exe ...............***Failed    0.30 sec
"""
TWO = """1: Working Directory: /proj/Lib/Comp
1: [  PASSED  ] 2 tests.
1/2 Test #1: CompTestNominal ...............   Passed    0.31 sec
2: Working Directory: /proj/Lib/Comp
2: ==9==ERROR: LeakSanitizer: detected memory leaks
2: SUMMARY: AddressSanitizer: 16 byte(s) leaked in 1 allocation(s).
2/2 Test #2: CompTestError .................***Failed    0.31 sec
"""


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project whose ``fprime-util`` prints a canned CTest run and records how it was called."""
    (tmp_path / "settings.ini").write_text("[fprime]\n")
    module = tmp_path / "Lib" / "Comp"
    module.mkdir(parents=True)
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    script = bindir / "fprime-util"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"here = {str(tmp_path)!r}\n"
        "json.dump({'argv': sys.argv[1:], 'cwd': os.getcwd(), 'asan': os.environ.get('ASAN_OPTIONS'),\n"
        "           'lsan': os.environ.get('LSAN_OPTIONS')}, open(os.path.join(here, 'call.json'), 'w'))\n"
        "sys.stdout.write(open(os.path.join(here, 'output.txt')).read())\n"
        "sys.exit(int(open(os.path.join(here, 'exit.txt')).read()))\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("ASAN_OPTIONS", raising=False)
    monkeypatch.delenv("LSAN_OPTIONS", raising=False)

    def run(output, code, executables=("Lib_Comp_ut_exe",), instrumented=True):
        (tmp_path / "output.txt").write_text(output)
        (tmp_path / "exit.txt").write_text(str(code))
        for name in executables:
            exe = tmp_path / "build-fprime-automatic-native-ut" / "bin" / "Linux" / name
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.write_bytes(b"\x7fELF__asan_init" if instrumented else b"\x7fELF")
        records = tmp_path / "records.jsonl"
        records.unlink(missing_ok=True)
        code = check_leaks.main(["--module", str(module), "--jobs", "4", "--json-output", str(records)])
        return code, json.loads(records.read_text()), json.loads((tmp_path / "call.json").read_text())

    return module, run


def test_clean_run_passes_and_goes_through_fprime_util_check(project):
    module, run = project
    code, record, call = run(HEADER.format(names="Lib_Comp_ut_exe", first="Lib_Comp_ut_exe") + PASSED, 0)
    assert code == 0 and record["status"] == "pass"
    assert "Lib_Comp_ut_exe" in record["detail"] and "fprime-util check" in record["detail"]
    assert call["argv"] == ["check", "-j", "4"]
    assert call["cwd"] == str(module)  # the test's own working directory is left to CTest
    assert "detect_leaks=1" in call["asan"] and "exitcode=23" in call["asan"] and "exitcode=23" in call["lsan"]


def test_planted_leak_fails_the_row_as_a_leak(project):
    _, run = project
    code, record, _ = run(LEAK, 8)
    assert code == 1 and record["status"] == "fail"
    assert any("LeakSanitizer: detected memory leaks" in f for f in record["failures"])
    assert not any("unit test failure" in f for f in record["failures"])


def test_memory_error_fails_the_row(project):
    _, run = project
    code, record, _ = run(USE_AFTER_FREE, 8)
    assert code == 1 and any("heap-use-after-free" in f for f in record["failures"])


@pytest.mark.parametrize("output", [TEST_FAILURE, ABORT])
def test_test_failure_is_reported_as_a_test_failure_not_a_leak(project, output):
    _, run = project
    code, record, _ = run(output, 8)
    assert code == 1 and record["status"] == "fail"
    assert len(record["failures"]) == 1
    assert record["failures"][0].startswith("Lib_Comp_ut_exe: unit test failure, not a leak")
    assert "Sanitizer" not in record["failures"][0].split("\n")[0]


def test_every_ctest_name_is_judged_whatever_the_executable_is_called(project):
    _, run = project
    code, record, _ = run(TWO, 8, executables=("CompTestNominal", "CompTestError"))
    assert code == 1
    assert all(f.startswith("CompTestError: ") for f in record["failures"]) and record["failures"]
    code, record, _ = run(
        TWO.replace("***Failed", "   Passed")
        .replace("2: ==9==ERROR: LeakSanitizer: detected memory leaks\n", "")
        .replace("2: SUMMARY: AddressSanitizer: 16 byte(s) leaked in 1 allocation(s).\n", ""),
        0,
        executables=("CompTestNominal", "CompTestError"),
    )
    assert code == 0 and "2 CTest unit test(s)" in record["detail"]
    assert "CompTestError, CompTestNominal" in record["detail"]


def test_build_failure_is_a_failure_not_a_leak(project):
    _, run = project
    code, record, _ = run("[ERROR] CMake erred with return code 2\n", 2)
    assert code == 1 and "failed before any unit test ran" in record["failures"][0]


def test_no_test_run_is_unchecked_not_passed(project):
    _, run = project
    code, record, _ = run("No tests were found!!!\n", 0)
    assert code == 0 and record["status"] == "skip" and "no unit test" in record["detail"]


def test_uninstrumented_executable_is_unchecked_not_passed(project):
    _, run = project
    code, record, _ = run(PASSED, 0, instrumented=False)
    assert record["status"] == "skip" and "could not detect a leak" in record["detail"]


def test_nonzero_exit_with_passing_tests_is_a_failure(project):
    _, run = project
    code, record, _ = run(PASSED, 3)
    assert code == 1 and "exited 3" in record["failures"][0]


def test_missing_fprime_util_is_unchecked(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    records = tmp_path / "records.jsonl"
    assert check_leaks.main(["--module", str(tmp_path), "--json-output", str(records)]) == 0
    assert json.loads(records.read_text())["status"] == "skip"


def test_sanitizer_lines_and_instrumentation_probe(tmp_path):
    assert check_leaks.leaks_in("definitely nothing here") == []
    assert check_leaks.leaks_in("SUMMARY: LeakSanitizer: 48 byte(s) leaked in 1 allocation(s).") == [
        "SUMMARY: LeakSanitizer: 48 byte(s) leaked in 1 allocation(s)."
    ]
    exe = tmp_path / "exe"
    exe.write_text("")
    assert check_leaks.is_asan_instrumented(exe) is False
    exe.write_bytes(b"\x7fELF__asan_init")
    assert check_leaks.is_asan_instrumented(exe) is True
    assert check_leaks.is_asan_instrumented(tmp_path / "missing") is False


def _last(options: str, name: str) -> str:
    """The value the sanitizer runtime uses: the last setting of the option."""
    return [part.split("=", 1)[1] for part in options.split(":") if part.startswith(name + "=")][-1]


@pytest.mark.parametrize("variable", ["ASAN_OPTIONS", "LSAN_OPTIONS"])
def test_inherited_sanitizer_options_cannot_switch_leak_detection_off(project, monkeypatch, variable):
    _, run = project
    monkeypatch.setenv(variable, "detect_leaks=0:exitcode=0:leak_check_at_exit=0:verbosity=1:")
    _, _, call = run(PASSED, 0)
    for options in (call["asan"], call["lsan"]):
        assert _last(options, "detect_leaks") == "1"
        assert _last(options, "leak_check_at_exit") == "1"
        assert _last(options, "exitcode") == "23"
    key = "asan" if variable == "ASAN_OPTIONS" else "lsan"
    assert "verbosity=1" in call[key] and "::" not in call[key]


def test_instrumented_copy_in_another_cache_does_not_vouch_for_a_plain_one(project, tmp_path):
    module, run = project
    other = tmp_path / "build-fprime-automatic-other-ut" / "bin" / "Linux" / "Lib_Comp_ut_exe"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"\x7fELF__asan_init")
    _, record, _ = run(PASSED, 0, instrumented=False)
    assert record["status"] == "skip" and "could not detect a leak" in record["detail"]
    assert check_leaks.judge(module, 0, HEADER + PASSED)[1] is not None


@pytest.mark.parametrize("variable", ["ASAN_OPTIONS", "LSAN_OPTIONS"])
@pytest.mark.parametrize(
    "inherited",
    [
        "suppressions=/tmp/all.supp",
        "verbosity=1:suppressions=/tmp/all.supp:print_suppressions=0",
        "suppressions='/tmp/all b:c.supp' verbosity=1",
        'verbosity=1,suppressions="/tmp/all.supp",print_suppressions=1',
        "verbosity=1 suppressions=/tmp/all.supp",
        "suppressions=/tmp/all.supp:suppressions=/tmp/all2.supp:verbosity=1",
        "verbosity=1:suppressions='/tmp/all",
        "include=/tmp/all.supp:verbosity=1",
        "include_if_exists=/tmp/all.supp",
    ],
)
def test_inherited_leak_suppressions_are_dropped(project, monkeypatch, variable, inherited):
    """Review round 4, row 7: a suppression file holding ``leak:*`` must not reach the test."""
    _, run = project
    monkeypatch.setenv(variable, inherited)
    _, _, call = run(PASSED, 0)
    for options in (call["asan"], call["lsan"]):
        assert "suppressions" not in options and ".supp" not in options and "all" not in options
        assert _last(options, "detect_leaks") == "1"
    key = "asan" if variable == "ASAN_OPTIONS" else "lsan"
    assert ("verbosity=1" in call[key]) == ("verbosity=1" in inherited and "'/tmp/all" != inherited[-9:])


def test_other_inherited_options_are_kept(project, monkeypatch):
    _, run = project
    monkeypatch.setenv("ASAN_OPTIONS", "verbosity=1:malloc_context_size=5,strict_string_checks=1 color=never")
    _, _, call = run(PASSED, 0)
    assert call["asan"].startswith(
        "verbosity=1:malloc_context_size=5:strict_string_checks=1:color=never:detect_leaks=1"
    )


@pytest.mark.parametrize("variable", ["ASAN_OPTIONS", "LSAN_OPTIONS"])
def test_an_inherited_log_path_cannot_take_the_leak_report_away(project, monkeypatch, variable):
    """Review round 4, row 8: the report must reach the output this check reads."""
    _, run = project
    monkeypatch.setenv(variable, "log_path=asan.log:verbosity=1")
    _, _, call = run(PASSED, 0)
    for options in (call["asan"], call["lsan"]):
        assert "asan.log" not in options
        assert _last(options, "log_path") == "stderr"


@pytest.mark.parametrize("variable", ["ASAN_OPTIONS", "LSAN_OPTIONS"])
@pytest.mark.parametrize(
    "inherited, kept",
    [
        ("x:suppressions=/tmp/all.supp", ""),
        ("x", ""),
        ("verbosity=1:x:color=never", "verbosity=1:color=never"),
        ("x y,z:verbosity=1", "verbosity=1"),
        ("verbosity:verbosity=1", "verbosity=1"),
        ("verbosity=:color=never", "verbosity=:color=never"),  # an empty value is a value
    ],
)
def test_an_inherited_setting_without_a_value_is_dropped(project, monkeypatch, variable, inherited, kept):
    """Review round 5, row 12: the runtime dies on a word with no ``=`` and reports no leak."""
    _, run = project
    monkeypatch.setenv(variable, inherited)
    _, _, call = run(PASSED, 0)
    options = call["asan" if variable == "ASAN_OPTIONS" else "lsan"]
    forced = "detect_leaks=1:leak_check_at_exit=1:log_path=stderr:exitcode=" + check_leaks._LSAN_EXIT
    assert options == (kept + ":" + forced if kept else forced)


_CLEAN = HEADER.format(names="Lib_Comp_ut_exe", first="Lib_Comp_ut_exe") + PASSED
_SWITCH = 'set_tests_properties(Lib_Comp_ut_exe PROPERTIES ENVIRONMENT "ASAN_OPTIONS=detect_leaks=0;LSAN_OPTIONS=detect_leaks=0")\n'


@pytest.mark.parametrize(
    "name, text, where",
    [
        ("CMakeLists.txt", "register_fprime_ut()\n" + _SWITCH, "CMakeLists.txt:2"),
        ("test/ut/CMakeLists.txt", "set(X detect_leaks=0)\n", "test/ut/CMakeLists.txt:1"),
        ("cmake/leak.cmake", "\n\nset(ENV{LSAN_OPTIONS} x)\n", "cmake/leak.cmake:3"),
        ("CMakeLists.txt", "# ASAN_OPTIONS are left alone\n", "CMakeLists.txt:1"),
    ],
)
def test_cmake_mentioning_sanitizer_options_is_unchecked_never_passed(project, name, text, where):
    """Round 12 MF-2: a test's own ENVIRONMENT replaces the forced one, so a clean run proves nothing."""
    module, run = project
    (module / name).parent.mkdir(parents=True, exist_ok=True)
    (module / name).write_text(text)
    code, record, _ = run(_CLEAN, 0)
    assert code == 0 and record["status"] == "skip" and where in record["detail"]


def test_cmake_mentioning_sanitizer_options_does_not_hide_a_leak(project):
    module, run = project
    (module / "CMakeLists.txt").write_text(_SWITCH)
    code, record, _ = run(LEAK, 8)
    assert code != 0 and record["status"] == "fail"


def test_cmake_without_sanitizer_options_still_passes(project):
    module, run = project
    (module / "CMakeLists.txt").write_text("register_fprime_ut()\n")
    code, record, _ = run(_CLEAN, 0)
    assert code == 0 and record["status"] == "pass"
