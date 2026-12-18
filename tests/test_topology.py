"""C1 (5.2) and C2 (5.3): CI evidence comes from the checked-in list of CI-built deployments."""

import json
import os
import shutil
import subprocess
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

FPP_SYNTAX = shutil.which("fpp-syntax")
#: e.g. "4.0.0a2": the fixture checkout pins whatever fpp-syntax the tests found.
FPP_VERSION = (
    subprocess.run([FPP_SYNTAX, "--help"], capture_output=True, text=True).stdout.split("\n")[0].split(" v")[-1]
    if FPP_SYNTAX
    else ""
)
needs_fpp = pytest.mark.skipif(not FPP_SYNTAX, reason="fpp-syntax (fprime-fpp) is not installed")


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
    (fprime / "requirements.txt").write_text(f"fprime-fpp=={FPP_VERSION or '0'}\n")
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


@needs_fpp
def test_direct_instance_names_deployment_and_workflow(tree):
    evidence = _evidence(tree, "Svc/Other")
    assert evidence.built == ["instance Ref.other in deployment Ref, built by nasa/fprime workflow ref.yml"]
    assert evidence.hardware == []


@needs_fpp
def test_instance_through_imported_subtopology(tree):
    evidence = _evidence(tree, "Svc/Thing")
    assert evidence.built[0] == (
        "instance Sub.thing through Sub.Subtopology in deployment Ref, built by nasa/fprime workflow ref.yml"
    )
    assert len(evidence.built) == 2  # the external deployment imports it too


@needs_fpp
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


@needs_fpp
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
@needs_fpp
def test_not_instantiated_gives_nothing(tree, module):
    evidence = _evidence(tree, module)
    assert evidence.built == [] and evidence.hardware == [] and evidence.unavailable == []


@needs_fpp
def test_same_named_component_of_another_module_is_not_matched(tree):
    """``instance twin: Twin`` inside module Ref is Ref.Twin, not Svc.Twin."""
    assert _evidence(tree, "Svc/Twin").built == []
    assert _evidence(tree, "Ref/Twin").built == [
        "instance Ref.twin in deployment Ref, built by nasa/fprime workflow ref.yml"
    ]


@needs_fpp
def test_component_defined_twice_is_not_matched(tree):
    """The external project defines its own Svc.Other: which one the instance means is not known."""
    fprime, projects = tree
    _component(projects / "board", "Svc", "Flash")
    _component(projects / "board", "Drv", "Flash")
    evidence = _evidence(tree, "Drv/Flash")
    assert evidence.built == []
    assert evidence.unavailable == ["Board: component Drv.Flash is defined in more than one place"]


@needs_fpp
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


_OVERRIDE_CMAKE = """register_fprime_config(
    # the project's choice of telemetry component
    CONFIGURATION_OVERRIDES
        "${{CMAKE_CURRENT_LIST_DIR}}/{name}"
    INTERFACE
)
"""
_DEFAULT_CMAKE = """register_fprime_config(
    AUTOCODER_INPUTS
        "${CMAKE_CURRENT_LIST_DIR}/SubConfig.fpp"
    INTERFACE
)
"""
_ROOT_CMAKE = """project(board C CXX)
if ((NOT BUILD_TESTING) OR (FPRIME_PLATFORM STREQUAL "Linux"))
    set(SOMETHING ON)
endif ()
include("${CMAKE_CURRENT_LIST_DIR}/lib/fprime/cmake/FPrime.cmake")
add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Board")
"""


def _configured(tree, override_name="SubConfig.fpp"):
    """Sub.thing moves to a configuration file of the framework (a Thing); the external
    project overrides that file with one making it a Ghost."""
    fprime, projects = tree
    sub = fprime / "Svc" / "Subtopologies"
    (sub / "Sub.fpp").write_text(_SUB.replace("  instance thing: Svc.Thing base id 0x100\n", ""))
    (sub / "SubConfig").mkdir()
    (sub / "SubConfig" / "SubConfig.fpp").write_text("module Sub {\n  instance thing: Svc.Thing base id 0x100\n}\n")
    (sub / "SubConfig" / "CMakeLists.txt").write_text(_DEFAULT_CMAKE)
    config = projects / "board" / "Board" / "Config"
    config.mkdir()
    (config / override_name).write_text("module Sub {\n  instance thing: Svc.Ghost base id 0x100\n}\n")
    (config / "CMakeLists.txt").write_text(_OVERRIDE_CMAKE.format(name=override_name))
    (projects / "board" / "CMakeLists.txt").write_text(_ROOT_CMAKE)
    (projects / "board" / "Board" / "CMakeLists.txt").write_text(
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Config")\n'
    )


@needs_fpp
def test_configuration_override_replaces_the_framework_file(tree):
    """The project's CONFIGURATION_OVERRIDES file is the one its build reads."""
    _configured(tree)
    ghost = _evidence(tree, "Svc/Ghost")
    line = (
        "instance Sub.thing through Sub.Subtopology in deployment Board of acme/board, "
        "built by nasa/fprime workflow ext-board.yml"
    )
    assert ghost.built == [line] and ghost.unavailable == []
    assert ghost.hardware == [line + " and run on hardware (Acme board)"]
    # the framework's own deployment still reads the framework's file
    thing = _evidence(tree, "Svc/Thing")
    assert thing.built == [
        "instance Sub.thing through Sub.Subtopology in deployment Ref, built by nasa/fprime workflow ref.yml"
    ]
    assert thing.unavailable == []


@needs_fpp
def test_same_named_file_not_registered_as_an_override_replaces_nothing(tree):
    _configured(tree)
    _, projects = tree
    (projects / "board" / "Board" / "Config" / "CMakeLists.txt").write_text("")
    evidence = _evidence(tree, "Svc/Ghost")
    assert evidence.built == []
    assert evidence.unavailable == [
        "Board: instance Sub.thing is defined 2 times and only some definitions use the component"
    ]


@needs_fpp
def test_two_overrides_of_one_name_replace_nothing(tree):
    _configured(tree)
    _, projects = tree
    other = projects / "board" / "Board" / "Other"
    other.mkdir()
    (other / "SubConfig.fpp").write_text("module Sub {\n  instance thing: Svc.Other base id 0x100\n}\n")
    (other / "CMakeLists.txt").write_text(_OVERRIDE_CMAKE.format(name="SubConfig.fpp"))
    evidence = _evidence(tree, "Svc/Ghost")
    assert evidence.built == [] and len(evidence.unavailable) == 1


def _not_replaced(tree):
    evidence = _evidence(tree, "Svc/Ghost")
    return evidence.built == [] and evidence.unavailable == [
        "Board: instance Sub.thing is defined 2 times and only some definitions use the component"
    ]


