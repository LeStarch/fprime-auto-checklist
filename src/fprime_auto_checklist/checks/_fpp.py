"""Lightweight FPP model extraction for checklist checks.

Parses the ``.fpp``/``.fppi`` files of a single module directory and extracts
the names of the dictionary-visible items a component declares:

    * commands            (``async|sync|guarded command NAME``)
    * telemetry channels  (``telemetry NAME: Type``)
    * events              (``event NAME(...)``)
    * parameters          (``param NAME: Type``)
    * data products       (``product record|container NAME``)
    * ports               (typed input/output port instances)
    * state machines      (``state machine NAME``) with their declared
      ``action`` names

This is intentionally a regex-level reader, not a full FPP front end: it
needs no build cache and no locations, so it can run as a fast CI gate on a
bare checkout.  Comments (``# ...``) and annotations (``@ ...``) are
stripped before matching.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

_COMMENT_RE = re.compile(r"(#|@<|@)[^\n]*")
_COMMAND_RE = re.compile(r"\b(?:async|sync|guarded)\s+command\s+(\w+)")
# The parenthesized formal parameters of a command, and the names in them (``$name: Type``).
_COMMAND_OPEN_RE = re.compile(r"\b(?:async|sync|guarded)\s+command\s+\w+\s*\(")
_ARG_NAME_RE = re.compile(r"\$?(\w+)\s*:")
# A string literal; a word such as "event" inside a format string is not a declaration.
_LEX_RE = re.compile(r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|(?:#|@<|@)[^\n]*')
_TELEMETRY_RE = re.compile(r"\btelemetry\s+(\w+)\s*:")
_EVENT_RE = re.compile(r"\bevent\s+(?!port\b)(\w+)")
_PARAM_RE = re.compile(r"\bparam\s+(\w+)\s*:")
_PRODUCT_RECORD_RE = re.compile(r"\bproduct\s+record\s+(\w+)")
_PRODUCT_CONTAINER_RE = re.compile(r"\bproduct\s+container\s+(\w+)")
_INPUT_PORT_RE = re.compile(r"\b(async|sync|guarded)\s+input\s+port\s+\$?(\w+)\s*:")
_OUTPUT_PORT_RE = re.compile(r"\boutput\s+port\s+\$?(\w+)\s*:")
_STATE_MACHINE_RE = re.compile(r"\bstate\s+machine\s+(\w+)")
_SM_ACTION_RE = re.compile(r"\baction\s+(\w+)")
_SCOPE_RE = re.compile(
    r"\b(module|interface|component|topology)\s+(\w+)\s*\{|[{}]|^[ \t]*import\s+([\w.]+)", re.MULTILINE
)
# "product container NAME id X default priority N" -- id clause optional
# The FPP form of the tool's in-source suppression, on the comment line above the declaration.
DP_PRIORITY_SUPPRESSION = "fprime-dp-priority-configurable"
_SUPPRESSION_RE = re.compile(r"^\s*#\s*NOLINTNEXTLINE\(\s*" + DP_PRIORITY_SUPPRESSION + r"\s*\)\s*:?(.*)$")
_CONTAINER_STMT_RE = re.compile(
    r"\bproduct\s+container\s+(\w+)((?:\s+id\s+\S+)?(?:\s+default\s+priority\s+\S+)?)"
)


@dataclass
class Port:
    name: str
    kind: str  # "async" | "sync" | "guarded" for inputs; "output" for outputs
    direction: str  # "input" | "output"


@dataclass
class Container:
    name: str
    has_default_priority: bool
    #: Text after ``# NOLINTNEXTLINE(fprime-dp-priority-configurable):`` above the declaration; None without one.
    priority_suppression: Optional[str] = None
    #: The component declaring it, qualified by its modules (``Svc.Proc``); "" outside a component.
    component: str = ""


@dataclass
class StateMachine:
    name: str
    actions: List[str] = field(default_factory=list)


@dataclass
class FppModel:
    """Names extracted from a module's FPP sources."""

    commands: List[str] = field(default_factory=list)
    command_args: List[str] = field(default_factory=list)
    telemetry: List[str] = field(default_factory=list)
    events: List[str] = field(default_factory=list)
    parameters: List[str] = field(default_factory=list)
    records: List[str] = field(default_factory=list)
    containers: List[Container] = field(default_factory=list)
    input_ports: List[Port] = field(default_factory=list)
    output_ports: List[Port] = field(default_factory=list)
    state_machines: List[StateMachine] = field(default_factory=list)
    fpp_files: List[Path] = field(default_factory=list)
    # Bodies of the interfaces the module's components import (`import Drv.Spi`),
    # keyed by qualified name. Their ports are the component's ports too.
    interfaces: Dict[str, str] = field(default_factory=dict)
    # `import X` statements whose interface definition was not found.
    unresolved_imports: List[str] = field(default_factory=list)

    @property
    def port_texts(self) -> List[str]:
        """Comment-stripped texts that declare this module's ports."""
        texts = [strip_comments(p.read_text(encoding="utf-8", errors="replace")) for p in self.fpp_files]
        return texts + list(self.interfaces.values())

    @property
    def data_products(self) -> List[str]:
        return self.records + [c.name for c in self.containers]

    @property
    def ports(self) -> List[Port]:
        return self.input_ports + self.output_ports


