"""Command-line entry point: ``fprime-auto-checklist``."""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import __version__, emit, scan
from . import clang_tidy as ct
from . import codeql as cq
from . import evidence as ev
from . import summary as sm
from .carry import DROPPED, apply_previous, parse_previous, sources_changed
from .checklist import ITEMS, codeql_rule_ids
from .checks import _sources
from .fingerprint import section_fingerprints
from .render import render_json, render_markdown
from .results import BY_REVIEW, BY_TOOL, NO, OVERRIDE, REVIEW, UNCHECKED, CodeqlEvidence, Verdict, judge_all
from .runner import ModuleOutsideProject, RunOptions, _git_head, _relative, run_checks
from .stages import (
    STAGE_ORDER,
    Decision,
    apply_decisions,
    build_queue,
    mark_deferred,
)

EXIT_OK, EXIT_ITEMS_FAILED, EXIT_USAGE, EXIT_CODEQL_UNAVAILABLE = 0, 1, 2, 3
EXIT_DIFFERS = 4  # summary --expect-no-change: a row differs from the published record


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", type=Path, default=Path("."), help="F Prime project checkout root (default: .)")
    parser.add_argument("--module", type=Path, required=True, help="Component directory, e.g. Svc/CmdDispatcher")
    parser.add_argument("--output", "-o", type=Path, default=Path("checklist.md"), help="Markdown checklist to write")
    parser.add_argument(
        "--json-output", type=Path, default=None, help="Also write the machine-readable results (JSON) here"
    )
    parser.add_argument(
        "--work-dir", type=Path, default=None, help="Scratch dir for logs, DB and SARIF (default: <output>.work)"
    )
    parser.add_argument("--owner", default="", help="Component owner for the header")
    parser.add_argument("--contributors", default="", help="Component contributors for the header")
    parser.add_argument("--verbose", "-v", action="store_true", help="Echo the individual check output")
    build = parser.add_argument_group("build-level checks (D6 build, I2, U4, U5, C1)")
    build.add_argument("--build", action="store_true", help="Run fprime-util build/check for the module (slow)")
    build.add_argument(
        "--deployment",
        type=Path,
        action="append",
        default=[],
        help="Deployment dir for the topology build (C1); repeatable",
    )
    build.add_argument(
        "--ci-projects",
        type=Path,
        default=None,
        help="Directory holding checkouts of the external projects in the tool's list of CI-built deployments "
        "(<dir>/<repository name>), read for 5.2 and 5.3; default: $FPRIME_AUTO_CHECKLIST_PROJECTS, else "
        "~/.cache/fprime-auto-checklist/projects. A project with no checkout gives no evidence",
    )
    build.add_argument(
        "--target-platform", action="append", default=[], help="Extra toolchain/platform for I2/C1; repeatable"
    )
    build.add_argument(
        "--evidence",
        type=Path,
        action="append",
        default=None,
        help="CI evidence: a JSON-Lines file written by the 'evidence' commands, or a directory of them "
        "(repeatable).  Decides I2, U1, U4, U5, C1 and C2 from jobs that already ran; the built-in list of "
        "CI-built deployments is then not consulted.  Only records of the commit --sha (default: HEAD) are used",
    )
    build.add_argument(
        "--evidence-complete",
        action="store_true",
        help="Every deployment job of the commit has reported (the run-for-record): a component that no "
        "deployment in --evidence instantiates is then NO for 5.2 instead of UNCHECKED",
    )
    build.add_argument(
        "--evidence-deployment",
        action="append",
        default=[],
        metavar="NAME",
        help="A deployment the run-for-record must have a build record of (repeatable).  When one named "
        "did not report, the 5.2 NO of a component no deployment instantiates says so; 2.17 is NO for an FPP model "
        "no build reported auto-code for",
    )
    build.add_argument("--jobs", "-j", type=int, default=None, help="Parallel build jobs")
    build.add_argument("--coverage-threshold", type=float, default=None, help="Line coverage percent required by U5")
    parser.add_argument(
        "--previous",
        type=Path,
        default=None,
        help="Previous rendering of this checklist: reviewer decisions (YES/NO/N/A) on REVIEW rows are kept, "
        "stamped with the commit they were made at and flagged if the component changed since",
    )
    parser.add_argument(
        "--previous-json",
        type=Path,
        default=None,
        help="(migration, pre-0.2 sidecars) JSON written by the previous run (default: <previous>.json beside it); "
        "identifies the rows the tool had left at REVIEW so older tool decisions are never carried as reviewer "
        "decisions",
    )
    build.add_argument("--artifacts-dir", type=Path, default=None, help="Published unit-test artifacts root (U1)")
    parser.add_argument(
        "--stage",
        choices=STAGE_ORDER,
        default=None,
        help="Development stage this run is for: design (sections 1-2 due), implementation (1-4), closeout (all, "
        "and every tool-decided row is queued for audit). REVIEW rows of later sections are marked deferred and "
        "the rows to decide now are written to the Hand-off section and the JSON 'queue'",
    )
    parser.add_argument(
        "--no-prepare-build",
        action="store_true",
        help="Do not run 'fprime-util generate/build' for the module before the clang-tidy analysis "
        "(by default the tool builds what the analysis needs and scans that build's output for I2)",
    )
    ci = parser.add_argument_group("CI status (C3; needs GITHUB_TOKEN)")
    ci.add_argument("--repo", default=None, help="owner/name (default: origin remote)")
    ci.add_argument("--sha", default=None, help="commit to inspect (default: HEAD)")
    q = parser.add_argument_group("static analysis (CodeQL or its clang-tidy swap-in)")
    q.add_argument(
        "--analyzer",
        choices=("codeql", "clang-tidy"),
        default="codeql",
        help="Engine for the cpp/fprime/* rules: CodeQL (default; license gated, downloads packs) or the "
        "fprime clang-tidy plugin (offline, no license gate)",
    )
    q.add_argument(
        "--skip-codeql",
        "--skip-analysis",
        dest="skip_codeql",
        action="store_true",
        help="Do not run the static analysis; its items are reported UNCHECKED",
    )
    q.add_argument(
        "--clang-tidy", default=None, help="clang-tidy executable (default: $CLANG_TIDY, plugin build, PATH)"
    )
    q.add_argument(
        "--tidy-plugin",
        default=None,
        help="fprime clang-tidy plugin .so (default: $FPRIME_TIDY_PLUGIN or native/build)",
    )
    q.add_argument(
        "--compile-commands",
        type=Path,
        default=None,
        help="compile_commands.json or the build dir holding it (default: build-fprime-automatic-native*/)",
    )
    q.add_argument("--codeql", default=None, help="Path to the CodeQL CLI (default: $CODEQL or PATH)")
    q.add_argument(
        "--codeql-db", type=Path, default=None, help="Existing CodeQL database of the project (skips database creation)"
    )
    q.add_argument(
        "--sarif",
        type=Path,
        default=None,
        help="Existing SARIF from a previous analysis (skips DB creation and analysis)",
    )
    q.add_argument(
        "--build-command", default=None, help='Build command traced by CodeQL (default: "fprime-util build -j<N>")'
    )
    q.add_argument(
        "--codeql-license-ack",
        choices=("open-source", "ghas"),
        default=None,
        help="Attest the CodeQL CLI terms permit this analysis when no OSI license file is found at --project",
    )
    q.add_argument("--codeql-threads", type=int, default=0, help="Threads for the analysis (0 = all cores)")


