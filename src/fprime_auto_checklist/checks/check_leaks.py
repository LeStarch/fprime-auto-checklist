#!/usr/bin/env python3
"""U4 -- Memory leak check passes.

Runs the component's unit tests with ``fprime-util check`` from the module
directory, so the tests that run, their names and their working directories
are the ones CMake registered with CTest (``register_fprime_ut``), and looks
for leaks the sanitizer reports.  F Prime native unit-test builds are
AddressSanitizer builds; LeakSanitizer is switched on through the environment
(``ASAN_OPTIONS=detect_leaks=1``) and a leaking test exits with a code of its
own.  The result separates three outcomes: a leak or memory error (fail), a
unit test that fails without one (fail, reported as a test failure), and a
run that could not have detected a leak -- no test ran, or a test executable
is not a sanitizer build -- which is skipped (not checked), never passed.
"""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

from ._report import finish, make_parser

_SANITIZER_RE = re.compile(r"(ERROR: (?:Leak|Address)Sanitizer: [^\n]*|SUMMARY: (?:Leak|Address)Sanitizer: [^\n]*)")
_LSAN_EXIT = "23"
# CTest result line: "1/2 Test #7: Svc_FileWorker_ut_exe .....   Passed   0.42 sec" / "***Failed" / "***Exception: ..."
_RESULT_RE = re.compile(r"^\s*\d+/\d+\s+Test\s+#(\d+):\s+(\S+)\s+\.+\s*(.*?)\s+[\d.]+\s+sec", re.MULTILINE)


def is_asan_instrumented(exe: Path) -> bool:
    try:
        return b"__asan_init" in exe.read_bytes()
    except OSError:
        return False


def project_root(module: Path) -> Optional[Path]:
    """Nearest ancestor holding ``settings.ini`` or a ``build-fprime-*`` cache."""
    for parent in [module.resolve()] + list(module.resolve().parents):
        if (parent / "settings.ini").is_file() or any(parent.glob("build-fprime-*")):
            return parent
    return None


def test_executables(module: Path, name: str) -> List[Path]:
    """The executable(s) built for the CTest test ``name`` (CTest names the test after its target)."""
    root = project_root(module)
    return sorted(root.glob(f"build-fprime-*-ut/bin/*/{name}")) if root is not None else []


def leaks_in(output: str) -> List[str]:
    return sorted(set(_SANITIZER_RE.findall(output)))


def ctest_results(output: str) -> Dict[str, dict]:
    """Per test of a CTest run: its result word(s) and the output CTest echoed for it (``N: ...`` lines)."""
    results = {}
    for number, name, result in _RESULT_RE.findall(output):
        lines = re.findall(rf"^{number}: (.*)$", output, re.MULTILINE)
        results[name] = {"passed": result.strip() == "Passed", "result": result.strip(), "output": "\n".join(lines)}
    return results


def leak_environment(base=None) -> dict:
    """The environment with leak detection forced on.

    The sanitizer runtime takes the last setting of an option, and LSAN_OPTIONS after
    ASAN_OPTIONS, so the forced settings go last in both: an inherited ``detect_leaks=0`` or
    ``exitcode=0`` cannot switch the check off.
    """
    env = dict(os.environ if base is None else base)
    # log_path=stderr: an inherited log_path would send the leak report to a file, and the
    # failing test would read as a test failure, not a leak.
    forced = "detect_leaks=1:leak_check_at_exit=1:log_path=stderr:exitcode=" + _LSAN_EXIT
    for name in ("ASAN_OPTIONS", "LSAN_OPTIONS"):
        env[name] = ":".join(part for part in (_without(env.get(name, ""), _DROPPED), forced) if part)
    return env


# Inherited options that hide a leak: a suppression file may hold ``leak:*``, and an included
# options file may hold anything.
_DROPPED = ("suppressions", "print_suppressions", "include", "include_if_exists", "log_path")


def _without(options: str, names) -> str:
    """Sanitizer option string ``options`` with every setting of ``names`` removed.

    The runtime separates settings by ``:``, ``,`` or white space and lets a value be quoted
    (``suppressions='a file'``), so the string is split with those rules, not on ``:`` alone.
    A string that cannot be split that way (an open quote) is dropped whole.  A word with no
    ``=`` is dropped: the runtime stops on it (exit 23) before any test runs, with no report.
    """
    kept, position = [], 0
    setting = re.compile(r"""[\s:,]*([^\s:,='"]+)(?:=('[^']*'|"[^"]*"|[^\s:,'"]*))?""")
    while position < len(options):
        match = setting.match(options, position)
        if not match or match.end() == position:
            if options[position:].strip(" \t\r\n:,"):
                return ""
            break
        position = match.end()
        if match.group(1) not in names and match.group(2) is not None:
            kept.append(match.group(0).lstrip(" \t\r\n:,"))
    return ":".join(kept)


def judge(module: Path, returncode: int, output: str):
    """(failures, skipped_reason, detail) for one ``fprime-util check`` run."""
    results = ctest_results(output)
    if not results:
        if returncode != 0:
            return [f"'fprime-util check' failed before any unit test ran:\n{output[-4000:]}"], None, ""
        return [], "'fprime-util check' ran no unit test for the module, so no leak check was made", ""
    failures = []
    for name, result in results.items():
        leaks = leaks_in(result["output"])
        failures.extend(f"{name}: {leak}" for leak in leaks)
        if not result["passed"] and not leaks:
            failures.append(
                f"{name}: unit test failure, not a leak ({result['result'].strip('*')}); no leak or memory error "
                f"was reported, and the leak check is not complete until the test passes:\n{result['output'][-4000:]}"
            )
    if not failures and returncode != 0:
        failures.append(f"'fprime-util check' exited {returncode} with every unit test passing:\n{output[-4000:]}")
    if failures:
        return failures, None, ""
    unproven = [
        name
        for name in results
        # Every build cache holding the test must be instrumented: which one ran is not known.
        if not (exes := test_executables(module, name)) or not all(is_asan_instrumented(exe) for exe in exes)
    ]
    if unproven:
        return (
            [],
            (
                f"{', '.join(sorted(unproven))}: not found as an AddressSanitizer build in the unit-test build cache, "
                "so the run could not detect a leak (generate the unit-test build with ENABLE_SANITIZER_ADDRESS=ON)"
            ),
            "",
        )
    names = ", ".join(sorted(results))
    return [], None, f"{len(results)} CTest unit test(s) clean under LeakSanitizer via 'fprime-util check': {names}"


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    parser.add_argument("--jobs", type=int, default=None, help="Parallel jobs for the unit-test build")
    args = parser.parse_args(argv)

    failures: List[str] = []
    skipped_reason = None
    detail = ""
    if shutil.which("fprime-util") is None:
        skipped_reason = "fprime-util not found on PATH (needed to build and run the unit tests)"
    else:
        cmd = ["fprime-util", "check"] + (["-j", str(args.jobs)] if args.jobs else [])
        proc = subprocess.run(cmd, cwd=args.module, capture_output=True, text=True, env=leak_environment())
        failures, skipped_reason, detail = judge(
            args.module, proc.returncode, (proc.stdout or "") + (proc.stderr or "")
        )
    return finish(
        check_id="U4",
        name="Memory leak check passes",
        category="unit-testing",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=detail,
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