_OWNER_RE = re.compile(r"\b(module|component)\s+(\w+)\s*\{|[{}]")


def _owners(text: str):
    """``owner(offset)`` giving the qualified component (``Svc.Proc``) that encloses an offset
    of the comment-free ``text``, or "" outside any component."""
    spans = []  # (start, end, qualified name)
    open_scopes = []  # (start, kind, name)
    for match in _OWNER_RE.finditer(text):
        if match.group(0) == "}":
            if open_scopes:
                start, kind, name = open_scopes.pop()
                if kind == "component":
                    modules = [n for _, k, n in open_scopes if k == "module"]
                    spans.append((start, match.end(), ".".join(modules + [name])))
        else:
            open_scopes.append((match.start(), match.group(1) or "", match.group(2) or ""))
    for start, kind, name in open_scopes:  # unclosed at end of text
        if kind == "component":
            spans.append((start, len(text), name))

    def owner(offset: int) -> str:
        inside = [span for span in spans if span[0] <= offset < span[1]]
        return max(inside, key=lambda span: span[0])[2] if inside else ""

    return owner


def container_suppressions(text: str) -> Dict[Tuple[str, str], str]:
    """``{(component, container): reason}`` for each ``product container`` declared directly
    below a ``# NOLINTNEXTLINE(fprime-dp-priority-configurable): reason`` comment; only the
    declaration's own ``@`` annotation lines may stand between the two.  The reason may be
    empty.  The component is the enclosing one, qualified by its modules: a suppression in one
    component says nothing about a container of the same name in another."""
    owner = _owners(_LEX_RE.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text))
    found: Dict[Tuple[str, str], str] = {}
    pending: Optional[str] = None
    offset = 0
    for line in text.splitlines(keepends=True):
        start, offset = offset, offset + len(line)
        suppression = _SUPPRESSION_RE.match(line.rstrip("\r\n"))
        if suppression:
            pending = suppression.group(1).strip()
            continue
        if pending is not None and not line.lstrip().startswith("@"):
            declared = re.match(r"\s*product\s+container\s+(\w+)", line)
            if declared:
                found.setdefault((owner(start + declared.start(1)), declared.group(1)), pending)
            pending = None
    return found


def strip_comments(text: str) -> str:
    return _COMMENT_RE.sub("", text)


def strip_comments_and_strings(text: str) -> str:
    """Drop comments and empty every string literal, in one pass.

    One pass, so that a ``#`` or ``@`` inside a string is not read as a comment and a
    quote inside a comment is not read as a string.
    """
    return _LEX_RE.sub(lambda m: '""' if m.group(0).startswith('"') else "", text)


def _formals(text: str, start: int) -> str:
    """The formal parameters that begin at ``start``, up to the matching ``)``."""
    depth = 1
    for idx in range(start, len(text)):
        if text[idx] == "(":
            depth += 1
        elif text[idx] == ")":
            depth -= 1
            if depth == 0:
                return text[start:idx]
    return ""


