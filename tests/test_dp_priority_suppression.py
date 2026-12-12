"""I3 (row 3.12): a never-produced container with a reasoned FPP suppression is exempt."""

import json

from fprime_auto_checklist.checks import check_dp_priority_configurable

_REASON = "never produced; FPP requires a container when a record is declared"
_FPP = """module Svc {{
  passive component Proc {{
    product record Rec: U8 array
    @ Dummy container needed because a record is defined
{above}
    product container Dummy default priority 0
{more}
    product get port dpGet
    product send port dpSend
  }}
}}
"""


def _i3(tmp_path, above="", more="", cpp=""):
    module = tmp_path / "Proc"
    module.mkdir(parents=True)
    (module / "Proc.fpp").write_text(_FPP.format(above=above, more=more))
    (module / "Proc.cpp").write_text(cpp)
    out = tmp_path / "out.jsonl"
    check_dp_priority_configurable.main(["--module", str(module), "--json-output", str(out)])
    return json.loads(out.read_text())


def test_reasoned_suppression_on_unused_container_is_exempt(tmp_path):
    record = _i3(tmp_path, above=f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}")
    assert record["status"] == "pass"
    assert f"container 'Dummy' exempt, suppressed in FPP ({_REASON})" in record["detail"]


def test_suppression_above_the_annotation_is_accepted(tmp_path):
    module = tmp_path / "Proc"
    module.mkdir(parents=True)
    (module / "Proc.fpp").write_text(
        "module Svc {\n  passive component Proc {\n"
        f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}\n"
        "    @ Dummy container\n    product container Dummy default priority 0\n  }\n}\n"
    )
    assert check_dp_priority_configurable.main(["--module", str(module)]) == 0


def test_no_suppression_is_reported(tmp_path):
    record = _i3(tmp_path)
    assert record["status"] == "fail" and "container 'Dummy' priority is not configurable" in record["failures"][0]


def test_suppression_without_reason_is_not_honored(tmp_path):
    for above in (
        "    # NOLINTNEXTLINE(fprime-dp-priority-configurable)",
        "    # NOLINTNEXTLINE(fprime-dp-priority-configurable):",
        "    # NOLINTNEXTLINE(fprime-dp-priority-configurable): unused",
    ):
        record = _i3(tmp_path / above[-6:].strip(" :)"), above=above)
        assert record["status"] == "fail", above
        assert "gives no reason and is not honored" in record["failures"][0]


def test_suppression_on_a_container_the_component_requests_is_not_honored(tmp_path):
    for use in ("this->dpRequest_Dummy(64);", "auto s = this->dpGet_Dummy(64, c);", "id = ContainerId::Dummy;"):
        record = _i3(
            tmp_path / str(len(use)),
            above=f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}",
            cpp=f"void Proc::run() {{\n  {use}\n}}\n",
        )
        assert record["status"] == "fail", use
        assert "not honored because the component uses the container at Proc.cpp:2" in record["failures"][0]


def test_suppression_covers_only_the_container_below_it(tmp_path):
    record = _i3(
        tmp_path,
        above=f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}",
        more="    product container Real default priority 1",
    )
    assert record["status"] == "fail"
    assert len(record["failures"]) == 1 and "container 'Real'" in record["failures"][0]


def test_suppression_separated_from_the_declaration_is_not_honored(tmp_path):
    record = _i3(
        tmp_path,
        above=f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}\n    product record Other: U32",
    )
    assert record["status"] == "fail"


def test_other_check_name_or_a_use_in_a_comment(tmp_path):
    record = _i3(tmp_path / "a", above=f"    # NOLINTNEXTLINE(fprime-loop-bounds): {_REASON}")
    assert record["status"] == "fail"
    record = _i3(
        tmp_path / "b",
        above=f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}",
        cpp="// dpRequest_Dummy is never called\n",
    )
    assert record["status"] == "pass"


def test_suppression_naming_another_check_is_not_honored(tmp_path):
    for other in ("fprime-dp-priority", "fprime-dp-priority-configurable-x", "fprime-loop-bounds"):
        record = _i3(tmp_path / other, above=f"    # NOLINTNEXTLINE({other}): {_REASON}")
        assert record["status"] == "fail", other


