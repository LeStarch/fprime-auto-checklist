"""CI evidence records: reading, laying over the local checks, the scan merge and the PR summary."""

import json
from pathlib import Path

import pytest

from fprime_auto_checklist import evidence as ev
from fprime_auto_checklist import scan
from fprime_auto_checklist import summary as sm
from fprime_auto_checklist.cli import main
from fprime_auto_checklist.results import NO, UNCHECKED, YES, CodeqlEvidence, judge_all

SHA = "0123456789abcdef0123456789abcdef01234567"
SRC = {"workflow": "Framework", "job": "UTs", "run_url": "https://example.test/run/1"}


def rec(kind, status="pass", module="Svc/Foo", **kw):
    return ev.Record(kind, status, module, sha=SHA, source=SRC, **kw)


def skip(check_id, why="not done yet: nothing ran"):
    return {"id": check_id, "status": "skip", "failures": [], "detail": why}


def status_of(records, item_id):
    verdicts = judge_all(records, CodeqlEvidence(ran=False, reason="skipped"))
    return next(v for v in verdicts if v.item.id == item_id).status


def test_missing_evidence_is_never_yes():
    records = {"U4": skip("U4"), "U5": skip("U5"), "I2": skip("I2")}
    assert ev.apply(records, [], "Svc/Foo") == []
    assert records["U4"]["status"] == "skip"
    assert status_of(records, "4.4") == UNCHECKED


def test_pass_and_fail_records_decide_the_check():
    records = {"U4": skip("U4"), "U1": skip("U1")}
    ev.apply(records, [rec(ev.LEAK), rec(ev.UNIT_TEST, "fail", detail="Foo_ut failed")], "Svc/Foo")
    assert status_of(records, "4.4") == YES and status_of(records, "4.1") == NO
    assert "example.test/run/1" in records["U4"]["detail"]


def test_record_of_another_module_or_a_prefix_sibling_is_not_used():
    records = {"U4": skip("U4")}
    ev.apply(records, [rec(ev.LEAK, module="Svc/FooBar"), rec(ev.LEAK, module="Svc")], "Svc/Foo")
    assert records["U4"]["status"] == "skip"
    ev.apply(records, [rec(ev.LEAK, module="Svc/Foo/test/ut")], "Svc/Foo")
    assert records["U4"]["status"] == "pass"


def test_one_failing_job_outweighs_a_passing_one():
    records = {"U4": skip("U4")}
    ev.apply(records, [rec(ev.LEAK), rec(ev.LEAK, "fail", detail="leak")], "Svc/Foo")
    assert records["U4"]["status"] == "fail"


def test_coverage_is_judged_against_the_threshold():
    records = {}
    ev.apply(records, [rec(ev.COVERAGE, percent=79.9)], "Svc/Foo")
    assert records["U5"]["status"] == "fail"
    ev.apply(records := {}, [rec(ev.COVERAGE, percent=79.9)], "Svc/Foo", coverage_threshold=70)
    assert records["U5"]["status"] == "pass"


def test_local_and_ci_disagreement_fails_and_quotes_both():
    records = {"U4": {"id": "U4", "status": "pass", "failures": [], "detail": "local run clean"}}
    ev.apply(records, [rec(ev.LEAK, "fail", detail="leak in X")], "Svc/Foo")
    assert records["U4"]["status"] == "fail"
    assert any("local run disagrees" in f for f in records["U4"]["failures"])
    records = {"I2": {"id": "I2", "status": "fail", "failures": ["warning: unused"], "detail": ""}}
    ev.apply(records, [rec(ev.BUILD)], "Svc/Foo")
    assert records["I2"]["status"] == "fail"
    assert any("CI disagrees" in f for f in records["I2"]["failures"])


def test_hardware_run_joins_the_deployment_that_instantiates_the_module():
    dep = ev.Record(ev.DEPLOYMENT, "pass", sha=SHA, source=SRC, modules=["Svc/Foo"], deployment="Led", platform="rpi")
    other = ev.Record(ev.DEPLOYMENT, "pass", sha=SHA, source=SRC, modules=["Svc/Bar"], deployment="Ref")
    run = ev.Record(ev.HARDWARE, "pass", sha=SHA, source=SRC, deployment="Led", platform="rpi")
    missing = {"id": "C2", "status": "fail", "failures": ["no docs/hardware-run.md: record the hardware run"]}
    records = {"C1": skip("C1"), "C2": dict(missing)}
    ev.apply(records, [dep, other, run], "Svc/Foo")
    assert records["C1"]["status"] == "pass" and records["C2"]["status"] == "pass"
    assert status_of(records, "5.3") == YES
    records = {"C1": skip("C1"), "C2": dict(missing)}
    ev.apply(records, [dep, other, run], "Svc/Bar")  # built, but its deployment never ran on hardware
    assert records["C1"]["status"] == "pass" and records["C2"]["status"] == "fail"
    records = {"C1": skip("C1"), "C2": dict(missing)}
    ev.apply(records, [dep, other, run], "Svc/Baz")
    assert records["C1"]["status"] == "fail" and "not instantiated" in records["C1"]["failures"][0]


