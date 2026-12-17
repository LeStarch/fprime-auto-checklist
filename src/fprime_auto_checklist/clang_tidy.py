"""clang-tidy backend: the ``fprime-*`` plugin checks as a swap-in for the CodeQL queries.

The native checks live in ``native/`` and are loaded into clang-tidy with
``--load``.  This module locates the tool and the plugin, runs them over the
module's translation units from a ``compile_commands.json``, and converts the
diagnostics into a SARIF document whose ``ruleId`` values are the CodeQL ids
(``cpp/fprime/<rule>``), so the rest of the checklist (scoping, judging, GitHub
code-scanning upload and per-alert dismissal) is unchanged.

Nothing here talks to the network: no downloads, no telemetry, no registry.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .codeql import QUERIES_DIR

TOOL_NAME = "fprime-auto-checklist/clang-tidy"
PLUGIN_BASENAME = "libFprimeTidy.so"
NATIVE_DIR = Path(__file__).resolve().parents[2] / "native"
SOURCE_SUFFIXES = (".cpp", ".cc", ".cxx", ".c")

# Stock CodeQL queries the checklist relies on, mapped to clang-tidy checks.
STOCK_CHECKS: Dict[str, str] = {
    "clang-analyzer-core.uninitialized.Assign": "cpp/uninitialized-local",
    "clang-analyzer-core.uninitialized.Branch": "cpp/uninitialized-local",
    "clang-analyzer-core.uninitialized.CallArgs": "cpp/uninitialized-local",
    "clang-analyzer-core.uninitialized.UndefReturn": "cpp/uninitialized-local",
    "clang-analyzer-core.UndefinedBinaryOperatorResult": "cpp/uninitialized-local",
}
STOCK_RULE_META = {
    "cpp/uninitialized-local": {
        "name": "Potentially uninitialized local variable",
        # CodeQL gives the stock query security-severity 7.8, which the grade pages read as high
        "severity": "error",
        "description": "Reading from a local variable that has not been assigned to will typically yield garbage.",
    }
}

# Suppressions.  clang-tidy drops a diagnostic silently when the source carries a NOLINT
# comment, so the tool hides every NOLINT from clang-tidy (see ``nolint_overlay``) and
# applies the one accepted form itself: ``// NOLINTNEXTLINE(<check>[,<check>]): <reason>``
# on the line directly above the finding.  Suppressed findings stay in the SARIF (with a
# ``suppressions`` entry) and in the checklist notes; any other NOLINT that would cover a
# check the tool runs is reported under SUPPRESSION_RULE.
SUPPRESSION_CHECK = "fprime-suppression-format"
SUPPRESSION_RULE = "cpp/fprime/suppression-format"
SUPPRESSION_RULE_NAME = "Suppression comment is malformed or unused"
_NOLINT_HIDDEN = b"NOL1NT"  # same length as NOLINT: line and column numbers are unchanged
_NOLINT = re.compile(r"NOLINT(?P<kind>NEXTLINE|BEGIN|END)?(?P<args>\((?P<names>[^)]*)\))?(?P<rest>.*)$")
_REASON = re.compile(r"^\s*:\s*(?P<reason>.*?)\s*(?:\*/\s*)?$")
MIN_REASON_CHARS = 10

_DIAG = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):(?P<col>\d+): (?P<level>warning|error): (?P<msg>.*?) \[(?P<checks>[\w.,-]+)\]$"
)
_TAG = re.compile(r"^\s*\*\s*@(?P<tag>[\w.-]+)\s+(?P<value>.*)$", re.M)


class ClangTidyError(RuntimeError):
    """The clang-tidy backend could not run."""


class NoTranslationUnits(ClangTidyError):
    """The build holds no translation unit of the module."""


@dataclass(frozen=True)
class Rule:
    id: str
    check: str
    name: str
    severity: str  # CodeQL @problem.severity: error | warning | recommendation
    description: str


@dataclass(frozen=True)
class Diagnostic:
    check: str
    file: str
    line: int
    column: int
    level: str
    message: str


@dataclass(frozen=True)
class Suppressed:
    """A finding suppressed in source by a valid ``NOLINTNEXTLINE(check): reason``."""

    diagnostic: Diagnostic
    reason: str


def rules(queries_dir: Path = QUERIES_DIR) -> List[Rule]:
    """One Rule per vendored query (from its ``@id``/``@name``/``@problem.severity`` tags) plus the stock ones."""
    out: List[Rule] = []
    for ql in sorted(queries_dir.glob("*.ql")):
        tags = {m.group("tag"): m.group("value").strip() for m in _TAG.finditer(ql.read_text(encoding="utf-8"))}
        rule_id = tags.get("id")
        if not rule_id:
            raise ClangTidyError(f"{ql.name} has no @id tag")
        out.append(
            Rule(
                id=rule_id,
                check="fprime-" + rule_id.rsplit("/", 1)[-1],
                name=tags.get("name", ql.stem),
                severity=tags.get("problem.severity", "warning"),
                description=tags.get("description", ""),
            )
        )
    for rule_id, meta in STOCK_RULE_META.items():
        out.append(Rule(rule_id, "", meta["name"], meta["severity"], meta["description"]))
    return out


def check_to_rule(rule_list: Sequence[Rule]) -> Dict[str, str]:
    mapping = {r.check: r.id for r in rule_list if r.check}
    mapping.update(STOCK_CHECKS)
    return mapping


def checks_argument(rule_list: Sequence[Rule]) -> str:
    """The ``--checks`` value enabling exactly the ported checks."""
    names = sorted({r.check for r in rule_list if r.check} | set(STOCK_CHECKS))
    return "-*," + ",".join(names)


def find_plugin(explicit: Optional[str]) -> Path:
    candidates = [explicit, os.environ.get("FPRIME_TIDY_PLUGIN"), NATIVE_DIR / "build" / PLUGIN_BASENAME]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return Path(cand).resolve()
    raise ClangTidyError(
        "fprime clang-tidy plugin not found; build native/ (see native/CMakeLists.txt) or pass --tidy-plugin"
    )


def find_clang_tidy(explicit: Optional[str], plugin: Optional[Path] = None) -> str:
    """Prefer the clang-tidy the plugin was built against (recorded by the native build)."""
    if explicit:
        if Path(explicit).is_file() or shutil.which(explicit):
            return explicit
        raise ClangTidyError(f"clang-tidy not found at {explicit}")
    env = os.environ.get("CLANG_TIDY")
    if env and (Path(env).is_file() or shutil.which(env)):
        return env
    if plugin is not None:
        recorded = plugin.parent / "clang-tidy-path.txt"
        if recorded.is_file():
            path = recorded.read_text(encoding="utf-8").strip()
            if Path(path).is_file():
                return path
    for name in ("clang-tidy", "clang-tidy-15", "clang-tidy-16", "clang-tidy-17", "clang-tidy-18"):
        found = shutil.which(name)
        if found:
            return found
    raise ClangTidyError("clang-tidy not found; pass --clang-tidy or set $CLANG_TIDY")


def find_compile_commands(project: Path, explicit: Optional[Path]) -> Path:
    """``compile_commands.json`` given explicitly (file or build dir) or from the F Prime native build cache."""
    candidates: List[Path] = []
    if explicit is not None:
        candidates.append(explicit if explicit.name == "compile_commands.json" else explicit / "compile_commands.json")
    else:
        candidates.extend(sorted(project.glob("build-fprime-automatic-native*/compile_commands.json")))
        candidates.append(project / "build" / "compile_commands.json")
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    raise ClangTidyError(
        "compile_commands.json not found; generate the build with -DCMAKE_EXPORT_COMPILE_COMMANDS=ON "
        "(fprime-util generate -DCMAKE_EXPORT_COMPILE_COMMANDS=ON) or pass --compile-commands"
    )


def module_sources(compile_commands: Path, module: Path) -> List[Path]:
    """Translation units of the module (its own files only; autocode in build dirs is excluded)."""
    entries = json.loads(compile_commands.read_text(encoding="utf-8"))
    module = module.resolve()
    sources = set()
    for entry in entries:
        file = Path(entry["file"])
        if not file.is_absolute():
            file = Path(entry.get("directory", ".")) / file
        file = file.resolve()
        if file.suffix not in SOURCE_SUFFIXES:
            continue
        try:
            file.relative_to(module)
        except ValueError:
            continue
        sources.add(file)
    return sorted(sources)


def parse_diagnostics(output: str) -> List[Diagnostic]:
    diags: List[Diagnostic] = []
    for line in output.splitlines():
        m = _DIAG.match(line.rstrip())
        if not m:
            continue
        for check in m.group("checks").split(","):
            diags.append(
                Diagnostic(
                    check=check,
                    file=m.group("file"),
                    line=int(m.group("line")),
                    column=int(m.group("col")),
                    level=m.group("level"),
                    message=m.group("msg"),
                )
            )
    return diags


def run(
    clang_tidy: str,
    plugin: Path,
    compile_commands: Path,
    sources: Sequence[Path],
    log: Path,
    header_filter: str,
    checks: str,
    jobs: Optional[int] = None,
    failures: Optional[List[Path]] = None,
    overlay: Optional[Path] = None,
) -> List[Diagnostic]:
    """Run clang-tidy once per translation unit (in parallel) and collect the diagnostics.

    Translation units clang-tidy could not parse are appended to ``failures`` (their
    findings are lost); the run only raises when no translation unit succeeded.
    """
    if not sources:
        return []
    build_dir = compile_commands.parent
    directories: Dict[Path, Path] = {}
    try:
        for entry in json.loads(compile_commands.read_text(encoding="utf-8")):
            directory = Path(entry.get("directory", "."))
            file = Path(entry["file"])
            directories[(file if file.is_absolute() else directory / file).resolve()] = directory
    except (OSError, ValueError, KeyError, TypeError):
        pass

    own_stdlib = _own_stdlib_arguments(clang_tidy)

    def one(source: Path):
        cmd = [
            clang_tidy,
            f"--load={plugin}",
            "--config={}",  # ignore the project's .clang-tidy (e.g. WarningsAsErrors, other checks)
            f"--checks={checks}",
            f"--header-filter={header_filter}",
            "-p",
            str(build_dir),
            "--quiet",
        ]
        if overlay is not None:
            cmd.append(f"--vfsoverlay={overlay}")
        cmd.extend(own_stdlib)
        cmd.append(str(source))
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return source, cmd, proc

    with ThreadPoolExecutor(max_workers=jobs or os.cpu_count() or 2) as pool:
        results = list(pool.map(one, sources))
    diags: List[Diagnostic] = []
    failed: List[Path] = []
    with log.open("w", encoding="utf-8") as fh:
        for source, cmd, proc in results:
            fh.write("$ " + " ".join(cmd) + f"\n[exit {proc.returncode}]\n{proc.stdout}\n{proc.stderr}\n")
            # A compiler error is printed with the findings, and exits 1 as they do.
            if proc.returncode not in (0, 1) or "error:" in proc.stderr or _COMPILER_ERROR in proc.stdout:
                failed.append(source)
            for d in parse_diagnostics(proc.stdout):
                # clang-tidy prints a path relative to the compile command's directory as given there
                if not Path(d.file).is_absolute():
                    d = replace(d, file=str(directories.get(source, build_dir) / d.file))
                diags.append(d)
        if failed:
            fh.write("failed translation units: " + ", ".join(str(f) for f in failed) + "\n")
    if len(failed) == len(sources):
        raise ClangTidyError(f"clang-tidy failed on every translation unit: see {log}")
    if failures is not None:
        failures.extend(failed)
    return diags


_COMPILER_ERROR = "[clang-diagnostic-error]"


def _own_stdlib_arguments(clang_tidy: str) -> List[str]:
    """On macOS, the arguments that make clang-tidy read the libc++ installed with it.

    The compile commands name the SDK, whose libc++ is written for the compiler of that SDK; an
    older clang-tidy cannot parse it.  The libc++ of its own LLVM, where one is installed, it can.
    """
    if sys.platform != "darwin":
        return []
    resolved = shutil.which(clang_tidy) or clang_tidy
    for path in (Path(os.path.realpath(resolved)), Path(resolved)):
        headers = path.parent.parent / "include" / "c++" / "v1"
        if headers.is_dir():
            return ["--extra-arg-before=-nostdinc++", f"--extra-arg-before=-isystem{headers}"]
    return []


def _module_files(module: Path) -> List[Path]:
    suffixes = SOURCE_SUFFIXES + (".hpp", ".h", ".hh", ".hxx", ".inc", ".ipp", ".tpp")
    return sorted(p for p in module.rglob("*") if p.suffix in suffixes and p.is_file())


def included_files(
    compile_commands: Path,
    sources: Sequence[Path],
    log: Optional[Path] = None,
    failures: Optional[List[Path]] = None,
    fallback_compiler: Optional[str] = None,
    per_unit: Optional[Dict[Path, List[str]]] = None,
) -> List[Path]:
    """Every file the translation units read (``-M`` on each compile command), as the compiler names it.

    Paths are absolute, exactly as the compiler printed them (not normalized, not resolved):
    ``nolint_overlay`` needs the spelling to find both the file and the name clang looks up.
    Each translation unit is scanned with the compile command's own compiler and with
    ``fallback_compiler`` (the clang beside clang-tidy), and the two lists are joined.  A
    translation unit that clang cannot scan, or every one when no clang is found, is
    appended to ``failures``: a NOLINT in one of its headers may have hidden a finding, so
    its result cannot be trusted.
    """
    wanted = {s.resolve() for s in sources}
    found: Dict[str, None] = {}
    notes: List[str] = []
    try:
        entries = json.loads(compile_commands.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        entries = []
    jobs = []
    for entry in entries:
        try:
            directory = Path(entry.get("directory", "."))
            file = Path(entry["file"])
            file = file if file.is_absolute() else directory / file
            if file.resolve() not in wanted:
                continue
            args = list(entry["arguments"]) if "arguments" in entry else shlex.split(entry["command"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        cmd: List[str] = []
        skip = False
        for arg in args:
            if skip:
                skip = False
            elif arg in ("-o", "-MF", "-MT", "-MQ"):
                skip = True
            elif arg in ("-c", "-MD", "-MMD", "-MP") or arg.startswith(("-o", "-MF", "-MT", "-MQ")):
                pass
            else:
                cmd.append(arg)
        jobs.append((file, directory, cmd + ["-M", "-MT", "x", "-w"]))

    def one(job):
        # clang-tidy reads the headers clang selects, which can differ from the ones the compile
        # command's compiler selects (``#ifdef __clang__``), so both are scanned and the lists joined.
        file, directory, cmd = job
        outputs, errors, seen = [], [], ""
        compilers = [cmd[0]] + ([fallback_compiler] if fallback_compiler else [])
        for compiler in compilers:
            # clang-tidy defines __clang_analyzer__; the scan that stands for it must too
            extra = ["-D__clang_analyzer__"] if compiler == fallback_compiler else []
            # the fallback is a C++ driver: a C unit has to be named as C, or its -std=c99 is refused
            lang = ["-x", "c"] if compiler == fallback_compiler and file.suffix == ".c" else []
            try:
                proc = subprocess.run(
                    [compiler] + lang + cmd[1:] + extra, cwd=str(directory), capture_output=True, text=True, check=False
                )
            except OSError as exc:
                errors.append(f"{compiler}: {exc}")
                continue
            if proc.returncode == 0:
                outputs.append(proc.stdout)
                if compiler == fallback_compiler or not fallback_compiler:
                    seen = proc.stdout  # what clang-tidy reads, not what the build compiler alone selects
            else:
                errors.append(f"{compiler}: {proc.stderr}")
        # The scan with clang is the one that matches clang-tidy: without it the result is not trusted.
        trusted = fallback_compiler is not None and not (errors and errors[-1].startswith(f"{fallback_compiler}:"))
        return job, outputs, "\n".join(errors), trusted, seen

    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as pool:
        for (file, directory, cmd), outputs, err, trusted, seen in pool.map(one, jobs):
            found[str(file)] = None
            if not trusted:
                notes.append(f"include scan failed for {file}: {' '.join(cmd)}\n{err}")
                if failures is not None:
                    failures.append(file)
            for out in outputs:
                for name in shlex.split(out.replace("\\\n", " ").split(":", 1)[-1]):
                    found[os.path.join(str(directory), name)] = None
            if per_unit is not None and trusted:
                per_unit[file] = [
                    os.path.join(str(directory), name)
                    for name in shlex.split(seen.replace("\\\n", " ").split(":", 1)[-1])
                ]
    if log is not None and notes:
        with log.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(notes) + "\n")
    return [Path(f) for f in found]


def nolint_overlay(module: Path, work_dir: Path, files: Iterable[Path] = ()) -> Optional[Path]:
    """A clang VFS overlay in which no file carries the text ``NOLINT``.

    clang-tidy honours ``NOLINT`` wherever it appears on a line (a comment in any header,
    a string, part of an identifier).  Each file of the module and of ``files`` (everything
    the translation units include) that contains it is copied with the marker defaced and
    mapped over the original, which is not modified.  The replacement has the same length,
    so locations are unchanged, and is applied to every file, so an identifier containing
    the marker is renamed consistently.  clang-tidy then reports every finding and
    ``apply_suppressions`` decides which stand.  A file is mapped under the name it was
    given and under its resolved path.  Returns None when no file has a NOLINT at all.
    """
    out_dir = work_dir / "nolint-overlay"
    by_dir: Dict[str, Dict[str, dict]] = {}
    copies: Dict[str, str] = {}
    names: Dict[str, None] = {}
    for path in list(_module_files(module)) + list(_module_files(module.resolve())) + list(files):
        names[os.path.join(os.getcwd(), str(path))] = None  # absolute, ".." kept as spelled
    for raw in names:
        # The file is the one the OS reaches through the spelling (symlinks first, then "..");
        # clang looks it up in the overlay under the lexically normalized spelling.
        name = os.path.normpath(raw)
        try:
            real = os.path.realpath(raw)
            if real not in copies:
                data = Path(real).read_bytes()
                if b"NOLINT" not in data:
                    copies[real] = ""
                else:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    copy = out_dir / f"{len(copies)}-{os.path.basename(real)}"
                    copy.write_bytes(data.replace(b"NOLINT", _NOLINT_HIDDEN))
                    copies[real] = str(copy.resolve())
        except OSError:
            continue
        if not copies[real]:
            continue
        for alias in (name, real):
            by_dir.setdefault(os.path.dirname(alias), {})[os.path.basename(alias)] = {
                "name": os.path.basename(alias),
                "type": "file",
                "external-contents": copies[real],
            }
    if not by_dir:
        return None
    overlay = out_dir / "overlay.yaml"
    doc = {
        "version": 0,
        "use-external-names": False,
        "roots": [
            {"name": d, "type": "directory", "contents": [c[k] for k in sorted(c)]} for d, c in sorted(by_dir.items())
        ],
    }
    overlay.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return overlay


def comment_spans(text: str) -> Dict[int, List[Tuple[int, int, str]]]:
    """Per 1-based line, the (start, end, kind) column spans that are comment text.

    ``kind`` is "line" for a ``//`` comment and "block" for ``/* */``.  String, character
    and raw-string literals are skipped, so a ``//`` inside one is not a comment.
    """
    spans: Dict[int, List[Tuple[int, int, str]]] = {}
    i, n, line, bol = 0, len(text), 1, 0

    def add(start: int, end: int, kind: str) -> None:
        nonlocal line, bol
        pos = start
        while True:
            nl = text.find("\n", pos, end)
            stop = end if nl < 0 else nl
            spans.setdefault(line, []).append((pos - bol, stop - bol, kind))
            if nl < 0:
                return
            line, bol, pos = line + 1, nl + 1, nl + 1

    while i < n:
        c = text[i]
        if c == "\n":
            line, bol, i = line + 1, i + 1, i + 1
        elif text.startswith("//", i):
            end = i
            while True:  # a backslash-newline continues a line comment
                nl = text.find("\n", end)
                end = n if nl < 0 else nl
                if nl < 0 or not text[:nl].rstrip(" \t\r").endswith("\\"):
                    break
                end = nl + 1
            add(i, end, "line")
            i = end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = n if end < 0 else end + 2
            add(i, end, "block")
            i = end
        elif (
            c == '"'
            and i
            and text[i - 1] == "R"
            and (i < 2 or not (text[i - 2].isalnum() or text[i - 2] == "_") or text[i - 2] in "uUL8")
        ):
            paren = text.find("(", i)
            close = -1 if paren < 0 else text.find(")" + text[i + 1 : paren] + '"', paren)
            end = n if close < 0 else close + (paren - i) + 1
            line += text.count("\n", i, end)
            if "\n" in text[i:end]:
                bol = text.rfind("\n", i, end) + 1
            i = end
        elif c in "\"'":
            if c == "'" and i and text[i - 1].isalnum() and i + 1 < n and text[i + 1].isalnum():
                k = i
                while k and (text[k - 1].isalnum() or text[k - 1] in "_'."):
                    k -= 1
                if text[k].isdigit():  # digit separator (1'000), not a prefixed literal (L'a')
                    i += 1
                    continue
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                if text[j] == "\\":
                    if text.startswith("\r\n", j + 1):
                        j += 1
                    if j + 1 < n and text[j + 1] == "\n":  # a backslash-newline continues the literal
                        line, bol = line + 1, j + 2
                    j += 2
                else:
                    j += 1
            i = min(j + 1, n) if j < n and text[j] == c else j
        else:
            i += 1
    return spans


def _covers(names: Optional[List[str]], check: str) -> bool:
    """Whether a NOLINT with this check list (None: no list, i.e. everything) would cover ``check``."""
    if names is None:
        return True
    covered = False
    for name in names:
        if name.startswith("-"):
            if fnmatchcase(check, name[1:]):
                covered = False
        elif fnmatchcase(check, name):
            covered = True
    return covered


def apply_suppressions(
    diags: Iterable[Diagnostic],
    module: Path,
    tool_checks: Iterable[str],
    report_unused: bool = True,
) -> Tuple[List[Diagnostic], List[Suppressed], List[Diagnostic]]:
    """Split diagnostics into (standing, suppressed) and list the suppression comments that are wrong.

    A diagnostic is suppressed only by ``NOLINTNEXTLINE(<its exact check name>): <reason>``
    on the line directly above it.  Reported under SUPPRESSION_CHECK (third list):

    * any other NOLINT form (``NOLINT``, ``NOLINTBEGIN``/``END``, no check list, a glob)
      that would cover a check the tool runs: it suppresses nothing;
    * a ``NOLINTNEXTLINE`` naming a tool check without a reason: it suppresses nothing;
    * a valid ``NOLINTNEXTLINE`` with no such finding on the next line (unused), unless
      ``report_unused`` is False (some translation unit failed, so findings are missing).

    NOLINT comments that only concern checks the tool does not run are ignored.
    """
    tool = sorted(set(tool_checks))
    module = module.resolve()
    diags = list(diags)
    # directives[file][line of the comment] = {check: reason}
    directives: Dict[str, Dict[int, Dict[str, str]]] = {}
    issues: List[Diagnostic] = []

    def issue(path: Path, line: int, col: int, text: str) -> None:
        issues.append(Diagnostic(SUPPRESSION_CHECK, str(path), line, col, "warning", text))

    for path in _module_files(module):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "NOLINT" not in text:
            continue
        spans = comment_spans(text)
        for number, line in enumerate(text.split("\n"), start=1):
            for m in re.finditer(r"NOLINT", line):
                # only comment text is a directive: a string or an identifier is not
                span = next((sp for sp in spans.get(number, []) if sp[0] <= m.start() < sp[1]), None)
                if span is None:
                    continue
                d = _NOLINT.match(line[: span[1]], m.start())
                if d is None:
                    continue
                kind = d.group("kind") or ""
                names = (
                    [n.strip() for n in d.group("names").split(",") if n.strip()]
                    if d.group("args") is not None
                    else None
                )
                covered = [c for c in tool if _covers(names, c)]
                if not covered:
                    continue
                col = m.start() + 1
                exact = [n for n in (names or []) if n in tool]
                if span[2] != "line":
                    issue(
                        path,
                        number,
                        col,
                        f"NOLINT{kind} in a block comment is not an accepted suppression for "
                        f"{_some(covered)}; use `// NOLINTNEXTLINE(<check>): <reason>` on the line above the finding.",
                    )
                    continue
                if kind != "NEXTLINE":
                    issue(
                        path,
                        number,
                        col,
                        f"NOLINT{kind} is not an accepted suppression for "
                        f"{_some(covered)}; use `// NOLINTNEXTLINE(<check>): <reason>` on the line above the finding.",
                    )
                    continue
                if names is None or len(exact) != len(covered):
                    issue(
                        path,
                        number,
                        col,
                        "NOLINTNEXTLINE must name each suppressed check exactly "
                        f"(no empty list, no glob); as written it would cover {_some(covered)}.",
                    )
                    continue
                r = _REASON.match(d.group("rest"))
                reason = r.group("reason") if r else ""
                if len(reason) < MIN_REASON_CHARS:
                    issue(
                        path,
                        number,
                        col,
                        f"NOLINTNEXTLINE({', '.join(exact)}) has no reason; "
                        "write `// NOLINTNEXTLINE(<check>): <reason>`.",
                    )
                    continue
                slot = directives.setdefault(str(path), {}).setdefault(number, {})
                for name in exact:
                    slot[name] = reason
                break  # one directive per line

    standing: List[Diagnostic] = []
    suppressed: List[Suppressed] = []
    used: Set[Tuple[str, int, str]] = set()
    for d in diags:
        try:
            key = str(Path(d.file).resolve())
        except OSError:
            key = d.file
        reason = directives.get(key, {}).get(d.line - 1, {}).get(d.check)
        if reason is None:
            standing.append(d)
        else:
            suppressed.append(Suppressed(d, reason))
            used.add((key, d.line - 1, d.check))
    if report_unused:
        for file, lines in sorted(directives.items()):
            for number, checks in sorted(lines.items()):
                for name in sorted(checks):
                    if (file, number, name) not in used:
                        issue(
                            Path(file),
                            number,
                            1,
                            f"Unused suppression: NOLINTNEXTLINE({name}) "
                            f"but {name} reports nothing on the next line; remove it.",
                        )
    return standing, suppressed, issues


def _some(checks: Sequence[str]) -> str:
    return checks[0] if len(checks) == 1 else f"{checks[0]} and {len(checks) - 1} other checks the tool runs"


def _rel(path: Path, project: Path) -> str:
    try:
        return path.resolve().relative_to(project).as_posix()
    except ValueError:
        return path.as_posix()


def _line_hash(path: Path, line: int, rule_id: str) -> str:
    """Content-based fingerprint: stable when unrelated lines are added or removed."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        lines = []
    lo, hi = max(0, line - 3), min(len(lines), line + 2)
    context = "\n".join(re.sub(r"\s+", "", s) for s in lines[lo:hi])
    return hashlib.sha256(f"{rule_id}\n{context}".encode("utf-8")).hexdigest()[:32] + ":1"


