#!/usr/bin/env python3
"""C1 -- Topology instantiation/connection/compile.

Verifies the component can be instantiated, connected, and compiled within
the topology by building the given deployment(s) with ``fprime-util build``
for all requested target platforms.  Also confirms the component is
actually instantiated in the deployment's topology FPP.  A component that a
given deployment does not instantiate, or a run with no ``--deployment``,
passes when a deployment in the tool's list of CI-built deployments
(``data/ci_deployments.json``) instantiates it, directly or through
subtopologies; the evidence names that deployment and its workflow.  A
listed deployment of an external project is read from a local checkout
(``--ci-projects``); without one it gives no evidence.  Exits non-zero on
any failure.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import _topology
from ._fpp import strip_comments
from ._report import finish, make_parser


def instantiated_in(component: str, topology_text: str) -> bool:
    """True when an ``instance`` declaration in the (comment-stripped)
    topology FPP text instantiates the component."""
    pattern = re.compile(
        rf"\binstance\s+\w+\s*:\s*(?:[\w.]*\.)?{re.escape(component)}\b"
    )
    return pattern.search(strip_comments(topology_text)) is not None


def _declares_component(module: Path) -> bool:
    """Whether an FPP file of the module directory defines a component."""
    for fpp in sorted(module.glob("*.fpp")) + sorted(module.glob("*.fppi")):
        text = strip_comments(fpp.read_text(encoding="utf-8", errors="replace"))
        if re.search(r"\b(active|passive|queued)\s+component\s+\w+", text):
            return True
    return False


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    parser.add_argument(
        "--deployment", type=Path, action="append", default=[],
        help="Deployment directory containing the topology (repeatable)",
    )
    parser.add_argument(
        "--target-platform", action="append", default=None,
        help="Target platform(s) to build (repeatable); default: native",
    )
    parser.add_argument(
        "--component", default=None,
        help="Component/instance name to verify appears in the topology FPP "
        "(default: module directory name)",
    )
    parser.add_argument("--jobs", type=int, default=None, help="Parallel build jobs")
    parser.add_argument(
        "--repository", type=Path, default=None,
        help="F Prime checkout holding the in-repository deployments and the subtopologies "
        "(default: the nearest directory above the module that holds .git, cmake/FPrime.cmake and Fw/Types)",
    )
    parser.add_argument(
        "--ci-projects", type=Path, default=None,
        help="Directory holding checkouts of the external projects in the deployment list, one per "
        f"repository name (default: ${_topology.PROJECTS_ENV}, else the user cache directory)",
    )
    parser.add_argument(
        "--no-ci-list", action="store_true",
        help="Do not consult the list of CI-built deployments: CI evidence records decide instead",
    )
    args = parser.parse_args(argv)

    component = args.component or args.module.name
    skipped_reason = None
    failures = []
    built = 0
    if args.no_ci_list:
        evidence = _topology.Evidence()
    else:
        evidence = _topology.ci_evidence(args.repository, args.module, args.ci_projects)
    ci_uses = evidence.built
    unread = (
        f"; not read: {'; '.join(evidence.unavailable)}" if evidence.unavailable else ""
    )
    nowhere = f"component '{component}' is not instantiated in any deployment in the list of CI-built deployments"

    if not args.deployment:
        if args.no_ci_list and not _declares_component(args.module):
            # a library, type or port module is not instantiated: the item does not apply
            skipped_reason = "declares no component: nothing to instantiate in a deployment"
        elif args.no_ci_list:
            skipped_reason = "not done yet: no CI evidence of a deployment build that instantiates the component"
        elif not ci_uses and evidence.unavailable:
            skipped_reason = f"not done yet: {nowhere} that could be read{unread}"
        elif not ci_uses:
            failures.append(nowhere)
    elif shutil.which("fprime-util") is None:
        skipped_reason = "fprime-util not found on PATH"
    else:
        for deployment in args.deployment:
            topology_text = ""
            for fpp in sorted(deployment.rglob("*.fpp")):
                topology_text += fpp.read_text(encoding="utf-8", errors="replace") + "\n"
            if not instantiated_in(component, topology_text):
                if ci_uses:
                    continue
                if evidence.unavailable:
                    skipped_reason = f"not done yet: {nowhere} that could be read{unread}"
                    continue
                failures.append(
                    f"component '{component}' is not instantiated in any topology FPP "
                    f"under {deployment}, nor in any deployment in the list of CI-built deployments{unread}"
                )
                continue
            built += 1
            for platform in args.target_platform or [None]:
                cmd = ["fprime-util", "build"]
                if platform:
                    cmd.append(platform)
                if args.jobs:
                    cmd.extend(["-j", str(args.jobs)])
                proc = subprocess.run(cmd, cwd=deployment, capture_output=True, text=True)
                if proc.returncode != 0:
                    label = platform or "native"
                    failures.append(
                        f"topology build failed for {deployment} (target '{label}'):\n"
                        + ((proc.stdout or "") + (proc.stderr or ""))[-4000:]
                    )

    if failures:
        skipped_reason = None  # a build that failed is decided, whatever else was not read
    detail = f"{built} deployment(s) built"
    if ci_uses:
        more = f" (+{len(ci_uses) - 1} more)" if len(ci_uses) > 1 else ""
        detail = f"{ci_uses[0]}{more}" + (f"; {detail}" if built else "; not built by this run")
    return finish(
        check_id="C1",
        name="Topology instantiation and compile",
        category="close-out",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=detail,
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
