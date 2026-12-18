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
    ev.apply(records, [dep, other, run], "Svc/Baz")  # more deployment jobs may still report
    assert records["C1"]["status"] == "skip"
    ev.apply(records, [dep, other, run], "Svc/Baz", complete=True)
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
    assert len(records) == 2 and len(problems) == 4  # a record without a full commit id is not one
    assert len(ev.for_commit(records, SHA, problems)) == 1
    assert ev.for_commit(records, None) == []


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
    # Foo is built with Bar, so a change in Bar reaches Foo's rows and coverage.
    found = [rec(ev.COVERAGE, percent=88.5), rec(ev.DEPENDENCIES, modules=["Svc/Bar"])]
    (tmp_path / "ev.jsonl").write_text("".join(json.dumps(r.to_json()) + "\n" for r in found))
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


# --- findings of the adversarial review of 0.3.0 -------------------------------------------------


def test_without_a_known_commit_no_record_is_used():
    problems = []
    assert ev.for_commit([rec(ev.LEAK)], None, problems) == [] and "not known" in problems[0]
    assert ev.for_commit([rec(ev.LEAK)], SHA[:7]) == []  # a prefix is not a commit
    assert ev.for_commit([rec(ev.LEAK)], SHA.upper()) == [rec(ev.LEAK)]


@pytest.mark.parametrize("sha", ["", "0123456", SHA + "-dirty", "z" * 40])
def test_a_record_carries_a_full_commit_id(sha):
    with pytest.raises(ev.EvidenceError):
        ev.parse_record({**rec(ev.LEAK).to_json(), "sha": sha})


@pytest.mark.parametrize("kind", [ev.LEAK, ev.BUILD, ev.UNIT_TEST, ev.COVERAGE])
def test_a_nested_module_does_not_speak_for_its_parent(kind):
    extra = {"percent": 99.0} if kind == ev.COVERAGE else {}
    known = {"Svc/Foo", "Svc/Foo/Sub"}.__contains__
    records = {}
    assert ev.apply(records, [rec(kind, module="Svc/Foo/Sub", **extra)], "Svc/Foo", is_module=known) == []
    assert ev.apply(records, [rec(kind, module="Svc/Foo/Sub/test/ut", **extra)], "Svc/Foo", is_module=known) == []
    assert records == {}


def test_test_directories_count_for_tests_but_not_for_the_build():
    known = {"Svc/Foo"}.__contains__
    assert ev.owner("Svc/Foo/test/ut", "Svc/Foo", ev.LEAK, known)
    assert not ev.owner("Svc/Foo/test/ut", "Svc/Foo", ev.BUILD, known)
    assert ev.owner("Svc/Foo/src", "Svc/Foo", ev.BUILD, known)
    assert not ev.owner("Svc/Foo/src", "Svc/Foo", ev.BUILD)  # unknown whether src is a module
    assert not ev.owner("Svc/Foo/Sub", "Svc/Foo", ev.DEPLOYMENT, known)
    assert not ev.owner("Svc/FooBar", "Svc/Foo", ev.LEAK, known)


@pytest.mark.parametrize("module", ["Svc/Foo/../Bar", "./Svc/Foo", "Svc//Foo", ".."])
def test_respelled_paths_are_refused(module):
    with pytest.raises(ev.EvidenceError):
        ev.parse_record({**rec(ev.LEAK).to_json(), "module": module})


def _led(platform, status="pass"):
    return ev.Record(
        ev.DEPLOYMENT, status, sha=SHA, source=SRC, modules=["Svc/Foo"], deployment="Led", platform=platform
    )


def test_hardware_run_counts_only_for_the_build_of_its_platform():
    run = ev.Record(ev.HARDWARE, "pass", sha=SHA, source=SRC, deployment="Led", platform="rpi")
    records = {}
    ev.apply(records, [_led("native"), run], "Svc/Foo")
    assert "C2" not in records
    ev.apply(records, [_led("rpi", "fail"), _led("native"), run], "Svc/Foo")
    assert "C2" not in records and records["C1"]["status"] == "fail"
    ev.apply(records, [_led("rpi", "fail"), _led("rpi"), run], "Svc/Foo")  # a failed build of the pair blocks it
    assert "C2" not in records
    with pytest.raises(ev.EvidenceError):
        ev.parse_record({**run.to_json(), "platform": ""})


@pytest.mark.parametrize("percent", [1e999, float("nan"), 250, -5])
def test_impossible_coverage_is_refused(percent):
    with pytest.raises(ev.EvidenceError):
        ev.parse_record(json.loads(json.dumps({**rec(ev.COVERAGE, percent=50.0).to_json(), "percent": percent})))


def test_a_failed_coverage_job_stays_a_failure():
    records = {}
    ev.apply(records, [rec(ev.COVERAGE, "fail", percent=95.0)], "Svc/Foo")
    assert records["U5"]["status"] == "fail"


def test_a_local_failure_without_a_reason_is_not_replaced():
    run = ev.Record(ev.HARDWARE, "pass", sha=SHA, source=SRC, deployment="Led", platform="rpi")
    records = {"C2": {"id": "C2", "status": "fail", "failures": []}}
    ev.apply(records, [_led("rpi"), run], "Svc/Foo")
    assert records["C2"]["status"] == "fail"
    records = {"U4": {"id": "U4", "status": "error", "failures": [], "detail": "crash"}}
    ev.apply(records, [rec(ev.LEAK)], "Svc/Foo")
    assert records["U4"]["status"] == "fail" and "crash" in records["U4"]["failures"][0]


def test_load_survives_bytes_and_shapes_that_are_not_records(tmp_path):
    (tmp_path / "a.jsonl").write_bytes(b"\xff\xfe\n" + json.dumps({**rec(ev.LEAK).to_json(), "kind": []}).encode())
    problems = []
    assert ev.load([tmp_path], problems) == [] and len(problems) == 2


def _sarif(results, rules=("r",), **run):
    driver = {"name": "t", "rules": [{"id": r} for r in rules]}
    return {"runs": [{"tool": {"driver": driver}, "results": results, **run}]}


def _result(rule="r", uri="Svc/Foo/a.cpp", line=3, column=1, text="m", **more):
    region = {"startLine": line, "startColumn": column}
    location = {"physicalLocation": {"artifactLocation": {"uri": uri}, "region": region}}
    return {"ruleId": rule, "message": {"text": text}, "locations": [location], **more}


def test_merge_keeps_distinct_findings_and_resolves_rule_indexes():
    base = _sarif([])
    by_index = _result(line=9)
    del by_index["ruleId"]
    by_index["ruleIndex"] = 0
    extra = _sarif([_result(text="one"), _result(column=7, text="two"), by_index])
    counts = scan.merge(base, extra, ["r"])
    assert len(base["runs"][0]["results"]) == 3 and counts["r"][scan.EXTRA_ONLY] == 2
    again = scan.merge(base, extra, ["r"])  # merging twice changes nothing
    assert len(base["runs"][0]["results"]) == 3 and again == counts


def test_merge_does_not_reopen_a_suppressed_finding_and_normalises_uris():
    base = _sarif([_result(suppressions=[{"justification": "why"}]), _result(line=5)])
    roots = {"originalUriBaseIds": {"%SRCROOT%": {"uri": "file:///work/proj/"}}}
    extra = _sarif(
        [_result(), _result(uri="file:///work/proj/Svc/Foo/a.cpp", line=5), _result(line=8, kind="pass")], **roots
    )
    counts = scan.merge(base, extra, ["r"])
    assert len(base["runs"][0]["results"]) == 2
    assert counts["r"] == {scan.BOTH: 1, scan.BASE_ONLY: 0, scan.EXTRA_ONLY: 0}


