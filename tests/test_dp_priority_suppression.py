"""I3 (row 3.12): a container with a reasoned FPP suppression is left to a reviewer, never passed."""

import json

import pytest

from fprime_auto_checklist.checks import check_dp_priority_configurable

_REASON = "never produced; FPP requires a container when a record is declared"
_ABOVE = f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}"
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


def _review(record):
    assert record["status"] == "review" and record["review_rule"] == "CL-9" and not record["failures"]
    return record["detail"]


def test_reasoned_suppression_is_a_review_row_quoting_the_suppression(tmp_path):
    record = _i3(tmp_path, above=_ABOVE)
    assert f"container 'Dummy' has no priority command or parameter and is suppressed in FPP: `{_ABOVE.strip()}`" == (
        _review(record)
    )


@pytest.mark.parametrize(
    "cpp",
    [
        # Round 13 MF-2: the call is made by a macro defined in another directory.
        '#include "Svc/DpHideShared/DpMacros.hpp"\nvoid f() {\n  DP_GET_FIRST(64, container);\n}\n',
        "#define REQ(n, s) this->dpRequest_##n(s)\nvoid f() {\n  REQ(Dummy, 100);\n}\n",
        "void f() { this->dpRequest_Dummy(64); }\n",
        "",
    ],
)
def test_suppressed_container_is_never_passed_whatever_the_cpp_holds(tmp_path, cpp):
    """The tool does not try to prove the container unused: used, hidden or absent, a reviewer decides."""
    _review(_i3(tmp_path, above=_ABOVE, cpp=cpp))


def test_review_does_not_exit_zero(tmp_path):
    module = tmp_path / "Proc"
    module.mkdir(parents=True)
    (module / "Proc.fpp").write_text(_FPP.format(above=_ABOVE, more=""))
    assert check_dp_priority_configurable.main(["--module", str(module)]) == 1


def test_a_priority_command_passes_with_or_without_suppression(tmp_path):
    for name, above in (("with", _ABOVE), ("without", "")):
        record = _i3(tmp_path / name, above=above, more="    async command SET_PRIORITY(p: U32)")
        assert record["status"] == "pass", name


def test_suppression_above_the_annotation_is_accepted(tmp_path):
    module = tmp_path / "Proc"
    module.mkdir(parents=True)
    (module / "Proc.fpp").write_text(
        "module Svc {\n  passive component Proc {\n"
        f"    # NOLINTNEXTLINE(fprime-dp-priority-configurable): {_REASON}\n"
        "    @ Dummy container\n    product container Dummy default priority 0\n  }\n}\n"
    )
    out = tmp_path / "out.jsonl"
    check_dp_priority_configurable.main(["--module", str(module), "--json-output", str(out)])
    _review(json.loads(out.read_text()))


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


def test_suppression_naming_another_check_is_not_honored(tmp_path):
    for other in ("fprime-dp-priority", "fprime-dp-priority-configurable-x", "fprime-loop-bounds"):
        record = _i3(tmp_path / other, above=f"    # NOLINTNEXTLINE({other}): {_REASON}")
        assert record["status"] == "fail", other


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
        assert record["status"] == "review", reason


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


def test_each_component_suppressing_its_own_container_is_a_review_row_naming_both(tmp_path):
    detail = _review(_two(tmp_path, first=_LINE, second=_LINE))
    assert "of component Svc.First" in detail and "of component Svc.Second" in detail


def test_a_brace_in_a_comment_or_string_does_not_move_a_container_to_another_component(tmp_path):
    record = _two(tmp_path, first="    @ closes nothing: }\n" + _LINE)
    assert record["status"] == "fail"
    assert len(record["failures"]) == 1 and "Svc.Second" in record["failures"][0]


def test_the_checklist_row_is_review_with_the_rule_and_the_suppression(tmp_path):
    """Row 3.12 through the verdict: REVIEW, queued for a decision, never YES."""
    from fprime_auto_checklist.results import REVIEW, CodeqlEvidence, get_item, judge_item
    from fprime_auto_checklist.stages import build_queue

    record = _i3(tmp_path, above=_ABOVE)
    verdict = judge_item(get_item("3.12"), {"I3": record}, CodeqlEvidence(ran=False))
    assert verdict.status == REVIEW
    assert verdict.notes[0].startswith("CL-9: ") and _ABOVE.strip() in verdict.notes[1]
    queue = build_queue([verdict], "implementation", {}, {})
    assert [(entry.id, entry.reason, entry.rule) for entry in queue] == [("3.12", "review", "CL-9")]


def test_a_record_status_the_verdict_does_not_know_is_unchecked():
    from fprime_auto_checklist.results import UNCHECKED, CodeqlEvidence, get_item, judge_item

    verdict = judge_item(get_item("3.12"), {"I3": {"id": "I3", "status": "exempt"}}, CodeqlEvidence(ran=False))
    assert verdict.status == UNCHECKED


def test_an_unsuppressed_container_beside_a_suppressed_one_is_still_reported(tmp_path):
    """A review row needs every unconfigurable container suppressed; one without is NO, as on main."""
    record = _i3(tmp_path, above=_ABOVE, more="    product container Real default priority 3")
    assert record["status"] == "fail" and len(record["failures"]) == 1
    assert record["failures"][0].startswith("container 'Real' priority is not configurable")
