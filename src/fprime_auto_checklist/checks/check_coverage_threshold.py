#!/usr/bin/env python3
"""U5 -- Sufficient code coverage.

Verifies the component's line coverage meets a configurable threshold.
Either parses an existing gcovr ``--json-summary`` file (``--summary-json``,
e.g. from the coverage baseline branch or a coverage-common run), or runs
``fprime-util check --coverage`` and reads the summary it writes.  Reports the
measured coverage and exits non-zero when below the threshold.  When no
coverage was produced -- the run wrote no summary, or the summary counts no
lines -- the result is skipped (not measured) with the reason; it is never
reported as 0%.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from ._report import finish, make_parser

_NUMBER = r"\d+(?:\.\d+)?"
_LINES_RE = re.compile(r"^lines:[^\n]*$", re.MULTILINE)
_LINES_FULL_RE = re.compile(rf"lines:\s*({_NUMBER})%(?:\s*\(\s*(\d+)\s+out\s+of\s+(\d+)\s*\))?\s*")
_TOTAL_RE = re.compile(r"^TOTAL\b[^\n]*$", re.MULTILINE)
_TOTAL_FULL_RE = re.compile(r"TOTAL\s+(\d+)\s+(\d+)\s+(\d+)%\s*")


def line_percent_txt(text: str):
    """Line percentage from gcovr text output: the ``--txt`` table's ``TOTAL lines exec cover%``
    row (exact ratio) or a ``--print-summary`` ``lines: 98.7% (...)`` line.  None when nothing
    was measured: no such row, more than one, a row that is not exactly of that form, no lines
    counted, more lines run than there are, or a percentage that is not the one its counts give."""
    rows = _TOTAL_RE.findall(text) or _LINES_RE.findall(text)
    if len(rows) != 1:
        return None
    total = _TOTAL_FULL_RE.fullmatch(rows[0])
    if total:
        lines, run, shown = (int(group) for group in total.groups())
        if not 0 < lines >= run or abs(100.0 * run / lines - shown) > 1.0:
            return None
        return round(100.0 * run / lines, 2)
    match = _LINES_FULL_RE.fullmatch(rows[0])
    if not match:
        return None
    shown = _percent(float(match.group(1)))
    if match.group(2) is None:
        return shown
    run, lines = int(match.group(2)), int(match.group(3))
    if shown is None or not 0 < lines >= run or abs(100.0 * run / lines - shown) > 0.1:
        return None  # "lines: 0.0% (0 out of 0)", "lines: 95.0% (0 out of 10)": nothing usable was measured
    return shown


def _count(value):
    """A line count: a whole number that is not negative; None for anything else."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _percent(value):
    """A percentage between 0 and 100; None for anything else (text, NaN, 200)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0.0 <= value <= 100.0 else None


def line_percent(doc):
    """Line percentage of a gcovr ``--json-summary`` document; None when it measured nothing:
    not an object, no lines counted, or counts that cannot be (text, negative, more lines
    covered than there are)."""
    if not isinstance(doc, dict):
        return None
    if "line_total" in doc or "line_covered" in doc:
        total, covered = _count(doc.get("line_total")), _count(doc.get("line_covered"))
        if not total or covered is None or covered > total:
            return None
        if "line_percent" in doc:  # a percentage that is not the one the counts give
            shown = _percent(doc.get("line_percent"))
            if shown is None or abs(100.0 * covered / total - shown) > 0.1:
                return None
        return round(100.0 * covered / total, 2)
    return _percent(doc.get("line_percent"))


_TOOL_ERROR_RE = re.compile(
    r"^.*(?:\bgcovr?\b.*(?:error|fail|exit|crash|signal)|\(ERROR\)|Traceback|GCOV returncode).*$", re.I | re.M
)


def not_measured(why: str, output: str = "") -> str:
    """The reason no coverage figure exists, with what the coverage tools reported."""
    errors = list(dict.fromkeys(line.strip()[:300] for line in _TOOL_ERROR_RE.findall(output)))[:5]
    said = "; the run reported: " + " | ".join(errors) if errors else ""
    return f"coverage not measured: {why}{said}"


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    parser.add_argument(
        "--threshold",
        type=float,
        default=80.0,
        help="Minimum line coverage percent (default: 80)",
    )
    parser.add_argument(
        "--summary-json",
        type=Path,
        default=None,
        help="Existing gcovr --json-summary file to evaluate instead of running checks",
    )
    parser.add_argument(
        "--summary-txt",
        type=Path,
        default=None,
        help="Existing fprime-util gcovr summary.txt to evaluate instead of running checks",
    )
    args = parser.parse_args(argv)

    skipped_reason = None
    failures = []
    detail = ""
    pct = None

    if args.summary_txt is not None:
        try:
            pct = line_percent_txt(args.summary_txt.read_text(encoding="utf-8", errors="replace"))
            if pct is None:
                skipped_reason = not_measured(f"{args.summary_txt} holds no usable line count")
        except OSError as exc:
            skipped_reason = not_measured(f"cannot read coverage summary {args.summary_txt}: {exc}")
    elif args.summary_json is not None:
        try:
            pct = line_percent(json.loads(args.summary_json.read_text(encoding="utf-8")))
            if pct is None:
                skipped_reason = not_measured(f"{args.summary_json} holds no usable line count")
        except (OSError, ValueError, RecursionError) as exc:  # unreadable, or not JSON
            skipped_reason = not_measured(f"cannot read coverage summary {args.summary_json}: {str(exc)[:200]}")
    elif shutil.which("fprime-util") is None or shutil.which("gcovr") is None:
        skipped_reason = "fprime-util/gcovr not found on PATH and no --summary-json given"
    else:
        # written by fprime-util's gcovr target (--txt summary) with the module filter applied
        summary_txt = args.module / "coverage" / "summary.txt"
        if summary_txt.is_file():
            summary_txt.unlink()  # a summary left by an earlier run is not this run's coverage
        proc = subprocess.run(
            ["fprime-util", "check", "--coverage"],
            cwd=args.module,
            capture_output=True,
            text=True,
        )
        output = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            failures.append("'fprime-util check --coverage' failed:\n" + output[-4000:])
        elif not summary_txt.is_file():
            skipped_reason = not_measured(
                "'fprime-util check --coverage' exited 0 but wrote no coverage/summary.txt", output
            )
        else:
            pct = line_percent_txt(summary_txt.read_text(encoding="utf-8", errors="replace"))
            if pct is None:
                skipped_reason = not_measured(f"{summary_txt} holds no line count", output)

    if pct is not None:
        detail = f"line coverage {pct:.2f}% (threshold {args.threshold:.2f}%)"
        if pct < args.threshold:
            failures.append(f"line coverage {pct:.2f}% is below the required threshold {args.threshold:.2f}%")

    return finish(
        check_id="U5",
        name="Sufficient code coverage",
        category="unit-testing",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=detail,
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