def _dedupe(items):
    seen = set()
    out = []
    for item in items:
        key = item if isinstance(item, str) else (getattr(item, "component", ""), getattr(item, "name", item))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _parse_state_machines(text: str) -> List[StateMachine]:
    machines: List[StateMachine] = []
    for match in _STATE_MACHINE_RE.finditer(text):
        name = match.group(1)
        # Actions are declared within the machine's brace-delimited body.
        # Find the matching closing brace by brace counting.
        idx = text.find("{", match.end())
        if idx < 0:
            # "state machine instance NAME" or forward declaration
            if name != "instance":
                machines.append(StateMachine(name=name))
            continue
        depth = 0
        end = idx
        for end in range(idx, len(text)):
            if text[end] == "{":
                depth += 1
            elif text[end] == "}":
                depth -= 1
                if depth == 0:
                    break
        body = text[idx:end]
        actions = _dedupe(_SM_ACTION_RE.findall(body))
        if name != "instance":
            machines.append(StateMachine(name=name, actions=actions))
    return machines


def parse_fpp_text(text: str, model: FppModel) -> None:
    suppressions = container_suppressions(text)
    text = strip_comments_and_strings(text)
    model.commands.extend(_COMMAND_RE.findall(text))
    for match in _COMMAND_OPEN_RE.finditer(text):
        model.command_args.extend(_ARG_NAME_RE.findall(_formals(text, match.end())))
    model.telemetry.extend(_TELEMETRY_RE.findall(text))
    model.events.extend(_EVENT_RE.findall(text))
    model.parameters.extend(_PARAM_RE.findall(text))
    model.records.extend(_PRODUCT_RECORD_RE.findall(text))
    owner = _owners(text)
    for match in _CONTAINER_STMT_RE.finditer(text):
        component = owner(match.start(1))
        model.containers.append(
            Container(
                name=match.group(1),
                has_default_priority="default priority" in re.sub(r"\s+", " ", match.group(2)),
                priority_suppression=suppressions.get((component, match.group(1))),
                component=component,
            )
        )
    for kind, name in _INPUT_PORT_RE.findall(text):
        model.input_ports.append(Port(name=name, kind=kind, direction="input"))
    for name in _OUTPUT_PORT_RE.findall(text):
        model.output_ports.append(Port(name=name, kind="output", direction="output"))
    model.state_machines.extend(_parse_state_machines(text))


def _repo_root(module_dir: Path) -> "Path | None":
    """Outermost directory holding a ``.git``: a project with library submodules is one model."""
    root = None
    for parent in [module_dir.resolve(), *module_dir.resolve().parents]:
        if (parent / ".git").exists():
            root = parent
    return root


def _scan_scopes(text: str, base: Tuple[str, ...] = ()):
    """Interfaces defined in ``text`` and the imports made outside them.

    Returns ``(interfaces, imports)``: interfaces are ``(qualified name, body)``,
    imports are ``(name, enclosing module path)``.
    """
    interfaces: List[Tuple[str, str]] = []
    imports: List[Tuple[str, Tuple[str, ...]]] = []
    scopes: List[Tuple[str, str, int]] = []  # (kind, name, body start)
    # A fragment (.fppi) is included into a component, so its imports are the component's.
    fragment = not re.search(r"\b(component|topology)\s+\w+\s*\{", text)
    for match in _SCOPE_RE.finditer(text):
        token = match.group(0)
        if token == "{":
            scopes.append(("", "", match.end()))
        elif token == "}":
            if not scopes:
                continue
            kind, name, start = scopes.pop()
            if kind == "interface":
                qualifier = [n for k, n, _ in scopes if k == "module"]
                interfaces.append((".".join(list(base) + qualifier + [name]), text[start:match.start()]))
        elif match.group(3):
            kinds = [k for k, _, _ in scopes]
            if "interface" not in kinds and "topology" not in kinds and (fragment or "component" in kinds):
                imports.append((match.group(3), base + tuple(n for k, n, _ in scopes if k == "module")))
        else:
            scopes.append((match.group(1), match.group(2), match.end()))
    return interfaces, imports


