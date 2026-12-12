"""C1 (5.2) and C2 (5.3): CI evidence comes from the checked-in list of CI-built deployments."""

import json
from pathlib import Path

import pytest

from fprime_auto_checklist.checks import _topology, check_hardware_run, check_topology_build
from fprime_auto_checklist.checks._topology import Deployment

_COMPONENT = "module {module} {{\n  passive component {name} {{\n  }}\n}}\n"
_SUB = """module Sub {
  instance thing: Svc.Thing base id 0x100
  # instance ghost: Svc.Ghost base id 0x200
  topology Subtopology {
    instance thing
  }
}
module Orphan {
  instance unused: Svc.Unused base id 0x400
  topology Subtopology {
    instance unused
  }
}
"""
_REF = """module Ref {
  instance other: Svc.Other base id 0x300
  instance twin: Twin base id 0x500
  instance declared: Svc.Declared base id 0x600
  deployment topology Ref {
    import Sub.Subtopology
    instance other
    instance twin
  }
}
"""
_BOARD = """module Board {
  instance flash: Drv.Flash base id 0x100
  instance local: Local base id 0x200
  deployment topology Board {
    import Sub.Subtopology
    instance flash
    instance local
  }
}
"""

REF = Deployment("Ref", "nasa/fprime", ("ref.yml",), ("Ref/Top/topology.fpp",), False)
BOARD = Deployment("Board", "acme/board", ("ext-board.yml",), ("Board/Top/topology.fpp",), True, "devel", "Acme board")
CATALOG = [REF, BOARD]


def _component(root: Path, module: str, name: str) -> Path:
    directory = root / module.replace(".", "/") / name
    directory.mkdir(parents=True)
    (directory / f"{name}.fpp").write_text(_COMPONENT.format(module=module, name=name))
    return directory


@pytest.fixture
def tree(tmp_path):
    """An F Prime checkout with the Ref deployment and a checkout of the external project."""
    fprime = tmp_path / "fprime"
    (fprime / ".git").mkdir(parents=True)
    for name in ("Thing", "Other", "Ghost", "Unused", "Declared", "Twin"):
        _component(fprime, "Svc", name)
    _component(fprime, "Drv", "Flash")
    _component(fprime, "Ref", "Twin")  # Ref.Twin: same short name as Svc.Twin
    (fprime / "Svc" / "Subtopologies").mkdir()
    (fprime / "Svc" / "Subtopologies" / "Sub.fpp").write_text(_SUB)
    (fprime / "Ref" / "Top").mkdir()
    (fprime / "Ref" / "Top" / "topology.fpp").write_text(_REF)
    projects = tmp_path / "projects"
    (projects / "board" / "Board" / "Top").mkdir(parents=True)
    (projects / "board" / "Board" / "Top" / "topology.fpp").write_text(_BOARD)
    _component(projects / "board", "Board", "Local")
    return fprime, projects


def _evidence(tree, module: str, catalog=None, projects=True):
    fprime, directory = tree
    return _topology.ci_evidence(
        fprime, fprime / module, directory if projects else fprime / "nowhere", CATALOG if catalog is None else catalog
    )


# --- the shipped list ---------------------------------------------------------------------------


def test_shipped_list_names_the_ci_deployments():
    catalog = {d.name: d for d in _topology.load_catalog()}
    assert catalog["Ref"].repository == "nasa/fprime" and catalog["Ref"].hardware is False
    assert catalog["Ref"].workflows == ("ref.yml",)
    repositories = {d.repository: d.hardware for d in catalog.values()}
    assert repositories == {
        "nasa/fprime": False,
        "fprime-community/fprime-workshop-led-blinker": True,
        "fprime-community/fprime-soak-test-reference": True,
        "fprime-community/fprime-samd-reference": True,
        "fprime-community/fprime-zephyr-reference": True,
        "fprime-community/fprime-vorago-reference": False,
        "fprime-community/fprime-mlpack-reference": False,
        "nasa/fprime-examples": False,
        "fprime-community/fprime_cfs_reference": False,
    }
    assert catalog["fprime_cfs_reference"].topologies == ()
    assert all(d.workflows for d in catalog.values())
    assert all(d.platform for d in catalog.values() if d.hardware)