_CMAKE_COMMAND = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
_CMAKE_HERE = re.compile(r"^\$\{CMAKE_CURRENT_(LIST|SOURCE)_DIR\}/")
#: Commands that build nothing, so they may stand outside the BUILD_TESTING block
_CMAKE_INERT = {"set", "message", "restrict_platforms", "cmake_minimum_required", "include_guard"}
_CMAKE_REGISTRATION = re.compile(r"^(register_fprime_\w+|add_library|add_executable)$")


def _cmake_commands(text: str) -> Optional[List[Tuple[str, List[str]]]]:
    """The commands of a CMakeLists.txt in order as (lower-case name, arguments).

    None for a file this does not read with certainty: a bracket argument or bracket
    comment, an unclosed string or parenthesis, a parenthesis inside the arguments."""
    plain, strings, at = [], [], 0
    while at < len(text):  # comments go, each string becomes a placeholder word
        char = text[at]
        if char == "[" and re.match(r"\[=*\[", text[at:]):
            return None
        if char == "#":
            if re.match(r"#\[=*\[", text[at:]):
                return None
            end = text.find("\n", at)
            at = len(text) if end < 0 else end
        elif char == '"':
            end = at + 1
            while end < len(text) and text[end] != '"':
                end += 2 if text[end] == "\\" else 1
            if end >= len(text):
                return None
            plain.append(f" \x00{len(strings)}\x00 ")
            strings.append(text[at + 1 : end])
            at = end + 1
        else:
            plain.append(char)
            at += 1
    text, commands, at = "".join(plain), [], 0
    while True:
        match = _CMAKE_COMMAND.search(text, at)
        if match is None:
            return commands if "(" not in text[at:] and ")" not in text[at:] else None
        end = text.find(")", match.end())
        if end < 0 or "(" in text[match.end() : end] or ")" in text[at : match.start()]:
            return None
        words = [strings[int(w[1:-1])] if w.startswith("\x00") else w for w in text[match.end() : end].split()]
        commands.append((match.group(1).lower(), words))
        at = end + 1


