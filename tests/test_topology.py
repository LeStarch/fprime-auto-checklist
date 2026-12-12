"""C1 (row 5.2): a component counts as added to a topology when a CI-built deployment instantiates it."""

import json
from pathlib import Path

import pytest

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


def _workflow(repo: Path, text: str) -> None:
    """Write the CI workflow; one that names no trigger is given a CI trigger."""
    if "on:" not in text:
        text = "on: [push, pull_request]\n" + text
    (repo / ".github" / "workflows" / "ci.yml").write_text(text)


def _repo(tmp_path: Path, workflow: str = _WORKFLOW) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    _workflow(tmp_path, workflow)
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
    (tmp_path / "Deployments" / "CMakeLists.txt").write_text(
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Dep/")\n'
    )
    (tmp_path / "Deployments" / "Dep" / "CMakeLists.txt").write_text(
        'add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Top/")\n'
    )
    (tmp_path / "CMakeLists.txt").write_text("add_subdirectory(examples/Old)\n")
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
    repo = _repo(tmp_path, _WORKFLOW + "      - run: fprime-util build --all\n")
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


def _old(repo: Path, cmake: str, keyword: str = "deployment topology") -> None:
    """A deployment in the root project, beside the one CI builds in ``Deployments``."""
    top = repo / "examples" / "Old" / "Top"
    top.mkdir(parents=True)
    (top / "topology.fpp").write_text(
        "module Old {\n  instance u: Svc.Unused base id 1\n  %s Old {\n    instance u\n  }\n}\n" % keyword
    )
    (top / "CMakeLists.txt").write_text(cmake)
    (top.parent / "CMakeLists.txt").write_text("add_fprime_subdirectory(Top)\n")


_REGISTERED = 'register_fprime_module(AUTOCODER_INPUTS "${CMAKE_CURRENT_LIST_DIR}/topology.fpp")\n'


def test_commented_out_registration_does_not_count(tmp_path):
    repo = _repo(tmp_path, "jobs:\n  b:\n    steps:\n      - run: fprime-util build\n")
    _old(repo, _REGISTERED)
    assert _c1(repo, "Unused", tmp_path)["status"] == "pass"
    for cmake in (
        "# register_fprime_module(topology.fpp)\n",
        'register_fprime_module(AUTOCODER_INPUTS "x.fpp") # topology.fpp\n',
        'register_fprime_module(AUTOCODER_INPUTS "mytopology.fpp" "Other/topology.fpp" "topology.fppi")\n',
    ):
        (repo / "examples" / "Old" / "Top" / "CMakeLists.txt").write_text(cmake)
        assert _c1(repo, "Unused", tmp_path)["status"] == "fail", cmake


def test_build_in_another_directory_does_not_build_the_root_project(tmp_path):
    repo = _repo(tmp_path)  # the workflow builds in Deployments only
    _old(repo, _REGISTERED)
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"
    assert _c1(repo, "Thing", tmp_path)["status"] == "pass"
    _workflow(
        repo, "jobs:\n  b:\n    steps:\n      - run: |\n          cd ./Deployments\n          fprime-util build\n"
    )
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"
    assert _c1(repo, "Thing", tmp_path)["status"] == "pass"


def test_build_in_a_sibling_directory_of_the_same_project_does_not_count(tmp_path):
    repo = _repo(tmp_path, "jobs:\n  b:\n    steps:\n      - run: cd examples/Other && fprime-util build\n")
    (repo / "examples" / "Other").mkdir(parents=True)
    _old(repo, _REGISTERED)
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"
    _workflow(
        repo, "jobs:\n  b:\n    steps:\n      - run: |\n          cd examples/Old\n          fprime-util build -j4\n"
    )
    assert _c1(repo, "Unused", tmp_path)["status"] == "pass"


