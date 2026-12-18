"""CI evidence: what jobs that already ran say about a module, as JSON-Lines records.

A job that builds, tests or runs the code writes one record per fact (``emit_*`` below, the
``evidence`` sub-commands); ``run --evidence`` and ``summary`` read them back and decide the
build-level checks (D6, I2, U1, U4, U5, C1, C2) from them instead of repeating the work.  A record::

    {"schema": 1, "kind": "leak", "module": "Svc/CmdDispatcher", "status": "pass",
     "detail": "...", "sha": "<commit>", "source": {"workflow": ..., "job": ..., "run_url": ...}}

``kind`` is one of ``KINDS``.  ``deployment`` records carry ``deployment`` and ``modules`` (every
module the built topology instantiates); ``hardware`` records carry ``deployment`` and ``platform``
and are joined to the ``deployment`` records of that name.  ``coverage`` records carry
``percent``.  A check with no record stays as the local run left it: missing evidence is never a
YES.  Local evidence (a build by this run, ``docs/hardware-run.md``) is kept: when it and CI
disagree the check fails and both are quoted.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence

from .checks.check_include_dependencies import NO_BUILD_CACHE as _NO_BUILD_CACHE

SCHEMA = 1
AUTOCODE, BUILD, UNIT_TEST, LEAK, COVERAGE, DEPLOYMENT, HARDWARE, DEPENDENCIES, UT_DEPENDENCIES = (
    "autocode",
    "build",
    "unit-test",
    "leak",
    "coverage",
    "deployment",
    "hardware",
    "dependencies",
    "ut-dependencies",
)
#: evidence kind -> the check it decides
KINDS = {
    AUTOCODE: "D6",
    BUILD: "I2",
    UNIT_TEST: "U1",
    LEAK: "U4",
    COVERAGE: "U5",
    DEPLOYMENT: "C1",
    HARDWARE: "C2",
    DEPENDENCIES: "I1",
    UT_DEPENDENCIES: "U3",
}
#: Checks a build decides better than a run without one: the build cache names the dependencies
#: FPP adds, which the local check without a cache reports as undeclared.  CI's answer replaces
#: the local one.
_BUILD_DECIDES = ("I1", "U3")
#: Checks the run-for-record fails when no job reported them: the tests ran, so a module with
#: no result has none to show.
_TEST_CHECKS = {
    "U1": "no CI job reported unit-test results of this module",
    "U4": "no CI job reported a leak check of this module's unit tests",
    "U5": "no CI job reported unit-test coverage of this module",
}
_NAMES = {
    "D6": ("FPP compiles and generates auto-code", "design"),
    "I2": ("Compiles without warnings", "implementation"),
    "U1": ("Unit-test results published", "unit-testing"),
    "U4": ("Unit tests pass a memory leak check", "unit-testing"),
    "U5": ("Sufficient code coverage", "unit-testing"),
    "C1": ("Topology instantiation and compile", "close-out"),
    "C2": ("Hardware run record", "close-out"),
    "I1": ("Source dependencies listed in CMakeLists", "implementation"),
    "U3": ("Unit-test dependencies listed in CMakeLists", "unit-testing"),
}
DEFAULT_COVERAGE_THRESHOLD = 80.0
#: The C2 failure that only says nothing was recorded; CI evidence of a hardware run answers it.
_NO_RECORD = "no docs/hardware-run.md"
MAX_QUOTED = 3


class EvidenceError(ValueError):
    """An evidence file that is not what ``emit`` writes."""


@dataclass
class Record:
    kind: str
    status: str  # "pass" | "fail"
    module: str = ""  # project-relative POSIX path; "" for deployment/hardware records
    detail: str = ""
    sha: str = ""
    source: Dict[str, str] = field(default_factory=dict)
    modules: List[str] = field(default_factory=list)
    deployment: str = ""
    platform: str = ""
    percent: Optional[float] = None
    failures: List[str] = field(default_factory=list)  # what a failing check found, one per problem

    def to_json(self) -> dict:
        doc = {"schema": SCHEMA, "kind": self.kind, "status": self.status}
        for key in ("module", "detail", "sha", "source", "modules", "deployment", "platform"):
            if getattr(self, key):
                doc[key] = getattr(self, key)
        if self.percent is not None:
            doc["percent"] = self.percent
        if self.failures:
            doc["failures"] = self.failures
        return doc

    def where(self) -> str:
        """Who says so: ``workflow / job (url)``."""
        name = " / ".join(x for x in (self.source.get("workflow"), self.source.get("job")) if x) or "CI"
        url = self.source.get("run_url")
        return f"{name} ({url})" if url else name


_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
MAX_TEXT = 2000


def full_sha(text: object) -> str:
    """``text`` as a full, lower-case commit id, or "" when it is not one."""
    value = str(text or "").strip().lower()
    return value if _SHA.fullmatch(value) else ""


def _path(text: str) -> str:
    """A project-relative directory, or EvidenceError: nothing may point outside or be respelled."""
    value = text.strip("/")
    if value and any(part in ("", ".", "..") for part in value.split("/")):
        raise EvidenceError(f"path {text[:80]!r} is not a plain project-relative path")
    return value


def _text(doc: dict, key: str) -> str:
    value = doc.get(key, "")
    if not isinstance(value, str):
        raise EvidenceError(f"{key} must be a string")
    if len(value) > MAX_TEXT:
        raise EvidenceError(f"{key} is longer than {MAX_TEXT} characters")
    return value


def parse_record(doc: object) -> Record:
    if not isinstance(doc, dict):
        raise EvidenceError("record is not a JSON object")
    if doc.get("schema") != SCHEMA:
        raise EvidenceError(f"schema {doc.get('schema')!r} is not {SCHEMA}")
    kind, status = doc.get("kind"), doc.get("status")
    if not isinstance(kind, str) or kind not in KINDS:
        raise EvidenceError(f"kind {kind!r} is not one of {', '.join(KINDS)}")
    if status not in ("pass", "fail"):
        raise EvidenceError(f"status {status!r} is not pass or fail")
    source = doc.get("source", {})
    modules = doc.get("modules", [])
    if not isinstance(source, dict) or not all(isinstance(v, str) for v in source.values()):
        raise EvidenceError("source must map names to strings")
    if not isinstance(modules, list) or not all(isinstance(m, str) for m in modules):
        raise EvidenceError("modules must be a list of paths")
    failures = doc.get("failures", [])
    if not isinstance(failures, list) or not all(isinstance(f, str) and len(f) <= MAX_TEXT for f in failures):
        raise EvidenceError("failures must be a list of short strings")
    percent = doc.get("percent")
    if percent is not None and (isinstance(percent, bool) or not isinstance(percent, (int, float))):
        raise EvidenceError("percent must be a number")
    if percent is not None and not (math.isfinite(percent) and 0.0 <= percent <= 100.0):
        raise EvidenceError("percent must be between 0 and 100")
    sha = _text(doc, "sha")
    if not full_sha(sha):
        raise EvidenceError("sha must be a full commit id")
    record = Record(
        kind=kind,
        status=status,
        module=_path(_text(doc, "module")),
        detail=_text(doc, "detail"),
        sha=full_sha(sha),
        source=dict(source),
        modules=[_path(m) for m in modules if len(m) <= MAX_TEXT],
        deployment=_text(doc, "deployment"),
        platform=_text(doc, "platform"),
        percent=None if percent is None else float(percent),
        failures=list(failures),
    )
    if kind in (DEPLOYMENT, HARDWARE):
        if not record.deployment:
            raise EvidenceError(f"a {kind} record names its deployment")
        if kind == HARDWARE and not record.platform:
            raise EvidenceError("a hardware record names its platform")
    elif not record.module:
        raise EvidenceError(f"a {kind} record names its module")
    if kind == COVERAGE and record.percent is None and status == "pass":
        raise EvidenceError("a passing coverage record carries percent")
    return record


def load(paths: Iterable[Path], problems: Optional[List[str]] = None) -> List[Record]:
    """Every record in the given files (and ``*.jsonl`` under the given directories).

    A line that is not a record is reported in ``problems`` and gives no evidence."""
    files: List[Path] = []
    for path in paths:
        files.extend(sorted(path.rglob("*.jsonl")) if path.is_dir() else [path])
    records: List[Record] = []
    for file in files:
        try:
            lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as error:
            if problems is not None:
                problems.append(f"{file}: {error}")
            continue
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                records.append(parse_record(json.loads(line)))
            except (ValueError, TypeError, RecursionError) as error:
                if problems is not None:
                    problems.append(f"{file}:{number}: {str(error)[:200]}")
    return records


def for_commit(records: Sequence[Record], sha: Optional[str], problems: Optional[List[str]] = None) -> List[Record]:
    """The records made at ``sha``.  A record of another commit says nothing about this one, and
    without a full commit id to compare with, no record is used."""
    wanted = full_sha(sha)
    kept = [r for r in records if wanted and r.sha == wanted]
    if problems is not None and len(kept) != len(records):
        which = f"of commit {wanted[:12]}" if wanted else "usable: the commit being checked is not known"
        problems.append(f"{len(records) - len(kept)} evidence record(s) are not {which}; not used")
    return kept


def owner(path: str, module: str, kind: str, is_module: Optional[Callable[[str], bool]] = None) -> bool:
    """Whether a record about directory ``path`` speaks about ``module``.

    The module's own directory always does.  A directory below it does when it is the module's
    test directory (``test/...``; not for a build or its auto-code: compiling the tests proves
    nothing about the component's sources) or, for a build or its auto-code, one of its source
    directories -- and no directory in between is a module of its own (``is_module``: one with a
    checklist; a directory that only registers an FPP model belongs to the module above)."""
    if path == module:
        return True
    if not path.startswith(module + "/"):
        return False
    below = path[len(module) + 1 :].split("/")
    if kind in (BUILD, AUTOCODE, DEPLOYMENT):
        if kind == DEPLOYMENT or "test" in below:
            return False
    elif below[0] != "test":
        return False
    if is_module is None:
        return kind not in (
            BUILD,
            AUTOCODE,
        )  # without the module list a source directory cannot be told from a nested module
    return not any(is_module("/".join([module, *below[: n + 1]])) for n in range(len(below)))


def _matching(
    records: Sequence[Record], module: str, is_module: Optional[Callable[[str], bool]] = None
) -> Dict[str, List[Record]]:
    """check id -> the records that speak about ``module``."""
    out: Dict[str, List[Record]] = {}
    hardware = [r for r in records if r.kind == HARDWARE]
    # A hardware run is of one build: same deployment, same platform, and that build did not fail.
    broken = {(r.deployment, r.platform) for r in records if r.kind == DEPLOYMENT and r.status == "fail"}
    for record in records:
        if record.kind == DEPLOYMENT:
            if not any(owner(m, module, DEPLOYMENT) for m in record.modules):
                continue
            out.setdefault("C1", []).append(record)
            pair = (record.deployment, record.platform)
            if record.status != "pass" or not record.platform or pair in broken:
                continue
            for run in hardware:
                if (run.deployment, run.platform) == pair and run not in out.get("C2", []):
                    out.setdefault("C2", []).append(run)
        elif record.kind != HARDWARE and owner(record.module, module, record.kind, is_module):
            out.setdefault(KINDS[record.kind], []).append(record)
    return out


def _line(record: Record) -> str:
    what = record.detail or record.kind
    if record.kind in (DEPLOYMENT, HARDWARE):
        on = f" on {record.platform}" if record.platform else ""
        verb = "run on hardware" if record.kind == HARDWARE else "built"
        what = f"deployment {record.deployment} {verb}{on}" + (f": {record.detail}" if record.detail else "")
    return f"{what} [{record.where()}]"


def _coverage(records: List[Record], threshold: float) -> List[Record]:
    """Coverage records judged against the threshold (the emitting job only measures)."""
    out = []
    for r in records:
        if r.percent is None or r.status == "fail":  # a failed coverage job stays a failure
            out.append(r)
            continue
        ok = r.percent >= threshold
        text = f"line coverage {r.percent:.2f}% (threshold {threshold:.2f}%)"
        if not ok:
            text = f"line coverage {r.percent:.2f}% is below the required threshold {threshold:.2f}%"
        out.append(Record(COVERAGE, "pass" if ok else "fail", r.module, text, r.sha, r.source, percent=r.percent))
    return out


def apply(
    records: Dict[str, dict],
    evidence: Sequence[Record],
    module: str,
    *,
    coverage_threshold: Optional[float] = None,
    is_module: Optional[Callable[[str], bool]] = None,
    complete: bool = False,
    expected: Sequence[str] = (),
    tests: Optional[bool] = None,
    sources: Optional[bool] = None,
) -> List[Record]:
    """Decide the build-level checks of ``module`` in ``records`` (in place) from ``evidence``.

    Returns the records used.  Per check: no record -> unchanged; any failing record -> fail; else
    pass.  A local result is never overwritten by a different CI answer: a local pass with a CI
    failure fails, and a local failure stands with the CI pass quoted beside it.  The one local
    failure CI answers is C2's "nothing recorded".  With deployment evidence present, a module no
    built deployment instantiates fails C1 only in the run-for-record (``complete``, or ``expected``
    naming the deployments it must have); until then it stays undecided.  In the run-for-record the
    builds have run, so what none of them reported is a failure, not an unrun check: C1 fails even
    when an expected deployment did not report (it is named), and D6 fails for a module with an FPP
    model no build reported auto-code for, and the unit-test checks (U1, U4, U5) fail for a module
    with unit tests or C++ sources of its own (``tests``, ``sources``) that no job reported; a
    module with neither has nothing to test and the checks do not apply.  The dependency checks
    (I1, U3) are the exception to "never overwritten": the build that reports them has the build
    cache the local run lacks, so its answer replaces the local one."""
    used: List[Record] = []
    matched = _matching(evidence, module, is_module)
    threshold = DEFAULT_COVERAGE_THRESHOLD if coverage_threshold is None else coverage_threshold
    if "U5" in matched:
        matched["U5"] = _coverage(matched["U5"], threshold)
    reported = sorted({r.deployment for r in evidence if r.kind == DEPLOYMENT and r.modules})
    missing = sorted(set(expected) - set(reported))
    record_run = bool(complete or expected)  # the builds have run: what none reported is a NO
    # One rule for the record and for a pull request: once builds report the auto-code they
    # generated, the row is that report, whatever the run that filled the checklist could see.
    # The local check alone (fpp-check) is not a YES there: the record would read it NO.
    autocode_reported = any(r.kind == AUTOCODE for r in evidence)
    built_here = any(r.kind == BUILD and r.status == "pass" for r in matched.get(KINDS[BUILD], []))
    for check_id in KINDS.values():
        found = matched.get(check_id, [])
        local = records.get(check_id)
        if local is not None and not isinstance(local, dict):
            local = None
        if not found:
            applies = local is None or not str(local.get("detail") or "").startswith("declares no")
            undecided = local is None or local.get("status") == "skip"
            failure = None
            if check_id == "C1" and record_run and (reported or expected) and applies and undecided:
                failure = (
                    f"not instantiated in any deployment CI built ({len(reported)} read: "
                    f"{', '.join(reported[:6])}{' ...' if len(reported) > 6 else ''})"
                )
                if missing:
                    failure += f"; {len(missing)} expected deployment build(s) did not report: {', '.join(missing)}"
            elif check_id == "D6" and applies and local is not None and local.get("status") in ("skip", "pass"):
                if record_run or (autocode_reported and built_here):
                    failure = "no CI build reported auto-code generated from the FPP of this directory"
                elif autocode_reported and local.get("status") == "pass":
                    # Its own build has not reported (pending, failed, or it is not built alone).
                    records[check_id] = {
                        **local,
                        "status": "skip",
                        "detail": "not done yet: no CI build of this directory has reported its auto-code",
                    }
            elif check_id in _TEST_CHECKS and record_run and undecided and tests is not None:
                if tests or sources:
                    failure = _TEST_CHECKS[check_id] + ("" if tests else " (it has C++ sources and no unit tests)")
                else:
                    name, category = _NAMES[check_id]
                    records[check_id] = {
                        "id": check_id,
                        "name": name,
                        "category": category,
                        "module": module,
                        "status": "skip",
                        "failures": [],
                        "detail": "no unit-test sources and no C++ sources of its own",
                    }
            if failure is not None:
                name, category = _NAMES[check_id]
                records[check_id] = {
                    "id": check_id,
                    "name": name,
                    "category": category,
                    "module": module,
                    "status": "fail",
                    "failures": [failure],
                    "detail": "",
                }
            continue
        used.extend(found)
        failed = [r for r in found if r.status == "fail"]
        passed = [r for r in found if r.status == "pass"]
        name, category = _NAMES[check_id]
        new = {"id": check_id, "name": name, "category": category, "module": module, "failures": [], "detail": ""}
        if check_id in _BUILD_DECIDES:
            # The build sees the dependencies FPP adds; a local run without a build cache does
            # not, so its failure is replaced.  One that had a cache keeps its failure.
            kept = []
            if (local or {}).get("status") in ("fail", "error") and _NO_BUILD_CACHE not in str(
                (local or {}).get("detail") or ""
            ):
                raw = (local or {}).get("failures")
                kept = [str(f) for f in raw] if isinstance(raw, list) and raw else ["the local check did not pass"]
            new["status"] = "fail" if failed or kept else "pass"
            new["failures"] = kept + [
                f"CI: {f} [{r.where()}]" for r in failed for f in (r.failures or [r.detail or r.kind])
            ]
            if kept and passed and not failed:
                new["failures"].append("CI disagrees and passes: " + "; ".join(_line(r) for r in passed[:MAX_QUOTED]))
            new["detail"] = "" if new["status"] == "fail" else "CI: " + "; ".join(_line(r) for r in passed[:MAX_QUOTED])
            records[check_id] = new
            continue
        local_status = (local or {}).get("status", "skip")
        raw = (local or {}).get("failures")
        local_failures = [str(f) for f in raw] if isinstance(raw, list) else []
        if local_status == "error":  # the local check crashed: that is not a pass, and it is said
            local_status, local_failures = (
                "fail",
                [f"the local check did not complete: {(local or {}).get('detail', '')}"],
            )
        no_record = bool(local_failures) and all(f.startswith(_NO_RECORD) for f in local_failures)
        if check_id == "C2" and local_status == "fail" and no_record:
            local_status, local_failures = "skip", []
        more = f" (+{len(passed) - MAX_QUOTED} more)" if len(passed) > MAX_QUOTED else ""
        quoted = "; ".join(_line(r) for r in passed[:MAX_QUOTED]) + more
        if failed or local_status == "fail":
            new["status"] = "fail"
            new["failures"] = local_failures + [f"CI: {_line(r)}" for r in failed]
            if passed and not failed:
                new["failures"].append(f"CI disagrees and passes: {quoted}")
            elif local_status == "pass" and failed:
                new["failures"].append(f"the local run disagrees and passes: {(local or {}).get('detail', '')}")
        else:
            new["status"] = "pass"
            before = str((local or {}).get("detail") or "") if local_status == "pass" else ""
            new["detail"] = "; ".join(x for x in (before, f"CI: {quoted}") if x)
        records[check_id] = new
    return used


def github_source(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Where a record written in a GitHub Actions job comes from."""
    env = dict(os.environ) if env is None else env
    source = {}
    for key, name in (("workflow", "GITHUB_WORKFLOW"), ("job", "GITHUB_JOB"), ("event", "GITHUB_EVENT_NAME")):
        if env.get(name):
            source[key] = env[name]
    if env.get("GITHUB_SERVER_URL") and env.get("GITHUB_REPOSITORY") and env.get("GITHUB_RUN_ID"):
        source["run_url"] = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    return source


def write(records: Iterable[Record], output: Path) -> int:
    """Append the records to ``output``; returns how many."""
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with output.open("a", encoding="utf-8") as fh:
        for record in records:
            fh.write(json.dumps(record.to_json(), sort_keys=True) + "\n")
            count += 1
    return count
