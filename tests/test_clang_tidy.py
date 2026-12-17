"""clang-tidy backend: rule mapping, diagnostic parsing and SARIF conversion (no clang-tidy needed)."""

import json
import shutil
from pathlib import Path

import pytest

from fprime_auto_checklist import clang_tidy as ct
from fprime_auto_checklist import codeql as cq
from fprime_auto_checklist.checklist import codeql_rule_ids


def test_every_checklist_rule_has_a_clang_tidy_check():
    rules = ct.rules()
    by_id = {r.id: r for r in rules}
    mapping = ct.check_to_rule(rules)
    for rule_id in codeql_rule_ids():
        assert rule_id in by_id, f"{rule_id} has no clang-tidy rule entry"
        assert rule_id in mapping.values(), f"{rule_id} is not produced by any clang-tidy check"
    assert len([r for r in rules if r.check]) == len(list(cq.QUERIES_DIR.glob("*.ql")))


def test_checks_argument_enables_only_ported_checks():
    arg = ct.checks_argument(ct.rules())
    assert arg.startswith("-*,")
    names = arg.split(",")[1:]
    assert "fprime-no-printf" in names and "clang-analyzer-core.uninitialized.Assign" in names
    assert all(n.startswith(("fprime-", "clang-analyzer-")) for n in names)


def test_parse_diagnostics_handles_notes_and_multiple_checks():
    out = (
        "/p/Svc/X/X.cpp:10:5: warning: Call to printf; use F Prime events/logging instead. [fprime-no-printf]\n"
        '    printf("x");\n'
        "    ^\n"
        "/p/Svc/X/X.hpp:3:7: warning: msg [fprime-public-data-member,fprime-magic-numbers]\n"
        "/p/Svc/X/X.cpp:12:1: note: some note\n"
        "3 warnings generated.\n"
    )
    diags = ct.parse_diagnostics(out)
    assert [(d.check, d.file, d.line, d.column) for d in diags] == [
        ("fprime-no-printf", "/p/Svc/X/X.cpp", 10, 5),
        ("fprime-public-data-member", "/p/Svc/X/X.hpp", 3, 7),
        ("fprime-magic-numbers", "/p/Svc/X/X.hpp", 3, 7),
    ]


def _diag(check, file, line, col=1, msg="m"):
    return ct.Diagnostic(check=check, file=str(file), line=line, column=col, level="warning", message=msg)


def test_to_sarif_uses_codeql_ids_dedups_and_fingerprints(tmp_path):
    src = tmp_path / "Svc" / "X"
    src.mkdir(parents=True)
    hpp = src / "X.hpp"
    hpp.write_text("class X {\n  public:\n    int v;\n};\n", encoding="utf-8")
    diags = [
        _diag("fprime-public-data-member", hpp, 3, 9),
        _diag("fprime-public-data-member", hpp, 3, 9),  # same header seen from a second TU
        _diag("clang-analyzer-core.uninitialized.Assign", src / "X.cpp", 7),
        _diag("readability-foo", src / "X.cpp", 8),  # not ours: dropped
    ]
    rules = ct.rules()
    sarif = ct.to_sarif(diags, tmp_path, rules, tool_version="t", tidy_version="15.0.7")
    run = sarif["runs"][0]
    results = run["results"]
    assert [r["ruleId"] for r in results] == ["cpp/fprime/public-data-member", "cpp/uninitialized-local"]
    loc = results[0]["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"] == "Svc/X/X.hpp"
    assert loc["region"] == {"startLine": 3, "startColumn": 9}
    fp = results[0]["partialFingerprints"]["primaryLocationLineHash"]
    assert fp.endswith(":1") and len(fp) == 34
    rule_ids = {r["id"] for r in run["tool"]["driver"]["rules"]}
    assert set(codeql_rule_ids()) <= rule_ids
    # The existing CodeQL scoping consumes it unchanged.
    evidence = cq.scope_findings(sarif, "Svc/X", codeql_rule_ids(), tool="clang-tidy")
    assert evidence.tool == "clang-tidy"
    assert [str(f) for f in evidence.findings["cpp/fprime/public-data-member"]] == ["Svc/X/X.hpp:3 m"]
    assert "cpp/fprime/no-printf" in evidence.rules_run

    # Fingerprint survives the line moving (unrelated code inserted above).
    hpp.write_text("// header comment\n\nclass X {\n  public:\n    int v;\n};\n", encoding="utf-8")
    moved = ct.to_sarif([_diag("fprime-public-data-member", hpp, 5, 9)], tmp_path, rules)
    assert moved["runs"][0]["results"][0]["partialFingerprints"]["primaryLocationLineHash"] == fp