_LEVELS = {"error": "error", "warning": "warning", "recommendation": "note"}


def to_sarif(
    diags: Iterable[Diagnostic],
    project: Path,
    rule_list: Sequence[Rule],
    tool_version: str = "",
    tidy_version: str = "",
    failed_sources: Sequence[Path] = (),
    suppressed: Sequence[Suppressed] = (),
    analysed: Optional[Sequence[Path]] = None,
    headers: Optional[Tuple[Sequence[str], Sequence[str]]] = None,
) -> dict:
    """SARIF 2.1.0 with one result per unique diagnostic, CodeQL rule ids and partial fingerprints.

    Repeated header diagnostics (one per translation unit) collapse to a single result.
    Translation units that failed to parse are recorded as invocation notifications.
    Findings suppressed in source are results with a SARIF ``suppressions`` entry
    (``kind: inSource``, the reason as ``justification``); consumers must not count them.
    """
    mapping = check_to_rule(rule_list)
    mapping[SUPPRESSION_CHECK] = SUPPRESSION_RULE
    by_id = {r.id: r for r in rule_list}
    project = project.resolve()
    results: List[dict] = []
    seen = set()
    used_rules = set()
    entries = [(d, None) for d in diags] + [(s.diagnostic, s.reason) for s in suppressed]
    for d, reason in entries:
        rule_id = mapping.get(d.check)
        if rule_id is None:
            continue
        path = Path(d.file)
        try:
            uri = path.resolve().relative_to(project).as_posix()
        except ValueError:
            uri = path.as_posix()
        key = (rule_id, uri, d.line, d.column, d.message, reason)
        if key in seen:
            continue
        seen.add(key)
        used_rules.add(rule_id)
        results.append(
            {
                **({"suppressions": [{"kind": "inSource", "justification": reason}]} if reason is not None else {}),
                "ruleId": rule_id,
                "level": _LEVELS.get(by_id[rule_id].severity, "warning") if rule_id in by_id else "warning",
                "message": {"text": d.message},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": uri, "uriBaseId": "%SRCROOT%"},
                            "region": {"startLine": d.line, "startColumn": d.column},
                        }
                    }
                ],
                "partialFingerprints": {"primaryLocationLineHash": _line_hash(path, d.line, rule_id)},
                "properties": {"clangTidyCheck": d.check},
            }
        )
    results.sort(
        key=lambda r: (
            r["ruleId"],
            r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
            r["locations"][0]["physicalLocation"]["region"]["startLine"],
            r["locations"][0]["physicalLocation"]["region"]["startColumn"],
        )
    )
    rules_json = [
        {
            "id": r.id,
            "name": r.name,
            "shortDescription": {"text": r.name},
            "fullDescription": {"text": r.description or r.name},
            "defaultConfiguration": {"level": _LEVELS.get(r.severity, "warning")},
            "properties": {"clangTidyCheck": r.check or ", ".join(k for k, v in STOCK_CHECKS.items() if v == r.id)},
        }
        for r in rule_list
    ]
    rules_json.append(
        {
            "id": SUPPRESSION_RULE,
            "name": SUPPRESSION_RULE_NAME,
            "shortDescription": {"text": SUPPRESSION_RULE_NAME},
            "fullDescription": {
                "text": "A finding may be suppressed only by `// NOLINTNEXTLINE(<check>): <reason>` on the line "
                "above it; other NOLINT forms, a missing check name or reason, and unused suppressions are reported."
            },
            "defaultConfiguration": {"level": "warning"},
            "properties": {"clangTidyCheck": SUPPRESSION_CHECK},
        }
    )
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": TOOL_NAME,
                        "version": tool_version or "0",
                        "informationUri": "https://github.com/LeStarch/fprime-auto-checklist",
                        "properties": {"clangTidyVersion": tidy_version},
                        "rules": rules_json,
                    }
                },
                "automationDetails": {"id": "fprime-auto-checklist/clang-tidy/"},
                # What was analysed: a directory with no unit here was not looked at, so it has no verdict.
                **(
                    {
                        "properties": {
                            "analysedUnits": sorted({_rel(Path(f), project) for f in analysed}),
                            # Headers a fully analysed unit read, and headers on disk none read: a
                            # directory of headers only has a verdict when all of its headers were read.
                            **(
                                {"analysedHeaders": list(headers[0]), "unreadHeaders": list(headers[1])}
                                if headers
                                else {}
                            ),
                        }
                    }
                    if analysed is not None
                    else {}
                ),
                "invocations": [
                    {
                        "executionSuccessful": True,
                        "toolExecutionNotifications": [
                            {
                                "level": "warning",
                                "descriptor": {"id": "translation-unit-failed"},
                                "properties": {"uri": _rel(Path(f), project)},
                                "message": {
                                    "text": f"{_rel(Path(f), project)} was not analyzed completely (clang-tidy could "
                                    "not parse it, or its included files could not be listed); findings may be missing"
                                },
                            }
                            for f in failed_sources
                        ],
                    }
                ],
                "originalUriBaseIds": {"%SRCROOT%": {"uri": project.as_uri() + "/"}},
                "results": results,
            }
        ],
    }


