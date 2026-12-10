from pathlib import Path

from fprime_auto_checklist.checks import check_sdd_port_table
from fprime_auto_checklist.checks._fpp import load_module_model
from fprime_auto_checklist.checks._sdd import typed_ports


def _repo(tmp_path: Path, fpp: str, sdd: str) -> Path:
    (tmp_path / ".git").mkdir()
    iface = tmp_path / "Drv" / "Interfaces"
    iface.mkdir(parents=True)
    (iface / "Spi.fpp").write_text(
        "module Drv {\n"
        "  interface Spi {\n"
        "    @ a brace } in a comment\n"
        "    guarded input port SpiReadWrite: Drv.SpiReadWrite\n"
        "    import Tick\n"
        "  }\n"
        "  interface Tick {\n"
        "    output port tickOut: [2] Svc.Sched\n"
        "  }\n"
        "}\n"
    )
    module = tmp_path / "Drv" / "Dev"
    (module / "docs").mkdir(parents=True)
    (module / "Dev.fpp").write_text(fpp)
    (module / "docs" / "sdd.md").write_text(sdd)
    return module


_FPP = (
    "module Drv {\n"
    "  passive component Dev {\n"
    "    import Drv.Spi\n"
    "    async input port pingIn: Svc.Ping\n"
    "    event port Log\n"
    "  }\n"
    "}\n"
)


def _run(module: Path, capsys) -> str:
    check_sdd_port_table.main(["--module", str(module)])
    return capsys.readouterr().out


def test_imported_interface_ports_are_model_ports(tmp_path: Path) -> None:
    module = _repo(tmp_path, _FPP, "")
    names = {p.name: p for p in typed_ports(module)}
    assert set(names) == {"pingIn", "SpiReadWrite", "tickOut"}
    assert names["SpiReadWrite"].kind == "guarded"
    assert names["tickOut"].direction == "output"
    model = load_module_model(module)
    assert set(model.interfaces) == {"Drv.Spi", "Drv.Tick"}


def test_missing_imported_port_fails(tmp_path: Path, capsys) -> None:
    sdd = "| Name | Kind | Type |\n|---|---|---|\n| pingIn | async input | Svc.Ping |\n"
    out = _run(_repo(tmp_path, _FPP, sdd), capsys)
    assert "port 'SpiReadWrite'" in out and "missing" in out
    assert "port 'tickOut'" in out


def test_type_first_linked_table_passes(tmp_path: Path, capsys) -> None:
    sdd = (
        "Port Data Type | Name | Direction | Kind | Usage\n"
        "--- | --- | --- | --- | ---\n"
        "[`Svc::Ping`](../../Ping/docs/sdd.md) | pingIn | Input | Asynchronous | ping\n"
        "[`Drv::SpiReadWrite`](x.md) | <a name=\"s\">`SpiReadWrite`</a> | Input | Guarded | spi\n"
        "`[2] Svc.Sched` | `tickOut[]` | Output | n/a | tick\n"
        "`Fw.Log` | Log | Output | event | events\n"
    )
    out = _run(_repo(tmp_path, _FPP, sdd), capsys)
    assert out.startswith("PASS"), out


def test_wrong_kind_type_and_unknown_name_fail(tmp_path: Path, capsys) -> None:
    sdd = (
        "| Name | Type | Port Type |\n|---|---|---|\n"
        "| pingIn | sync input | Svc.Sched |\n"
        "| SpiReadWrite | guarded input | Drv.SpiReadWrite |\n"
        "| tickOut | output | Svc.Sched |\n"
        "| bogus | output | Svc.Sched |\n"
    )
    out = _run(_repo(tmp_path, _FPP, sdd), capsys)
    assert "port 'pingIn' is documented as 'sync input' but FPP declares async input" in out
    assert "port 'pingIn' is documented with type 'Svc.Sched'" in out
    assert "lists 'bogus'" in out
    assert "SpiReadWrite" not in out and "tickOut" not in out


def test_shared_row_and_channel_table(tmp_path: Path, capsys) -> None:
    sdd = (
        "| Name | Kind | Type |\n|---|---|---|\n"
        "| `pingIn` / `tickOut` | async input / output | `Svc.Ping` |\n"
        "| SpiReadWrite | guarded input | Drv.SpiReadWrite |\n\n"
        "| Name | Type | Description |\n|---|---|---|\n"
        "| `NumThings` | `U32` | a channel |\n"
    )
    out = _run(_repo(tmp_path, _FPP, sdd), capsys)
    assert "NumThings" not in out and "missing" not in out, out