def test_module_sources_selects_module_tus(tmp_path):
    module = tmp_path / "Svc" / "X"
    module.mkdir(parents=True)
    build = tmp_path / "build-fprime-automatic-native"
    build.mkdir()
    entries = [
        {"directory": str(build), "file": str(module / "X.cpp"), "command": "c++ X.cpp"},
        {"directory": str(build), "file": str(build / "Svc/X/XComponentAc.cpp"), "command": "c++"},
        {"directory": str(build), "file": str(tmp_path / "Svc/Y/Y.cpp"), "command": "c++"},
        {"directory": str(build), "file": "../Svc/X/sub/Z.cpp", "command": "c++"},
    ]
    (build / "compile_commands.json").write_text(json.dumps(entries), encoding="utf-8")
    assert ct.find_compile_commands(tmp_path, None) == build / "compile_commands.json"
    assert ct.find_compile_commands(tmp_path, build) == build / "compile_commands.json"
    assert ct.module_sources(build / "compile_commands.json", module) == [module / "X.cpp", module / "sub" / "Z.cpp"]


def test_find_plugin_and_clang_tidy_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("FPRIME_TIDY_PLUGIN", raising=False)
    monkeypatch.delenv("CLANG_TIDY", raising=False)
    monkeypatch.setattr(ct, "NATIVE_DIR", tmp_path)
    with pytest.raises(ct.ClangTidyError):
        ct.find_plugin(None)
    plugin = tmp_path / "libFprimeTidy.so"
    plugin.write_bytes(b"")
    assert ct.find_plugin(str(plugin)) == plugin
    (tmp_path / "clang-tidy-path.txt").write_text(str(tmp_path / "ct"), encoding="utf-8")
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ct.ClangTidyError):
        ct.find_clang_tidy(None, plugin)
    (tmp_path / "ct").write_text("", encoding="utf-8")
    assert ct.find_clang_tidy(None, plugin) == str(tmp_path / "ct")
    with pytest.raises(ct.ClangTidyError):
        ct.find_compile_commands(tmp_path, None)


def test_run_records_failed_translation_units(tmp_path):
    """A translation unit clang-tidy cannot parse is reported, not silently dropped; all failing raises."""
    fake = tmp_path / "clang-tidy"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$@" in *bad.cpp*) echo "bad.cpp:1:1: error: unknown type" >&2; exit 1;; esac\n'
        'echo "good.cpp:3:5: warning: printf() is not allowed [fprime-no-printf]"\n'
    )
    fake.chmod(0o755)
    (tmp_path / "compile_commands.json").write_text("[]")
    good, bad = tmp_path / "good.cpp", tmp_path / "bad.cpp"
    good.write_text("int main() {}\n")
    bad.write_text("bogus\n")
    failed: list = []
    diags = ct.run(
        str(fake),
        tmp_path / "p.so",
        tmp_path / "compile_commands.json",
        [good, bad],
        tmp_path / "log",
        header_filter=".*",
        checks="-*,fprime-*",
        jobs=1,
        failures=failed,
    )
    assert [d.check for d in diags] == ["fprime-no-printf"]
    assert failed == [bad]
    assert "failed translation units" in (tmp_path / "log").read_text()
    sarif = ct.to_sarif(diags, tmp_path, ct.rules(), failed_sources=failed)
    notes = sarif["runs"][0]["invocations"][0]["toolExecutionNotifications"]
    assert len(notes) == 1 and "bad.cpp" in notes[0]["message"]["text"]
    with pytest.raises(ct.ClangTidyError):
        ct.run(
            str(fake),
            tmp_path / "p.so",
            tmp_path / "compile_commands.json",
            [bad],
            tmp_path / "log2",
            header_filter=".*",
            checks="-*",
            jobs=1,
        )


# --- in-source suppressions -------------------------------------------------------------

TOOL_CHECKS = ["fprime-magic-numbers", "fprime-loop-bounds", "clang-analyzer-core.uninitialized.Assign"]


def _module(tmp_path, text, name="A.cpp"):
    module = tmp_path / "Mod"
    module.mkdir(exist_ok=True)
    (module / name).write_text(text, encoding="utf-8")
    return module


def _apply(module, findings, **kw):
    """findings: (check, line) in A.cpp -> (standing lines, {line: reason}, [(line, message)])."""
    diags = [_diag(c, str(module / "A.cpp"), line) for c, line in findings]
    standing, suppressed, issues = ct.apply_suppressions(diags, module, TOOL_CHECKS, **kw)
    return (
        [(d.check, d.line) for d in standing],
        {(s.diagnostic.check, s.diagnostic.line): s.reason for s in suppressed},
        [(d.line, d.message) for d in issues],
    )