def test_text_that_only_mentions_a_build_is_not_a_build(tmp_path):
    for step in (
        "      - run: echo fprime-util build is not run here\n",
        "      - name: fprime-util build\n        run: ls\n",
        "      - run: fprime-util build --target Svc_Other\n",
        "      - run: fprime-util generate\n",
        "      - run: fprime-util build\n        working-directory: ${{ matrix.dir }}\n",
        "      - run: cd $WHERE && fprime-util build\n",
        "      - uses: nasa/fprime-actions/setup@devel\n",
    ):
        repo = _repo(tmp_path / str(abs(hash(step))), "jobs:\n  b:\n    steps:\n" + step)
        assert _topology.ci_projects(repo) == {}, step
    for step in (
        "      - shell: bash\n        run: |\n          fprime-util generate 2>&1 | cat\n          fprime-util build -j4 2>&1 | cat\n",
        "      - uses: nasa/fprime-actions/build@devel\n",
        "      - run: fprime-util build --all\n        working-directory: ${{ github.workspace }}\n",
    ):
        repo = _repo(tmp_path / str(abs(hash(step))), "jobs:\n  b:\n    steps:\n" + step)
        assert list(_topology.ci_projects(repo)) == [repo.resolve()], step


def test_repository_without_the_deployment_keyword_reads_cmake_for_deployments(tmp_path):
    repo = _repo(tmp_path, "jobs:\n  b:\n    steps:\n      - run: fprime-util build\n")
    dep = repo / "Deployments" / "Dep" / "Top" / "topology.fpp"
    dep.write_text(dep.read_text().replace("deployment topology", "topology"))
    _old(repo, _REGISTERED, keyword="topology")
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"  # a plain topology, no deployment registered
    (repo / "examples" / "Old" / "CMakeLists.txt").write_text(
        "add_fprime_subdirectory(Top)\n# register_fprime_deployment(\n"
    )
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"
    (repo / "examples" / "Old" / "CMakeLists.txt").write_text(
        "add_fprime_subdirectory(Top)\nregister_fprime_deployment(\n  SOURCES Main.cpp\n)\n"
    )
    record = _c1(repo, "Unused", tmp_path)
    assert record["status"] == "pass" and "deployment Old.Old" in record["detail"]
    # With the keyword in use anywhere, only the keyword counts.
    dep.write_text(dep.read_text().replace("topology Dep", "deployment topology Dep"))
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"


# Review round 2, row 4: the workflow is read as YAML; only a plain build that can run counts.
def test_disabled_or_non_ci_build_is_not_a_build(tmp_path):
    job = "jobs:\n  b:\n    steps:\n"
    for name, workflow in {
        "step-if-false": job
        + "      - if: false\n        run: |\n          cd Deployments\n          fprime-util build\n",
        "step-if-false-expression": job + "      - if: ${{ false }}\n        run: fprime-util build\n",
        "job-if-false": "jobs:\n  b:\n    if: false\n    steps:\n      - run: fprime-util build\n",
        "dispatch-only": "on:\n  workflow_dispatch:\n" + job + "      - run: fprime-util build\n",
        "release-only": "on: release\n" + job + "      - run: fprime-util build\n",
        "false-and": job + "      - run: false && fprime-util build\n",
        "or": job + "      - run: fprime-util generate || fprime-util build\n",
        "check": job + "      - run: fprime-util check --all\n",
        "ut-build": job + "      - run: fprime-util build --ut\n",
        "ut-action": job + "      - uses: nasa/fprime-actions/run-unit-tests@devel\n",
        "heredoc": job
        + "      - run: |\n          cat > notes.txt <<EOF\n          fprime-util build\n          EOF\n",
        "comment": job + "      - run: |\n          ls # fprime-util build\n          # fprime-util build\n",
        "quoted": job + "      - run: echo 'x; fprime-util build'\n",
        "subshell-or": job + "      - run: true || (fprime-util build)\n",
        "not-yaml": "jobs: [\n      - run: fprime-util build\n",
        "after-heredoc": job
        + "      - run: |\n          cat > n.txt <<EOF\n          text\n          EOF\n          fprime-util build -j4\n",
        "continued": job
        + "      - run: |\n          fprime-util generate &&\n            fprime-util build --all --jobs \"$(nproc || printf '%s\\n' 1)\" 2>&1 | cat\n",
    }.items():
        repo = _repo(tmp_path / name, workflow)
        assert _topology.ci_projects(repo) == {}, name
        assert _c1(repo, "Thing", tmp_path)["status"] == "fail", name
    for name, workflow in {
        "if-expression": job + "      - if: github.event_name == 'push'\n        run: fprime-util build\n",
        "schedule": "on:\n  schedule:\n    - cron: '0 0 * * *'\n  workflow_dispatch:\n"
        + job
        + "      - run: fprime-util build\n",
        "action-input": job
        + '      - uses: nasa/fprime-actions/build@devel\n        with:\n          working-directory: "."\n',
    }.items():
        repo = _repo(tmp_path / name, workflow)
        assert list(_topology.ci_projects(repo)) == [repo.resolve()], name
    repo = _repo(
        tmp_path / "job-default",
        "jobs:\n  b:\n    defaults:\n      run:\n        working-directory: Deployments\n    steps:\n      - run: fprime-util build\n",
    )
    assert list(_topology.ci_projects(repo)) == [(repo / "Deployments").resolve()]


