"""Which topologies of a repository instantiate a component, and which of them CI builds.

A regex-level reader like ``_fpp``: it follows ``instance`` and ``import`` statements of a
topology into the subtopologies they name, and resolves names through the enclosing modules
as FPP does.  ``include`` files are read as files of their own, not spliced in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from ._fpp import strip_comments_and_strings

_TOKEN_RE = re.compile(
    r"\b(module|component|interface)\s+(\w+)\s*\{"
    r"|\b(deployment\s+)?topology\s+(\w+)\s*\{"
    r"|\binstance\s+(\w+)\s*:\s*([\w.]+)"
    r"|\b(instance|import)\s+([\w.]+)"
    r"|[{}]"
)
_BUILD_RE = re.compile(r"fprime-util\s+(build|check)\b|nasa/fprime-actions/(build|run-unit-tests)\b")
_WORKDIR_RE = re.compile(r"working-directory:\s*[\"']?([^\"'\s#]+)|\bcd\s+[\"']?([^\"'\s;&|]+)")


@dataclass
class Topology:
    name: str  # qualified
    path: Path
    deployment: bool
    scope: Tuple[str, ...]
    refs: List[str] = field(default_factory=list)


@dataclass
class Model:
    topologies: Dict[str, Topology] = field(default_factory=dict)
    #: qualified instance name -> (component type as written, module scope it was written in)
    instances: Dict[str, Tuple[str, Tuple[str, ...]]] = field(default_factory=dict)
    components: Set[str] = field(default_factory=set)


def _fpp_files(root: Path) -> List[Path]:
    return sorted(
        p
        for pattern in ("*.fpp", "*.fppi")
        for p in root.rglob(pattern)
        if not any(part.startswith(("build-", ".")) for part in p.relative_to(root).parts)
    )


def parse(text: str, path: Path, model: Model) -> None:
    text = strip_comments_and_strings(text)
    scopes: List[Tuple[str, str]] = []  # (kind, name); kind "" for any other brace
    current: Optional[Topology] = None
    for match in _TOKEN_RE.finditer(text):
        token = match.group(0)
        modules = tuple(n for k, n in scopes if k == "module")
        if token == "{":
            scopes.append(("", ""))
        elif token == "}":
            if scopes and scopes.pop()[0] == "topology":
                current = None
        elif match.group(1):
            scopes.append((match.group(1), match.group(2)))
            if match.group(1) == "component":
                model.components.add(".".join(modules + (match.group(2),)))
        elif match.group(4):
            scopes.append(("topology", match.group(4)))
            current = Topology(".".join(modules + (match.group(4),)), path, bool(match.group(3)), modules)
            model.topologies.setdefault(current.name, current)
        elif match.group(5):
            if current is None:
                model.instances.setdefault(".".join(modules + (match.group(5),)), (match.group(6), modules))
        elif current is not None and scopes and scopes[-1][0] == "topology":
            current.refs.append(match.group(8))


def load(root: Path) -> Model:
    model = Model()
    for path in _fpp_files(root):
        try:
            parse(path.read_text(encoding="utf-8", errors="replace"), path, model)
        except OSError:
            continue
    return model


def _resolve(name: str, scope: Tuple[str, ...], known) -> Optional[str]:
    for depth in range(len(scope), -1, -1):
        candidate = ".".join(scope[:depth] + (name,))
        if candidate in known:
            return candidate
    return None


def component_names(module: Path) -> Set[str]:
    """Qualified names of the components the module directory defines."""
    model = Model()
    for path in sorted(module.glob("*.fpp")):
        try:
            parse(path.read_text(encoding="utf-8", errors="replace"), path, model)
        except OSError:
            continue
    return model.components


def uses(model: Model, components: Set[str]) -> Dict[str, List[str]]:
    """``{topology: [topology, subtopology, ..., instance]}`` for every topology that reaches an
    instance of one of ``components``, directly or through the topologies it names."""
    found: Dict[str, List[str]] = {}

    def walk(top: Topology, seen: Tuple[str, ...]) -> Optional[List[str]]:
        for ref in top.refs:
            instance = _resolve(ref, top.scope, model.instances)
            if instance is not None:
                written, scope = model.instances[instance]
                if _resolve(written, scope, components) is not None:
                    return [top.name, instance]
        for ref in top.refs:
            sub = _resolve(ref, top.scope, model.topologies)
            if sub is not None and sub not in seen:
                chain = walk(model.topologies[sub], seen + (sub,))
                if chain is not None:
                    return [top.name] + chain
        return None

    for name, top in model.topologies.items():
        chain = walk(top, (name,))
        if chain is not None:
            found[name] = chain
    return found


def _project_of(path: Path, root: Path) -> Path:
    """Nearest directory at or above ``path`` (within ``root``) holding a ``settings.ini``."""
    for parent in [path, *path.parents]:
        if (parent / "settings.ini").is_file() or parent == root:
            return parent
    return root


def ci_projects(root: Path) -> Dict[Path, str]:
    """``{project directory: workflow file}`` for the F Prime projects the repository's CI builds.

    A workflow that builds (``fprime-util build``/``check`` or the fprime-actions build and
    unit-test actions) builds the project of each directory it names in ``working-directory:``
    or ``cd``, and the repository root.
    """
    projects: Dict[Path, str] = {}
    workflows = root / ".github" / "workflows"
    for workflow in sorted(list(workflows.glob("*.yml")) + list(workflows.glob("*.yaml"))):
        try:
            text = workflow.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        if not _BUILD_RE.search(text):
            continue
        named = {root.resolve()}
        for match in _WORKDIR_RE.finditer(text):
            directory = (root / (match.group(1) or match.group(2))).resolve()
            if directory.is_dir() and root.resolve() in [directory, *directory.parents]:
                named.add(directory)
        for directory in sorted(named):
            projects.setdefault(_project_of(directory, root.resolve()), workflow.name)
    return projects


def registered(path: Path) -> bool:
    """The FPP file is named by the ``CMakeLists.txt`` beside it, so the build autocodes it."""
    cmake = path.parent / "CMakeLists.txt"
    try:
        return path.name in cmake.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def ci_built_uses(root: Path, module: Path) -> List[str]:
    """Evidence lines, one per CI-built topology that instantiates the module's component."""
    root = root.resolve()
    components = component_names(module)
    projects = ci_projects(root)
    if not components or not projects:
        return []
    model = load(root)
    lines = []
    found = uses(model, components)
    # Topologies a deployment found here reaches: those are named by the deployment's own line.
    imported = {link for name, chain in found.items() if model.topologies[name].deployment for link in chain[1:-1]}
    for name, chain in sorted(found.items()):
        top = model.topologies[name]
        workflow = projects.get(_project_of(top.path.resolve().parent, root))
        if workflow is None or not registered(top.path):
            continue
        kind = "deployment" if top.deployment else "topology"
        alone = "" if top.deployment or name in imported else "; no deployment in the repository includes this topology"
        via = f" through {' -> '.join(chain[1:-1])}" if len(chain) > 2 else ""
        lines.append(
            f"{kind} {name} ({top.path.resolve().relative_to(root).as_posix()}) instantiates "
            f"{chain[-1]}{via}; built by CI workflow {workflow}{alone}"
        )
    # Deployments first: they are the stronger evidence.
    return sorted(lines, key=lambda line: not line.startswith("deployment"))