@needs_fpp
def test_override_registered_under_a_condition_replaces_nothing(tree):
    _configured(tree)
    _, projects = tree
    config = projects / "board" / "Board" / "Config" / "CMakeLists.txt"
    config.write_text("if (BUILD_TESTING)\n" + config.read_text() + "endif ()\n")
    assert _not_replaced(tree)
    config.write_text("if (BUILD_TESTING)\n    return()\nendif ()\n" + _OVERRIDE_CMAKE.format(name="SubConfig.fpp"))
    assert _not_replaced(tree)


@needs_fpp
def test_override_in_a_directory_added_under_a_condition_replaces_nothing(tree):
    _configured(tree)
    _, projects = tree
    (projects / "board" / "Board" / "CMakeLists.txt").write_text(
        'if (BUILD_TESTING)\n    add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Config")\nendif ()\n'
    )
    assert _not_replaced(tree)


@needs_fpp
def test_override_the_deployment_build_does_not_add_replaces_nothing(tree):
    """E.g. the configuration of a library's own test project, present in the checkout."""
    _configured(tree)
    _, projects = tree
    (projects / "board" / "Board" / "CMakeLists.txt").write_text("")
    assert _not_replaced(tree)


@needs_fpp
def test_override_of_a_build_the_topology_is_not_in_replaces_nothing(tree):
    _configured(tree)
    _, projects = tree
    other = projects / "board" / "OtherBuild"
    other.mkdir()
    (projects / "board" / "CMakeLists.txt").rename(other / "CMakeLists.txt")
    assert _not_replaced(tree)


@needs_fpp
def test_override_held_in_a_variable_stops_every_replacement(tree):
    """A variable may hold a second override of the same name."""
    _configured(tree)
    _, projects = tree
    extra = projects / "board" / "Board" / "Extra"
    extra.mkdir()
    (extra / "CMakeLists.txt").write_text(
        "register_fprime_config(\n    CONFIGURATION_OVERRIDES\n        ${EXTRA_OVERRIDE}\n    INTERFACE\n)\n"
    )
    assert _not_replaced(tree)


@needs_fpp
def test_topology_not_in_the_list_gives_nothing(tree):
    """A deployment topology in the checkout that the list does not name is not CI evidence."""
    fprime, _ = tree
    (fprime / "Extra").mkdir()
    (fprime / "Extra" / "topology.fpp").write_text(
        "module Extra {\n  instance g: Svc.Ghost base id 1\n  deployment topology Extra {\n    instance g\n  }\n}\n"
    )
    assert _evidence(tree, "Svc/Ghost").built == []


# --- round 8 ------------------------------------------------------------------------------------


@needs_fpp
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


@needs_fpp
@pytest.mark.parametrize("marker", [".git", "cmake/FPrime.cmake", "Fw/Types"])
def test_m1_every_marker_is_needed(tree, marker):
    fprime, _ = tree
    target = fprime / marker
    target.rename(fprime / "gone")
    assert _topology.framework_root(fprime / "Svc" / "Other") is None
    assert _evidence(tree, "Svc/Other").built == []
    (fprime / "gone").rename(target)
    assert _topology.framework_root(fprime / "Svc" / "Other") == fprime.resolve()


@needs_fpp
def test_m1_given_repository_must_be_f_prime_and_hold_the_module(tree, tmp_path):
    fprime, projects = tree
    other = tmp_path / "t8"
    (other / ".git").mkdir(parents=True)
    module = _component(other, "Svc", "Other")
    for framework, mod in ((other, module), (fprime, module)):
        evidence = _topology.ci_evidence(framework, mod, projects, CATALOG)
        assert evidence.built == [] and "is not an F Prime checkout holding" in evidence.unavailable[0]


@needs_fpp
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


@needs_fpp
def test_m2_named_topology_not_found_is_unreadable(tree):
    absent = Deployment("Ref", "nasa/fprime", ("ref.yml",), ("Ref/Top/topology.fpp",), False, topology="Ref.Other")
    elsewhere = Deployment(
        "Ref", "nasa/fprime", ("ref.yml",), ("Ref/Top/topology.fpp",), False, topology="Sub.Subtopology"
    )
    for deployment in (absent, elsewhere):
        evidence = _evidence(tree, "Svc/Other", catalog=[deployment])
        assert evidence.built == []
        assert evidence.unavailable == [f"Ref: topology {deployment.topology} not found in Ref/Top/topology.fpp"]


@needs_fpp
def test_m2_named_topology_defined_twice_is_unreadable(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "again.fpp").write_text("module Ref {\n  topology Ref {\n  }\n}\n")
    evidence = _evidence(tree, "Svc/Other", catalog=[REF])
    assert evidence.built == [] and evidence.unavailable == ["Ref: topology Ref.Ref is defined 2 times"]


@needs_fpp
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


@needs_fpp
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


@needs_fpp
def test_s5_unreadable_import_is_not_a_no(tree):
    fprime, _ = tree
    (fprime / "Svc" / "Subtopologies" / "Sub.fpp").unlink()
    evidence = _evidence(tree, "Svc/Thing", catalog=[REF])
    assert evidence.built == []
    assert evidence.unavailable == ["Ref: Sub.Subtopology, named by Ref.Ref, is not defined in a file read"]
    # what the deployment names itself is still found
    assert len(_evidence(tree, "Svc/Other", catalog=[REF]).built) == 1


@needs_fpp
def test_s5_ambiguous_import_is_not_a_no(tree, monkeypatch, tmp_path):
    fprime, _ = tree
    (fprime / "Svc" / "Subtopologies" / "Again.fpp").write_text("module Sub {\n  topology Subtopology {\n  }\n}\n")
    evidence = _evidence(tree, "Svc/Thing", catalog=[REF])
    assert evidence.built == [] and evidence.unavailable == [
        "Ref: topology Sub.Subtopology is defined 2 times and only some definitions use the component"
    ]
    code, record = _run(check_topology_build, tree, "Svc/Thing", monkeypatch, tmp_path, catalog=[REF])
    assert code == 0 and record["status"] == "skip" and "defined 2 times" in record["detail"]


@needs_fpp
def test_fppi_file_nothing_includes_is_not_read(tree):
    """An instance defined in a file no source includes is unknown: the deployment is undecided."""
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "topology.fpp").write_text(
        "module Ref {\n  deployment topology Ref {\n    instance ghost\n  }\n}\n"
    )
    (fprime / "Ref" / "Top" / "instances.fppi").write_text("instance ghost: Svc.Ghost base id 0x100\n")
    evidence = _evidence(tree, "Svc/Ghost", catalog=[REF])
    assert evidence.built == []
    assert evidence.unavailable == ["Ref: ghost, named by Ref.Ref, is not defined in a file read"]


# --- round 10: one name group, includes spliced in place ----------------------------------------


def _ref_top(tree, text, **more):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "topology.fpp").write_text(text)
    for name, content in more.items():
        (fprime / "Ref" / "Top" / name.replace("_", ".")).write_text(content)
    return lambda module: _evidence(tree, module, catalog=[REF])


