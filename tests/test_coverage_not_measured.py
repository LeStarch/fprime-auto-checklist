"""U5: coverage that was not produced is 'not measured' (UNCHECKED), never 0%."""

import json
import os
import stat

import pytest

from fprime_auto_checklist.checks import check_coverage_threshold as cov

TABLE = "File  Lines  Exec  Cover\nComp.cpp  {total}  {hit}  {pct}%\n----\nTOTAL  {total}  {hit}  {pct}%\n----\n"
GCOV_CRASH = """[100%] Built target Lib_Comp_ut_exe
(INFO) Reading coverage data...
(ERROR) GCOV produced the following errors processing /proj/build/Comp.cpp.gcda:
Exception was >>GCOV returncode was -11 (exited by signal).
RuntimeError: GCOV produced the following errors processing /proj/build/Comp.cpp.gcda:
"""


@pytest.fixture
def module(tmp_path, monkeypatch):
    """A module whose ``fprime-util check --coverage`` behaves as the test dictates."""
    comp = tmp_path / "Lib" / "Comp"
    comp.mkdir(parents=True)
    bindir = tmp_path / "fakebin"
    bindir.mkdir()
    util = bindir / "fprime-util"
    util.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        f"here = {str(tmp_path)!r}\n"
        "assert sys.argv[1:] == ['check', '--coverage'], sys.argv\n"
        "summary = os.path.join(here, 'summary.txt')\n"
        "if os.path.exists(summary):\n"
        "    os.makedirs('coverage', exist_ok=True)\n"
        "    open(os.path.join('coverage', 'summary.txt'), 'w').write(open(summary).read())\n"
        "sys.stdout.write(open(os.path.join(here, 'output.txt')).read())\n"
        "sys.exit(int(open(os.path.join(here, 'exit.txt')).read()))\n"
    )
    gcovr = bindir / "gcovr"  # a bare gcovr would report 0 lines: it must not be consulted
    gcovr.write_text(f"#!/bin/sh\ntouch {tmp_path}/gcovr-was-run\nexit 0\n")
    for script in (util, gcovr):
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")

    def run(output="", code=0, summary=None, extra=()):
        (tmp_path / "output.txt").write_text(output)
        (tmp_path / "exit.txt").write_text(str(code))
        if summary is None:
            (tmp_path / "summary.txt").unlink(missing_ok=True)
        else:
            (tmp_path / "summary.txt").write_text(summary)
        records = tmp_path / "records.jsonl"
        records.unlink(missing_ok=True)
        code = cov.main(["--module", str(comp), "--json-output", str(records), *extra])
        assert not (tmp_path / "gcovr-was-run").exists()
        return code, json.loads(records.read_text())

    return comp, run


def test_no_summary_after_a_zero_exit_is_not_measured(module):
    _, run = module
    code, record = run(GCOV_CRASH, 0)
    assert code == 0 and record["status"] == "skip" and record["failures"] == []
    assert record["detail"].startswith("coverage not measured:")
    assert "wrote no coverage/summary.txt" in record["detail"]
    assert "GCOV returncode was -11" in record["detail"]
    assert "0.00%" not in record["detail"]


def test_a_summary_left_by_an_earlier_run_is_not_this_runs_coverage(module):
    comp, run = module
    (comp / "coverage").mkdir()
    (comp / "coverage" / "summary.txt").write_text(TABLE.format(total=200, hit=190, pct=95))
    code, record = run(GCOV_CRASH, 0)
    assert record["status"] == "skip" and "not measured" in record["detail"]


def test_a_summary_that_counts_no_lines_is_not_measured(module):
    _, run = module
    code, record = run("", 0, summary=TABLE.format(total=0, hit=0, pct=0))
    assert record["status"] == "skip" and "holds no line count" in record["detail"]


def test_measured_coverage_above_the_threshold_passes(module):
    _, run = module
    code, record = run("lines: 93.2% (3479 out of 3733)\n", 0, summary=TABLE.format(total=3733, hit=3479, pct=93))
    assert code == 0 and record["status"] == "pass" and "93.20%" in record["detail"]


def test_measured_coverage_below_the_threshold_still_fails(module):
    _, run = module
    code, record = run("", 0, summary=TABLE.format(total=200, hit=100, pct=50))
    assert code == 1 and record["status"] == "fail" and "50.00% is below" in record["failures"][0]


def test_measured_zero_percent_still_fails(module):
    _, run = module
    code, record = run("", 0, summary=TABLE.format(total=200, hit=0, pct=0))
    assert code == 1 and record["status"] == "fail" and "0.00% is below" in record["failures"][0]


def test_a_failing_check_run_is_a_failure(module):
    _, run = module
    code, record = run("[  FAILED  ] Comp.Nominal\n", 1)
    assert code == 1 and "'fprime-util check --coverage' failed" in record["failures"][0]


