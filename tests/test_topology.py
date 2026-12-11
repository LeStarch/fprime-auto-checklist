"""C1 (row 5.2): a component counts as added to a topology when a CI-built deployment instantiates it."""

import json
from pathlib import Path

from fprime_auto_checklist.checks import _topology, check_topology_build

_WORKFLOW = """jobs:
  build:
    steps:
      - name: Build
        working-directory: "Deployments"
        run: |
          fprime-util generate
          fprime-util build
"""
_COMPONENT = "module Svc {{\n  passive component {name} {{\n  }}\n}}\n"
_SUB = """module Sub {
  instance thing: Svc.Thing base id 0x100
  # instance ghost: Svc.Ghost base id 0x200
  topology Subtopology {
    instance thing
  }
}
"""
_DEPLOYMENT = """module Dep {
  instance other: Svc.Other base id 0x300
  deployment topology Dep {
    instance Sub.Subtopology
    instance other
  }
}
"""


def _repo(tmp_path: Path, workflow: str = _WORKFLOW) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text(workflow)
    (tmp_path / "settings.ini").write_text("[fprime]\n")
    for name in ("Thing", "Other", "Ghost", "Unused", "Local"):
        (tmp_path / "Svc" / name).mkdir(parents=True)
        (tmp_path / "Svc" / name / f"{name}.fpp").write_text(_COMPONENT.format(name=name))
    sub = tmp_path / "Svc" / "Subtopologies" / "Sub"
    sub.mkdir(parents=True)
    (sub / "Sub.fpp").write_text(_SUB)
    (sub / "CMakeLists.txt").write_text('register_fprime_module(AUTOCODER_INPUTS "Sub.fpp")\n')
    top = tmp_path / "Deployments" / "Dep" / "Top"
    top.mkdir(parents=True)
    (tmp_path / "Deployments" / "settings.ini").write_text("[fprime]\n")
    (top / "topology.fpp").write_text(_DEPLOYMENT)
    (top / "CMakeLists.txt").write_text('register_fprime_module(AUTOCODER_INPUTS "topology.fpp")\n')
    # A topology in a project no workflow builds.
    local = tmp_path / "Scratch" / "Top"
    local.mkdir(parents=True)
    (tmp_path / "Scratch" / "settings.ini").write_text("[fprime]\n")
    (local / "topology.fpp").write_text(
        "module Scratch {\n  instance l: Svc.Local base id 1\n  topology Scratch {\n    instance l\n  }\n}\n"
    )
    (local / "CMakeLists.txt").write_text('register_fprime_module(AUTOCODER_INPUTS "topology.fpp")\n')
    return tmp_path


def _c1(repo: Path, name: str, tmp_path: Path, *extra: str) -> dict:
    out = tmp_path / f"{name}.jsonl"
    check_topology_build.main(["--module", str(repo / "Svc" / name), "--json-output", str(out), *extra])
    return json.loads(out.read_text().splitlines()[-1])


def test_component_reached_through_a_subtopology_names_the_deployment(tmp_path):
    record = _c1(_repo(tmp_path), "Thing", tmp_path)
    assert record["status"] == "pass"
    assert record["detail"].startswith(
        "deployment Dep.Dep (Deployments/Dep/Top/topology.fpp) instantiates Sub.thing through Sub.Subtopology; "
        "built by CI workflow ci.yml"
    )
    assert "not built by this run" in record["detail"]


def test_subtopology_that_no_deployment_includes_does_not_count(tmp_path):
    repo = _repo(tmp_path)
    top = repo / "Deployments" / "Dep" / "Top" / "topology.fpp"
    top.write_text(top.read_text().replace("    instance Sub.Subtopology\n", ""))
    record = _c1(repo, "Thing", tmp_path)
    assert record["status"] == "fail"
    failure = record["failures"][0]
    assert "not instantiated in any deployment that the repository's CI builds" in failure
    assert "topology Sub.Subtopology (Svc/Subtopologies/Sub/Sub.fpp) instantiates Sub.thing" in failure
    assert "is not a deployment and no CI-built deployment includes it" in failure


