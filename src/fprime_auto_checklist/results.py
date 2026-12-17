"""Turn raw evidence (check records, CodeQL findings) into checklist verdicts."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .checklist import ITEMS, REVIEW_RULES, Evidence, Item

YES, NO, NA, REVIEW, UNCHECKED = "YES", "NO", "N/A", "REVIEW", "UNCHECKED"

STATUS_LABELS = {
    YES: "\U0001f7e2 YES",
    NO: "\U0001f7e0 NO",
    NA: "\u26aa N/A",
    REVIEW: "\U0001f535 REVIEW",
    UNCHECKED: "\u26ab UNCHECKED",
}

#: A check that skipped for one of these reasons found nothing to check in the
#: model, so the item does not apply.  Any other skip reason (tool missing,
#: no token, ...) means the check did not run.
_NOT_APPLICABLE = re.compile(
    r"^no (commands|data product|state machines|typed|C\+\+ sources|unit-test sources|dictionary)"
    r"|declares? no|managed by framework",
    re.IGNORECASE,
)
#: A check that skipped because the inputs the item asks about are missing
#: altogether ("do requirements exist" with no requirements) has failed.
_SKIP_IS_FAILURE = re.compile(r"^no requirements found", re.IGNORECASE)

MAX_NOTES = 6


@dataclass
class Finding:
    rule: str
    file: str
    line: int
    message: str

    #: Reason given by the in-source suppression; None for a standing finding.
    reason: Optional[str] = None

    #: error | medium | low: the SARIF level of the result (a clang-tidy check carries the
    #: ``@problem.severity`` of the CodeQL query it mirrors): error, warning, note.
    severity: str = "medium"

    def __str__(self) -> str:
        return f"{self.file}:{self.line} {self.message}"


def severity_of(level: str) -> str:
    """A SARIF level as the severity the grade pages use; an unknown level is medium."""
    return {"error": "error", "warning": "medium", "note": "low", "none": "low"}.get(str(level or "").lower(), "medium")


@dataclass
class CodeqlEvidence:
    """Module-scoped static-analysis results (CodeQL or the clang-tidy swap-in); ``ran`` is False when skipped."""

    ran: bool
    reason: str = ""
    tool: str = "CodeQL"
    findings: Dict[str, List[Finding]] = field(default_factory=dict)
    rules_run: List[str] = field(default_factory=list)
    autocode_findings: int = 0
    #: Findings suppressed in source (NOLINTNEXTLINE with a reason), per rule; never counted as findings.
    suppressed: Dict[str, List[Finding]] = field(default_factory=dict)
    #: Why the analysis does not apply to the module at all (its rows are then N/A), or empty.
    not_applicable: str = ""
    #: The scan ran and the build it read holds no translation unit of the module.
    unbuilt: bool = False
    #: The scan ran and a translation unit of the module could not be analysed.
    incomplete: bool = False


#: Who decided a row: the tool, a reviewer (a row the tool left at REVIEW), or a reviewer overriding the tool.
BY_TOOL, BY_REVIEW, OVERRIDE = "tool", "review", "override"
STAMP_SUFFIX = {BY_TOOL: "", BY_REVIEW: " by review", OVERRIDE: " overridden by reviewer"}


@dataclass
class Verdict:
    item: Item
    status: str
    notes: List[str]
    #: Commit the row was decided at (the run's commit for tool rows, the reviewer's checklist commit otherwise).
    commit: Optional[str] = None
    kind: str = BY_TOOL


def _check_outcome(ev: Evidence, records: Dict[str, dict]) -> tuple:
    record = records.get(ev.ref)
    if record is None:
        return UNCHECKED, [f"{ev.ref}: check not run"]
    status = record.get("status")
    if status == "pass":
        return YES, [f"{ev.ref} pass" + (f" ({record['detail']})" if record.get("detail") else "")]
    if status == "skip":
        reason = str(record.get("detail") or "skipped")
        if _SKIP_IS_FAILURE.search(reason):
            return NO, [f"{ev.ref}: {reason}"]
        if not reason.startswith("not done yet:") and _NOT_APPLICABLE.search(reason):
            return NA, [f"{ev.ref}: {reason}"]
        return UNCHECKED, [f"{ev.ref} not run: {reason}"]
    if status == "review":
        rule = str(record.get("review_rule") or "")
        return REVIEW, [f"{rule}: {REVIEW_RULES[rule]}", f"{ev.ref}: {record.get('detail')}"]
    if status != "fail":  # a status this function does not know is never a YES or a NO
        return UNCHECKED, [f"{ev.ref}: status {status!r} not understood"]
    failures = [str(f) for f in record.get("failures") or []]
    if ev.pattern:
        rx = re.compile(ev.pattern, re.IGNORECASE)
        failures = [f for f in failures if rx.search(f)]
        if not failures:
            return YES, [f"{ev.ref} pass (no failures concern this item)"]
    return NO, [f"{ev.ref}: {f}" for f in failures]


def _codeql_outcome(ev: Evidence, codeql: CodeqlEvidence) -> tuple:
    if not codeql.ran and codeql.not_applicable:
        return NA, [f"{codeql.tool} `{ev.ref}`: {codeql.not_applicable}"]
    if not codeql.ran:
        return UNCHECKED, [f"{codeql.tool} `{ev.ref}` not run: {codeql.reason}"]
    if ev.ref not in codeql.rules_run:
        return UNCHECKED, [f"{codeql.tool} `{ev.ref}` was not part of the analysis"]
    findings = codeql.findings.get(ev.ref, [])
    # The suppression note comes first so that trimming a long finding list never drops it.
    hidden = suppression_note(ev.ref, codeql.suppressed.get(ev.ref, []))
    if findings:
        return NO, hidden + [f"`{ev.ref}` {f}" for f in findings]
    return YES, hidden + [f"`{ev.ref}` 0 findings"]


def suppression_note(rule: str, suppressed: List[Finding]) -> List[str]:
    """One note listing every finding of ``rule`` suppressed in source, with its reason."""
    if not suppressed:
        return []
    listed = "; ".join(f"{f.file}:{f.line} ({f.reason})" for f in suppressed)
    return [f"`{rule}` {len(suppressed)} suppressed in source: {listed}"]


def _combine(outcomes: List[str]) -> str:
    if NO in outcomes:
        return NO
    if UNCHECKED in outcomes:
        return UNCHECKED
    if REVIEW in outcomes:
        return REVIEW
    if outcomes and all(o == NA for o in outcomes):
        return NA
    return YES


def judge_item(item: Item, records: Dict[str, dict], codeql: CodeqlEvidence) -> Verdict:
    outcomes: List[str] = []
    notes: List[str] = []
    for ev in item.evidence:
        if ev.kind == "check":
            status, ev_notes = _check_outcome(ev, records)
            if ev.ref == "I4" and status == YES and (codeql.unbuilt or codeql.incomplete):
                # No finding in a module the scan did not read, or not all of, is not a pass.
                status, ev_notes = _codeql_outcome(ev, codeql)
        elif ev.kind == "codeql":
            status, ev_notes = _codeql_outcome(ev, codeql)
        elif ev.kind == "human":
            # The hardware run is attested by its record; the record check (C2)
            # decides YES/NO, this evidence only adds the instruction when missing.
            status, ev_notes = REVIEW, [f"Human: {REVIEW_RULES[ev.ref]}"]
        else:
            status, ev_notes = REVIEW, [f"{ev.ref}: {REVIEW_RULES[ev.ref]}"]
        outcomes.append(status)
        notes.extend(ev_notes)
    status = _combine(outcomes)
    if any(ev.kind == "human" for ev in item.evidence):
        tool_outcomes = [o for ev, o in zip(item.evidence, outcomes, strict=True) if ev.kind != "human"]
        tool_status = _combine(tool_outcomes)
        if tool_status == YES:
            status = YES
            notes = [n for n in notes if not n.startswith("Human:")]
            notes.append("Attested by the hardware run checked by C2 (a record, or a CI deployment run on hardware).")
        else:
            status = REVIEW if tool_status in (UNCHECKED, NA) else NO
    return Verdict(item, status, _trim(notes))


def _trim(notes: List[str]) -> List[str]:
    if len(notes) <= MAX_NOTES:
        return notes
    return notes[:MAX_NOTES] + [f"... {len(notes) - MAX_NOTES} more"]


def judge_all(records: Dict[str, dict], codeql: CodeqlEvidence) -> List[Verdict]:
    return [judge_item(item, records, codeql) for item in ITEMS]


def summarize(verdicts: List[Verdict]) -> Dict[str, int]:
    counts = {s: 0 for s in (YES, NO, NA, REVIEW, UNCHECKED)}
    for v in verdicts:
        counts[v.status] += 1
    return counts


def status_cell(v: Verdict, commit: Optional[str] = None) -> str:
    """The Status cell: ``<label> @<sha12>[ by review| overridden by reviewer]`` — the row's decision record."""
    at = (v.commit or commit or "")[:12]
    return STATUS_LABELS[v.status] + (f" @{at}" if at else "") + STAMP_SUFFIX.get(v.kind, "")


def verdicts_to_json(verdicts: List[Verdict]) -> List[dict]:
    return [
        {
            "id": v.item.id,
            "section": v.item.section,
            "text": v.item.text,
            "status": v.status,
            "notes": v.notes,
            "commit": v.commit,
            "kind": v.kind,
        }
        for v in verdicts
    ]


def get_item(item_id: str) -> Optional[Item]:
    return next((i for i in ITEMS if i.id == item_id), None)
