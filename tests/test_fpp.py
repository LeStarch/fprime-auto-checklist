from pathlib import Path

from fprime_auto_checklist.checks._fpp import load_module_model


def test_events_without_arguments_are_declared(tmp_path: Path) -> None:
    (tmp_path / "Cam.fpp").write_text(
        "active component Cam {\n"
        "    event port eventOut\n"
        '    event SetupStarted severity activity low format "started"\n'
        '    event SetupFailed(step: U8) severity warning high format "failed {}"\n'
        "}\n"
    )
    assert load_module_model(tmp_path).events == ["SetupStarted", "SetupFailed"]


def test_words_inside_format_strings_are_not_declarations(tmp_path: Path) -> None:
    (tmp_path / "Seq.fpp").write_text(
        "active component Seq {\n"
        "    event GuestEventRejected(sev: U8) severity warning high \\\n"
        '        format "Guest event at invalid severity {}; telemetry lost: no param x: set"\n'
        "}\n"
    )
    model = load_module_model(tmp_path)
    assert model.events == ["GuestEventRejected"]
    assert model.telemetry == []
    assert model.parameters == []


def test_command_argument_names_are_collected(tmp_path: Path) -> None:
    (tmp_path / "Dp.fpp").write_text(
        "active component Dp {\n"
        "    sync command Dp(reqType: DpReqType, $priority: U32, proc: Fw.DpCfg.ProcType)\n"
        "    async command Multi(\n"
        "        first: U32 @< first\n"
        "        second: string size 40\n"
        "    ) opcode 3\n"
        "    sync command NoArgs\n"
        "}\n"
    )
    model = load_module_model(tmp_path)
    assert model.commands == ["Dp", "Multi", "NoArgs"]
    assert model.command_args == ["reqType", "priority", "proc", "first", "second"]
