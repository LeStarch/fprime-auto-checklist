"""Shared Software Design Document (``docs/sdd.md``) readers for the
design-consistency checks: locating the SDD, splitting it into markdown
tables and prose, and reading typed-port declarations from FPP."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from ._fpp import load_module_model, strip_comments

_DIVIDER_RE = re.compile(r"^\s*\|?\s*:?-{3,}")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_TYPED_PORT_RE = re.compile(
    r"\b(?:(async|sync|guarded)\s+input|(output))\s+port\s+\$?(\w+)\s*:\s*(?:\[[^\]]*\]\s*)?([\w.]+)"
)
_COMPONENT_KIND_RE = re.compile(r"\b(active|passive|queued)\s+component\s+(\w+)")


@dataclass
class Table:
    headers: List[str]
    rows: List[List[str]]
    line: int

    def column(self, *keywords: str) -> Optional[int]:
        for i, header in enumerate(self.headers):
            lowered = header.lower()
            if any(k in lowered for k in keywords):
                return i
        return None

    def cells(self, col: Optional[int]) -> List[str]:
        """Names in a column; a cell listing several names (``a, b`` / ``a / b``) yields each."""
        if col is None:
            return []
        return [n for row in self.rows if col < len(row) for n in split_names(row[col])]


@dataclass
class Sdd:
    path: Path
    text: str
    tables: List[Table] = field(default_factory=list)
    prose_lines: List[str] = field(default_factory=list)
    headings: List[str] = field(default_factory=list)

    @property
    def prose(self) -> str:
        return "\n".join(self.prose_lines)

    def tables_with(self, *keywords: str) -> List[Table]:
        return [t for t in self.tables if t.column(*keywords) is not None]

    def has_heading(self, *keywords: str) -> bool:
        return any(any(k in h.lower() for k in keywords) for h in self.headings)

    def declares_not_applicable(self, *keywords: str) -> bool:
        """A prose line such as ``Sequence diagrams: N/A`` or
        ``No performance requirements`` opts a section out explicitly."""
        for line in self.prose_lines:
            lowered = line.lower()
            if not any(k in lowered for k in keywords):
                continue
            if re.search(r"\b(n/a|not applicable|none)\b", lowered) or re.match(
                r"^\s*(?:[-*]\s*)?(?:there (?:are|is) )?no\b", lowered
            ):
                return True
        return False


_IDENT_RE = re.compile(r"^[A-Za-z_][\w.:]*$")


def split_names(cell: str) -> List[str]:
    """Names in one cell: ``pingIn / pingOut`` or ``A, B`` yield each; prose cells stay whole.

    Parenthesised text (``Event (N, cause)``) is dropped before splitting, and
    the split is only kept when every part is an identifier.
    """
    stripped = re.sub(r"\([^)]*\)", "", cell).strip("` ")
    parts = [n.strip("` ") for n in re.split(r"\s*[,/]\s*", stripped) if n.strip("` ")]
    if parts and all(_IDENT_RE.match(n) for n in parts):
        return parts
    return [stripped] if stripped else []


def _split_row(line: str) -> List[str]:
    # Split on unescaped pipes only; "\\|" is a literal pipe inside a cell.
    return [cell.replace("\\|", "|").strip() for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def find_sdd(module_dir: Path) -> Optional[Path]:
    docs = module_dir / "docs"
    for name in ("sdd.md", "SDD.md", "Sdd.md"):
        if (docs / name).is_file():
            return docs / name
    # the tool's own records kept in docs/ are not a design document
    records = ("checklist.md", "hardware-run.md")
    candidates = sorted(p for p in docs.glob("*.md") if p.name.lower() not in records) if docs.is_dir() else []
    return candidates[0] if candidates else None


def load_sdd(module_dir: Path) -> Optional[Sdd]:
    path = find_sdd(module_dir)
    if path is None:
        return None
    text = path.read_text(encoding="utf-8", errors="replace")
    sdd = Sdd(path=path, text=text)
    lines = text.splitlines()
    i = 0
    in_fence = False
    while i < len(lines):
        line = lines[i]
        if line.strip().startswith("```"):
            in_fence = not in_fence
            sdd.prose_lines.append(line)
            i += 1
            continue
        if not in_fence and "|" in line and i + 1 < len(lines) and _DIVIDER_RE.match(lines[i + 1]):
            table = Table(headers=_split_row(line), rows=[], line=i + 1)
            j = i + 2
            while j < len(lines) and "|" in lines[j]:
                table.rows.append(_split_row(lines[j]))
                j += 1
            sdd.tables.append(table)
            i = j
            continue
        heading = _HEADING_RE.match(line)
        if heading:
            sdd.headings.append(heading.group(1).strip())
        sdd.prose_lines.append(line)
        i += 1
    return sdd


DESCRIPTION_HEADERS = ("description", "purpose", "use", "uses", "usage", "role", "summary", "meaning")
_PLACEHOLDER_CELLS = {"", "tbd", "todo", "n/a", "na", "none", "tbr"}


def _description_column(table: Table) -> Optional[int]:
    """Index of the first header that has a description word as a whole word."""
    for index, header in enumerate(table.headers):
        if set(re.findall(r"[a-z]+", header.lower())) & set(DESCRIPTION_HEADERS):
            return index
    return None


def described_ports(sdd: Sdd) -> Dict[str, int]:
    """Port name -> line of the SDD table that describes it: a description cell that is
    neither empty, a placeholder (``-``, ``TBD``, ``N/A``) nor the port name repeated."""
    described: Dict[str, int] = {}
    for table in sdd.tables_with("port", "name"):
        name_col = table.column("port", "name")
        desc_col = _description_column(table)
        if desc_col is None or desc_col == name_col:
            continue
        for row in table.rows:
            if max(name_col, desc_col) >= len(row):
                continue
            text = re.sub(r"[\W_]+", " ", row[desc_col]).strip().lower()
            names = split_names(row[name_col])
            if text.replace(" ", "") in {c.replace("/", "") for c in _PLACEHOLDER_CELLS}:
                continue
            if text in {re.sub(r"[\W_]+", " ", n).strip().lower() for n in names}:
                continue
            for name in names:
                described.setdefault(name, table.line)
    return described


@dataclass
class TypedPort:
    name: str
    direction: str  # input | output
    kind: str  # async | sync | guarded | output
    type: str


def typed_ports(module_dir: Path) -> List[TypedPort]:
    ports: List[TypedPort] = []
    for text in load_module_model(module_dir).port_texts:
        for in_kind, out_kind, name, ptype in _TYPED_PORT_RE.findall(text):
            if out_kind:
                ports.append(TypedPort(name, "output", "output", ptype))
            else:
                ports.append(TypedPort(name, "input", in_kind, ptype))
    seen: Dict[str, TypedPort] = {}
    for p in ports:
        seen.setdefault(p.name, p)
    return list(seen.values())


def component_kinds(module_dir: Path) -> Dict[str, str]:
    """Component name -> active|passive|queued, from the module's FPP."""
    kinds: Dict[str, str] = {}
    for path in load_module_model(module_dir).fpp_files:
        text = strip_comments(path.read_text(encoding="utf-8", errors="replace"))
        for kind, name in _COMPONENT_KIND_RE.findall(text):
            kinds[name] = kind
    return kinds
