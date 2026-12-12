#!/usr/bin/env python3
"""U4 -- Memory leak check passes.

Builds the component's unit tests with ``fprime-util build --ut``, asks CTest which tests
CMake registered for the module (``ctest --show-only=json-v1`` in the unit-test build cache:
the tests whose registration or working directory is in the module directory), and runs each
test executable itself, in the working directory CMake gave it, with an environment the
check controls.  CTest only lists the tests; it does not run them, so nothing CMake can
attach to a test (``ENVIRONMENT``, ``DISABLED``, ``WILL_FAIL``, pass/fail regular
expressions, ``CTestCustom.cmake``) reaches the result.

F Prime native unit-test builds are AddressSanitizer builds; LeakSanitizer is switched on
through the environment and a leaking test exits with a code of its own.  The result
separates three outcomes: a leak or memory error (fail), a unit test that fails without one
(fail, reported as a test failure), and a run that could not have detected a leak -- no
test listed, a test that is disabled or has no command, a command with arguments (they can
select tests), no working directory, or an executable that is not a sanitizer build --
which is skipped (not checked), never passed.
"""

import json
import os
import shutil
import subprocess
import re
import sys
from pathlib import Path
from typing import List, Optional, Tuple

from ._report import finish, make_parser

_SANITIZER_RE = re.compile(r"(ERROR: (?:Leak|Address)Sanitizer: [^\n]*|SUMMARY: (?:Leak|Address)Sanitizer: [^\n]*)")
_LSAN_EXIT = "23"
_FORCED = "detect_leaks=1:leak_check_at_exit=1:log_path=stderr:exitcode=" + _LSAN_EXIT
#: Variables that select tests or change what the sanitizer reports; none is inherited.
_REMOVED = ("ASAN_OPTIONS", "LSAN_OPTIONS", "UBSAN_OPTIONS")
_REMOVED_PREFIXES = ("GTEST_", "CTEST_")
_TEST_TIMEOUT = 3600


def is_asan_instrumented(exe: Path) -> bool:
    try:
        return b"__asan_init" in exe.read_bytes()
    except OSError:
        return False


def project_root(module: Path) -> Optional[Path]:
    """Nearest ancestor holding ``settings.ini`` or a ``build-fprime-*`` cache."""
    for parent in [module.resolve()] + list(module.resolve().parents):
        if (parent / "settings.ini").is_file() or any(parent.glob("build-fprime-*")):
            return parent
    return None


def leaks_in(output: str) -> List[str]:
    return sorted(set(_SANITIZER_RE.findall(output)))


def leak_environment(base=None) -> dict:
    """The environment a test runs in: the current one without any ``GTEST_*`` or ``CTEST_*``
    variable and without the inherited sanitizer options, then leak detection switched on.
    Nothing inherited can filter tests, switch the leak check off or send its report away."""
    env = {
        name: value
        for name, value in (os.environ if base is None else base).items()
        if name not in _REMOVED and not name.startswith(_REMOVED_PREFIXES)
    }
    env["ASAN_OPTIONS"] = env["LSAN_OPTIONS"] = _FORCED
    return env


def _within(path: str, directory: Path) -> bool:
    try:
        Path(path).resolve().relative_to(directory.resolve())
    except (OSError, ValueError):
        return False
    return True


def _registered_in(test: dict, graph: dict, module: Path) -> bool:
    """Whether a CMake file in the module directory is on the call stack that added the test."""
    nodes, files = graph.get("nodes") or [], graph.get("files") or []
    index, seen = test.get("backtrace"), set()
    while isinstance(index, int) and 0 <= index < len(nodes) and index not in seen:
        seen.add(index)
        node = nodes[index]
        file = node.get("file")
        if isinstance(file, int) and 0 <= file < len(files) and _within(str(files[file]), module):
            return True
        index = node.get("parent")
    return False


def _property(test: dict, name: str):
    for entry in test.get("properties") or []:
        if isinstance(entry, dict) and entry.get("name") == name:
            return entry.get("value")
    return None