# Review round 2, row 5: the registration must be one the project's build reads.
_BUILD_ROOT = "jobs:\n  b:\n    steps:\n      - run: fprime-util build\n"


def test_registration_in_a_turned_off_branch_does_not_count(tmp_path):
    for name, cmake in {
        "if-false": "if (FALSE)\n%s\nendif()\n",
        "if-0": "if(0)\n%s\nendif()\n",
        "else-of-true": "if (TRUE)\nelse()\n%s\nendif()\n",
        "nested": "if (OFF)\n  if (UNIX)\n%s\n  endif()\nendif()\n",
        # Round 6: a registration counts only at the top level of its file.
        "condition": "if (UNIX)\n%s\nendif()\n",
        "if-true": "if (TRUE)\n%s\nendif()\n",
        "else-of-false": "if (FALSE)\nelse()\n%s\nendif()\n",
        "not-true": "if (NOT TRUE)\n%s\nendif()\n",
        "zero-and": "if (0 AND FOO)\n%s\nendif()\n",
        "function": "function(extra)\n%s\nendfunction()\n",
        "macro": "macro(extra)\n%s\nendmacro()\n",
        "after-return": "return()\n%s\n",
        "empty-foreach": "foreach(d IN ITEMS)\n%s\nendforeach()\n",
        "one-line-if": "if (FALSE) %s endif()\n",
        "unused-set": 'set(UNUSED "topology.fpp")\n%.0s',
        "bracket-comment": '#[[ register_fprime_module(AUTOCODER_INPUTS\n"topology.fpp") ]]\n%.0s',
        "unclosed": "%s\nregister_fprime_module(\n",
    }.items():
        repo = _repo(tmp_path / name, _BUILD_ROOT)
        _old(repo, cmake % _REGISTERED)
        assert _c1(repo, "Unused", tmp_path)["status"] == "fail", name
    for name, cmake in {
        "after": "if (FALSE)\nendif()\n%s\n",
        "old-style": 'set(SOURCE_FILES\n  "${CMAKE_CURRENT_LIST_DIR}/topology.fpp"\n)\nregister_fprime_module()\n%.0s',
        "bracket-comment-before": "#[[ if (FALSE)\n]]\n%s\n",
    }.items():
        repo = _repo(tmp_path / name, _BUILD_ROOT)
        _old(repo, cmake % _REGISTERED)
        assert _c1(repo, "Unused", tmp_path)["status"] == "pass", name


def test_topology_directory_the_project_never_adds_does_not_count(tmp_path):
    repo = _repo(tmp_path, _BUILD_ROOT)
    _old(repo, _REGISTERED)
    assert _c1(repo, "Unused", tmp_path)["status"] == "pass"
    parent = repo / "examples" / "Old" / "CMakeLists.txt"
    for text in (
        "",
        "# add_fprime_subdirectory(Top)\n",
        "if (FALSE)\nadd_fprime_subdirectory(Top)\nendif()\n",
        "add_fprime_subdirectory(${SOMEWHERE}/Top)\n",
        "add_fprime_subdirectory(Other)\n",
    ):
        parent.write_text(text)
        assert _c1(repo, "Unused", tmp_path)["status"] == "fail", text
    parent.write_text('include("${CMAKE_CURRENT_LIST_DIR}/dirs.cmake")\n')
    (parent.parent / "dirs.cmake").write_text('add_fprime_subdirectory("${CMAKE_CURRENT_LIST_DIR}/Top/")\n')
    assert _c1(repo, "Unused", tmp_path)["status"] == "pass"
    (repo / "CMakeLists.txt").write_text("")  # the project root no longer adds examples/Old
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"


