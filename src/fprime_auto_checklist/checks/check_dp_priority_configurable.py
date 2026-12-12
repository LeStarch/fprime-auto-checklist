#!/usr/bin/env python3
"""I3 -- Data product priorities configurable.

Parses the FPP model and verifies the priority of each data product
container produced by the component is configurable at runtime via a
module-level priority knob: any command or parameter whose name
mentions "priority" (a container-specific knob such as
``SET_<CONTAINER>_PRIORITY`` also qualifies, since its name contains
"priority").  Exits non-zero listing every container when no such knob
exists.

A container whose FPP declaration carries a reasoned suppression on the comment line above it
is not reported and not passed either: the row is left to a reviewer, with the suppression and
its reason as the evidence::

    # NOLINTNEXTLINE(fprime-dp-priority-configurable): never produced; FPP requires a container with a record
    product container Dummy default priority 0

Whether the component really never produces the container cannot be proved from its text (a
macro, an included file or a helper elsewhere can make the call), so the tool does not try.
The reason is required (10 characters or more, holding three different words); a suppression
without one is reported with the container.  A suppression covers the container of the
component it is written in: a container of the same name in another component of the module
needs its own.

Note: F´ ships ``Svc.DpCatalog``/``Svc.DpManager`` style deployments where
priority is managed centrally; use ``--assume-managed`` to pass modules
that only rely on the framework-level mechanism.
"""

import re
import sys

from ._fpp import DP_PRIORITY_SUPPRESSION, load_module_model
from ._report import finish, make_parser

MIN_REASON = 10
MIN_WORDS = 3
REVIEW_RULE = "CL-9"
_FORM = f"# NOLINTNEXTLINE({DP_PRIORITY_SUPPRESSION}): <reason>"


def reasoned(reason: str) -> bool:
    """A reason is at least ``MIN_REASON`` characters holding ``MIN_WORDS`` different words of
    two letters or more."""
    words = {word.lower() for word in re.findall(r"[A-Za-z]{2,}", reason)}
    return len(reason) >= MIN_REASON and len(words) >= MIN_WORDS


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    parser.add_argument(
        "--assume-managed",
        action="store_true",
        help="Treat priorities as configurable via a framework-level manager",
    )
    args = parser.parse_args(argv)

    model = load_module_model(args.module)

    skipped_reason = None
    if not model.fpp_files:
        skipped_reason = "no FPP files found"
    elif not model.containers:
        skipped_reason = "no data product containers declared"
    elif args.assume_managed:
        skipped_reason = "priorities managed by framework (--assume-managed)"

    # A command, a command argument (``Dp($priority: U32)``) or a parameter can carry the priority.
    # An argument must be named exactly "priority": "threadPriority" is some other priority.
    knobs = model.commands + model.parameters
    generic_knob = any("priority" in knob.lower() for knob in knobs) or any(
        arg.lower() == "priority" for arg in model.command_args
    )
    failures = []
    suppressed = []
    if skipped_reason is None and not generic_knob:
        several = len({container.component for container in model.containers}) > 1
        for container in model.containers:
            where = f" of component {container.component}" if several else ""
            reason = container.priority_suppression
            if reason is not None and reasoned(reason):
                suppressed.append(
                    f"container '{container.name}'{where} has no priority command or parameter and is suppressed in "
                    f"FPP: `# NOLINTNEXTLINE({DP_PRIORITY_SUPPRESSION}): {reason}`"
                )
                continue
            problem = (
                f"container '{container.name}'{where} priority is not configurable: no command, command "
                f"argument or parameter mentioning 'priority' found"
            )
            if reason is not None:
                problem += f"; its suppression gives no reason and is not honored (accepted form: {_FORM})"
            failures.append(problem)

    detail = f"{len(model.containers)} container(s) checked against {len(knobs)} command(s)/parameter(s)"
    # With an unsuppressed container the row is a failure whatever a reviewer says of the others.
    review = "; ".join(suppressed) if suppressed and not failures else None
    return finish(
        check_id="I3",
        name="Data product priorities configurable",
        category="implementation",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=detail,
        review=review,
        review_rule=REVIEW_RULE,
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
