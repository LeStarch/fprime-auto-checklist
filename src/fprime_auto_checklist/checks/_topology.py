"""Which CI-built deployments instantiate a component.

The deployments are those listed in ``data/ci_deployments.json``; no workflow, shell or
CMake file is read.  For each listed deployment the tool reads its topology FPP files,
follows ``instance`` and ``import`` statements into the subtopologies they name, and
matches instances by the fully-qualified type of the component, resolving names through
the enclosing modules as FPP does.

Only the topology an entry names is walked, with the subtopologies it imports.  Evidence
is given only for a module inside an F Prime checkout (see ``framework_root``).  ``.fppi``
files are not read.  An external project is read with its library submodules; a copy of
F Prime inside it is not read (the framework comes from the module's checkout).

A name defined more than once is evaluated once per definition: the deployment credits
the component when every definition does, does not when none does, and is undecided when
they disagree.  A name that resolves to nothing also leaves the deployment undecided,
unless something else it names credits the component for certain.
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
    r"\bstate\s+machine\s+instance\b"  # a component's state machine instance: not a component instance
    r"|\b(?P<scope>module|component|interface)\s+(?P<scoped>\w+)\s*\{"
    r"|\b(?:deployment\s+)?topology\s+(?P<topology>\w+)\s*\{"
    r"|\binstance\s+\$?(?P<defined>\w+)\s*:\s*(?P<type>[\w.$]+)"
    r"|\b(?P<ref>instance|import)\s+(?P<name>[\w.$]+)"
    r"|[{}]"
)
_QUALIFIED_RE = re.compile(r"\w+(\.\w+)*")
#: What marks a directory as an F Prime checkout (all three must be there).
FRAMEWORK_MARKERS = (".git", "cmake/FPrime.cmake", "Fw/Types")
CATALOG = Path(__file__).resolve().parent.parent / "data" / "ci_deployments.json"
PROJECTS_ENV = "FPRIME_AUTO_CHECKLIST_PROJECTS"
FRAMEWORK = "nasa/fprime"


@dataclass
class Topology:
    name: str  # qualified
    path: Path
    scope: Tuple[str, ...]
    #: ("instance" | "import", name as written)
    refs: List[Tuple[str, str]] = field(default_factory=list)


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
    #: qualified name of the deployment topology; the only one walked
    topology: str = ""
    #: the events that start the workflow(s), e.g. ("pull_request", "schedule")
    trigger: Tuple[str, ...] = ("pull_request",)

    def label(self) -> str:
        where = "" if self.repository == FRAMEWORK else f" of {self.repository}"
        text = f"deployment {self.name}{where}, built by nasa/fprime workflow {', '.join(self.workflows)}"
        if "pull_request" not in self.trigger:
            text += f" (not run on pull requests; started by: {', '.join(self.trigger)})"
        return text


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
        topology, trigger = entry.get("topology", ""), entry["trigger"]
        if topologies and not (isinstance(topology, str) and _QUALIFIED_RE.fullmatch(topology)):
            raise ValueError(f"deployment list: {name}: topology must be the qualified name of the deployment topology")
        if not (isinstance(trigger, list) and trigger and all(isinstance(t, str) and t for t in trigger)):
            raise ValueError(f"deployment list: {name}: trigger must list the events that start the workflow")
        deployments.append(
            Deployment(
                name,
                repository,
                tuple(workflows),
                tuple(topologies),
                hardware,
                str(entry.get("ref", "")),
                str(entry.get("platform", "")),
                topology or "",
                tuple(trigger),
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


def framework_root(module: Path) -> Optional[Path]:
    """The F Prime checkout holding ``module``: its nearest ancestor that has every one of
    ``FRAMEWORK_MARKERS`` (a ``.git``, ``cmake/FPrime.cmake`` and the ``Fw/Types`` directory)."""
    for parent in module.resolve().parents:
        if is_framework(parent):
            return parent
    return None


def is_framework(root: Path) -> bool:
    return (root / ".git").exists() and _has_framework_files(root)


def _has_framework_files(root: Path) -> bool:
    return (root / "cmake" / "FPrime.cmake").is_file() and (root / "Fw" / "Types").is_dir()


def _fpp_files(root: Path) -> List[Path]:
    """FPP files of one checkout, its library submodules included.  Build caches and hidden
    directories are skipped, and so is a copy of F Prime below the root (a directory holding
    ``cmake/FPrime.cmake`` and ``Fw/Types``): the framework is read from the module's checkout."""
    found: List[Path] = []
    for directory, names, files in os.walk(root):
        here = Path(directory)
        names[:] = sorted(n for n in names if not n.startswith(("build-", ".")) and not _has_framework_files(here / n))
        found.extend(here / f for f in sorted(files) if f.endswith(".fpp"))
    return found


def missing_submodules(root: Path) -> List[str]:
    """Paths ``.gitmodules`` of ``root`` names that are not checked out."""
    try:
        text = (root / ".gitmodules").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    paths = re.findall(r"^\s*path\s*=\s*(\S+)\s*$", text, re.MULTILINE)
    return [p for p in paths if not (root / p / ".git").exists()]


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
        elif match.group("scope"):
            scopes.append((match.group("scope"), match.group("scoped")))
            if match.group("scope") == "component":
                model.components.setdefault(".".join(modules + (match.group("scoped"),)), set()).add(path)
        elif match.group("topology"):
            scopes.append(("topology", match.group("topology")))
            current = Topology(".".join(modules + (match.group("topology"),)), path, modules)
            model.topologies.setdefault(current.name, []).append(current)
        elif match.group("defined"):
            # A component instance is defined in a module (or at the top of a file), nowhere else.
            if len(modules) == len(scopes):
                model.instances.setdefault(".".join(modules + (match.group("defined"),)), []).append(
                    (match.group("type").replace("$", ""), modules)
                )
        elif match.group("ref") and current is not None and scopes and scopes[-1][0] == "topology":
            current.refs.append((match.group("ref"), match.group("name").replace("$", "")))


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