@pytest.mark.parametrize(
    "change",
    [
        {"hardware": "true"},
        {"hardware": 1},
        {"workflows": []},
        {"workflows": "ref.yml"},
        {"topologies": ["../elsewhere/topology.fpp"]},
        {"topologies": ["/abs/topology.fpp"]},
        {"repository": "fprime"},
        {"name": ""},
    ],
)
def test_malformed_entry_is_an_error(tmp_path, change):
    entry = {"name": "Ref", "repository": "nasa/fprime", "workflows": ["ref.yml"], "topologies": ["a.fpp"]}
    entry["hardware"] = False
    entry.update(change)
    path = tmp_path / "list.json"
    path.write_text(json.dumps({"deployments": [entry]}))
    with pytest.raises(ValueError):
        _topology.load_catalog(path)


def test_entry_without_hardware_flag_is_an_error(tmp_path):
    path = tmp_path / "list.json"
    entry = {"name": "Ref", "repository": "nasa/fprime", "workflows": ["ref.yml"], "topologies": ["a.fpp"]}
    path.write_text(json.dumps({"deployments": [entry]}))
    with pytest.raises(KeyError):
        _topology.load_catalog(path)


# --- 5.2 ----------------------------------------------------------------------------------------


def test_direct_instance_names_deployment_and_workflow(tree):
    evidence = _evidence(tree, "Svc/Other")
    assert evidence.built == ["instance Ref.other in deployment Ref, built by nasa/fprime workflow ref.yml"]
    assert evidence.hardware == []


def test_instance_through_imported_subtopology(tree):
    evidence = _evidence(tree, "Svc/Thing")
    assert evidence.built[0] == (
        "instance Sub.thing through Sub.Subtopology in deployment Ref, built by nasa/fprime workflow ref.yml"
    )
    assert len(evidence.built) == 2  # the external deployment imports it too


def test_escaped_instance_name(tree):
    """FPP writes a name that is also a keyword as ``$health``."""
    fprime, _ = tree
    text = (fprime / "Ref" / "Top" / "topology.fpp").read_text()
    text = text.replace("instance declared: Svc.Declared", "instance $health: Svc.Declared")
    (fprime / "Ref" / "Top" / "topology.fpp").write_text(
        text.replace("instance other\n", "instance other\n    instance $health\n")
    )
    assert _evidence(tree, "Svc/Declared").built == [
        "instance Ref.health in deployment Ref, built by nasa/fprime workflow ref.yml"
    ]


def test_external_deployment_names_its_repository(tree):
    evidence = _evidence(tree, "Drv/Flash")
    line = "instance Board.flash in deployment Board of acme/board, built by nasa/fprime workflow ext-board.yml"
    assert evidence.built == [line]
    assert evidence.hardware == [line + " and run on hardware (Acme board)"]


@pytest.mark.parametrize(
    "module",
    [
        "Svc/Ghost",  # instance only in a comment
        "Svc/Unused",  # instantiated by a subtopology no listed deployment imports
        "Svc/Declared",  # instance defined, but the topology does not name it
    ],
)
def test_not_instantiated_gives_nothing(tree, module):
    evidence = _evidence(tree, module)
    assert evidence.built == [] and evidence.hardware == [] and evidence.unavailable == []


def test_same_named_component_of_another_module_is_not_matched(tree):
    """``instance twin: Twin`` inside module Ref is Ref.Twin, not Svc.Twin."""
    assert _evidence(tree, "Svc/Twin").built == []
    assert _evidence(tree, "Ref/Twin").built == [
        "instance Ref.twin in deployment Ref, built by nasa/fprime workflow ref.yml"
    ]


def test_component_defined_twice_is_not_matched(tree):
    """The external project defines its own Svc.Other: which one the instance means is not known."""
    fprime, projects = tree
    _component(projects / "board", "Svc", "Flash")
    _component(projects / "board", "Drv", "Flash")
    assert _evidence(tree, "Drv/Flash").built == []


def test_instance_defined_twice_is_not_matched(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "more.fpp").write_text("module Ref {\n  instance other: Svc.Ghost base id 1\n}\n")
    assert _evidence(tree, "Svc/Other").built == []
    assert _evidence(tree, "Svc/Ghost").built == []


def test_topology_not_in_the_list_gives_nothing(tree):
    """A deployment topology in the checkout that the list does not name is not CI evidence."""
    fprime, _ = tree
    (fprime / "Extra").mkdir()
    (fprime / "Extra" / "topology.fpp").write_text(
        "module Extra {\n  instance g: Svc.Ghost base id 1\n  deployment topology Extra {\n    instance g\n  }\n}\n"
    )
    assert _evidence(tree, "Svc/Ghost").built == []


def test_missing_external_checkout_gives_no_evidence_and_says_so(tree):
    evidence = _evidence(tree, "Drv/Flash", projects=False)
    assert evidence.built == [] and evidence.hardware == []
    assert len(evidence.unavailable) == 1
    assert evidence.unavailable[0].startswith("Board: no checkout of acme/board at ")