def test_a_use_after_a_string_holding_two_slashes_is_a_use(tmp_path):
    """Review round 2, row 7: ``//`` inside a string literal does not start a comment."""
    above = f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}"
    for name, cpp in {
        "string": 'void f() { log("http://x"); this->dpRequest_Dummy(10); }\n',
        "char": "void f() { char c = '/'; char d = '/'; this->dpRequest_Dummy(10); }\n",
        "after-block": "void f() { /* // */ this->dpRequest_Dummy(10); }\n",
        "raw": 'void f() { log(R"x(// " )x"); this->dpRequest_Dummy(10); }\n',
    }.items():
        record = _i3(tmp_path / name, above=above, cpp=cpp)
        assert record["status"] == "fail", name
        assert "Proc.cpp:1" in record["failures"][0]
    for name, cpp in {
        "line": 'void f() { log("x"); // this->dpRequest_Dummy(10);\n}\n',
        "block": "void f() {\n/*\n this->dpRequest_Dummy(10);\n*/\n}\n",
        "continued": "// note \\\n this->dpRequest_Dummy(10);\n",
        "in-string": 'void f() { log("dpRequest_Dummy"); }\n',
    }.items():
        assert _i3(tmp_path / name, above=above, cpp=cpp)["status"] == "pass", name


def test_a_reason_must_be_words(tmp_path):
    """Review round 2, row 8: ten characters of anything was a reason."""
    for number, reason in enumerate(
        (
            "..........",
            "1234567890 12345",
            "-- -- -- -- -- --",
            "x y z a b c d e f",
            "aaaaaaaaaaaaaaaa",
            "unused unused unused",
        )
    ):
        record = _i3(tmp_path / str(number), above=f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {reason}")
        assert record["status"] == "fail", reason
        assert "gives no reason and is not honored" in record["failures"][0]
    for number, reason in enumerate(
        (
            "not a real container, never requested or sent",
            "never produced by this component",
            "placeholder only; FPP needs one",
        )
    ):
        record = _i3(tmp_path / f"ok{number}", above=f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {reason}")
        assert record["status"] == "pass", reason


# Review round 4, row 12: a suppression belongs to one component's container.
_TWO = """module Svc {{
  passive component First {{
    product record Rec: U8 array
{first}
    product container Dummy default priority 0
  }}
  passive component Second {{
    product record Rec: U8 array
{second}
    product container Dummy default priority 0
  }}
}}
"""
_LINE = f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}"


def _two(tmp_path, first="", second=""):
    module = tmp_path / "Proc"
    module.mkdir(parents=True)
    (module / "Proc.fpp").write_text(_TWO.format(first=first, second=second))
    (module / "Proc.cpp").write_text("")
    out = tmp_path / "out.jsonl"
    check_dp_priority_configurable.main(["--module", str(module), "--json-output", str(out)])
    return json.loads(out.read_text())


def test_a_suppression_does_not_cover_the_same_named_container_of_another_component(tmp_path):
    record = _two(tmp_path / "first", first=_LINE)
    assert record["status"] == "fail"
    assert len(record["failures"]) == 1 and "Svc.Second" in record["failures"][0]
    record = _two(tmp_path / "second", second=_LINE)
    assert record["status"] == "fail"
    assert len(record["failures"]) == 1 and "Svc.First" in record["failures"][0]
    record = _two(tmp_path / "none")
    assert record["status"] == "fail" and len(record["failures"]) == 2


def test_each_component_suppressing_its_own_container_is_exempt(tmp_path):
    record = _two(tmp_path, first=_LINE, second=_LINE)
    assert record["status"] == "pass"


def test_a_brace_in_a_comment_or_string_does_not_move_a_container_to_another_component(tmp_path):
    record = _two(tmp_path, first="    @ closes nothing: }\n" + _LINE)
    assert record["status"] == "fail"
    assert len(record["failures"]) == 1 and "Svc.Second" in record["failures"][0]


_ABOVE = f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}"


def test_token_pasting_macro_voids_the_suppression(tmp_path):
    """Round 12 MF-3: REQ(Dummy, 100) requests the container without `dpRequest_Dummy` in the text."""
    cpp = "#define REQ(n, s) this->dpRequest_##n(s)\nvoid f() {\n  REQ(Dummy, 100);\n}\n"
    record = _i3(tmp_path, above=_ABOVE, cpp=cpp)
    assert record["status"] == "fail"
    assert "pastes tokens (##) at Proc.cpp:1" in record["failures"][0]


def test_any_token_paste_voids_the_suppression(tmp_path):
    record = _i3(tmp_path, above=_ABOVE, cpp="#define NAME(a, b) a ## b\n")
    assert record["status"] == "fail" and "pastes tokens" in record["failures"][0]


def test_token_paste_in_a_comment_or_string_does_not(tmp_path):
    record = _i3(tmp_path, above=_ABOVE, cpp='// a ## b\nconst char* s = "x ## y";\n/* ## */\n')
    assert record["status"] == "pass"
