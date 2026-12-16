"""Write CI evidence records (see ``evidence``) from what a job has just produced."""

from __future__ import annotations

import json
import os
import platform as _platform
import shutil
import subprocess
import xml.etree.ElementTree as ET  # noqa: S405 -- the report is written by ctest in the same job
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .checks import _topology
from .checks.check_coverage_threshold import line_percent, line_percent_txt
from .checks.check_leaks import _executable, _registering_directory, is_asan_instrumented
from .evidence import BUILD, COVERAGE, DEPLOYMENT, HARDWARE, LEAK, UNIT_TEST, Record


class EmitError(RuntimeError):
    """The job's output could not be read; no record is written."""


def _rel(path: Path, project: Path) -> Optional[str]:
    try:
        rel = path.resolve().relative_to(project.resolve()).as_posix()
    except ValueError:
        return None
    return None if rel in ("", ".") or rel.split("/")[0].startswith("build-") else rel


def build_records(project: Path, cache: Path, status: str, sha: str, source: Dict[str, str]) -> List[Record]:
    """One record per source directory the build compiled with ``-Werror``: with it, a build that
    succeeded compiled without warnings.  A directory compiled without it gets no record."""
    try:
        commands = json.loads((cache / "compile_commands.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise EmitError(f"no usable compile_commands.json in {cache}: {error}") from error
    strict: Dict[str, bool] = {}
    for entry in commands:
        directory = _rel(Path(entry.get("directory", "."), entry.get("file", "")).parent, project)
        if directory is None:
            continue
        words = entry.get("arguments") or str(entry.get("command", "")).split()
        strict[directory] = strict.get(directory, True) and "-Werror" in words
    detail = f"built with -Werror in {cache.name}" if status == "pass" else f"build of {cache.name} failed"
    return [Record(BUILD, status, d, detail, sha, source) for d, ok in sorted(strict.items()) if ok]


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
        ran = case.get("status") == "run" and case.find("failure") is None and case.find("error") is None
        results[name] = (ran, "".join(case.itertext()))
    return results


def unit_test_records(
    project: Path, cache: Path, report: Path, sha: str, source: Dict[str, str], env: Optional[Dict[str, str]] = None
) -> List[Record]:
    """Per directory that registered unit tests: a ``unit-test`` record (its tests ran and are in the
    published report) and a ``leak`` record.

    The leak record passes only when every test of the directory passed, each test executable is
    built with AddressSanitizer, the job ran on Linux (LeakSanitizer does not run on macOS) and
    nothing in the environment switched leak detection off.  It fails when a test's output holds
    a LeakSanitizer report.  Otherwise none is written: a test that failed for another reason says
    nothing about leaks."""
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
    options = ":".join(env.get(name, "") for name in ("ASAN_OPTIONS", "LSAN_OPTIONS")).replace(" ", "")
    leaks_on = _platform.system() == "Linux" and "detect_leaks=0" not in options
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
        leaking = [n for n in failed if "LeakSanitizer" in results[n][1]]
        exes = [_executable(t) for t in listed]
        sanitized = all(e is not None and is_asan_instrumented(e) for e in exes)
        if leaking:
            records.append(
                Record(LEAK, "fail", directory, f"LeakSanitizer reported leaks in {', '.join(leaking)}", sha, source)
            )
        elif not failed and sanitized and leaks_on:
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


def deployment_modules(framework: Path, root: Path, topology_files: Sequence[Path], topology: str) -> List[str]:
    """Framework-relative directories of the components the topology instantiates, directly or
    through the subtopologies it imports.  A component the reader is not sure of is left out."""
    framework = framework.resolve()
    try:
        tool = _topology.fpp_syntax(framework)
    except _topology.Unreadable as error:
        raise EmitError(str(error)) from error
    model = _topology.load(tool, root.resolve(), framework)
    if model.unreadable:
        raise EmitError(f"topology model not read: {model.unreadable[0]}")
    definitions = model.topologies(topology)
    wanted = {f.resolve() for f in topology_files}
    if len(definitions) != 1 or (wanted and definitions[0].path not in wanted):
        raise EmitError(f"topology {topology} is defined {len(definitions)} time(s) in the files read")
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
        verdict, _, _ = _topology.instance_of(model, definitions[0], components)
        if verdict == _topology.YES:
            modules.append(rel)
    return modules


def deployment_record(
    name: str, modules: List[str], status: str, sha: str, source: Dict[str, str], platform: str = "", detail: str = ""
) -> Record:
    return Record(DEPLOYMENT, status, "", detail, sha, source, modules=modules, deployment=name, platform=platform)


def hardware_record(
    name: str, status: str, sha: str, source: Dict[str, str], platform: str = "", detail: str = ""
) -> Record:
    return Record(HARDWARE, status, "", detail, sha, source, deployment=name, platform=platform)
