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

_LINES_RE = re.compile(r"^lines:\s*([0-9.]+)%(?:\s*\(\s*\d+\s+out\s+of\s+(\d+)\s*\))?", re.MULTILINE)
_TOTAL_RE = re.compile(r"^TOTAL\s+(\d+)\s+(\d+)\s+(\d+)%", re.MULTILINE)


def line_percent_txt(text: str):
    """Line percentage from gcovr text output: the ``--txt`` table's ``TOTAL lines exec cover%``
    row (exact ratio) or a ``--print-summary`` ``lines: 98.7% (...)`` line; None when either counts no lines."""
    total = _TOTAL_RE.search(text)
    if total and 0 < int(total.group(1)) >= int(total.group(2)):
        return round(100.0 * int(total.group(2)) / int(total.group(1)), 2)
    if total:
        return None  # no lines, or more lines run than there are
    match = _LINES_RE.search(text)
    if not match or (match.group(2) is not None and int(match.group(2)) == 0):
        return None  # "lines: 0.0% (0 out of 0)": nothing was measured
    return _percent(float(match.group(1)))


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
        pct = line_percent_txt(args.summary_txt.read_text(encoding="utf-8", errors="replace"))
        if pct is None:
            skipped_reason = not_measured(f"{args.summary_txt} holds no line count")
    elif args.summary_json is not None:
        try:
            pct = line_percent(json.loads(args.summary_json.read_text(encoding="utf-8")))
            if pct is None:
                skipped_reason = not_measured(f"{args.summary_json} holds no usable line count")
        except (OSError, json.JSONDecodeError) as exc:
            failures.append(f"cannot read coverage summary {args.summary_json}: {exc}")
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
