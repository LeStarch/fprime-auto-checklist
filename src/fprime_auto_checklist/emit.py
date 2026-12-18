"""Write CI evidence records (see ``evidence``) from what a job has just produced."""

from __future__ import annotations

import json
import os
import platform as _platform
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET  # noqa: S405 -- the report is written by ctest in the same job
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .checks import _sources, _topology
from .checks.check_coverage_threshold import line_percent, line_percent_txt
from .checks.check_leaks import (
    _executable,
    _property,
    _registering_directory,
    is_asan_instrumented,
    leaks_in,
    unrunnable,
)
from .evidence import (
    AUTOCODE,
    BUILD,
    COVERAGE,
    DEPENDENCIES,
    DEPLOYMENT,
    HARDWARE,
    LEAK,
    UNIT_TEST,
    UT_DEPENDENCIES,
    Record,
)

# CTest properties under which a passing test is not proof that the executable ran clean.
_HIDES_LEAKS = (
    "ENVIRONMENT",
    "ENVIRONMENT_MODIFICATION",
    "WILL_FAIL",
    "PASS_REGULAR_EXPRESSION",
    "FAIL_REGULAR_EXPRESSION",
    "SKIP_REGULAR_EXPRESSION",
    "SKIP_RETURN_CODE",
)


class EmitError(RuntimeError):
    """The job's output could not be read; no record is written."""


def _rel(path: Path, project: Path) -> Optional[str]:
    try:
        rel = path.resolve().relative_to(project.resolve()).as_posix()
    except ValueError:
        return None
    return None if rel in ("", ".") or rel.split("/")[0].startswith("build-") else rel


def _warnings_are_errors(words: Sequence[str]) -> bool:
    """Whether the command stops on every warning it enables: ``-Werror`` in force at the end, and
    nothing that silences warnings (``-w``) or exempts one from being an error (``-Wno-error=x``)."""
    strict = False
    for word in words:
        if word == "-Werror":
            strict = True
        elif word == "-w" or word.startswith("-Wno-error"):
            return False
    return strict and any(w in ("-Wall", "-Wextra") for w in words)


def _compiled(entry: dict) -> bool:
    """The entry's object file exists and is not older than its source (when the entry names one)."""
    output = entry.get("output")
    if not isinstance(output, str):
        return True  # a CMake too old to say; the build step's outcome is all there is
    directory = Path(str(entry.get("directory", ".")))
    try:
        return (directory / output).stat().st_mtime >= (directory / str(entry.get("file", ""))).stat().st_mtime
    except OSError:
        return False


