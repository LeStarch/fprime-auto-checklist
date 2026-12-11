from pathlib import Path

from fprime_auto_checklist.checks import check_sdd_port_table
from fprime_auto_checklist.checks._fpp import load_module_model
from fprime_auto_checklist.checks._sdd import typed_ports


def _repo(tmp_path: Path, fpp: str, sdd: str) -> Path:
    (tmp_path / ".git").mkdir(parents=True)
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
        '[`Drv::SpiReadWrite`](x.md) | <a name="s">`SpiReadWrite`</a> | Input | Guarded | spi\n'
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


def test_escaped_port_names_are_checked(tmp_path: Path, capsys) -> None:
    fpp = "module Drv {\n  passive component Dev {\n    output port $recv: Fw.BufferSend\n    guarded input port $send: Fw.BufferSend\n  }\n}\n"
    sdd = "| Name | Kind | Type |\n|---|---|---|\n| send | async input | Fw.Bogus |\n"
    out = _run(_repo(tmp_path, fpp, sdd), capsys)
    assert "port 'recv'" in out and "missing" in out
    assert "port 'send' is documented as 'async input'" in out
    assert "port 'send' is documented with type 'Fw.Bogus'" in out


def test_port_holds_type_and_type_holds_kind(tmp_path: Path, capsys) -> None:
    sdd = (
        "Port | Name | Direction | Type | Usage\n--- | --- | --- | --- | ---\n"
        "[`Svc::Ping`](p.md) | pingIn | Input | Asynchronous | ping\n"
        "`Drv::SpiReadWrite` | SpiReadWrite | Input | Guarded | spi\n"
        "`Svc::Sched` | tickOut | Output | n/a | tick\n"
    )
    out = _run(_repo(tmp_path, _FPP, sdd), capsys)
    assert out.startswith("PASS"), out
    out = _run(_repo(tmp_path / "b", _FPP, sdd.replace("Asynchronous", "Synchronous")), capsys)
    assert "port 'pingIn'" in out and "FPP declares async input" in out


def test_later_table_does_not_hide_a_wrong_row(tmp_path: Path, capsys) -> None:
    sdd = (
        "| Name | Kind | Type |\n|---|---|---|\n"
        "| pingIn | sync input | Svc.Sched |\n"
        "| SpiReadWrite | guarded input | Drv.SpiReadWrite |\n"
        "| tickOut | output | Svc.Sched |\n\n"
        "| Name | Type | Notes |\n|---|---|---|\n| pingIn | | see above |\n\n"
        "| Configuration | Direction | Supported Operations |\n|---|---|---|\n| GPIO_OUTPUT | out | write |\n"
    )
    out = _run(_repo(tmp_path, _FPP, sdd), capsys)
    assert "port 'pingIn' is documented as 'sync input'" in out
    assert "GPIO_OUTPUT" not in out


def test_lax_kind_and_type_are_failures(tmp_path: Path, capsys) -> None:
    sdd = (
        "| Name | Kind | Type |\n|---|---|---|\n"
        "| `pingIn` / `tickOut` | output / input | `Svc.Ping` / `Svc.Sched` |\n"
        "| SpiReadWrite | queued input | Svc.SpiReadWrite |\n"
    )
    out = _run(_repo(tmp_path, _FPP, sdd), capsys)
    assert "port 'pingIn' is documented as 'output'" in out
    assert "port 'tickOut' is documented as 'input'" in out
    assert "port 'SpiReadWrite' is documented as 'queued input'" in out
    assert "port 'SpiReadWrite' is documented with type 'Svc.SpiReadWrite'" in out


def test_import_resolves_from_enclosing_module(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    for mod, port in (("A", "a"), ("B", "b")):
        d = tmp_path / mod
        d.mkdir()
        (d / "I.fpp").write_text(f"module {mod} {{\n  interface Tick {{\n    output port {port}: Svc.Sched\n  }}\n}}\n")
    c = tmp_path / "B" / "C"
    c.mkdir()
    (c / "C.fpp").write_text("module B {\n  passive component C {\n    import Tick\n  }\n}\n")
    assert [p.name for p in typed_ports(c)] == ["b"]


def test_unresolved_import_fails(tmp_path: Path, capsys) -> None:
    module = tmp_path / "Dev"
    (module / "docs").mkdir(parents=True)
    (module / "Dev.fpp").write_text(_FPP)
    (module / "docs" / "sdd.md").write_text(
        "| Name | Kind | Type |\n|---|---|---|\n| pingIn | async input | Svc.Ping |\n"
    )
    out = _run(module, capsys)
    assert "import Drv.Spi" in out and out.startswith("FAIL")
    assert load_module_model(module).unresolved_imports == ["Drv.Spi"]


def test_outer_repository_and_same_file_interface(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    lib = tmp_path / "lib" / "fprime" / "Drv"
    lib.mkdir(parents=True)
    (tmp_path / "lib" / "fprime" / ".git").write_text("gitdir: x\n")
    (lib / "Spi.fpp").write_text("module Drv {\n  interface Spi {\n    output port spiOut: Drv.SpiReadWrite\n  }\n}\n")
    dev = tmp_path / "lib" / "devices" / "Dev"
    dev.mkdir(parents=True)
    (tmp_path / "lib" / "devices" / ".git").write_text("gitdir: y\n")
    (dev / "Dev.fpp").write_text(
        "module Dev {\n  interface Local {\n    sync input port run: Svc.Sched\n  }\n"
        "  passive component Dev {\n    import Drv.Spi\n    import Local\n  }\n}\n"
    )
    model = load_module_model(dev)
    assert [p.name for p in model.input_ports] == ["run"]
    assert [p.name for p in model.output_ports] == ["spiOut"]
    assert model.unresolved_imports == []


def test_topology_import_is_not_an_interface_import(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "top.fpp").write_text("module M {\n  topology T {\n    import Sub.Topology\n  }\n}\n")
    assert load_module_model(tmp_path).unresolved_imports == []


def test_shared_row_with_two_kind_columns(tmp_path: Path, capsys) -> None:
    sdd = (
        "| Name | Direction | Kind | Type |\n|---|---|---|---|\n"
        "| pingIn / tickOut | Input / Output | Asynchronous / n/a | Svc.Ping / Svc.Sched |\n"
        "| SpiReadWrite | Input | Guarded | Drv.SpiReadWrite |\n"
    )
    out = _run(_repo(tmp_path, _FPP, sdd), capsys)
    assert out.startswith("PASS"), out
