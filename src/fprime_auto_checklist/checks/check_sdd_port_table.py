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


def _name_column(headers):
    """The port-name column: "Name" or "Port", never a "Port Data Type" column."""
    lowered = [h.lower() for h in headers]
    for keyword in ("name", "port"):
        for i, header in enumerate(lowered):
            if keyword in header and "type" not in header:
                return i
    return None


def _type_column(headers, name_col):
    """The port-type column: "Port Type"/"Data Type" before a bare "Type"."""
    lowered = [h.lower() for h in headers]
    candidates = [i for i, h in enumerate(lowered) if "type" in h and i != name_col]
    qualified = [i for i in candidates if lowered[i].strip() != "type"]
    return (qualified or candidates or [None])[0]


_IDENT_RE = re.compile(r"^[A-Za-z_]\w*$")
_PORT_NAME_RE = re.compile(r"\bport\s+(\w+)")
_TAG_RE = re.compile(r"<[^>]*>")
_LEADING_NAME_RE = re.compile(r"^`?([A-Za-z_]\w*)`?\s*(?:\[[^\]]*\]`?|`.*)$")


def _clean_name(cell: str) -> str:
    """Port name from a cell that decorates it: HTML anchors, ``name[]``, ``name` on ...``."""
    text = _TAG_RE.sub("", cell).strip()
    if all(_IDENT_RE.match(n) for n in split_names(text)):
        return text
    match = _LEADING_NAME_RE.match(text)
    return match.group(1) if match else text


def _words(text: str) -> set:
    return set(re.findall(r"[a-z]+", text))


def _kind_text(cell: str) -> str:
    # "Asynchronous" contains "sync": spell the kinds the way FPP does before matching.
    lowered = cell.lower().replace("asynchronous", "async").replace("synchronous", "sync")
    return lowered


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    args = parser.parse_args(argv)
    failures = []
    skipped_reason = None
    ports = typed_ports(args.module)
    sdd = load_sdd(args.module)
    if not ports:
        skipped_reason = "no typed ports in FPP model"
    elif sdd is None:
        failures.append("no docs/sdd.md found")
    else:
        tables = [t for t in sdd.tables_with("port", "name") if t.column("kind", "direction", "type") is not None]
        if not tables:
            failures.append("no port table in SDD (table with Port and Kind/Type columns)")
        else:
            documented = {}
            fpp_text = "".join(load_module_model(args.module).port_texts)
            model_names = set(_PORT_NAME_RE.findall(fpp_text))
            for table in tables:
                name_col = _name_column(table.headers)
                # A "Name | Type" table of channels or parameters is not a port table.
                if not model_names & {
                    n for row in table.rows if name_col is not None and name_col < len(row)
                    for n in split_names(_clean_name(row[name_col]))
                }:
                    continue
                kind_cols = [i for i, h in enumerate(table.headers) if "kind" in h.lower() or "direction" in h.lower()]
                type_col = _type_column(table.headers, name_col)
                if type_col is not None:
                    # A bare "Type" column beside a "Port Type" column holds the kind.
                    kind_cols += [
                        i for i, h in enumerate(table.headers)
                        if "type" in h.lower() and i not in (type_col, name_col)
                    ]
                for row in table.rows:
                    if name_col is None or name_col >= len(row):
                        continue
                    for name in split_names(_clean_name(row[name_col])):
                        documented[name] = (
                            _kind_text(" ".join(row[i] for i in kind_cols if i < len(row))),
                            _LINK_RE.sub(r"\1", row[type_col]).strip("` ") if type_col is not None and type_col < len(row) else "",
                        )
            fpp_names = {p.name: p for p in ports}
            for name, port in sorted(fpp_names.items()):
                if name not in documented:
                    failures.append(f"port '{name}' ({port.kind} {port.direction} {port.type}) is missing from the SDD port table")
                    continue
                kind, ptype = documented[name]
                if kind and port.direction not in kind:
                    failures.append(f"port '{name}' is documented as '{kind}' but FPP declares {port.kind} {port.direction}")
                elif kind and port.direction == "input" and port.kind not in _words(kind) and _words(kind) & {"async", "sync", "guarded"}:
                    failures.append(f"port '{name}' is documented as '{kind}' but FPP declares {port.kind} input")
                # "Fram.Request → Fram.Status" documents the port type and its return type.
                documented_type = re.split(r"\s*(?:→|->)\s*", ptype)[0].strip()
                # "[NumPorts] Svc.Ping" documents the array size with the type.
                documented_type = re.sub(r"^\[[^\]]*\]\s*", "", documented_type).strip("` ")
                if documented_type and re.split(r"::|\.", documented_type)[-1] != port.type.split(".")[-1]:
                    failures.append(f"port '{name}' is documented with type '{ptype}' but FPP declares {port.type}")
            # Special ports (product get/send, time, telemetry, internal ports, ...)
            # are not typed ports but do legitimately appear in SDD port tables.
            for name in sorted(set(documented) - set(fpp_names)):
                if re.search(rf"\b{re.escape(name)}\b", fpp_text):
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