def test_deployment_registered_in_a_turned_off_branch_is_not_a_deployment(tmp_path):
    repo = _repo(tmp_path, _BUILD_ROOT)
    dep = repo / "Deployments" / "Dep" / "Top" / "topology.fpp"
    dep.write_text(dep.read_text().replace("deployment topology", "topology"))
    _old(repo, _REGISTERED, keyword="topology")
    parent = repo / "examples" / "Old" / "CMakeLists.txt"
    parent.write_text("add_fprime_subdirectory(Top)\nif (FALSE)\nregister_fprime_deployment(\n)\nendif()\n")
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"
    parent.write_text("add_fprime_subdirectory(Top)\nregister_fprime_deployment(\n)\n")
    assert _c1(repo, "Unused", tmp_path)["status"] == "pass"


# Review round 4, row 11: constant `if:` expressions are evaluated.
@pytest.mark.parametrize(
    "condition",
    [
        "${{ false && true }}",
        "false && github.event_name == 'push'",
        "${{ github.event_name == 'push' && false }}",
        "${{ !true }}",
        "${{ (false) }}",
        "${{ false || false }}",
        "${{ !(true || github.ref == 'x') }}",
        "${{ 1 == 2 }}",
        "${{ 'a' != 'a' }}",
        "${{ 0 }}",
        "${{ '' }}",
        "${{ null }}",
        "${{ failure() }}",
        "${{ cancelled() && true }}",
        "FALSE",
        # Review round 5, row 6: relational operators, status functions, pure functions
        "${{ 1 > 2 }}",
        "${{ 2 < 1 }}",
        "${{ 1 >= 2 }}",
        "${{ 2 <= 1 }}",
        "${{ 'b' < 'a' }}",
        "${{ !always() }}",
        "${{ !success() }}",
        "${{ always() == false }}",
        "${{ !success() && !failure() && !cancelled() }}",
        "${{ success() && failure() }}",
        "${{ contains('a', 'b') }}",
        "${{ contains('abc', 'B') && false }}",
        "${{ startsWith('a', 'b') }}",
        "${{ endsWith('ab', 'a') }}",
        "${{ fromJSON('false') }}",
        "${{ fromJSON('0') }}",
        "${{ 0x0 }}",
        "${{ NaN }}",
        "${{ NaN == NaN }}",
        "${{ -0 }}",
        "${{ 0 != '' }}",
        "${{ null != false }}",
        "${{ 'A' != 'a' }}",
        "${{ 1 == '2' }}",
        "${{ true == 'true' }}",
        "${{ (1 > 2) || (github.ref == 'x' && false) }}",
    ],
)
def test_a_constant_false_condition_disables_the_build(tmp_path, condition):
    job = "jobs:\n  b:\n    steps:\n"
    step = job + f'      - if: "{condition}"\n        run: fprime-util build\n'
    whole = f'jobs:\n  b:\n    if: "{condition}"\n    steps:\n      - run: fprime-util build\n'
    for name, workflow in (("step", step), ("job", whole)):
        repo = _repo(tmp_path / name, workflow)
        assert _topology.ci_projects(repo) == {}, name
        assert _c1(repo, "Thing", tmp_path)["status"] == "fail", name


