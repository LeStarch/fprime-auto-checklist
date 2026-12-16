"""Local fixes applied to the vendored component-checks scripts (see VENDORED.md)."""

import json
import subprocess

import pytest

from fprime_auto_checklist.checks import (
    check_ci_status,
    check_coverage_threshold,
    check_hardware_run,
    check_include_dependencies,
    check_req_ports,
    check_sdd_sections,
)


def test_unknown_commit_inside_repo_is_not_an_ancestor(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert check_hardware_run.commit_is_ancestor("0123456abcdef", tmp_path) is False


def test_outside_repo_does_not_fail(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert check_hardware_run.commit_is_ancestor("0123456abcdef", tmp_path) is True


def test_ci_status_rejects_malformed_repo_and_sha(tmp_path):
    with pytest.raises(SystemExit):
        check_ci_status.main(["--module", str(tmp_path), "--repo", "../evil", "--sha", "abcdef1"])
    with pytest.raises(SystemExit):
        check_ci_status.main(["--module", str(tmp_path), "--repo", "owner/name", "--sha", "../x"])


_FPP = """module Dev {
  passive component Thing {
    sync input port go: Fw.Ping
    output port goComplete: Fw.Ping
    output port busOut: Drv.ByteStreamSend
  }
}
"""


def _module(tmp_path, sdd: str):
    (tmp_path / "Thing.fpp").write_text(_FPP)
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "sdd.md").write_text(sdd)
    return str(tmp_path)


_REQS = """# Thing

## Requirements

| ID | Requirement | Verification |
|---|---|---|
| REQ-1 | The go port shall start a transfer. | Unit Test |
"""


def test_r6_companion_and_sdd_description_cover_ports(tmp_path):
    sdd = (
        _REQS
        + """
## Ports

| Port | Kind | Type | Purpose |
|---|---|---|---|
| go | sync input | Fw.Ping | start |
| goComplete | output | Fw.Ping | |
| busOut | output | Drv.ByteStreamSend | frames to the bus driver |
"""
    )
    assert check_req_ports.main(["--module", _module(tmp_path, sdd)]) == 0


def test_r6_port_without_requirement_description_or_base_fails(tmp_path, capsys):
    sdd = (
        _REQS
        + """
## Ports

| Port | Kind | Type | Purpose |
|---|---|---|---|
| busOut | output | Drv.ByteStreamSend | |
"""
    )
    assert check_req_ports.main(["--module", _module(tmp_path, sdd)]) != 0
    out = capsys.readouterr().out
    assert "busOut" in out and "goComplete" not in out


def _i1_project(tmp_path, depends: str):
    """Project with a component including a framework header, an FPP-config header
    (found through a library include root) and a plain library header."""
    fw = tmp_path / "fprime"
    (fw / "Fw" / "Types").mkdir(parents=True)
    (fw / "Fw" / "Types" / "CMakeLists.txt").write_text("register_fprime_module()\n")
    (fw / "Fw" / "Types" / "Assert.hpp").write_text("")
    proj = tmp_path / "proj"
    lib = proj / "Lib"
    (lib / "Cfg").mkdir(parents=True)
    (lib / "Cfg" / "CMakeLists.txt").write_text("register_fprime_config()\n")
    (lib / "Cfg" / "Cfg.fpp").write_text("")
    (lib / "Util").mkdir()
    (lib / "Util" / "CMakeLists.txt").write_text("register_fprime_module()\n")
    (lib / "Util" / "Util.hpp").write_text("")
    comp = lib / "Comp" / "Thing"
    comp.mkdir(parents=True)
    (comp / "Thing.cpp").write_text(
        '#include "Fw/Types/Assert.hpp"\n#include "Cfg/Cfg.hpp"\n#include "Util/Util.hpp"\n'
    )
    (comp / "CMakeLists.txt").write_text(f"register_fprime_module(SOURCES Thing.cpp DEPENDS {depends})\n")
    cache = proj / "build-fprime-automatic-native"
    (cache / "Lib" / "Cfg").mkdir(parents=True)
    (cache / "Lib" / "Cfg" / "Cfg.hpp").write_text("")  # generated config header
    fpp_cache = cache / "Lib" / "Comp" / "Thing" / "fpp-cache"
    fpp_cache.mkdir(parents=True)
    (fpp_cache / "direct.txt").write_text(f"{lib / 'Cfg' / 'Cfg.fpp'}\n")
    (fpp_cache / "framework.txt").write_text("Fw_Comp\n")
    (cache / "locs.fpp").write_text("")
    import json

    (cache / "compile_commands.json").write_text(
        json.dumps(
            [
                {
                    "directory": str(cache),
                    "file": str(comp / "Thing.cpp"),
                    "command": f"c++ -I{proj} -I{fw} -I{cache} -I{lib} -I{cache / 'Lib' / 'Cfg' / '..'} -c {comp / 'Thing.cpp'}",
                }
            ]
        )
    )
    return comp, cache


def test_i1_build_cache_resolves_fpp_and_implicit_dependencies(tmp_path):
    comp, cache = _i1_project(tmp_path, "Lib_Util")
    assert check_include_dependencies.main(["--module", str(comp), "--build-cache", str(cache)]) == 0


def test_i1_build_cache_still_reports_undeclared_library(tmp_path, capsys):
    comp, cache = _i1_project(tmp_path, "Fw_Buffer")
    assert check_include_dependencies.main(["--module", str(comp), "--build-cache", str(cache)]) != 0
    out = capsys.readouterr().out
    assert "Lib_Util" in out and "Fw_Types" not in out and "Cfg" not in out


def test_u5_reads_fprime_util_summary_txt():
    assert check_coverage_threshold.line_percent_txt("lines: 98.7% (223 out of 226)\nbranches: 91.8%") == 98.7
    table = (
        "File   Lines  Exec  Cover  Missing\nX.cpp\n   226  223  98%  293\n"
        + "-" * 20
        + "\nTOTAL      226     223    98%\n"
    )
    assert check_coverage_threshold.line_percent_txt(table) == 98.67
    assert check_coverage_threshold.line_percent_txt("no coverage here") is None


def test_d9_accepts_a_cited_external_document_as_external_interface():
    text = "Reads shall follow datasheet 002-26764 Rev. *D command set. See also ICD 1234-A."
    cited = sorted({f"{m.group(1)} {m.group(2)}" for m in check_sdd_sections._EXTERNAL_DOC_RE.finditer(text)})
    assert cited == ["ICD 1234-A", "datasheet 002-26764 Rev. *D"]
    assert not check_sdd_sections._EXTERNAL_DOC_RE.search("the datasheet says nothing numbered here")


def test_d9_external_references_table(tmp_path):
    from fprime_auto_checklist.checks._sdd import load_sdd

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "sdd.md").write_text(
        "# X\n\n## External References\n\n| Document | Identifier / Revision | Type | Governs |\n|---|---|---|---|\n"
        "| Infineon CY15B102QN datasheet | 002-26764 Rev. *D | Datasheet | command set |\n"
        "| Bus ICD | ICD-1234 | ICD | framing |\n"
    )
    rows = check_sdd_sections.external_references_table(load_sdd(tmp_path))
    assert rows == ["Datasheet 002-26764 Rev. *D: Infineon CY15B102QN datasheet", "ICD ICD-1234: Bus ICD"]
    (tmp_path / "docs" / "sdd.md").write_text(
        "# X\n\n## External References\n\n| Document | Identifier | Type | Governs |\n|---|---|---|---|\n| None | - | - | no external interfaces |\n"
    )
    assert check_sdd_sections.external_references_table(load_sdd(tmp_path)) == []
    (tmp_path / "docs" / "sdd.md").write_text("# X\n\nNo tables here.\n")
    assert check_sdd_sections.external_references_table(load_sdd(tmp_path)) is None


