#!/usr/bin/env python3
"""D7 -- SDD port table matches the FPP model.

The SDD must contain a markdown table with a ``Port``/``Name`` column listing
every typed port of the component.  Where the table carries ``Kind`` /
``Direction`` and ``Type`` columns they must agree with the FPP declaration
(async/sync/guarded input or output; port type).
"""

import re
import sys

from ._fpp import load_module_model
from ._report import finish, make_parser
from ._sdd import load_sdd, split_names, typed_ports


_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_PORT_NAME_RE = re.compile(r"\bport\s+\$?(\w+)")
_TAG_RE = re.compile(r"<[^>]*>")
_LEADING_NAME_RE = re.compile(r"^`?([A-Za-z_]\w*)`?\s*(?:\[[^\]]*\]`?|`.*)$")
_KIND_WORDS = {
    "input", "output", "sync", "async", "guarded", "queued", "command", "event",
    "telemetry", "time", "param", "product", "internal",
}
_QUEUE_KINDS = {"async", "sync", "guarded", "queued"}


def _header_words(header: str) -> set:
    return set(re.findall(r"[a-z]+", header.lower()))


def _name_column(headers):
    """The port-name column: "Name" or "Port", never a "Port Data Type" column."""
    words = [_header_words(h) for h in headers]
    for keyword in ("name", "port"):
        for i, header in enumerate(words):
            if keyword in header and "type" not in header:
                return i
    return None


def _clean_name(cell: str) -> str:
    """Port name from a cell that decorates it: HTML anchors, ``name[]``, ``name` on ...``."""
    text = _TAG_RE.sub("", cell).strip()
    if all(_IDENT_RE.match(n) for n in split_names(text)):
        return text
    match = _LEADING_NAME_RE.match(text)
    return match.group(1) if match else text


def _words(text: str) -> set:
    # "Asynchronous" contains "sync": spell the kinds the way FPP does before matching.
    lowered = text.lower().replace("asynchronous", "async").replace("synchronous", "sync")
    return set(re.findall(r"[a-z]+", lowered))


def _type_text(cell: str) -> str:
    """Type named by a cell: link text, without the return type or the array size."""
    text = _LINK_RE.sub(r"\1", cell).strip("` ")
    text = re.split(r"\s*(?:→|->)\s*", text)[0].strip("` ")
    return re.sub(r"^\[[^\]]*\]\s*", "", text).strip("` ").replace("::", ".")


def _same_type(documented: str, declared: str) -> bool:
    if "." in documented and "." in declared:
        # Either side may be qualified relative to an enclosing module.
        return (
            documented == declared
            or documented.endswith("." + declared)
            or declared.endswith("." + documented)
        )
    return documented.split(".")[-1] == declared.split(".")[-1]


def _columns(table, name_col, type_names):
    """(type column, kind columns) of a port table, chosen by what the cells hold."""
    others = [i for i in range(len(table.headers)) if i != name_col]

    def cells(col):
        return [row[col] for row in table.rows if col < len(row) and row[col].strip()]

    def type_hits(col):
        return sum(1 for c in cells(col) if _type_text(c).split(".")[-1] in type_names)

    def kind_hits(col):
        return sum(1 for c in cells(col) if _words(c) & _KIND_WORDS)

    type_col = max(others, key=type_hits, default=None)
    if type_col is None or type_hits(type_col) == 0:
        headed = [i for i in others if "type" in _header_words(table.headers[i])]
        qualified = [i for i in headed if _header_words(table.headers[i]) != {"type"}]
        type_col = (qualified or headed or [None])[0]
    kind_cols = [
        i for i in others
        if i != type_col
        and (
            _header_words(table.headers[i]) & {"kind", "direction"}
            or (cells(i) and 2 * kind_hits(i) >= len(cells(i)) and "type" in _header_words(table.headers[i]))
        )
    ]
    return type_col, kind_cols


def _per_name(cell: str, count: int):
    """A shared row (``pingIn / pingOut | async input / output``) gives each name its part."""
    parts = [p.strip() for p in re.split(r"\s*/\s*", cell)]
    return parts if count > 1 and len(parts) == count else [cell] * count


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    args = parser.parse_args(argv)
    failures = []
    skipped_reason = None
    model = load_module_model(args.module)
    ports = typed_ports(args.module)
    sdd = load_sdd(args.module)
    for name in model.unresolved_imports:
        failures.append(f"`import {name}`: no interface definition found, so its ports are unchecked")
    if failures:
        pass
    elif not ports:
        skipped_reason = "no typed ports in FPP model"
    elif sdd is None:
        failures.append("no docs/sdd.md found")
    else:
        fpp_text = "".join(model.port_texts)
        model_names = set(_PORT_NAME_RE.findall(fpp_text))
        type_names = {p.type.split(".")[-1] for p in ports}
        documented = {}
        for table in sdd.tables:
            name_col = _name_column(table.headers)
            if name_col is None:
                continue
            # A "Name | Type" table of channels or parameters is not a port table.
            if not model_names & {
                n for row in table.rows if name_col < len(row)
                for n in split_names(_clean_name(row[name_col]))
            }:
                continue
            type_col, kind_cols = _columns(table, name_col, type_names)
            if type_col is None and not kind_cols:
                continue
            for row in table.rows:
                if name_col >= len(row):
                    continue
                names = split_names(_clean_name(row[name_col]))
                kinds = [
                    " ".join(parts)
                    for parts in zip(*(_per_name(row[i], len(names)) for i in kind_cols if i < len(row)))
                ] or [""] * len(names)
                types = _per_name(row[type_col] if type_col is not None and type_col < len(row) else "", len(names))
                for name, kind, ptype in zip(names, kinds, types):
                    documented.setdefault(name, []).append((kind, _type_text(ptype)))
        if not documented:
            failures.append("no port table in SDD (table with Port and Kind/Type columns)")
        fpp_names = {p.name: p for p in ports}
        for name, port in sorted(fpp_names.items()):
            if not documented:
                break
            if name not in documented:
                failures.append(f"port '{name}' ({port.kind} {port.direction} {port.type}) is missing from the SDD port table")
                continue
            for kind, ptype in documented[name]:
                words = _words(kind)
                opposite = "output" if port.direction == "input" else "input"
                if words & {"input", "output"} and (port.direction not in words or opposite in words):
                    failures.append(f"port '{name}' is documented as '{kind}' but FPP declares {port.kind} {port.direction}")
                elif port.direction == "input" and words & _QUEUE_KINDS and port.kind not in words:
                    failures.append(f"port '{name}' is documented as '{kind}' but FPP declares {port.kind} input")
                if ptype and not _same_type(ptype, port.type):
                    failures.append(f"port '{name}' is documented with type '{ptype}' but FPP declares {port.type}")
        # Special ports (product get/send, time, telemetry, internal ports, ...)
        # are not typed ports but do legitimately appear in SDD port tables.
        for name in sorted(set(documented) - set(fpp_names)):
            if name in model_names or re.search(rf"\b{re.escape(name)}\b", fpp_text):
                continue
            failures.append(f"SDD port table lists '{name}', which is not a port in the FPP model")
    return finish(
        check_id="D7",
        name="SDD port table matches FPP",
        category="design",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=f"{len(ports)} port(s) checked",
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