def test_topology_that_is_not_a_deployment_does_not_count(tmp_path):
    repo = _repo(tmp_path)
    top = repo / "Deployments" / "Dep" / "Top" / "topology.fpp"
    top.write_text(top.read_text().replace("deployment topology Dep", "topology Dep"))
    for name in ("Thing", "Other"):
        record = _c1(repo, name, tmp_path)
        assert record["status"] == "fail", name
        assert "is not a deployment" in record["failures"][0]


def test_given_deployment_without_the_component_fails_when_only_a_library_topology_has_it(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    top = repo / "Deployments" / "Dep" / "Top" / "topology.fpp"
    top.write_text(top.read_text().replace("    instance Sub.Subtopology\n", ""))
    monkeypatch.setattr(check_topology_build.shutil, "which", lambda name: "/usr/bin/fprime-util")
    record = _c1(repo, "Thing", tmp_path, "--deployment", str(repo / "Scratch"))
    assert record["status"] == "fail"
    assert "nor in any deployment that the repository's CI builds" in record["failures"][0]


def test_component_instantiated_directly_in_the_deployment(tmp_path):
    record = _c1(_repo(tmp_path), "Other", tmp_path)
    assert record["status"] == "pass"
    assert "deployment Dep.Dep" in record["detail"] and "through" not in record["detail"]


def test_component_in_no_topology_stays_no(tmp_path):
    record = _c1(_repo(tmp_path), "Unused", tmp_path)
    assert record["status"] == "fail"
    assert "not instantiated in any deployment that the repository's CI builds" in record["failures"][0]


def test_commented_out_instance_does_not_count(tmp_path):
    assert _c1(_repo(tmp_path), "Ghost", tmp_path)["status"] == "fail"


def test_instance_defined_but_in_no_topology_does_not_count(tmp_path):
    repo = _repo(tmp_path)
    (repo / "Svc" / "Subtopologies" / "Sub" / "Sub.fpp").write_text(_SUB.replace("# instance ghost", "instance ghost"))
    assert _c1(repo, "Ghost", tmp_path)["status"] == "fail"


def test_topology_of_a_project_ci_does_not_build_does_not_count(tmp_path):
    assert _c1(_repo(tmp_path), "Local", tmp_path)["status"] == "fail"


def test_topology_not_registered_with_cmake_does_not_count(tmp_path):
    repo = _repo(tmp_path)
    (repo / "Deployments" / "Dep" / "Top" / "CMakeLists.txt").write_text("# nothing registered\n")
    assert _c1(repo, "Other", tmp_path)["status"] == "fail"


def test_workflow_that_builds_nothing_does_not_count(tmp_path):
    repo = _repo(tmp_path, "jobs:\n  lint:\n    steps:\n      - run: cd Deployments && ruff check .\n")
    assert _topology.ci_projects(repo) == {}
    assert _c1(repo, "Thing", tmp_path)["status"] == "fail"


def test_same_named_component_of_another_module_does_not_count(tmp_path):
    repo = _repo(tmp_path)
    (repo / "Drv" / "Thing").mkdir(parents=True)
    (repo / "Drv" / "Thing" / "Thing.fpp").write_text("module Drv {\n  passive component Thing {\n  }\n}\n")
    out = tmp_path / "drv.jsonl"
    check_topology_build.main(["--module", str(repo / "Drv" / "Thing"), "--json-output", str(out)])
    assert json.loads(out.read_text())["status"] == "fail"


def test_given_deployment_without_the_component_passes_on_ci_evidence(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(check_topology_build.shutil, "which", lambda _name: "/usr/bin/fprime-util")
    record = _c1(repo, "Thing", tmp_path, "--deployment", str(repo / "Scratch"))
    assert record["status"] == "pass" and "deployment Dep.Dep" in record["detail"]
    record = _c1(repo, "Unused", tmp_path, "--deployment", str(repo / "Scratch"))
    assert record["status"] == "fail"
    assert "nor in any deployment that the repository's CI builds" in record["failures"][0]