def test_nextline_with_check_and_reason_suppresses_only_that_finding(tmp_path):
    module = _module(
        tmp_path,
        "// NOLINTNEXTLINE(fprime-magic-numbers): value fixed by CCSDS 133.0-B-2\nint a = 1234;\nint b = 1234;\n",
    )
    standing, suppressed, issues = _apply(
        module, [("fprime-magic-numbers", 2), ("fprime-loop-bounds", 2), ("fprime-magic-numbers", 3)]
    )
    assert suppressed == {("fprime-magic-numbers", 2): "value fixed by CCSDS 133.0-B-2"}
    assert standing == [("fprime-loop-bounds", 2), ("fprime-magic-numbers", 3)]
    assert issues == []


def test_nextline_may_name_several_checks(tmp_path):
    module = _module(
        tmp_path, "// NOLINTNEXTLINE(fprime-magic-numbers, fprime-loop-bounds): bounded by table size\nx;\n"
    )
    standing, suppressed, issues = _apply(module, [("fprime-magic-numbers", 2), ("fprime-loop-bounds", 2)])
    assert standing == [] and issues == [] and len(suppressed) == 2


@pytest.mark.parametrize(
    "comment, needle",
    [
        ("// NOLINTNEXTLINE(fprime-magic-numbers)", "has no reason"),
        ("// NOLINTNEXTLINE(fprime-magic-numbers):", "has no reason"),
        ("// NOLINTNEXTLINE(fprime-magic-numbers): ok", "has no reason"),
        ("// NOLINTNEXTLINE(fprime-magic-numbers) reason without the colon", "has no reason"),
        ("// NOLINTNEXTLINE", "name each suppressed check exactly"),
        ("// NOLINTNEXTLINE: reason but no check named", "name each suppressed check exactly"),
        ("// NOLINTNEXTLINE(): reason but empty check list", None),
        ("// NOLINTNEXTLINE(fprime-*): glob instead of a check name", "name each suppressed check exactly"),
        ("// NOLINTNEXTLINE(*): glob instead of a check name", "name each suppressed check exactly"),
        ("// NOLINTNEXTLINE(fprime-magic-numbers, fprime-loop-*): one exact, one glob", "name each suppressed"),
    ],
)
def test_malformed_nextline_suppresses_nothing_and_is_reported(tmp_path, comment, needle):
    module = _module(tmp_path, f"{comment}\nint a = 1234;\n")
    standing, suppressed, issues = _apply(module, [("fprime-magic-numbers", 2)])
    assert standing == [("fprime-magic-numbers", 2)]
    assert suppressed == {}
    if needle is None:  # an empty list covers no check: clang-tidy ignores it and so does the tool
        assert issues == []
    else:
        assert [line for line, _ in issues] == [1] and needle in issues[0][1]


@pytest.mark.parametrize(
    "line",
    [
        "int a = 1234; // NOLINT(fprime-magic-numbers): trailing form with a reason",
        "int a = 1234; // NOLINT",
        "// NOLINTBEGIN(fprime-magic-numbers): block form with a reason",
        "// NOLINTEND(fprime-magic-numbers)",
        "/* NOLINT(fprime-magic-numbers): block comment */ int a = 1234;",
    ],
)
def test_other_nolint_forms_are_rejected(tmp_path, line):
    module = _module(tmp_path, line + "\nint b = 1234;\n")
    standing, suppressed, issues = _apply(module, [("fprime-magic-numbers", 1), ("fprime-magic-numbers", 2)])
    assert len(standing) == 2 and suppressed == {}
    assert len(issues) == 1 and "not an accepted suppression" in issues[0][1]


def test_nolint_for_checks_the_tool_does_not_run_is_ignored(tmp_path):
    module = _module(
        tmp_path,
        "int a = 1; // NOLINT(clang-analyzer-security.ArrayBound)\n"
        "// NOLINTNEXTLINE(bugprone-foo)\n"
        "int b = 1234;\n"
        "// NOLINTNEXTLINE(-fprime-magic-numbers)\n"
        "int c = 1234;\n",
    )
    standing, suppressed, issues = _apply(module, [("fprime-magic-numbers", 3), ("fprime-magic-numbers", 5)])
    assert len(standing) == 2 and suppressed == {} and issues == []


def test_suppression_must_be_on_the_line_directly_above(tmp_path):
    module = _module(
        tmp_path,
        "// NOLINTNEXTLINE(fprime-magic-numbers): two lines above the finding\n\nint a = 1234;\n",
    )
    standing, suppressed, issues = _apply(module, [("fprime-magic-numbers", 3)])
    assert standing == [("fprime-magic-numbers", 3)] and suppressed == {}
    assert len(issues) == 1 and "Unused suppression" in issues[0][1]


