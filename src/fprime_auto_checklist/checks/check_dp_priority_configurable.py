#!/usr/bin/env python3
"""I3 -- Data product priorities configurable.

Parses the FPP model and verifies the priority of each data product
container produced by the component is configurable at runtime via a
module-level priority knob: any command or parameter whose name
mentions "priority" (a container-specific knob such as
``SET_<CONTAINER>_PRIORITY`` also qualifies, since its name contains
"priority").  Exits non-zero listing every container when no such knob
exists.

A container the component never requests or sends is exempt when its FPP
declaration carries a reasoned suppression on the comment line above it::

    # NOLINTNEXTLINE(fprime-dp-priority-configurable): never produced; FPP requires a container with a record
    product container Dummy default priority 0

The reason is required (10 characters or more, holding three different words).  A suppression without one,
or on a container the C++ requests, gets or receives, is reported.  So is one in a component
whose C++ holds a token paste (``##``) anywhere: a macro can then build the call without the
container's name appearing whole.  A suppression covers the
container of the component it is written in: a container of the same name in another component of the
module needs its own.

Note: F´ ships ``Svc.DpCatalog``/``Svc.DpManager`` style deployments where
priority is managed centrally; use ``--assume-managed`` to pass modules
that only rely on the framework-level mechanism.
"""

import re
import sys
from typing import Optional

from ._fpp import DP_PRIORITY_SUPPRESSION, load_module_model
from ._report import finish, make_parser
from ._sources import impl_sources

MIN_REASON = 10
MIN_WORDS = 3
# Comment, raw string, string or character literal: whichever starts first, so a ``//`` inside a
# string is not a comment and a quote inside a comment opens no string.
_NOT_CODE_RE = re.compile(
    r"//(?:[^\\\n]|\\.|\\\n)*"
    r"|/\*.*?(?:\*/|\Z)"
    r'|\bR"([^()\\\s]{0,16})\(.*?(?:\)\1"|\Z)'
    r'|"(?:[^"\\\n]|\\.|\\\n)*"?'
    r"|(?<![0-9A-Za-z_])'(?:[^'\\\n]|\\.)+'",
    re.DOTALL,
)
_FORM = f"# NOLINTNEXTLINE({DP_PRIORITY_SUPPRESSION}): <reason>"


def reasoned(reason: str) -> bool:
    """A reason is at least ``MIN_REASON`` characters holding ``MIN_WORDS`` different words of
    two letters or more."""
    words = {word.lower() for word in re.findall(r"[A-Za-z]{2,}", reason)}
    return len(reason) >= MIN_REASON and len(words) >= MIN_WORDS


def _code(text: str) -> str:
    """The C++ text with comments and string/character literals blanked, lines kept."""
    kept = []
    i = 0
    for match in _NOT_CODE_RE.finditer(text):
        kept.append(text[i : match.start()])
        kept.append(re.sub(r"[^\n]", " ", match.group(0)))
        i = match.end()
    kept.append(text[i:])
    return "".join(kept)


def container_use(name: str, module) -> Optional[str]:
    """``file:line`` of the first place the component's C++ requests, gets or receives the
    container (the generated ``dpRequest_``/``dpGet_``/``dpRecv_`` functions, or its
    ``ContainerId``/``ContainerPriority`` constant), or None."""
    used = re.compile(
        rf"\b(?:dpRequest|dpGet|dpRecv)_{re.escape(name)}\b"
        rf"|\bContainer(?:Id|Priority)\s*::\s*{re.escape(name)}\b"
    )
    for path in impl_sources(module):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for number, line in enumerate(_code(text).splitlines(), 1):
            if used.search(line):
                return f"{path.name}:{number}"
    return None


def token_paste(module) -> Optional[str]:
    """``file:line`` of the first ``##`` in the component's C++, or None.  A macro that pastes
    tokens can spell ``dpRequest_<Container>`` without the name appearing whole, so with one
    present the search for uses of a container proves nothing."""
    for path in impl_sources(module):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return f"{path.name} (cannot be read)"
        for number, line in enumerate(_code(text).splitlines(), 1):
            if "##" in line:
                return f"{path.name}:{number}"
    return None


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
    exempt = []
    if skipped_reason is None and not generic_knob:
        several = len({container.component for container in model.containers}) > 1
        for container in model.containers:
            where = f" of component {container.component}" if several else ""
            problem = (
                f"container '{container.name}'{where} priority is not configurable: no command, command "
                f"argument or parameter mentioning 'priority' found"
            )
            reason = container.priority_suppression
            if reason is not None:
                use = container_use(container.name, args.module)
                if not reasoned(reason):
                    problem += f"; its suppression gives no reason and is not honored (accepted form: {_FORM})"
                elif use is not None:
                    problem += f"; its suppression is not honored because the component uses the container at {use}"
                elif (paste := token_paste(args.module)) is not None:
                    problem += (
                        f"; its suppression is not honored because the component pastes tokens (##) at {paste}, "
                        "so a use of the container cannot be ruled out"
                    )
                else:
                    exempt.append(f"container '{container.name}' exempt, suppressed in FPP ({reason})")
                    continue
            failures.append(problem)

    detail = f"{len(model.containers)} container(s) checked against {len(knobs)} command(s)/parameter(s)"
    if exempt:
        detail += "; " + "; ".join(exempt)
    return finish(
        check_id="I3",
        name="Data product priorities configurable",
        category="implementation",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=detail,
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