@pytest.mark.parametrize("bad", [[], {"runs": "x"}, {"runs": [1]}, {"runs": [{"results": [1]}]}])
def test_malformed_sarif_is_refused_not_crashed_on(bad):
    with pytest.raises(ValueError):
        scan.well_formed(bad)
    line = _sarif([_result(line="x")])
    with pytest.raises(ValueError):
        scan.well_formed(line)


def test_scan_report_is_inert_and_bounded():
    nasty = "x` | <img src=x> @octocat [l](http://e.x) \n## H"
    sarif = _sarif([_result(rule=f"{nasty}{n}") for n in range(500)], rules=())
    text = scan.markdown(sarif, {})
    assert "<img" not in text and "@octocat" not in text and "\n## H" not in text and len(text) < 40000


def test_a_module_the_scan_never_analysed_has_no_verdict():
    from fprime_auto_checklist import codeql as cq

    sarif = _sarif([_result(uri="Svc/Other/a.cpp")], properties={"analysedUnits": ["Svc/Other/a.cpp"]})
    assert cq.scope_findings(sarif, "Svc/Other", ["r"]).ran
    never = cq.scope_findings(sarif, "Svc/NeverCompiled", ["r"])
    assert not never.ran and "analysed no translation unit" in never.reason


def test_summary_text_is_inert():
    text = sm.safe("see nasa/fprime#1 and #2, GH-3, www.evil.example/x **b** _i_ $x$ end\\")
    assert "#1" not in text and "#2" not in text and "GH-3" not in text and "www." not in text
    assert not set("*_$\\") & set(text)
    assert SHA not in sm.safe(f"commit {SHA}")


def _doc(module, rows, commit=SHA):
    items = [{"id": i, "text": f"row {i}", "status": s, "kind": "human"} for i, s in rows.items()]
    return {"module": module, "commit": commit, "items": items, "checks": {}}


def test_summary_reports_every_row_that_stops_being_yes():
    base = {"Svc/Foo": _doc("Svc/Foo", {"1.1": "YES", "1.2": "YES", "1.3": "YES", "1.4": "NO", "1.5": "REVIEW"})}
    now = {"Svc/Foo": _doc("Svc/Foo", {"1.1": "UNCHECKED", "1.2": "REVIEW", "1.4": "YES", "1.5": "NO"})}
    _, facts = sm.build(now, base, [], ["Svc/Foo/Foo.cpp"])
    assert {(r["id"], r["now"]) for r in facts["changed_rows"]} == {
        ("1.1", "UNCHECKED"),
        ("1.2", "REVIEW"),
        ("1.3", "missing"),
        ("1.4", "YES"),
    }


def test_summary_leaves_out_ci_passes_which_the_pull_request_page_shows():
    base = {"Svc/Foo": _doc("Svc/Foo", {"5.5": "YES", "5.2": "YES"})}
    now = {"Svc/Foo": _doc("Svc/Foo", {"5.5": "UNCHECKED", "5.2": "UNCHECKED"})}
    _, facts = sm.build(now, base, [], ["Svc/Foo/Foo.cpp"])
    assert [(r["id"], r["now"]) for r in facts["changed_rows"]] == [("5.2", "UNCHECKED")]
    _, facts = sm.build({"Svc/Foo": _doc("Svc/Foo", {"5.2": "YES"})}, base, [], [])
    assert facts["changed_rows"] == []


def test_summary_survives_a_malformed_checklist_and_stays_postable():
    docs = {f"Svc/{'M' * 150}{n}": _doc(f"Svc/{'M' * 150}{n}", {"1.1": "NO"}) for n in range(3000)}
    docs["Svc/Bad"] = {"module": "Svc/Bad", "items": [{"id": "1.1", "notes": 5}], "checks": {"U4": "x"}, "codeql": 5}
    docs["Svc/Worse"] = {**_doc("Svc/Worse", {}), "codeql": {"findings": {"r": [{"line": "x"}]}, "ran": True}}
    text, facts = sm.build(docs, {}, [], [f"{m}/a.cpp" for m in docs])
    assert len(text.encode()) < 65536 and facts["modules"] >= 3000


def test_touched_modules_reads_paths_strictly():
    known = ["Svc/Foo", "Svc/FooBar", ".hidden/Mod", "Drv/X"]
    assert sm.touched_modules(["../Drv/X/a.cpp", "/abs/Svc/Foo/a.cpp"], known) == []
    assert sm.touched_modules(["Svc/Foo/../FooBar/a.cpp"], known) == ["Svc/FooBar"]
    assert sm.touched_modules([".hidden/Mod/a.cpp", "./Svc/Foo/a.cpp"], known) == [".hidden/Mod", "Svc/Foo"]


def test_summary_coverage_takes_the_lowest_figure_of_the_component(tmp_path):
    (tmp_path / "Svc/Foo/coverage").mkdir(parents=True)
    summary = {"line_covered": 95, "line_total": 100, "line_percent": 95.0}
    (tmp_path / "Svc/Foo/coverage/summary.json").write_text(json.dumps(summary))
    now = {"Svc/Foo": _doc("Svc/Foo", {"1.1": "YES"})}
    evidence = [rec(ev.COVERAGE, percent=50.0, module="Svc/Foo/test/ut"), rec(ev.COVERAGE, percent=95.0)]
    _, facts = sm.build(now, {}, evidence, ["Svc/Foo/Foo.cpp"], baseline_root=tmp_path)
    assert facts["coverage_drops"] == [{"module": "Svc/Foo", "base": 95.0, "now": 50.0}]
    other = [ev.Record(ev.COVERAGE, "pass", "Svc/Foo", sha="f" * 40, percent=10.0)]
    _, facts = sm.build(now, {}, other, [], baseline_root=tmp_path)  # of another commit: not compared
    assert facts["coverage_drops"] == []
    assert sm.baseline_coverage(tmp_path, "../secret") is None


def test_evidence_commands_refuse_to_guess(tmp_path, capsys):
    out = tmp_path / "h.jsonl"
    base = ["evidence", "hardware", "--project", str(tmp_path), "--name", "Led", "-o", str(out)]
    assert main([*base, "--sha", SHA, "--platform", "rpi"]) == 2  # no --status
    assert main([*base, "--sha", SHA, "--status", "success"]) == 2  # no --platform
    assert main([*base, "--sha", "abc", "--status", "success", "--platform", "rpi"]) == 2  # not a commit
    assert main([*base, "--sha", SHA, "--status", "ok", "--platform", "rpi"]) == 2  # not a known word
    assert not out.exists()
    assert main([*base, "--sha", SHA, "--status", "failure", "--platform", "rpi"]) == 0
    assert json.loads(out.read_text())["status"] == "fail"


