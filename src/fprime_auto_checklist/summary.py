"""The developer summary of a pull request's checklists.

Reads the checklist JSON ``run`` wrote for each module at the pull request's commit, lays the CI
evidence that has arrived over it, and reports only what the pull request should act on:

1. rows that turned from YES to NO or NO to YES against the published checklist of the base branch
   (not for a component with no published checklist);
2. the NO rows of the components whose files the pull request changes;
3. components whose line coverage dropped by more than the threshold.

Everything read here is data: nothing from the pull request is executed, so the summary can be
built where the comment is posted.  Text taken from the inputs is neutralised before it is written.
"""

from __future__ import annotations

import copy
import json
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from . import codeql as cq
from . import evidence as ev
from .checklist import codeql_rule_ids
from .checks import check_static_analysis
from .checks.check_coverage_threshold import line_percent
from .results import BY_TOOL, NA, NO, REVIEW, UNCHECKED, YES, CodeqlEvidence, Finding, judge_all

MARKER = "<!-- fprime-checklist-summary -->"
MAX_ROWS = 60
MAX_LISTED = 20
MAX_BYTES = 60000  # GitHub refuses a comment over 65536 characters
MAX_MODULE = 200
_UNSAFE = re.compile(r"[<>|`\r\n\[\]\\*_~$!&]")
# What GitHub links by itself: #123, owner/repo#123, GH-123, a commit id, www. and scheme-less hosts.
_LINKS = re.compile(r"(#|GH-|www\.|\b[0-9a-f]{7,64}\b)", re.IGNORECASE)
_ZWSP = "\u200b"

# Rows a pull request does not report: "CI passes" is what the pull request page itself shows.
SELF_EVIDENT = frozenset({"5.5"})


def _defuse(match: "re.Match[str]") -> str:
    text = match.group(0)
    return text[0] + _ZWSP + text[1:]


def safe(text: object, limit: int = 240) -> str:
    """Input text as inert table-cell text: no markup, links, references, mentions or cell breaks."""
    out = _UNSAFE.sub(" ", str(text)[: 4 * limit])
    out = _LINKS.sub(_defuse, out).replace("@", "@" + _ZWSP).replace("://", ":" + _ZWSP + "//")
    out = " ".join(out.split())
    return out if len(out) <= limit else out[: limit - 1] + "\u2026"


def _plain_path(text: str) -> Optional[str]:
    """``text`` as a normalised project-relative path, or None when it points outside the project."""
    if not text or text.startswith("/") or len(text) > 4 * MAX_MODULE:
        return None
    path = posixpath.normpath(text)
    return None if path in (".", "..") or path.startswith("../") else path


@dataclass
class Row:
    id: str
    text: str
    status: str
    notes: List[str] = field(default_factory=list)


@dataclass
class ModuleState:
    module: str
    rows: Dict[str, Row]
    commit: str = ""


def load_documents(root: Optional[Path], name: str = "checklist.json") -> Dict[str, dict]:
    """module path -> checklist JSON, for every ``name`` under ``root`` that ``run`` wrote."""
    docs: Dict[str, dict] = {}
    if root is None or not root.is_dir():
        return docs
    for path in sorted(root.rglob(name)):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(doc, dict) and isinstance(doc.get("module"), str) and isinstance(doc.get("items"), list):
            module = doc["module"].strip("/")
            if _plain_path(module) == module and len(module) <= MAX_MODULE:
                docs[module] = doc
    return docs


def _codeql_of(doc: dict) -> CodeqlEvidence:
    raw = doc.get("codeql") if isinstance(doc.get("codeql"), dict) else {}

    def findings(key: str) -> Dict[str, List[Finding]]:
        out: Dict[str, List[Finding]] = {}
        for rule, entries in (raw.get(key) or {}).items():
            out[str(rule)] = [
                Finding(
                    str(rule),
                    str(f.get("file", "")),
                    int(f.get("line", 0) or 0),
                    str(f.get("message", "")),
                    f.get("reason"),
                    str(f.get("severity") or "medium"),
                )
                for f in entries
                if isinstance(f, dict)
            ]
        return out

    return CodeqlEvidence(
        ran=bool(raw.get("ran")),
        reason=str(raw.get("reason", "")),
        tool=str(raw.get("tool", "CodeQL")),
        findings=findings("findings"),
        rules_run=[str(r) for r in raw.get("rules_run") or []],
        autocode_findings=int(raw.get("autocode_findings", 0) or 0),
        suppressed=findings("suppressed"),
        not_applicable=str(raw.get("not_applicable") or ""),
        unbuilt=bool(raw.get("unbuilt") or raw.get("not_applicable")),
        incomplete=bool(raw.get("incomplete")),
    )