@pytest.mark.parametrize(
    "condition",
    [
        "${{ true }}",
        "${{ false || true }}",
        "${{ !false }}",
        "${{ true && github.event_name == 'push' }}",
        "${{ false || github.event_name == 'push' }}",
        "${{ always() }}",
        "${{ contains(github.ref, 'false') }}",
        "${{ github.event_name == 'false' }}",
        "${{ 1 == 1 }}",
        "success() && !cancelled()",
        # Review round 5, row 6: true, or decided by the run
        "${{ 2 > 1 }}",
        "${{ 1 <= 1 }}",
        "${{ 0 == '' }}",  # GitHub coerces both sides to a number: true
        "${{ null == false }}",  # likewise
        "${{ 'A' == 'a' }}",  # strings compare without regard to case
        "${{ contains('abc', 'B') }}",
        "${{ startsWith('abc', 'AB') }}",
        "${{ fromJSON('true') }}",
        "${{ fromJSON(needs.a.outputs.flag) }}",
        "${{ github.run_number > 2 }}",
        "${{ contains(github.ref, 'a') || false }}",
        "${{ startsWith(github.ref, 'refs/') && !cancelled() }}",
        "${{ format('{0}', 'false') }}",
        "${{ hashFiles('x') == '' }}",
        "${{ false }} trailing text makes a non-empty string",
    ],
)
def test_a_condition_that_can_hold_keeps_the_build(tmp_path, condition):
    job = "jobs:\n  b:\n    steps:\n"
    repo = _repo(tmp_path, job + f'      - if: "{condition}"\n        run: fprime-util build\n')
    assert list(_topology.ci_projects(repo)) == [repo.resolve()]


def test_the_evidence_says_what_is_counted(tmp_path):
    repo = _repo(tmp_path)
    assert "only plain commands" in " ".join(_topology.ci_built_uses(repo, repo / "Svc" / "Thing"))


# Review round 5, row 10: only options known to leave it a whole-directory build are accepted.
@pytest.mark.parametrize(
    "command",
    [
        "fprime-util build --help",
        "fprime-util build -h",
        "fprime-util build --dry-run",
        "fprime-util build --ut",
        "fprime-util build --all --ut -j4",
        "fprime-util build --target Svc_Other --jobs 4",
        "fprime-util build -d Deployments/Dep",
        "fprime-util build -p Svc/Other",
        "fprime-util build --some-new-option",
        "fprime-util build -j4 --help 2>&1 | cat",
    ],
)
def test_a_build_with_an_option_that_is_not_understood_is_not_a_build(tmp_path, command):
    repo = _repo(tmp_path, f"jobs:\n  b:\n    steps:\n      - run: {command}\n")
    assert _topology.ci_projects(repo) == {}


@pytest.mark.parametrize(
    "command",
    [
        "fprime-util build",
        "fprime-util build --all",
        "fprime-util build -j 4",
        "fprime-util build --jobs=8 -v",
        "fprime-util build aarch64-linux",
        "fprime-util build -r build-artifacts --verbose",
    ],
)
def test_a_build_with_known_options_is_a_build(tmp_path, command):
    repo = _repo(tmp_path, "jobs:\n  b:\n    steps:\n      - run: |\n          " + command + "\n")
    assert list(_topology.ci_projects(repo)) == [repo.resolve()]


# Review round 5, row 8: a job or workflow that cannot run, and a step no shell reads.
_BUILD_JOB = "    steps:\n      - run: fprime-util build\n"


@pytest.mark.parametrize(
    "workflow",
    [
        "jobs:\n  a:\n    if: false\n    steps: []\n  b:\n    needs: a\n" + _BUILD_JOB,
        "jobs:\n  a:\n    if: ${{ 1 > 2 }}\n    steps: []\n  b:\n    needs: [a]\n" + _BUILD_JOB,
        "jobs:\n  a:\n    if: false\n    steps: []\n  m:\n    needs: a\n    steps: []\n  b:\n    needs: [m]\n"
        + _BUILD_JOB,
        "jobs:\n  b:\n    needs: nowhere\n" + _BUILD_JOB,
        "jobs:\n  b:\n    needs: b\n" + _BUILD_JOB,
        "jobs:\n  a:\n    needs: b\n    steps: []\n  b:\n    needs: a\n" + _BUILD_JOB,
        "jobs:\n  a:\n    if: false\n    steps: []\n  b:\n    needs: a\n    if: always()\n" + _BUILD_JOB,
        "on:\n  push:\n    branches-ignore: ['**']\njobs:\n  b:\n" + _BUILD_JOB,
        "on:\n  push:\n    branches-ignore: '**'\njobs:\n  b:\n" + _BUILD_JOB,
        "on:\n  push:\n    branches: []\njobs:\n  b:\n" + _BUILD_JOB,
        "on:\n  pull_request:\n    types: []\njobs:\n  b:\n" + _BUILD_JOB,
        "jobs:\n  b:\n    strategy: {matrix: {x: []}}\n" + _BUILD_JOB,
        "jobs:\n  b:\n    strategy: {matrix: {x: [1], y: []}}\n" + _BUILD_JOB,
        "jobs:\n  b:\n    steps:\n      - shell: python\n        run: fprime-util build\n",
        "jobs:\n  b:\n    steps:\n      - shell: pwsh\n        run: fprime-util build\n",
        "jobs:\n  b:\n    defaults: {run: {shell: python}}\n" + _BUILD_JOB,
        "defaults: {run: {shell: 'cmd'}}\njobs:\n  b:\n" + _BUILD_JOB,
        "jobs:\n  b:\n    steps:\n      - shell: 'echo {0}'\n        run: fprime-util build\n",
    ],
)
def test_a_job_that_cannot_run_or_a_step_no_shell_reads_builds_nothing(tmp_path, workflow):
    assert _topology.ci_projects(_repo(tmp_path, workflow)) == {}