YES, NO, UNDECIDED = "yes", "no", "undecided"


def instance_of(
    model: Model, top: Topology, components: Dict[str, Set[Path]]
) -> Tuple[str, List[str], List[str]]:
    """``(verdict, [topology, subtopology, ..., instance], problems)`` for the topology ``top``.

    ``yes``: ``top`` reaches an instance of one of ``components``, directly or through the
    topologies it names, whichever definition of each name is the real one; the chain is given.
    ``no``: it reaches none, whichever definition is the real one.  ``undecided``: the
    definitions disagree, or a name resolves to nothing; ``problems`` says which.

    The instance's type is resolved against every component known, and only then compared:
    ``Foo`` written in module ``A`` is ``A.Foo`` when that exists, never another module's ``Foo``.
    """
    problems: List[str] = []

    def together(name: str, verdicts: List[str]) -> str:
        """One verdict for a name from the verdict of each of its definitions."""
        if all(v == YES for v in verdicts):
            return YES
        if all(v == NO for v in verdicts):
            return NO
        if UNDECIDED not in verdicts:
            problems.append(f"{name} is defined {len(verdicts)} times and only some definitions use the component")
        return UNDECIDED

    def is_component(written: str, scope: Tuple[str, ...]) -> str:
        component = _resolve(written, scope, model.components)
        if component not in components:
            return NO
        if model.components[component] != components[component]:
            problems.append(f"component {component} is defined in more than one place")
            return UNDECIDED
        return YES

    def walk(node: Topology, seen: Tuple[str, ...]) -> Tuple[str, List[str]]:
        # ``import T`` names a topology; ``instance X`` names a component instance or a topology.
        subtopologies = []
        undecided = False
        for kind, ref in node.refs:
            instance = _resolve(ref, node.scope, model.instances) if kind == "instance" else None
            if instance is None:
                subtopologies.append(ref)
                continue
            verdict = together(f"instance {instance}", [is_component(*d) for d in model.instances[instance]])
            if verdict == YES:
                return YES, [node.name, instance]
            undecided |= verdict == UNDECIDED
        for ref in subtopologies:
            sub = _resolve(ref, node.scope, model.topologies)
            if sub is None:
                problems.append(f"{ref}, named by {node.name}, is not defined in a file read")
                undecided = True
            elif sub not in seen:
                results = [walk(definition, seen + (sub,)) for definition in model.topologies[sub]]
                verdict = together(f"topology {sub}", [r[0] for r in results])
                if verdict == YES:
                    return YES, [node.name] + results[0][1]
                undecided |= verdict == UNDECIDED
        return (UNDECIDED if undecided else NO), []

    verdict, chain = walk(top, (top.name,))
    return verdict, chain, problems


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

    Nothing is credited unless ``framework`` (by default the nearest ancestor of the module that
    qualifies) is an F Prime checkout by ``FRAMEWORK_MARKERS`` and holds the module.
    """
    evidence = Evidence()
    components = component_names(module)
    if not components:
        return evidence
    if framework is None:
        framework = framework_root(module)
    markers = ", ".join(FRAMEWORK_MARKERS)
    if framework is None:
        evidence.unavailable.append(
            f"{module} is not inside an F Prime checkout (no directory above it holds {markers}), "
            "so the list of CI-built deployments does not apply"
        )
        return evidence
    framework = framework.resolve()
    if not is_framework(framework) or framework not in module.resolve().parents:
        evidence.unavailable.append(
            f"{framework} is not an F Prime checkout holding {module} (it must hold {markers}), "
            "so the list of CI-built deployments does not apply"
        )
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
        definitions = model.topologies.get(deployment.topology, [])
        if len(definitions) != 1 or definitions[0].path not in {f.resolve() for f in files}:
            evidence.unavailable.append(
                f"{deployment.name}: topology {deployment.topology} is defined {len(definitions)} times"
                if len(definitions) > 1
                else f"{deployment.name}: topology {deployment.topology} not found in {', '.join(deployment.topologies)}"
            )
            continue
        verdict, chain, problems = instance_of(model, definitions[0], components)
        if verdict == UNDECIDED:
            more = f" (+{len(problems) - 1} more)" if len(problems) > 1 else ""
            absent = missing_submodules(root) if any("is not defined in a file read" in p for p in problems) else []
            where = f"; submodules of {root} not checked out: {', '.join(absent)}" if absent else ""
            evidence.unavailable.append(f"{deployment.name}: {problems[0]}{more}{where}")
        if verdict != YES:
            continue
        via = f" through {' -> '.join(chain[1:-1])}" if len(chain) > 2 else ""
        line = f"instance {chain[-1]}{via} in {deployment.label()}"
        evidence.built.append(line)
        if deployment.hardware:
            platform = f" and run on hardware ({deployment.platform})" if deployment.platform else " and run on hardware"
            evidence.hardware.append(line + platform)
    return evidence