def test_existing_summaries_without_lines_are_not_measured(tmp_path):
    records = tmp_path / "records.jsonl"
    empty_txt = tmp_path / "summary.txt"
    empty_txt.write_text("no coverage here\n")
    assert cov.main(["--module", str(tmp_path), "--summary-txt", str(empty_txt), "--json-output", str(records)]) == 0
    empty_json = tmp_path / "summary.json"
    empty_json.write_text(json.dumps({"line_total": 0, "line_covered": 0, "line_percent": 0.0}))
    assert cov.main(["--module", str(tmp_path), "--summary-json", str(empty_json), "--json-output", str(records)]) == 0
    low_json = tmp_path / "low.json"
    low_json.write_text(json.dumps({"line_total": 10, "line_covered": 1}))
    assert cov.main(["--module", str(tmp_path), "--summary-json", str(low_json), "--json-output", str(records)]) == 1
    first, second, third = (json.loads(row) for row in records.read_text().splitlines())
    assert first["status"] == second["status"] == "skip" and third["status"] == "fail"
    assert "not measured" in first["detail"] and "not measured" in second["detail"]


def test_a_print_summary_of_zero_lines_is_not_measured(tmp_path):
    """Review round 2, row 6: ``lines: 0.0% (0 out of 0)`` measured nothing."""
    assert cov.line_percent_txt("lines: 0.0% (0 out of 0)\n") is None
    assert cov.line_percent_txt("lines: 100.0% (0 out of 0)\nbranches: 50.0% (1 out of 2)\n") is None
    assert cov.line_percent_txt("lines: 0.0% (0 out of 12)\n") == 0.0  # measured, and nothing ran
    assert cov.line_percent_txt("lines: 98.7% (76 out of 77)\n") == 98.7
    records = tmp_path / "records.jsonl"
    summary = tmp_path / "summary.txt"
    for text, code in (("lines: 0.0% (0 out of 0)\n", 0), ("lines: 0.0% (0 out of 12)\n", 1)):
        summary.write_text(text)
        assert (
            cov.main(["--module", str(tmp_path), "--summary-txt", str(summary), "--json-output", str(records)]) == code
        )
    first, second = (json.loads(row) for row in records.read_text().splitlines())
    assert first["status"] == "skip" and "not measured" in first["detail"]
    assert second["status"] == "fail"


@pytest.mark.parametrize(
    "text",
    [
        "[]",
        '"98%"',
        "null",
        "12",
        '{"line_total":10,"line_covered":20}',
        '{"line_total":10,"line_covered":-1}',
        '{"line_total":-10,"line_covered":-20}',
        '{"line_total":"ten","line_covered":5}',
        '{"line_total":[10],"line_covered":5}',
        '{"line_total":10,"line_covered":null}',
        '{"line_total":10}',
        '{"line_total":true,"line_covered":true}',
        '{"line_total":10.5,"line_covered":10.5}',
        '{"line_percent":200.0}',
        '{"line_percent":-1}',
        '{"line_percent":"high"}',
        '{"line_percent":NaN}',
    ],
)
def test_a_malformed_json_summary_is_not_measured(tmp_path, text):
    """Review round 3, row 7: a summary that is not a count of lines measured nothing."""
    records = tmp_path / "records.jsonl"
    summary = tmp_path / "summary.json"
    summary.write_text(text)
    assert cov.main(["--module", str(tmp_path), "--summary-json", str(summary), "--json-output", str(records)]) == 0
    record = json.loads(records.read_text().splitlines()[-1])
    assert record["status"] == "skip" and "not measured" in record["detail"]


def test_a_well_formed_json_summary_is_still_judged(tmp_path):
    records = tmp_path / "records.jsonl"
    summary = tmp_path / "summary.json"
    for text, code in (
        ('{"line_total":10,"line_covered":10}', 0),
        ('{"line_total":10,"line_covered":1}', 1),
        ('{"line_total":10,"line_covered":0}', 1),
        ('{"line_total":8,"line_covered":1,"line_percent":12.5}', 1),
        ('{"line_total":8,"line_covered":8,"line_percent":100}', 0),
    ):
        summary.write_text(text)
        assert (
            cov.main(["--module", str(tmp_path), "--summary-json", str(summary), "--json-output", str(records)]) == code
        ), text
    assert [json.loads(row)["status"] for row in records.read_text().splitlines()] == [
        "pass",
        "fail",
        "fail",
        "fail",
        "pass",
    ]


def test_impossible_text_counts_are_not_measured():
    assert cov.line_percent_txt("TOTAL 10 20 200%\n") is None
    assert cov.line_percent_txt("lines: 200.0% (20 out of 10)\n") is None
    assert cov.line_percent_txt("lines: 250.0%\n") is None
    assert cov.line_percent_txt("TOTAL 10 10 100%\n") == 100.0


