from pathlib import Path

from fprime_auto_checklist import runner
from fprime_auto_checklist.checks import (
    check_req_design_mapping,
    check_sdd_port_behavior,
    check_sdd_sections,
    check_sm_actions,
)

_FPP = (
    "module Svc {\n"
    "  passive component Dev {\n"
    "    sync input port run: Svc.Sched\n"
    "    sync input port pingIn: Svc.Ping\n"
    "  }\n"
    "}\n"
)


def _module(tmp_path: Path, sdd: str, fpp: str = _FPP) -> Path:
    (tmp_path / ".git").mkdir(parents=True)
    module = tmp_path / "Svc" / "Dev"
    (module / "docs").mkdir(parents=True)
    (module / "Dev.fpp").write_text(fpp)
    (module / "docs" / "sdd.md").write_text(sdd)
    return module


def test_port_described_only_in_table_passes(tmp_path, capsys):
    sdd = (
        "# Dev\n\n## Ports\n\n"
        "| Name | Kind | Type | Purpose | Requirements |\n|---|---|---|---|---|\n"
        "| `run` | sync | `Svc.Sched` | Drives the cycle | DEV-001 |\n"
        "| `pingIn` | sync | `Svc.Ping` | - | - |\n"
    )
    assert check_sdd_port_behavior.main(["--module", str(_module(tmp_path, sdd))]) != 0
    out = capsys.readouterr().out
    assert "'pingIn'" in out and "'run'" not in out


def test_port_without_description_column_still_fails(tmp_path, capsys):
    sdd = "# Dev\n\n| Name | Kind | Type |\n|---|---|---|\n| run | sync | Svc.Sched |\n| pingIn | sync | Svc.Ping |\n"
    assert check_sdd_port_behavior.main(["--module", str(_module(tmp_path, sdd))]) != 0
    assert "'run'" in capsys.readouterr().out


def test_requirement_mapped_through_design_table_column(tmp_path, capsys):
    sdd = (
        "# Dev\n\n## Requirements\n\n| Name | Description | Validation |\n|---|---|---|\n"
        "| DEV-001 | Dev shall run each cycle | Unit Test |\n"
        "| DEV-002 | Dev shall answer pings | Unit Test |\n\n"
        "## Ports\n\n| Name | Purpose | Requirements |\n|---|---|---|\n| run | Drives the cycle | DEV-001 |\n"
    )
    assert check_req_design_mapping.main(["--module", str(_module(tmp_path, sdd))]) != 0
    out = capsys.readouterr().out
    assert "'DEV-002'" in out and "'DEV-001'" not in out


def test_example_uses_heading_counts_as_use_case_section(tmp_path, capsys):
    sdd = "# Dev\n\nDev is a passive component.\n\n## Example Uses\n\ntext\n"
    check_sdd_sections.main(["--module", str(_module(tmp_path, sdd))])
    assert "no use-case" not in capsys.readouterr().out


def test_generated_state_machine_action_name_is_found(tmp_path, capsys):
    fpp = (
        "module Svc {\n  state machine M {\n    action doClear\n    action doSend\n"
        "    initial enter S\n    state S\n  }\n"
        "  active component Dev {\n    state machine instance m: M\n  }\n}\n"
    )
    module = _module(tmp_path, "# Dev\n", fpp)
    (module / "Dev.cpp").write_text(
        "void Dev ::Svc_M_action_doClear(SmId smId, Svc_M::Signal signal) {}\nvoid Dev ::reaction_doSend() {}\n"
    )
    assert check_sm_actions.main(["--module", str(module)]) != 0
    out = capsys.readouterr().out
    assert "'doSend'" in out and "'doClear'" not in out


def test_build_cache_copy_of_own_fpp_is_not_a_dependency(tmp_path):
    own = tmp_path / "Svc" / "Dev" / "DevCfg.fpp"
    own.parent.mkdir(parents=True)
    own.write_text("constant X = 2\n")
    cache = tmp_path / "build-fprime-automatic-native" / "F-Prime" / "Svc" / "Dev"
    cache.mkdir(parents=True)
    (cache / "DevCfg.fpp").write_text("constant X = 2\n")
    (cache / "Other.fpp").write_text("constant Y = 2\n")
    (tmp_path / "Svc" / "DevCfg.fpp").write_text("constant X = 2\n")
    assert runner._is_cache_copy(cache / "DevCfg.fpp", [own])
    assert not runner._is_cache_copy(cache / "Other.fpp", [own])
    assert not runner._is_cache_copy(tmp_path / "Svc" / "DevCfg.fpp", [own])


