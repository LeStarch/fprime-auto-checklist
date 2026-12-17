"""Whole-project static-analysis results: the clang-tidy scan, and feeding in another engine's findings.

clang-tidy is the engine every project can run.  Where CodeQL also runs, its findings for a named
list of rules (those where it is known to see more) are added to the clang-tidy results, one
result per location, each marked with the engine(s) that reported it (``properties.engines``).
"""

from __future__ import annotations

import copy
import posixpath
import re
from typing import Dict, List, Optional, Sequence, Set, Tuple

BOTH, BASE_ONLY, EXTRA_ONLY = "both", "clang-tidy-only", "codeql-only"


MAX_REPORT_ROWS = 100


def well_formed(sarif: object) -> dict:
    """``sarif`` if it has the shape the readers rely on, else ValueError (the file is then not used)."""
    if not isinstance(sarif, dict) or not isinstance(sarif.get("runs", []), list):
        raise ValueError("not a SARIF document")
    for run in sarif.get("runs", []):
        if not isinstance(run, dict) or not isinstance(run.get("results") or [], list):
            raise ValueError("SARIF run is malformed")
        tool = run.get("tool") or {}
        if not isinstance(tool, dict) or not isinstance(tool.get("driver") or {}, dict):
            raise ValueError("SARIF tool is malformed")
        for component in [tool.get("driver") or {}, *(tool.get("extensions") or [])]:
            rules = component.get("rules") or [] if isinstance(component, dict) else None
            if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
                raise ValueError("SARIF rule list is malformed")
        for result in run.get("results") or []:
            if not isinstance(result, dict) or not isinstance(result.get("locations") or [], list):
                raise ValueError("SARIF result is malformed")
            if not isinstance(result.get("message") or {}, dict):
                raise ValueError("SARIF message is malformed")
            if not isinstance(result.get("suppressions") or [], list):
                raise ValueError("SARIF suppressions are malformed")
            for location in result.get("locations") or []:
                phys = location.get("physicalLocation") or {} if isinstance(location, dict) else None
                if not isinstance(phys, dict):
                    raise ValueError("SARIF location is malformed")
                artifact, region = phys.get("artifactLocation") or {}, phys.get("region") or {}
                if not isinstance(artifact, dict) or not isinstance(region, dict):
                    raise ValueError("SARIF location is malformed")
                if not isinstance(artifact.get("uri") or "", str):
                    raise ValueError("SARIF uri is malformed")
                line = region.get("startLine") or 0
                if isinstance(line, bool) or not isinstance(line, int):
                    raise ValueError("SARIF startLine is malformed")
        for invocation in run.get("invocations") or []:
            if not isinstance(invocation, dict):
                raise ValueError("SARIF invocation is malformed")
    return sarif


def _roots(run: dict) -> List[str]:
    """The checkout directories a run's absolute URIs start with."""
    out = []
    for base in (run.get("originalUriBaseIds") or {}).values():
        uri = str((base or {}).get("uri") or "") if isinstance(base, dict) else ""
        if uri.startswith("file://"):
            out.append(uri[len("file://") :].strip("/") + "/")
    return out


def _uri(uri: str, roots: Sequence[str] = ()) -> str:
    """A project-relative path for ``uri`` however the engine spelled it."""
    path = uri[len("file://") :] if uri.startswith("file://") else uri
    path = posixpath.normpath(path.lstrip("/")) if path else ""
    for root in roots:
        if root.strip("/") and path.startswith(root):
            return path[len(root) :]
    return "" if path == "." else path


def _location(result: dict, roots: Sequence[str] = ()) -> Tuple[str, int, int]:
    for location in result.get("locations") or []:
        phys = location.get("physicalLocation") or {}
        region = phys.get("region") or {}
        uri = str((phys.get("artifactLocation") or {}).get("uri") or "")
        return _uri(uri, roots), int(region.get("startLine") or 0), int(region.get("startColumn") or 0)
    return "", 0, 0


def _rule(result: dict, run: Optional[dict] = None) -> str:
    """The rule id of a result, resolving an index into the run's rule tables when that is all it has."""
    rule = result.get("rule") if isinstance(result.get("rule"), dict) else {}
    named = result.get("ruleId") or rule.get("id")
    if named or run is None:
        return str(named or "")
    tool = run.get("tool") or {}
    table = (tool.get("driver") or {}).get("rules") or []
    component = (rule.get("toolComponent") or {}).get("index")
    extensions = tool.get("extensions") or []
    if isinstance(component, int) and 0 <= component < len(extensions):
        table = extensions[component].get("rules") or []
    index = result.get("ruleIndex", rule.get("index"))
    if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(table):
        return str(table[index].get("id") or "")
    return ""


def _is_finding(result: dict) -> bool:
    """Not suppressed, and a finding: not a pass, a note of absence, or a fixed result."""
    if result.get("suppressions") or result.get("baselineState") == "absent":
        return False
    return result.get("kind", "fail") in ("fail", "open", "review") and result.get("level") != "none"