def test_missing_topology_file_gives_no_evidence_and_says_so(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "topology.fpp").unlink()
    evidence = _evidence(tree, "Svc/Other")
    assert evidence.built == []
    assert evidence.unavailable == [f"Ref: Ref/Top/topology.fpp not found in {fprime}"]


def test_nested_checkout_in_external_project_is_not_read(tree):
    """A project's own copy of F Prime (a submodule) must not define the framework's names twice."""
    fprime, projects = tree
    copy = projects / "board" / "lib" / "fprime"
    _component(copy, "Drv", "Flash")
    (copy / ".git").write_text("gitdir: ../../.git/modules/fprime\n")
    assert len(_evidence(tree, "Drv/Flash").built) == 1


def test_projects_directory_from_environment(tree, monkeypatch):
    fprime, projects = tree
    monkeypatch.setenv(_topology.PROJECTS_ENV, str(projects))
    assert _topology.ci_evidence(fprime, fprime / "Drv" / "Flash", None, CATALOG).built
    monkeypatch.delenv(_topology.PROJECTS_ENV)
    monkeypatch.setenv("XDG_CACHE_HOME", str(fprime / "cache"))
    assert _topology.projects_dir() == fprime / "cache" / "fprime-auto-checklist" / "projects"


# --- the checks ---------------------------------------------------------------------------------


def _run(check, tree, module, monkeypatch, tmp_path, projects=True, catalog=None):
    fprime, directory = tree
    monkeypatch.setattr(_topology, "load_catalog", lambda: CATALOG if catalog is None else catalog)
    out = tmp_path / "records.jsonl"
    where = directory if projects else fprime / "nowhere"
    code = check.main(["--module", str(fprime / module), "--ci-projects", str(where), "--json-output", str(out)])
    return code, json.loads(out.read_text().splitlines()[-1])


def test_c1_passes_with_deployment_and_workflow_in_the_evidence(tree, monkeypatch, tmp_path):
    code, record = _run(check_topology_build, tree, "Svc/Thing", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "pass"
    assert "deployment Ref, built by nasa/fprime workflow ref.yml" in record["detail"]
    assert "(+1 more)" in record["detail"]


def test_c1_fails_when_every_listed_deployment_was_read(tree, monkeypatch, tmp_path):
    code, record = _run(check_topology_build, tree, "Svc/Unused", monkeypatch, tmp_path)
    assert code == 1 and record["status"] == "fail"
    assert "not instantiated in any deployment in the list of CI-built deployments" in record["failures"][0]


def test_c1_is_not_decided_when_a_listed_project_has_no_checkout(tree, monkeypatch, tmp_path):
    code, record = _run(check_topology_build, tree, "Drv/Flash", monkeypatch, tmp_path, projects=False)
    assert code == 0 and record["status"] == "skip"
    assert "no checkout of acme/board" in record["detail"]


def test_c2_passes_only_for_a_hardware_deployment(tree, monkeypatch, tmp_path):
    code, record = _run(check_hardware_run, tree, "Drv/Flash", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "pass"
    assert "deployment Board of acme/board" in record["detail"] and "Acme board" in record["detail"]
    # Instantiated, but only in a deployment CI does not run on hardware.
    code, record = _run(check_hardware_run, tree, "Svc/Other", monkeypatch, tmp_path)
    assert code == 1 and record["failures"][0].startswith("no docs/hardware-run.md")


def test_c2_without_the_external_checkout_is_as_before(tree, monkeypatch, tmp_path):
    code, record = _run(check_hardware_run, tree, "Drv/Flash", monkeypatch, tmp_path, projects=False)
    assert code == 1 and record["failures"][0].startswith("no docs/hardware-run.md")
    assert "CI deployments not read: Board: no checkout of acme/board" in record["failures"][0]


def test_c2_record_decides_when_present(tree, monkeypatch, tmp_path):
    """A failing hardware-run record is not overridden by CI evidence."""
    fprime, _ = tree
    (fprime / "Drv" / "Flash" / "docs").mkdir()
    (fprime / "Drv" / "Flash" / "docs" / "hardware-run.md").write_text(
        "Platform: board\nDeployment: Board\nCommit: abcdef1\nDate: 2026-01-01\nResult: FAIL\nTester: me\n"
    )
    code, record = _run(check_hardware_run, tree, "Drv/Flash", monkeypatch, tmp_path)
    assert code == 1 and any("Result is 'FAIL'" in f for f in record["failures"])