def test_hardware_run_of_a_failed_build_is_not_credited():
    dep = ev.Record(ev.DEPLOYMENT, "fail", sha=SHA, modules=["Svc/Foo"], deployment="Led")
    run = ev.Record(ev.HARDWARE, "pass", sha=SHA, deployment="Led")
    records = {"C2": {"id": "C2", "status": "fail", "failures": ["no docs/hardware-run.md: x"]}}
    ev.apply(records, [dep, run], "Svc/Foo")
    assert records["C2"]["status"] == "fail" and records["C1"]["status"] == "fail"


def test_an_invalid_hardware_record_is_not_cured_by_ci():
    dep = ev.Record(ev.DEPLOYMENT, "pass", sha=SHA, modules=["Svc/Foo"], deployment="Led")
    run = ev.Record(ev.HARDWARE, "pass", sha=SHA, deployment="Led")
    records = {"C2": {"id": "C2", "status": "fail", "failures": ["hardware-run.md: Result is 'FAIL', not PASS"]}}
    ev.apply(records, [dep, run], "Svc/Foo")
    assert records["C2"]["status"] == "fail"


def test_load_rejects_bad_lines_and_other_commits(tmp_path):
    good = rec(ev.LEAK).to_json()
    lines = [json.dumps(good), "not json", json.dumps({**good, "status": "maybe"}), json.dumps({**good, "schema": 9})]
    lines.append(json.dumps({**good, "sha": "f" * 40}))
    lines.append(json.dumps({**good, "sha": ""}))
    (tmp_path / "a.jsonl").write_text("\n".join(lines) + "\n")
    problems = []
    records = ev.load([tmp_path], problems)
    assert len(records) == 3 and len(problems) == 3
    assert len(ev.for_commit(records, SHA, problems)) == 1
    assert len(ev.for_commit(records, None)) == 3


@pytest.mark.parametrize("bad", [{"kind": "deployment", "module": ""}, {"kind": "coverage"}, {"modules": "Svc"}, []])
def test_parse_record_requires_what_the_kind_needs(bad):
    doc = {"schema": 1, "kind": "leak", "status": "pass", "module": "Svc/Foo", **bad} if isinstance(bad, dict) else bad
    with pytest.raises(ev.EvidenceError):
        ev.parse_record(doc)


def sarif(*results, failed=()):
    notes = [{"descriptor": {"id": "translation-unit-failed"}, "properties": {"uri": f}} for f in failed]
    return {
        "runs": [
            {
                "tool": {"driver": {"name": "t", "rules": [{"id": "cpp/fprime/a"}, {"id": "cpp/fprime/b"}]}},
                "invocations": [{"toolExecutionNotifications": notes}],
                "results": [
                    {
                        "ruleId": rule,
                        "message": {"text": "m"},
                        "locations": [
                            {"physicalLocation": {"artifactLocation": {"uri": uri}, "region": {"startLine": line}}}
                        ],
                    }
                    for rule, uri, line in results
                ],
            }
        ]
    }


def test_merge_feeds_in_only_the_named_rules_once_per_location():
    base = sarif(("cpp/fprime/a", "Svc/Foo/Foo.cpp", 3), ("cpp/fprime/a", "Svc/Foo/Foo.cpp", 9))
    extra = sarif(
        ("cpp/fprime/a", "Svc/Foo/Foo.cpp", 3),
        ("cpp/fprime/a", "Svc/Foo/Foo.cpp", 20),
        ("cpp/fprime/a", "Svc/Foo/Foo.cpp", 20),
        ("cpp/fprime/b", "Svc/Foo/Foo.cpp", 5),
    )
    counts = scan.merge(base, extra, ["cpp/fprime/a"])
    assert counts == {"cpp/fprime/a": {scan.BOTH: 1, scan.BASE_ONLY: 1, scan.EXTRA_ONLY: 1}}
    results = base["runs"][0]["results"]
    assert len(results) == 3
    assert sorted(r["properties"]["engines"] for r in results) == ["both", "clang-tidy-only", "codeql-only"]
    assert scan.merge(base, extra, []) == {} and len(base["runs"][0]["results"]) == 3