@needs_fpp
def test_n1_topology_shadows_an_outer_instance_of_the_same_name(tree):
    """The reviewer's reproducer: `instance foo` is the empty inner topology, not the outer instance."""
    run = _ref_top(
        tree,
        "module Ref {\n  topology foo {\n  }\n  deployment topology Ref {\n    instance foo\n  }\n}\n"
        "instance foo: Svc.Other base id 0x100\n",
    )
    evidence = run("Svc/Other")
    assert evidence.built == [] and evidence.unavailable == []  # decided: not instantiated


@needs_fpp
def test_n1_instance_shadows_an_outer_topology_of_the_same_name(tree):
    run = _ref_top(
        tree,
        "module Ref {\n  instance foo: Svc.Ghost base id 1\n  deployment topology Ref {\n    import foo\n  }\n}\n"
        "instance other: Svc.Other base id 2\ntopology foo {\n  instance other\n}\n",
    )
    assert run("Svc/Other").built == []
    assert len(run("Svc/Ghost").built) == 1


@needs_fpp
def test_n1_same_name_as_topology_and_instance_in_one_module_is_judged_per_definition(tree):
    run = _ref_top(
        tree,
        "module Ref {\n  instance foo: Svc.Other base id 1\n  topology foo {\n  }\n"
        "  deployment topology Ref {\n    instance foo\n  }\n}\n",
    )
    evidence = run("Svc/Other")
    assert evidence.built == []
    assert evidence.unavailable == [
        "Ref: topology Ref.foo is defined 2 times and only some definitions use the component"
    ]


@needs_fpp
def test_inner_module_decides_a_qualified_name_with_no_way_back_out(tree):
    """`Sub.thing` written in Ref, where Ref.Sub exists: it is Ref.Sub.thing, never the outer Sub.thing."""
    run = _ref_top(
        tree,
        "module Ref {\n  module Sub {\n  }\n  deployment topology Ref {\n    instance Sub.thing\n  }\n}\n",
    )
    evidence = run("Svc/Thing")
    assert evidence.built == []
    assert evidence.unavailable == ["Ref: Sub.thing, named by Ref.Ref, is not defined in a file read"]


@needs_fpp
def test_inner_module_decides_a_component_type_too(tree):
    """`Svc.Other` written in Ref, where Ref.Svc exists and has no Other: not the framework's Svc.Other."""
    run = _ref_top(
        tree,
        "module Ref {\n  module Svc {\n  }\n  instance other: Svc.Other base id 1\n"
        "  deployment topology Ref {\n    instance other\n  }\n}\n",
    )
    evidence = run("Svc/Other")
    assert evidence.built == []
    assert evidence.unavailable == ["Ref: component Svc.Other is not defined in a file read"]


@needs_fpp
def test_module_reopened_in_another_file_shadows(tree):
    fprime, _ = tree
    run = _ref_top(
        tree, "module Ref {\n  deployment topology Ref {\n    instance foo\n  }\n}\ninstance foo: Svc.Other base id 1\n"
    )
    assert len(run("Svc/Other").built) == 1
    (fprime / "Ref" / "elsewhere.fpp").write_text("module Ref {\n  instance foo: Svc.Ghost base id 2\n}\n")
    assert run("Svc/Other").built == []
    assert len(run("Svc/Ghost").built) == 1


@needs_fpp
@pytest.mark.parametrize("ref", ["Sub..thing", "Sub.thing."])
def test_reference_that_is_not_a_plain_qualified_name_is_undecided(tree, ref):
    run = _ref_top(tree, f"module Ref {{\n  deployment topology Ref {{\n    instance {ref}\n  }}\n}}\n")
    evidence = run("Svc/Thing")
    assert evidence.built == [] and len(evidence.unavailable) == 1


_N2 = 'module Ref {\n  passive component Mine {\n  }\n  include "inst.fppi"\n  deployment topology Ref {\n    instance f\n  }\n}\ninstance f: Svc.Other base id 9\n'


@needs_fpp
def test_n2_include_is_spliced_where_it_stands(tree):
    """The reviewer's reproducer: the included instance is Ref.f and shadows the outer f."""
    run = _ref_top(tree, _N2, inst_fppi="instance f: Ref.Mine base id 1\n")
    evidence = run("Svc/Other")
    assert evidence.built == [] and evidence.unavailable == []


@needs_fpp
def test_n2_included_instance_is_credited_in_its_real_scope(tree):
    run = _ref_top(tree, _N2, inst_fppi="instance f: Svc.Ghost base id 1\n")
    assert len(run("Svc/Ghost").built) == 1


@needs_fpp
def test_n2_include_that_cannot_be_read_leaves_the_deployment_undecided(tree):
    fprime, _ = tree
    run = _ref_top(tree, _N2)
    evidence = run("Svc/Other")
    assert evidence.built == []
    assert len(evidence.unavailable) == 1 and "topology.fpp does not parse" in evidence.unavailable[0]


@needs_fpp
def test_n2_nested_include_is_relative_to_the_including_file_and_may_define_modules(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "inc").mkdir()
    (fprime / "Ref" / "Top" / "inc" / "inner.fppi").write_text("module Deep {\n  instance g: Svc.Ghost base id 1\n}\n")
    run = _ref_top(
        tree,
        'module Ref {\n  include "inc/outer.fppi"\n  deployment topology Ref {\n    instance Deep.g\n    import Extra\n  }\n}\n',
    )
    (fprime / "Ref" / "Top" / "inc" / "outer.fppi").write_text(
        'include "inner.fppi"\ninstance o: Svc.Other base id 2\ntopology Extra {\n  instance o\n}\n'
    )
    assert len(run("Svc/Ghost").built) == 1
    assert len(run("Svc/Other").built) == 1


@needs_fpp
def test_n2_include_inside_a_topology_and_in_a_comment_or_string(tree):
    run = _ref_top(
        tree,
        'module Ref {\n  instance o: Svc.Other base id 2\n  # include "nothing.fppi"\n'
        '  deployment topology Ref {\n    @ include "nothing.fppi"\n    include "members.fppi"\n  }\n}\n',
        members_fppi="instance o\n",
    )
    evidence = run("Svc/Other")
    assert len(evidence.built) == 1 and evidence.unavailable == []


@needs_fpp
def test_n2_include_of_itself_is_undecided(tree):
    run = _ref_top(tree, 'module Ref {\n  include "topology.fpp"\n  deployment topology Ref {\n  }\n}\n')
    evidence = run("Svc/Other")
    assert evidence.built == [] and len(evidence.unavailable) == 1