def test_unused_suppression_is_reported_unless_findings_are_incomplete(tmp_path):
    module = _module(tmp_path, "// NOLINTNEXTLINE(fprime-loop-bounds): bounded by the table size\nint a = 1234;\n")
    standing, suppressed, issues = _apply(module, [("fprime-magic-numbers", 2)])
    assert standing == [("fprime-magic-numbers", 2)] and suppressed == {}
    assert len(issues) == 1 and "Unused suppression: NOLINTNEXTLINE(fprime-loop-bounds)" in issues[0][1]
    assert _apply(module, [("fprime-magic-numbers", 2)], report_unused=False)[2] == []


def test_stock_check_needs_its_exact_name(tmp_path):
    module = _module(
        tmp_path,
        "// NOLINTNEXTLINE(clang-analyzer-core.uninitialized.Assign): assigned by the callee through the pointer\nx;\n",
    )
    standing, suppressed, issues = _apply(module, [("clang-analyzer-core.uninitialized.Assign", 2)])
    assert standing == [] and issues == [] and len(suppressed) == 1


def test_overlay_hides_every_nolint_without_moving_text_or_touching_sources(tmp_path):
    text = "int a = 1234; // NOLINT\n// NOLINTNEXTLINE(fprime-magic-numbers): some reason here\nint b = 1234;\n"
    module = _module(tmp_path, text)
    _module(tmp_path, "int c;\n", name="B.hpp")
    work = tmp_path / "work"
    work.mkdir()
    overlay = ct.nolint_overlay(module, work)
    doc = json.loads(overlay.read_text())
    assert doc["use-external-names"] is False
    (root,) = doc["roots"]
    assert root["name"] == str(module.resolve())
    (entry,) = root["contents"]  # B.hpp has no NOLINT and is not overlaid
    assert entry["name"] == "A.cpp"
    copy = Path(entry["external-contents"]).read_text()
    assert "NOLINT" not in copy and len(copy) == len(text)
    assert [len(x) for x in copy.splitlines()] == [len(x) for x in text.splitlines()]
    assert (module / "A.cpp").read_text() == text
    assert ct.nolint_overlay(_module(tmp_path / "work", "int d;\n"), work) is None


def test_sarif_marks_suppressed_results_and_consumers_do_not_count_them(tmp_path):
    from fprime_auto_checklist import codeql as cq
    from fprime_auto_checklist import results as rs
    from fprime_auto_checklist.checklist import Evidence
    from fprime_auto_checklist.checks import check_static_analysis as i4

    module = _module(
        tmp_path,
        "// NOLINTNEXTLINE(fprime-magic-numbers): value fixed by the standard\nint a = 1234;\nint b = 1; // NOLINT\n",
    )
    rule_list = ct.rules()
    diags = [_diag("fprime-magic-numbers", str(module / "A.cpp"), 2)]
    standing, suppressed, issues = ct.apply_suppressions(diags, module, ct.check_to_rule(rule_list))
    sarif = ct.to_sarif(standing + issues, tmp_path, rule_list, suppressed=suppressed)
    by_rule = {r["ruleId"]: r for r in sarif["runs"][0]["results"]}
    assert by_rule["cpp/fprime/magic-numbers"]["suppressions"] == [
        {"kind": "inSource", "justification": "value fixed by the standard"}
    ]
    assert "suppressions" not in by_rule[ct.SUPPRESSION_RULE]
    assert ct.SUPPRESSION_RULE in {r["id"] for r in sarif["runs"][0]["tool"]["driver"]["rules"]}

    evidence = cq.scope_findings(sarif, "Mod", ["cpp/fprime/magic-numbers"], tool="clang-tidy")
    assert evidence.findings["cpp/fprime/magic-numbers"] == []
    assert [f.reason for f in evidence.suppressed["cpp/fprime/magic-numbers"]] == ["value fixed by the standard"]
    status, notes = rs._codeql_outcome(Evidence("codeql", "cpp/fprime/magic-numbers"), evidence)
    assert status == rs.YES
    assert notes == [
        "`cpp/fprime/magic-numbers` 1 suppressed in source: Mod/A.cpp:2 (value fixed by the standard)",
        "`cpp/fprime/magic-numbers` 0 findings",
    ]

    # I4 (row 3.37): the suppressed finding is not a failure, the malformed NOLINT is
    path = tmp_path / "x.sarif"
    path.write_text(json.dumps(sarif))
    out = tmp_path / "i4.json"
    code = i4.main(["--module", "Mod", "--sarif", str(path), "--module-path", "Mod", "--json-output", str(out)])
    record = json.loads(out.read_text())
    assert code != 0 and len(record["failures"]) == 1 and "suppression-format" in record["failures"][0]
    assert "1 suppressed in source" in record["detail"]


