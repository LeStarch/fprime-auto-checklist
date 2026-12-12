"""Which CI-built deployments instantiate a component.

The deployments are those listed in ``data/ci_deployments.json``; no workflow, shell or
CMake file is read.  For each listed deployment the tool reads its topology FPP files,
follows ``instance`` and ``import`` statements into the subtopologies they name, and
matches instances by the fully-qualified type of the component, resolving names through
the enclosing modules as FPP does.  ``include`` files are read as files of their own,
not spliced in.  A name defined more than once is not resolved.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from ._fpp import strip_comments_and_strings

_TOKEN_RE = re.compile(
    r"\b(module|component|interface)\s+(\w+)\s*\{"
    r"|\b(deployment\s+)?topology\s+(\w+)\s*\{"
    r"|\binstance\s+\$?(\w+)\s*:\s*([\w.$]+)"
    r"|\b(instance|import)\s+([\w.$]+)"
    r"|[{}]"
)
CATALOG = Path(__file__).resolve().parent.parent / "data" / "ci_deployments.json"
PROJECTS_ENV = "FPRIME_AUTO_CHECKLIST_PROJECTS"
FRAMEWORK = "nasa/fprime"


@dataclass
class Topology:
    name: str  # qualified
    path: Path
    deployment: bool
    scope: Tuple[str, ...]
    refs: List[str] = field(default_factory=list)


@dataclass
class Model:
    #: qualified name -> every definition read; a name with more than one is ambiguous
    topologies: Dict[str, List[Topology]] = field(default_factory=dict)
    #: qualified instance name -> (component type as written, module scope it was written in)
    instances: Dict[str, List[Tuple[str, Tuple[str, ...]]]] = field(default_factory=dict)
    #: qualified component name -> files defining it
    components: Dict[str, Set[Path]] = field(default_factory=dict)


@dataclass
class Deployment:
    name: str
    repository: str
    workflows: Tuple[str, ...]
    topologies: Tuple[str, ...]
    hardware: bool
    ref: str = ""
    platform: str = ""

    def label(self) -> str:
        where = "" if self.repository == FRAMEWORK else f" of {self.repository}"
        return f"deployment {self.name}{where}, built by nasa/fprime workflow {', '.join(self.workflows)}"


@dataclass
class Evidence:
    #: one line per listed deployment that instantiates the component
    built: List[str] = field(default_factory=list)
    #: the subset that runs on hardware
    hardware: List[str] = field(default_factory=list)
    #: listed deployments that could not be read, with the reason
    unavailable: List[str] = field(default_factory=list)


def load_catalog(path: Path = CATALOG) -> List[Deployment]:
    """The listed deployments.  A malformed entry is an error: evidence must not rest on a guess."""
    entries = json.loads(path.read_text(encoding="utf-8"))["deployments"]
    deployments = []
    for entry in entries:
        name, repository, hardware = entry["name"], entry["repository"], entry["hardware"]
        workflows, topologies = entry["workflows"], entry["topologies"]
        if not (isinstance(name, str) and name and isinstance(repository, str) and repository.count("/") == 1):
            raise ValueError(f"deployment list: bad name or repository in {entry!r}")
        if not isinstance(hardware, bool):
            raise ValueError(f"deployment list: {name}: hardware must be true or false")
        for key, values in (("workflows", workflows), ("topologies", topologies)):
            if not isinstance(values, list) or not all(isinstance(v, str) and v for v in values):
                raise ValueError(f"deployment list: {name}: {key} must be a list of paths")
        if not workflows:
            raise ValueError(f"deployment list: {name}: no workflow named")
        if any(Path(t).is_absolute() or ".." in Path(t).parts for t in topologies):
            raise ValueError(f"deployment list: {name}: topology paths must stay inside the repository")
        deployments.append(
            Deployment(
                name,
                repository,
                tuple(workflows),
                tuple(topologies),
                hardware,
                str(entry.get("ref", "")),
                str(entry.get("platform", "")),
            )
        )
    return deployments


def projects_dir(given: Optional[Path] = None) -> Path:
    """Where checkouts of the external projects are looked for: ``<dir>/<repository name>``."""
    if given is not None:
        return given
    if os.environ.get(PROJECTS_ENV):
        return Path(os.environ[PROJECTS_ENV])
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "fprime-auto-checklist" / "projects"


def _fpp_files(root: Path) -> List[Path]:
    """FPP files of one checkout; build caches, hidden directories and nested checkouts are skipped."""
    found: List[Path] = []
    for directory, names, files in os.walk(root):
        here = Path(directory)
        names[:] = sorted(
            n for n in names if not n.startswith(("build-", ".")) and not (here / n / ".git").exists()
        )
        found.extend(here / f for f in sorted(files) if f.endswith((".fpp", ".fppi")))
    return found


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
                model.components.setdefault(".".join(modules + (match.group(2),)), set()).add(path)
        elif match.group(4):
            scopes.append(("topology", match.group(4)))
            current = Topology(".".join(modules + (match.group(4),)), path, bool(match.group(3)), modules)
            model.topologies.setdefault(current.name, []).append(current)
        elif match.group(5):
            if current is None:
                model.instances.setdefault(".".join(modules + (match.group(5),)), []).append(
                    (match.group(6).replace("$", ""), modules)
                )
        elif current is not None and scopes and scopes[-1][0] == "topology":
            current.refs.append(match.group(8).replace("$", ""))


def load(*roots: Path) -> Model:
    model = Model()
    seen: Set[Path] = set()
    for root in roots:
        for path in _fpp_files(root):
            real = path.resolve()
            if real in seen:
                continue
            seen.add(real)
            try:
                parse(path.read_text(encoding="utf-8", errors="replace"), real, model)
            except OSError:
                continue
    return model


def _resolve(name: str, scope: Tuple[str, ...], known) -> Optional[str]:
    """The qualified name ``name`` denotes when written inside ``scope``: innermost module first."""
    for depth in range(len(scope), -1, -1):
        candidate = ".".join(scope[:depth] + (name,))
        if candidate in known:
            return candidate
    return None


def component_names(module: Path) -> Dict[str, Set[Path]]:
    """Qualified names of the components the module directory defines, with their files."""
    model = Model()
    for path in sorted(module.glob("*.fpp")):
        try:
            parse(path.read_text(encoding="utf-8", errors="replace"), path.resolve(), model)
        except OSError:
            continue
    return model.components


def instance_of(model: Model, top: Topology, components: Dict[str, Set[Path]]) -> Optional[List[str]]:
    """``[topology, subtopology, ..., instance]`` when ``top`` reaches an instance of one of
    ``components``, directly or through the topologies it names.

    The instance's type is resolved against every component known, and only then compared:
    ``Foo`` written in module ``A`` is ``A.Foo`` when that exists, never another module's ``Foo``.
    """

    def matches(instance: str) -> bool:
        definitions = model.instances[instance]
        if len(definitions) != 1:
            return False
        written, scope = definitions[0]
        component = _resolve(written, scope, model.components)
        return component in components and model.components[component] == components[component]

    def walk(node: Topology, seen: Tuple[str, ...]) -> Optional[List[str]]:
        for ref in node.refs:
            instance = _resolve(ref, node.scope, model.instances)
            if instance is not None and matches(instance):
                return [node.name, instance]
        for ref in node.refs:
            sub = _resolve(ref, node.scope, model.topologies)
            if sub is not None and sub not in seen and len(model.topologies[sub]) == 1:
                chain = walk(model.topologies[sub][0], seen + (sub,))
                if chain is not None:
                    return [node.name] + chain
        return None

    return walk(top, (top.name,))


def ci_evidence(
    framework: Optional[Path],
    module: Path,
    projects: Optional[Path] = None,
    catalog: Optional[List[Deployment]] = None,
) -> Evidence:
    """What the listed deployments say about the component(s) of ``module``.

    ``framework`` is the F Prime checkout holding the module: nasa/fprime deployments are read
    from it, and so are the subtopologies an external deployment imports.  An external project
    is read from ``<projects>/<repository name>``; when that is absent it gives no evidence.
    """
    evidence = Evidence()
    components = component_names(module)
    if framework is None or not components:
        return evidence
    directory = projects_dir(projects)
    models: Dict[Path, Model] = {}
    for deployment in load_catalog() if catalog is None else catalog:
        if not deployment.topologies:
            continue
        root = framework if deployment.repository == FRAMEWORK else directory / deployment.repository.split("/")[1]
        files = [root / t for t in deployment.topologies]
        missing = [t for t, f in zip(deployment.topologies, files) if not f.is_file()]
        if not root.is_dir():
            evidence.unavailable.append(f"{deployment.name}: no checkout of {deployment.repository} at {root}")
            continue
        if missing:
            evidence.unavailable.append(f"{deployment.name}: {missing[0]} not found in {root}")
            continue
        if root not in models:
            models[root] = load(root, framework)
        model = models[root]
        wanted = {f.resolve() for f in files}
        for definitions in model.topologies.values():
            if len(definitions) != 1 or definitions[0].path not in wanted:
                continue
            chain = instance_of(model, definitions[0], components)
            if chain is None:
                continue
            via = f" through {' -> '.join(chain[1:-1])}" if len(chain) > 2 else ""
            line = f"instance {chain[-1]}{via} in {deployment.label()}"
            evidence.built.append(line)
            if deployment.hardware:
                platform = f" and run on hardware ({deployment.platform})" if deployment.platform else " and run on hardware"
                evidence.hardware.append(line + platform)
            break
    return evidence