@needs_fpp
def test_n2_fpp_file_another_includes_is_never_decided(tree):
    """Whether parts.fpp defines a top-level `f` too (read on its own) is not known."""
    fprime, _ = tree
    _ref_top(
        tree,
        'module Ref {\n  include "parts.fpp"\n}\nmodule Else {\n  deployment topology Ref {\n    instance f\n  }\n}\n',
        parts_fpp="instance f: Svc.Other base id 1\n",
    )
    assert any("parts.fpp, which is not a .fppi file" in u for u in _topology.load(FPP_SYNTAX, fprime).unreadable)


@needs_fpp
def test_component_defined_in_an_include_of_the_module(tree):
    fprime, _ = tree
    (fprime / "Svc" / "Other" / "Other.fpp").write_text('module Svc {\n  include "Other.fppi"\n}\n')
    (fprime / "Svc" / "Other" / "Other.fppi").write_text("passive component Other {\n}\n")
    assert len(_evidence(tree, "Svc/Other", catalog=[REF]).built) == 1


@pytest.mark.parametrize(
    "body",
    [
        "instance other\n    instance late: Svc.Ghost base id 1",  # a definition inside a topology
        "instance other\n    connections C {\n      instance x\n    }",  # a reference in a nested block
        "instance other\n    module M {\n    }",
    ],
)
@needs_fpp
def test_topology_holding_something_not_understood_is_undecided(tree, body):
    run = _ref_top(
        tree,
        f"module Ref {{\n  instance other: Svc.Other base id 3\n  deployment topology Ref {{\n    {body}\n  }}\n}}\n",
    )
    evidence = run("Svc/Other")
    assert evidence.built == [] and "does not parse" in evidence.unavailable[0]


@needs_fpp
def test_locate_specifiers_define_nothing(tree):
    fprime, _ = tree
    run = _ref_top(
        tree,
        'locate instance other at "x.fpp"\nlocate component Svc.Other at "z.fpp"\n'
        "module Ref {\n  instance other: Svc.Other base id 3\n  deployment topology Ref {\n    instance other\n  }\n}\n",
    )
    assert len(run("Svc/Other").built) == 1
    assert (
        set(_topology.load(FPP_SYNTAX, fprime).names) >= {"Ref.other"}
        and "other" not in _topology.load(FPP_SYNTAX, fprime).names
    )


@needs_fpp
def test_hidden_directory_is_read_and_build_directories_are_not(tree):
    fprime, _ = tree
    run = _ref_top(
        tree, "module Ref {\n  deployment topology Ref {\n    instance foo\n  }\n}\ninstance foo: Svc.Other base id 1\n"
    )
    (fprime / ".git").rmdir()
    subprocess.run(["git", "init", "-q", str(fprime)], check=True)
    for name in ("build-fprime-automatic-native", "build-artifacts", ".git"):
        (fprime / name / "x").mkdir(parents=True, exist_ok=True)
        (fprime / name / "x" / "shadow.fpp").write_text("module Ref {\n  instance foo: Svc.Ghost base id 2\n}\n")
    assert len(run("Svc/Other").built) == 1
    (fprime / ".hidden").mkdir()
    (fprime / ".hidden" / "shadow.fpp").write_text("module Ref {\n  instance foo: Svc.Ghost base id 2\n}\n")
    assert run("Svc/Other").built == []  # the hidden file's Ref.foo shadows the outer foo


@needs_fpp
def test_instance_statement_naming_a_topology_is_followed(tree):
    fprime, _ = tree
    text = (fprime / "Ref" / "Top" / "topology.fpp").read_text()
    (fprime / "Ref" / "Top" / "topology.fpp").write_text(text.replace("import Sub.", "instance Sub."))
    assert len(_evidence(tree, "Svc/Thing", catalog=[REF]).built) == 1


@needs_fpp
def test_missing_external_checkout_gives_no_evidence_and_says_so(tree):
    evidence = _evidence(tree, "Drv/Flash", projects=False)
    assert evidence.built == [] and evidence.hardware == []
    assert len(evidence.unavailable) == 1
    assert evidence.unavailable[0].startswith("Board: no checkout of acme/board at ")


@needs_fpp
def test_missing_topology_file_gives_no_evidence_and_says_so(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "topology.fpp").unlink()
    evidence = _evidence(tree, "Svc/Other")
    assert evidence.built == []
    assert evidence.unavailable == [f"Ref: Ref/Top/topology.fpp not found in {fprime}"]


@needs_fpp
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


@needs_fpp
def test_library_submodule_of_external_project_is_read(tree):
    _, projects = tree
    _library(projects)
    evidence = _evidence(tree, "Drv/Flash", catalog=[BOARD])
    assert (
        len(evidence.built) == 1 and "Sensors.bus through Sensors.Subtopology in deployment Board" in evidence.built[0]
    )
    assert len(evidence.hardware) == 1
    assert _evidence(tree, "Svc/Ghost", catalog=[BOARD]).unavailable == []  # read, and not there: decided


@needs_fpp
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


@needs_fpp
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


@needs_fpp
def test_topology_defined_twice_no_definition_uses_it_is_decided(tree):
    _, projects = tree
    _twice(projects, "module Sensors {\n  topology Subtopology {\n  }\n}\n")
    evidence = _evidence(tree, "Svc/Ghost", catalog=[BOARD])
    assert evidence.built == [] and evidence.unavailable == []


@needs_fpp
def test_topology_defined_twice_every_definition_uses_it_is_credited(tree):
    _, projects = tree
    _twice(
        projects,
        "module Sensors {\n  instance spare: Drv.Flash base id 1\n  topology Subtopology {\n    instance spare\n  }\n}\n",
    )
    evidence = _evidence(tree, "Drv/Flash", catalog=[BOARD])
    assert len(evidence.built) == 1 and evidence.unavailable == []


@needs_fpp
def test_topology_defined_twice_definitions_disagree_is_never_credited(tree):
    _, projects = tree
    _twice(projects, "module Sensors {\n  topology Subtopology {\n  }\n}\n")
    evidence = _evidence(tree, "Drv/Flash", catalog=[BOARD])
    assert evidence.built == [] and evidence.hardware == []
    assert evidence.unavailable == [
        "Board: topology Sensors.Subtopology is defined 2 times and only some definitions use the component"
    ]


@needs_fpp
def test_instance_defined_twice_every_definition_is_the_component(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "more.fpp").write_text("module Ref {\n  instance other: Svc.Other base id 9\n}\n")
    evidence = _evidence(tree, "Svc/Other", catalog=[REF])
    assert len(evidence.built) == 1 and evidence.unavailable == []


@needs_fpp
def test_disagreement_does_not_hide_a_certain_credit(tree):
    """Ref.other is in doubt, but the deployment also names Sub.Subtopology, which has Thing for certain."""
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "more.fpp").write_text("module Ref {\n  instance other: Svc.Thing base id 1\n}\n")
    evidence = _evidence(tree, "Svc/Thing", catalog=[REF])
    assert len(evidence.built) == 1 and "Sub.thing through Sub.Subtopology" in evidence.built[0]