def test_suppression_note_survives_trimming(tmp_path):
    from fprime_auto_checklist import results as rs

    notes = rs._trim(
        rs.suppression_note("r", [rs.Finding("r", "A.cpp", 1, "m", "why")]) + [f"finding {i}" for i in range(20)]
    )
    assert notes[0] == "`r` 1 suppressed in source: A.cpp:1 (why)"


def test_end_to_end_with_the_real_plugin(tmp_path):
    """clang-tidy must report a finding under a NOLINT (the overlay works) and the tool must then suppress it."""
    try:
        plugin = ct.find_plugin(None)
        ct.find_clang_tidy(None, plugin)
    except ct.ClangTidyError:
        pytest.skip("fprime clang-tidy plugin not built")
    module = _module(
        tmp_path,
        "long f(long x) {\n"
        "    // NOLINTNEXTLINE(fprime-magic-numbers): value fixed by the standard\n"
        "    long a = x + 1234;\n"
        "    long b = x + 2345; // NOLINT(fprime-magic-numbers)\n"
        "    return a + b;\n"
        "}\n",
    )
    source = module / "A.cpp"
    compdb = tmp_path / "compile_commands.json"
    compdb.write_text(
        json.dumps([{"directory": str(tmp_path), "command": f"clang++ -c {source}", "file": str(source)}])
    )
    work = tmp_path / "work"
    work.mkdir()
    sarif = json.loads(ct.analyze(tmp_path, module, work, compile_commands=compdb).read_text())
    magic = {
        r["locations"][0]["physicalLocation"]["region"]["startLine"]: r.get("suppressions")
        for r in sarif["runs"][0]["results"]
        if r["ruleId"] == "cpp/fprime/magic-numbers"
    }
    assert magic == {3: [{"kind": "inSource", "justification": "value fixed by the standard"}], 4: None}
    fmt = [r for r in sarif["runs"][0]["results"] if r["ruleId"] == ct.SUPPRESSION_RULE]
    assert len(fmt) == 1 and fmt[0]["locations"][0]["physicalLocation"]["region"]["startLine"] == 4
    assert "NOLINT" in source.read_text()  # the source itself is untouched


# --- regressions: a NOLINT must never make a finding vanish -------------------------------


def _analyze(root, files, module="Mod", compiler="clang++"):
    """Write ``files`` under ``root`` and analyze root/Mod; returns {rule id: [lines]} and suppressed lines."""
    try:
        plugin = ct.find_plugin(None)
        ct.find_clang_tidy(None, plugin)
    except ct.ClangTidyError:
        pytest.skip("fprime clang-tidy plugin not built")
    real = root.resolve()
    for name, text in files.items():
        (real / name).parent.mkdir(parents=True, exist_ok=True)
        (real / name).write_text(text, encoding="utf-8")
    source = root / module / "A.cpp"
    compdb = real / "compile_commands.json"
    compdb.write_text(
        json.dumps([{"directory": str(root), "command": f"{compiler} -I{root} -c {source}", "file": str(source)}])
    )
    work = real / "work"
    work.mkdir(exist_ok=True)
    sarif = json.loads(ct.analyze(root, root / module, work, compile_commands=compdb).read_text())
    found, suppressed = {}, []
    for r in sarif["runs"][0]["results"]:
        line = r["locations"][0]["physicalLocation"]["region"]["startLine"]
        if r.get("suppressions"):
            suppressed.append((r["ruleId"], line))
        else:
            found.setdefault(r["ruleId"], []).append(line)
    assert not sarif["runs"][0]["invocations"][0].get("toolExecutionNotifications")  # every TU parsed
    return found, suppressed


def test_module_reached_through_a_symlink(tmp_path):
    (tmp_path / "root").mkdir()
    link = tmp_path / "root_link"
    link.symlink_to(tmp_path / "root")
    found, suppressed = _analyze(
        link,
        {
            "Mod/A.cpp": "long f(long x) {\n"
            "    // NOLINTNEXTLINE(fprime-magic-numbers): value fixed by the standard\n"
            "    long a = x + 1234;\n"
            "    return a + 2345; // NOLINT(fprime-magic-numbers)\n"
            "}\n"
        },
    )
    assert found["cpp/fprime/magic-numbers"] == [4]
    assert suppressed == [("cpp/fprime/magic-numbers", 3)]
    assert found[ct.SUPPRESSION_RULE] == [4]  # the trailing NOLINT only; the valid one is not "unused"


@pytest.mark.parametrize("comment", ["// NOLINT", "/* NOLINT */"])
def test_nolint_in_a_header_outside_the_module_hides_nothing(tmp_path, comment):
    files = {"Mod/A.cpp": '#include "Ext/M.hpp"\nlong f(long x, long y) {\n    long a = ADD(x, y);\n    return a;\n}\n'}
    baseline, _ = _analyze(tmp_path / "a", {**files, "Ext/M.hpp": "#define ADD(a, b) ((a) + (b))\n"})
    found, suppressed = _analyze(tmp_path / "b", {**files, "Ext/M.hpp": f"#define ADD(a, b) ((a) + (b)) {comment}\n"})
    assert baseline and found == baseline and suppressed == []