def _dep_project(tmp_path: Path) -> Path:
    """An F Prime repository built in place: framework modules sit under F-Prime/ in the cache."""
    from fprime_auto_checklist.checks import check_include_dependencies  # noqa: F401

    for mod in ("Fw", "Fw/Types", "Fw/Time", "Fw/Com", "Os", "Svc/Dev"):
        (tmp_path / mod).mkdir(parents=True, exist_ok=True)
        (tmp_path / mod / "CMakeLists.txt").write_text("")
    (tmp_path / "Fw" / "FPrimeBasicTypes.hpp").write_text("")
    (tmp_path / "Fw" / "Time" / "Time.hpp").write_text("")
    (tmp_path / "Fw" / "Time" / "Time.fpp").write_text("")
    (tmp_path / "Fw" / "Com" / "ComBuffer.hpp").write_text("")
    (tmp_path / "Os" / "File.hpp").write_text("")
    (tmp_path / "Fw" / "Types" / "Assert.hpp").write_text("")
    module = tmp_path / "Svc" / "Dev"
    (module / "test" / "ut").mkdir(parents=True)
    includes = (
        '#include "Fw/FPrimeBasicTypes.hpp"\n#include "Fw/Time/Time.hpp"\n#include "Fw/Types/Assert.hpp"\n'
        '#include "Os/File.hpp"\n#include "Fw/Com/ComBuffer.hpp"\n'
    )
    (module / "Dev.cpp").write_text(includes)
    (module / "test" / "ut" / "DevTester.cpp").write_text(includes)
    cache = tmp_path / "build-fprime-automatic-native"
    fpp_cache = cache / "F-Prime" / "Svc" / "Dev" / "fpp-cache"
    fpp_cache.mkdir(parents=True)
    (fpp_cache / "direct.txt").write_text(f"{tmp_path / 'Fw' / 'Time' / 'Time.fpp'}\n")
    (fpp_cache / "framework.txt").write_text("Fw_CompQueued\nOs\n")
    import json

    (cache / "compile_commands.json").write_text(
        json.dumps([{"file": str(module / "Dev.cpp"), "command": f"c++ -I{tmp_path} -c Dev.cpp"}])
    )
    return module


def test_in_place_build_cache_excludes_fpp_and_umbrella_dependencies(tmp_path, capsys):
    from fprime_auto_checklist.checks import check_include_dependencies, check_ut_include_dependencies

    module = _dep_project(tmp_path)
    cache = str(tmp_path / "build-fprime-automatic-native")
    for check in (check_include_dependencies, check_ut_include_dependencies):
        assert check.main(["--module", str(module), "--build-cache", cache]) != 0
        out = capsys.readouterr().out
        assert "'Fw/Com'" in out
        for provided in ("'Fw'", "'Fw/Time'", "'Fw/Types'", "'Os'"):
            assert provided not in out, (check.__name__, provided)


def test_link_dependencies_of_automatic_targets_count_as_declared(tmp_path, capsys, monkeypatch):
    from fprime_auto_checklist.checks import check_include_dependencies, check_ut_include_dependencies

    module = _dep_project(tmp_path)
    cache = str(tmp_path / "build-fprime-automatic-native")
    # CMake links Fw_Com through Fw_Time, which FPP adds; Svc_Other is linked by nothing automatic.
    graph = {"Fw_Time": ["Fw_Types", "Fw_Com"], "Svc_Other": ["Fw_Com"]}
    monkeypatch.setattr(check_include_dependencies, "link_graph", lambda _cache: graph)
    for check in (check_include_dependencies, check_ut_include_dependencies):
        assert check.main(["--module", str(module), "--build-cache", cache]) == 0
        capsys.readouterr()
    monkeypatch.setattr(check_include_dependencies, "link_graph", lambda _cache: {"Svc_Other": ["Fw_Com"]})
    assert check_include_dependencies.main(["--module", str(module), "--build-cache", cache]) != 0
    assert "'Fw/Com'" in capsys.readouterr().out


def test_link_graph_reads_cmake_graphviz(tmp_path, monkeypatch):
    from fprime_auto_checklist.checks import check_include_dependencies

    cache = tmp_path / "build"
    cache.mkdir()
    fake = tmp_path / "cmake"
    fake.write_text(
        '#!/bin/sh\nout="${1#--graphviz=}"\n'
        'printf \'"node1" -> "node2"  // Fw_Time -> Fw_Com\\n"node1" [ label = "Fw_Time" ];\\n\' > "$out"\n'
    )
    fake.chmod(0o755)
    (cache / "CMakeCache.txt").write_text(f"CMAKE_COMMAND:INTERNAL={fake}\n")
    monkeypatch.setattr(check_include_dependencies.tempfile, "gettempdir", lambda: str(tmp_path))
    assert check_include_dependencies.link_graph(cache) == {"Fw_Time": ["Fw_Com"]}
    fake.unlink()  # second read comes from the stored copy
    assert check_include_dependencies.link_graph(cache) == {"Fw_Time": ["Fw_Com"]}
    assert check_include_dependencies.link_graph(tmp_path / "absent") == {}