def state_of(doc: dict) -> ModuleState:
    """The rows as recorded in a checklist JSON."""
    rows = {}
    for item in doc.get("items") or []:
        if isinstance(item, dict) and "id" in item:
            notes = [str(n) for n in item["notes"]] if isinstance(item.get("notes"), list) else []
            # A status is one of the tool's words; anything else in an input file is not a decision.
            status = item.get("status") if item.get("status") in (YES, NO, NA, REVIEW, UNCHECKED) else UNCHECKED
            rows[str(item["id"])] = Row(str(item["id"]), str(item.get("text", "")), status, notes)
    return ModuleState(str(doc.get("module", "")).strip("/"), rows, str(doc.get("commit") or ""))


def overlay(
    doc: dict,
    evidence: Sequence[ev.Record],
    sarif: Optional[dict] = None,
    *,
    coverage_threshold: Optional[float] = None,
    is_module: Optional[Callable[[str], bool]] = None,
    fallback_sha: str = "",
) -> ModuleState:
    """The module's rows with the CI evidence laid over the recorded checks.

    Only rows the tool decided are re-judged; a row a reviewer decided or overrode stays as
    recorded."""
    state = state_of(doc)
    records = copy.deepcopy(doc.get("checks")) if isinstance(doc.get("checks"), dict) else {}
    records = {k: v for k, v in records.items() if isinstance(v, dict)}
    # Evidence of another commit than the one the checklist was filled at says nothing about it.
    evidence = ev.for_commit(evidence, state.commit or fallback_sha)
    ev.apply(records, evidence, state.module, coverage_threshold=coverage_threshold, is_module=is_module)
    if sarif is not None:
        # The scan of this commit decides the static-analysis check too: the run that filled the
        # checklist may have read one platform's scan, the record reads them all.
        # It can add findings to what that run saw; a failure that run recorded stands.
        failures, detail = check_static_analysis.judge([sarif], state.module)
        local = records.get("I4") if isinstance(records.get("I4"), dict) else None
        if failures or local is None or local.get("status") not in ("fail", "error"):
            records["I4"] = {
                **(local or {"id": "I4", "name": "Passes static analysis", "category": "implementation"}),
                "status": "fail" if failures else "pass",
                "failures": failures,
                "detail": detail,
            }
        codeql = cq.scope_findings(sarif, state.module, codeql_rule_ids(), tool="clang-tidy")
        if codeql.unbuilt:  # why the module has no unit is the checklist run's finding: it saw the sources
            codeql.not_applicable = _codeql_of(doc).not_applicable
    else:
        codeql = _codeql_of(doc)
    recorded = {str(i.get("id")): i for i in doc.get("items") or [] if isinstance(i, dict)}
    for verdict in judge_all(records, codeql):
        item = recorded.get(verdict.item.id)
        if item is None or item.get("kind", BY_TOOL) != BY_TOOL or item.get("decision"):
            continue
        state.rows[verdict.item.id] = Row(verdict.item.id, verdict.item.text, verdict.status, list(verdict.notes))
    return state


