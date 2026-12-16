"""CI evidence: what jobs that already ran say about a module, as JSON-Lines records.

A job that builds, tests or runs the code writes one record per fact (``emit_*`` below, the
``evidence`` sub-commands); ``run --evidence`` and ``summary`` read them back and decide the
build-level checks (I2, U1, U4, U5, C1, C2) from them instead of repeating the work.  A record::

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
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

SCHEMA = 1
BUILD, UNIT_TEST, LEAK, COVERAGE, DEPLOYMENT, HARDWARE = (
    "build",
    "unit-test",
    "leak",
    "coverage",
    "deployment",
    "hardware",
)
#: evidence kind -> the check it decides
KINDS = {BUILD: "I2", UNIT_TEST: "U1", LEAK: "U4", COVERAGE: "U5", DEPLOYMENT: "C1", HARDWARE: "C2"}
_NAMES = {
    "I2": ("Compiles without warnings", "implementation"),
    "U1": ("Unit-test results published", "unit-testing"),
    "U4": ("Unit tests pass a memory leak check", "unit-testing"),
    "U5": ("Sufficient code coverage", "unit-testing"),
    "C1": ("Topology instantiation and compile", "close-out"),
    "C2": ("Hardware run record", "close-out"),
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

    def to_json(self) -> dict:
        doc = {"schema": SCHEMA, "kind": self.kind, "status": self.status}
        for key in ("module", "detail", "sha", "source", "modules", "deployment", "platform"):
            if getattr(self, key):
                doc[key] = getattr(self, key)
        if self.percent is not None:
            doc["percent"] = self.percent
        return doc

    def where(self) -> str:
        """Who says so: ``workflow / job (url)``."""
        name = " / ".join(x for x in (self.source.get("workflow"), self.source.get("job")) if x) or "CI"
        url = self.source.get("run_url")
        return f"{name} ({url})" if url else name


def _text(doc: dict, key: str) -> str:
    value = doc.get(key, "")
    if not isinstance(value, str):
        raise EvidenceError(f"{key} must be a string")
    return value


def parse_record(doc: object) -> Record:
    if not isinstance(doc, dict):
        raise EvidenceError("record is not a JSON object")
    if doc.get("schema") != SCHEMA:
        raise EvidenceError(f"schema {doc.get('schema')!r} is not {SCHEMA}")
    kind, status = doc.get("kind"), doc.get("status")
    if kind not in KINDS:
        raise EvidenceError(f"kind {kind!r} is not one of {', '.join(KINDS)}")
    if status not in ("pass", "fail"):
        raise EvidenceError(f"status {status!r} is not pass or fail")
    source = doc.get("source", {})
    modules = doc.get("modules", [])
    if not isinstance(source, dict) or not all(isinstance(v, str) for v in source.values()):
        raise EvidenceError("source must map names to strings")
    if not isinstance(modules, list) or not all(isinstance(m, str) for m in modules):
        raise EvidenceError("modules must be a list of paths")
    percent = doc.get("percent")
    if percent is not None and (isinstance(percent, bool) or not isinstance(percent, (int, float))):
        raise EvidenceError("percent must be a number")
    record = Record(
        kind=kind,
        status=status,
        module=_text(doc, "module").strip("/"),
        detail=_text(doc, "detail"),
        sha=_text(doc, "sha"),
        source=dict(source),
        modules=[m.strip("/") for m in modules],
        deployment=_text(doc, "deployment"),
        platform=_text(doc, "platform"),
        percent=None if percent is None else float(percent),
    )
    if kind in (DEPLOYMENT, HARDWARE):
        if not record.deployment:
            raise EvidenceError(f"a {kind} record names its deployment")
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
            lines = file.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            if problems is not None:
                problems.append(f"{file}: {error}")
            continue
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            try:
                records.append(parse_record(json.loads(line)))
            except (ValueError, RecursionError) as error:
                if problems is not None:
                    problems.append(f"{file}:{number}: {str(error)[:200]}")
    return records


def for_commit(records: Sequence[Record], sha: Optional[str], problems: Optional[List[str]] = None) -> List[Record]:
    """The records made at ``sha``.  A record of another commit, or of none, says nothing about this one."""
    if not sha:
        return list(records)
    kept = [r for r in records if r.sha and (r.sha.startswith(sha) or sha.startswith(r.sha)) and len(r.sha) >= 7]
    if problems is not None and len(kept) != len(records):
        problems.append(f"{len(records) - len(kept)} evidence record(s) are not of commit {sha[:12]}; not used")
    return kept


def _covers(path: str, module: str) -> bool:
    return path == module or path.startswith(module + "/")


def _matching(records: Sequence[Record], module: str) -> Dict[str, List[Record]]:
    """check id -> the records that speak about ``module``."""
    out: Dict[str, List[Record]] = {}
    hardware = [r for r in records if r.kind == HARDWARE]
    for record in records:
        if record.kind == DEPLOYMENT:
            if not any(_covers(m, module) for m in record.modules):
                continue
            out.setdefault("C1", []).append(record)
            for run in hardware:
                if run.deployment == record.deployment and record.status == "pass":
                    out.setdefault("C2", []).append(run)
        elif record.kind != HARDWARE and _covers(record.module, module):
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
        if r.percent is None:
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
) -> List[Record]:
    """Decide the build-level checks of ``module`` in ``records`` (in place) from ``evidence``.

    Returns the records used.  Per check: no record -> unchanged; any failing record -> fail; else
    pass.  A local result is never overwritten by a different CI answer: a local pass with a CI
    failure fails, and a local failure stands with the CI pass quoted beside it.  The one local
    failure CI answers is C2's "nothing recorded".  With deployment evidence present, a module no
    built deployment instantiates fails C1, as it does against the built-in list."""
    used: List[Record] = []
    matched = _matching(evidence, module)
    threshold = DEFAULT_COVERAGE_THRESHOLD if coverage_threshold is None else coverage_threshold
    if "U5" in matched:
        matched["U5"] = _coverage(matched["U5"], threshold)
    deployments = sorted({r.deployment for r in evidence if r.kind == DEPLOYMENT})
    for check_id in KINDS.values():
        found = matched.get(check_id, [])
        local = records.get(check_id)
        if not found:
            if check_id == "C1" and deployments and (local is None or local.get("status") == "skip"):
                name, category = _NAMES[check_id]
                records[check_id] = {
                    "id": check_id,
                    "name": name,
                    "category": category,
                    "module": module,
                    "status": "fail",
                    "failures": [
                        f"not instantiated in any deployment CI built ({len(deployments)} read: "
                        f"{', '.join(deployments[:6])}{' ...' if len(deployments) > 6 else ''})"
                    ],
                    "detail": "",
                }
            continue
        used.extend(found)
        failed = [r for r in found if r.status == "fail"]
        passed = [r for r in found if r.status == "pass"]
        name, category = _NAMES[check_id]
        new = {"id": check_id, "name": name, "category": category, "module": module, "failures": [], "detail": ""}
        local_status = (local or {}).get("status", "skip")
        local_failures = [str(f) for f in (local or {}).get("failures") or []]
        if check_id == "C2" and local_status == "fail" and all(f.startswith(_NO_RECORD) for f in local_failures):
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
