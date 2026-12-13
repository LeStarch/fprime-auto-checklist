"""U4: the leak check builds the unit tests, takes the module's tests from CTest's listing and runs each
executable itself, in its CMake working directory, with an environment of its own."""

import json
import os
import shutil
import stat

import pytest

from fprime_auto_checklist.checks import check_leaks

CLEAN = "print('[  PASSED  ] 3 tests.')\n"
LEAK = (
    "import sys\n"
    "print('[  PASSED  ] 3 tests.')\n"
    "sys.stderr.write('==4242==ERROR: LeakSanitizer: detected memory leaks\\n'\n"
    "                 'SUMMARY: AddressSanitizer: 16 byte(s) leaked in 1 allocation(s).\\n')\n"
    "sys.exit(23)\n"
)
# What a gtest binary does with a planted leak in a test named Leaky: the leak shows unless a filter hides it.
FILTERABLE = (
    "import os, sys\n"
    "hidden = any(name.startswith('GTEST_') for name in os.environ) or 'detect_leaks=0' in ("
    "os.environ.get('ASAN_OPTIONS', '') + os.environ.get('LSAN_OPTIONS', ''))\n"
    "if not hidden:\n"
    "    sys.stderr.write('SUMMARY: AddressSanitizer: 16 byte(s) leaked in 1 allocation(s).\\n')\n"
    "    sys.exit(23)\n"
)
TEST_FAILURE = "import sys\nprint('[  FAILED  ] Planted.Failure (0 ms)')\nsys.exit(1)\n"
ABORT = "import os, signal\nos.kill(os.getpid(), signal.SIGABRT)\n"
USE_AFTER_FREE = (
    "import sys\n"
    "sys.stderr.write('==7==ERROR: AddressSanitizer: heap-use-after-free on address 0x602000000010\\n')\n"
    "sys.exit(1)\n"
)
RECORD_ENV = (
    "import json, os\n"
    "json.dump({'env': dict(os.environ), 'cwd': os.getcwd()}, open(os.environ['LEAK_TEST_OUT'], 'w'))\n"
)