def _ci_runs(tmp_path, runs):
    path = tmp_path / "runs.json"
    path.write_text(json.dumps({"check_runs": runs}), encoding="utf-8")
    return path


def test_ci_status_leaves_out_workflow_run_checks_about_other_commits(tmp_path, monkeypatch):
    for name in ("GITHUB_RUN_ID", "FPRIME_CHECKLIST_CI_EVENTS", "FPRIME_CHECKLIST_CI_WORKFLOWS"):
        monkeypatch.delenv(name, raising=False)
    url = "https://github.com/o/r/actions/runs"
    build = {"name": "build", "status": "completed", "conclusion": "success", "html_url": f"{url}/7/job/1"}
    summary = {"name": "Post summary", "status": "queued", "details_url": f"{url}/8/job/2"}
    soak = {"name": "Soak", "status": "completed", "conclusion": "failure", "html_url": f"{url}/9/job/3"}

    def wf(run_id, name, event, conclusion="success", status="completed", created="2026-01-02T21:00:00Z"):
        return {
            "id": run_id,
            "name": name,
            "event": event,
            "status": status,
            "conclusion": conclusion if status == "completed" else None,
            "created_at": created,
        }

    events = [
        wf(7, "Framework", "push"),
        wf(8, "Summary", "workflow_run", status="queued"),
        wf(9, "Soak", "schedule", "failure"),
    ]
    base = ["--module", str(tmp_path), "--repo", "o/r", "--sha", "abcdef1", "--json-output", str(tmp_path / "o.json")]

    def run(checks, workflow_runs, *more):
        path = tmp_path / "runs.json"
        path.write_text(json.dumps({"check_runs": checks, "workflow_runs": workflow_runs}), encoding="utf-8")
        return check_ci_status.main(base + ["--check-runs-json", str(path), *more])

    assert run([build, summary], []) != 0  # a job of a run not in the list read is counted
    assert run([build, summary], events[:2]) == 0
    assert run([build, summary, soak], events) != 0  # a failing scheduled check still counts
    assert run([build, summary], events) != 0  # as does its workflow run alone
    assert run([summary], [events[1]]) != 0  # nothing left is no evidence
    # A project names the events that start its CI: a workflow on its own schedule is not part of it.
    monkeypatch.setenv("FPRIME_CHECKLIST_CI_EVENTS", "push, workflow_dispatch")
    assert run([build, summary, soak], events) == 0
    assert run([build, dict(build, name="test", conclusion="failure")], events) != 0
    assert run([soak], events[1:]) != 0  # nothing left is no evidence
    with pytest.raises(SystemExit):
        run([build], events, "--events", "push,workflow-dispatch")
    # A workflow run decides even with no job: waiting, or ended before one started.
    assert run([build], [*events, wf(10, "Ref", "workflow_dispatch", status="pending")]) != 0
    assert run([build], [*events, wf(10, "Ref", "workflow_dispatch", "startup_failure")]) != 0
    assert run([build], [*events, wf(10, "Ref", "workflow_dispatch", "cancelled")]) != 0
    # The latest run of a workflow decides: a re-dispatch clears an earlier failure.
    old = wf(6, "Framework", "workflow_dispatch", "failure", created="2026-01-01T21:00:00Z")
    old_job = dict(build, conclusion="failure", html_url=f"{url}/6/job/9")
    assert run([build, old_job], [*events, old]) == 0
    assert run([build, old_job], [events[1], dict(old, created_at="2026-01-03T21:00:00Z"), events[0]]) != 0
    # Named workflows are the commit's CI: each needs a run, and no other counts.
    assert run([build], events, "--workflow", "Framework") == 0
    assert run([build], events, "--workflow", "Framework", "--workflow", "Ref") != 0
    monkeypatch.setenv("FPRIME_CHECKLIST_CI_WORKFLOWS", "Framework\n  Ref\n")
    assert run([build], events) != 0
    assert run([build], [*events, wf(10, "Ref", "workflow_dispatch")]) == 0
    assert run([build], [*events, wf(10, "Ref", "workflow_dispatch"), wf(11, "Lint", "push", "failure")]) == 0
    monkeypatch.delenv("FPRIME_CHECKLIST_CI_WORKFLOWS")
    assert run([build], [*events, wf(11, "Lint", "push", "failure")]) != 0
    # A check posted through the API (a run in another repository) always counts, the latest of a name.
    there = "https://github.com/else/where/actions/runs/9/job/1"
    outside = {"id": 1, "name": "External CI: x", "status": "completed", "conclusion": "failure", "details_url": there}
    assert run([build, outside], events) != 0
    assert run([build, dict(outside, conclusion="neutral")], events) == 0
    assert run([build, outside, dict(outside, id=2, conclusion="success")], events) == 0
    # The workflow doing the checking is left out, with its earlier runs.
    mine = [
        wf(20, "Checks", "workflow_dispatch", status="in_progress"),
        wf(19, "Checks", "workflow_dispatch", "failure"),
    ]
    assert run([build], [*events, *mine]) != 0
    assert run([build], [*events, *mine], "--ignore-run", "20") == 0


