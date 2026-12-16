"""Whole-project static-analysis results: the clang-tidy scan, and feeding in another engine's findings.

clang-tidy is the engine every project can run.  Where CodeQL also runs, its findings for a named
list of rules (those where it is known to see more) are added to the clang-tidy results, one
result per location, each marked with the engine(s) that reported it (``properties.engines``).
"""

from __future__ import annotations

import copy
from typing import Dict, List, Sequence, Set, Tuple

BOTH, BASE_ONLY, EXTRA_ONLY = "both", "clang-tidy-only", "codeql-only"


def _location(result: dict) -> Tuple[str, int]:
    for location in result.get("locations") or []:
        phys = location.get("physicalLocation") or {}
        uri = str((phys.get("artifactLocation") or {}).get("uri") or "")
        return uri.lstrip("/"), int((phys.get("region") or {}).get("startLine") or 0)
    return "", 0


def _rule(result: dict) -> str:
    return str(result.get("ruleId") or (result.get("rule") or {}).get("id") or "")


def merge(base: dict, extra: dict, rules: Sequence[str]) -> Dict[str, Dict[str, int]]:
    """Add to ``base`` (in place) the results of ``extra`` for ``rules`` that ``base`` does not hold.

    Results are the same finding when rule, file and line agree.  Returns, per rule, how many
    findings ``both`` engines, only the base and only the extra engine reported.  Results suppressed
    in either file are left as they are and not counted."""
    wanted: Set[str] = set(rules)
    counts = {rule: {BOTH: 0, BASE_ONLY: 0, EXTRA_ONLY: 0} for rule in sorted(wanted)}
    runs = base.setdefault("runs", [])
    if not runs:
        runs.append({"tool": {"driver": {"name": "merged", "rules": []}}, "results": []})
    target = runs[0].setdefault("results", [])
    theirs: Dict[Tuple[str, str, int], dict] = {}
    for run in extra.get("runs") or []:
        for result in run.get("results") or []:
            rule = _rule(result)
            if rule in wanted and not result.get("suppressions"):
                theirs.setdefault((rule, *_location(result)), result)
    seen: Set[Tuple[str, str, int]] = set()
    for run in runs:
        for result in run.get("results") or []:
            rule = _rule(result)
            if rule not in wanted or result.get("suppressions"):
                continue
            key = (rule, *_location(result))
            engines = BOTH if key in theirs else BASE_ONLY
            result.setdefault("properties", {})["engines"] = engines
            if key not in seen:
                counts[rule][engines] += 1
                seen.add(key)
    known = {r.get("id") for r in runs[0].get("tool", {}).get("driver", {}).get("rules") or []}
    for key, result in sorted(theirs.items()):
        if key in seen:
            continue
        added = copy.deepcopy(result)
        added["ruleId"] = key[0]
        added.pop("rule", None)  # an index into the other file's rule list
        added.pop("ruleIndex", None)
        added.setdefault("properties", {})["engines"] = EXTRA_ONLY
        target.append(added)
        counts[key[0]][EXTRA_ONLY] += 1
        if key[0] not in known:
            known.add(key[0])
            driver = runs[0].setdefault("tool", {}).setdefault("driver", {})
            driver.setdefault("rules", []).append({"id": key[0], "shortDescription": {"text": key[0]}})
    return counts


def failed_units(sarif: dict) -> List[str]:
    """Project-relative paths of the translation units the scan could not analyse."""
    out = []
    for run in sarif.get("runs") or []:
        for invocation in run.get("invocations") or []:
            for note in invocation.get("toolExecutionNotifications") or []:
                if (note.get("descriptor") or {}).get("id") != "translation-unit-failed":
                    continue
                uri = (note.get("properties") or {}).get("uri")
                if not uri:  # files written before the property existed name the file first in the message
                    uri = str((note.get("message") or {}).get("text") or "").split(" ", 1)[0]
                if uri:
                    out.append(str(uri))
    return out


def markdown(sarif: dict, counts: Dict[str, Dict[str, int]]) -> str:
    """A short report of the scan for the job summary."""
    per_rule: Dict[str, int] = {}
    suppressed = 0
    for run in sarif.get("runs") or []:
        for result in run.get("results") or []:
            if result.get("suppressions"):
                suppressed += 1
            else:
                per_rule[_rule(result)] = per_rule.get(_rule(result), 0) + 1
    failed = failed_units(sarif)
    lines = ["## F Prime checklist static analysis (clang-tidy)", ""]
    lines.append(f"{sum(per_rule.values())} finding(s) in {len(per_rule)} rule(s); {suppressed} suppressed in source.")
    if failed:
        lines += [
            "",
            f"**{len(failed)} translation unit(s) were not analysed**; their components' rows stay UNCHECKED:",
        ]
        lines += [f"- `{f}`" for f in failed[:30]] + (["- ..."] if len(failed) > 30 else [])
    if per_rule:
        lines += ["", "| Rule | Findings |", "|---|---:|"]
        lines += [f"| `{rule}` | {n} |" for rule, n in sorted(per_rule.items(), key=lambda kv: (-kv[1], kv[0]))]
    if counts:
        lines += [
            "",
            "### Rules fed in from CodeQL",
            "",
            "| Rule | Both | clang-tidy only | CodeQL only |",
            "|---|---:|---:|---:|",
        ]
        lines += [f"| `{rule}` | {c[BOTH]} | {c[BASE_ONLY]} | {c[EXTRA_ONLY]} |" for rule, c in counts.items()]
    return "\n".join(lines) + "\n"
