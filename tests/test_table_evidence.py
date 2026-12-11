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


def test_link_graph_reads_build_ninja_without_touching_the_cache(tmp_path):
    from fprime_auto_checklist.checks import check_include_dependencies

    cache = tmp_path / "build"
    cache.mkdir()
    prefix = "cmake_object_order_depends_target_"
    ninja = cache / "build.ninja"
    ninja.write_text(
        f"build {prefix}Fw_Time: phony || F-Prime/Fw/Time/TimePortAc.cpp {prefix}Fw_Com {prefix}Fw_Types\n"
        f"build lib/Linux/libFw_Time.a: CXX_STATIC_LIBRARY_LINKER__Fw_Time_ a.o || F-Prime/Os/Os_File lib/Linux/libOs.a\n"
        "build bin/app: CXX_EXECUTABLE_LINKER__app_ a.o || lib/Linux/libSvc_Other.a\n"
    )
    before = ninja.stat().st_mtime_ns
    assert check_include_dependencies.link_graph(cache) == {"Fw_Time": ["Fw_Com", "Fw_Types", "Os_File", "Os"]}
    assert sorted(p.name for p in cache.iterdir()) == ["build.ninja"] and ninja.stat().st_mtime_ns == before
    assert check_include_dependencies.link_graph(tmp_path / "absent") == {}


def test_framework_module_inside_a_deployment_project_finds_its_fpp_cache(tmp_path, capsys):
    import json

    from fprime_auto_checklist.checks import check_include_dependencies

    framework = tmp_path / "lib" / "fprime"
    framework.mkdir(parents=True)
    module = _dep_project(framework)
    cache = tmp_path / "build-fprime-automatic-native"
    (framework / "build-fprime-automatic-native").rename(cache)
    (cache / "F-Prime" / "Svc" / "Dev" / "fpp-cache" / "direct.txt").write_text(
        f"{framework / 'Fw' / 'Time' / 'Time.fpp'}\n"
    )
    (cache / "compile_commands.json").write_text(
        json.dumps([{"file": str(module / "Dev.cpp"), "command": f"c++ -I{tmp_path} -I{framework} -c Dev.cpp"}])
    )
    assert check_include_dependencies.main(["--module", str(module), "--build-cache", str(cache)]) != 0
    out = capsys.readouterr().out
    assert "'Fw/Com'" in out and "'Fw/Time'" not in out and "'Os'" not in out


def test_placeholder_description_cells_do_not_describe_a_port(tmp_path):
    from fprime_auto_checklist.checks._sdd import described_ports, load_sdd

    text = (
        "| Port | Kind | Cause |\n|---|---|---|\n| a | sync | real text |\n\n"
        "| Port | Description |\n|---|---|\n| b | TBD |\n| c | N/A |\n| d | `d` |\n| e | — |\n| f | Sends the frame |\n"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "sdd.md").write_text(text)
    assert set(described_ports(load_sdd(tmp_path))) == {"f"}


def test_fpp_cache_of_an_automatic_interface_module_stands_in_for_its_links(tmp_path, capsys):
    from fprime_auto_checklist.checks import check_include_dependencies

    module = _dep_project(tmp_path)
    cache = tmp_path / "build-fprime-automatic-native"
    assert check_include_dependencies.main(["--module", str(module), "--build-cache", str(cache)]) != 0
    capsys.readouterr()
    # Fw_Time (added by FPP) has no build.ninja entry; its own FPP cache names Fw_Com.
    time_cache = cache / "F-Prime" / "Fw" / "Time" / "fpp-cache"
    time_cache.mkdir(parents=True)
    (time_cache / "framework.txt").write_text("Fw_Com\n")
    assert check_include_dependencies.main(["--module", str(module), "--build-cache", str(cache)]) == 0


def test_dependency_linked_through_a_declared_target_counts_as_declared(tmp_path, capsys):
    from fprime_auto_checklist.checks import check_include_dependencies, check_ut_include_dependencies

    module = _dep_project(tmp_path)
    cache = tmp_path / "build-fprime-automatic-native"
    prefix = "cmake_object_order_depends_target_"
    (cache / "build.ninja").write_text(f"build {prefix}Svc_Other: phony || {prefix}Fw_Com\n")

    def run(check):
        return check.main(["--module", str(module), "--build-cache", str(cache)])

    # Only what CMake links counts: a word in a comment, a source path or the unit-test
    # block does not make the library link Svc_Other.
    (module / "CMakeLists.txt").write_text(
        "# like Svc_Other\nregister_fprime_module(SOURCES Svc_Other/x.cpp)\n"
        "register_fprime_ut(DEPENDS Svc_Other UT_AUTO_HELPERS)\n"
    )
    assert run(check_include_dependencies) != 0
    assert run(check_ut_include_dependencies) == 0
    (module / "CMakeLists.txt").write_text("# Svc_Other\nregister_fprime_ut(SOURCES Svc_Other/x.cpp DEPENDS STest)\n")
    assert run(check_ut_include_dependencies) != 0
    # The library links Svc_Other, which links Fw_Com.
    (cache / "build.ninja").write_text(
        f"build {prefix}Svc_Other: phony || {prefix}Fw_Com\nbuild {prefix}Svc_Dev: phony || {prefix}Svc_Other\n"
    )
    assert run(check_include_dependencies) == 0
    assert run(check_ut_include_dependencies) == 0
    capsys.readouterr()
    # The module's own target: CMake already links Fw_Com for it.
    (module / "CMakeLists.txt").write_text("")
    (cache / "build.ninja").write_text(f"build {prefix}Svc_Dev: phony || {prefix}Fw_Com\n")
    assert check_include_dependencies.main(["--module", str(module), "--build-cache", str(cache)]) == 0


def test_ut_include_owned_by_no_module_is_not_a_dependency(tmp_path, capsys):
    from fprime_auto_checklist.checks import check_ut_include_dependencies

    module = _dep_project(tmp_path)
    (tmp_path / "TestUtils").mkdir()
    (tmp_path / "TestUtils" / "Rules.hpp").write_text("")
    (tmp_path / "Svc" / "TestUtils").mkdir()
    (tmp_path / "Svc" / "TestUtils" / "CMakeLists.txt").write_text("")
    (module / "test" / "ut" / "DevTester.cpp").write_text('#include "TestUtils/Rules.hpp"\n')
    cache = tmp_path / "build-fprime-automatic-native"
    assert check_ut_include_dependencies.main(["--module", str(module), "--build-cache", str(cache)]) == 0


def test_directory_counts_as_linked_through_a_target_built_in_it(tmp_path):
    from fprime_auto_checklist.checks import check_include_dependencies

    module = _dep_project(tmp_path)
    cache = tmp_path / "build-fprime-automatic-native"
    (cache / "build.ninja").write_text(
        "build F-Prime/Fw/Com/CMakeFiles/Fw_Com_Impl.dir/ComBuffer.cpp.o: CXX_COMPILER x\n"
    )
    (module / "CMakeLists.txt").write_text("")
    assert check_include_dependencies.main(["--module", str(module), "--build-cache", str(cache)]) != 0
    with open(cache / "build.ninja", "a") as handle:
        handle.write(
            "build cmake_object_order_depends_target_Svc_Dev: phony || cmake_object_order_depends_target_Fw_Com_Impl\n"
        )
    assert check_include_dependencies.main(["--module", str(module), "--build-cache", str(cache)]) == 0