def _script(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env python3\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


class Project:
    """A project with a fake ``fprime-util`` (records its call) and a fake ``ctest`` (prints a listing)."""

    def __init__(self, root, monkeypatch):
        self.root = root
        (root / "settings.ini").write_text("[fprime]\n")
        self.module = root / "Lib" / "Comp"
        self.module.mkdir(parents=True)
        (self.module / "CMakeLists.txt").write_text("")
        self.cache = root / "build-fprime-automatic-native-ut"
        self.cache.mkdir()
        self.write_cache(self.cache, root)
        #: directory -> the command stacks of the targets CMake created there
        self.targets = {self.module: [["add_library", "register_fprime_library", "register_fprime_module"]]}
        self.tests = []
        self.files = [
            str(self.module / "CMakeLists.txt"),
            str(root / "Other" / "CMakeLists.txt"),
            str(self.module / "Nested" / "CMakeLists.txt"),
            str(root / "cmake" / "ut.cmake"),
        ]
        self.nodes = [{"file": 0}, {"file": 1}, {"file": 2}, {"file": 3, "parent": 0}, {"file": 3, "parent": 2}]
        self.listing = None
        bindir = root / "fakebin"
        _script(
            bindir / "fprime-util",
            "import json, os, sys\n"
            f"here = {str(root)!r}\n"
            "json.dump({'argv': sys.argv[1:], 'cwd': os.getcwd()}, open(os.path.join(here, 'call.json'), 'w'))\n"
            "code = os.path.join(here, 'build-exit.txt')\n"
            "sys.exit(int(open(code).read()) if os.path.exists(code) else 0)\n",
        )
        _script(
            bindir / "ctest",
            "import os, sys\n"
            f"here = {str(root)!r}\n"
            "assert sys.argv[1:] == ['--show-only=json-v1'], sys.argv\n"
            f"assert os.getcwd() == {str(self.cache)!r}, os.getcwd()\n"
            "sys.stdout.write(open(os.path.join(here, 'listing.json')).read())\n",
        )
        _script(
            bindir / "cmake",
            "import json, os, shutil, sys\n"
            f"here, cache = {str(root)!r}, {str(self.cache)!r}\n"
            "if sys.argv[1:] == [cache]:\n"
            "    assert os.path.exists(os.path.join(cache, '.cmake/api/v1/query/codemodel-v2'))\n"
            "    assert not os.path.exists(os.path.join(cache, '.cmake/api/v1/reply'))\n"
            "    if os.path.exists(os.path.join(here, 'reply')):\n"
            "        shutil.copytree(os.path.join(here, 'reply'), os.path.join(cache, '.cmake/api/v1/reply'))\n"
            "    code = os.path.join(here, 'configure-exit.txt')\n"
            "    sys.exit(int(open(code).read()) if os.path.exists(code) else 0)\n"
            "assert sys.argv[1:4] == ['--build', cache, '--target'], sys.argv\n"
            "target = sys.argv[4]\n"
            "open(os.path.join(here, 'targets.txt'), 'a').write(target + '\\n')\n"
            "fresh = os.path.join(here, 'fresh', target)\n"
            "if os.path.exists(fresh):\n"
            "    shutil.copy(fresh, os.path.join(cache, target))\n"
            "after = os.path.join(here, 'listing-after.json')\n"
            "if os.path.exists(after):\n"
            "    shutil.copy(after, os.path.join(here, 'listing.json'))\n"
            "code = os.path.join(here, 'cmake-exit.txt')\n"
            "sys.exit(int(open(code).read()) if os.path.exists(code) else 0)\n",
        )
        monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")

    @staticmethod
    def write_cache(cache, home):
        (cache / "CMakeCache.txt").write_text(
            f"CMAKE_CACHEFILE_DIR:INTERNAL={cache}\nCMAKE_HOME_DIRECTORY:INTERNAL={home}\n"
        )

    def write_reply(self):
        """The CMake file API reply: every target with the directory and the commands that created it."""
        reply = self.root / "reply"
        if reply.exists():
            return
        reply.mkdir()
        directories, targets = [], []
        for number, (directory, stacks) in enumerate(self.targets.items()):
            directories.append({"source": os.path.relpath(directory, self.root)})
            for index, stack in enumerate(stacks):
                extra = dict(stack) if isinstance(stack, dict) else {}
                stack = extra.pop("stack") if extra else stack
                nodes = [
                    {"file": 0, **({"parent": at + 1} if at + 1 < len(stack) else {}), "command": at}
                    for at in range(len(stack))
                ]
                kind = "EXECUTABLE" if "add_executable" in stack else "STATIC_LIBRARY"
                target = {
                    "name": f"t{number}_{index}",
                    "type": "UTILITY" if "add_custom_target" in stack else kind,
                    **extra,
                    "backtraceGraph": {"commands": stack, "files": ["f"], "nodes": nodes},
                }
                if stack:
                    target["backtrace"] = 0
                (reply / f"target-{number}-{index}.json").write_text(json.dumps(target))
                targets.append({"directoryIndex": number, "jsonFile": f"target-{number}-{index}.json"})
        model = {
            "paths": {"source": str(self.root)},
            "configurations": [{"directories": directories, "targets": targets}],
        }
        (reply / "codemodel-v2-1.json").write_text(json.dumps(model))
        (reply / "index-1.json").write_text(
            json.dumps({"objects": [{"kind": "codemodel", "jsonFile": "codemodel-v2-1.json"}]})
        )

    @staticmethod
    def executable(name, command="register_fprime_ut"):
        """A target that builds ``bin/Linux/<name>``, as the file API records it."""
        return {"name": name, "artifacts": [{"path": f"bin/Linux/{name}"}], "stack": ["add_executable", command]}

    def add(self, name, body=CLEAN, *, instrumented=True, here=True, cwd=None, properties=(), **entry):
        """Register a test; ``here`` is whether the module's CMakeLists.txt added it, or the directory that did."""
        exe = _script(self.cache / "bin" / "Linux" / name, body + ("# __asan_init\n" if instrumented else ""))
        if here == "nested":
            here = self.module / "Nested"
            self.targets.setdefault(here, [["add_library", "register_fprime_module"]])
        if here not in (True, False):
            self.files.append(str(here / "CMakeLists.txt"))
            self.nodes.append({"file": len(self.files) - 1})
            self.nodes.append({"file": 3, "parent": len(self.nodes) - 1})
            self.targets.setdefault(here, [])
            self.targets[here].append(self.executable(name))
        if here is True:
            self.targets[self.module].append(self.executable(name))
        test = {
            "name": name,
            "command": [str(exe)],
            "backtrace": 3 if here is True else 1 if here is False else len(self.nodes) - 1,
        }
        test["properties"] = [{"name": "WORKING_DIRECTORY", "value": str(cwd or self.module)}, *properties]
        test.update(entry)
        self.tests.append({key: value for key, value in test.items() if value is not None})
        return exe

    def run(self):
        listing = self.listing
        if listing is None:
            graph = {"files": self.files, "nodes": self.nodes}
            listing = json.dumps({"kind": "ctestInfo", "backtraceGraph": graph, "tests": self.tests})
        (self.root / "listing.json").write_text(listing)
        self.write_reply()
        records = self.root / "records.jsonl"
        records.unlink(missing_ok=True)
        code = check_leaks.main(["--module", str(self.module), "--jobs", "4", "--json-output", str(records)])
        return code, json.loads(records.read_text())


@pytest.fixture
def project(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith(("GTEST_", "CTEST_")) or name.endswith("SAN_OPTIONS"):
            monkeypatch.delenv(name)
    return Project(tmp_path, monkeypatch)


def test_clean_run_passes_after_building_through_fprime_util(project):
    project.add("Lib_Comp_ut_exe")
    code, record = project.run()
    assert code == 0 and record["status"] == "pass"
    assert (
        "1 unit test executable(s) rebuilt and run directly" in record["detail"]
        and "Lib_Comp_ut_exe" in record["detail"]
    )
    call = json.loads((project.root / "call.json").read_text())
    assert call == {"argv": ["build", "--ut", "-j", "4"], "cwd": str(project.module)}


def test_planted_leak_fails_the_row_as_a_leak(project):
    project.add("Lib_Comp_ut_exe", LEAK)
    code, record = project.run()
    assert code == 1 and record["status"] == "fail"
    assert any("LeakSanitizer: detected memory leaks" in f for f in record["failures"])
    assert not any("unit test failure" in f for f in record["failures"])


def test_memory_error_fails_the_row(project):
    project.add("Lib_Comp_ut_exe", USE_AFTER_FREE)
    code, record = project.run()
    assert code == 1 and any("heap-use-after-free" in f for f in record["failures"])


@pytest.mark.parametrize("body", [TEST_FAILURE, ABORT])
def test_test_failure_is_reported_as_a_test_failure_not_a_leak(project, body):
    project.add("Lib_Comp_ut_exe", body)
    code, record = project.run()
    assert code == 1 and len(record["failures"]) == 1
    assert record["failures"][0].startswith("Lib_Comp_ut_exe: unit test failure, not a leak")


# --- Round 13 MF-1: nothing CMake attaches to a test reaches the verdict -------------------------


@pytest.mark.parametrize(
    "properties",
    [
        [{"name": "ENVIRONMENT", "value": ["GTEST_FILTER=-*Leaky*"]}],
        [{"name": "ENVIRONMENT", "value": ["ASAN_OPTIONS=detect_leaks=0", "LSAN_OPTIONS=detect_leaks=0"]}],
        [{"name": "ENVIRONMENT_MODIFICATION", "value": ["ASAN_OPTIONS=set:detect_leaks=0"]}],
        [{"name": "WILL_FAIL", "value": True}],
        [{"name": "PASS_REGULAR_EXPRESSION", "value": [".*"]}],
        [{"name": "SKIP_RETURN_CODE", "value": 23}],
        [{"name": "SKIP_REGULAR_EXPRESSION", "value": ["leaked"]}],
    ],
)
def test_a_ctest_property_cannot_hide_a_leak(project, properties):
    """The reviewer's reproducer: CTest would pass the test; the executable run directly leaks."""
    project.add("Svc_LeakDemo_ut_exe", FILTERABLE, properties=properties)
    code, record = project.run()
    assert code == 1 and record["status"] == "fail"
    assert record["failures"] == [
        "Svc_LeakDemo_ut_exe: SUMMARY: AddressSanitizer: 16 byte(s) leaked in 1 allocation(s)."
    ]


@pytest.mark.parametrize(
    "name,value",
    [
        ("GTEST_FILTER", "-*Leaky*"),
        ("GTEST_ALSO_RUN_DISABLED_TESTS", "0"),
        ("ASAN_OPTIONS", "detect_leaks=0"),
        ("LSAN_OPTIONS", "detect_leaks=0:suppressions=/x:exitcode=0"),
    ],
)
def test_an_inherited_variable_cannot_hide_a_leak(project, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    project.add("Svc_LeakDemo_ut_exe", FILTERABLE)
    code, record = project.run()
    assert code == 1 and "16 byte(s) leaked" in record["failures"][0]


def test_the_test_environment_is_the_tools_own(project, monkeypatch, tmp_path):
    out = tmp_path / "env.json"
    for name in ("GTEST_FILTER", "GTEST_SHUFFLE", "CTEST_PARALLEL_LEVEL", "UBSAN_OPTIONS", "ASAN_OPTIONS", "KEPT"):
        monkeypatch.setenv(name, "inherited")
    monkeypatch.setenv("LSAN_OPTIONS", "suppressions=/tmp/x:log_path=/tmp/y:include=/tmp/z")
    monkeypatch.setenv("LEAK_TEST_OUT", str(out))
    working = project.root / "Lib" / "Comp" / "test" / "ut"
    working.mkdir(parents=True)
    project.add("Lib_Comp_ut_exe", RECORD_ENV, cwd=working)
    assert project.run()[1]["status"] == "pass"
    seen = json.loads(out.read_text())
    env = seen["env"]
    assert seen["cwd"] == str(working)  # the directory CMake registered, not the executable's
    assert not [name for name in env if name.startswith(("GTEST_", "CTEST_"))] and "UBSAN_OPTIONS" not in env
    assert env["KEPT"] == "inherited"
    forced = "detect_leaks=1:leak_check_at_exit=1:log_path=stderr:exitcode=23"
    assert env["ASAN_OPTIONS"] == forced and env["LSAN_OPTIONS"] == forced


@pytest.mark.parametrize(
    "change,why",
    [
        ({"properties": [{"name": "DISABLED", "value": True}]}, "is disabled in CMake"),
        ({"command": None}, "has no command"),
        ({"command": []}, "has no command"),
        ({"instrumented": False}, "is not an AddressSanitizer build"),
    ],
)
def test_a_test_that_cannot_be_run_as_a_leak_check_is_unchecked(project, change, why):
    project.add("Lib_Comp_ut_exe", **change)
    project.add("Lib_Comp_other_exe")
    code, record = project.run()
    assert record["status"] == "skip" and f"Lib_Comp_ut_exe {why}" in record["detail"]


def test_arguments_missing_directory_or_unbuilt_executable_are_unchecked(project):
    exe = project.add("WithArguments")
    project.tests[-1]["command"] = [str(exe), "--gtest_filter=-*Leaky*"]
    project.add("NoDirectory")
    project.tests[-1]["properties"] = []
    project.add("NotBuilt").unlink()
    code, record = project.run()
    assert record["status"] == "skip"
    assert "WithArguments is registered with arguments" in record["detail"]
    assert "NoDirectory has no working directory" in record["detail"]
    assert "NotBuilt executable" in record["detail"] and "was not built" in record["detail"]


def test_a_leak_in_one_test_is_a_failure_beside_a_test_that_cannot_be_run(project):
    project.add("Disabled", properties=[{"name": "DISABLED", "value": True}])
    project.add("Leaky", LEAK)
    code, record = project.run()
    assert record["status"] == "fail" and all(f.startswith("Leaky: ") for f in record["failures"])


def test_every_test_of_the_module_is_run_whatever_it_is_called(project):
    """What running <module>_ut_exe alone missed: two tests under other names, one leaking."""
    project.add("CompTestNominal")
    project.add("CompTestError", LEAK)
    project.add("Other_ut_exe", LEAK, here=False, cwd=project.root)  # another module's test is not this row's
    code, record = project.run()
    assert code == 1 and record["failures"] and all(f.startswith("CompTestError: ") for f in record["failures"])
    _script(project.cache / "bin" / "Linux" / "CompTestError", CLEAN + "# __asan_init\n")
    code, record = project.run()
    assert code == 0 and "2 unit test executable(s)" in record["detail"]
    assert "CompTestError, CompTestNominal" in record["detail"]


def test_a_test_registered_elsewhere_that_runs_in_the_module_is_not_the_modules(project):
    project.add("Helper_ut_exe", LEAK, here=False)
    assert project.run()[1]["status"] == "skip"


def test_a_stale_executable_is_rebuilt_before_it_is_run(project):
    """The binary on disk is clean, the sources now leak: the rebuilt binary is what is judged."""
    exe = project.add("Lib_Comp_ut_exe")
    target = exe.relative_to(project.cache).as_posix()
    _script(project.root / "fresh" / target, LEAK + "# __asan_init\n")
    code, record = project.run()
    assert code == 1 and record["status"] == "fail"
    assert (project.root / "targets.txt").read_text().split() == [target]


def test_every_selected_test_is_built_by_its_executable_path(project):
    project.add("One")
    project.add("Two")
    project.add("Other_ut_exe", here=False)
    code, record = project.run()
    assert record["status"] == "pass" and "rebuilt and run directly" in record["detail"]
    assert (project.root / "targets.txt").read_text().split() == ["bin/Linux/One", "bin/Linux/Two"]


def test_a_test_that_cannot_be_rebuilt_is_unchecked_and_not_run(project, tmp_path):
    out = tmp_path / "ran.json"
    project.add("Lib_Comp_ut_exe", f"open({str(out)!r}, 'w').write('ran')\n")
    (project.root / "cmake-exit.txt").write_text("1")
    code, record = project.run()
    assert record["status"] == "skip" and "could not be brought up to date" in record["detail"]
    assert not out.exists()


def test_an_executable_outside_the_build_cache_is_unchecked(project, tmp_path):
    project.add("Lib_Comp_ut_exe")
    project.tests[-1]["command"] = [str(_script(tmp_path / "elsewhere" / "exe", LEAK + "# __asan_init\n"))]
    code, record = project.run()
    assert record["status"] == "skip" and "not in the unit-test build cache" in record["detail"]
    # Only the file in the cache's bin/ is built and run: what the listed test runs is not that file.
    assert (project.root / "targets.txt").read_text().split() == ["bin/Linux/Lib_Comp_ut_exe"]


def test_no_cmake_is_unchecked(project, monkeypatch):
    project.add("Lib_Comp_ut_exe", LEAK)
    which = check_leaks.shutil.which
    monkeypatch.setattr(check_leaks.shutil, "which", lambda name: None if name == "cmake" else which(name))
    code, record = project.run()
    assert record["status"] == "skip" and "cmake not found" in record["detail"]


def test_a_test_not_built_yet_is_built_by_name_then_listed_again(project):
    """CTest gives no command for a test whose executable does not exist yet."""
    exe = project.add("Lib_Comp_ut_exe", LEAK)
    built = json.dumps(
        {
            "backtraceGraph": {"files": project.files, "nodes": [{"file": 0}]},
            "tests": [{**project.tests[0], "backtrace": 0}],
        }
    )
    (project.root / "listing-after.json").write_text(built)
    project.tests[0].pop("command")
    code, record = project.run()
    assert code == 1 and record["status"] == "fail"
    assert (project.root / "targets.txt").read_text().split() == [
        "Lib_Comp_ut_exe",
        exe.relative_to(project.cache).as_posix(),
    ]


def test_a_test_of_a_nested_module_is_run_but_is_not_the_modules_own(project):
    """Clean tests of a module below are run, but alone they do not make the module above YES."""
    project.add("Lib_Comp_Nested_ut_exe", here="nested")
    code, record = project.run()
    assert record["status"] == "skip" and "no unit test of this module's own" in record["detail"]
    assert "1 test(s) ran clean" in record["detail"]
    assert "Lib_Comp_Nested_ut_exe" in (project.root / "targets.txt").read_text()
    project.add("Lib_Comp_ut_exe")
    shutil.rmtree(project.root / "reply")
    code, record = project.run()
    assert record["status"] == "pass" and "2 unit test executable(s)" in record["detail"]
    assert "Lib_Comp_Nested_ut_exe" in record["detail"]


def test_a_leak_below_is_a_failure_even_with_no_test_of_the_modules_own(project):
    project.add("Lib_Comp_Nested_ut_exe", LEAK, here="nested")
    code, record = project.run()
    assert code == 1 and record["status"] == "fail" and "Lib_Comp_Nested_ut_exe" in record["failures"][0]


def test_build_failure_is_a_failure_and_nothing_is_run(project):
    project.add("Lib_Comp_ut_exe")
    (project.root / "build-exit.txt").write_text("2")
    code, record = project.run()
    assert code == 1 and "'fprime-util build --ut' failed" in record["failures"][0]


def test_no_test_listed_for_the_module_is_unchecked_not_passed(project):
    project.add("Other_ut_exe", here=False, cwd=project.root)
    code, record = project.run()
    assert code == 0 and record["status"] == "skip" and "no unit test of this module's own" in record["detail"]


@pytest.mark.parametrize("listing", ["", "not json", "[]", '{"tests": 3}', '{"tests": ["x"]}'])
def test_a_listing_that_cannot_be_read_is_unchecked(project, listing):
    project.add("Lib_Comp_ut_exe")
    project.listing = listing
    code, record = project.run()
    assert record["status"] == "skip" and "test list" in record["detail"]


def test_no_ctest_is_unchecked(project, monkeypatch):
    project.add("Lib_Comp_ut_exe")
    which = check_leaks.shutil.which
    monkeypatch.setattr(check_leaks.shutil, "which", lambda name: None if name == "ctest" else which(name))
    assert "ctest not found" in project.run()[1]["detail"]


def test_none_or_several_unit_test_build_caches_are_unchecked(project):
    project.add("Lib_Comp_ut_exe")
    other = project.root / "build-fprime-automatic-other-ut"
    other.mkdir()
    project.write_cache(other, project.root)
    code, record = project.run()
    assert record["status"] == "skip" and "build-fprime-automatic-other-ut" in record["detail"]
    (other / "CMakeCache.txt").unlink()
    (project.cache / "CMakeCache.txt").unlink()
    assert "found: none" in project.run()[1]["detail"]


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


def test_the_cmake_word_scan_is_gone():
    assert not hasattr(check_leaks, "leak_switches")


# --- Round 15: the module's tests are those in or below it, down to the next module --------------


def test_a_leak_in_a_directory_that_only_registers_tests_is_the_modules(project):
    """The reproducer: a clean test beside the module, the leaking one registered from test/extra."""
    project.add("Lib_Comp_clean")
    project.add("Lib_Comp_ut_exe", LEAK, here=project.module / "test" / "extra")
    code, record = project.run()
    assert code == 1 and record["status"] == "fail"
    assert any(f.startswith("Lib_Comp_ut_exe: ") and "LeakSanitizer" in f for f in record["failures"])


def test_a_leak_in_a_test_directory_is_found_at_any_depth(project):
    project.add("Deep_ut_exe", LEAK, here=project.module / "test" / "a" / "b" / "c")
    code, record = project.run()
    assert code == 1 and any("Deep_ut_exe" in f for f in record["failures"])


def test_clean_tests_beside_and_below_the_module_pass_together(project):
    project.add("Lib_Comp_clean")
    project.add("Lib_Comp_extra", here=project.module / "test" / "extra")
    code, record = project.run()
    assert record["status"] == "pass" and "2 unit test executable(s)" in record["detail"]
    assert "Lib_Comp_extra" in record["detail"]


@pytest.mark.parametrize(
    "command", ["register_fprime_module", "register_fprime_library", "register_fprime_implementation"]
)
def test_a_leaking_test_of_a_module_below_fails_the_module_above(project, command):
    """Negative: leaving a test out can never give YES, whoever the test belongs to."""
    below = project.module / "Sub"
    project.targets[below] = [["add_library", "some_wrapper", command, "project_macro"]]
    project.add("Lib_Comp_ut_exe")
    project.add("Lib_Comp_Sub_ut_exe", LEAK, here=below)
    code, record = project.run()
    assert code == 1 and record["status"] == "fail" and "Lib_Comp_Sub_ut_exe" in record["failures"][0]


def test_a_leak_in_a_test_directory_below_a_nested_module_fails_the_module_above(project):
    below = project.module / "Sub"
    project.targets[below] = [["add_library", "register_fprime_module"]]
    project.add("Lib_Comp_ut_exe")
    project.add("Lib_Comp_Sub_extra", LEAK, here=below / "test" / "extra")
    assert project.run()[1]["status"] == "fail"


def test_a_leaking_test_beside_a_registered_library_fails_the_module(project):
    """The reviewer's case: test/ut registers a support library and the leaking test; nobody else owns it."""
    ut = project.module / "test" / "ut"
    project.targets[ut] = [["add_library", "register_fprime_library"]]
    project.add("Lib_Comp_Smoke")
    project.add("Lib_Comp_ut_exe", LEAK, here=ut)
    code, record = project.run()
    assert code == 1 and record["status"] == "fail" and "Lib_Comp_ut_exe" in record["failures"][0]


def test_clean_tests_of_the_module_and_of_a_module_below_pass_together(project):
    below = project.module / "Sub"
    project.targets[below] = [["add_library", "register_fprime_module"]]
    project.add("Lib_Comp_ut_exe")
    project.add("Lib_Comp_Sub_ut_exe", here=below)
    code, record = project.run()
    assert record["status"] == "pass" and "2 unit test executable(s)" in record["detail"]


def test_a_test_below_that_cannot_be_rebuilt_is_unchecked(project):
    below = project.module / "Sub"
    project.targets[below] = [["add_library", "register_fprime_module"]]
    project.add("Lib_Comp_ut_exe")
    project.add("Lib_Comp_Sub_ut_exe", here=below, instrumented=False)
    assert project.run()[1]["status"] == "skip"


def test_a_test_beside_a_library_below_the_module_is_not_the_modules_own(project):
    """The leak still counts for the module above."""
    extra = project.module / "test" / "extra"
    project.targets[extra] = [["add_library"], ["add_custom_target"]]
    project.add("Lib_Comp_extra", here=extra)
    code, record = project.run()
    assert record["status"] == "skip" and "no unit test of this module's own" in record["detail"]
    shutil.rmtree(project.root / "reply")
    project.add("Lib_Comp_leaky", LEAK, here=extra)
    assert project.run()[1]["status"] == "fail"


@pytest.mark.parametrize("beside", [[], [["add_custom_target"]], [["add_library"]]])
def test_a_test_registered_below_the_module_directory_is_run_but_never_the_modules_own(project, beside):
    """No reasoning about what the directory below is: only the module directory's own tests count."""
    extra = project.module / "test" / "extra"
    project.targets[extra] = list(beside)
    project.add("Lib_Comp_extra", here=extra)
    code, record = project.run()
    assert record["status"] == "skip" and "no unit test of this module's own" in record["detail"]
    assert "1 test(s) ran clean" in record["detail"]
    shutil.rmtree(project.root / "reply")
    project.add("Lib_Comp_leaky", LEAK, here=extra)
    assert project.run()[1]["status"] == "fail"


def test_a_library_beside_the_test_directory_below_leaves_the_module_unchecked(project):
    """The reviewer's Lib/A2: no test in the module; below it C/src builds a library and C/test a clean test."""
    project.targets[project.module / "C" / "src"] = [["add_library", "register_fprime_library"]]
    project.add("Lib_Comp_C_test", here=project.module / "C" / "test")
    code, record = project.run()
    assert record["status"] == "skip" and "no unit test of this module's own" in record["detail"]


def test_a_test_in_the_module_directory_that_register_fprime_ut_did_not_create_is_not_its_own(project):
    """A raw add_test running a tool built there: run, a leak counts, but it is not the module's unit test."""
    hide(project, "Tool", command="register_fprime_executable")
    project.add("Tool")
    del project.targets[project.module][-1]
    code, record = project.run()
    assert record["status"] == "skip" and "no unit test of this module's own" in record["detail"]
    _script(project.cache / "bin" / "Linux" / "Tool", LEAK + "# __asan_init\n")
    assert project.run()[1]["status"] == "fail"


@pytest.mark.parametrize("body, status", [(LEAK, "fail"), (CLEAN, "pass")])
def test_a_listed_test_with_the_name_but_another_executable_does_not_stand_for_the_file(project, body, status):
    """The reviewer's Lib/A1: add_test(NAME Lib_Comp_ut_exe COMMAND A1_clean); the file in bin/ is run as well."""
    project.add("A1_clean")
    project.tests[-1]["name"] = "Lib_Comp_ut_exe"
    hide(project, "Lib_Comp_ut_exe", body, command="register_fprime_executable")
    code, record = project.run()
    assert record["status"] == status
    assert (project.root / "targets.txt").read_text().split() == ["bin/Linux/A1_clean", "bin/Linux/Lib_Comp_ut_exe"]


def test_a_listed_test_named_after_the_module_that_runs_another_file_elsewhere_is_not_selected(project):
    project.add("Lib_Comp_unit")
    project.add("Elsewhere", LEAK, here=project.root / "Lib" / "CompTests")
    project.tests[-1]["name"] = "Lib_Comp_ut_exe"
    assert project.run()[1]["status"] == "pass"


@pytest.mark.parametrize(
    "stack",
    [
        ["add_library", "fprime_add_library_build_target"],
        ["add_executable", "register_fprime_executable"],
        ["add_executable", "register_fprime_deployment"],
        ["add_library", "fprime_add_config_build_target", "register_fprime_config"],
    ],
)
def test_a_test_in_a_directory_below_that_builds_something_else_is_not_the_modules_own(project, stack):
    """The reviewer's M2/Child and M3/Tool: the module has no test, the directory below is not a test directory."""
    below = project.module / "Child"
    project.targets[below] = [stack]
    project.add("Lib_Comp_Child_test", here=below)
    code, record = project.run()
    assert record["status"] == "skip" and "no unit test of this module's own" in record["detail"]


def test_a_directory_the_build_cannot_place_gives_the_module_no_test_of_its_own(project):
    """A target with no record of what created it: module or not is not known, so its test is nobody's own."""
    extra = project.module / "test" / "extra"
    project.targets[extra] = [[]]
    project.add("Lib_Comp_extra", here=extra)
    code, record = project.run()
    assert record["status"] == "skip" and "no unit test of this module's own" in record["detail"]
    project.add("Lib_Comp_leaky", LEAK, here=extra)
    shutil.rmtree(project.root / "reply")
    assert project.run()[1]["status"] == "fail"


def test_no_record_of_the_targets_is_unchecked(project):
    project.add("Lib_Comp_ut_exe")
    (project.root / "reply").mkdir()
    code, record = project.run()
    assert record["status"] == "skip" and "could not be read" in record["detail"]


def test_a_test_with_no_registering_directory_is_unchecked(project):
    project.add("Lib_Comp_ut_exe")
    project.add("Lost_ut_exe", backtrace=None)
    code, record = project.run()
    assert record["status"] == "skip" and "does not say which directory" in record["detail"]


def test_a_configure_error_is_unchecked_and_nothing_is_built(project):
    project.add("Lib_Comp_ut_exe", LEAK)
    (project.root / "configure-exit.txt").write_text("1")
    code, record = project.run()
    assert record["status"] == "skip" and "could not configure" in record["detail"]
    assert not (project.root / "call.json").exists()


def test_a_cache_of_another_checkout_is_unchecked(project, tmp_path_factory):
    project.add("Lib_Comp_ut_exe")
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    project.write_cache(project.cache, elsewhere)
    code, record = project.run()
    assert record["status"] == "skip" and "does not hold the module" in record["detail"]
    (project.cache / "CMakeCache.txt").write_text("")
    assert "does not say which sources" in project.run()[1]["detail"]


def test_a_linked_cache_is_unchecked(project, tmp_path_factory):
    project.add("Lib_Comp_ut_exe")
    elsewhere = tmp_path_factory.mktemp("elsewhere") / project.cache.name
    project.cache.rename(elsewhere)
    project.cache.symlink_to(elsewhere)
    code, record = project.run()
    assert record["status"] == "skip" and "another location" in record["detail"]


def test_a_leaking_test_named_after_the_module_but_registered_beside_it_fails_the_module(project):
    """The reviewer's case A: a sibling directory registers <module>_ut_exe; main finds it by name."""
    project.add("Lib_Comp_unit")
    project.add("Lib_Comp_ut_exe", LEAK, here=project.root / "Lib" / "CompTests")
    code, record = project.run()
    assert code == 1 and record["status"] == "fail" and "Lib_Comp_ut_exe" in record["failures"][0]


def test_a_leaking_test_named_after_the_module_but_registered_above_it_fails_the_module(project):
    """The reviewer's case B: the parent directory registers <module>_ut_exe."""
    project.add("Lib_Comp_unit")
    project.add("Lib_Comp_ut_exe", LEAK, here=project.root / "Lib")
    code, record = project.run()
    assert code == 1 and record["status"] == "fail" and "Lib_Comp_ut_exe" in record["failures"][0]


def test_a_test_named_after_the_module_is_found_by_its_executable_too(project):
    project.add("Lib_Comp_unit")
    project.add("Lib_Comp_ut_exe", LEAK, here=project.root / "Lib" / "CompTests")
    project.tests[-1]["name"] = "AnotherName"
    code, record = project.run()
    assert code == 1 and record["status"] == "fail" and record["failures"][0].startswith("AnotherName: ")


def test_clean_tests_inside_and_outside_the_module_pass_together(project):
    project.add("Lib_Comp_unit")
    project.add("Lib_Comp_ut_exe", here=project.root / "Lib" / "CompTests")
    code, record = project.run()
    assert record["status"] == "pass" and "2 unit test executable(s)" in record["detail"]
    assert "Lib_Comp_ut_exe" in record["detail"]


def test_a_test_named_after_the_module_outside_it_counts_as_its_own(project):
    """Main's rule selects it, so it is enough for the module to be judged."""
    project.add("Lib_Comp_ut_exe", here=project.root / "Lib" / "CompTests")
    code, record = project.run()
    assert record["status"] == "pass" and "1 unit test executable(s)" in record["detail"]


def test_a_test_outside_the_module_that_cannot_be_rebuilt_is_unchecked(project):
    project.add("Lib_Comp_unit")
    project.add("Lib_Comp_ut_exe", here=project.root / "Lib" / "CompTests", instrumented=False)
    assert project.run()[1]["status"] == "skip"
    _script(project.cache / "bin" / "Linux" / "Lib_Comp_ut_exe", CLEAN + "# __asan_init\n")
    assert project.run()[1]["status"] == "pass"
    (project.root / "cmake-exit.txt").write_text("1")
    code, record = project.run()
    assert record["status"] == "skip" and "Lib_Comp_ut_exe could not be brought up to date" in record["detail"]


def test_the_test_of_a_sibling_with_a_longer_name_is_never_this_modules(project):
    """Negative: Lib/CompBar's leaking test is not selected for Lib/Comp, by directory or by name."""
    project.add("Lib_Comp_ut_exe")
    project.add("Lib_CompBar_ut_exe", LEAK, here=project.root / "Lib" / "CompBar")
    project.add("Lib_Comp_ut_exe_more", LEAK, here=project.root / "Lib" / "CompBar")
    project.add("Other_Lib_Comp_ut_exe", LEAK, here=project.root / "Lib" / "CompBar")
    code, record = project.run()
    assert record["status"] == "pass" and "1 unit test executable(s)" in record["detail"]
    assert (project.root / "targets.txt").read_text().split() == ["bin/Linux/Lib_Comp_ut_exe"]


def hide(project, name, body=CLEAN, *, here=None, command="register_fprime_ut", recorded=True):
    """An executable the build made that CTest does not list."""
    exe = _script(project.cache / "bin" / "Linux" / name, body + "# __asan_init\n")
    if recorded:
        (here or project.module).mkdir(parents=True, exist_ok=True)
        project.targets.setdefault(here or project.module, []).append(project.executable(name, command))
    return exe


@pytest.mark.parametrize("recorded", [True, False])
def test_a_leaking_test_ctest_was_told_to_ignore_fails_the_module(project, recorded):
    """The reviewer's case: CTestCustom.cmake hides Lib_Comp_ut_exe from the listing; it is in bin/ all the same."""
    (project.cache / "CTestCustom.cmake").write_text("set(CTEST_CUSTOM_TESTS_IGNORE Lib_Comp_ut_exe)\n")
    project.add("Lib_Comp_second_test")
    hide(project, "Lib_Comp_ut_exe", LEAK, recorded=recorded)
    code, record = project.run()
    assert code == 1 and record["status"] == "fail" and record["failures"][0].startswith("Lib_Comp_ut_exe: ")
    assert "bin/Linux/Lib_Comp_ut_exe" in (project.root / "targets.txt").read_text().split()


@pytest.mark.parametrize("body, status", [(CLEAN, "skip"), (LEAK, "fail")])
def test_a_hidden_test_that_is_the_only_test_never_passes(project, body, status):
    (project.cache / "CTestCustom.cmake").write_text("set(CTEST_CUSTOM_TESTS_IGNORE Lib_Comp_ut_exe)\n")
    hide(project, "Lib_Comp_ut_exe", body)
    assert project.run()[1]["status"] == status


@pytest.mark.parametrize("name", ["CTestCustom.cmake", "CTestCustom.ctest"])
@pytest.mark.parametrize("beside", ["cache", "sources"])
def test_a_file_that_can_filter_the_listing_leaves_a_clean_run_unchecked(project, name, beside):
    (project.cache / name if beside == "cache" else project.root / name).write_text("")
    project.add("Lib_Comp_ut_exe")
    code, record = project.run()
    assert record["status"] == "skip" and name in record["detail"] and "1 test(s) ran clean" in record["detail"]


def test_an_executable_named_after_the_module_that_is_not_a_registered_test_is_run(project):
    """The reviewer's M4: register_fprime_executable(Lib_Comp_ut_exe) leaks; the name lookup ran it."""
    project.add("Lib_Comp_unit")
    hide(project, "Lib_Comp_ut_exe", LEAK, command="register_fprime_executable")
    code, record = project.run()
    assert code == 1 and record["status"] == "fail" and record["failures"][0].startswith("Lib_Comp_ut_exe: ")


def test_a_clean_executable_named_after_the_module_passes_as_before(project):
    hide(project, "Lib_Comp_ut_exe", command="register_fprime_executable")
    code, record = project.run()
    assert record["status"] == "pass" and "1 unit test executable(s)" in record["detail"]


def test_an_executable_named_after_the_module_runs_where_main_ran_it(project, tmp_path, monkeypatch):
    monkeypatch.setenv("LEAK_TEST_OUT", str(tmp_path / "seen.json"))
    exe = hide(project, "Lib_Comp_ut_exe", RECORD_ENV, recorded=False)
    assert project.run()[1]["status"] == "pass"
    assert json.loads((tmp_path / "seen.json").read_text())["cwd"] == str(exe.parent)


@pytest.mark.parametrize("body, status", [(CLEAN, "skip"), (LEAK, "fail")])
def test_a_registered_unit_test_missing_from_the_listing_is_run_and_never_passes(project, body, status):
    """No CTestCustom file: the build's own record shows the listing is not whole."""
    project.add("Lib_Comp_ut_exe")
    hide(project, "Lib_Comp_other_test", body, here=project.module / "test" / "ut")
    code, record = project.run()
    assert record["status"] == status
    if status == "skip":
        assert "does not list Lib_Comp_other_test" in record["detail"] and "2 test(s) ran clean" in record["detail"]


def test_a_registered_unit_test_missing_from_the_listing_elsewhere_is_not_run_but_is_unchecked(project):
    project.add("Lib_Comp_ut_exe")
    hide(project, "Other_test", LEAK, here=project.root / "Other")
    code, record = project.run()
    assert record["status"] == "skip" and "does not list Other_test" in record["detail"]
    assert (project.root / "targets.txt").read_text().split() == ["bin/Linux/Lib_Comp_ut_exe"]


def test_ctest_lists_without_inherited_ctest_variables(project, monkeypatch):
    monkeypatch.setenv("CTEST_PARALLEL_LEVEL", "3")
    ctest = project.root / "fakebin" / "ctest"
    ctest.write_text(
        ctest.read_text().replace(
            "import os, sys\n", "import os, sys\nassert not [n for n in os.environ if n.startswith('CTEST_')]\n", 1
        )
    )
    project.add("Lib_Comp_ut_exe")
    assert project.run()[1]["status"] == "pass"
