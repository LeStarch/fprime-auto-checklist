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

REF = Deployment("Ref", "nasa/fprime", ("ref.yml",), ("Ref/Top/topology.fpp",), False, topology="Ref.Ref")
BOARD = Deployment(
    "Board", "acme/board", ("ext-board.yml",), ("Board/Top/topology.fpp",), True, "devel", "Acme board", "Board.Board"
)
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
    (fprime / "cmake").mkdir()
    (fprime / "cmake" / "FPrime.cmake").write_text("")
    (fprime / "Fw" / "Types").mkdir(parents=True)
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
        {"topology": ""},
        {"topology": "Ref Ref"},
        {"trigger": []},
        {"trigger": "pull_request"},
    ],
)
def test_malformed_entry_is_an_error(tmp_path, change):
    entry = {"name": "Ref", "repository": "nasa/fprime", "workflows": ["ref.yml"], "topologies": ["a.fpp"]}
    entry.update({"hardware": False, "topology": "Ref.Ref", "trigger": ["pull_request"]})
    _topology.load_catalog(_write(tmp_path, entry))
    entry.update(change)
    path = tmp_path / "list.json"
    path.write_text(json.dumps({"deployments": [entry]}))
    with pytest.raises(ValueError):
        _topology.load_catalog(path)


def _write(tmp_path, entry):
    path = tmp_path / "list.json"
    path.write_text(json.dumps({"deployments": [entry]}))
    return path


@pytest.mark.parametrize("missing", ["hardware", "trigger"])
def test_entry_without_hardware_flag_or_trigger_is_an_error(tmp_path, missing):
    entry = {"name": "Ref", "repository": "nasa/fprime", "workflows": ["ref.yml"], "topologies": ["a.fpp"]}
    entry.update({"hardware": False, "topology": "Ref.Ref", "trigger": ["pull_request"]})
    del entry[missing]
    with pytest.raises(KeyError):
        _topology.load_catalog(_write(tmp_path, entry))


def test_shipped_entries_name_their_topology_and_trigger():
    catalog = {d.name: d for d in _topology.load_catalog()}
    assert catalog["Ref"].topology == "Ref.Ref"
    assert all(d.topology for d in catalog.values() if d.topologies)
    not_on_pull_requests = [d.name for d in catalog.values() if "pull_request" not in d.trigger]
    assert not_on_pull_requests == ["FprimeSoakTestReference"]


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
    evidence = _evidence(tree, "Drv/Flash")
    assert evidence.built == []
    assert evidence.unavailable == ["Board: component Drv.Flash is defined in more than one place"]


def test_instance_defined_twice_is_not_matched(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "more.fpp").write_text("module Ref {\n  instance other: Svc.Ghost base id 1\n}\n")
    for module in ("Svc/Other", "Svc/Ghost"):
        evidence = _evidence(tree, module)
        assert evidence.built == []
        assert evidence.unavailable == [
            "Ref: instance Ref.other is defined 2 times and only some definitions use the component"
        ]
    # the doubt is about Other and Ghost only: no definition of Ref.other is a Declared
    assert _evidence(tree, "Svc/Declared").unavailable == []


def test_topology_not_in_the_list_gives_nothing(tree):
    """A deployment topology in the checkout that the list does not name is not CI evidence."""
    fprime, _ = tree
    (fprime / "Extra").mkdir()
    (fprime / "Extra" / "topology.fpp").write_text(
        "module Extra {\n  instance g: Svc.Ghost base id 1\n  deployment topology Extra {\n    instance g\n  }\n}\n"
    )
    assert _evidence(tree, "Svc/Ghost").built == []


# --- round 8 ------------------------------------------------------------------------------------


def test_m1_framework_named_component_outside_f_prime_is_not_credited(tree, tmp_path, monkeypatch):
    """A repository that is not F Prime defines its own Svc.Other: the list says nothing about it."""
    _, projects = tree
    other = tmp_path / "t8"
    (other / ".git").mkdir(parents=True)
    module = _component(other, "Svc", "Other")
    evidence = _topology.ci_evidence(None, module, projects, CATALOG)
    assert evidence.built == [] and evidence.hardware == []
    assert "is not inside an F Prime checkout" in evidence.unavailable[0]
    assert ".git, cmake/FPrime.cmake, Fw/Types" in evidence.unavailable[0]
    monkeypatch.setattr(_topology, "load_catalog", lambda: CATALOG)
    out = tmp_path / "records.jsonl"
    arguments = ["--module", str(module), "--ci-projects", str(projects), "--json-output", str(out)]
    assert check_topology_build.main(arguments) == 0
    assert check_hardware_run.main(arguments) == 1
    c1, c2 = (json.loads(line) for line in out.read_text().splitlines())
    assert c1["status"] == "skip" and "not inside an F Prime checkout" in c1["detail"]
    assert "not inside an F Prime checkout" in c2["failures"][0]