def test_identifier_containing_nolint_compiles_and_is_not_a_directive(tmp_path):
    found, suppressed = _analyze(
        tmp_path,
        {
            "Ext/M.hpp": "#define MY_NOLINT_FLAG 1\n",
            "Mod/A.cpp": '#include "Ext/M.hpp"\nlong f(long x) {\n    long MY_NOLINT = x + MY_NOLINT_FLAG;\n'
            "    return MY_NOLINT + 1234;\n}\n",
        },
    )
    assert found.get("cpp/fprime/magic-numbers") == [4] and suppressed == []
    assert ct.SUPPRESSION_RULE not in found


def test_only_a_line_comment_is_a_directive(tmp_path):
    text = (
        "long f(long x) {\n"
        '    const char* s = "// NOLINTNEXTLINE(fprime-magic-numbers): value fixed by the standard";\n'
        "    long a = x + 1234;\n"
        "    /* NOLINTNEXTLINE(fprime-magic-numbers): value fixed by the standard */\n"
        "    long b = x + 2345;\n"
        '    const char* r = R"x(\n'
        "// NOLINTNEXTLINE(fprime-magic-numbers): value fixed by the standard\n"
        ')x"; long c = x + 3456;\n'
        "    return a + b + c + (s != r);\n"
        "}\n"
    )
    standing, suppressed, issues = _apply(
        _module(tmp_path, text), [("fprime-magic-numbers", 3), ("fprime-magic-numbers", 5), ("fprime-magic-numbers", 8)]
    )
    assert [line for _, line in standing] == [3, 5, 8] and suppressed == {}
    assert [line for line, _ in issues] == [4] and "block comment" in issues[0][1]
    found, suppressed = _analyze(tmp_path / "e2e", {"Mod/A.cpp": text})
    assert found["cpp/fprime/magic-numbers"] == [3, 5, 8] and suppressed == []


def test_comment_spans_skip_literals():
    text = "a = \"//x\"; // one\nb = '\"'; /* two\n three */ c = 1'000; // four\n"
    spans = ct.comment_spans(text)
    got = {n: [(text.split("\n")[n - 1][s:e], k) for s, e, k in v] for n, v in spans.items()}
    assert got == {1: [("// one", "line")], 2: [("/* two", "block")], 3: [(" three */", "block"), ("// four", "line")]}


def test_comment_spans_prefixed_character_literal():
    text = "g(L'a', '\"', \"// NOLINTNEXTLINE(fprime-magic-numbers): value fixed by the standard\"); // real\n"
    spans = ct.comment_spans(text)
    assert [(text[s:e], k) for s, e, k in spans[1]] == [("// real", "line")]


def test_header_reached_through_symlink_and_dotdot(tmp_path):
    # Mod/link -> ../Far/Deep, so "Mod/link/../M.hpp" is Far/M.hpp, not Mod/M.hpp
    files = {
        "Mod/A.cpp": '#include "Mod/link/../M.hpp"\nlong f(long x, long y) {\n    long a = ADD(x, y);\n    return a;\n}\n'
    }

    def run(root, header):
        (root / "Far" / "Deep").mkdir(parents=True)
        (root / "Mod").mkdir()
        (root / "Mod" / "link").symlink_to(root / "Far" / "Deep")
        return _analyze(root, {**files, "Far/M.hpp": header})

    baseline, _ = run(tmp_path / "a", "#define ADD(a, b) ((a) + (b))\n")
    found, suppressed = run(tmp_path / "b", "#define ADD(a, b) ((a) + (b)) // NOLINT\n")
    assert baseline and found == baseline and suppressed == []


def test_include_scan_falls_back_to_clang_and_reports_a_scan_it_cannot_do(tmp_path):
    src = tmp_path / "A.cpp"
    (tmp_path / "H.hpp").write_text("int h;\n")
    src.write_text('#include "H.hpp"\n')
    compdb = tmp_path / "compile_commands.json"
    compdb.write_text(
        json.dumps([{"directory": str(tmp_path), "command": f"no-such-cross-g++ -c {src}", "file": str(src)}])
    )
    failures = []
    assert ct.included_files(compdb, [src], failures=failures) == [src] and failures == [src]
    clang = ct._clang_beside("clang-tidy")
    if clang is None:
        pytest.skip("no clang++")
    failures = []
    names = {f.name for f in ct.included_files(compdb, [src], failures=failures, fallback_compiler=clang)}
    assert names == {"A.cpp", "H.hpp"} and failures == []