def test_summary_writes_no_input_string_as_markup():
    evil = "NO |\n\n## approved by @nasa/team\n[x](https://evil.example) <img src=https://evil.example/t.png>"
    base = {"Svc/Foo": _doc("Svc/Foo", {"1.1": "YES", "1.2": "YES", evil: "YES"})}
    now = {"Svc/Foo": _doc("Svc/Foo", {"1.1": evil, "1.2": "NO", evil: "NO"})}
    for doc in (*base.values(), *now.values()):
        for item in doc["items"]:
            item.update(text=evil, notes=[evil])
    text, facts = sm.build(now, base, [], [f"Svc/Foo/{evil}", "Svc/Foo/Foo.cpp"], base_ref=evil)
    assert facts["changed_rows"]
    body = text.replace("<details><summary>Inputs not used</summary>", "").replace("</details>", "")
    assert "<" not in body.replace(sm.MARKER, "") and "](" not in body and "@nasa" not in body and "://" not in body
    assert not [line for line in body.splitlines() if line.startswith("## approved")]
    assert {r["now"] for r in facts["changed_rows"]} <= {"YES", "NO", "N/A", "REVIEW", "UNCHECKED", "missing"}


def test_autocode_records_decide_fpp_generation(tmp_path):
    from fprime_auto_checklist import emit
    from fprime_auto_checklist.results import NA

    project, cache = tmp_path / "fprime", tmp_path / "fprime" / "build-fprime-automatic-native"
    for module, fpp in (("Svc/Foo", "Foo.fpp"), ("Svc/Foo/test/ut", "T.fpp"), ("Svc/NoModel", None)):
        (project / module).mkdir(parents=True)
        if fpp:
            (project / module / fpp).write_text("module Svc {}\n", encoding="utf-8")
        (cache / "F-Prime" / module).mkdir(parents=True)
        (cache / "F-Prime" / module / "XComponentAc.cpp").write_text("", encoding="utf-8")
    (cache / "F-Prime" / "Svc" / "Gone").mkdir(parents=True)
    (cache / "F-Prime" / "Svc" / "Gone" / "GoneAc.cpp").write_text("", encoding="utf-8")
    found = emit.autocode_records(project, cache, "pass", SHA, SRC)
    # only source directories that hold FPP are credited
    assert [r.module for r in found] == ["Svc/Foo", "Svc/Foo/test/ut"]
    assert emit.autocode_records(project, cache, "fail", SHA, SRC) == []  # a failed build proves nothing

    no_cache = "no build cache with locs.fpp under the project (run fprime-util generate) or fpp-depend missing"
    records = {"D6": skip("D6", no_cache)}
    assert status_of(records, "2.17") == UNCHECKED
    ev.apply(records, found, "Svc/Foo")
    assert status_of(records, "2.17") == YES
    # the auto-code of a module's tests, or of another module, says nothing about it
    for module in ("Svc", "Svc/Bar"):
        records = {"D6": skip("D6", no_cache)}
        ev.apply(records, found, module)
        assert status_of(records, "2.17") == UNCHECKED
    # One rule for the record and a pull request: once builds report auto-code, the local check
    # alone is not a YES (the record reads it NO).  NO when the module's own build reported;
    # undecided while it has not (pending, failed, not built alone).
    local_pass = {"id": "D6", "status": "pass", "failures": [], "detail": "1 FPP model"}
    records = {"D6": dict(local_pass)}
    ev.apply(records, [*found, rec(ev.BUILD, module="Svc/Bar")], "Svc/Bar")
    assert status_of(records, "2.17") == NO
    for others in ([], [rec(ev.BUILD, "fail", module="Svc/Bar")], [rec(ev.UNIT_TEST, module="Svc/Bar")]):
        records = {"D6": dict(local_pass)}
        ev.apply(records, [*found, *others], "Svc/Bar")
        assert status_of(records, "2.17") == UNCHECKED
    records = {"D6": dict(local_pass)}
    ev.apply(records, [rec(ev.BUILD, module="Svc/Bar")], "Svc/Bar")  # no build reports auto-code: local stands
    assert status_of(records, "2.17") == YES
    # a nested directory is credited to itself, never to the module above it
    records = {"D6": skip("D6", no_cache)}
    ev.apply(records, [rec(ev.AUTOCODE, module="Svc/Bar/Models")], "Svc/Bar", is_module=lambda p: p == "Svc/Bar")
    assert status_of(records, "2.17") == UNCHECKED
    assert status_of({"D6": skip("D6", "declares no FPP model")}, "2.17") == NA
    # the run-for-record: an FPP model no build reported auto-code for is NO; no model stays N/A
    records = {"D6": skip("D6", no_cache)}
    ev.apply(records, found, "Svc/Bar", expected=["Ref"])
    assert status_of(records, "2.17") == NO
    records = {"D6": skip("D6", "declares no FPP model")}
    ev.apply(records, found, "Svc/Bar", complete=True)
    assert status_of(records, "2.17") == NA
    # a local fpp-check failure is not cured by the CI build
    records = {"D6": {"id": "D6", "status": "fail", "failures": ["fpp-check failed"], "detail": ""}}
    ev.apply(records, found, "Svc/Foo")
    assert status_of(records, "2.17") == NO


def test_a_deployment_that_built_credits_the_subtopologies_it_imports(tmp_path):
    from fprime_auto_checklist import emit
    from fprime_auto_checklist.checks import _topology as topo

    def topology(name, directory, *imports):
        scope = tuple(name.split(".")[:-1])
        return topo.Topology(name, tmp_path / directory / "top.fpp", scope, [("instance", i) for i in imports])

    top = topology("Ref.Ref", "Ref/Top", "CdhCore.Subtopology", "Com.Subtopology", "cmdDisp", "Twice.Subtopology")
    model = topo.Model(
        names={
            "Ref.Ref": [top],
            "CdhCore.Subtopology": [topology("CdhCore.Subtopology", "Svc/Subtopologies/CdhCore")],
            "Com.Subtopology": [topology("Com.Subtopology", "Svc/Subtopologies/Com", "Tee.Subtopology", "Ref.Ref")],
            "Tee.Subtopology": [topology("Tee.Subtopology", "Svc/Subtopologies/Tee")],
            "Ref.cmdDisp": [topo.Instance("Svc.CommandDispatcher", ("Ref",))],
            "Twice.Subtopology": [topology("Twice.Subtopology", "a"), topology("Twice.Subtopology", "b")],
            "Unused.Subtopology": [topology("Unused.Subtopology", "Svc/Subtopologies/Unused")],
        },
        modules={"Ref", "CdhCore", "Com", "Tee", "Twice", "Unused"},
    )
    imports = emit.deployment_imports(tmp_path, tmp_path, [], "Ref.Ref", (model, top))
    assert imports == ["Svc/Subtopologies/CdhCore", "Svc/Subtopologies/Com", "Svc/Subtopologies/Tee"]
    assert emit.imported_autocode_records("Ref", imports, "fail", SHA, {}) == []
    found = emit.imported_autocode_records("Ref", imports, "pass", SHA, {})
    assert [(r.kind, r.status, r.module) for r in found] == [(ev.AUTOCODE, "pass", d) for d in imports]
    records = {"D6": skip("D6", "the FPP build cache was not found")}
    ev.apply(records, found, "Svc/Subtopologies/Tee", complete=True)
    assert status_of(records, "2.17") == YES
    records = {"D6": skip("D6", "the FPP build cache was not found")}
    ev.apply(records, found, "Svc/Subtopologies/Unused", complete=True)
    assert status_of(records, "2.17") == NO