@pytest.mark.parametrize(
    "workflow",
    [
        "jobs:\n  a:\n    steps: []\n  b:\n    needs: a\n" + _BUILD_JOB,
        "jobs:\n  a:\n    if: github.event_name == 'push'\n    steps: []\n  b:\n    needs: [a]\n" + _BUILD_JOB,
        "on:\n  push:\n    branches-ignore: ['gh-pages']\njobs:\n  b:\n" + _BUILD_JOB,
        "on:\n  push:\n    branches-ignore: ['**']\n    tags: ['v*']\njobs:\n  b:\n" + _BUILD_JOB,
        "on:\n  push:\n    branches-ignore: ['**']\n  pull_request:\njobs:\n  b:\n" + _BUILD_JOB,
        "on:\n  push:\n    branches: [devel]\n    paths-ignore: ['docs/**']\njobs:\n  b:\n" + _BUILD_JOB,
        "jobs:\n  b:\n    strategy: {matrix: {x: [1, 2]}}\n" + _BUILD_JOB,
        "jobs:\n  b:\n    strategy: {matrix: {x: [], include: [{x: 1}]}}\n" + _BUILD_JOB,
        "jobs:\n  b:\n    strategy: {matrix: {x: '${{ fromJSON(needs.a.outputs.m) }}'}}\n" + _BUILD_JOB,
        "jobs:\n  b:\n    steps:\n      - shell: bash\n        run: fprime-util build\n",
        "defaults: {run: {shell: python}}\njobs:\n  b:\n    steps:\n      - shell: sh\n        run: fprime-util build\n",
        "defaults: {run: {shell: python}}\njobs:\n  b:\n    steps:\n      - uses: nasa/fprime-actions/build@devel\n",
    ],
)
def test_a_job_that_can_run_still_builds(tmp_path, workflow):
    repo = _repo(tmp_path, workflow)
    assert list(_topology.ci_projects(repo)) == [repo.resolve()]


# Review round 6, rows 1, 2 and 5: a step gives evidence only when its script is plain simple
# commands, one per line, and nothing lets the workflow pass when the build fails.
_R6_JOB = "jobs:\n  b:\n    steps:\n"


def _script(*lines: str, under: str = "") -> str:
    head = f"      - shell: {under}\n        run: |\n" if under else "      - run: |\n"
    return _R6_JOB + head + "".join(f"          {line}\n" for line in lines)