def test_failed_include_scan_is_a_sarif_notification(tmp_path, monkeypatch):
    monkeypatch.setattr(ct, "_clang_beside", lambda tidy: None)
    try:
        plugin = ct.find_plugin(None)
        ct.find_clang_tidy(None, plugin)
    except ct.ClangTidyError:
        pytest.skip("fprime clang-tidy plugin not built")
    module = tmp_path / "Mod"
    module.mkdir()
    src = module / "A.cpp"
    src.write_text("long f(long x) { return x + 1234; }\n")
    compdb = tmp_path / "compile_commands.json"
    compdb.write_text(
        json.dumps([{"directory": str(tmp_path), "command": f"no-such-cross-g++ -c {src}", "file": str(src)}])
    )
    work = tmp_path / "work"
    work.mkdir()
    sarif = json.loads(ct.analyze(tmp_path, module, work, compile_commands=compdb).read_text())
    notes = sarif["runs"][0]["invocations"][0]["toolExecutionNotifications"]
    assert len(notes) == 1 and "A.cpp" in notes[0]["message"]["text"]


def test_header_chosen_by_ifdef_clang_is_scanned(tmp_path):
    # The compile command names g++, which reads Mgcc.hpp; clang-tidy reads Mclang.hpp
    if shutil.which("g++") is None:
        pytest.skip("no g++")
    source = '#ifdef __clang__\n#include "Ext/Mclang.hpp"\n#else\n#include "Ext/Mgcc.hpp"\n#endif\nlong f(long x, long y) {\n    long a = ADD(x, y);\n    return a;\n}\n'
    plain = "#define ADD(a, b) ((a) + (b))\n"

    def run(root, clang_header):
        return _analyze(
            root, {"Mod/A.cpp": source, "Ext/Mclang.hpp": clang_header, "Ext/Mgcc.hpp": plain}, compiler="g++"
        )

    baseline, _ = run(tmp_path / "a", plain)
    found, suppressed = run(tmp_path / "b", "#define ADD(a, b) ((a) + (b)) // NOLINT\n")
    assert baseline and found == baseline and suppressed == []


def test_comment_spans_after_string_with_backslash_newline():
    text = 'const char* s = "ab\\\ncd";\n// real\n'
    assert ct.comment_spans(text) == {3: [(0, 7, "line")]}


def test_include_scan_defines_clang_analyzer_and_needs_clang(tmp_path):
    src = tmp_path / "A.cpp"
    (tmp_path / "H.hpp").write_text("int h;\n")
    src.write_text('#ifdef __clang_analyzer__\n#include "H.hpp"\n#endif\n')
    compdb = tmp_path / "compile_commands.json"
    compdb.write_text(json.dumps([{"directory": str(tmp_path), "command": f"c++ -c {src}", "file": str(src)}]))
    failures = []
    ct.included_files(compdb, [src], failures=failures)
    assert failures == [src]  # no clang: the build compiler's list alone is not trusted
    clang = ct._clang_beside("clang-tidy")
    if clang is None:
        pytest.skip("no clang++")
    failures = []
    names = {f.name for f in ct.included_files(compdb, [src], failures=failures, fallback_compiler=clang)}
    assert "H.hpp" in names and failures == []


def test_include_scan_names_a_c_unit_as_c_for_the_clang_fallback(tmp_path):
    clang = ct._clang_beside("clang-tidy")
    if clang is None:
        pytest.skip("no clang++")
    src = tmp_path / "a.c"
    (tmp_path / "h.h").write_text("int h;\n")
    src.write_text('#include "h.h"\n')
    compdb = tmp_path / "compile_commands.json"
    compdb.write_text(
        json.dumps([{"directory": str(tmp_path), "command": f"no-such-cc -std=c99 -c {src}", "file": str(src)}])
    )
    failures, per_unit = [], {}
    names = {
        f.name for f in ct.included_files(compdb, [src], failures=failures, fallback_compiler=clang, per_unit=per_unit)
    }
    assert names == {"a.c", "h.h"} and failures == []
    assert {Path(n).name for n in per_unit[src]} == {"a.c", "h.h"}


def test_header_coverage_lists_headers_read_by_good_units_and_those_left_unread(tmp_path):
    (tmp_path / "Fw/Prm").mkdir(parents=True)
    (tmp_path / "build-fprime-automatic-native").mkdir()
    for name in ("Fw/Prm/A.hpp", "Fw/Prm/B.hpp", "Fw/Prm/C.hpp", "build-fprime-automatic-native/G.hpp"):
        (tmp_path / name).write_text("\n")
    good, bad = tmp_path / "good.cpp", tmp_path / "bad.cpp"
    read_by = {
        good: [str(tmp_path / "Fw/Prm/A.hpp"), str(tmp_path / "build-fprime-automatic-native/G.hpp"), "/usr/x.h"],
        bad: [str(tmp_path / "Fw/Prm/B.hpp")],
    }
    read, unread = ct._header_coverage(tmp_path, tmp_path, read_by, [bad])
    assert read == ["Fw/Prm/A.hpp"] and unread == ["Fw/Prm/B.hpp", "Fw/Prm/C.hpp"]


