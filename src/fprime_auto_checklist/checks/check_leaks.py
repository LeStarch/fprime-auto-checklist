#!/usr/bin/env python3
"""U4 -- Memory leak check passes.

Builds the component's unit tests with ``fprime-util build --ut`` and asks CTest which tests
CMake registered (``ctest --show-only=json-v1`` in the unit-test build cache).

What is run: every test registered in the module directory or anywhere below it, those of
modules nested below included; every test registered anywhere else that is the executable
named after the module (``<module path with underscores>_ut_exe``); every executable of that
name in the cache's ``bin/*/`` or built by a target of the build, whether CTest lists it or
not (the lookup this check did before it used CTest, so nothing that lookup ran is left out);
and every ``register_fprime_ut`` executable of the module directory or below that CTest does
not list.  A test left out can never give a pass.

When a clean run counts: the listing must be whole and the module must have a test of its
own.  The listing is not known to be whole when a ``CTestCustom.cmake`` or
``CTestCustom.ctest`` lies in the cache or beside it, or when the build's own record (the
CMake file API) holds a ``register_fprime_ut`` executable that CTest does not list.  A test is
the module's own when it is registered in the module directory, or in a directory below with
no directory on the way down in which anything but unit tests is built (a module, library,
implementation, executable, deployment or any other target not created by
``register_fprime_ut``; a custom target that builds nothing does not count), or when it is
named after the module.  What each directory builds is read from the file API's record of the
command that created each target, not from the text of a ``CMakeLists.txt``; when the build
does not say, nothing is checked.

Each selected executable is brought up to date by building it as a target in the cache
(``cmake --build <cache> --target <executable>``) and only then run, directly, in the working
directory CMake gave it (an executable CTest does not list: the directory of its target, or
its own), with an environment the check controls.  CTest only lists the tests; it does not
run them, so nothing CMake can attach to a test (``ENVIRONMENT``, ``DISABLED``, ``WILL_FAIL``,
pass/fail regular expressions) reaches the result, and no executable left by an earlier build
is run as it is.

F Prime native unit-test builds are AddressSanitizer builds; LeakSanitizer is switched on
through the environment and a leaking test exits with a code of its own.  The result
separates three outcomes: a leak or memory error (fail), a unit test that fails without one
(fail, reported as a test failure), and a run that could not have detected a leak -- a
build cache that is not this checkout's or that CMake cannot configure, a listing that is not
known to be whole, no test of the module's own, a directory below of which the build does not
say what it builds, a test that is disabled or has no command, a command with arguments (they
can select tests), no working directory, an executable that could not be rebuilt in this run,
or one that is not a sanitizer build -- which is skipped (not checked), never passed.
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


#: A target created through one of these is an F Prime module; its directory owns its tests.
_MODULE_COMMANDS = {"register_fprime_module", "register_fprime_library", "register_fprime_implementation"}
_UT_COMMAND = "register_fprime_ut"
#: Files CTest reads to leave registered tests out of its listing.
_LIST_FILTERS = ("CTestCustom.cmake", "CTestCustom.ctest")
_CACHE_ENTRY_RE = re.compile(r"(?m)^(CMAKE_HOME_DIRECTORY|CMAKE_CACHEFILE_DIR):[A-Z]+=(.*)$")


def cache_mismatch(cache: Path, root: Path, module: Path) -> Optional[str]:
    """Why the build cache is not the unit-test build of this checkout for this module, or None."""
    try:
        entries = dict(_CACHE_ENTRY_RE.findall((cache / "CMakeCache.txt").read_text(errors="replace")))
        home, built_in = Path(entries["CMAKE_HOME_DIRECTORY"]).resolve(), Path(entries["CMAKE_CACHEFILE_DIR"]).resolve()
    except (OSError, KeyError):
        return f"{cache.name} does not say which sources it was configured for"
    if cache.resolve() != root.resolve() / cache.name or built_in != cache.resolve():
        return f"{cache.name} is the build cache of another location ({built_in})"
    if home != module.resolve() and home not in module.resolve().parents:
        return f"{cache.name} was configured for {home}, which does not hold the module"
    return None


def configure(cache: Path) -> Optional[str]:
    """Run CMake on the cache, asking for its record of every target; None when done, else why not."""
    cmake = shutil.which("cmake")
    if cmake is None:
        return "cmake not found on PATH"
    api = cache / ".cmake" / "api" / "v1"
    try:
        shutil.rmtree(api / "reply", ignore_errors=True)
        (api / "query").mkdir(parents=True, exist_ok=True)
        (api / "query" / "codemodel-v2").touch()
        done = subprocess.run(
            [cmake, str(cache)], capture_output=True, text=True, errors="replace", timeout=_TEST_TIMEOUT
        )
    except (OSError, subprocess.SubprocessError) as error:
        return f"CMake could not configure {cache.name}: {error}"
    if done.returncode != 0:
        return f"CMake could not configure {cache.name}: {((done.stdout or '') + (done.stderr or ''))[-600:].strip()}"
    return None


def module_directories(cache: Path) -> Tuple[Optional[set], set, dict, str]:
    """(directories that own their tests, directories where that is not known, the executables, "") or
    (None, ..., why not).

    Read from the CMake file API reply written by ``configure``.  A directory owns the tests in and below it
    when a target defined there, other than a custom target that builds nothing itself, was not created
    by ``register_fprime_ut`` -- a module, a library, an implementation, an executable, a deployment,
    whatever called the command -- or was created through a module registration.  The executables are
    ``{file in the cache: (target name, directory, created by register_fprime_ut)}``."""
    reply = cache / ".cmake" / "api" / "v1" / "reply"
    modules, unknown, executables = set(), set(), {}
    try:
        index = json.loads(sorted(reply.glob("index-*.json"))[-1].read_text())
        name = next(o["jsonFile"] for o in index["objects"] if o["kind"] == "codemodel")
        model = json.loads((reply / name).read_text())
        source = Path(model["paths"]["source"])
        for configuration in model["configurations"]:
            directories = [(source / d["source"]).resolve() for d in configuration["directories"]]
            for entry in configuration["targets"]:
                where = directories[entry["directoryIndex"]]
                target = json.loads((reply / entry["jsonFile"]).read_text())
                graph, index_ = target.get("backtraceGraph"), target.get("backtrace")
                if not isinstance(index_, int):
                    unknown.add(where)
                    continue
                seen, commands = set(), set()
                while isinstance(index_, int) and index_ not in seen:
                    seen.add(index_)
                    node = graph["nodes"][index_]
                    if "command" in node:
                        commands.add(graph["commands"][node["command"]])
                    index_ = node.get("parent")
                unit_test = _UT_COMMAND in commands
                if commands & _MODULE_COMMANDS or (target.get("type") != "UTILITY" and not unit_test):
                    modules.add(where)
                if target.get("type") == "EXECUTABLE":
                    for artifact in target.get("artifacts") or []:
                        executables[(cache / artifact["path"]).resolve()] = (str(target.get("name")), where, unit_test)
    except (OSError, ValueError, LookupError, TypeError, AttributeError, StopIteration) as error:
        return None, set(), {}, f"CMake's record of the targets in {cache.name} could not be read ({error!r})"
    return modules, unknown - modules, executables, ""


def _registering_directory(test: dict, graph: dict) -> Optional[Path]:
    """The directory whose CMakeLists.txt added the test: the file at the root of its call stack."""
    nodes, files = graph.get("nodes") or [], graph.get("files") or []
    index, seen, file = test.get("backtrace"), set(), None
    while isinstance(index, int) and 0 <= index < len(nodes) and index not in seen:
        seen.add(index)
        file = nodes[index].get("file")
        index = nodes[index].get("parent")
    if not isinstance(file, int) or not 0 <= file < len(files):
        return None
    return Path(str(files[file])).resolve().parent


def _property(test: dict, name: str):
    for entry in test.get("properties") or []:
        if isinstance(entry, dict) and entry.get("name") == name:
            return entry.get("value")
    return None


def _named_after(test: dict, named: str) -> bool:
    """Whether the test is, or runs, the executable ``<module path with underscores>_ut_exe``."""
    command = test.get("command")
    runs = Path(command[0]).name if isinstance(command, list) and command and isinstance(command[0], str) else None
    return named in (test.get("name"), runs)


def _executable(test: dict) -> Optional[Path]:
    command = test.get("command")
    if isinstance(command, list) and command and isinstance(command[0], str):
        return Path(command[0]).resolve()
    return None


def _found(exe: Path, name: str, where: Path) -> dict:
    """An executable CTest does not list, as a test: run in the given directory."""
    return {"name": name, "command": [str(exe)], "properties": [{"name": "WORKING_DIRECTORY", "value": str(where)}]}


def module_tests(cache: Path, module: Path) -> Tuple[Optional[List[dict]], str]:
    """(the tests to run, why a clean run of them does not count) or (None, why not).

    What is run: every test CTest lists as registered in the module directory or anywhere below it, those
    of nested modules included; every listed test registered anywhere else that is the executable named
    after the module (``<module path with underscores>_ut_exe``); every executable of that name in the
    cache's ``bin/*/`` or built by a target of the build, listed or not (the lookup the check used to do);
    and every ``register_fprime_ut`` executable of the module directory or below that CTest does not
    list.  So leaving a test out can never give YES.

    A clean run counts (the second value is "") only when the listing is whole -- no ``CTestCustom``
    file, every ``register_fprime_ut`` executable of the build listed -- and at least one test is the
    module's *own*: one in the tree with no directory on the way down to it that owns its tests (see
    ``module_directories``), or one named after the module."""
    modules, unknown, executables, why = module_directories(cache)
    if modules is None:
        return None, why
    ctest = shutil.which("ctest")
    if ctest is None:
        return None, "ctest not found on PATH (needed to list the module's unit tests)"
    try:
        done = subprocess.run(
            [ctest, "--show-only=json-v1"],
            cwd=cache,
            capture_output=True,
            text=True,
            timeout=600,
            env={name: value for name, value in os.environ.items() if not name.startswith(_REMOVED_PREFIXES)},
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
    here, selected, own, undecided = module.resolve(), [], False, set()
    try:
        named = here.relative_to(cache.resolve().parent).as_posix().replace("/", "_") + "_ut_exe"
    except ValueError:
        return None, f"{cache.name} is not the build cache of the checkout that holds the module"
    for test in tests:
        where = _registering_directory(test, graph)
        if where is None:
            return None, f"test {test.get('name')} in {cache.name} does not say which directory registered it"
        if where != here and here not in where.parents:
            # Registered elsewhere: run when it is the executable named after the module, wherever it is.
            if _named_after(test, named):
                selected.append(test)
                own = True
            continue
        below = [d for d in [where, *where.parents] if here in d.parents]
        selected.append(test)
        if any(d in modules for d in below):
            continue
        if any(d in unknown for d in below):
            undecided.update(str(d) for d in below if d in unknown)
        else:
            own = True
    # What CTest does not list.  Its listing can be filtered, so it is checked against the build's own record.
    listed = {_executable(test) for test in tests} | {
        exe for exe, (name, _, _) in executables.items() if any(name == test.get("name") for test in tests)
    }
    running = {_executable(test) for test in selected}
    hidden = sorted(name for exe, (name, _, unit_test) in executables.items() if unit_test and exe not in listed)
    for exe, (name, where, unit_test) in sorted(executables.items()):
        if exe in running or any(name == test.get("name") for test in selected):
            continue
        if named in (exe.name, name):
            own = True
        elif not unit_test or exe in listed or (where != here and here not in where.parents):
            continue
        selected.append(_found(exe, name, where))
        running.add(exe)
    for exe in sorted(cache.glob(f"bin/*/{named}")):
        if exe.resolve() not in running and not any(named == test.get("name") for test in selected):
            selected.append(_found(exe.resolve(), named, exe.parent))
            running.add(exe.resolve())
            own = True
    filters = sorted(
        str(file)
        for directory in dict.fromkeys((cache, cache.resolve().parent))
        for file in (directory / name for name in _LIST_FILTERS)
        if file.exists()
    )
    if filters:
        return selected, f"{', '.join(filters)} can leave registered tests out of CTest's list, so the list is not known to be whole"
    if hidden:
        return selected, (
            f"CTest in {cache.name} does not list {', '.join(hidden)}, which register_fprime_ut created, so its "
            "list is not known to be whole"
        )
    if own:
        return selected, ""
    if undecided:
        return selected, (
            f"the build does not say whether {', '.join(sorted(undecided))} is a module of its own, so no unit "
            f"test in {cache.name} is known to be this module's"
        )
    return selected, (
        f"no unit test of this module's own is registered in {cache.name} (in the module directory, or in a "
        f"directory below it in which nothing but unit tests is built on the way down, or as {named})"
    )


def _build(cache: Path, target: str) -> Optional[str]:
    """None when the target was brought up to date in the cache, else what the build said."""
    cmake = shutil.which("cmake")
    if cmake is None:
        return "cmake not found on PATH"
    try:
        done = subprocess.run(
            [cmake, "--build", str(cache), "--target", target],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TEST_TIMEOUT,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return str(error)
    return None if done.returncode == 0 else ((done.stdout or "") + (done.stderr or ""))[-600:].strip()


def bring_up_to_date(cache: Path, test: dict) -> Optional[str]:
    """Build the test's executable in this run; None when done, else why it could not be.

    The executable file is the build target (a Ninja build names every output), so what is
    run is what the build system says is current for the sources as they are now."""
    command = test.get("command")
    try:
        target = Path(command[0]).resolve().relative_to(cache.resolve()).as_posix()
    except (OSError, ValueError, TypeError, IndexError):
        return "runs an executable that is not in the unit-test build cache, so it cannot be rebuilt"
    why = _build(cache, target)
    return None if why is None else f"could not be brought up to date before running ({target}): {why}"


def unrunnable(test: dict) -> Optional[str]:
    """Why running the test's executable would not be the leak check of that test, or None."""
    command = test.get("command")
    if _property(test, "DISABLED"):
        return "is disabled in CMake"
    if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
        return "has no command, so its executable is not known"
    if len(command) > 1:
        return "is registered with arguments, which can select what runs"
    if not isinstance(_property(test, "WORKING_DIRECTORY"), str):
        return "has no working directory"
    return None


