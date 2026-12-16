"""End-to-end run on the Widget fixture with CodeQL skipped or pre-computed."""

import json
import os
import subprocess
import sys
from pathlib import Path

from fprime_auto_checklist import cli

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_run_skip_codeql_writes_checklist(tmp_path):
    # Copied out of this git checkout so the fixture's hardware-run record
    # (fake commit id) is judged as it would be in a plain source tree.
    project, _widget = _copy_widget(tmp_path)
    out = tmp_path / "checklist.md"
    rc = cli.main(
        [
            "run",
            "--project",
            str(project),
            "--module",
            "Svc/Widget",
            "--skip-codeql",
            "-o",
            str(out),
            "--json-output",
            str(tmp_path / "r.json"),
            "--owner",
            "Widget Team",
        ]
    )
    assert rc == 1  # the fixture carries deliberate failures (D3, D4, D5, I1)
    text = out.read_text(encoding="utf-8")
    assert "**Component Name:** Widget" in text
    assert "**Component Owner:** Widget Team" in text
    assert text.count("\n| ") >= 73
    assert "| 2.12 |" in text and "OrphanContainer" in text
    assert "| 3.21 |" in text and "CL-1" in text
    assert "## Hand-off" in text
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert len(data["items"]) == 73
    assert data["codeql"]["ran"] is False
    assert data["checks"]["SDD"]["status"] == "pass"
    statuses = {i["id"]: i["status"] for i in data["items"]}
    assert statuses["2.12"] == "NO" and statuses["3.3"] == "UNCHECKED" and statuses["5.3"] == "YES"
    assert (tmp_path / "checklist.md.work" / "checks.log").is_file()