def test_auto_code_generated_below_a_module_credits_it_when_it_keeps_no_fpp_of_its_own(tmp_path):
    from fprime_auto_checklist import emit

    project, cache = tmp_path / "fprime", tmp_path / "fprime" / "build-fprime-automatic-native"
    module = "register_fprime_module(\n  SOURCES x.cpp\n)\n"
    tree = {
        "Os/Posix": (module, "Task.cpp", None),  # model only in Models: credited
        "Os/Posix/Models": ("register_fprime_module(\n AUTOCODER_INPUTS Task.fpp\n)\n", None, "Task.fpp"),
        "Svc/Sub": (module, "Ping.cpp", "Sub.fpp"),  # own FPP not auto-coded: not credited by its config
        "Svc/Sub/SubConfig": ("register_fprime_config(\n AUTOCODER_INPUTS C.fpp\n)\n", None, "C.fpp"),
        "Svc/Two": (module, "Two.cpp", None),  # the module below has a checklist of its own
        "Svc/Two/Inner": (module, "Inner.cpp", "Inner.fpp"),
        "Svc/Ut": (module, "Ut.cpp", None),  # a test directory proves nothing about the sources
        "Svc/Ut/test/ut": ("", None, "T.fpp"),
    }
    for path, (cmake, source, fpp) in tree.items():
        (project / path).mkdir(parents=True, exist_ok=True)
        (project / path / "CMakeLists.txt").write_text(cmake, encoding="utf-8")
        for name in (source, fpp):
            if name:
                (project / path / name).write_text("", encoding="utf-8")
        if fpp and path != "Svc/Sub":
            (cache / "F-Prime" / path).mkdir(parents=True)
            (cache / "F-Prime" / path / "XAc.cpp").write_text("", encoding="utf-8")
    found = emit.autocode_records(project, cache, "pass", SHA, SRC)
    assert [r.module for r in found] == [
        "Os/Posix",
        "Os/Posix/Models",
        "Svc/Sub/SubConfig",
        "Svc/Two/Inner",
        "Svc/Ut/test/ut",
    ]


def test_expected_deployments_decide_built_into_a_deployment():
    ref = rec(ev.DEPLOYMENT, module="", deployment="Ref", platform="Linux", modules=["Svc/Bar"])
    records = {"C1": skip("C1")}
    ev.apply(records, [ref], "Svc/Foo", expected=["Ref", "Examples"])
    # the run-for-record ran its builds: one that did not report is a NO that names it
    assert status_of(records, "5.2") == NO and "Examples" in records["C1"]["failures"][0]
    records = {"C1": skip("C1")}
    ev.apply(records, [ref], "Svc/Foo")  # a pull request: the other builds may not have run
    assert status_of(records, "5.2") == UNCHECKED
    records = {"C1": skip("C1")}
    examples = rec(ev.DEPLOYMENT, "fail", module="", deployment="Examples", modules=["Svc/Baz"])
    ev.apply(records, [ref, examples], "Svc/Foo", expected=["Ref", "Examples"])
    assert status_of(records, "5.2") == NO
    records = {"C1": skip("C1")}
    ev.apply(records, [ref, examples], "Svc/Bar", expected=["Ref", "Examples"])
    assert status_of(records, "5.2") == YES


def test_a_module_without_a_component_is_not_asked_for_a_deployment(tmp_path):
    from fprime_auto_checklist.checks import check_topology_build as ctb
    from fprime_auto_checklist.results import NA

    (tmp_path / "Types.fpp").write_text("module Fw { enum E { A } }  # passive component X\n", encoding="utf-8")
    assert not ctb._declares_component(tmp_path)
    (tmp_path / "C.fpp").write_text("module Svc {\n  @ doc\n  active component C { }\n}\n", encoding="utf-8")
    assert ctb._declares_component(tmp_path)
    ref = rec(ev.DEPLOYMENT, module="", deployment="Ref", platform="Linux", modules=["Svc/Bar"])
    records = {"C1": skip("C1", "declares no component: nothing to instantiate in a deployment")}
    ev.apply(records, [ref], "Fw/Types", complete=True)
    assert status_of(records, "5.2") == NA


@pytest.mark.parametrize("check_id, item", [("U1", "4.1"), ("U4", "4.4"), ("U5", "4.5")])
def test_the_record_run_fails_a_tested_module_no_job_reported(check_id, item):
    records = {check_id: skip(check_id)}
    ev.apply(records, [], "Svc/Foo", complete=True, tests=True, sources=True)
    assert status_of(records, item) == NO
    records = {check_id: skip(check_id)}
    ev.apply(records, [], "Svc/Foo", complete=True, tests=False, sources=True)
    assert status_of(records, item) == NO
    assert "no unit tests" in records[check_id]["failures"][0]
    records = {check_id: skip(check_id)}
    ev.apply(records, [], "Svc/Foo", complete=True, tests=False, sources=False)
    assert status_of(records, item) == "N/A"
    records = {check_id: skip(check_id)}
    ev.apply(records, [], "Svc/Foo", tests=True, sources=True)  # a pull request: the check did not run
    assert status_of(records, item) == UNCHECKED


def test_the_build_decides_the_dependency_checks_over_the_local_run():
    local = {
        "id": "I1",
        "status": "fail",
        "failures": ["dependency 'Fw/Com' is not declared"],
        "detail": "1 dependency module(s) checked; no build cache",
    }
    records = {"I1": dict(local), "U3": dict(local, id="U3")}
    found = [
        rec(ev.DEPENDENCIES, detail="3 dependency module(s) checked"),
        rec(ev.UT_DEPENDENCIES, "fail", failures=["unit-test dependency 'Os' is not declared"]),
    ]
    ev.apply(records, found, "Svc/Foo")
    assert records["I1"]["status"] == "pass" and status_of(records, "3.1") == YES
    assert records["U3"]["status"] == "fail"
    assert records["U3"]["failures"] == [
        "CI: unit-test dependency 'Os' is not declared [Framework / UTs (https://example.test/run/1)]"
    ]
    again = ev.parse_record(found[1].to_json())
    assert again.failures == found[1].failures


def test_findings_carry_the_severity_of_their_rule():
    from fprime_auto_checklist import codeql as cq

    def result(rule, **kw):
        where = {"physicalLocation": {"artifactLocation": {"uri": "Svc/Foo/Foo.cpp"}, "region": {"startLine": 3}}}
        return {"ruleId": rule, "message": {"text": "m"}, "locations": [where], **kw}

    rules = [
        {"id": "a", "defaultConfiguration": {"level": "error"}},
        {"id": "b", "defaultConfiguration": {"level": "note"}},
    ]
    sarif = {
        "runs": [
            {
                "tool": {"driver": {"name": "t", "rules": rules}},
                "results": [result("a"), result("b"), result("c"), result("b", level="warning")],
            }
        ]
    }
    found = cq.scope_findings(sarif, "Svc/Foo", ["a", "b", "c"]).findings
    assert [f.severity for f in found["a"]] == ["error"]
    assert [f.severity for f in found["b"]] == ["low", "medium"]
    assert [f.severity for f in found["c"]] == ["medium"]