def test_ci_status_reads_the_commit_once_per_job(tmp_path, monkeypatch):
    calls = []

    def pages(url, key, token):
        calls.append(key)
        return []

    monkeypatch.setattr(check_ci_status, "_pages", pages)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    first = check_ci_status.fetch("o/r", "abcdef1", "t")
    assert check_ci_status.fetch("o/r", "abcdef1", "t") == first == {"check_runs": [], "workflow_runs": []}
    assert calls == ["check_runs", "workflow_runs"]
    assert [p.name for p in tmp_path.iterdir()] == ["fprime-checklist-ci-o_r-abcdef1.json"]


def test_ci_status_ignores_the_checking_run(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    own = {
        "name": "Component Checks",
        "status": "in_progress",
        "html_url": "https://github.com/o/r/actions/runs/123/job/9",
    }
    other = {
        "name": "build",
        "status": "completed",
        "conclusion": "success",
        "html_url": "https://github.com/o/r/actions/runs/1234/job/1",
    }
    out = tmp_path / "out.json"
    base = ["--module", str(tmp_path), "--repo", "o/r", "--sha", "abcdef1", "--json-output", str(out)]
    # Without the run id, the unfinished job fails the check.
    assert check_ci_status.main(base + ["--check-runs-json", str(_ci_runs(tmp_path, [own, other]))]) != 0
    # With it, only that run's checks are left out (123 is not a prefix match of 1234).
    assert (
        check_ci_status.main(base + ["--ignore-run", "123", "--check-runs-json", str(_ci_runs(tmp_path, [own, other]))])
        == 0
    )
    unfinished = dict(other, status="queued")
    assert (
        check_ci_status.main(
            base + ["--ignore-run", "123", "--check-runs-json", str(_ci_runs(tmp_path, [own, unfinished]))]
        )
        != 0
    )
    # The checking run alone is no evidence that CI passes.
    assert (
        check_ci_status.main(base + ["--ignore-run", "123", "--check-runs-json", str(_ci_runs(tmp_path, [own]))]) != 0
    )
    # The default comes from the environment.
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    assert check_ci_status.main(base + ["--check-runs-json", str(_ci_runs(tmp_path, [own, other]))]) == 0
    with pytest.raises(SystemExit):
        check_ci_status.main(base + ["--ignore-run", "../x"])


def test_ci_status_latest_attempt_of_a_job_decides(tmp_path, monkeypatch):
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    url = "https://github.com/o/r/actions/runs/77/job/"
    first = {"id": 1, "name": "build", "status": "completed", "conclusion": "failure", "html_url": url + "1"}
    again = {"id": 2, "name": "build", "status": "completed", "conclusion": "success", "html_url": url + "2"}
    base = ["--module", str(tmp_path), "--repo", "o/r", "--sha", "abcdef1", "--json-output", str(tmp_path / "o.json")]
    assert check_ci_status.main(base + ["--check-runs-json", str(_ci_runs(tmp_path, [first, again]))]) == 0
    worse = dict(first, id=3)
    assert check_ci_status.main(base + ["--check-runs-json", str(_ci_runs(tmp_path, [again, worse]))]) != 0
