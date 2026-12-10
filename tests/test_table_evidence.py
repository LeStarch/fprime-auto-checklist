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