def test_run_with_prebuilt_sarif(tmp_path):
    sarif = tmp_path / "pre.sarif"
    sarif.write_text(
        json.dumps(
            {
                "runs": [
                    {
                        "tool": {
                            "driver": {"rules": [{"id": "cpp/fprime/no-printf"}, {"id": "cpp/fprime/float-equality"}]}
                        },
                        "results": [
                            {
                                "ruleId": "cpp/fprime/no-printf",
                                "level": "warning",
                                "message": {"text": "printf"},
                                "locations": [
                                    {
                                        "physicalLocation": {
                                            "artifactLocation": {"uri": "Svc/Widget/Widget.cpp"},
                                            "region": {"startLine": 4},
                                        }
                                    }
                                ],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "c.md"
    cli.main(
        [
            "run",
            "--project",
            str(FIXTURES),
            "--module",
            "Svc/Widget",
            "--sarif",
            str(sarif),
            "-o",
            str(out),
            "--json-output",
            str(tmp_path / "r.json"),
        ]
    )
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    statuses = {i["id"]: i["status"] for i in data["items"]}
    assert statuses["3.35"] == "NO" and statuses["3.9"] == "YES"
    assert statuses["3.3"] == "UNCHECKED"  # rule not part of this SARIF
    assert data["checks"]["I4"]["status"] == "fail"  # static analysis consumes the same SARIF


def test_codeql_license_gate_blocks_fixture_without_license(tmp_path):
    out = tmp_path / "c.md"
    cli.main(
        [
            "run",
            "--project",
            str(FIXTURES),
            "--module",
            "Svc/Widget",
            "-o",
            str(out),
            "--json-output",
            str(tmp_path / "r.json"),
        ]
    )
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert data["codeql"]["ran"] is False and "OSI" in data["codeql"]["reason"]


def test_missing_module_is_usage_error(tmp_path):
    assert (
        cli.main(
            ["run", "--project", str(FIXTURES), "--module", "Svc/Nope", "--skip-codeql", "-o", str(tmp_path / "c.md")]
        )
        == 2
    )


def test_items_and_license_subcommands(capsys, tmp_path):
    assert cli.main(["items"]) == 0
    assert capsys.readouterr().out.count("\n| ") == 73
    assert cli.main(["license-check", "--project", str(tmp_path)]) == 1
    assert cli.main(["license-check", "--project", str(tmp_path), "--codeql-license-ack", "open-source"]) == 0


def test_check_scripts_run_as_modules():
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "fprime_auto_checklist.checks.check_req_commands",
            "--module",
            str(FIXTURES / "Svc/Widget"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PYTHONPATH": str(FIXTURES.parent.parent / "src")},
    )
    assert proc.returncode == 0 and proc.stdout.startswith("PASS [R1]")


def _sarif_with_printf():
    return {
        "runs": [
            {
                "tool": {"driver": {"rules": [{"id": "cpp/fprime/no-printf"}]}},
                "results": [
                    {
                        "ruleId": "cpp/fprime/no-printf",
                        "message": {"text": "printf"},
                        "locations": [
                            {
                                "physicalLocation": {
                                    "artifactLocation": {"uri": "Svc/Widget/Widget.cpp"},
                                    "region": {"startLine": 4},
                                }
                            }
                        ],
                    }
                ],
            }
        ]
    }


def test_non_normalised_module_path_scopes_sarif_correctly(tmp_path):
    sarif = tmp_path / "pre.sarif"
    sarif.write_text(json.dumps(_sarif_with_printf()), encoding="utf-8")
    rc = cli.main(
        [
            "run",
            "--project",
            str(FIXTURES),
            "--module",
            "Svc/../Svc/Widget",
            "--sarif",
            str(sarif),
            "-o",
            str(tmp_path / "c.md"),
            "--json-output",
            str(tmp_path / "r.json"),
        ]
    )
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert data["module"] == "Svc/Widget"
    assert {i["id"]: i["status"] for i in data["items"]}["3.35"] == "NO"
    assert rc == cli.EXIT_ITEMS_FAILED


def test_module_outside_project_is_usage_error(tmp_path):
    outside = tmp_path / "Elsewhere"
    outside.mkdir()
    rc = cli.main(
        ["run", "--project", str(FIXTURES), "--module", str(outside), "--skip-codeql", "-o", str(tmp_path / "c.md")]
    )
    assert rc == cli.EXIT_USAGE


def test_codeql_requested_but_unavailable_exits_3(tmp_path):
    rc = cli.main(["run", "--project", str(FIXTURES), "--module", "Svc/Widget", "-o", str(tmp_path / "c.md")])
    assert rc == cli.EXIT_CODEQL_UNAVAILABLE


def _copy_widget(tmp_path):
    import shutil

    project = tmp_path / "proj"
    shutil.copytree(FIXTURES, project)
    return project, project / "Svc" / "Widget"


def _statuses(project, tmp_path):
    cli.main(
        [
            "run",
            "--project",
            str(project),
            "--module",
            "Svc/Widget",
            "--skip-codeql",
            "-o",
            str(tmp_path / "c.md"),
            "--json-output",
            str(tmp_path / "r.json"),
        ]
    )
    data = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    return {i["id"]: i["status"] for i in data["items"]}


def test_pattern_drift_missing_sdd(tmp_path):
    """Composite-check failure patterns must still match the vendored scripts' messages."""
    project, widget = _copy_widget(tmp_path)
    (widget / "docs" / "sdd.md").unlink()
    statuses = _statuses(project, tmp_path)
    for item in ("1.7", "2.1", "2.2", "2.7", "2.8", "2.10", "2.15"):
        assert statuses[item] == "NO", item
    assert statuses["1.1"] == "REVIEW"  # requirement coverage is a reviewer judgement, SDD or not


def test_pattern_drift_diagrams(tmp_path):
    project, widget = _copy_widget(tmp_path)
    sdd = widget / "docs" / "sdd.md"
    text = sdd.read_text(encoding="utf-8")
    assert "```mermaid" in text
    text = "\n".join(
        line
        for line in text.splitlines()
        if "mermaid" not in line and "sequenceDiagram" not in line and "-->" not in line and "->>" not in line
    )
    sdd.write_text(text, encoding="utf-8")
    statuses = _statuses(project, tmp_path)
    assert statuses["2.2"] == "NO" and statuses["2.7"] == "NO"
    assert statuses["1.4"] == "REVIEW" and statuses["1.6"] == "REVIEW"
    assert statuses["1.7"] == "YES"


def test_run_build_without_deployment_still_runs_c1(tmp_path, monkeypatch):
    """Round 13: ``run --build`` with no ``--deployment`` is how checklists are regenerated; C1 (5.2)
    must still be asked, to answer from the list of CI-built deployments."""
    from fprime_auto_checklist import runner
    from fprime_auto_checklist.checks import check_topology_build

    project, _widget = _copy_widget(tmp_path)
    calls = []
    real = runner._invoke

    def invoke(module, argv, records_file, log):
        calls.append((module.__name__.rsplit(".", 1)[-1], list(argv)))
        if module in (runner.check_build_warnings, runner.check_leaks, runner.check_coverage_threshold):
            return  # the checks that build are not what is under test
        real(module, argv, records_file, log)

    monkeypatch.setattr(runner, "_invoke", invoke)
    out = tmp_path / "r.json"
    cli.main(
        ["run", "--project", str(project), "--module", "Svc/Widget", "--skip-codeql", "--build"]
        + ["-o", str(tmp_path / "c.md"), "--json-output", str(out)]
    )
    c1 = [argv for name, argv in calls if name == "check_topology_build"]
    assert len(c1) == 1 and "--deployment" not in c1[0]
    data = json.loads(out.read_text(encoding="utf-8"))
    assert "C1" in data["checks"]  # C1 ran and left a record: 5.2 is not left without evidence
    assert check_topology_build.__name__.endswith("check_topology_build")


def test_git_calls_ignore_git_environment(tmp_path, monkeypatch):
    """Round 13: ``GIT_DIR`` and the like in the caller's environment must not point the tool's git
    at another repository."""
    from fprime_auto_checklist import runner
    from fprime_auto_checklist.checks import _git, _topology

    def git(*arguments, cwd):
        subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, env=_git.environment())

    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    here, other = tmp_path / "here", tmp_path / "other"
    for repository in (here, other):
        (repository / "build-artifacts").mkdir(parents=True)
        git("init", "-q", cwd=repository)
    (here / "build-artifacts" / "s.fpp").write_text("module M { }\n")
    git("add", "-A", cwd=here)
    git(*identity, "commit", "-qm", "here", cwd=here)
    git(*identity, "commit", "-qm", "other", "--allow-empty", cwd=other)
    head = runner._git_head(here)
    tracked = _topology._tracked(here / "build-artifacts")
    assert head and tracked is True
    for name, value in [
        ("GIT_DIR", str(other / ".git")),
        ("GIT_WORK_TREE", str(other)),
        ("GIT_INDEX_FILE", str(other / ".git" / "index")),
        ("GIT_CEILING_DIRECTORIES", str(tmp_path)),
    ]:
        monkeypatch.setenv(name, value)
    assert (
        _git.environment().keys().isdisjoint({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_CEILING_DIRECTORIES"})
    )
    assert runner._git_head(here) == head
    assert _topology._tracked(here / "build-artifacts") is True
    assert _topology._tracked(other / "build-artifacts") is False


def test_no_git_call_bypasses_the_helper():
    """Every git call goes through ``checks/_git.py``, the one place that strips ``GIT_*``."""
    source = Path(cli.__file__).resolve().parent
    offenders = [
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if path.name != "_git.py" and ('["git"' in path.read_text() or "'git'" in path.read_text())
    ]
    assert offenders == []


def test_run_with_evidence_decides_build_level_rows(tmp_path):
    project, _widget = _copy_widget(tmp_path)
    sha = "a" * 40
    records = [
        {"schema": 1, "kind": "leak", "status": "pass", "module": "Svc/Widget", "sha": sha, "detail": "clean"},
        {"schema": 1, "kind": "coverage", "status": "pass", "module": "Svc/Widget", "sha": sha, "percent": 50.0},
        {"schema": 1, "kind": "build", "status": "pass", "module": "Svc/Widget", "sha": "b" * 40},
    ]
    evidence = tmp_path / "ev.jsonl"
    evidence.write_text("".join(json.dumps(r) + "\n" for r in records))
    out = tmp_path / "r.json"
    args = ["run", "--project", str(project), "--module", "Svc/Widget", "--skip-codeql", "--sha", sha]
    cli.main(args + ["--evidence", str(evidence), "-o", str(tmp_path / "c.md"), "--json-output", str(out)])
    doc = json.loads(out.read_text())
    status = {i["id"]: i["status"] for i in doc["items"]}
    assert status["4.4"] == "YES"  # leak record
    assert status["4.5"] == "NO"  # 50% < 80%
    assert status["3.2"] == "UNCHECKED"  # the build record is of another commit
    assert status["5.2"] == "UNCHECKED"  # no deployment evidence, and the built-in list is not consulted
    assert [r["kind"] for r in doc["evidence"]] == ["leak", "coverage"]