@pytest.mark.parametrize("marker", [".git", "cmake/FPrime.cmake", "Fw/Types"])
def test_m1_every_marker_is_needed(tree, marker):
    fprime, _ = tree
    target = fprime / marker
    target.rename(fprime / "gone")
    assert _topology.framework_root(fprime / "Svc" / "Other") is None
    assert _evidence(tree, "Svc/Other").built == []
    (fprime / "gone").rename(target)
    assert _topology.framework_root(fprime / "Svc" / "Other") == fprime.resolve()


def test_m1_given_repository_must_be_f_prime_and_hold_the_module(tree, tmp_path):
    fprime, projects = tree
    other = tmp_path / "t8"
    (other / ".git").mkdir(parents=True)
    module = _component(other, "Svc", "Other")
    for framework, mod in ((other, module), (fprime, module)):
        evidence = _topology.ci_evidence(framework, mod, projects, CATALOG)
        assert evidence.built == [] and "is not an F Prime checkout holding" in evidence.unavailable[0]


def test_m2_only_the_named_topology_is_walked(tree):
    """Another topology in the listed file instantiates the component; the deployment does not."""
    _, projects = tree
    (projects / "board" / "Board" / "Top" / "topology.fpp").write_text(
        "module Board {\n  instance ghost: Svc.Ghost base id 0x100\n"
        "  topology Experimental {\n    instance ghost\n  }\n"
        "  topology Board {\n  }\n}\n"
    )
    evidence = _evidence(tree, "Svc/Ghost")
    assert evidence.built == [] and evidence.hardware == [] and evidence.unavailable == []


def test_m2_named_topology_not_found_is_unreadable(tree):
    absent = Deployment("Ref", "nasa/fprime", ("ref.yml",), ("Ref/Top/topology.fpp",), False, topology="Ref.Other")
    elsewhere = Deployment(
        "Ref", "nasa/fprime", ("ref.yml",), ("Ref/Top/topology.fpp",), False, topology="Sub.Subtopology"
    )
    for deployment in (absent, elsewhere):
        evidence = _evidence(tree, "Svc/Other", catalog=[deployment])
        assert evidence.built == []
        assert evidence.unavailable == [f"Ref: topology {deployment.topology} not found in Ref/Top/topology.fpp"]


def test_m2_named_topology_defined_twice_is_unreadable(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "again.fpp").write_text("module Ref {\n  topology Ref {\n  }\n}\n")
    evidence = _evidence(tree, "Svc/Other", catalog=[REF])
    assert evidence.built == [] and evidence.unavailable == ["Ref: topology Ref.Ref is defined 2 times"]


def test_s2_state_machine_instance_is_not_a_component_instance(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "topology.fpp").write_text(
        "module Ref {\n  state machine instance other: Svc.Other\n"
        "  active component Holder {\n    state machine instance ghost: Svc.Ghost priority 9\n  }\n"
        "  instance ghost: Svc.Ghost base id 0x100\n"
        "  deployment topology Ref {\n    instance other\n    instance Holder.ghost\n  }\n}\n"
    )
    assert _evidence(tree, "Svc/Other", catalog=[REF]).built == []
    assert _evidence(tree, "Svc/Ghost", catalog=[REF]).built == []


def test_s3_evidence_says_when_the_workflow_does_not_run_on_pull_requests(tree):
    soak = Deployment(
        "Board", "acme/board", ("soak.yml",), ("Board/Top/topology.fpp",), True, "", "", "Board.Board",
        ("release", "schedule"),
    )  # fmt: skip
    evidence = _evidence(tree, "Drv/Flash", catalog=[soak])
    expected = (
        "instance Board.flash in deployment Board of acme/board, built by nasa/fprime workflow soak.yml "
        "(not run on pull requests; started by: release, schedule)"
    )
    assert evidence.built == [expected] and evidence.hardware == [expected + " and run on hardware"]
    assert "not run on pull requests" not in _evidence(tree, "Drv/Flash").built[0]


