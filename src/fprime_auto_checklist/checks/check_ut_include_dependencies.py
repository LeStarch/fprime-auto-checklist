#!/usr/bin/env python3
"""U3 -- Unit-test source dependencies in CMakeLists.

Parses the unit-test sources for ``#include`` dependencies on other F´
modules and verifies each is declared in the component's CMakeLists.txt
(typically via UT_DEPENDS / DEPENDS or the register_fprime_ut call).
Exits non-zero listing any missing dependency.

The unit test links the module under test, so with ``--build-cache`` the
dependencies FPP adds to that module by itself (fpp-cache/direct.txt,
framework.txt) and the implicit ``Fw_Types`` count as declared, as in I1.
"""

import re
import sys
from pathlib import Path

from ._report import finish, make_parser
from ._sources import includes_of, test_sources, own
from .check_include_dependencies import (
    _IMPLICIT_TARGETS,
    NO_BUILD_CACHE,
    _UMBRELLA_ONLY_DIRS,
    declared_in_cmake,
    dependency_of,
    is_reportable_dependency,
    linked_by_cmake,
    load_build_context,
    resolve_dependency,
)


_UT_BLOCK = re.compile(r"register_fprime_ut\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)")


def ut_depends(cmake_text: str) -> set:
    """Targets listed under DEPENDS in the ``register_fprime_ut`` blocks (comments ignored)."""
    names = set()
    text = re.sub(r"#.*", "", cmake_text)
    for block in _UT_BLOCK.findall(text):
        in_depends = False
        for word in block.split():
            if re.fullmatch(r"[A-Z][A-Z_]{3,}", word):
                in_depends = word == "DEPENDS"
            elif in_depends:
                names.add(word.strip('"'))
    return names


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    parser.add_argument(
        "--cmake",
        default="CMakeLists.txt",
        help="CMake file relative to the module (default: CMakeLists.txt)",
    )
    parser.add_argument(
        "--build-cache",
        type=Path,
        default=None,
        help="F Prime build cache: treats FPP-derived dependencies of the module under test as declared",
    )
    args = parser.parse_args(argv)
    ctx = load_build_context(args.build_cache, args.module)
    provided = _IMPLICIT_TARGETS | ctx.auto_targets

    cmake_path = args.module / args.cmake
    sources = own(args.module, test_sources(args.module))  # a nested module declares its own

    skipped_reason = None
    cmake_text = ""
    if not cmake_path.is_file():
        skipped_reason = f"no {args.cmake} found"
    elif not sources:
        skipped_reason = "no unit-test sources found"
    else:
        cmake_text = cmake_path.read_text(encoding="utf-8", errors="replace")
        # Sub-CMake files (e.g. test/ut/CMakeLists.txt) also count.
        for sub in args.module.rglob("CMakeLists.txt"):
            if sub != cmake_path:
                cmake_text += sub.read_text(encoding="utf-8", errors="replace")

    deps_needed = {}
    for include in includes_of(sources):
        if resolve_dependency(include, ctx) is None and any(
            (d / include).is_file() for d in ctx.include_dirs
        ):
            continue  # a header on the include path that no module owns (e.g. TestUtils/)
        dep = dependency_of(include)
        if dep is None or dep in _UMBRELLA_ONLY_DIRS or dep.replace("/", "_") in provided:
            continue
        if dep.startswith(("test", "ut")) or not is_reportable_dependency(
            dep, args.module
        ):
            continue
        deps_needed.setdefault(dep, include)

    failures = []
    if skipped_reason is None:
        linked = linked_by_cmake(ctx, args.module, ut_depends(cmake_text))
        for dep, example in sorted(deps_needed.items()):
            if dep.replace("/", "_") in linked:
                continue  # already linked through another dependency
            if not declared_in_cmake(dep, cmake_text):
                failures.append(
                    f"unit-test dependency '{dep}' (from #include \"{example}\") is not "
                    f"declared in the module's CMake files (add it to UT_DEPENDS/DEPENDS)"
                )

    return finish(
        check_id="U3",
        name="Unit-test dependencies in CMakeLists",
        category="unit-testing",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=f"{len(deps_needed)} dependency module(s) checked"
        + ("" if ctx.cache is not None else f"; {NO_BUILD_CACHE}"),
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