def unsanitized(test: dict) -> Optional[str]:
    command = test["command"]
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


def build_cache(module: Path) -> Tuple[Optional[Path], str]:
    """(the unit-test build cache of the module's checkout, configured by CMake just now, "") or (None, why not)."""
    root = project_root(module)
    caches = sorted(c for c in root.glob("build-fprime-*-ut") if (c / "CMakeCache.txt").is_file()) if root else []
    if len(caches) != 1:
        found = ", ".join(c.name for c in caches) or "none"
        return None, f"one unit-test build cache is needed to list the module's tests; found: {found}"
    why = cache_mismatch(caches[0], root, module) or configure(caches[0])
    return (caches[0], "") if why is None else (None, why)


def judge(module: Path, cache: Path):
    """(failures, skipped_reason, detail) for the module's unit tests, already built."""
    tests, no_own = module_tests(cache, module)
    if tests is None:
        return [], no_own, ""
    # A test not built yet has no command: build the target of its name, then list again.
    pending = sorted(str(test.get("name")) for test in tests if not test.get("command") and not _property(test, "DISABLED"))
    for name in pending:
        _build(cache, name)
    if pending:
        tests, no_own = module_tests(cache, module)
        if tests is None:
            return [], no_own, ""
    failures: List[str] = []
    unproven: List[str] = []
    for test in tests:
        reason = unrunnable(test) or bring_up_to_date(cache, test) or unsanitized(test)
        if reason is not None:
            unproven.append(f"{test.get('name')} {reason}")
        else:
            failures.extend(run_test(test))
    if failures:
        return failures, None, ""
    if unproven:
        return [], "; ".join(sorted(unproven)), ""
    if no_own:
        return [], f"{no_own}, so no leak check counts for it ({len(tests)} test(s) ran clean)", ""
    names = ", ".join(sorted(str(test["name"]) for test in tests))
    return [], None, f"{len(tests)} unit test executable(s) rebuilt and run directly, clean under LeakSanitizer: {names}"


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
        cache, why = build_cache(args.module)
        skipped_reason = why or None
    if skipped_reason is None:
        cmd = ["fprime-util", "build", "--ut"] + (["-j", str(args.jobs)] if args.jobs else [])
        proc = subprocess.run(cmd, cwd=args.module, capture_output=True, text=True, errors="replace")
        if proc.returncode != 0:
            output = (proc.stdout or "") + (proc.stderr or "")
            failures.append(f"'fprime-util build --ut' failed, so no unit test ran:\n{output[-4000:]}")
        else:
            failures, skipped_reason, detail = judge(args.module, cache)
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