def tidy_version(clang_tidy: str) -> str:
    try:
        out = subprocess.run([clang_tidy, "--version"], capture_output=True, text=True, check=False).stdout
    except OSError:
        return ""
    m = re.search(r"LLVM version (\S+)", out)
    return m.group(1) if m else out.strip().splitlines()[0] if out.strip() else ""


def _clang_beside(clang_tidy: str) -> Optional[str]:
    """The clang++ that ships with this clang-tidy (same directory, same version suffix), if any."""
    resolved = shutil.which(clang_tidy) or clang_tidy
    for path in (Path(resolved), Path(os.path.realpath(resolved))):
        suffix = path.name[len("clang-tidy") :] if path.name.startswith("clang-tidy") else ""
        for name in (f"clang++{suffix}", "clang++", f"clang{suffix}"):
            if (path.parent / name).exists():
                return str(path.parent / name)
    return shutil.which("clang++")


_COVERED_SUFFIXES = SOURCE_SUFFIXES + (".hpp", ".h", ".hh", ".hxx", ".inc", ".ipp", ".tpp")
_SKIPPED_DIR = re.compile(
    r"(^|/)(build-fprime-[^/]*|build-artifacts|\.[^/]+|[^/]+\.work|fprime-venv|venv|node_modules)(/|$)"
)