def test_s5_unreadable_import_is_not_a_no(tree):
    fprime, _ = tree
    (fprime / "Svc" / "Subtopologies" / "Sub.fpp").unlink()
    evidence = _evidence(tree, "Svc/Thing", catalog=[REF])
    assert evidence.built == []
    assert evidence.unavailable == ["Ref: Sub.Subtopology, named by Ref.Ref, is not defined in a file read"]
    # what the deployment names itself is still found
    assert len(_evidence(tree, "Svc/Other", catalog=[REF]).built) == 1


def test_s5_ambiguous_import_is_not_a_no(tree, monkeypatch, tmp_path):
    fprime, _ = tree
    (fprime / "Svc" / "Subtopologies" / "Again.fpp").write_text("module Sub {\n  topology Subtopology {\n  }\n}\n")
    evidence = _evidence(tree, "Svc/Thing", catalog=[REF])
    assert evidence.built == [] and evidence.unavailable == [
        "Ref: topology Sub.Subtopology is defined 2 times and only some definitions use the component"
    ]
    code, record = _run(check_topology_build, tree, "Svc/Thing", monkeypatch, tmp_path, catalog=[REF])
    assert code == 0 and record["status"] == "skip" and "defined 2 times" in record["detail"]


def test_fppi_files_are_not_read(tree):
    """An instance defined in an include file is unknown, so the deployment naming it is unreadable."""
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "topology.fpp").write_text(
        'module Ref {\n  include "instances.fppi"\n  deployment topology Ref {\n    instance ghost\n  }\n}\n'
    )
    (fprime / "Ref" / "Top" / "instances.fppi").write_text("instance ghost: Svc.Ghost base id 0x100\n")
    evidence = _evidence(tree, "Svc/Ghost", catalog=[REF])
    assert evidence.built == []
    assert evidence.unavailable == ["Ref: ghost, named by Ref.Ref, is not defined in a file read"]


def test_instance_statement_naming_a_topology_is_followed(tree):
    fprime, _ = tree
    text = (fprime / "Ref" / "Top" / "topology.fpp").read_text()
    (fprime / "Ref" / "Top" / "topology.fpp").write_text(text.replace("import Sub.", "instance Sub."))
    assert len(_evidence(tree, "Svc/Thing", catalog=[REF]).built) == 1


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
    (copy / "cmake").mkdir()
    (copy / "cmake" / "FPrime.cmake").write_text("")
    (copy / "Fw" / "Types").mkdir(parents=True)
    assert len(_evidence(tree, "Drv/Flash").built) == 1


# --- round 9: library submodules and names defined more than once -------------------------------

_SENSORS = (
    "module Sensors {\n  instance bus: Drv.Flash base id 0x700\n  topology Subtopology {\n    instance bus\n  }\n}\n"
)
_USES_SENSORS = "module Board {\n  deployment topology Board {\n    import Sensors.Subtopology\n  }\n}\n"


def _library(projects, text=_SENSORS):
    """The external project names a subtopology of a library submodule, here checked out."""
    library = projects / "board" / "lib" / "sensors"
    library.mkdir(parents=True)
    (library / ".git").write_text("gitdir: ../../.git/modules/sensors\n")
    (library / "Sensors.fpp").write_text(text)
    (projects / "board" / "Board" / "Top" / "topology.fpp").write_text(_USES_SENSORS)
    (projects / "board" / ".gitmodules").write_text(
        '[submodule "lib/sensors"]\n\tpath = lib/sensors\n\turl = x\n[submodule "lib/fprime"]\n\tpath = lib/fprime\n'
    )
    return library


def test_library_submodule_of_external_project_is_read(tree):
    _, projects = tree
    _library(projects)
    evidence = _evidence(tree, "Drv/Flash", catalog=[BOARD])
    assert (
        len(evidence.built) == 1 and "Sensors.bus through Sensors.Subtopology in deployment Board" in evidence.built[0]
    )
    assert len(evidence.hardware) == 1
    assert _evidence(tree, "Svc/Ghost", catalog=[BOARD]).unavailable == []  # read, and not there: decided