@pytest.mark.parametrize(
    "workflow",
    [
        _R6_JOB + "      - continue-on-error: true\n        run: fprime-util build\n",
        _R6_JOB + "      - continue-on-error: ${{ matrix.experimental }}\n        run: fprime-util build\n",
        _R6_JOB + "      - continue-on-error: true\n        uses: nasa/fprime-actions/build@devel\n",
        "jobs:\n  b:\n    continue-on-error: true\n    steps:\n      - run: fprime-util build\n",
        _script("fprime-util build || true"),
        _script("fprime-util build &"),
        _script("fprime-util build; true"),
        _script("fprime-util build && echo done", "echo after"),
        _script("fprime-util generate && fprime-util build"),
        _script("fprime-util build | cat"),
        _script("fprime-util build 2>&1 | cat"),  # no pipefail under the default shell
        _script("fprime-util build 2>&1 | cat", under="sh"),
        _script("fprime-util build 2>&1 | tee build.log", under="bash"),
        _script("fprime-util build 2>&1 | cat | cat", under="bash"),
        _script("fprime-util build 2>&1 | cat || true", under="bash"),
        _script("fprime-util build > build.log"),
        _script("fprime-util build", under="bash {0}"),
        _script("fprime-util build", under="bash -l {0}"),
        _script("pushd Deployments", "fprime-util build", "popd"),
        _script("fprime-util build", "popd"),
        _script("cd -", "fprime-util build"),
        _script("cd ~", "fprime-util build"),
        _script("cd $WHERE", "fprime-util build"),
        _script("cd nowhere", "fprime-util build"),
        _script("cd ..", "fprime-util build"),
        _script("source env.sh", "fprime-util build"),
        _script(". env.sh", "fprime-util build"),
        _script("if false; then", "  fprime-util build", "fi"),
        _script("if false", "then", "  fprime-util build", "fi"),
        _script("for d in Ref", "do", "  fprime-util build", "done"),
        _script("while false", "do", "  fprime-util build", "done"),
        _script("case x in", "y) fprime-util build", "esac"),
        _script("exit 0", "fprime-util build"),
        _script("fprime-util build", "exit 0"),
        _script("return", "fprime-util build"),
        _script("build_all() {", "  fprime-util build", "}"),
        _script("function build_all", "{", "fprime-util build", "}"),
        _script("(fprime-util build)"),
        _script("{ fprime-util build; }"),
        _script("eval fprime-util build"),
        _script("exec true", "fprime-util build"),
        _script("echo $(fprime-util build)"),
        _script("echo `fprime-util build`"),
        _script("! fprime-util build"),
        _script("time fprime-util build"),
        _script("X=1 fprime-util build"),
        _script("PATH=/nowhere", "fprime-util build"),
        _script("alias fprime-util=true", "fprime-util build"),
        _script("export PATH=/nowhere", "fprime-util build"),
        _script("set +e", "fprime-util build", "true"),
        _script("trap 'exit 0' ERR", "fprime-util build"),
        _script("fprime-util build \\", "  --ut"),
        _script("fprime-util build # --all"),
        _script("cat > n.txt <<EOF", "text", "EOF", "fprime-util build"),
        _script("fprime-util build ${FLAGS}"),
        _script("fprime-util build *"),
        "on:\n  push:\n    paths-ignore: ['**']\n" + _script("fprime-util build"),
    ],
)
def test_a_step_outside_the_recognised_shape_gives_no_evidence(tmp_path, workflow):
    repo = _repo(tmp_path, workflow)
    assert _topology.ci_projects(repo) == {}
    assert _c1(repo, "Thing", tmp_path)["status"] == "fail"


@pytest.mark.parametrize(
    "workflow",
    [
        _script("fprime-util build"),
        _script(
            "# setup", "", "set -e", "set -euo pipefail", "pip install -r requirements.txt", "fprime-util build -j4"
        ),
        _script(
            "fprime-util generate 2>&1 | output-cleaner", "fprime-util build -j4 2>&1 | output-cleaner", under="bash"
        ),
        _R6_JOB + "      - continue-on-error: false\n        run: fprime-util build\n",
        "jobs:\n  b:\n    continue-on-error: false\n    steps:\n      - run: fprime-util build\n",
        "defaults: {run: {shell: bash}}\n" + _script("fprime-util build 2>&1 | cat"),
    ],
)
def test_a_step_in_the_recognised_shape_is_a_build(tmp_path, workflow):
    repo = _repo(tmp_path, workflow)
    assert list(_topology.ci_projects(repo)) == [repo.resolve()]


def test_pushd_does_not_move_the_build_to_another_deployment(tmp_path):
    """Round 6, row 1: `pushd Deployments` built there; the root project's deployment got the credit."""
    repo = _repo(tmp_path, _script("pushd Deployments", "fprime-util generate", "fprime-util build", "popd"))
    _old(repo, _REGISTERED)
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"
    _workflow(repo, _script("cd Deployments", "fprime-util build"))
    assert _c1(repo, "Unused", tmp_path)["status"] == "fail"
    assert _c1(repo, "Thing", tmp_path)["status"] == "pass"
