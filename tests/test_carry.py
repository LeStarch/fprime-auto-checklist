"""Carrying reviewer decisions forward from a previous checklist."""

import json

import pytest

from fprime_auto_checklist import carry, checklist, render, results


def _render(tmp_path, verdicts, commit, review_then=None):
    """Render like the tool does: Markdown plus the JSON sidecar recording the tool's own verdicts."""
    path = tmp_path / "prev.md"
    codeql = results.CodeqlEvidence(ran=False, reason="skipped")
    path.write_text(render.render_markdown(verdicts, component="X", module_rel="Svc/X", commit=commit, codeql=codeql))
    tool_items = [
        {"id": v.item.id, "status": results.REVIEW if v.item.id in (review_then or ()) else v.status} for v in verdicts
    ]
    (tmp_path / "prev.json").write_text(json.dumps({"items": tool_items}))
    return path


def _fresh():
    return results.judge_all({}, results.CodeqlEvidence(ran=False, reason="skipped"))


def test_reviewer_decisions_survive_a_rerun(tmp_path):
    verdicts = _fresh()
    by_id = {v.item.id: v for v in verdicts}
    by_id["1.4"].status, by_id["1.4"].notes = results.YES, ["Memory: static buffers only, SDD section 4."]
    by_id["3.21"].status, by_id["3.21"].notes = results.NA, ["No ISRs."]
    previous = carry.parse_previous(_render(tmp_path, verdicts, "abcdef1234567890", review_then={"1.4", "3.21"}))
    assert previous.commit == "abcdef123456"  # the header carries the 12-char short commit
    assert previous.rows["1.4"][0] == results.YES and previous.rows["3.21"][0] == results.NA

    rerun = _fresh()
    previous.fingerprints = {"1": "aa", "3": "bb"}
    carried = carry.apply_previous(rerun, previous, changed=False, fingerprints=dict(previous.fingerprints))
    again = {v.item.id: v for v in rerun}
    assert carried == ["1.4", "3.21"]
    assert again["1.4"].status == results.YES and again["1.4"].notes == []  # a YES is silent
    assert again["3.21"].status == results.NA
    assert again["1.1"].status == results.REVIEW  # untouched rows stay REVIEW


def test_hand_edited_status_cell_and_stale_flag(tmp_path):
    path = tmp_path / "prev.md"
    path.write_text(
        "_Pre-filled by fprime-auto-checklist 0.1.0 for `Svc/X` at `0123456789ab`. x_\n\n"
        "| # | Item | Status | Notes |\n|---|---|---|---|\n"
        "| 1.5 | HW I/O | YES | SPI only, reviewed by MDS |\n"
        "| 3.33 | units | 🟠 NO | CL-3: timeout lacks unit<br>second note |\n"
        "| 4.3 | boundary | REVIEW | still pending |\n"
    )
    (tmp_path / "prev.json").write_text(
        '{"items": [{"id": "1.5", "status": "REVIEW"}, {"id": "3.33", "status": "REVIEW"}]}'
    )
    previous = carry.parse_previous(path)
    assert previous.rows["1.5"] == (results.YES, ["SPI only, reviewed by MDS"])
    assert previous.rows["3.33"] == (results.NO, ["CL-3: timeout lacks unit", "second note"])
    rerun = _fresh()
    carried = carry.apply_previous(rerun, previous, changed=True)
    again = {v.item.id: v for v in rerun}
    assert carried == ["1.5", "3.33"]
    assert again["4.3"].status == results.REVIEW
    assert any(n.startswith("STALE:") for n in again["1.5"].notes)


def test_tool_decided_rows_are_not_carried(tmp_path):
    path = tmp_path / "prev.md"
    path.write_text("| # | Item | Status | Notes |\n|---|---|---|---|\n| 1.7 | verification | YES | hand-edited |\n")
    rerun = _fresh()
    assert {v.item.id: v for v in rerun}["1.7"].status != results.REVIEW
    assert carry.apply_previous(rerun, carry.parse_previous(path), changed=False) == []