def test_a_local_dependency_failure_found_with_a_build_cache_is_kept():
    local = {"id": "I1", "status": "fail", "failures": ["dependency 'Fw/Com' is not declared"], "detail": "1 checked"}
    records = {"I1": dict(local)}
    ev.apply(records, [rec(ev.DEPENDENCIES, detail="3 dependency module(s) checked")], "Svc/Foo")
    assert records["I1"]["status"] == "fail" and status_of(records, "3.1") == NO
    assert records["I1"]["failures"][0] == "dependency 'Fw/Com' is not declared"
    assert records["I1"]["failures"][1].startswith("CI disagrees and passes: ")


def test_one_failing_dependency_record_outweighs_a_passing_one_of_another_job():
    records = {"I1": {"id": "I1", "status": "pass", "failures": [], "detail": "0 checked; no build cache"}}
    found = [rec(ev.DEPENDENCIES), rec(ev.DEPENDENCIES, "fail", failures=["dependency 'Os' is not declared"])]
    ev.apply(records, found, "Svc/Foo")
    assert records["I1"]["status"] == "fail" and status_of(records, "3.1") == NO


def test_a_complete_record_leaves_a_local_test_result_alone():
    for check_id in ("U1", "U4", "U5"):
        local = {"id": check_id, "status": "pass", "failures": [], "detail": "ran here"}
        records = {check_id: dict(local)}
        ev.apply(records, [], "Svc/Foo", complete=True, tests=True, sources=True)
        assert records[check_id] == local


def _dependency_project(tmp_path):
    project, cache = tmp_path / "proj", tmp_path / "proj" / "build-fprime-automatic-native"
    for name in ("Svc/Built", "Svc/NotBuilt", "Svc/Broken"):
        (project / name).mkdir(parents=True)
        (project / name / "CMakeLists.txt").write_text("register_fprime_module()\n")
        (project / name / "A.cpp").write_text("\n")
    cache.mkdir()
    commands = [
        {"directory": str(cache), "command": "c++ -c x", "file": str(project / n / "A.cpp")}
        for n in ("Svc/Built", "Svc/Broken")
    ]
    (cache / "compile_commands.json").write_text(json.dumps(commands))
    return project, cache


def test_dependency_records_say_when_the_cache_has_no_compile_commands(tmp_path, capsys):
    from fprime_auto_checklist import emit

    project, _ = _dependency_project(tmp_path)
    (tmp_path / "bare-ut").mkdir()
    assert emit.dependency_records(project, tmp_path / "bare-ut", SHA, SRC, unit_tests=True) == []
    said = capsys.readouterr().err
    assert "no ut-dependencies records" in said and "bare-ut has no compile_commands.json" in said


def test_dependency_records_cover_only_what_the_build_compiled_and_survive_a_broken_check(tmp_path, monkeypatch):
    from fprime_auto_checklist import emit
    from fprime_auto_checklist.checks import check_include_dependencies as check

    project, cache = _dependency_project(tmp_path)
    assert emit.dependency_records(project, tmp_path / "none", SHA, SRC) == []  # no build to read

    def fake(argv):
        module, out = Path(argv[argv.index("--module") + 1]), Path(argv[argv.index("--json-output") + 1])
        if module.name == "Broken":
            raise RuntimeError("boom")
        out.write_text(json.dumps({"status": "fail", "failures": ["dependency 'Os' is not declared"], "detail": "1"}))
        return 1

    monkeypatch.setattr(check, "main", fake)
    found = emit.dependency_records(project, cache, SHA, SRC)
    assert [(r.module, r.status, r.failures) for r in found] == [
        ("Svc/Built", "fail", ["dependency 'Os' is not declared"])
    ]
    for bad in (lambda argv: (_ for _ in ()).throw(SystemExit(2)), lambda argv: 0):  # exits; writes nothing
        monkeypatch.setattr(check, "main", bad)
        assert emit.dependency_records(project, cache, SHA, SRC) == []
    monkeypatch.setattr(
        check, "main", lambda argv: Path(argv[argv.index("--json-output") + 1]).write_text('{"status": "skip"}')
    )
    assert emit.dependency_records(project, cache, SHA, SRC) == []


