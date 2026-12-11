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
_ACTION_RE = re.compile(r"^\s*(?:-\s*)?uses:\s*nasa/fprime-actions/(build|run-unit-tests)\b")
_COMMAND_RE = re.compile(r"fprime-util\s+(build|check)\b(.*)")
_WORKDIR_RE = re.compile(r"^\s*(?:-\s*)?working-directory:\s*[\"']?([^\"'#]+?)[\"']?\s*(?:#.*)?$")
_STEP_RE = re.compile(r"^\s*-\s")
_RUN_RE = re.compile(r"^\s*(?:-\s*)?run:\s*[|>]?[-+]?\s*")
_CD_RE = re.compile(r"cd\s+[\"']?([^\"'\s]+)[\"']?\s*$")
_WORKSPACE = "${{ github.workspace }}"
_DEPLOYMENT_CMAKE_RE = re.compile(r"\bregister_fprime_deployment\s*\(")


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


def _within(directory: Path, root: Path) -> bool:
    return root in [directory, *directory.parents]


def _step_builds(lines: List[str], root: Path) -> List[Path]:
    """Directories in which one workflow step runs an F Prime build or unit-test run.

    The step's ``working-directory:`` and the ``cd`` commands before the build give the
    directory.  Only a command that is ``fprime-util build``/``check`` counts (not text that
    mentions it), and not one limited to a ``--target``.  A directory the reader cannot work
    out (an expression other than the workspace) is not counted.
    """
    start: Optional[Path] = root
    action = False
    for line in lines:
        match = _WORKDIR_RE.match(line)
        if match:
            value = match.group(1).strip()
            if value == _WORKSPACE:
                start = root
            elif "$" in value:
                start = None
            else:
                start = (root / value).resolve()
        action |= bool(_ACTION_RE.match(line))
    if start is None or not start.is_dir() or not _within(start, root):
        return []
    found = [start] if action else []
    cwd: Optional[Path] = start
    for line in lines:
        for command in re.split(r"&&|\|\||[;|]", _RUN_RE.sub("", line, count=1)):
            command = command.strip()
            match = _CD_RE.match(command)
            if match:
                target = match.group(1)
                cwd = None if cwd is None or "$" in target else (cwd / target).resolve()
                if cwd is not None and not (cwd.is_dir() and _within(cwd, root)):
                    cwd = None
                continue
            match = _COMMAND_RE.match(command)
            if match and cwd is not None and "--target" not in match.group(2):
                found.append(cwd)
    return found


def ci_projects(root: Path) -> Dict[Path, str]:
    """``{directory: workflow file}`` for the directories in which the repository's CI builds.

    A workflow step builds when it runs ``fprime-util build``/``check`` or uses the
    fprime-actions ``build``/``run-unit-tests`` actions; see ``_step_builds`` for where.
    """
    root = root.resolve()
    builds: Dict[Path, str] = {}
    workflows = root / ".github" / "workflows"
    for workflow in sorted(list(workflows.glob("*.yml")) + list(workflows.glob("*.yaml"))):
        try:
            text = workflow.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        step: List[str] = []
        steps = [step]
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            if _STEP_RE.match(line):
                step = []
                steps.append(step)
            step.append(line)
        for step in steps:
            for directory in _step_builds(step, root):
                builds.setdefault(directory, workflow.name)
    return builds


def built_by(path: Path, root: Path, builds: Dict[Path, str]) -> Optional[str]:
    """The workflow whose build covers the topology file: it builds in the file's directory or
    one above it, inside the same F Prime project."""
    directory = path.resolve().parent
    project = _project_of(directory, root)
    for candidate in [directory, *directory.parents]:
        if candidate in builds and _project_of(candidate, root) == project:
            return builds[candidate]
        if candidate == root:
            break
    return None


def _cmake_text(directory: Path) -> str:
    try:
        text = (directory / "CMakeLists.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def registered(path: Path) -> bool:
    """The FPP file is named, outside a comment, by the ``CMakeLists.txt`` beside it."""
    names = {path.name, f"./{path.name}"} | {
        f"${{{var}}}/{path.name}" for var in ("CMAKE_CURRENT_LIST_DIR", "CMAKE_CURRENT_SOURCE_DIR")
    }
    return any(token in names for token in re.split(r"[\s\"'();]+", _cmake_text(path.parent)))


def is_deployment(top: Topology, model: Model) -> bool:
    """``deployment topology``; in a repository that never uses that keyword, a topology whose
    directory, or the one above it, registers a deployment with CMake."""
    if top.deployment or any(other.deployment for other in model.topologies.values()):
        return top.deployment
    directory = top.path.resolve().parent
    return any(_DEPLOYMENT_CMAKE_RE.search(_cmake_text(d)) for d in (directory, directory.parent))


def _ci_built(root: Path, module: Path, deployments: bool) -> List[str]:
    root = root.resolve()
    components = component_names(module)
    projects = ci_projects(root)
    if not components or not projects:
        return []
    model = load(root)
    lines = []
    for name, chain in sorted(uses(model, components).items()):
        top = model.topologies[name]
        workflow = built_by(top.path, root, projects)
        if is_deployment(top, model) != deployments or workflow is None or not registered(top.path):
            continue
        kind = "deployment" if deployments else "topology"
        via = f" through {' -> '.join(chain[1:-1])}" if len(chain) > 2 else ""
        lines.append(
            f"{kind} {name} ({top.path.resolve().relative_to(root).as_posix()}) instantiates "
            f"{chain[-1]}{via}; built by CI workflow {workflow}"
        )
    return lines


def ci_built_uses(root: Path, module: Path) -> List[str]:
    """Evidence lines, one per CI-built deployment that instantiates the module's component."""
    return _ci_built(root, module, True)


def ci_built_only_as_library(root: Path, module: Path) -> List[str]:
    """CI-built topologies that instantiate the component but are not deployments.

    These do not count as added to a topology; they explain a failure.
    """
    return _ci_built(root, module, False)
