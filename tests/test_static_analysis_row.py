"""Row 3.37 (check I4) follows what the scan read of the module, through the run and the CI summary."""

import json
import shutil
from pathlib import Path

from fprime_auto_checklist import cli, summary
from fprime_auto_checklist.checklist import codeql_rule_ids
from fprime_auto_checklist.render import render_json
from fprime_auto_checklist.results import NA, NO, UNCHECKED, YES, CodeqlEvidence, judge_all

FIXTURES = Path(__file__).resolve().parent / "fixtures"
M = "Svc/Widget"


def sarif(units=None, failed=(), results=(), headers=None):
    run = {"tool": {"driver": {"name": "t", "rules": [{"id": r} for r in codeql_rule_ids()]}}, "results": list(results)}
    props = {}
    if units is not None:
        props["analysedUnits"] = list(units)
    if headers is not None:
        props["analysedHeaders"], props["unreadHeaders"] = headers
    if props:
        run["properties"] = props
    if failed:
        run["invocations"] = [
            {
                "executionSuccessful": False,
                "toolExecutionNotifications": [
                    {"descriptor": {"id": "translation-unit-failed"}, "properties": {"uri": u}, "message": {"text": u}}
                    for u in failed
                ],
            }
        ]
    return {"version": "2.1.0", "runs": [run]}


def cli_run(tmp_path, doc, *extra):
    path = tmp_path / "in.sarif"
    path.write_text(json.dumps(doc), encoding="utf-8")
    project = tmp_path / "proj"
    shutil.copytree(FIXTURES, project)
    out = tmp_path / "c.md"
    rc = cli.main(
        [
            "run",
            "--project",
            str(project),
            "--module",
            M,
            "--analyzer",
            "clang-tidy",
            "--sarif",
            str(path),
            "-o",
            str(out),
            "--json-output",
            str(tmp_path / "r.json"),
            *extra,
        ]
    )
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    row = next(i for i in data["items"] if i["id"] == "3.37")
    md_row = next(line for line in out.read_text(encoding="utf-8").splitlines() if line.startswith("| 3.37 "))
    return rc, data, row, md_row


def test_unbuilt_reads_unchecked(tmp_path):
    _, data, row, md = cli_run(tmp_path, sarif(units=["Svc/Other/o.cpp"]))
    assert data["checks"]["I4"]["status"] == "pass" and row["status"] == UNCHECKED


def test_clean_reads_yes(tmp_path):
    _, _, row, _ = cli_run(tmp_path, sarif(units=[M + "/Widget.cpp"]))
    assert row["status"] == YES


def test_finding_in_unbuilt_module_reads_no(tmp_path):
    res = [
        {
            "ruleId": "x",
            "level": "warning",
            "message": {"text": "m"},
            "locations": [
                {"physicalLocation": {"artifactLocation": {"uri": M + "/Widget.hpp"}, "region": {"startLine": 3}}}
            ],
        }
    ]
    _, _, row, _ = cli_run(tmp_path, sarif(units=["Svc/Other/o.cpp"], results=res))
    assert row["status"] == NO


def test_every_unit_failed_to_parse_is_not_a_pass(tmp_path):
    """(a) the scan listed the module's only unit as failed: nothing of it was analysed."""
    _, data, row, md = cli_run(tmp_path, sarif(units=[M + "/Widget.cpp"], failed=[M + "/Widget.cpp"]))
    assert data["codeql"]["ran"] is False
    assert row["status"] == UNCHECKED


def test_summary_overlay_keeps_the_row(tmp_path):
    """(d) CI summary re-judges from the JSON, which does not carry `unbuilt`."""
    _, data, row, _ = cli_run(tmp_path, sarif(units=["Svc/Other/o.cpp"]))
    assert row["status"] == UNCHECKED
    state = summary.overlay(data, [], None)
    assert state.rows["3.37"].status == UNCHECKED


def test_summary_overlay_keeps_na_for_test_only_module():
    ev = CodeqlEvidence(ran=False, tool="clang-tidy", reason="no unit", unbuilt=True, not_applicable="test code")
    records = {"I4": {"status": "pass", "detail": "0 finding(s) in module; threshold medium"}}
    verdicts = judge_all(records, ev)
    doc = json.loads(render_json(verdicts, records, ev, module=M, commit="abc"))
    assert next(i for i in doc["items"] if i["id"] == "3.37")["status"] == NA
    assert summary.overlay(doc, [], None).rows["3.37"].status == NA  # no sarif
    assert summary.overlay(doc, [], sarif(units=["Svc/Other/o.cpp"])).rows["3.37"].status == NA  # with the scan