def _header_coverage(
    project: Path,
    module: Path,
    read_by: Dict[Path, List[str]],
    failed: Sequence[Path],
    scratch: Optional[Path] = None,
) -> Tuple[List[str], List[str]]:
    """(files under ``module`` a fully analysed unit read, files under it that none read),
    project-relative.  Sources count as well as headers: a source no unit covers (not built
    here) is unread, so its directory is not taken as analysed on the strength of a header."""
    project, module = project.resolve(), module.resolve()
    bad = {Path(f).resolve() for f in failed}
    inside = "" if module == project else _rel(module, project).rstrip("/") + "/"

    scratch = scratch.resolve() if scratch is not None else None

    def kept(path: Path) -> Optional[str]:
        if scratch is not None and scratch in path.resolve().parents:
            return None  # the scan's own overlay copies and stubs are not the module's files
        rel = _rel(path, project)
        if rel.startswith("/") or not rel.startswith(inside) or _SKIPPED_DIR.search(rel):
            return None
        return rel

    read = set()
    for unit, names in read_by.items():
        if unit.resolve() in bad:
            continue
        for name in names:
            if name.endswith(_COVERED_SUFFIXES):
                rel = kept(Path(name).resolve())
                if rel is not None:
                    read.add(rel)
    on_disk = set()
    for top, dirs, files in os.walk(module):
        dirs[:] = [d for d in dirs if not _SKIPPED_DIR.search(d + "/")]
        for name in files:
            if name.endswith(_COVERED_SUFFIXES):
                rel = kept(Path(top) / name)
                if rel is not None:
                    on_disk.add(rel)
    return sorted(read), sorted(on_disk - read)