def test_a_module_with_a_unit_the_scan_could_not_read_is_unchecked():
    from fprime_auto_checklist import codeql as cq

    doc = sarif(failed=["Svc/Foo/Foo.cpp", "build-fprime-automatic-native/F-Prime/Svc/Bar/BarAc.cpp"])
    assert not cq.scope_findings(doc, "Svc/Foo", ["cpp/fprime/a"]).ran
    assert cq.scope_findings(doc, "Svc/Bar", ["cpp/fprime/a"]).ran  # only its autocode failed to parse
    assert cq.scope_findings(doc, "Svc/Fo", ["cpp/fprime/a"]).ran


def checklist_doc(module, statuses, kinds=None, checks=None):
    from fprime_auto_checklist.checklist import ITEMS

    items = [
        {
            "id": i.id,
            "text": i.text,
            "status": statuses.get(i.id, "YES"),
            "notes": ["n"],
            "kind": (kinds or {}).get(i.id, "tool"),
        }
        for i in ITEMS
    ]
    return {"module": module, "commit": SHA, "items": items, "checks": checks or {}, "codeql": {"ran": False}}


def write_docs(root: Path, docs):
    for doc in docs:
        path = root / doc["module"] / "checklist.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc))


def test_summary_reports_changed_rows_touched_no_rows_and_coverage_drops(tmp_path):
    cur, base = tmp_path / "cur", tmp_path / "base"
    # judge_all re-decides tool rows from the checks: make U4 fail in Foo (4.4 NO), leave Bar alone.
    fail = {"id": "U4", "status": "fail", "failures": ["leak"]}
    write_docs(
        cur, [checklist_doc("Svc/Foo", {}, checks={"U4": fail}), checklist_doc("Svc/Bar", {}, checks={"U4": fail})]
    )
    write_docs(base, [checklist_doc("Svc/Foo", {"4.4": "YES"}), checklist_doc("Svc/Bar", {"4.4": "NO"})])
    (base / "Svc/Foo/coverage").mkdir(parents=True)
    (base / "Svc/Foo/coverage/summary.json").write_text(
        json.dumps({"line_total": 100, "line_covered": 90, "line_percent": 90.0})
    )
    (tmp_path / "ev.jsonl").write_text(json.dumps(rec(ev.COVERAGE, percent=88.5).to_json()) + "\n")
    (tmp_path / "changed.txt").write_text("Svc/Bar/Bar.cpp\ndocs/x.md\n")
    out = tmp_path / "s.md"
    rc = main(
        ["summary", "--checklists", str(cur), "--baseline", str(base), "--evidence", str(tmp_path / "ev.jsonl")]
        + [
            "--changed-files",
            str(tmp_path / "changed.txt"),
            "--sha",
            SHA,
            "-o",
            str(out),
            "--json-output",
            str(tmp_path / "f.json"),
        ]
    )
    assert rc == 0
    facts = json.loads((tmp_path / "f.json").read_text())
    assert facts["touched"] == ["Svc/Bar"]
    assert {"module": "Svc/Foo", "id": "4.4", "was": "YES", "now": "NO"} in facts["changed_rows"]
    # Bar's 4.4 was NO before and is NO now: listed because the PR touches Bar, not as a change.
    assert {"module": "Svc/Bar", "id": "4.4"} in facts["no_rows"]
    assert not any(r["module"] == "Svc/Foo" for r in facts["no_rows"])
    assert facts["coverage_drops"] == [{"module": "Svc/Foo", "base": 90.0, "now": 88.5}]
    assert out.read_text().startswith(sm.MARKER)


def test_summary_keeps_reviewer_rows_and_skips_components_without_baseline(tmp_path):
    cur = tmp_path / "cur"
    fail = {"id": "U4", "status": "fail", "failures": ["leak"]}
    write_docs(cur, [checklist_doc("Svc/New", {"4.4": "YES"}, kinds={"4.4": "override"}, checks={"U4": fail})])
    text, facts = sm.build(sm.load_documents(cur), {}, [], ["Svc/New/New.cpp"])
    assert facts["changed_rows"] == []
    assert not any(r["id"] == "4.4" for r in facts["no_rows"])  # the reviewer's YES stands
    assert "No published checklist yet" in text


def test_summary_text_from_inputs_is_inert():
    assert "<" not in sm.safe("<img src=x> @nasa/team [a](http://x) | b\nc `d`")
    assert "@nasa" not in sm.safe("@nasa/team")