def merge(base: dict, extra: dict, rules: Sequence[str]) -> Dict[str, Dict[str, int]]:
    """Add to ``base`` (in place) the results of ``extra`` for ``rules`` that ``base`` does not hold.

    Results are the same finding when rule, file and line agree; several findings of the extra
    engine on one line are all kept unless the base reports that line.  Returns, per rule, how many
    lines ``both`` engines, only the base and only the extra engine reported.  A result suppressed
    in the base (a reason is recorded in source) is not re-opened by the extra engine; results
    suppressed in the extra file are not added.  Merging the same file twice changes nothing."""
    well_formed(base)
    well_formed(extra)
    wanted: Set[str] = set(rules)
    counts = {rule: {BOTH: 0, BASE_ONLY: 0, EXTRA_ONLY: 0} for rule in sorted(wanted)}
    runs = base.setdefault("runs", [])
    if not runs:
        runs.append({"tool": {"driver": {"name": "merged", "rules": []}}, "results": []})
    target = runs[0].setdefault("results", [])
    Key = Tuple[str, str, int]
    theirs: Dict[Key, Dict[Tuple[int, str], dict]] = {}
    for run in extra.get("runs") or []:
        roots = _roots(run)
        for result in run.get("results") or []:
            rule = _rule(result, run)
            if rule in wanted and _is_finding(result):
                uri, line, column = _location(result, roots)
                text = str((result.get("message") or {}).get("text") or "")
                theirs.setdefault((rule, uri, line), {}).setdefault((column, text), result)
    seen: Set[Key] = set()
    settled: Set[Key] = set()  # reported by the base, open or suppressed with a reason
    for run in runs:
        roots = _roots(run)
        for result in list(run.get("results") or []):
            rule = _rule(result, run)
            if rule not in wanted:
                continue
            key = (rule, *_location(result, roots)[:2])
            if (result.get("properties") or {}).get("engines") == EXTRA_ONLY:
                run["results"].remove(result)  # fed in by an earlier merge: decided again below
                continue
            settled.add(key)
            if result.get("suppressions"):
                continue
            engines = BOTH if key in theirs else BASE_ONLY
            result.setdefault("properties", {})["engines"] = engines
            if key not in seen:
                counts[rule][engines] += 1
                seen.add(key)
    driver = runs[0].setdefault("tool", {}).setdefault("driver", {})
    known = {r.get("id") for r in driver.get("rules") or []}
    for key, results in sorted(theirs.items()):
        if key in settled:
            continue
        counts[key[0]][EXTRA_ONLY] += 1
        for _, result in sorted(results.items()):
            added = copy.deepcopy(result)
            added["ruleId"] = key[0]
            added.pop("rule", None)  # an index into the other file's rule list
            added.pop("ruleIndex", None)
            for location in added.get("locations") or []:
                artifact = (location.get("physicalLocation") or {}).get("artifactLocation")
                if artifact:
                    artifact.pop("uriBaseId", None)
                    artifact.pop("index", None)
                    artifact["uri"] = key[1]
            added.setdefault("properties", {})["engines"] = EXTRA_ONLY
            target.append(added)
        if key[0] not in known:
            known.add(key[0])
            driver.setdefault("rules", []).append({"id": key[0], "shortDescription": {"text": key[0]}})
    return counts


def union(scans: Sequence[dict]) -> dict:
    """One SARIF document holding the runs of all ``scans`` (the same checkout scanned on several
    platforms).  A finding of any scan is kept; one a previous scan already holds (same rule, file
    and line, and if suppressed the same check) is dropped.  Each run keeps its own record of what it
    analysed and what it could not, so the readers see every scan's coverage: what one platform does
    not build is covered by the scan that builds it, and a unit that failed in any scan stays failed."""
    out: dict = {}
    seen: Set[Tuple[str, str, int, str]] = set()
    for scan in scans:
        scan = copy.deepcopy(well_formed(scan))
        if not any(
            isinstance((run.get("properties") or {}).get("analysedUnits"), list) for run in scan.get("runs") or []
        ):
            # Joined as it is, it would read as a platform with nothing to report.
            raise ValueError("a scan does not say what it analysed")
        if not out:
            out = {k: v for k, v in scan.items() if k != "runs"}
            out["runs"] = []
        out["runs"].extend(scan.get("runs") or [])
    if out:
        # First, so that a report dropped here is not the one kept for its line.
        _drop_suppressions_used_elsewhere(out["runs"])
        for run in out["runs"]:
            roots = _roots(run)
            kept, here = [], set()
            for result in run.get("results") or []:
                locations = result.get("locations") if isinstance(result, dict) else None
                physical = (locations[0].get("physicalLocation") or {}) if locations else {}
                raw = str((physical.get("artifactLocation") or {}).get("uri") or "")
                uri = _uri(raw, roots)
                line = (physical.get("region") or {}).get("startLine") or 0
                # A suppressed result stands only for one suppressed for the same check: it does not hide an
                # open one, and each check records the use of a suppression.
                check = ""
                if isinstance(result, dict) and result.get("suppressions"):
                    properties = result.get("properties")
                    check = "suppressed:" + str(
                        (properties if isinstance(properties, dict) else {}).get("clangTidyCheck")
                    )
                key = (_rule(result, run), uri, line if isinstance(line, int) else 0, check)
                # Only a result written as the readers count it (rule named, path as scanned) stands for another.
                plain = isinstance(result, dict) and bool(result.get("ruleId")) and bool(uri) and raw == uri
                if plain and key in seen:
                    continue
                if plain:
                    here.add(key)
                kept.append(result)
            seen |= here
            run["results"] = kept
    return out or {"version": "2.1.0", "runs": []}