@lru_cache(maxsize=None)
def _interface_index(root: Path) -> Tuple[Tuple[str, str], ...]:
    """(qualified name, body) of every `interface` defined under ``root``."""
    found: Dict[str, str] = {}
    for path in sorted(root.rglob("*.fpp")):
        if any(part.startswith("build-") for part in path.relative_to(root).parts):
            continue
        try:
            text = strip_comments(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if "interface" not in text:
            continue
        for qualified, body in _scan_scopes(text)[0]:
            found.setdefault(qualified, body)
    return tuple(found.items())


def _lookup(name: str, scope: Tuple[str, ...], index: Dict[str, str], scoped: bool) -> "str | None":
    """Qualified name ``name`` refers to from module path ``scope``, as FPP resolves it."""
    for depth in range(len(scope), -1, -1):
        candidate = ".".join(scope[:depth] + (name,))
        if candidate in index:
            return candidate
    if scoped:
        return None
    # An included .fppi carries no module scope: accept only an unambiguous match.
    matches = [q for q in index if q.endswith("." + name)]
    return matches[0] if len(matches) == 1 else None


def _resolve_interfaces(texts: List[str], module_dir: Path) -> Tuple[Dict[str, str], List[str]]:
    """Bodies of the interfaces imported (transitively) by ``texts``, and the imports not found."""
    root = _repo_root(module_dir)
    index = dict(_interface_index(root)) if root is not None else {}
    resolved: Dict[str, str] = {}
    unresolved: List[str] = []
    pending = []
    for text in texts:
        local, imports = _scan_scopes(text)
        for qualified, body in local:
            index.setdefault(qualified, body)
        scoped = bool(re.search(r"\bmodule\s+\w+\s*\{", text))
        pending.extend((name, scope, scoped) for name, scope in imports)
    while pending:
        name, scope, scoped = pending.pop()
        qualified = _lookup(name, scope, index, scoped)
        if qualified is None:
            if name not in unresolved:
                unresolved.append(name)
        elif qualified not in resolved:
            resolved[qualified] = index[qualified]
            inner_scope = tuple(qualified.split(".")[:-1])
            # Imports inside an interface body resolve from the interface's own modules.
            for inner in re.findall(r"^[ \t]*import\s+([\w.]+)", index[qualified], re.MULTILINE):
                pending.append((inner, inner_scope, True))
    return resolved, unresolved


def _dedupe_ports(ports: List[Port]) -> List[Port]:
    seen: Dict[str, Port] = {}
    for port in ports:
        seen.setdefault(port.name, port)
    return list(seen.values())


def load_module_model(module_dir: Path) -> FppModel:
    """Parse every .fpp/.fppi file directly inside ``module_dir`` (recursively,
    excluding test directories)."""
    model = FppModel()
    files = sorted(
        p
        for pattern in ("*.fpp", "*.fppi")
        for p in module_dir.rglob(pattern)
        if not any(
            part.lower() in ("test", "tests", "ut") or part.startswith("build-fprime")
            for part in p.relative_to(module_dir).parts
        )
    )
    texts = []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        model.fpp_files.append(path)
        parse_fpp_text(text, model)
        texts.append(strip_comments(text))
    model.interfaces, model.unresolved_imports = _resolve_interfaces(texts, module_dir)
    for body in model.interfaces.values():
        for kind, name in _INPUT_PORT_RE.findall(body):
            model.input_ports.append(Port(name=name, kind=kind, direction="input"))
        for name in _OUTPUT_PORT_RE.findall(body):
            model.output_ports.append(Port(name=name, kind="output", direction="output"))
    model.input_ports = _dedupe_ports(model.input_ports)
    model.output_ports = _dedupe_ports(model.output_ports)
    model.commands = _dedupe(model.commands)
    model.telemetry = _dedupe(model.telemetry)
    model.events = _dedupe(model.events)
    model.parameters = _dedupe(model.parameters)
    model.records = _dedupe(model.records)
    model.containers = _dedupe(model.containers)
    return model