_HEADER_SUFFIXES = (".hpp", ".h", ".hh", ".hxx")


def _analyze_unread_headers(
    tidy: str,
    plugin: Path,
    compdb: Path,
    project: Path,
    module: Path,
    work_dir: Path,
    header_filter: str,
    checks: str,
    jobs: Optional[int],
    read_by: Dict[Path, List[str]],
    failed: Sequence[Path],
) -> List[Diagnostic]:
    """Analyse on its own each header of ``module`` that no translation unit read.

    A header nothing includes (an interface library, a header only deployments use) is given
    a translation unit that includes it alone, compiled as the nearest unit of the build is.
    One that parses is added to ``read_by`` and its diagnostics are returned.  One that does
    not (it is not self-contained) stays unread: nothing is known about it, as before.
    Headers of tests are left out, as test code is.
    """
    unread = [
        project / rel
        for rel in _header_coverage(project, module, read_by, failed, work_dir)[1]
        if rel.endswith(_HEADER_SUFFIXES) and "/test/" not in "/" + rel
    ]
    try:
        entries = json.loads(compdb.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    donors = []
    for entry in entries:
        try:
            file = Path(entry["file"])
            file = (file if file.is_absolute() else Path(entry.get("directory", ".")) / file).resolve()
            args = list(entry["arguments"]) if "arguments" in entry else shlex.split(entry["command"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if file.suffix in SOURCE_SUFFIXES and file.suffix != ".c" and not _SKIPPED_DIR.search(_rel(file, project)):
            donors.append((file, entry, args))
    if not unread or not donors:
        return []
    out_dir = work_dir / "direct-headers"
    out_dir.mkdir(parents=True, exist_ok=True)
    stubs: Dict[Path, Path] = {}
    added = []
    for index, header in enumerate(unread):
        # The unit that shares the most of the header's path: its include paths and definitions are the likeliest to fit
        donor, entry, args = max(
            donors, key=lambda d: (len(os.path.commonpath([str(d[0]), str(header)])), -len(str(d[0])), str(d[0]))
        )
        stub = out_dir / f"{index}-{header.stem}.cpp"
        stub.write_text(f'#include "{header}"\n', encoding="utf-8")
        command, skip = [], False
        for arg in args:
            if skip:
                skip = False
            elif arg == "-o":
                skip = True
            elif arg.startswith("-o") or Path(arg).name == donor.name:
                pass
            else:
                command.append(arg)
        added.append({"directory": entry.get("directory", "."), "file": str(stub), "arguments": command + [str(stub)]})
        stubs[stub.resolve()] = header
    database = out_dir / "compile_commands.json"
    database.write_text(json.dumps(added), encoding="utf-8")
    units = sorted(stubs)
    scan_failed: List[Path] = []
    run_failed: List[Path] = []
    seen: Dict[Path, List[str]] = {}
    files = included_files(
        database,
        units,
        out_dir / "include-scan.log",
        failures=scan_failed,
        fallback_compiler=_clang_beside(tidy),
        per_unit=seen,
    )
    try:
        diags = run(
            tidy,
            plugin,
            database,
            units,
            out_dir / "clang-tidy.log",
            header_filter=header_filter,
            checks=checks,
            jobs=jobs,
            failures=run_failed,
            overlay=nolint_overlay(module, out_dir, files),
        )
    except ClangTidyError:
        return []
    bad = {f.resolve() for f in scan_failed + run_failed}
    for unit, names in seen.items():
        if unit.resolve() not in bad:
            read_by[unit] = names
    good = {str(header) for stub, header in stubs.items() if stub not in bad}
    # A finding is kept when a header that parsed on its own is where it is; the rest belongs to a failed unit
    reached = {os.path.realpath(n) for unit, names in seen.items() if unit.resolve() not in bad for n in names}
    return [d for d in diags if os.path.realpath(d.file) in reached or d.file in good]


def analyze(
    project: Path,
    module: Path,
    work_dir: Path,
    *,
    clang_tidy: Optional[str] = None,
    plugin: Optional[str] = None,
    compile_commands: Optional[Path] = None,
    jobs: Optional[int] = None,
    tool_version: str = "",
) -> Path:
    """Run the plugin over ``module`` and write ``work_dir/checklist.sarif``; returns its path."""
    plugin_path = find_plugin(plugin)
    tidy = find_clang_tidy(clang_tidy, plugin_path)
    compdb = find_compile_commands(project, compile_commands)
    sources = module_sources(compdb, module)
    if not sources:
        raise NoTranslationUnits(f"no translation units of {module} in {compdb}; build the module first")
    rule_list = rules()
    module_abs = module.resolve()
    header_filter = "^" + re.escape(str(module_abs)) + "/"
    failed: List[Path] = []
    scan_failed: List[Path] = []
    read_by: Dict[Path, List[str]] = {}
    all_diags = run(
        tidy,
        plugin_path,
        compdb,
        sources,
        work_dir / "clang-tidy.log",
        header_filter=header_filter,
        checks=checks_argument(rule_list),
        jobs=jobs,
        failures=failed,
        overlay=nolint_overlay(
            module,
            work_dir,
            included_files(
                compdb,
                sources,
                work_dir / "include-scan.log",
                failures=scan_failed,
                fallback_compiler=_clang_beside(tidy),
                per_unit=read_by,
            ),
        ),
    )
    failed = list(dict.fromkeys(failed + [f for f in scan_failed if f not in failed]))
    all_diags += _analyze_unread_headers(
        tidy,
        plugin_path,
        compdb,
        project,
        module_abs,
        work_dir,
        header_filter,
        checks_argument(rule_list),
        jobs,
        read_by,
        failed,
    )
    diags, suppressed, issues = apply_suppressions(
        all_diags, module_abs, check_to_rule(rule_list), report_unused=not failed
    )
    diags = diags + issues
    if failed:
        print(
            f"clang-tidy: {len(failed)}/{len(sources)} translation units failed to parse "
            f"(see {work_dir / 'clang-tidy.log'})",
            file=sys.stderr,
        )
    sarif = to_sarif(
        diags,
        project,
        rule_list,
        tool_version=tool_version,
        tidy_version=tidy_version(tidy),
        failed_sources=failed,
        suppressed=suppressed,
        analysed=sources,
        headers=_header_coverage(project, module_abs, read_by, failed, work_dir),
    )
    out = work_dir / "checklist.sarif"
    out.write_text(json.dumps(sarif, indent=2), encoding="utf-8")
    return out