@needs_fpp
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


@needs_fpp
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


@needs_fpp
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


@needs_fpp
def test_c1_passes_with_deployment_and_workflow_in_the_evidence(tree, monkeypatch, tmp_path):
    code, record = _run(check_topology_build, tree, "Svc/Thing", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "pass"
    assert "deployment Ref, built by nasa/fprime workflow ref.yml" in record["detail"]
    assert "(+1 more)" in record["detail"]


@needs_fpp
def test_c1_fails_when_every_listed_deployment_was_read(tree, monkeypatch, tmp_path):
    code, record = _run(check_topology_build, tree, "Svc/Unused", monkeypatch, tmp_path)
    assert code == 1 and record["status"] == "fail"
    assert "not instantiated in any deployment in the list of CI-built deployments" in record["failures"][0]


@needs_fpp
def test_c1_is_not_decided_when_a_listed_project_has_no_checkout(tree, monkeypatch, tmp_path):
    code, record = _run(check_topology_build, tree, "Drv/Flash", monkeypatch, tmp_path, projects=False)
    assert code == 0 and record["status"] == "skip"
    assert "no checkout of acme/board" in record["detail"]


@needs_fpp
def test_c2_passes_only_for_a_hardware_deployment(tree, monkeypatch, tmp_path):
    code, record = _run(check_hardware_run, tree, "Drv/Flash", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "pass"
    assert "deployment Board of acme/board" in record["detail"] and "Acme board" in record["detail"]
    # Instantiated, but only in a deployment CI does not run on hardware.
    code, record = _run(check_hardware_run, tree, "Svc/Other", monkeypatch, tmp_path)
    assert code == 1 and record["failures"][0].startswith("no docs/hardware-run.md")


@needs_fpp
def test_c2_without_the_external_checkout_is_as_before(tree, monkeypatch, tmp_path):
    code, record = _run(check_hardware_run, tree, "Drv/Flash", monkeypatch, tmp_path, projects=False)
    assert code == 1 and record["failures"][0].startswith("no docs/hardware-run.md")
    assert "CI deployments not read: Board: no checkout of acme/board" in record["failures"][0]


@needs_fpp
def test_c2_record_decides_when_present(tree, monkeypatch, tmp_path):
    """A failing hardware-run record is not overridden by CI evidence."""
    fprime, _ = tree
    (fprime / "Drv" / "Flash" / "docs").mkdir()
    (fprime / "Drv" / "Flash" / "docs" / "hardware-run.md").write_text(
        "Platform: board\nDeployment: Board\nCommit: abcdef1\nDate: 2026-01-01\nResult: FAIL\nTester: me\n"
    )
    code, record = _run(check_hardware_run, tree, "Drv/Flash", monkeypatch, tmp_path)
    assert code == 1 and any("Result is 'FAIL'" in f for f in record["failures"])


# --- round 11: FPP is read by fpp-syntax; what is not understood is never a NO or a YES ----------

_GLOBAL_F = "instance f: Svc.Other base id 9\n"
_MINE = "module Ref {\n  passive component Mine {\n  }\n"
_TOP = "  topology Ref {\n    instance f\n  }\n}\n"
_SHADOWED = [
    # M1: line continuation, after each keyword
    _MINE + "  instance f \\\n  : Ref.Mine base id 1\n" + _TOP,
    _MINE + "  instance \\\n  f: Ref.Mine base id 1\n" + _TOP,
    "module \\\n Ref {\n  topology \\\n f {\n  }\n  topology \\\n Ref {\n    instance \\\n f\n  }\n}\n",
    "module Ref {\n  passive \\\n component \\\n Mine {\n  }\n  instance f: Mine base id 1\n" + _TOP,
    # M2: escaped names
    "module Ref {\n  topology $f {\n  }\n" + _TOP,
    "module $Ref {\n  topology f {\n  }\n  topology $Ref {\n    instance $f\n  }\n}\n",
    "module Ref {\n  passive component $Mine {\n  }\n  instance $f: $Mine base id 1\n" + _TOP,
    # M4: implements
    "interface I {\n}\nmodule Ref {\n  topology f implements I {\n  }\n" + _TOP,
]


@needs_fpp
@pytest.mark.parametrize("text", _SHADOWED)
def test_m1_m2_m4_shadowing_definition_is_seen(tree, text):
    """The reviewer's reproducers: Ref.f shadows the outer f, however it is written."""
    evidence = _ref_top(tree, text + _GLOBAL_F)("Svc/Other")
    assert evidence.built == [] and evidence.unavailable == []


@needs_fpp
def test_m1_continued_include(tree):
    run = _ref_top(
        tree, _MINE + '  include \\\n "inst.fppi"\n' + _TOP + _GLOBAL_F, inst_fppi="instance f: Ref.Mine base id 1\n"
    )
    evidence = run("Svc/Other")
    assert evidence.built == [] and evidence.unavailable == []


@needs_fpp
@pytest.mark.parametrize(
    "text",
    [
        "module template T {\n  instance f: Ref.Mine base id 1\n}\n" + _MINE + "  expand T\n" + _TOP,
        "module Ref {\n" + _TOP + "module template Unused {\n}\n",
    ],
)
def test_m3_module_template_is_never_credited(tree, text):
    evidence = _ref_top(tree, text + _GLOBAL_F)("Svc/Other")
    assert evidence.built == []
    assert len(evidence.unavailable) == 1 and "which this reader does not handle" in evidence.unavailable[0]


@needs_fpp
def test_m3_template_anywhere_in_the_checkouts_leaves_every_deployment_undecided(tree, monkeypatch, tmp_path):
    fprime, _ = tree
    (fprime / "Svc" / "stray.fpp").write_text("module template T {\n}\n")
    code, record = _run(check_topology_build, tree, "Svc/Unused", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "skip"  # was a NO: nothing listed uses Svc.Unused
    assert _evidence(tree, "Svc/Thing").built == []  # was a YES


@needs_fpp
def test_s1_absolute_name_is_looked_up_from_the_top(tree):
    run = _ref_top(
        tree,
        "module Ref {\n  module Sub {\n    instance thing: .Svc.Ghost base id 1\n  }\n"
        "  topology Ref {\n    instance .Sub.thing\n  }\n}\n",
    )
    assert len(run("Svc/Thing").built) == 1  # the framework's Sub.thing, not Ref.Sub.thing
    assert run("Svc/Ghost").built == []


@needs_fpp
def test_file_that_does_not_parse_leaves_every_deployment_undecided(tree):
    fprime, _ = tree
    (fprime / "Svc" / "broken.fpp").write_text("module Ref {\n  instance f:\n")
    evidence = _evidence(tree, "Svc/Thing")
    assert evidence.built == []
    assert len(evidence.unavailable) == 2 and all("broken.fpp does not parse" in u for u in evidence.unavailable)


def _inject(monkeypatch, where):
    """Make the parser report one construct the reader has never heard of, in every file that
    has a topology: among the members of the first module, or of the first topology."""
    real = _topology.syntax_tree

    def find(nodes, kinds):
        for node in nodes:
            found = node if node[0] in kinds else find(node[1], kinds)
            if found:
                return found
        return None

    def patched(tool, path, expand=False):
        nodes = real(tool, path, expand)
        topology = find(nodes, _topology._TOPOLOGIES)
        if topology:
            target = topology if where == "topology" else find(nodes, ("def module",))
            target[1].append(("def construct of a later FPP", [("ident f", [])]))
        return nodes

    monkeypatch.setattr(_topology, "syntax_tree", patched)


@needs_fpp
@pytest.mark.parametrize("where", ["module", "topology"])
@pytest.mark.parametrize("module", ["Svc/Thing", "Svc/Other", "Drv/Flash", "Svc/Unused", "Svc/Ghost"])
def test_unknown_construct_in_any_fixture_topology_is_never_a_yes_or_a_no(tree, monkeypatch, tmp_path, where, module):
    """The invariant: input the reader does not completely understand gives UNCHECKED."""
    _inject(monkeypatch, where)
    evidence = _evidence(tree, module)
    assert evidence.built == [] and evidence.hardware == [] and evidence.unavailable
    code, record = _run(check_topology_build, tree, module, monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "skip"


# Pure Python from here: no fpp-syntax needed.

_LISTING = """def module
  ident Ref
  @ def component instance
  def component
    kind passive
    ident Mine
    spec event
      ident E
      format def component instance
               ident f
               component qual ident Svc.Other
  def constant
    ident text
    literal string first
                   def module
                     ident Fake
  def component instance
    ident f
    component qual ident Mine
    base id literal int 1
  def topology
    ident Ref
    implements
      qual ident I
    spec interface instance
      qual ident f
    spec connection graph direct
      ident C
def component instance
  ident f
  component qual ident Svc.Other
"""


def _model(listing):
    model = _topology.Model()
    _topology._define(_topology.tree(listing), (), Path("x.fpp"), model)
    return model


def test_listing_is_read_strings_and_annotations_are_not_nodes():
    model = _model(_LISTING)
    assert set(model.names) == {"Ref.f", "Ref.Ref", "f"} and model.modules == {"Ref"}
    assert set(model.components) == {"Ref.Mine"}
    assert model.names["Ref.Ref"][0].refs == [("instance", "f")] and model.names["Ref.Ref"][0].unknown == []
    verdict, _, _ = _topology.instance_of(model, model.names["Ref.Ref"][0], {"Svc.Other": {Path("o.fpp")}})
    assert verdict == _topology.NO


@pytest.mark.parametrize(
    "member",
    ["expand\n    qual ident T", "def module template\n    ident T", "spec include\n    file x.fppi", "def anything"],
)
def test_unknown_member_of_a_module_is_unreadable(member):
    with pytest.raises(_topology.Unreadable, match="does not handle"):
        _model(_LISTING.replace("  def constant\n", f"  {member}\n  def constant\n"))
    with pytest.raises(_topology.Unreadable, match="does not handle"):
        _model(_LISTING + member.replace("\n    ", "\n  ") + "\n")


@pytest.mark.parametrize(
    "member",
    [
        "    def component instance\n      ident g\n",
        "    spec include\n      file x.fppi\n",
        "    spec anything new\n",
        "    spec interface instance\n      qual ident f\n      something more\n",
        "    spec interface instance\n",
    ],
)
def test_unknown_member_of_a_topology_is_undecided_even_beside_a_credit(member):
    model = _model(_LISTING.replace("    implements\n", member + "    implements\n"))
    top = model.names["Ref.Ref"][0]
    assert top.unknown
    for components in ({"Ref.Mine": {Path("x.fpp")}}, {"Svc.Other": {Path("o.fpp")}}):
        assert _topology.instance_of(model, top, components)[0] == _topology.UNDECIDED


@pytest.mark.parametrize(
    "listing",
    [
        "def module\n",  # no name
        "def module\n  ident A\n  ident B\n",
        "def component instance\n  ident f\n",  # no type
        "def module\n  ident A\n   def component\n",  # odd indentation
    ],
)
def test_listing_that_is_not_as_expected_is_unreadable(listing):
    with pytest.raises(_topology.Unreadable):
        _model(listing)


def _fake_tool(tmp_path, monkeypatch, body, version=None):
    """A stand-in `fpp-syntax` on PATH: the right banner, then `body` for every parse."""
    tool = tmp_path / "bin" / "fpp-syntax"
    tool.parent.mkdir()
    banner = f"fpp-syntax v{version or FPP_VERSION or '0'}"
    tool.write_text(f'#!/bin/sh\nif [ "$1" = --help ]; then echo "{banner}"; exit 0; fi\n{body}\n')
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tool.parent}:/usr/bin:/bin")
    monkeypatch.setattr(_topology.sys, "executable", str(tool.parent / "python"))


def _undecided(tree, monkeypatch, tmp_path, note):
    """Neither check may say YES or NO from the list; Svc/Thing would be YES, Svc/Unused NO."""
    for module in ("Svc/Thing", "Svc/Unused"):
        evidence = _evidence(tree, module)
        assert evidence.built == [] and evidence.hardware == []
        assert len(evidence.unavailable) >= 1 and all(note in u for u in evidence.unavailable)
        code, record = _run(check_topology_build, tree, module, monkeypatch, tmp_path)
        assert code == 0 and record["status"] == "skip" and note in record["detail"]


def test_fpp_syntax_missing_is_undecided(tree, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(_topology.sys, "executable", str(tmp_path / "python"))
    _undecided(tree, monkeypatch, tmp_path, "is not installed, so FPP cannot be read")


def test_fpp_syntax_of_another_version_is_undecided(tree, monkeypatch, tmp_path):
    _fake_tool(tmp_path, monkeypatch, "exit 0", version="0.0.1")
    _undecided(tree, monkeypatch, tmp_path, "is fpp-syntax v0.0.1")


def test_checkout_that_does_not_pin_fpp_is_undecided(tree, monkeypatch, tmp_path):
    fprime, _ = tree
    (fprime / "requirements.txt").write_text("fprime-fpp>=1\n")
    _undecided(tree, monkeypatch, tmp_path, "does not pin fprime-fpp")
    (fprime / "requirements.txt").unlink()
    _undecided(tree, monkeypatch, tmp_path, "does not pin fprime-fpp")


def test_fpp_syntax_that_fails_is_undecided(tree, monkeypatch, tmp_path):
    _fake_tool(tmp_path, monkeypatch, "echo 'error: internal' >&2; exit 1")
    _undecided(tree, monkeypatch, tmp_path, "does not parse: error: internal")


def test_fpp_syntax_printing_a_tree_not_understood_is_undecided(tree, monkeypatch, tmp_path):
    _fake_tool(tmp_path, monkeypatch, "echo 'def module'; echo '  ident Svc'; echo '  def novelty'")
    _undecided(tree, monkeypatch, tmp_path, "which this reader does not handle")


# --- round 12 ------------------------------------------------------------------------------------


@needs_fpp
def test_mf1_included_fpp_file_leaves_every_deployment_undecided(tree, monkeypatch, tmp_path):
    """The reviewer's reproducer: shadow.fpp is included by z.fpp and is a source too."""
    fprime, _ = tree
    top = fprime / "Ref" / "Top"
    (top / "topology.fpp").write_text(
        "passive component Mine {\n}\nmodule Ref {\n  topology Ref {\n    instance f\n  }\n}\n"
    )
    (top / "shadow.fpp").write_text("module Ref {\n  instance f: Mine base id 1\n}\n")
    (top / "z.fpp").write_text('module Q {\n  include "shadow.fpp"\n}\n')
    (fprime / "Svc" / "Other" / "inst.fpp").write_text("instance f: Svc.Other base id 9\n")
    for module in ("Svc/Other", "Svc/Thing", "Svc/Unused"):
        evidence = _evidence(tree, module)
        assert evidence.built == [] and evidence.hardware == []
        assert evidence.unavailable and all("shadow.fpp, which is not a .fppi file" in u for u in evidence.unavailable)
    code, record = _run(check_topology_build, tree, "Svc/Other", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "skip"


@needs_fpp
def test_mf1_fppi_include_still_decides(tree):
    fprime, _ = tree
    top = fprime / "Ref" / "Top"
    (top / "topology.fpp").write_text(
        'passive component Mine {\n}\nmodule Ref {\n  include "shadow.fppi"\n  topology Ref {\n    instance f\n  }\n}\n'
    )
    (top / "shadow.fppi").write_text('include "inner.fppi"\n')
    (top / "inner.fppi").write_text("instance f: Mine base id 1\n")
    (fprime / "Svc" / "Other" / "inst.fpp").write_text("instance f: Svc.Other base id 9\n")
    evidence = _evidence(tree, "Svc/Other")
    assert evidence.built == [] and not any(u.startswith("Ref:") for u in evidence.unavailable)


@needs_fpp
def test_mf1_fppi_that_includes_an_fpp_is_undecided(tree):
    fprime, _ = tree
    top = fprime / "Ref" / "Top"
    (top / "a.fpp").write_text('include "b.fppi"\n')
    (top / "b.fppi").write_text('include "c.fpp"\n')
    (top / "c.fpp").write_text("module Ref {\n}\n")
    evidence = _evidence(tree, "Svc/Thing")
    assert evidence.built == [] and all("c.fpp, which is not a .fppi file" in u for u in evidence.unavailable)


@needs_fpp
def test_sf2_include_path_over_two_lines_is_undecided(tree):
    fprime, _ = tree
    (fprime / "Ref" / "Top" / "a.fpp").write_text('module Q {\n  include "a\\\nb.fppi"\n}\n')
    evidence = _evidence(tree, "Svc/Thing")
    assert evidence.built == [] and all("include not understood" in u for u in evidence.unavailable)


@pytest.mark.parametrize(
    "children",
    [
        "    file a\n    b.fppi\n",  # SF-2: a path over two lines
        "    file a.fppi\n    something more\n",  # SF-1
        "    file a.fppi\n      child\n",
        "    path a.fppi\n",
        "",
    ],
)
def test_sf1_include_node_that_is_not_one_file_is_unreadable(children):
    with pytest.raises(_topology.Unreadable, match="include not understood"):
        _topology._includes(_topology.tree("def module\n  ident Q\n  spec include\n" + children))


def test_include_node_with_one_file_is_read():
    listing = "def module\n  ident Q\n  spec include\n    file dir/a b.fppi\n"
    assert _topology._includes(_topology.tree(listing)) == ["dir/a b.fppi"]


def test_sf3_two_differing_pins_are_undecided(tree, monkeypatch, tmp_path):
    fprime, _ = tree
    (fprime / "requirements.txt").write_text(f"fprime-fpp=={FPP_VERSION or '0'}\nfprime-fpp==9.9.9\n")
    _undecided(tree, monkeypatch, tmp_path, "pins fprime-fpp to ")


@needs_fpp
def test_sf3_the_same_pin_twice_is_one_pin(tree):
    fprime, _ = tree
    (fprime / "requirements.txt").write_text(f"fprime-fpp=={FPP_VERSION}\nfprime-fpp=={FPP_VERSION}\n")
    assert len(_evidence(tree, "Svc/Thing").built) >= 1


# --- round 13 ------------------------------------------------------------------------------------

_SHADOW = "module Ref {\n  instance foo: Svc.Ghost base id 2\n}\n"
_FOO_TOP = "module Ref {\n  deployment topology Ref {\n    instance foo\n  }\n}\ninstance foo: Svc.Other base id 1\n"


def _git(fprime, *args):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", str(fprime), *identity, *args], check=True, capture_output=True)


@needs_fpp
@pytest.mark.parametrize("name", ["build-artifacts", "build-fprime-automatic-native"])
def test_mf1_tracked_file_in_a_build_named_directory_is_read(tree, name):
    """The reviewer's reproducer: the shadowing Ref.foo is in Ref/Top/build-artifacts, tracked."""
    fprime, _ = tree
    run = _ref_top(tree, _FOO_TOP)
    (fprime / ".git").rmdir()
    _git(fprime, "init", "-q")
    shadow = fprime / "Ref" / "Top" / name / "s.fpp"
    shadow.parent.mkdir()
    shadow.write_text(_SHADOW)
    assert len(run("Svc/Other").built) == 1  # not tracked: build output, skipped
    _git(fprime, "add", str(shadow))
    evidence = run("Svc/Other")
    assert evidence.built == [] and evidence.unavailable == []  # tracked: read, Ref.foo shadows


@needs_fpp
def test_mf1_build_named_directory_git_cannot_judge_is_undecided(tree, monkeypatch, tmp_path):
    fprime, _ = tree
    run = _ref_top(tree, _FOO_TOP)
    (fprime / "build-artifacts").mkdir()  # the fixture's .git is an empty directory: no repository
    for module in ("Svc/Other", "Svc/Unused"):
        evidence = run(module)
        assert evidence.built == [] and "git could not say whether" in evidence.unavailable[0]
    code, record = _run(check_topology_build, tree, "Svc/Unused", monkeypatch, tmp_path)
    assert code == 0 and record["status"] == "skip"


def test_mf1_no_git_is_unreadable(tmp_path, monkeypatch):
    (tmp_path / "build-artifacts").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(_topology.Unreadable, match="git could not be asked"):
        _topology._fpp_files(tmp_path)
    assert "git could not be asked" in _topology.load("fpp-syntax", tmp_path).unreadable[0]


@needs_fpp
def test_sf1_fppi_reached_as_a_source_through_a_link_is_undecided(tree):
    fprime, _ = tree
    top = fprime / "Ref" / "Top"
    run = _ref_top(tree, 'module Ref {\n  include "inst.fppi"\n  deployment topology Ref {\n    instance foo\n  }\n}\n')
    (top / "inst.fppi").write_text("instance foo: Svc.Other base id 1\n")
    assert len(run("Svc/Other").built) == 1
    (top / "link.fpp").symlink_to(top / "inst.fppi")
    evidence = run("Svc/Other")
    assert evidence.built == [] and "is also a source read on its own" in evidence.unavailable[0]


@needs_fpp
def test_sf1_included_link_to_an_fpp_is_undecided(tree):
    fprime, _ = tree
    top = fprime / "Ref" / "Top"
    run = _ref_top(tree, 'module Ref {\n  include "link.fppi"\n  deployment topology Ref {\n    instance foo\n  }\n}\n')
    (top / "real.fpp").write_text("instance foo: Svc.Other base id 1\n")
    (top / "link.fppi").symlink_to(top / "real.fpp")
    evidence = run("Svc/Other")
    assert evidence.built == [] and "real.fpp, which is not a .fppi file" in evidence.unavailable[0]


# --- after round 20: a virtual environment in the checkout, --deployment with an undecided list ---


@needs_fpp
def test_untracked_site_packages_of_a_virtual_environment_is_skipped(tree):
    """fprime-venv holds template .fpp files that do not parse; they are not build sources."""
    fprime, _ = tree
    run = _ref_top(tree, _FOO_TOP)
    (fprime / ".git").rmdir()
    _git(fprime, "init", "-q")
    venv = fprime / "fprime-venv"
    template = venv / "lib" / "python3.12" / "site-packages" / "templates" / "{{name}}.fpp"
    template.parent.mkdir(parents=True)
    template.write_text("module {{name}} {\n}\n")
    assert run("Svc/Other").built == [] and "does not parse" in run("Svc/Other").unavailable[0]
    (venv / "pyvenv.cfg").write_text("")
    (venv / "bin").mkdir()
    (venv / "bin" / "python").write_text("")
    assert run("Svc/Other").built == []  # pyvenv.cfg without a home line: not an environment
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    evidence = run("Svc/Other")
    assert len(evidence.built) == 1 and evidence.unavailable == []  # untracked site-packages: skipped
    _git(fprime, "add", str(template))
    evidence = run("Svc/Other")
    assert evidence.built == [] and "does not parse" in evidence.unavailable[0]  # tracked: read


@needs_fpp
@pytest.mark.parametrize("where", ["gen", "fprime-venv", "fprime-venv/lib/python3.12"])
def test_fpp_beside_pyvenv_cfg_outside_site_packages_is_read(tree, where):
    """Round 21: a shadowing Ref.foo in an untracked directory that holds pyvenv.cfg is still read."""
    fprime, _ = tree
    run = _ref_top(tree, _FOO_TOP)
    (fprime / ".git").rmdir()
    _git(fprime, "init", "-q")
    venv = fprime / "Ref" / "Top" / where.split("/")[0]
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python").write_text("")
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    shadow = fprime / "Ref" / "Top" / where / "s.fpp"
    shadow.parent.mkdir(parents=True, exist_ok=True)
    shadow.write_text(_SHADOW)
    evidence = run("Svc/Other")
    assert evidence.built == [] and evidence.unavailable == []  # read: Ref.foo shadows


@needs_fpp
def test_c1_with_a_deployment_is_not_decided_when_a_listed_deployment_was_not_read(tree, monkeypatch, tmp_path):
    """--deployment given, the component is not in it and a listed project has no checkout: not NO."""
    fprime, directory = tree
    monkeypatch.setattr(_topology, "load_catalog", lambda: CATALOG)
    which = check_topology_build.shutil.which
    monkeypatch.setattr(
        check_topology_build.shutil,
        "which",
        lambda name, *a, **k: "/usr/bin/true" if name == "fprime-util" else which(name, *a, **k),
    )
    out = tmp_path / "records.jsonl"

    def check(module, projects):
        code = check_topology_build.main(
            [
                "--module",
                str(fprime / module),
                "--deployment",
                str(fprime / "Ref"),
                "--ci-projects",
                str(projects),
                "--json-output",
                str(out),
            ]
        )
        return code, json.loads(out.read_text().splitlines()[-1])

    code, record = check("Drv/Flash", fprime / "nowhere")
    assert code == 0 and record["status"] == "skip" and "no checkout of acme/board" in record["detail"]
    code, record = check("Svc/Unused", directory)
    assert code == 1 and record["status"] == "fail"  # every listed deployment read: decided NO


def test_c1_build_failure_is_no_even_when_a_listed_deployment_was_not_read(tree, monkeypatch, tmp_path):
    """Round 21: two --deployment values, the build of the one holding the component fails."""
    fprime, _ = tree
    monkeypatch.setattr(_topology, "load_catalog", lambda: CATALOG)
    script = tmp_path / "bin" / "fprime-util"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\necho boom\nexit 1\n")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{script.parent}:{os.environ['PATH']}")
    mine, other = tmp_path / "Mine", tmp_path / "Empty"
    mine.mkdir()
    other.mkdir()
    (mine / "top.fpp").write_text("instance unused: Svc.Unused base id 1\n")
    out = tmp_path / "records.jsonl"
    code = check_topology_build.main(
        [
            "--module",
            str(fprime / "Svc" / "Unused"),
            "--component",
            "Unused",
            "--deployment",
            str(mine),
            "--deployment",
            str(other),
            "--ci-projects",
            str(fprime / "nowhere"),
            "--json-output",
            str(out),
        ]
    )
    record = json.loads(out.read_text().splitlines()[-1])
    assert code == 1 and record["status"] == "fail" and "topology build failed" in record["failures"][0]


@pytest.mark.parametrize(
    "config, python, lib, expected",
    [
        ("home = /usr/bin\n", "file", "python3.12", True),
        ("home =\nversion = 3.12\n", "file", "python3.12", False),
        ("home = /usr/bin\n", "dir", "python3.12", False),
        ("home = /usr/bin\n", "file", "pythonlibs", False),
    ],
)
def test_site_packages_is_recognised_only_in_a_whole_virtual_environment(tmp_path, config, python, lib, expected):
    """Round 22: an empty home, bin/python as a directory and lib/pythonlibs are not an environment."""
    (tmp_path / "pyvenv.cfg").write_text(config)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "python").mkdir() if python == "dir" else (tmp_path / "bin" / "python").write_text("")
    packages = tmp_path / "lib" / lib / "site-packages"
    packages.mkdir(parents=True)
    assert _topology._site_packages(packages) is expected