def module_tests(cache: Path, module: Path) -> Tuple[Optional[List[dict]], str]:
    """(the module's tests as CTest lists them in the build cache, "") or (None, why not)."""
    ctest = shutil.which("ctest")
    if ctest is None:
        return None, "ctest not found on PATH (needed to list the module's unit tests)"
    try:
        done = subprocess.run(
            [ctest, "--show-only=json-v1"], cwd=cache, capture_output=True, text=True, timeout=600
        )
        listing = json.loads(done.stdout) if done.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        return None, f"'ctest --show-only=json-v1' in {cache.name} gave no test list: {error}"
    if not isinstance(listing, dict) or not isinstance(listing.get("tests"), list):
        return None, f"'ctest --show-only=json-v1' in {cache.name} gave no test list"
    graph = listing.get("backtraceGraph") if isinstance(listing.get("backtraceGraph"), dict) else {}
    tests = [test for test in listing["tests"] if isinstance(test, dict)]
    if len(tests) != len(listing["tests"]):
        return None, f"'ctest --show-only=json-v1' in {cache.name} gave a test list that is not understood"
    return [
        test
        for test in tests
        if _registered_in(test, graph, module)
        or (isinstance(_property(test, "WORKING_DIRECTORY"), str) and _within(_property(test, "WORKING_DIRECTORY"), module))
    ], ""


def unrunnable(test: dict) -> Optional[str]:
    """Why running the test's executable would not be the leak check of that test, or None."""
    command = test.get("command")
    if _property(test, "DISABLED"):
        return "is disabled in CMake"
    if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
        return "has no command"
    if len(command) > 1:
        return "is registered with arguments, which can select what runs"
    if not isinstance(_property(test, "WORKING_DIRECTORY"), str):
        return "has no working directory"
    if not Path(command[0]).is_file():
        return f"executable {command[0]} was not built"
    if not is_asan_instrumented(Path(command[0])):
        return (
            f"executable {command[0]} is not an AddressSanitizer build, so it could not detect a leak "
            "(generate the unit-test build with ENABLE_SANITIZER_ADDRESS=ON)"
        )
    return None


def run_test(test: dict) -> List[str]:
    """The failures of one test, its executable run directly in its CMake working directory."""
    name = str(test.get("name"))
    try:
        proc = subprocess.run(
            test["command"],
            cwd=_property(test, "WORKING_DIRECTORY"),
            capture_output=True,
            text=True,
            errors="replace",
            env=leak_environment(),
            timeout=_TEST_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return [f"{name}: unit test failure, not a leak (no result after {_TEST_TIMEOUT} seconds)"]
    except OSError as error:
        return [f"{name}: unit test failure, not a leak (could not be run: {error})"]
    output = (proc.stdout or "") + (proc.stderr or "")
    leaks = leaks_in(output)
    if proc.returncode != 0 and not leaks:
        return [
            f"{name}: unit test failure, not a leak (exit {proc.returncode}); no leak or memory error "
            f"was reported, and the leak check is not complete until the test passes:\n{output[-4000:]}"
        ]
    return [f"{name}: {leak}" for leak in leaks]


def judge(module: Path):
    """(failures, skipped_reason, detail) for the module's unit tests, already built."""
    root = project_root(module)
    caches = sorted(c for c in root.glob("build-fprime-*-ut") if (c / "CMakeCache.txt").is_file()) if root else []
    if len(caches) != 1:
        found = ", ".join(c.name for c in caches) or "none"
        return [], f"one unit-test build cache is needed to list the module's tests; found: {found}", ""
    tests, why = module_tests(caches[0], module)
    if tests is None:
        return [], why, ""
    if not tests:
        return [], f"CTest lists no unit test for the module in {caches[0].name}, so no leak check was made", ""
    failures: List[str] = []
    unproven: List[str] = []
    for test in tests:
        reason = unrunnable(test)
        if reason is not None:
            unproven.append(f"{test.get('name')} {reason}")
        else:
            failures.extend(run_test(test))
    if failures:
        return failures, None, ""
    if unproven:
        return [], "; ".join(sorted(unproven)), ""
    names = ", ".join(sorted(str(test["name"]) for test in tests))
    return [], None, f"{len(tests)} unit test executable(s) run directly, clean under LeakSanitizer: {names}"


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    parser.add_argument("--jobs", type=int, default=None, help="Parallel jobs for the unit-test build")
    args = parser.parse_args(argv)

    failures: List[str] = []
    skipped_reason = None
    detail = ""
    if shutil.which("fprime-util") is None:
        skipped_reason = "fprime-util not found on PATH (needed to build the unit tests)"
    else:
        cmd = ["fprime-util", "build", "--ut"] + (["-j", str(args.jobs)] if args.jobs else [])
        proc = subprocess.run(cmd, cwd=args.module, capture_output=True, text=True, errors="replace")
        if proc.returncode != 0:
            output = (proc.stdout or "") + (proc.stderr or "")
            failures.append(f"'fprime-util build --ut' failed, so no unit test ran:\n{output[-4000:]}")
        else:
            failures, skipped_reason, detail = judge(args.module)
    return finish(
        check_id="U4",
        name="Memory leak check passes",
        category="unit-testing",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=detail,
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