def test_sources_changed_handles_unknown_commits(tmp_path):
    assert carry.sources_changed(tmp_path, "Svc/X", None, "abc") is None
    assert carry.sources_changed(tmp_path, "Svc/X", "abc123", "abc123def") is False
    assert checklist.ITEMS_BY_ID["1.1"].evidence[0].kind == "review"


def test_older_tool_decisions_are_not_mistaken_for_reviewer_decisions(tmp_path):
    md = tmp_path / "prev.md"
    md.write_text(
        "| # | Item | Status | Notes |\n|---|---|---|---|\n"
        "| 1.1 | behavior | 🟠 NO | R9: requirement(s) have no Kind column |\n"
        "| 1.4 | memory | YES | static buffers only |\n"
        "| 1.5 | HW I/O | YES | CL-6: rule text kept by the reviewer |\n"
    )
    # Without a JSON sidecar only rows still carrying the review-rule text are recognised.
    skipped: list = []
    rerun = _fresh()
    assert carry.apply_previous(rerun, carry.parse_previous(md), changed=False, skipped=skipped) == ["1.5"]
    assert skipped == ["1.1", "1.4"]
    # With the previous run's JSON, its REVIEW rows are authoritative.
    (tmp_path / "prev.json").write_text(
        '{"items": [{"id": "1.1", "status": "NO"}, {"id": "1.4", "status": "REVIEW"}, {"id": "1.5", "status": "REVIEW"}]}'
    )
    rerun = _fresh()
    assert carry.apply_previous(rerun, carry.parse_previous(md), changed=False) == ["1.4", "1.5"]
    assert {v.item.id: v for v in rerun}["1.1"].status == results.REVIEW


def test_status_cell_stamps_round_trip(tmp_path):
    """The Status cell is the record: ``<status> @<commit>``, ``… by review``, ``… overridden by reviewer``; the leading
    token is the status ("by review" also contains REVIEW)."""
    assert carry._status_of("🟢 YES @abc123abc123 by review") == results.YES
    assert carry._status_of("🟠 NO @abc123abc123 overridden by reviewer") == results.NO
    assert carry._status_of("⚪ N/A @abc123abc123") == results.NA and carry._status_of("🔵 REVIEW") == results.REVIEW
    assert carry.parse_stamp("🟢 YES @abc123abc123 by review") == ("abc123abc123", results.BY_REVIEW)
    assert carry.parse_stamp("🟠 NO @abc123abc123 overridden by reviewer") == ("abc123abc123", results.OVERRIDE)
    assert carry.parse_stamp("🟢 YES @abc123abc123") == ("abc123abc123", results.BY_TOOL)
    verdicts = _fresh()
    by_id = {v.item.id: v for v in verdicts}
    by_id["1.4"].status, by_id["1.4"].kind, by_id["1.4"].commit = results.YES, results.BY_REVIEW, "1111111111111111"
    by_id["2.12"].status, by_id["2.12"].kind, by_id["2.12"].notes = (
        results.YES,
        results.OVERRIDE,
        ["D4 false positive."],
    )
    path = tmp_path / "cl.md"
    path.write_text(
        render.render_markdown(
            verdicts,
            component="X",
            module_rel="Svc/X",
            commit="2222222222222222",
            codeql=results.CodeqlEvidence(ran=False, reason="skipped"),
        )
    )
    text = path.read_text(encoding="utf-8")
    assert "| 🟢 YES @111111111111 by review |" in text and "| 🟢 YES @222222222222 overridden by reviewer |" in text
    doc = carry.parse_document(path)
    rows = {v.item.id: v for v in doc.verdicts}
    assert rows["1.4"].kind == results.BY_REVIEW and rows["1.4"].commit == "111111111111"
    assert rows["2.12"].kind == results.OVERRIDE and rows["2.12"].notes == ["D4 false positive."]
    assert doc.commit == "222222222222" and doc.component == "X" and doc.module_rel == "Svc/X"