def baseline_coverage(root: Optional[Path], module: str, subdirectory: str = "coverage") -> Optional[float]:
    if root is None or _plain_path(module) != module:
        return None
    try:
        return line_percent(json.loads((root / module / subdirectory / "summary.json").read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return None


def touched_modules(changed: Iterable[str], modules: Iterable[str]) -> List[str]:
    """The modules that own a changed file (the deepest module directory holding it)."""
    known = sorted(modules, key=len, reverse=True)
    out = set()
    for line in changed:
        path = _plain_path(line.strip())
        if path is None:
            continue
        for module in known:
            if path.startswith(module + "/"):
                out.add(module)
                break
    return sorted(out)


def _builds_nothing(path: str) -> bool:
    """A changed file outside every module that no build reads."""
    name = posixpath.basename(path)
    if path.startswith((".github/", "docs/")) or name.startswith(".") or name.startswith("LICENSE"):
        return True
    return name != "CMakeLists.txt" and name.endswith((".md", ".rst", ".txt"))


def reach(touched: Sequence[str], changed: Iterable[str], modules: Iterable[str], evidence: Sequence[ev.Record]) -> set:
    """The modules whose rows the changed files can change: the modules that own one, and every
    module built with one of those (the dependency records name what each links, transitively;
    a unit-test record names what its tests link).  A module the records name no dependency for
    is reached when a build or test of it failed: what it uses is not known, so the change cannot
    be ruled out.  A changed build file no module owns (cmake/, a top-level CMakeLists.txt)
    reaches every module; documentation and CI configuration reach none."""
    modules = set(modules)
    by_depth = sorted(modules, key=len, reverse=True)

    def owning(path: str) -> Optional[str]:
        return next((m for m in by_depth if path == m or path.startswith(m + "/")), None)

    for line in changed:
        path = _plain_path(line.strip())
        if path is not None and owning(path) is None and not _builds_nothing(path):
            return modules
    uses: Dict[str, set] = {}
    failed = set()
    for record in evidence:
        module = owning(record.module)
        if module is None:
            continue
        if record.kind in (ev.DEPENDENCIES, ev.UT_DEPENDENCIES):
            uses.setdefault(module, set()).update(filter(None, map(owning, record.modules)))
        elif record.kind in (ev.BUILD, ev.UNIT_TEST, ev.LEAK) and record.status == "fail":
            failed.add(module)
    within = set(touched) | {m for m in failed if not uses.get(m)}
    grew = True
    while grew:
        more = {m for m, used in uses.items() if m not in within and used & within}
        grew = bool(more)
        within |= more
    return within


def _why(row: Row) -> str:
    return safe("; ".join(row.notes[:2]) or "no note")


def _listed(modules: Sequence[str]) -> str:
    more = f" and {len(modules) - MAX_LISTED} more" if len(modules) > MAX_LISTED else ""
    return ", ".join(f"`{safe(m)}`" for m in modules[:MAX_LISTED]) + more


def _table(header: Sequence[str], rows: List[Sequence[str]]) -> List[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(r) + " |" for r in rows[:MAX_ROWS]]
    if len(rows) > MAX_ROWS:
        lines.append(f"\n{len(rows) - MAX_ROWS} more row(s) not shown.")
    return lines


def build(
    current: Dict[str, dict],
    baseline: Dict[str, dict],
    evidence: Sequence[ev.Record],
    changed_files: Sequence[str],
    *,
    sarif: Optional[dict] = None,
    baseline_root: Optional[Path] = None,
    coverage_drop: float = 1.0,
    coverage_threshold: Optional[float] = None,
    base_ref: str = "",
    sha: str = "",
    problems: Sequence[str] = (),
) -> Tuple[str, dict]:
    """(the Markdown summary, the same facts as a dict)."""
    problems = list(problems)
    states: Dict[str, ModuleState] = {}
    for m, doc in current.items():
        try:
            states[m] = overlay(
                doc,
                evidence,
                sarif,
                coverage_threshold=coverage_threshold,
                is_module=lambda p: p in current,
                fallback_sha=sha,
            )
            states[m].commit = states[m].commit or sha
        except (TypeError, ValueError, AttributeError, KeyError, RecursionError) as error:
            problems.append(f"checklist of {m} not read: {type(error).__name__}")
    touched = touched_modules(changed_files, states)
    within = reach(touched, changed_files, states, ev.for_commit(evidence, sha) if sha else evidence)
    changed_rows, unrelated_rows, no_rows, drops, new = [], [], [], [], []
    for module, state in sorted(states.items()):
        base = state_of(baseline[module]) if module in baseline else None
        if base is None:
            new.append(module)
        for row_id, row in state.rows.items():
            if row_id in SELF_EVIDENT:
                continue
            before = base.rows.get(row_id) if base is not None else None
            # Any row that stops being YES is a loss, whatever it became; a gain is NO turning YES.
            turned = before is not None and before.status != row.status
            turned = turned and (before.status == YES or (before.status == NO and row.status == YES))
            if turned:
                # A row of a module the changed files cannot reach did not turn because of them.
                (changed_rows if module in within else unrelated_rows).append((module, row, before.status))
            elif row.status == NO and module in touched:
                no_rows.append((module, row))
        if base is not None:
            for row_id, before in base.rows.items():
                if before.status == YES and row_id not in state.rows and row_id not in SELF_EVIDENT:
                    gone = (module, Row(row_id, before.text, "missing", ["row is no longer filled"]), YES)
                    (changed_rows if module in within else unrelated_rows).append(gone)
    measured: Dict[str, float] = {}
    for record in evidence:
        if record.kind != ev.COVERAGE or record.percent is None:
            continue
        # The component a record speaks about, as when the rows are decided; the lowest figure counts.
        for module, state in states.items():
            if record.sha == state.commit and ev.owner(record.module, module, ev.COVERAGE, lambda p: p in current):
                measured[module] = min(measured.get(module, record.percent), record.percent)
    lost = []
    for module in sorted(states):
        before = baseline_coverage(baseline_root, module)
        if before is None:
            continue
        if module not in measured:
            if any(r.kind == ev.COVERAGE for r in evidence) and module in touched:
                lost.append(module)
        elif before - measured[module] > coverage_drop and module in within:
            drops.append((module, before, measured[module]))

    commits = {ev.full_sha(state.commit) for state in states.values()}
    unused = [r for r in evidence if r.sha not in commits]
    if unused:
        problems.append(f"{len(unused)} evidence record(s) are not of the commit the checklists were filled at")
    evidence = [r for r in evidence if r.sha in commits]
    kinds = sorted({r.kind for r in evidence})
    waiting = [k for k in ev.KINDS if k not in kinds]
    lines = [MARKER, "## Component checklist summary", ""]
    where = f" of `{safe(base_ref)}`" if base_ref else ""
    lines.append(
        f"{len(states)} checklist(s) read; {len(touched)} component(s) changed by this pull request"
        f"{'' if len(within) <= len(touched) else f', {len(within) - len(touched)} more built with them'}. "
        f"Rows are compared with the published checklists{where}, for those components only."
    )
    read = ", ".join(kinds) if kinds else "none yet"
    lines.append(f"CI evidence read: {read}; static analysis: {'read' if sarif is not None else 'not yet'}.")
    if waiting:
        lines.append(f"Not reported by this pull request's CI (rows that need it are UNCHECKED): {', '.join(waiting)}.")
    lines += ["", "### Rows this pull request changes", ""]
    if changed_rows:
        lines += _table(
            ("Component", "Row", "Was", "Now", "Item", "Why"),
            [
                (f"`{safe(m)}`", safe(r.id), safe(was, 20), safe(r.status, 20), safe(r.text, 100), _why(r))
                for m, r, was in changed_rows
            ],
        )
    else:
        lines.append("No row stopped being YES, and no NO row turned YES.")
    lines += ["", "### NO rows in the components this pull request changes", ""]
    if no_rows:
        lines += _table(
            ("Component", "Row", "Item", "Why"),
            [(f"`{safe(m)}`", safe(r.id), safe(r.text, 100), _why(r)) for m, r in no_rows],
        )
    elif touched:
        lines.append("None.")
    else:
        lines.append("This pull request changes no component that has a checklist.")
    lines += ["", f"### Coverage drops of more than {coverage_drop:g} point(s)", ""]
    if drops:
        lines += _table(
            ("Component", "Base", "This pull request", "Change"),
            [(f"`{safe(m)}`", f"{b:.1f}%", f"{p:.1f}%", f"{p - b:+.1f}") for m, b, p in drops],
        )
    elif measured:
        lines.append("None.")
    else:
        lines.append("Coverage has not been reported yet.")
    if lost:
        lines += ["", "Coverage is published for the base but was not measured here: " + _listed(lost) + "."]
    fresh = [m for m in new if m in touched]
    if fresh:
        lines += ["", "No published checklist yet (rows not compared): " + _listed(fresh) + "."]
    if problems:
        lines += ["", "<details><summary>Inputs not used</summary>", ""]
        lines += [f"- {safe(p)}" for p in list(problems)[:20]] + ["", "</details>"]
    facts = {
        "modules": len(states),
        "touched": touched,
        "changed_rows": [{"module": m, "id": r.id, "was": was, "now": r.status} for m, r, was in changed_rows],
        "unrelated_rows": [{"module": m, "id": r.id, "was": was, "now": r.status} for m, r, was in unrelated_rows],
        "no_rows": [{"module": m, "id": r.id} for m, r in no_rows],
        "coverage_drops": [{"module": m, "base": b, "now": p} for m, b, p in drops],
        "evidence_kinds": kinds,
    }
    text = "\n".join(lines) + "\n"
    if len(text.encode("utf-8")) > MAX_BYTES:
        text = text.encode("utf-8")[:MAX_BYTES].decode("utf-8", errors="ignore").rsplit("\n", 1)[0]
        text += "\n\nSummary cut short: it was too long to post.\n"
    return text, facts