def test_only_reason(module: Path, project: Path) -> str:
    """Why ``module`` holds no code the static analysis is meant for, or "" when it may hold some.

    The analysis leaves test code out.  A module is test code when every C or C++ file of
    it is under a ``test`` directory of the module, or when its CMakeLists.txt builds
    something only inside ``if(BUILD_TESTING)`` and names there, or in a unit test, every
    file that is not under ``test`` (a header may instead sit beside a source so named).  Anything else
    in the file (a command this does not know, an ``else``, a ``return``, a file no guarded
    command names, a unit test alone) says nothing: the module is not excused.
    """
    try:
        files = [p for p in module.rglob("*") if p.name.endswith(ct._COVERED_SUFFIXES) and p.is_file()]
    except OSError:
        return ""
    if not files:
        return ""
    flight = [p for p in files if "test" not in p.relative_to(module).parts[:-1]]
    if not flight:
        return "every source of the module is test code"
    try:
        commands = _cmake_commands((module / "CMakeLists.txt").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return ""
    if commands is None:
        return ""
    guards: List[bool] = []  # one per open if(): whether it is a plain if(BUILD_TESTING)
    named, registered = set(), False
    for name, words in commands:
        if "BUILD_TESTING" in words and name != "if":
            return ""  # the file sets the switch itself
        if name == "if":
            guards.append(words == ["BUILD_TESTING"])
        elif name == "endif":
            if not guards:
                return ""
            guards.pop()
        elif name == "register_fprime_ut" or (any(guards) and (name == "set" or _CMAKE_REGISTRATION.match(name))):
            registered = registered or (any(guards) and name != "set")
            named |= {
                os.path.normpath(module / _CMAKE_HERE.sub("", word))
                for word in words
                if "$" not in _CMAKE_HERE.sub("", word)
            }
        elif any(guards) or name not in _CMAKE_INERT:
            return ""
    if guards or not registered:
        return ""
    for path in flight:
        beside = [path.with_suffix(suffix) for suffix in ct.SOURCE_SUFFIXES if path.suffix not in ct.SOURCE_SUFFIXES]
        if not any(os.path.normpath(candidate) in named for candidate in [path] + beside):
            return ""
    return "the module is built only for unit tests (BUILD_TESTING)"


def _codeql_phase(
    args: argparse.Namespace, project: Path, module: Path, work_dir: Path, log: io.StringIO
) -> Tuple[CodeqlEvidence, Optional[Path]]:
    """Run (or reuse) the analysis and scope it to ``module``; test-only modules it did not cover are N/A."""
    evidence, sarif = _analysis_phase(args, project, module, work_dir, log)
    if evidence.unbuilt:  # only a module the build holds nothing of: never a missing tool or a failed unit
        evidence.not_applicable = test_only_reason(module, project)
    return evidence, sarif


def _analysis_phase(
    args: argparse.Namespace, project: Path, module: Path, work_dir: Path, log: io.StringIO
) -> Tuple[CodeqlEvidence, Optional[Path]]:
    """Run (or reuse) the CodeQL analysis and scope it to ``module``."""
    if args.skip_codeql:
        return CodeqlEvidence(ran=False, reason="--skip-codeql given"), None
    module_rel = _relative(module, project)
    rules = codeql_rule_ids()
    sarif = args.sarif
    if sarif is None and args.analyzer == "clang-tidy":
        try:
            sarif = ct.analyze(
                project,
                module,
                work_dir,
                clang_tidy=args.clang_tidy,
                plugin=args.tidy_plugin,
                compile_commands=args.compile_commands,
                jobs=args.jobs,
                tool_version=__version__,
            )
        except ct.ClangTidyError as exc:
            log.write(f"clang-tidy: {exc}\n")
            unbuilt = isinstance(exc, ct.NoTranslationUnits)
            return CodeqlEvidence(ran=False, tool="clang-tidy", reason=str(exc), unbuilt=unbuilt), None
        return cq.scope_findings(cq.load_sarif(sarif), module_rel, rules, tool="clang-tidy"), sarif
    if sarif is None:
        decision = cq.license_gate(project, args.codeql_license_ack)
        log.write(f"codeql license gate: {decision.basis}\n")
        if not decision.allowed:
            return CodeqlEvidence(ran=False, reason=decision.basis), None
        try:
            codeql = cq.find_codeql(args.codeql)
            db = args.codeql_db
            if db is None:
                db = work_dir / "codeql-db"
                jobs = args.jobs or os.cpu_count() or 2
                build_command = args.build_command or f"fprime-util build -j{jobs}"
                log.write(f"codeql: creating database with: {build_command}\n")
                cq.create_database(codeql, project, db, build_command, work_dir / "codeql-create.log")
            queries_dir = cq.stage_queries(work_dir)
            cq.install_pack(codeql, queries_dir, work_dir / "codeql-pack-install.log")
            sarif = work_dir / "checklist.sarif"
            cq.analyze(
                codeql, db, sarif, work_dir / "codeql-analyze.log", queries_dir=queries_dir, threads=args.codeql_threads
            )
        except cq.CodeqlError as exc:
            log.write(f"codeql: {exc}\n")
            return CodeqlEvidence(ran=False, reason=str(exc)), None
    tool = "clang-tidy" if args.analyzer == "clang-tidy" else "CodeQL"
    evidence = cq.scope_findings(cq.load_sarif(sarif), module_rel, rules, tool=tool)
    return evidence, sarif


def _prepare_build(
    args: argparse.Namespace, project: Path, module: Path, work_dir: Path, log: io.StringIO
) -> Optional[Path]:
    """Build the module for the clang-tidy analysis (generate the cache when missing, then
    ``fprime-util build`` in the module directory); returns the captured build log.

    This is the one build the checker performs itself: the analysis needs the autocode and a
    ``compile_commands.json``.  Everything else the checklist asks about (unit-test runs,
    coverage, topology builds, hardware) is read from what the development process produced."""
    if args.skip_codeql or args.sarif is not None or args.analyzer != "clang-tidy" or args.no_prepare_build:
        return None
    if shutil.which("fprime-util") is None:
        log.write("prepare-build: fprime-util not on PATH; using the existing build cache if any\n")
        return None
    jobs = ["-j", str(args.jobs)] if args.jobs else []
    try:
        ct.find_compile_commands(project, args.compile_commands)
    except ct.ClangTidyError:
        log.write("prepare-build: no compile_commands.json; running fprime-util generate\n")
        gen = subprocess.run(
            ["fprime-util", "generate", "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON"],
            cwd=project,
            capture_output=True,
            text=True,
        )
        (work_dir / "prepare-generate.log").write_text((gen.stdout or "") + (gen.stderr or ""), encoding="utf-8")
        if gen.returncode != 0:
            log.write(f"prepare-build: fprime-util generate failed (rc {gen.returncode}); see prepare-generate.log\n")
            return None
    build = subprocess.run(["fprime-util", "build", *jobs], cwd=module, capture_output=True, text=True)
    build_log = work_dir / "prepare-build.log"
    build_log.write_text((build.stdout or "") + (build.stderr or ""), encoding="utf-8")
    log.write(f"prepare-build: fprime-util build in {module} rc {build.returncode}; output in {build_log.name}\n")
    return build_log


def _tool_copy(verdicts: List[Verdict]) -> List[Verdict]:
    return [Verdict(v.item, v.status, list(v.notes), v.commit, v.kind) for v in verdicts]


def cmd_run(args: argparse.Namespace) -> int:
    """Run CodeQL and the checks for one module and write the pre-filled checklist.

    Exit codes: 0 no item failed; 1 some item is NO; 2 usage error;
    3 CodeQL was requested but could not run (its items are UNCHECKED).
    """
    project = args.project.resolve()
    module = (args.module if args.module.is_absolute() else project / args.module).resolve()
    if not module.is_dir():
        print(f"error: module directory not found: {module}", file=sys.stderr)
        return EXIT_USAGE
    try:
        module_rel = _relative(module, project)
    except ModuleOutsideProject as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    output: Path = args.output
    work_dir = args.work_dir or output.with_name(output.name + ".work")
    work_dir.mkdir(parents=True, exist_ok=True)
    log = io.StringIO()

    build_log = _prepare_build(args, project, module, work_dir, log)
    codeql_evidence, sarif = _codeql_phase(args, project, module, work_dir, log)
    opts = RunOptions(
        project=project,
        module=module,
        build=args.build,
        build_log=build_log,
        deployments=args.deployment,
        ci_projects=args.ci_projects,
        target_platforms=args.target_platform,
        artifacts_dir=args.artifacts_dir,
        coverage_threshold=args.coverage_threshold,
        sarif=sarif,
        repo=args.repo,
        sha=args.sha,
        jobs=args.jobs,
        ci_evidence=args.evidence is not None,
    )
    records = run_checks(opts, work_dir, log)
    used_evidence: List[ev.Record] = []
    if args.evidence is not None:
        problems: List[str] = []
        found = ev.for_commit(ev.load(args.evidence, problems), args.sha or _git_head(project), problems)
        used_evidence = ev.apply(
            records,
            found,
            module_rel,
            coverage_threshold=args.coverage_threshold,
            is_module=lambda path: _has_checklist(project / path),
            complete=args.evidence_complete,
            expected=args.evidence_deployment,
            tests=bool(_sources.own(module, _sources.test_sources(module))),
            sources=bool(_sources.own(module, _sources.impl_sources(module))),
        )
        log.write(f"evidence: {len(found)} record(s) read, {len(used_evidence)} concern {module_rel}\n")
        for problem in problems:
            log.write(f"evidence: {problem}\n")
    verdicts = judge_all(records, codeql_evidence)
    tool_verdicts = _tool_copy(verdicts)

    commit = args.sha or _git_head(module) or _git_head(project)
    fingerprints = section_fingerprints(module)
    decisions: Dict[str, Decision] = {}
    outcome: Dict[str, str] = {}
    if args.previous is not None:
        previous = parse_previous(args.previous, args.previous_json)
        changed = sources_changed(project, module_rel, previous.commit, commit)
        decisions = dict(previous.decisions)
        outcome = apply_decisions(verdicts, decisions, fingerprints=fingerprints, source=args.previous.name)
        lapsed = [i for i, state in outcome.items() if state == "lapsed"]
        for item_id in lapsed:
            decisions.pop(item_id, None)
        if decisions:
            log.write(
                f"previous checklist {args.previous}: {len(decisions)} recorded decision(s) applied "
                f"({sum(1 for v in outcome.values() if v == 'stale')} stale), {len(lapsed)} audit(s) lapsed {lapsed}\n"
            )
        skipped: list = []
        carried = apply_previous(
            verdicts,
            previous,
            changed=changed,
            skipped=skipped,
            fingerprints=fingerprints,
            project=project,
            module=module,
            current=commit,
        )
        log.write(f"previous checklist {args.previous}: carried {len(carried)} Markdown review decision(s) {carried}\n")
        for item_id in carried:
            row = next(v for v in verdicts if v.item.id == item_id)
            stale = any(n.startswith("STALE") for n in row.notes)
            outcome[item_id] = "stale" if stale else "carried"
        if skipped:
            log.write(
                f"previous checklist: {skipped} are decided but were not review rows of the previous run "
                "(keep the CL-n rule text in Notes, or pass --previous-json); not carried\n"
            )
    for v in verdicts:
        if v.commit is None:
            v.commit = commit
    deferred = mark_deferred(verdicts, args.stage)
    queue = build_queue(verdicts, args.stage, outcome, {}) if args.stage else None
    if queue is not None:
        log.write(f"stage {args.stage}: {len(queue)} row(s) queued for review, {len(deferred)} deferred\n")
    markdown = render_markdown(
        verdicts,
        component=module.name,
        module_rel=module_rel,
        commit=commit,
        codeql=codeql_evidence,
        owner=args.owner,
        contributors=args.contributors,
        strip_prefix=str(project),
        fingerprints=fingerprints,
        stage=args.stage,
        queue=queue,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(markdown, encoding="utf-8")
    for json_output in {work_dir / "checks.json", *([args.json_output] if args.json_output else [])}:
        json_output.parent.mkdir(parents=True, exist_ok=True)
        json_output.write_text(
            render_json(
                verdicts,
                records,
                codeql_evidence,
                tool_verdicts=tool_verdicts,
                decisions=decisions,
                queue=queue,
                module=module_rel,
                component=module.name,
                project=str(project),
                commit=commit,
                fingerprints=fingerprints,
                stage=args.stage,
                **({"evidence": [r.to_json() for r in used_evidence]} if args.evidence is not None else {}),
            ),
            encoding="utf-8",
        )  # evidence only (work dir, or --json-output); the Markdown is the record
    (work_dir / "checks.log").write_text(log.getvalue(), encoding="utf-8")
    if args.verbose:
        sys.stdout.write(log.getvalue())
    counts: Dict[str, int] = {}
    for v in verdicts:
        counts[v.status] = counts.get(v.status, 0) + 1
    print(f"wrote {output}: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    if queue is not None:
        print(f"stage {args.stage}: {len(queue)} row(s) to decide -> " + ", ".join(e.id for e in queue))
    if not args.skip_codeql and not codeql_evidence.ran and not codeql_evidence.not_applicable:
        print(f"{codeql_evidence.tool} did not run: {codeql_evidence.reason}", file=sys.stderr)
        return EXIT_CODEQL_UNAVAILABLE
    return EXIT_ITEMS_FAILED if counts.get(NO) else EXIT_OK


def _load_sidecar(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: cannot read {path}: {exc}") from exc
    if not isinstance(doc, dict) or "items" not in doc:
        raise SystemExit(f"error: {path} is not a checklist JSON written by 'run'")
    return doc


def _verdicts_from_sidecar(doc: dict) -> List[Verdict]:
    """The tool's own verdicts as recorded (before reviewer decisions)."""
    by_id = {str(i["id"]): i for i in doc["items"] if isinstance(i, dict) and "id" in i}
    out = []
    for item in ITEMS:
        raw = by_id.get(item.id)
        if raw is None:
            out.append(Verdict(item, REVIEW, []))
            continue
        out.append(
            Verdict(
                item, str(raw.get("tool_status", raw.get("status"))), list(raw.get("tool_notes", raw.get("notes", [])))
            )
        )
    return out


def _codeql_from_sidecar(doc: dict) -> CodeqlEvidence:
    raw = doc.get("codeql") or {}
    return CodeqlEvidence(
        ran=bool(raw.get("ran")),
        reason=str(raw.get("reason", "")),
        tool=str(raw.get("tool", "CodeQL")),
        rules_run=list(raw.get("rules_run", [])),
        autocode_findings=int(raw.get("autocode_findings", 0) or 0),
    )


def cmd_decide(args: argparse.Namespace) -> int:
    """Record reviewer decisions and re-render the checklist — from the Markdown alone.

    A decision on a row the tool left at REVIEW renders ``<status> @<commit> by review``; a decision on a
    tool-decided row is an override (``overridden by reviewer``, a note is required) — the Markdown table is
    rewritten by the tool, never hand-edited.  Exit codes: 0 ok; 2 usage error.
    """
    from .carry import parse_document

    checklist: Path = args.checklist
    if not checklist.is_file():
        print(f"error: no checklist {checklist}; run the checklist first", file=sys.stderr)
        return EXIT_USAGE
    doc = parse_document(checklist)
    requested: List[dict] = []
    if args.from_file is not None:
        try:
            batch = json.loads(args.from_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"error: cannot read {args.from_file}: {exc}", file=sys.stderr)
            return EXIT_USAGE
        if isinstance(batch, dict):
            batch = batch.get("decisions", [])
        requested.extend(d for d in batch if isinstance(d, dict))
    if args.item:
        if not args.status:
            print("error: --status is required with --item", file=sys.stderr)
            return EXIT_USAGE
        requested.append({"id": args.item, "status": args.status, "notes": list(args.note or [])})
    if not requested:
        print("error: nothing to decide (give --item/--status or --from)", file=sys.stderr)
        return EXIT_USAGE

    by_id = {v.item.id: v for v in doc.verdicts}
    stage = args.stage or doc.stage
    for req in requested:
        item_id = str(req.get("id", ""))
        row = by_id.get(item_id)
        if row is None:
            print(f"error: unknown checklist item {item_id!r}", file=sys.stderr)
            return EXIT_USAGE
        status = str(req.get("status", "")).strip().upper()
        status = "N/A" if status in ("NA", "N-A") else status
        override = row.status != REVIEW and row.kind != BY_REVIEW
        allowed = ("YES", "NO", "N/A", "UNCHECKED") if override and row.status == UNCHECKED else ("YES", "NO", "N/A")
        if status not in allowed:
            print(
                f"error: {item_id}: status must be one of {', '.join(allowed)} (got {req.get('status')!r})",
                file=sys.stderr,
            )
            return EXIT_USAGE
        raw_notes = req.get("notes") or []
        raw_notes = [raw_notes] if isinstance(raw_notes, str) else raw_notes
        notes = [str(n) for n in raw_notes if str(n).strip()]
        if override and row.kind == BY_TOOL and status == row.status:
            print(f"error: {item_id}: the tool already decided {status}; nothing to override", file=sys.stderr)
            return EXIT_USAGE
        if not notes and (status != "YES" or override):
            print(
                f"error: {item_id}: a note is required for {status}" + (" (override)" if override else ""),
                file=sys.stderr,
            )
            return EXIT_USAGE
        if override:
            kept = [n for n in row.notes if not n.startswith(("STALE", DROPPED))] if row.kind == BY_TOOL else []
            row.notes = kept + notes
            row.kind = OVERRIDE
        else:
            row.notes = [] if status == "YES" else notes
            row.kind = BY_REVIEW
        row.status = status
        row.commit = doc.commit
    queue = build_queue(doc.verdicts, stage, {}, {}) if stage else None
    markdown = render_markdown(
        doc.verdicts,
        component=doc.component,
        module_rel=doc.module_rel,
        commit=doc.commit,
        codeql=CodeqlEvidence(ran=False, reason="not re-run by decide"),
        owner=doc.owner,
        contributors=doc.contributors,
        fingerprints=doc.fingerprints or None,
        stage=stage,
        queue=queue,
        codeql_line=doc.codeql_line,
    )
    checklist.write_text(markdown, encoding="utf-8")
    ids = ", ".join(str(r.get("id")) for r in requested)
    remaining = f"; {len(queue)} row(s) still queued" if queue is not None else ""
    print(f"recorded {len(requested)} decision(s) ({ids}) in {checklist}{remaining}")
    return EXIT_OK


def cmd_items(_args: argparse.Namespace) -> int:
    """Print every checklist item with the evidence that decides it."""
    print("| # | Item | Evidence |")
    print("|---|------|----------|")
    for item in ITEMS:
        evidence = ", ".join(f"{e.kind}:{e.ref}" for e in item.evidence)
        print(f"| {item.id} | {item.text} | {evidence} |")
    return 0


def cmd_license_check(args: argparse.Namespace) -> int:
    """Report whether the CodeQL CLI terms permit analysing ``--project``."""
    decision = cq.license_gate(args.project.resolve(), args.codeql_license_ack)
    print(("ALLOWED: " if decision.allowed else "REFUSED: ") + decision.basis)
    return 0 if decision.allowed else 1


def _source_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", "-o", type=Path, required=True, help="JSON-Lines evidence file to append to")
    parser.add_argument(
        "--sha", default=os.environ.get("GITHUB_SHA", ""), help="Commit the job ran (default: $GITHUB_SHA)"
    )
    parser.add_argument("--job-name", default=None, help="Job name to record (default: $GITHUB_JOB)")


def _status(value: str) -> str:
    """``pass``/``fail``, or a GitHub job/step result (``success`` passes; ``failure``, ``cancelled``
    and ``skipped`` fail).  Any other word is refused: a typo must not read as a result."""
    word = value.strip().lower()
    if word in ("pass", "success"):
        return "pass"
    if word in ("fail", "failure", "cancelled", "skipped", "timed_out"):
        return "fail"
    raise emit.EmitError(f"--status {value!r} is not pass, fail, or a GitHub step outcome")


def _dependency_records(*args, **kwargs) -> List[ev.Record]:
    """The dependency records, or none: their failure must not lose the job's other records."""
    try:
        return emit.dependency_records(*args, **kwargs)
    except Exception as error:  # noqa: BLE001
        print(f"evidence: no dependency records: {error!r}", file=sys.stderr)
        return []


def _registers_module(directory: Path) -> bool:
    """Whether ``directory`` is an F Prime module of its own (its CMakeLists.txt registers one)."""
    try:
        text = (directory / "CMakeLists.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return re.search(r"\bregister_fprime_(module|library|deployment|executable|config)\s*\(", text) is not None


def _has_checklist(directory: Path) -> bool:
    """Whether ``directory`` is a module with a checklist of its own, as the publisher lists
    them: its CMakeLists.txt registers a module or library and it owns C or C++ sources.  One
    that only registers an FPP model or a configuration is part of the module above."""
    try:
        text = (directory / "CMakeLists.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if re.search(r"^\s*register_fprime_(module|library)\s*\(", text, re.MULTILINE) is None:
        return False
    files = [p for p in directory.rglob("*") if p.suffix.lower() in _CPP_SUFFIXES and p.is_file()]
    return bool(_sources.own(directory, files))


_CPP_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"}


def cmd_evidence(args: argparse.Namespace) -> int:
    """Write CI evidence records for what the calling job produced.  Exit codes: 0 ok; 2 not readable."""
    project = args.project.resolve()
    source = ev.github_source()
    if args.job_name:
        source["job"] = args.job_name
    sha = ev.full_sha(args.sha or _git_head(project))
    try:
        if not sha:
            raise emit.EmitError("the commit is not known: pass --sha with the full commit id the job ran")
        if args.what in ("build", "autocode", "deployment", "hardware") and not args.status:
            raise emit.EmitError("--status is required: pass the outcome of the step being recorded")
        if args.what == "hardware" and not args.platform:
            raise emit.EmitError("--platform is required for a hardware run")
        if args.what == "build":
            records = emit.build_records(project, args.build_cache.resolve(), _status(args.status), sha, source)
            records += emit.autocode_records(project, args.build_cache.resolve(), _status(args.status), sha, source)
            if _status(args.status) == "pass":  # the cache of a failed build does not say what is linked
                records += _dependency_records(project, args.build_cache.resolve(), sha, source)
        elif args.what == "autocode":
            records = emit.autocode_records(project, args.build_cache.resolve(), _status(args.status), sha, source)
        elif args.what == "unit-tests":
            records = emit.unit_test_records(project, args.build_cache.resolve(), args.junit, sha, source)
            records += _dependency_records(project, args.build_cache.resolve(), sha, source, unit_tests=True)
        elif args.what == "coverage":
            records = emit.coverage_records(project, sha, source, args.subdirectory)
        elif args.what == "deployment":
            root = (args.root or args.project).resolve()
            files = [(f if f.is_absolute() else root / f) for f in args.topology_file]
            read = emit._deployment_model(project, root, files, args.topology)
            modules = emit.deployment_modules(project, root, files, args.topology, read)
            records = [emit.deployment_record(args.name, modules, _status(args.status), sha, source, args.platform)]
            imports = emit.deployment_imports(project, root, files, args.topology, read)
            records += emit.imported_autocode_records(args.name, imports, _status(args.status), sha, source)
        else:
            records = [emit.hardware_record(args.name, _status(args.status), sha, source, args.platform)]
    except emit.EmitError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    count = ev.write(records, args.output)
    print(f"wrote {count} {args.what} evidence record(s) to {args.output}")
    return EXIT_OK


def cmd_scan(args: argparse.Namespace) -> int:
    """Run the clang-tidy plugin over the whole project and write one SARIF file, optionally with
    another engine's findings for named rules fed in.  Exit codes: 0 ok; 3 the scan could not run."""
    project = args.project.resolve()
    work_dir = args.work_dir or args.output.with_name(args.output.name + ".work")
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        sarif_path = ct.analyze(
            project,
            project,
            work_dir,
            clang_tidy=args.clang_tidy,
            plugin=args.tidy_plugin,
            compile_commands=args.compile_commands,
            jobs=args.jobs,
            tool_version=__version__,
        )
    except ct.ClangTidyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_CODEQL_UNAVAILABLE
    sarif = json.loads(sarif_path.read_text(encoding="utf-8"))
    counts = _feed_in(sarif, args.feed_sarif, args.feed_rule)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(sarif, indent=2), encoding="utf-8")
    report = scan.markdown(sarif, counts)
    if args.markdown is not None:
        args.markdown.write_text(report, encoding="utf-8")
    failed = scan.failed_units(sarif)
    print(
        f"wrote {args.output}: {sum(len(r.get('results') or []) for r in sarif['runs'])} result(s), "
        f"{len(failed)} translation unit(s) not analysed"
    )
    return EXIT_OK


def _feed_in(sarif: dict, files: Optional[List[Path]], rules: Optional[List[str]]) -> Dict[str, Dict[str, int]]:
    wanted = [r for entry in rules or [] for r in entry.replace(",", " ").split()]
    counts: Dict[str, Dict[str, int]] = {}
    if not wanted:
        return counts
    for path in files or []:
        paths = sorted(path.rglob("*.sarif")) if path.is_dir() else [path]
        for file in paths:
            try:
                merged = scan.merge(sarif, cq.load_sarif(file), wanted)
            except (OSError, ValueError, cq.CodeqlError) as exc:
                print(f"warning: {file} not fed in: {str(exc)[:200]}", file=sys.stderr)
                continue
            for rule, c in merged.items():
                total = counts.setdefault(rule, {scan.BOTH: 0, scan.BASE_ONLY: 0, scan.EXTRA_ONLY: 0})
                total[scan.BOTH] += c[scan.BOTH]
                total[scan.EXTRA_ONLY] += c[scan.EXTRA_ONLY]
                total[scan.BASE_ONLY] = c[scan.BASE_ONLY]
    return counts


def cmd_merge_sarif(args: argparse.Namespace) -> int:
    """Feed another engine's findings for named rules into a scan's SARIF file."""
    sarif = cq.load_sarif(args.sarif)
    counts = _feed_in(sarif, args.feed_sarif, args.feed_rule)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(sarif, indent=2), encoding="utf-8")
    if args.markdown is not None:
        args.markdown.write_text(scan.markdown(sarif, counts), encoding="utf-8")
    print(
        f"wrote {args.output}: "
        + (", ".join(f"{r} +{c[scan.EXTRA_ONLY]}" for r, c in counts.items()) or "nothing fed in")
    )
    return EXIT_OK


def cmd_union_sarif(args: argparse.Namespace) -> int:
    """Join the scans of one checkout made on several platforms.  Exit codes: 0 ok; 2 a file is not usable."""
    try:
        joined = scan.union([cq.load_sarif(path) for path in args.sarif])
    except (OSError, ValueError, TypeError, AttributeError, cq.CodeqlError) as exc:
        # No partial union: a scan left out would read as a platform with nothing to report.
        print(f"error: {str(exc)[:200]}", file=sys.stderr)
        return EXIT_USAGE
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(joined, indent=2), encoding="utf-8")
    results = sum(len(run.get("results") or []) for run in joined["runs"])
    print(f"wrote {args.output}: {len(args.sarif)} scan(s), {results} result(s)")
    return EXIT_OK


def cmd_summary(args: argparse.Namespace) -> int:
    """Write the pull-request summary of the checklists.  Reads data only.  Exit codes: 0 ok; 2 no
    checklists; 4 a row differs from the baseline (with --expect-no-change)."""
    current = sm.load_documents(args.checklists)
    if not current:
        print(f"error: no checklist JSON under {args.checklists}", file=sys.stderr)
        return EXIT_USAGE
    problems: List[str] = []
    found = ev.load(args.evidence or [], problems)
    changed: List[str] = []
    if args.changed_files is not None:
        try:
            changed = [line for line in args.changed_files.read_text(encoding="utf-8").splitlines() if line.strip()]
        except OSError as exc:
            problems.append(f"changed files not read: {exc}")
    sarif = None
    if args.sarif is not None:
        try:
            sarif = scan.well_formed(cq.load_sarif(args.sarif))
        except (OSError, ValueError, cq.CodeqlError) as exc:
            problems.append(f"static analysis results not read: {str(exc)[:200]}")
    text, facts = sm.build(
        current,
        sm.load_documents(args.baseline),
        found,
        changed,
        sarif=sarif,
        baseline_root=args.baseline,
        coverage_drop=args.coverage_drop,
        coverage_threshold=args.coverage_threshold,
        base_ref=args.base_ref,
        sha=ev.full_sha(args.sha),
        problems=problems,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8")
    if args.json_output is not None:
        args.json_output.write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    print(
        f"wrote {args.output}: {len(facts['changed_rows'])} changed row(s), {len(facts['no_rows'])} NO row(s), "
        f"{len(facts['coverage_drops'])} coverage drop(s)"
    )
    # Rows that differ from the record where the changed files cannot reach: the record and this
    # summary judged the same commit's evidence differently, or the record is of another commit.
    unrelated = facts["unrelated_rows"]
    for row in unrelated[:50]:
        print(
            f"::warning::checklist row {row['id']} of {row['module']} is {row['now']} here and {row['was']} in the "
            "published record, and the changed files do not reach it"
        )
    if args.expect_no_change and not (args.baseline and args.baseline.is_dir()):
        print("error: --expect-no-change needs the --baseline to compare with", file=sys.stderr)
        return EXIT_USAGE
    if args.expect_no_change and (unrelated or facts["changed_rows"]):
        print(
            f"error: {len(unrelated) + len(facts['changed_rows'])} row(s) differ from the published record",
            file=sys.stderr,
        )
        return EXIT_DIFFERS
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fprime-auto-checklist", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="Run CodeQL + checks for a module and write the pre-filled checklist")
    _add_run_arguments(run)
    run.set_defaults(func=cmd_run)
    decide = sub.add_parser(
        "decide",
        help="Record a reviewer decision (REVIEW row) or an audit of a tool-decided row and re-render the checklist",
    )
    decide.add_argument("--checklist", type=Path, required=True, help="Markdown checklist written by 'run'")
    decide.add_argument("--json", type=Path, default=None, help="Its JSON sidecar (default: <checklist>.json)")
    decide.add_argument("--item", default=None, help="Checklist item id, e.g. 1.4")
    decide.add_argument("--status", default=None, help="YES, NO or N/A")
    decide.add_argument("--note", action="append", default=None, help="Justification (repeatable; required unless YES)")
    decide.add_argument(
        "--audit",
        action="store_true",
        help="Treat as an audit of the tool's verdict (implied when the row is not a REVIEW row)",
    )
    decide.add_argument("--stage", choices=STAGE_ORDER, default=None, help="Stage to record (default: the run's)")
    decide.add_argument(
        "--from",
        dest="from_file",
        type=Path,
        default=None,
        help='JSON list of {"id","status","notes",["audit"]} to record in one go',
    )
    decide.set_defaults(func=cmd_decide)
    items = sub.add_parser("items", help="Print the checklist items and the evidence that decides each")
    items.set_defaults(func=cmd_items)
    evidence = sub.add_parser("evidence", help="Write CI evidence records for what the calling job produced")
    kinds = evidence.add_subparsers(dest="what", required=True)
    for name, text in (
        ("build", "a build: every directory compiled with -Werror (I2), and its generated auto-code (D6)"),
        ("autocode", "a build of another project (a deployment, a test project): its generated auto-code only (D6)"),
        ("unit-tests", "a unit-test run: results and the leak check per module (U1, U4)"),
        ("coverage", "the <module>/coverage/summary.json files of a coverage run (U5)"),
        ("deployment", "a deployment build: every component the topology instantiates (C1)"),
        ("hardware", "a run of a deployment on hardware (C2)"),
    ):
        kind = kinds.add_parser(name, help=text)
        kind.add_argument("--project", type=Path, default=Path("."), help="F Prime checkout (default: .)")
        _source_arguments(kind)
        if name in ("build", "autocode", "unit-tests"):
            kind.add_argument("--build-cache", type=Path, required=True, help="The build cache the job built")
        if name == "unit-tests":
            kind.add_argument("--junit", type=Path, required=True, help="Report written by ctest --output-junit")
        if name == "coverage":
            kind.add_argument("--subdirectory", default="coverage")
        if name in ("deployment", "hardware"):
            kind.add_argument("--name", required=True, help="Deployment name; joins hardware runs to builds")
            kind.add_argument("--platform", default="", help="Platform built for / run on")
        if name == "deployment":
            kind.add_argument(
                "--root", type=Path, default=None, help="Project holding the topology (default: --project)"
            )
            kind.add_argument("--topology", required=True, help="Qualified topology name, e.g. Ref.Ref")
            kind.add_argument("--topology-file", type=Path, action="append", default=[], help="File defining it")
        if name != "coverage" and name != "unit-tests":
            kind.add_argument("--status", default="", help="pass/fail, or a GitHub step outcome (required)")
        kind.set_defaults(func=cmd_evidence)

    def feed(parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--feed-sarif",
            type=Path,
            action="append",
            default=None,
            help="SARIF file (or directory of them) of another engine, e.g. CodeQL; repeatable",
        )
        parser.add_argument(
            "--feed-rule",
            action="append",
            default=None,
            help="Rule id whose findings are taken from --feed-sarif as well; repeatable",
        )
        parser.add_argument("--markdown", type=Path, default=None, help="Write a short report here")

    scan_p = sub.add_parser("scan", help="Run the clang-tidy plugin over the whole project and write one SARIF file")
    scan_p.add_argument("--project", type=Path, default=Path("."))
    scan_p.add_argument("--output", "-o", type=Path, default=Path("checklist.sarif"))
    scan_p.add_argument("--work-dir", type=Path, default=None)
    scan_p.add_argument("--clang-tidy", default=None)
    scan_p.add_argument("--tidy-plugin", default=None)
    scan_p.add_argument("--compile-commands", type=Path, default=None)
    scan_p.add_argument("--jobs", "-j", type=int, default=None)
    feed(scan_p)
    scan_p.set_defaults(func=cmd_scan)
    merge = sub.add_parser("merge-sarif", help="Feed another engine's findings for named rules into a scan's SARIF")
    merge.add_argument("--sarif", type=Path, required=True)
    merge.add_argument("--output", "-o", type=Path, required=True)
    feed(merge)
    merge.set_defaults(func=cmd_merge_sarif)
    union = sub.add_parser("union-sarif", help="Join the scans of one checkout made on several platforms")
    union.add_argument("--sarif", type=Path, action="append", required=True, help="A scan's SARIF file; repeat")
    union.add_argument("--output", "-o", type=Path, required=True)
    union.set_defaults(func=cmd_union_sarif)
    summ = sub.add_parser("summary", help="Write the pull-request summary of the checklists from recorded data")
    summ.add_argument("--checklists", type=Path, required=True, help="Directory of checklist JSON written by 'run'")
    summ.add_argument("--baseline", type=Path, default=None, help="Checkout of the published record of the base branch")
    summ.add_argument("--evidence", type=Path, action="append", default=None)
    summ.add_argument("--sarif", type=Path, default=None, help="Whole-project scan results")
    summ.add_argument(
        "--changed-files", type=Path, default=None, help="File listing the paths the pull request changes"
    )
    summ.add_argument(
        "--sha", default=None, help="Commit of a checklist that does not record its own; evidence must be of it"
    )
    summ.add_argument("--base-ref", default="")
    summ.add_argument("--coverage-drop", type=float, default=1.0, help="Report drops larger than this many points")
    summ.add_argument("--coverage-threshold", type=float, default=None)
    summ.add_argument(
        "--expect-no-change",
        action="store_true",
        help="Exit 4 if the summary would list a row as changed from --baseline in any module (a YES "
        "that is no longer one, a NO that is now YES): the check that the record of a commit and the "
        "pull-request summary of the same commit's evidence decide the rows alike",
    )
    summ.add_argument("--output", "-o", type=Path, required=True)
    summ.add_argument("--json-output", type=Path, default=None)
    summ.set_defaults(func=cmd_summary)
    lic = sub.add_parser("license-check", help="Report whether the CodeQL CLI terms permit analysing --project")
    lic.add_argument("--project", type=Path, default=Path("."))
    lic.add_argument("--codeql-license-ack", choices=("open-source", "ghas"), default=None)
    lic.set_defaults(func=cmd_license_check)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