@pytest.mark.parametrize(
    "text",
    [
        "lines: ...%\n",
        "lines: 1.2.3%\n",
        "lines: 95.0% (0 out of 10)\n",
        "lines: 95.0% (9 out of 10)\n",
        "lines: .%\n",
        "lines: 95.0% (10 out of)\n",
        "lines: 95.0% and more\n",
        "lines: 95.0%\nlines: 10.0%\n",
        "lines: 1e2%\n",
        "lines: -5%\n",
        "TOTAL 10 5 90%\n",
        "TOTAL 10 5\n",
        "TOTAL ten 5 50%\n",
        "TOTAL 10 5 50%\nTOTAL 10 10 100%\n",
        "",
    ],
)
def test_a_malformed_text_summary_is_not_measured(tmp_path, text):
    """Review round 4, row 6: no exception, and no percentage the counts do not give."""
    assert cov.line_percent_txt(text) is None
    records = tmp_path / "records.jsonl"
    summary = tmp_path / "summary.txt"
    summary.write_text(text)
    assert cov.main(["--module", str(tmp_path), "--summary-txt", str(summary), "--json-output", str(records)]) == 0
    record = json.loads(records.read_text().splitlines()[-1])
    assert record["status"] == "skip" and "not measured" in record["detail"]


@pytest.mark.parametrize(
    "text",
    ["{", "", "not json", '{"line_total":10,"line_covered":5,"line_percent":95.0}', "[" * 100000, "\xff\xfe"],
)
def test_an_unparseable_or_contradictory_json_summary_is_not_measured(tmp_path, text):
    records = tmp_path / "records.jsonl"
    summary = tmp_path / "summary.json"
    summary.write_bytes(text.encode("latin-1"))
    assert cov.main(["--module", str(tmp_path), "--summary-json", str(summary), "--json-output", str(records)]) == 0
    record = json.loads(records.read_text().splitlines()[-1])
    assert record["status"] == "skip" and "not measured" in record["detail"]


def test_a_missing_summary_file_is_not_measured(tmp_path):
    records = tmp_path / "records.jsonl"
    for flag in ("--summary-json", "--summary-txt"):
        assert cov.main(["--module", str(tmp_path), flag, str(tmp_path / "absent"), "--json-output", str(records)]) == 0
        assert json.loads(records.read_text().splitlines()[-1])["status"] == "skip"


def test_well_formed_text_summaries_are_still_judged():
    assert cov.line_percent_txt("lines: 95.0% (95 out of 100)\n") == 95.0
    assert cov.line_percent_txt("lines: 0.0% (0 out of 12)\n") == 0.0
    assert cov.line_percent_txt("lines: 33.3% (1 out of 3)\nbranches: 1.0% (1 out of 100)\n") == 33.3
    assert cov.line_percent_txt("File  Lines Exec Cover\nTOTAL 3 1 33%\n") == 33.33


# Review round 5, row 9: a percentage with no counts, and two rows that disagree.
@pytest.mark.parametrize(
    "text",
    [
        "lines: 95.0%\n",
        "lines: 100%\nbranches: 50.0% (1 out of 2)\n",
        "TOTAL 1 1 100%\nlines: 0.0% (0 out of 5)\n",
        "TOTAL 5 5 100%\nlines: 0.0% (0 out of 5)\n",
        "TOTAL 10 9 90%\nlines: 90.0% (90 out of 100)\n",
        "TOTAL 10 9 90%\nlines: 90.0%\n",
        "TOTAL 10 9 90%\nlines: 90.0% (9 out of 10)\nlines: 90.0% (9 out of 10)\n",
        "TOTAL 10 9 90%\nlines: junk\n",
    ],
)
def test_a_text_summary_without_counts_or_with_rows_that_disagree_is_not_measured(tmp_path, text):
    assert cov.line_percent_txt(text) is None
    summary = tmp_path / "summary.txt"
    summary.write_text(text)
    records = tmp_path / "records.jsonl"
    cov.main(["--module", str(tmp_path), "--summary-txt", str(summary), "--json-output", str(records)])
    assert json.loads(records.read_text().splitlines()[-1])["status"] == "skip"


@pytest.mark.parametrize(
    "doc",
    [
        {"line_percent": 95},
        {"line_percent": 100.0},
        {"line_percent": 95, "line_total": 10},
        {"line_percent": 95, "line_covered": 10},
        {"line_percent": 95, "branch_total": 4, "branch_covered": 4},
    ],
)
def test_a_json_summary_without_counts_is_not_measured(tmp_path, doc):
    assert cov.line_percent(doc) is None
    summary = tmp_path / "summary.json"
    summary.write_text(json.dumps(doc))
    records = tmp_path / "records.jsonl"
    cov.main(["--module", str(tmp_path), "--summary-json", str(summary), "--json-output", str(records)])
    assert json.loads(records.read_text().splitlines()[-1])["status"] == "skip"


def test_summaries_whose_rows_agree_are_still_judged():
    assert cov.line_percent_txt("TOTAL 10 9 90%\nlines: 90.0% (9 out of 10)\n") == 90.0
    assert cov.line_percent_txt("TOTAL 226 223 98%\n") == 98.67
    assert cov.line_percent_txt("lines: 98.7% (223 out of 226)\nbranches: 91.8%\n") == 98.7
    assert cov.line_percent({"line_total": 10, "line_covered": 9, "line_percent": 90.0}) == 90.0
    assert cov.line_percent({"line_total": 10, "line_covered": 9}) == 90.0