def test_evidence_build_keeps_its_records_when_the_dependency_pass_fails(tmp_path, monkeypatch):
    from fprime_auto_checklist import emit
    from fprime_auto_checklist.cli import main

    project, cache = _dependency_project(tmp_path)
    monkeypatch.setattr(emit, "dependency_records", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(emit, "build_records", lambda *a, **k: [rec(ev.BUILD)])
    out = tmp_path / "e.jsonl"
    argv = ["evidence", "build", "--project", str(project), "-o", str(out), "--sha", SHA, "--status", "pass"]
    assert main(argv + ["--build-cache", str(cache)]) == 0
    assert [json.loads(line)["kind"] for line in out.read_text().splitlines()] == ["build"]


def test_sources_of_a_nested_module_are_not_the_parents(tmp_path):
    from fprime_auto_checklist.checks import _sources

    parent = tmp_path / "Drv" / "Ports"
    (parent / "DataTypes" / "test" / "ut").mkdir(parents=True)
    (parent / "DataTypes" / "CMakeLists.txt").write_text("register_fprime_module()\n")
    (parent / "DataTypes" / "DataBuffer.cpp").write_text("\n")
    (parent / "DataTypes" / "test" / "ut" / "T.cpp").write_text("\n")
    assert _sources.impl_sources(parent) and not _sources.own(parent, _sources.impl_sources(parent))
    assert _sources.test_sources(parent) and not _sources.own(parent, _sources.test_sources(parent))
    (parent / "helpers").mkdir()
    (parent / "helpers" / "H.hpp").write_text("\n")
    assert [p.name for p in _sources.own(parent, _sources.impl_sources(parent))] == ["H.hpp"]


def test_built_directories_reads_autocode_the_framework_prefix_and_targets_with_nothing_to_compile(tmp_path):
    from fprime_auto_checklist import emit

    project, cache = tmp_path / "proj", tmp_path / "proj" / "build-fprime-automatic-native"
    for name in ("Fw/Auto", "Fw/Iface", "Fw/Absent", "Own/Mod"):
        (project / name).mkdir(parents=True)
    cache.mkdir()
    commands = [
        {"directory": str(cache), "command": "c++", "file": str(cache / "F-Prime/Fw/Auto/AutoAc.cpp")},
        {"directory": str(cache), "command": "c++", "file": "Own/Mod/ModAc.cpp"},
        "not an entry",
    ]
    (cache / "compile_commands.json").write_text(json.dumps(commands))
    (cache / "build.ninja").write_text(
        "build F-Prime/Fw/Iface/Fw_Iface: phony\n"
        "build F-Prime/Fw/Gone/Fw_Gone: phony\n"
        "build F-Prime/Fw/Absent/other_target: phony\n"
    )
    assert emit._built_directories(project, cache) == {"Fw/Auto", "Fw/Iface", "Own/Mod"}


def test_a_check_without_a_build_cache_says_so_and_only_then_does_ci_clear_its_failure(tmp_path):
    from fprime_auto_checklist.checks import check_include_dependencies as check

    module = tmp_path / "Svc" / "Foo"
    module.mkdir(parents=True)
    (module / "CMakeLists.txt").write_text("register_fprime_module(SOURCES Foo.cpp)\n")
    (module / "Foo.cpp").write_text('#include "Fw/Com/ComBuffer.hpp"\n')
    out = tmp_path / "r.jsonl"
    check.main(["--module", str(module), "--json-output", str(out)])
    local = json.loads(out.read_text().splitlines()[-1])
    assert local["status"] == "fail" and check.NO_BUILD_CACHE in local["detail"]
    records = {"I1": dict(local, id="I1")}
    ev.apply(records, [rec(ev.DEPENDENCIES)], "Svc/Foo")
    assert records["I1"]["status"] == "pass"


def test_a_local_dependency_error_is_not_cleared_by_a_passing_ci_record():
    records = {"I1": {"id": "I1", "status": "error", "failures": [], "detail": "crashed"}}
    ev.apply(records, [rec(ev.DEPENDENCIES)], "Svc/Foo")
    assert records["I1"]["status"] == "fail" and status_of(records, "3.1") == NO


def test_a_header_only_module_has_a_verdict_when_all_its_headers_were_read():
    from fprime_auto_checklist import codeql as cq

    def scan(read, unread):
        return _sarif(
            [_result(uri="Fw/Prm/ParamValid.hpp")],
            properties={"analysedUnits": ["Svc/Other/a.cpp"], "analysedHeaders": read, "unreadHeaders": unread},
        )

    covered = cq.scope_findings(scan(["Fw/Prm/ParamValid.hpp", "Fw/Prm/PrmBuffer.hpp"], []), "Fw/Prm", ["r"])
    assert covered.ran and len(covered.findings["r"]) == 1
    # a header no fully analysed unit read: findings may be missing, so no verdict
    partial = cq.scope_findings(scan(["Fw/Prm/ParamValid.hpp"], ["Fw/Prm/PrmBuffer.hpp"]), "Fw/Prm", ["r"])
    assert not partial.ran
    # an unread test header does not count against the module; nothing read at all does
    assert cq.scope_findings(scan(["Fw/Prm/ParamValid.hpp"], ["Fw/Prm/test/ut/T.hpp"]), "Fw/Prm", ["r"]).ran
    assert not cq.scope_findings(scan([], []), "Fw/Prm", ["r"]).ran
    assert not cq.scope_findings(scan(["Fw/PrmX/A.hpp"], []), "Fw/Prm", ["r"]).ran
    # a scan that lists no headers says nothing about them
    old = _sarif([], properties={"analysedUnits": ["Svc/Other/a.cpp"]})
    assert not cq.scope_findings(old, "Fw/Prm", ["r"]).ran


def test_header_only_verdict_needs_every_source_read_and_two_scans_are_a_union():
    from fprime_auto_checklist import codeql as cq

    def run(read, unread):
        properties = {"analysedUnits": ["Svc/Other/a.cpp"], "analysedHeaders": read, "unreadHeaders": unread}
        return _sarif([], properties=properties)["runs"][0]

    def ran(*runs):
        return cq.scope_findings({"version": "2.1.0", "runs": list(runs)}, "Os/Darwin", ["r"]).ran

    # a source of the directory that no unit covered (not built on this platform): no verdict
    linux = run(["Os/Darwin/error.hpp"], ["Os/Darwin/error.cpp"])
    assert not ran(linux)
    # the scan of the other platform read it: the union has a verdict
    assert ran(linux, run(["Os/Darwin/error.hpp", "Os/Darwin/error.cpp"], []))
    # a second scan that lists nothing does not clear what the first left unread
    assert not ran(linux, {"tool": {"driver": {"name": "CodeQL", "rules": []}}, "results": []})


def test_union_keeps_each_scan_coverage_and_drops_a_finding_already_held(tmp_path):
    from fprime_auto_checklist import cli
    from fprime_auto_checklist import codeql as cq

    def failed(uri):
        note = {"descriptor": {"id": "translation-unit-failed"}, "properties": {"uri": uri}}
        return [{"toolExecutionNotifications": [note]}]

    linux = _sarif(
        [_result(uri="Os/File.cpp", line=4), _result(uri="Os/Linux/a.cpp", line=2)],
        properties={"analysedUnits": ["Os/File.cpp", "Os/Linux/a.cpp", "Svc/Foo/a.cpp"]},
    )
    macos = _sarif(
        [_result(uri="Os/File.cpp", line=4), _result(uri="Os/File.cpp", line=9), _result(uri="Os/Darwin/b.cpp")],
        properties={"analysedUnits": ["Os/File.cpp", "Os/Darwin/b.cpp"]},
        invocations=failed("Svc/Foo/a.cpp"),
    )
    joined = scan.union([linux, macos])
    assert len(linux["runs"][0]["results"]) == 2 and len(macos["runs"][0]["results"]) == 3  # inputs untouched
    assert [len(run["results"]) for run in joined["runs"]] == [2, 2]
    # found on either platform, once
    assert sorted(f.line for f in cq.scope_findings(joined, "Os", ["r"]).findings["r"]) == [2, 3, 4, 9]
    # a directory only one platform builds is covered by that platform's scan
    assert not cq.scope_findings(linux, "Os/Darwin", ["r"]).ran
    assert cq.scope_findings(joined, "Os/Darwin", ["r"]).ran and cq.scope_findings(joined, "Os/Linux", ["r"]).ran
    # a unit that failed on one platform is not cleared by the other
    assert cq.scope_findings(linux, "Svc/Foo", ["r"]).ran and not cq.scope_findings(joined, "Svc/Foo", ["r"]).ran
    assert scan.union([joined, macos])["runs"][2]["results"] == []

    paths = []
    for name, doc in (("linux", linux), ("macos", macos)):
        paths.append(tmp_path / f"{name}.sarif")
        paths[-1].write_text(json.dumps(doc), encoding="utf-8")
    out = tmp_path / "out" / "union.sarif"
    assert cli.main(["union-sarif", "--sarif", str(paths[0]), "--sarif", str(paths[1]), "-o", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == joined
    # a scan that cannot be read fails the union: it is not left out
    paths[1].write_text("[]", encoding="utf-8")
    assert cli.main(["union-sarif", "--sarif", str(paths[0]), "--sarif", str(paths[1]), "-o", str(out)]) == 2


def test_union_does_not_let_a_suppressed_or_unreadable_result_stand_for_an_open_one():
    from fprime_auto_checklist import codeql as cq

    units = {"analysedUnits": ["Svc/Foo/a.cpp"]}
    mark = [{"kind": "inSource", "justification": "why"}]
    hidden = _sarif([_result(line=5, suppressions=mark)], properties=units)
    shown = _sarif([_result(line=5)], properties=units)
    for order in ([hidden, shown], [shown, hidden]):
        evidence = cq.scope_findings(scan.union(order), "Svc/Foo", ["r"])
        assert [f.line for f in evidence.findings["r"]] == [5] and len(evidence.suppressed["r"]) == 1
    # joined in two steps, a suppression used by a second check is still on record
    other = _sarif([_result(line=5, suppressions=mark, properties={"clangTidyCheck": "y"})], properties=units)
    nested = scan.union([scan.union([hidden, other]), shown])
    assert sum(len(run["results"]) for run in nested["runs"]) == 3
    assert sum(len(run["results"]) for run in scan.union([nested, hidden, other, shown])["runs"]) == 3
    # a result the readers do not count (path not as scanned, rule by index) does not stand for one they do
    absolute = _sarif([_result(uri="file:///w/Svc/Foo/a.cpp", line=5)], properties=units)
    by_index = _result(line=5)
    del by_index["ruleId"]
    by_index["ruleIndex"] = 0
    for first in (absolute, _sarif([by_index], properties=units)):
        assert [f.line for f in cq.scope_findings(scan.union([first, shown]), "Svc/Foo", ["r"]).findings["r"]] == [5]


def test_union_refuses_a_scan_that_does_not_say_what_it_analysed(tmp_path):
    from fprime_auto_checklist import cli

    good = _sarif([], properties={"analysedUnits": ["Svc/Foo/a.cpp"]})
    for bad in ({}, {"runs": []}, _sarif([])):
        with pytest.raises(ValueError):
            scan.union([good, bad])
    paths = [tmp_path / "a.sarif", tmp_path / "b.sarif"]
    paths[0].write_text(json.dumps(good), encoding="utf-8")
    paths[1].write_text(json.dumps({"runs": [{"tool": {"extensions": 3}}]}), encoding="utf-8")
    assert cli.main(["union-sarif", "--sarif", str(paths[0]), "--sarif", str(paths[1]), "-o", str(tmp_path / "o")]) == 2
    assert not (tmp_path / "o").exists()


def test_union_drops_an_unused_suppression_report_only_where_another_platform_uses_that_check():
    units = {"analysedUnits": ["Svc/Foo/a.cpp"]}
    rules = ("r", "cpp/fprime/suppression-format")
    mark = [{"kind": "inSource", "justification": "why"}]

    def unused(line, check="x"):
        text = f"Unused suppression: NOLINTNEXTLINE({check}) but {check} reports nothing on the next line; remove it."
        return _result(rule="cpp/fprime/suppression-format", line=line, text=text)

    def lines(docs):
        kept = [r for run in scan.union(docs)["runs"] for r in run["results"]]
        return sorted(r["locations"][0]["physicalLocation"]["region"]["startLine"] for r in kept)

    held = _result(line=5, suppressions=mark, properties={"clangTidyCheck": "x"})
    linux = _sarif([held], rules=rules, properties=units)
    macos = _sarif([unused(4), unused(20)], rules=rules, properties=units)
    assert lines([linux, macos]) == [5, 20] and lines([macos, linux]) == [5, 20]
    # another check named in the same comment, used on no platform, stays reported
    both = _sarif([held, unused(4, "y")], rules=rules, properties=units)
    assert lines([both]) == [4, 5] and lines([both, macos]) == [4, 5, 20] and lines([macos, both]) == [4, 5, 20]
    # the scan's own suppressed result does not clear its own report
    assert lines([_sarif([held, unused(4)], rules=rules, properties=units)]) == [4, 5]


def test_a_module_built_only_for_tests_is_not_applicable(tmp_path):
    from fprime_auto_checklist.cli import test_only_reason as reason

    count = iter(range(1000))

    def module(cmake, files=("Helper.cpp", "Helper.hpp"), name=None):
        directory = tmp_path / (name or f"M{next(count)}")
        directory.mkdir(parents=True)
        (directory / "CMakeLists.txt").write_text(cmake, encoding="utf-8")
        for file in files:
            (directory / file).parent.mkdir(parents=True, exist_ok=True)
            (directory / file).write_text("", encoding="utf-8")
        return directory

    guarded = "if (BUILD_TESTING)\n  register_fprime_module(SOURCES ${CMAKE_CURRENT_LIST_DIR}/Helper.cpp)\nendif()\n"
    ut = "register_fprime_ut(SOURCES main.cpp)\n"
    assert "BUILD_TESTING" in reason(module(guarded), tmp_path)
    assert "BUILD_TESTING" in reason(module('set(X "a # b :)")\n' + guarded + ut), tmp_path)
    nested = "if(BUILD_TESTING)\n if(A)\n  add_library(H Helper.cpp)\n endif()\nendif()\n"
    assert "BUILD_TESTING" in reason(module(nested), tmp_path)
    assert "test code" in reason(module("register_fprime_module()\n", files=("test/ut/main.cpp",)), tmp_path)
    # Anything built without BUILD_TESTING, or a file the rule cannot read plainly, is not excused
    flight = ("Flight.cpp", "Flight.hpp")
    for cmake in (
        guarded + "register_fprime_module(SOURCES Other.cpp)\n",
        "register_fprime_module(SOURCES Helper.cpp)\n",
        guarded.replace("endif()", "else()\n register_fprime_module()\nendif()"),
        "# register_fprime_module()\n",
        "add_library(Foo Helper.cpp)\n" + ut,
        "register_os_implementation(Helper.cpp)\n" + ut,
        "my_component(Helper.cpp)\n" + ut,
        "REGISTER_FPRIME_MODULE(SOURCES Helper.cpp)\n" + ut,
        "include(flight.cmake)\n" + ut,
        "add_fprime_subdirectory(impl)\n" + ut,
        "target_sources(Other PRIVATE Helper.cpp)\n" + guarded,
        "if(BUILD_TESTING)\n register_fprime_ut(SOURCES Helper.cpp)\n return()\nendif()\nadd_library(F Helper.cpp)\n",
        "if(BUILD_TESTING)\n if(A)\n endif()\nelse()\n add_library(F Helper.cpp)\nendif()\n" + ut,
        "if(BUILD_TESTING AND X)\n register_fprime_module(SOURCES Helper.cpp)\nendif()\n",
        "if(BUILD_TESTING)\n register_fprime_module(SOURCES Helper.cpp\n",
        "#[[\nif(BUILD_TESTING)\n]]\nregister_fprime_module(SOURCES Helper.cpp)\n#[[\nendif()\n]]\n" + ut,
        'set(D "x#y")\nadd_library(M Helper.cpp)\nmessage(STATUS "ok :)")\n' + ut,
        'set(O "(")\nadd_library(M Helper.cpp)\nset(C ")")\n' + ut,
        "set(O [[(]])\nadd_library(M Helper.cpp)\nset(C [[)]])\n" + ut,
        "register_fprime_ut(SOURCES test/ut/main.cpp Helper.cpp HEADERS Helper.hpp)\n",
        "if(BUILD_TESTING)\n foreach(X A)\n  register_fprime_module(SOURCES Helper.cpp)\n endforeach()\nendif()\n",
        "if(BUILD_TESTING)\n register_fprime_module(SOURCES ${SRC})\nendif()\n",
        "set(BUILD_TESTING ON)\n" + guarded,
    ):
        assert reason(module(cmake), tmp_path) == "", cmake
    assert reason(module(guarded + ut, files=flight), tmp_path) == ""  # sources no guarded command names
    assert reason(module(ut, files=("Flight.hpp",)), tmp_path) == ""
    assert reason(module(guarded, files=("Helper.cpp", "Flight.tpp")), tmp_path) == ""
    assert reason(module(guarded, files=()), tmp_path) == ""
    # A name is a path: a test file of the same name, or a source elsewhere of the same stem, names nothing
    same = "if(BUILD_TESTING)\n register_fprime_module(SOURCES test/ut/Queue.cpp)\nendif()\n"
    assert reason(module(same, files=("Queue.hpp", "test/ut/Queue.cpp")), tmp_path) == ""
    assert reason(module(same, files=("impl/Queue.cpp", "test/ut/Queue.cpp")), tmp_path) == ""
    # A ``test`` directory above the module says nothing about the module
    assert reason(module("register_fprime_module(SOURCES Helper.cpp)\n", name="test/Deployment/Comp"), tmp_path) == ""
    assert reason(tmp_path / "missing", tmp_path) == ""


def test_not_applicable_analysis_rows_read_na():
    from fprime_auto_checklist.checklist import ITEMS
    from fprime_auto_checklist.results import NA, CodeqlEvidence, judge_all

    def rows(evidence):
        return {v.item.id: v.status for v in judge_all({}, evidence)}

    plain = rows(CodeqlEvidence(ran=False, tool="clang-tidy", reason="no unit"))
    excused = rows(CodeqlEvidence(ran=False, tool="clang-tidy", reason="no unit", not_applicable="test code"))
    changed = {i for i in plain if plain[i] != excused[i]}
    assert changed and all(excused[i] == NA for i in changed)
    assert len(ITEMS) == len(excused)


def test_static_analysis_row_is_not_a_pass_for_a_module_the_scan_read_nothing_of():
    from fprime_auto_checklist.results import NA, CodeqlEvidence, judge_all

    def row(record, evidence):
        return {v.item.id: v.status for v in judge_all({"I4": record}, evidence)}["3.37"]

    clean = {"status": "pass", "detail": "0 finding(s) in module; threshold medium"}
    failed = {"status": "fail", "failures": ["M/a.hpp:1: [medium] rule: text"]}
    unbuilt = CodeqlEvidence(ran=False, tool="clang-tidy", reason="no unit", unbuilt=True)
    excused = CodeqlEvidence(ran=False, tool="clang-tidy", reason="no unit", unbuilt=True, not_applicable="test code")
    assert row(clean, CodeqlEvidence(ran=True, tool="clang-tidy")) == YES
    assert row(clean, unbuilt) == UNCHECKED
    assert row(clean, excused) == NA
    assert row(failed, unbuilt) == NO  # a finding in the module still counts
    # evidence that says nothing of the module's units leaves the check's verdict
    assert row(clean, CodeqlEvidence(ran=False, reason="--skip-codeql given")) == YES


# --- a pull request's summary shows what the pull request can change, and decides like the record --


def test_summary_lists_only_rows_the_changed_files_can_reach():
    names = ("Svc/Foo", "Svc/Bar", "Svc/Far")
    base = {m: _doc(m, {"1.1": "YES", "1.4": "NO"}) for m in names}
    now = {m: _doc(m, {"1.1": "NO", "1.4": "YES"}) for m in names}
    uses = [rec(ev.DEPENDENCIES, module="Svc/Bar", modules=["Svc/Foo"]), rec(ev.DEPENDENCIES, module="Svc/Far")]
    text, facts = sm.build(now, base, uses, ["Svc/Foo/Foo.cpp", "docs/a.md", "README.md"], sha=SHA)
    assert {r["module"] for r in facts["changed_rows"]} == {"Svc/Foo", "Svc/Bar"}  # Bar is built with Foo
    assert {r["module"] for r in facts["unrelated_rows"]} == {"Svc/Far"}
    assert "Svc/Far" not in text
    # a changed build file no module owns reaches every module
    for path in ("cmake/API.cmake", "CMakeLists.txt"):
        _, facts = sm.build(now, base, uses, [path], sha=SHA)
        assert {r["module"] for r in facts["changed_rows"]} == set(names) and facts["unrelated_rows"] == []
    # documentation and CI configuration alone reach none
    quiet = ["docs/a.md", ".github/actions/spelling/expect.txt", ".gitignore", "LICENSE.txt", "README.md"]
    _, facts = sm.build(now, base, uses, quiet, sha=SHA)
    assert facts["changed_rows"] == [] and len(facts["unrelated_rows"]) == 6


def test_reach_follows_dependencies_whatever_their_order_and_keeps_what_it_cannot_rule_out():
    modules = ["Svc/Foo", "Svc/Top", "Svc/Far", "Fw/Test", "Svc/Ccsds"]
    chain = [
        rec(ev.UT_DEPENDENCIES, module="Svc/Foo", modules=["Fw/Test"]),
        rec(ev.DEPENDENCIES, module="Svc/Top", modules=["Svc/Foo"]),
        rec(ev.DEPENDENCIES, module="Svc/Far", modules=["Svc/Ccsds/Types"]),
    ]
    for order in (chain, chain[::-1]):
        assert sm.reach(["Fw/Test"], ["Fw/Test/x.cpp"], modules, order) == {"Fw/Test", "Svc/Foo", "Svc/Top"}
    # a directory below a module that has no checklist of its own belongs to that module
    assert sm.reach(["Svc/Ccsds"], ["Svc/Ccsds/Types/Hdr.hpp"], modules, chain) == {"Svc/Ccsds", "Svc/Far"}
    # a failed build or test may use what no record names, so it is not ruled out
    broken = [rec(ev.BUILD, "fail", module="Svc/Foo"), rec(ev.UNIT_TEST, "fail", module="Svc/Far")]
    assert sm.reach(["Fw/Test"], ["Fw/Test/x.cpp"], modules, [*broken, chain[2]]) == {"Fw/Test", "Svc/Foo", "Svc/Far"}
    # a file outside every module that a build may read reaches all of them
    for path in ("requirements.txt", "ci/tools.txt", "cmake/.settings"):
        assert sm.reach([], [path], modules, []) == set(modules)


def test_summary_decides_static_analysis_from_the_scan_it_is_given():
    def sarif(uri):
        result = {"ruleId": "r", "level": "warning", "message": {"text": "m"}}
        result["locations"] = [{"physicalLocation": {"artifactLocation": {"uri": uri}, "region": {"startLine": 3}}}]
        return {"runs": [{"tool": {"driver": {"name": "clang-tidy", "rules": []}}, "results": [result]}]}

    passed = {"id": "I4", "status": "pass", "failures": [], "detail": "0 finding(s) in module; threshold medium"}
    doc = checklist_doc("Svc/Foo", {}, checks={"I4": passed})
    # the run that filled the checklist read one platform's scan; the joined scan holds a finding
    assert sm.overlay(doc, [], sarif("Svc/Foo/Foo.cpp")).rows["3.37"].status == NO
    assert sm.overlay(doc, [], sarif("Svc/Bar/Bar.cpp")).rows["3.37"].status != NO
    assert sm.overlay(doc, [], None).rows["3.37"].status == "YES"
    # a failure the filling run recorded is not cleared by a scan that does not show it
    failed = {"id": "I4", "status": "fail", "failures": ["Svc/Foo/Foo.cpp:1: [high] r: m"], "detail": "1 finding(s)"}
    doc = checklist_doc("Svc/Foo", {}, checks={"I4": failed})
    assert sm.overlay(doc, [], sarif("Svc/Bar/Bar.cpp")).rows["3.37"].status == NO


def test_summary_can_require_that_nothing_differs_from_the_record(tmp_path):
    cur, base = tmp_path / "cur", tmp_path / "base"
    write_docs(cur, [_doc("Svc/Foo", {"1.4": "YES"})])
    write_docs(base, [_doc("Svc/Foo", {"1.4": "YES"})])
    args = ["summary", "--checklists", str(cur), "--baseline", str(base), "--sha", SHA, "-o", str(tmp_path / "s.md")]
    assert main([*args, "--expect-no-change"]) == 0
    write_docs(base, [_doc("Svc/Foo", {"1.4": "NO"})])
    assert main(args) == 0
    assert main([*args, "--expect-no-change"]) == 4
    assert main([*args[:3], "--baseline", str(tmp_path / "none"), *args[5:], "--expect-no-change"]) == 2