def test_note_with_a_pipe_round_trips(tmp_path):
    """A literal pipe in a note is rendered escaped; the row must still parse, with the pipe restored."""
    verdicts = _fresh()
    by_id = {v.item.id: v for v in verdicts}
    by_id["5.4"].status, by_id["5.4"].kind = results.NO, results.BY_REVIEW
    by_id["5.4"].notes = ["SDD table header `| Name | Description |` has no port column."]
    path = tmp_path / "cl.md"
    path.write_text(
        render.render_markdown(
            verdicts,
            component="X",
            module_rel="Svc/X",
            commit="2222222222222222",
            codeql=results.CodeqlEvidence(ran=False, reason="skipped"),
        )
    )
    row = {v.item.id: v for v in carry.parse_document(path).verdicts}["5.4"]
    assert row.status == results.NO
    assert row.notes == ["SDD table header `| Name | Description |` has no port column."]
    assert len(carry.parse_document(path).verdicts) == len(verdicts)


def _decided(tmp_path, fingerprint_line=""):
    """A previous checklist with one reviewer YES on 1.4, as an older tool wrote it."""
    md = tmp_path / "prev.md"
    md.write_text(
        "# Checklist\n_Generated at `abcdef123456`._\n"
        + fingerprint_line
        + "\n| # | Item | Status | Notes |\n|---|---|---|---|\n| 1.4 | memory | YES | CL-6: reviewed |\n"
    )
    return carry.parse_previous(md)


@pytest.mark.parametrize("changed", [False, True, None])
def test_a_decision_from_a_checklist_without_fingerprints_is_stale_whatever_git_says(tmp_path, changed):
    rerun = _fresh()
    carried = carry.apply_previous(rerun, _decided(tmp_path), changed=changed, fingerprints={"1": "abc"})
    row = {v.item.id: v for v in rerun}["1.4"]
    assert carried == ["1.4"]
    assert any(n.startswith("STALE: ") for n in row.notes) and not any(n.startswith("STALE?") for n in row.notes)


def test_a_decision_is_stale_when_the_previous_line_lacks_its_section(tmp_path):
    rerun = _fresh()
    previous = _decided(tmp_path, "_Section fingerprints (inputs each section judges): 3=abc_\n")
    assert previous.fingerprints == {"3": "abc"}
    carry.apply_previous(rerun, previous, changed=False, fingerprints={"1": "abc", "3": "abc"})
    assert any(n.startswith("STALE: ") for n in {v.item.id: v for v in rerun}["1.4"].notes)


def test_a_decision_is_stale_when_this_run_has_no_fingerprints(tmp_path):
    rerun = _fresh()
    previous = _decided(tmp_path, "_Section fingerprints (inputs each section judges): 1=abc_\n")
    carry.apply_previous(rerun, previous, changed=False)
    assert any(n.startswith("STALE: ") for n in {v.item.id: v for v in rerun}["1.4"].notes)


def test_a_matching_fingerprint_still_carries_silently(tmp_path):
    rerun = _fresh()
    previous = _decided(tmp_path, "_Section fingerprints (inputs each section judges): 1=abc_\n")
    carry.apply_previous(rerun, previous, changed=True, fingerprints={"1": "abc"})
    row = {v.item.id: v for v in rerun}["1.4"]
    assert row.status == results.YES and not any(n.startswith("STALE") for n in row.notes)


def test_a_stale_decision_stays_stale_when_its_own_output_is_the_previous_checklist(tmp_path):
    """The flagged run writes the new fingerprints in its header; feeding it back must not clear the flag."""
    first = _fresh()
    carry.apply_previous(first, _decided(tmp_path), changed=False, fingerprints={"1": "abc"})
    flagged = next(n for n in {v.item.id: v for v in first}["1.4"].notes if n.startswith("STALE: "))
    out = tmp_path / "second"
    out.mkdir()
    path = out / "checklist.md"
    path.write_text(
        render.render_markdown(
            first,
            component="X",
            module_rel="Svc/X",
            commit="abcdef1234567890",
            codeql=results.CodeqlEvidence(ran=False, reason="skipped"),
            fingerprints={"1": "abc"},
        )
    )
    previous = carry.parse_previous(path)
    assert previous.fingerprints == {"1": "abc"}
    for _ in range(2):
        rerun = _fresh()
        carry.apply_previous(rerun, previous, changed=False, fingerprints={"1": "abc"})
        row = {v.item.id: v for v in rerun}["1.4"]
        assert row.status == results.YES and row.notes == [flagged]