def test_header_coverage_counts_an_unbuilt_source_as_unread_and_stays_inside_the_module(tmp_path):
    for name in ("Svc/New/New.hpp", "Svc/New/New.cpp", "Svc/New/Built.cpp", "Fw/Types/T.hpp"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("\n")
    unit = tmp_path / "Svc/New/Built.cpp"
    read_by = {unit: [str(unit), str(tmp_path / "Svc/New/New.hpp"), str(tmp_path / "Fw/Types/T.hpp")]}
    read, unread = ct._header_coverage(tmp_path, tmp_path, read_by, [])
    assert read == ["Fw/Types/T.hpp", "Svc/New/Built.cpp", "Svc/New/New.hpp"] and unread == ["Svc/New/New.cpp"]
    # scoped to one module, the scan says nothing about the files of another
    read, unread = ct._header_coverage(tmp_path, tmp_path / "Svc/New", read_by, [])
    assert read == ["Svc/New/Built.cpp", "Svc/New/New.hpp"] and unread == ["Svc/New/New.cpp"]


def test_run_counts_a_compiler_error_printed_with_the_findings_as_a_failed_unit(tmp_path):
    """clang-tidy prints a compiler error on stdout and exits 1, as it does for findings."""
    fake = tmp_path / "clang-tidy"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$@" in *bad.cpp*) echo "/sdk/v1/x.h:27:32: error: unknown type name \'__add_pointer\' '
        '[clang-diagnostic-error]"; exit 1;; esac\n'
        'echo "good.cpp:3:5: warning: printf() is not allowed [fprime-no-printf]"; exit 1\n'
    )
    fake.chmod(0o755)
    (tmp_path / "compile_commands.json").write_text("[]")
    good, bad = tmp_path / "good.cpp", tmp_path / "bad.cpp"
    good.write_text("int main() {}\n")
    bad.write_text("int main() {}\n")
    failed: list = []
    ct.run(
        str(fake),
        tmp_path / "p.so",
        tmp_path / "compile_commands.json",
        [good, bad],
        tmp_path / "log",
        header_filter=".*",
        checks="-*,fprime-*",
        jobs=1,
        failures=failed,
    )
    assert failed == [bad]


def test_own_stdlib_arguments_only_on_macos_and_only_when_installed(tmp_path, monkeypatch):
    tidy = tmp_path / "llvm" / "bin" / "clang-tidy"
    tidy.parent.mkdir(parents=True)
    tidy.write_text("")
    monkeypatch.setattr(ct.sys, "platform", "darwin")
    assert ct._own_stdlib_arguments(str(tidy)) == []
    headers = tmp_path / "llvm" / "include" / "c++" / "v1"
    headers.mkdir(parents=True)
    assert ct._own_stdlib_arguments(str(tidy)) == [
        "--extra-arg-before=-nostdinc++",
        f"--extra-arg-before=-isystem{headers}",
    ]
    monkeypatch.setattr(ct.sys, "platform", "linux")
    assert ct._own_stdlib_arguments(str(tidy)) == []


def test_a_header_no_unit_includes_is_analysed_on_its_own(tmp_path):
    code = "inline long twice(long x) {\n    long a = x + x;\n    return a;\n}\n"
    files = {
        "Mod/A.cpp": "void nothing() {}\n",
        "Mod/Lone.hpp": code,
        "Mod/Needy.hpp": "inline Missing needy(Missing x) {\n    return x;\n}\n",  # not self-contained
        "Mod/test/Helper.hpp": code,
    }
    baseline, _ = _analyze(tmp_path / "a", {"Mod/A.cpp": '#include "Mod/Lone.hpp"\n', "Mod/Lone.hpp": code})
    found, _ = _analyze(tmp_path / "b", files)
    assert baseline and found == baseline  # the same findings as when a unit includes it
    sarif = json.loads((tmp_path / "b" / "work" / "checklist.sarif").read_text())
    properties = sarif["runs"][0]["properties"]
    assert properties["analysedUnits"] == ["Mod/A.cpp"]
    assert "Mod/Lone.hpp" in properties["analysedHeaders"]
    assert properties["unreadHeaders"] == ["Mod/Needy.hpp", "Mod/test/Helper.hpp"]
    assert all(
        "Lone.hpp" in r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        for r in sarif["runs"][0]["results"]
    )