_UNUSED_SUPPRESSION_RULE = "cpp/fprime/suppression-format"
# The report of clang_tidy.apply_suppressions for a suppression nothing needed; group 1 is the check it names.
_UNUSED_SUPPRESSION = re.compile(r"Unused suppression: NOLINTNEXTLINE\(([^()]+)\) ")


def _drop_suppressions_used_elsewhere(runs: List[dict]) -> None:
    """A suppression one platform needs is reported unused by a platform with no finding there:
    drop that report where another scan holds a result of the named check, suppressed, on the line
    below it."""

    def place(result: dict) -> Tuple[str, int]:
        locations = result.get("locations") or [{}]
        physical = (locations[0] if isinstance(locations[0], dict) else {}).get("physicalLocation") or {}
        line = (physical.get("region") or {}).get("startLine")
        return str((physical.get("artifactLocation") or {}).get("uri") or ""), line if isinstance(line, int) else 0

    used: Dict[Tuple[str, int, str], Set[int]] = {}
    for index, run in enumerate(runs):
        for result in run.get("results") or []:
            if isinstance(result, dict) and result.get("suppressions"):
                check = str((result.get("properties") or {}).get("clangTidyCheck") or "")
                if check:
                    used.setdefault((*place(result), check), set()).add(index)

    def used_elsewhere(result: object, index: int) -> bool:
        if not isinstance(result, dict) or result.get("ruleId") != _UNUSED_SUPPRESSION_RULE:
            return False
        named = _UNUSED_SUPPRESSION.match(str((result.get("message") or {}).get("text") or ""))
        if not named:
            return False
        uri, line = place(result)
        return bool(used.get((uri, line + 1, named.group(1)), set()) - {index})

    for index, run in enumerate(runs):
        run["results"] = [r for r in run.get("results") or [] if not used_elsewhere(r, index)]


def failed_units(sarif: dict) -> List[str]:
    """Project-relative paths of the translation units the scan could not analyse."""
    out = []
    for run in sarif.get("runs") or []:
        for invocation in run.get("invocations") or []:
            for note in invocation.get("toolExecutionNotifications") or []:
                if not isinstance(note, dict) or not isinstance(note.get("descriptor") or {}, dict):
                    continue
                if (note.get("descriptor") or {}).get("id") != "translation-unit-failed":
                    continue
                properties, message = note.get("properties"), note.get("message")
                uri = properties.get("uri") if isinstance(properties, dict) else None
                if not uri and isinstance(message, dict):  # older files name the file first in the message
                    uri = str(message.get("text") or "").split(" ", 1)[0]
                if uri:
                    out.append(str(uri))
    return out


def _code(text: object, limit: int = 160) -> str:
    """Input text as an inert code span: nothing in it is markup, a link, a mention or a cell break."""
    plain = "".join(c if c.isalnum() or c in " ._-/+:=,()#" else "?" for c in str(text))
    return "`" + (plain[:limit] or "?") + "`"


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
        lines += [f"- {_code(f)}" for f in failed[:30]] + (["- ..."] if len(failed) > 30 else [])
    if per_rule:
        lines += ["", "| Rule | Findings |", "|---|---:|"]
        ranked = sorted(per_rule.items(), key=lambda kv: (-kv[1], kv[0]))
        lines += [f"| {_code(rule)} | {n} |" for rule, n in ranked[:MAX_REPORT_ROWS]]
        if len(ranked) > MAX_REPORT_ROWS:
            lines.append(f"\n{len(ranked) - MAX_REPORT_ROWS} more rule(s) not shown.")
    if counts:
        lines += [
            "",
            "### Rules fed in from CodeQL",
            "",
            "| Rule | Both | clang-tidy only | CodeQL only |",
            "|---|---:|---:|---:|",
        ]
        lines += [
            f"| {_code(rule)} | {c[BOTH]} | {c[BASE_ONLY]} | {c[EXTRA_ONLY]} |"
            for rule, c in list(counts.items())[:MAX_REPORT_ROWS]
        ]
    return "\n".join(lines) + "\n"