def build_records(project: Path, cache: Path, status: str, sha: str, source: Dict[str, str]) -> List[Record]:
    """One record per source directory the build compiled with warnings on and ``-Werror``: with
    them, a build that succeeded compiled without warnings.  A directory with a unit compiled
    otherwise, or (in a passing build) with a unit that was not compiled, gets no record."""
    try:
        commands = json.loads((cache / "compile_commands.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise EmitError(f"no usable compile_commands.json in {cache}: {error}") from error
    strict: Dict[str, bool] = {}
    if not isinstance(commands, list):
        raise EmitError(f"compile_commands.json in {cache} is not a list")
    for entry in commands:
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            continue
        directory = _rel(Path(str(entry.get("directory", ".")), entry["file"]).parent, project)
        if directory is None:
            continue
        arguments = entry.get("arguments")
        words = [str(a) for a in arguments] if isinstance(arguments, list) else str(entry.get("command", "")).split()
        ok = _warnings_are_errors(words) and (status != "pass" or _compiled(entry))
        strict[directory] = strict.get(directory, True) and ok
    detail = f"built with -Werror in {cache.name}" if status == "pass" else f"build of {cache.name} failed"
    return [Record(BUILD, status, d, detail, sha, source) for d, ok in sorted(strict.items()) if ok]


_CPP_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"}


def _has_checklist(directory: Path) -> bool:
    """Whether ``directory`` is a module with a checklist of its own, as the publisher lists
    them: its CMakeLists.txt registers a module or library and it owns C or C++ sources."""
    try:
        text = (directory / "CMakeLists.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if re.search(r"^\s*register_fprime_(module|library)\s*\(", text, re.MULTILINE) is None:
        return False
    files = [p for p in directory.rglob("*") if p.suffix.lower() in _CPP_SUFFIXES and p.is_file()]
    return bool(_sources.own(directory, files))


def _modelled_below(directory: Path, project: Path) -> List[str]:
    """The modules above ``directory`` whose FPP model it holds: ``directory`` has no checklist of
    its own and is not a test directory, and the module above keeps no FPP file of its own (one
    that does must have that file auto-coded).  Stops at the first directory that fails either."""
    found: List[str] = []
    while directory != project and not _has_checklist(directory):
        if directory.name.lower() in ("test", "tests", "ut"):
            break
        directory = directory.parent
        rel = _rel(directory, project)
        if rel is None or rel in ("", ".") or any(directory.glob("*.fpp")):
            break
        if _has_checklist(directory):
            found.append(rel)
    return found


def autocode_records(project: Path, cache: Path, status: str, sha: str, source: Dict[str, str]) -> List[Record]:
    """One record per module directory whose FPP model the build turned into auto-code: the
    ``*Ac.cpp`` files the build cache holds for it.  Only a build that succeeded says so (it
    compiled them); a failed build writes none, and the row stays undecided."""
    if status != "pass":
        return []
    project, cache = project.resolve(), cache.resolve()
    generated: Dict[str, int] = {}
    # The cache mirrors the source tree: the framework below one directory (F-Prime/Svc/X), the
    # project that owns the cache (its parent directory) directly or below one of its own.
    roots = [project, cache.parent]
    for path in sorted(cache.rglob("*Ac.cpp")):
        parts = path.parent.relative_to(cache).parts
        candidates = [root.joinpath(*parts[start:]) for start in (1, 0) for root in roots if len(parts) > start]
        for directory in candidates:
            rel = _rel(directory, project)
            if rel is not None and any(directory.glob("*.fpp")):
                for credited in [rel, *_modelled_below(directory, project)]:
                    generated[credited] = generated.get(credited, 0) + 1
                break
    return [
        Record(AUTOCODE, "pass", d, f"{n} auto-coded source file(s) generated and built in {cache.name}", sha, source)
        for d, n in sorted(generated.items())
    ]


_NINJA_MODULE = re.compile(r"^build (?:F-Prime/)?(\S+)/(\w+): phony\b")


def _built_directories(project: Path, cache: Path) -> set:
    """Project-relative directories with a source the cache compiled: its own, or auto-code the
    cache generated for it (the cache mirrors the source tree, the framework below ``F-Prime``)."""
    try:
        commands = json.loads((cache / "compile_commands.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    built = set()
    for entry in commands if isinstance(commands, list) else []:
        if not isinstance(entry, dict) or not isinstance(entry.get("file"), str):
            continue
        path = Path(str(entry.get("directory", ".")), entry["file"]).resolve().parent
        if cache == path or cache in path.parents:
            parts = path.relative_to(cache).parts
            names = ["/".join(parts[1:]), "/".join(parts)] if parts[:1] == ("F-Prime",) else ["/".join(parts)]
            built.update(n for n in names if n and (project / n).is_dir())
        else:
            rel = _rel(path, project)
            if rel is not None:
                built.add(rel)
    # A module with nothing to compile (interfaces, headers, a subtopology) is still a target
    # of the build, with the dependencies the build gave it.
    try:
        with open(cache / "build.ninja", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                match = _NINJA_MODULE.match(line)
                if match and match.group(1).replace("/", "_") == match.group(2):
                    if (project / match.group(1)).is_dir():
                        built.add(match.group(1))
    except OSError:
        pass
    return built


def dependency_records(
    project: Path, cache: Path, sha: str, source: Dict[str, str], unit_tests: bool = False
) -> List[Record]:
    """One record per module directory of ``project`` for the check that its CMakeLists.txt lists
    what its sources include (its unit-test sources, with ``unit_tests``).  The check is run here,
    where the build cache is: it names the dependencies the FPP model adds, which a run without
    the cache reports as undeclared.  A directory the check skips gets no record."""
    import contextlib
    import io
    import tempfile

    from .checks import check_include_dependencies, check_ut_include_dependencies

    check = check_ut_include_dependencies if unit_tests else check_include_dependencies
    kind = UT_DEPENDENCIES if unit_tests else DEPENDENCIES
    project, cache = project.resolve(), cache.resolve()
    if not (cache / "compile_commands.json").is_file():
        # No build to read: the rows stay as the local run left them.  Said aloud, because that
        # run has no cache either and reports what FPP provides as undeclared.
        print(
            f"evidence: no {kind} records: {cache.name} has no compile_commands.json "
            "(generate it with CMAKE_EXPORT_COMPILE_COMMANDS=ON)",
            file=sys.stderr,
        )
        return []
    built = _built_directories(project, cache)
    context = check_include_dependencies.load_build_context(cache, project)
    # Target or directory name of the build (``Fw_Types``) -> module directory: every directory
    # with a CMakeLists.txt, named from each CMake project root, and the targets built in each.
    names: Dict[str, str] = {}
    for listed in sorted(project.rglob("CMakeLists.txt")):
        directory = _rel(listed.parent, project)
        if directory is None or directory in ("", "."):
            continue
        for root in context.roots or [project]:
            try:
                names.setdefault("_".join(listed.parent.resolve().relative_to(root.resolve()).parts), directory)
            except ValueError:
                continue
    targets_in = check_include_dependencies.target_directories(cache)
    for name in sorted(targets_in):
        if name in names:
            for target in sorted(targets_in[name]):
                names.setdefault(target, names[name])

    def uses(module_dir: Path) -> List[str]:
        """The module directories the build links into this one, transitively: a change in any of
        them can change what CI finds here."""
        own = _rel(module_dir, project)
        mine = [target for name, directory in names.items() if directory == own for target in targets_in.get(name, ())]
        try:
            linked = check_include_dependencies.linked_by_cmake(context, module_dir, also=mine)
        except Exception as error:  # noqa: BLE001 -- the list is advisory; the check's answer stands without it
            print(f"evidence: the modules linked by {module_dir} were not read: {error!r}", file=sys.stderr)
            return []
        return sorted({names[t] for t in linked if t in names} - {own})

    records: List[Record] = []
    with tempfile.TemporaryDirectory() as work:
        for cmake in sorted(project.rglob("CMakeLists.txt")):
            directory = _rel(cmake.parent, project)
            if directory is None or "test" in directory.split("/"):
                continue
            if directory not in built:
                continue  # this build did not compile it, so it does not know what it links
            try:
                registers = "register_fprime_" in cmake.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if not registers:
                continue
            out = Path(work) / "result.jsonl"
            out.unlink(missing_ok=True)
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    check.main(["--module", str(cmake.parent), "--build-cache", str(cache), "--json-output", str(out)])
            except (SystemExit, Exception) as error:  # noqa: BLE001 -- one broken module must not lose the rest
                print(f"evidence: the dependency check of {directory} did not complete: {error!r}", file=sys.stderr)
                continue
            try:
                result = json.loads(out.read_text(encoding="utf-8").splitlines()[-1])
            except (OSError, ValueError, IndexError):
                continue
            status = result.get("status")
            if status not in ("pass", "fail"):
                continue
            failures = [str(f)[:2000] for f in result.get("failures") or []][:50]
            detail = f"{result.get('detail') or 'checked'}, with the build cache {cache.name}"
            records.append(
                Record(
                    kind, status, directory, detail[:2000], sha, source, failures=failures, modules=uses(cmake.parent)
                )
            )
    return records


def _junit(report: Path) -> Dict[str, Tuple[bool, str]]:
    """test name -> (passed, output) from a ``ctest --output-junit`` report."""
    try:
        root = ET.parse(report).getroot()  # noqa: S314
    except (OSError, ET.ParseError) as error:
        raise EmitError(f"cannot read the CTest report {report}: {error}") from error
    results = {}
    for case in root.iter("testcase"):
        name = case.get("name")
        if not name:
            continue
        ran = (
            case.get("status") == "run"
            and case.find("failure") is None
            and case.find("error") is None
            and case.find("skipped") is None
        )
        results[name] = (ran, "".join(case.itertext()))
    return results


def unit_test_records(
    project: Path, cache: Path, report: Path, sha: str, source: Dict[str, str], env: Optional[Dict[str, str]] = None
) -> List[Record]:
    """Per directory that registered unit tests: a ``unit-test`` record (its tests ran and are in the
    published report) and a ``leak`` record.

    The leak record passes only when every test of the directory passed, each test executable is
    built with AddressSanitizer and registered plainly (no arguments, and no ``ENVIRONMENT``,
    ``WILL_FAIL``, ``DISABLED`` or similar property that could hide a leak), the job ran on Linux
    (LeakSanitizer does not run on macOS) and the job's environment sets no sanitizer option.  It
    fails when any test's output holds a LeakSanitizer report, whether or not the test passed.
    Otherwise none is written: a test that failed for another reason says nothing about leaks.

    The environment read is that of this command, so it must run in the job that ran the tests,
    with the same ``env``."""
    env = dict(os.environ) if env is None else env
    results = _junit(report)
    ctest = shutil.which("ctest")
    if ctest is None:
        raise EmitError("ctest not found on PATH")
    done = subprocess.run([ctest, "--show-only=json-v1"], cwd=cache, capture_output=True, text=True, timeout=600)
    try:
        listing = json.loads(done.stdout)
        tests, graph = listing["tests"], listing.get("backtraceGraph") or {}
    except (ValueError, LookupError, TypeError) as error:
        raise EmitError(f"'ctest --show-only=json-v1' in {cache} gave no test list: {error}") from error
    by_dir: Dict[str, List[dict]] = {}
    for test in tests:
        where = _registering_directory(test, graph)
        directory = _rel(where, project) if where is not None else None
        if directory is not None:
            by_dir.setdefault(directory, []).append(test)
    # Any inherited sanitizer option can switch the check off or silence it (detect_leaks, exitcode,
    # log_path, suppressions ...): only the defaults are accepted as proof.
    leaks_on = _platform.system() == "Linux" and not any(env.get(n) for n in ("ASAN_OPTIONS", "LSAN_OPTIONS"))
    records: List[Record] = []
    for directory, listed in sorted(by_dir.items()):
        names = [str(t.get("name")) for t in listed]
        missing = [n for n in names if n not in results]
        if missing:
            continue  # not run by this job: no evidence either way
        failed = [n for n in names if not results[n][0]]
        count = f"{len(names)} test(s)"
        records.append(
            Record(
                UNIT_TEST,
                "fail" if failed else "pass",
                directory,
                f"{', '.join(failed)} failed" if failed else f"{count} ran; results in the CTest report of the run",
                sha,
                source,
            )
        )
        leaking = [n for n in names if "LeakSanitizer" in results[n][1] or leaks_in(results[n][1])]
        exes = [_executable(t) for t in listed]
        sanitized = all(e is not None and is_asan_instrumented(e) for e in exes)
        plain = all(unrunnable(t) is None and not any(_property(t, p) for p in _HIDES_LEAKS) for t in listed)
        if leaking:
            records.append(
                Record(LEAK, "fail", directory, f"LeakSanitizer reported leaks in {', '.join(leaking)}", sha, source)
            )
        elif not failed and sanitized and plain and leaks_on:
            records.append(
                Record(
                    LEAK, "pass", directory, f"{count} passed under AddressSanitizer with leak detection", sha, source
                )
            )
    return records


def coverage_records(project: Path, sha: str, source: Dict[str, str], subdirectory: str = "coverage") -> List[Record]:
    """One record per ``<module>/<subdirectory>/summary.json`` (gcovr ``--json-summary``) or
    ``summary.txt`` (``fprime-util check --coverage``) in the checkout."""
    records = []
    for root, dirs, files in os.walk(project):
        dirs[:] = sorted(d for d in dirs if not d.startswith(("build-", ".")))
        here = Path(root)
        module = _rel(here.parent, project)
        if here.name != subdirectory or module is None:
            continue
        percent = None
        try:
            if "summary.json" in files:
                percent = line_percent(json.loads((here / "summary.json").read_text(encoding="utf-8")))
            elif "summary.txt" in files:
                percent = line_percent_txt((here / "summary.txt").read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError, RecursionError):
            percent = None
        if percent is not None:
            records.append(
                Record(COVERAGE, "pass", module, f"line coverage {percent:.2f}%", sha, source, percent=percent)
            )
    return records


def _deployment_model(framework: Path, root: Path, topology_files: Sequence[Path], topology: str):
    """(model, the one definition of ``topology``) read from ``root`` and the framework."""
    framework = framework.resolve()
    try:
        tool = _topology.fpp_syntax(framework)
    except _topology.Unreadable as error:
        raise EmitError(str(error)) from error
    model = _topology.load(tool, root.resolve(), framework, topologies=topology_files)
    if model.unreadable:
        raise EmitError(f"topology model not read: {model.unreadable[0]}")
    definitions = model.topologies(topology)
    wanted = {f.resolve() for f in topology_files}
    if len(definitions) != 1 or (wanted and definitions[0].path not in wanted):
        raise EmitError(f"topology {topology} is defined {len(definitions)} time(s) in the files read")
    return model, definitions[0]


def deployment_modules(
    framework: Path, root: Path, topology_files: Sequence[Path], topology: str, read=None
) -> List[str]:
    """Framework-relative directories of the components the topology instantiates, directly or
    through the subtopologies it imports.  A component the reader is not sure of is left out."""
    framework = framework.resolve()
    model, top = read or _deployment_model(framework, root, topology_files, topology)
    by_dir: Dict[Path, Dict[str, Set[Path]]] = {}
    for name, files in model.components.items():
        parents = {f.parent for f in files}
        if len(parents) == 1:
            by_dir.setdefault(parents.pop(), {})[name] = files
    modules = []
    for directory, components in sorted(by_dir.items()):
        rel = _rel(directory, framework)
        if rel is None:
            continue
        verdict, _, _ = _topology.instance_of(model, top, components)
        if verdict == _topology.YES:
            modules.append(rel)
    return modules


def deployment_imports(
    framework: Path, root: Path, topology_files: Sequence[Path], topology: str, read=None
) -> List[str]:
    """Framework-relative directories of the subtopologies the topology imports, directly or
    through one another: the deployment's build generates their topology code, their own build
    none.  A name with more than one definition, or one that is not a topology, is left out."""
    framework = framework.resolve()
    model, top = read or _deployment_model(framework, root, topology_files, topology)
    seen = {top.name}
    found: Set[str] = set()
    pending = [top]
    while pending:
        node = pending.pop()
        for _, ref in node.refs:
            name = _topology._resolve(ref, node.scope, model.names, model.modules)
            definitions = model.names.get(name, []) if name else []
            if name in seen or len(definitions) != 1 or not isinstance(definitions[0], _topology.Topology):
                continue
            seen.add(name)
            pending.append(definitions[0])
            rel = _rel(definitions[0].path.parent, framework)
            if rel is not None:
                found.add(rel)
    return sorted(found)


def imported_autocode_records(
    name: str, directories: Sequence[str], status: str, sha: str, source: Dict[str, str]
) -> List[Record]:
    """One auto-code record per subtopology directory a deployment that built imports."""
    if status != "pass":
        return []
    detail = f"topology imported by deployment {name}, whose build generated and compiled its auto-code"
    return [Record(AUTOCODE, "pass", d, detail, sha, source) for d in directories]


def deployment_record(
    name: str, modules: List[str], status: str, sha: str, source: Dict[str, str], platform: str = "", detail: str = ""
) -> Record:
    return Record(DEPLOYMENT, status, "", detail, sha, source, modules=modules, deployment=name, platform=platform)


def hardware_record(
    name: str, status: str, sha: str, source: Dict[str, str], platform: str = "", detail: str = ""
) -> Record:
    return Record(HARDWARE, status, "", detail, sha, source, deployment=name, platform=platform)