def test_library_submodule_not_checked_out_is_unreadable_and_named(tree):
    _, projects = tree
    library = _library(projects)
    (library / "Sensors.fpp").unlink()
    (library / ".git").unlink()
    evidence = _evidence(tree, "Drv/Flash", catalog=[BOARD])
    assert evidence.built == [] and evidence.hardware == []
    assert evidence.unavailable == [
        "Board: Sensors.Subtopology, named by Board.Board, is not defined in a file read; "
        f"submodules of {projects / 'board'} not checked out: lib/sensors, lib/fprime"
    ]


def test_copy_of_f_prime_in_a_library_is_not_read_either(tree):
    _, projects = tree
    library = _library(projects)
    copy = library / "deps" / "fprime"
    (copy / "cmake").mkdir(parents=True)
    (copy / "cmake" / "FPrime.cmake").write_text("")
    (copy / "Fw" / "Types").mkdir(parents=True)
    _component(copy, "Drv", "Flash")
    assert len(_evidence(tree, "Drv/Flash", catalog=[BOARD]).built) == 1


def _twice(projects, second):
    library = _library(projects)
    (library / "Again.fpp").write_text(second)


def test_topology_defined_twice_no_definition_uses_it_is_decided(tree):
    _, projects = tree
    _twice(projects, "module Sensors {\n  topology Subtopology {\n  }\n}\n")
    evidence = _evidence(tree, "Svc/Ghost", catalog=[BOARD])
    assert evidence.built == [] and evidence.unavailable == []


def test_topology_defined_twice_every_definition_uses_it_is_credited(tree):
    _, projects = tree
    _twice(
        projects,
        "module Sensors {\n  instance spare: Drv.Flash base id 1\n  topology Subtopology {\n    instance spare\n  }\n}\n",
    )
    evidence = _evidence(tree, "Drv/Flash", catalog=[BOARD])
    assert len(evidence.built) == 1 and evidence.unavailable == []


def test_topology_defined_twice_definitions_disagree_is_never_credited(tree):
    _, projects = tree
    _twice(projects, "module Sensors {\n  topology Subtopology {\n  }\n}\n")
    evidence = _evidence(tree, "Drv/Flash", catalog=[BOARD])
    assert evidence.built == [] and evidence.hardware == []
    assert evidence.unavailable == [
        "Board: topology Sensors.Subtopology is defined 2 times and only some definitions use the component"
    ]


def test_instance_defined_twice_every_definition_is_the_component(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "more.fpp").write_text("module Ref {\n  instance other: Svc.Other base id 9\n}\n")
    evidence = _evidence(tree, "Svc/Other", catalog=[REF])
    assert len(evidence.built) == 1 and evidence.unavailable == []


def test_disagreement_does_not_hide_a_certain_credit(tree):
    """Ref.other is in doubt, but the deployment also names Sub.Subtopology, which has Thing for certain."""
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "more.fpp").write_text("module Ref {\n  instance other: Svc.Thing base id 1\n}\n")
    evidence = _evidence(tree, "Svc/Thing", catalog=[REF])
    assert len(evidence.built) == 1 and "Sub.thing through Sub.Subtopology" in evidence.built[0]


def test_c1_verdicts_over_decided_and_undecided_deployments(tree, monkeypatch, tmp_path):
    """NO only when every deployment is decided; UNCHECKED when one is not; YES when any credits."""
    _, projects = tree
    _twice(projects, "module Sensors {\n  topology Subtopology {\n  }\n}\n")
    code, record = _run(check_topology_build, tree, "Svc/Ghost", monkeypatch, tmp_path)
    assert code == 1 and record["status"] == "fail"  # both decided, neither uses Ghost
    code, record = _run(check_topology_build, tree, "Drv/Flash", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "skip"  # Board undecided, Ref does not use it
    code, record = _run(check_topology_build, tree, "Svc/Thing", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "pass"  # Ref credits


def test_s1_module_in_a_projects_copy_of_f_prime(tree, tmp_path):
    """MyProj/lib/fprime/Svc/Other: the framework is lib/fprime (nearest markers), not MyProj."""
    fprime, projects = tree
    project = tmp_path / "MyProj"
    (project / ".git").mkdir(parents=True)
    (project / "lib").mkdir()
    fprime.rename(project / "lib" / "fprime")
    inner = project / "lib" / "fprime"
    assert _topology.framework_root(inner / "Svc" / "Other") == inner.resolve()
    assert len(_topology.ci_evidence(None, inner / "Svc" / "Other", projects, CATALOG).built) == 1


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
