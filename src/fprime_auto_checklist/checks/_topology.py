"""Which CI-built deployments instantiate a component.

The deployments are those listed in ``data/ci_deployments.json``; no workflow, shell or
CMake file is read.  FPP is read by the FPP compiler's own parser, never by this module:
each ``.fpp`` file goes through ``fpp-syntax -a`` (``-e`` as well when it has an include,
so the included text stands where the include does), and this module walks the syntax tree
it prints.  ``fpp-syntax`` must be the ``fprime-fpp`` version the F Prime checkout pins.

The walk is strict.  Every member of a translation unit, of a module and of a topology
walked must be a kind listed below; one that is not, a file that does not parse, or a
missing or mismatched ``fpp-syntax`` leaves every deployment read from those checkouts
undecided -- never credited, never "not instantiated".

Only the topology an entry names is walked, with the subtopologies it names.  Evidence
is given only for a module inside an F Prime checkout (see ``framework_root``).  An
external project is read with its library submodules; a copy of F Prime inside it is not
read (the framework comes from the module's checkout).

Names are resolved as FPP resolves them.  Topologies and component instances share one
name group, looked up in the innermost enclosing module first and then outward; the first
module that defines the first part of the name decides, whichever kind it is.

A name defined more than once is evaluated once per definition: the deployment credits
the component when every definition does, does not when none does, and is undecided when
they disagree.  A name that cannot be resolved leaves the deployment undecided.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from . import _git

#: Directories ``fprime-util`` generates; what is in them is produced from the sources read.
_BUILD_DIR_RE = re.compile(r"build-fprime-|build-artifacts$")
FPP_SYNTAX = "fpp-syntax"
#: The requirements.txt line of an F Prime checkout that pins the FPP tools.
_PIN_RE = re.compile(r"^fprime-fpp==(\S+)\s*$", re.MULTILINE)
#: Syntax-tree nodes that define nothing a topology can name.  Their bodies are not walked.
_OTHER_DEFINITIONS = frozenset(
    {
        "def abs type",
        "def alias type",
        "def array",
        "def constant",
        "def enum",
        "def interface",
        "def port",
        "def state machine",
        "def struct",
        "def system",
        "dictionary def alias type",
        "dictionary def array",
        "dictionary def constant",
        "dictionary def enum",
        "dictionary def struct",
        "spec loc",
    }
)
#: Topology members that name no instance to instantiate.
_OTHER_MEMBERS = frozenset(
    {"spec connection graph direct", "spec connection graph pattern", "spec tlm packet set", "spec top port"}
)
INCLUDE_SUFFIX = ".fppi"
_TOPOLOGIES = ("def topology", "def deployment topology")
_QUALIFIED_RE = re.compile(r"\.?\w+(\.\w+)*")
_NAME_RE = re.compile(r"\w+(\.\w+)*")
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
    #: constructs in the body this reader does not know; any makes the topology undecided
    unknown: List[str] = field(default_factory=list)


@dataclass
class Instance:
    type: str  # component type as written
    scope: Tuple[str, ...]  # modules it was written in


@dataclass
class Model:
    #: qualified name -> every topology and component instance defined under it (one name group)
    names: Dict[str, List[object]] = field(default_factory=dict)
    #: qualified component name -> files defining it
    components: Dict[str, Set[Path]] = field(default_factory=dict)
    #: qualified names of the modules
    modules: Set[str] = field(default_factory=set)
    #: what could not be read or was not understood; any leaves every deployment undecided
    unreadable: List[str] = field(default_factory=list)

    def topologies(self, name: str) -> List[Topology]:
        return [d for d in self.names.get(name, []) if isinstance(d, Topology)]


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
        if topologies and not (isinstance(topology, str) and _NAME_RE.fullmatch(topology)):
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


class Unreadable(Exception):
    """FPP that could not be read for certain; the message says what and why."""


def _source_files(root: Path, wanted) -> List[Path]:
    """Files of one checkout whose name ``wanted`` accepts, its library submodules and hidden
    directories included.
    Skipped: ``.git``, a directory named as ``fprime-util`` names its build output or that is
    the ``site-packages`` of a Python virtual environment, in which git tracks no file, and a copy of F Prime below the root (a directory holding
    ``cmake/FPrime.cmake`` and ``Fw/Types``): the framework is read from the module's checkout.
    ``Unreadable`` when git cannot say whether such a directory is build output."""
    found: List[Path] = []
    for directory, names, files in os.walk(root):
        here = Path(directory)
        names[:] = sorted(
            n
            for n in names
            if n != ".git"
            and not ((_BUILD_DIR_RE.match(n) or _site_packages(here / n)) and not _tracked(here / n))
            and not _has_framework_files(here / n)
        )
        found.extend(here / f for f in sorted(files) if wanted(f))
    return found


def _fpp_files(root: Path) -> List[Path]:
    """``.fpp`` files of one checkout: see ``_source_files``."""
    return _source_files(root, lambda name: name.endswith(".fpp"))


_CMAKE_COMMENT_RE = re.compile(r"#[^\n]*")
_CMAKE_COMMAND_RE = re.compile(r"\b([A-Za-z_]\w*)[ \t]*\(")
_LIST_DIR = "${CMAKE_CURRENT_LIST_DIR}/"
_OVERRIDES = "CONFIGURATION_OVERRIDES"
#: Arguments of ``register_fprime_config`` that are not files.
_CONFIG_KEYWORDS = frozenset(
    {
        _OVERRIDES,
        "SOURCES",
        "HEADERS",
        "AUTOCODER_INPUTS",
        "DEPENDS",
        "EXCLUDE_FROM_ALL",
        "STATIC",
        "INTERFACE",
        "CHOOSES_IMPLEMENTATIONS",
        "GLOBAL_IMPLICIT_DEPENDENCY",
        "BASE_CONFIG",
    }
)
_CMAKE_OPEN = frozenset({"if", "foreach", "while", "function", "macro", "block"})
_CMAKE_CLOSE = frozenset({"endif", "endforeach", "endwhile", "endfunction", "endmacro", "endblock"})
_CMAKE_ENTER = frozenset({"include", "add_subdirectory", "add_fprime_subdirectory"})


def _cmake_commands(path: Path) -> List[Tuple[str, List[str], bool]]:
    """``(command, arguments, unconditional)`` for each command of one CMake file, in order.
    ``unconditional`` is false inside ``if``, a loop, a function, a macro or a block, and for
    every command once the nesting is not understood or after a ``return``.  A file not read gives no command."""
    try:
        text = _CMAKE_COMMENT_RE.sub("", path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return []
    commands: List[Tuple[str, List[str], bool]] = []
    depth, position, sound = 0, 0, True
    while True:
        match = _CMAKE_COMMAND_RE.search(text, position)
        if not match:
            return commands
        end, nesting = match.end(), 1
        while end < len(text) and nesting:
            nesting += {"(": 1, ")": -1}.get(text[end], 0)
            end += 1
        name = match.group(1).lower()
        if name in _CMAKE_CLOSE:
            depth -= 1
            sound = sound and depth >= 0
        commands.append((name, [t.strip('"') for t in text[match.end() : end - 1].split()], sound and depth == 0))
        if name in _CMAKE_OPEN:
            depth += 1
        sound = sound and name != "return"  # what follows a return, however nested, may not run
        position = end


def _list_dir_path(cmake: Path, token: str) -> Optional[Path]:
    """The path ``token`` names when written as ``${CMAKE_CURRENT_LIST_DIR}/<path>`` with no
    other variable in it; ``None`` for any other spelling, which is not resolved here."""
    if not token.startswith(_LIST_DIR) or "$" in token[len(_LIST_DIR) :]:
        return None
    return (cmake.parent / token[len(_LIST_DIR) :]).resolve()


def _config_files(cmake: Path) -> Tuple[Set[Path], Set[Path], Set[Path], bool]:
    """``(supplied, overrides, certain, resolved)`` of the ``register_fprime_config`` calls of
    one CMake file: the ``.fpp`` files supplied as configuration, those registered under
    ``CONFIGURATION_OVERRIDES``, those of the overrides registered unconditionally, and whether
    every file under ``CONFIGURATION_OVERRIDES`` was resolved (see ``_list_dir_path``)."""
    supplied: Set[Path] = set()
    overrides: Set[Path] = set()
    certain: Set[Path] = set()
    resolved = True
    for name, arguments, unconditional in _cmake_commands(cmake):
        if name != "register_fprime_config":
            continue
        keyword = ""
        for token in arguments:
            if token in _CONFIG_KEYWORDS:
                keyword = token
                continue
            path = _list_dir_path(cmake, token)
            if path is None:
                resolved = resolved and keyword != _OVERRIDES
            elif path.name.endswith(".fpp"):
                (overrides if keyword == _OVERRIDES else supplied).add(path)
                if keyword == _OVERRIDES and unconditional:
                    certain.add(path)
    return supplied, overrides, certain, resolved


def _build_root(project: Path, topologies: Sequence[Path]) -> Optional[Path]:
    """The ``CMakeLists.txt`` of the build the topology files belong to: that of the nearest
    directory above each, within ``project``, that includes ``FPrime.cmake``.  ``None`` when
    there is no topology file, one has no such directory, or they do not agree."""
    found: Set[Path] = set()
    for topology in topologies:
        for directory in topology.resolve().parents:
            cmake = directory / "CMakeLists.txt"
            if any(
                name == "include" and arguments and arguments[0].endswith("/FPrime.cmake")
                for name, arguments, _ in _cmake_commands(cmake)
            ):
                found.add(cmake)
                break
            if directory == project.resolve() or project.resolve() not in directory.parents:
                return None
    return found.pop() if len(found) == 1 else None


def _built(root: Path) -> Set[Path]:
    """CMake files a build starting at ``root`` reads for certain: those entered by an
    unconditional ``include``, ``add_subdirectory`` or ``add_fprime_subdirectory`` whose path
    is resolved (see ``_list_dir_path``), from ``root`` on."""
    seen: Set[Path] = set()
    pending = [root.resolve()]
    while pending:
        cmake = pending.pop()
        if cmake in seen or not cmake.is_file():
            continue
        seen.add(cmake)
        for name, arguments, unconditional in _cmake_commands(cmake):
            if name in _CMAKE_ENTER and unconditional and arguments:
                path = _list_dir_path(cmake, arguments[0])
                if path is not None and path.name != "FPrime.cmake":
                    pending.append(path / "CMakeLists.txt" if path.is_dir() else path)
    return seen


def _overridden(project: Path, framework: Path, topologies: Sequence[Path]) -> Set[Path]:
    """Configuration ``.fpp`` files the build of the deployment whose topology files are
    ``topologies`` does not read, because ``project`` registers a file of the same name under
    ``CONFIGURATION_OVERRIDES``: the build copies the override over the file a configuration
    module supplied (cmake/config_assembler.cmake).

    A file is given only when it is certain: the override is registered unconditionally in a
    CMake file the deployment's build reads for certain (``_built``), it is the only override
    of that name anywhere in the project, every override of the project is resolved, and
    exactly one configuration module, of the project or of ``framework``, supplies that name.
    Otherwise which file the build reads is not known and both stay read."""
    if project.resolve() == framework.resolve():
        return set()
    root = _build_root(project, topologies)
    if root is None:
        return set()
    built = _built(root)
    supplied: Set[Path] = set()
    overrides: Set[Path] = set()
    certain: Set[Path] = set()
    for cmake in _source_files(project, lambda name: name == "CMakeLists.txt" or name.endswith(".cmake")):
        found = _config_files(cmake)
        if not found[3]:
            return set()
        supplied |= found[0]
        overrides |= found[1]
        if cmake.resolve() in built:
            certain |= found[2]
    for cmake in _source_files(framework, lambda name: name == "CMakeLists.txt"):
        supplied |= _config_files(cmake)[0]
    replaced: Set[Path] = set()
    for override in certain:
        same = [o for o in overrides if o.name == override.name]
        targets = [s for s in supplied - overrides if s.name == override.name]
        if len(same) == 1 and len(targets) == 1 and override.is_file():
            replaced.add(targets[0])
    return replaced


def _site_packages(directory: Path) -> bool:
    """Whether ``directory`` is ``<environment>/lib/python*/site-packages`` of a Python virtual
    environment: ``pyvenv.cfg`` there is a regular file with a ``home =`` line and ``bin/python``
    exists.  What ``pip`` installed there is not a source of the project."""
    if directory.name != "site-packages" or directory.is_symlink():
        return False
    python, environment = directory.parent, directory.parent.parent.parent
    if not re.fullmatch(r"python\d+(\.\d+)?", python.name) or python.parent.name != "lib":
        return False
    config = environment / "pyvenv.cfg"
    if config.is_symlink() or not config.is_file() or not (environment / "bin" / "python").is_file():
        return False
    try:
        text = config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return re.search(r"^home[ \t]*=[ \t]*\S", text, re.MULTILINE) is not None


def _tracked(directory: Path) -> bool:
    """Whether git tracks a file below ``directory``, in the repository or submodule holding it."""
    try:
        done = _git.run(["-C", str(directory), "ls-files", "--", "."])
    except (OSError, subprocess.SubprocessError) as error:
        raise Unreadable(f"git could not be asked whether {directory} is build output: {error}") from error
    if done.returncode != 0:
        lines = done.stderr.strip().splitlines()
        raise Unreadable(
            f"git could not say whether {directory} is build output: {lines[-1] if lines else 'no message'}"
        )
    return bool(done.stdout.strip())


def missing_submodules(root: Path) -> List[str]:
    """Paths ``.gitmodules`` of ``root`` names that are not checked out."""
    try:
        text = (root / ".gitmodules").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    paths = re.findall(r"^\s*path\s*=\s*(\S+)\s*$", text, re.MULTILINE)
    return [p for p in paths if not (root / p / ".git").exists()]


Node = Tuple[str, list]  # (label, children)


def fpp_syntax(framework: Path) -> str:
    """The ``fpp-syntax`` to read FPP with: on ``PATH`` or beside this interpreter, and of the
    ``fprime-fpp`` version ``<framework>/requirements.txt`` pins.  ``Unreadable`` otherwise."""
    try:
        pins = set(_PIN_RE.findall((framework / "requirements.txt").read_text(encoding="utf-8", errors="replace")))
    except OSError:
        pins = set()
    if len(pins) != 1:
        problem = "does not pin fprime-fpp" if not pins else f"pins fprime-fpp to {' and '.join(sorted(pins))}"
        raise Unreadable(f"{framework / 'requirements.txt'} {problem}, so FPP cannot be read")
    pinned = pins.pop()
    tool = shutil.which(FPP_SYNTAX) or shutil.which(FPP_SYNTAX, path=str(Path(sys.executable).parent))
    if tool is None:
        raise Unreadable(f"{FPP_SYNTAX} (fprime-fpp=={pinned}) is not installed, so FPP cannot be read")
    try:
        banner = subprocess.run([tool, "--help"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        banner = ""
    version = banner.split("\n", 1)[0].strip()
    if version != f"{FPP_SYNTAX} v{pinned}":
        raise Unreadable(
            f"{tool} is {version or 'of unknown version'}; {framework} pins fprime-fpp=={pinned}, "
            "so FPP cannot be read"
        )
    return tool


def syntax_tree(tool: str, path: Path, expand: bool = False) -> List[Node]:
    """The syntax tree ``fpp-syntax -a`` prints for ``path``; ``-e`` replaces includes by their text."""
    command = [tool, "-a"] + (["-e"] if expand else []) + [str(path)]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as error:
        raise Unreadable(f"{path} could not be parsed: {error}") from error
    if done.returncode != 0:
        lines = (done.stderr or done.stdout).strip().splitlines()
        raise Unreadable(f"{path} does not parse: {lines[-1].strip() if lines else 'no message'}")
    return tree(done.stdout)


def tree(text: str) -> List[Node]:
    """The nodes of an ``fpp-syntax -a`` listing: one per line, a child two columns deeper than
    its parent.  A line more than two columns deeper than the node before it is the next line
    of a multi-line string, and an ``@`` line is an annotation: neither is a node."""
    roots: List[Node] = []
    stack: List[list] = [roots]  # stack[d] receives the nodes at depth d
    for line in text.splitlines():
        label = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if not label or indent > 2 * (len(stack) - 1):
            continue
        if indent % 2:
            raise Unreadable(f"syntax tree line not understood: {line!r}")
        if label.startswith("@"):
            continue
        node: Node = (label, [])
        del stack[indent // 2 + 1 :]
        stack[-1].append(node)
        stack.append(node[1])
    return roots


def _value(children: list, kind: str, what: str) -> str:
    """The text after ``kind`` in the one child that starts with it."""
    found = [label[len(kind) :] for label, _ in children if label.startswith(kind)]
    if len(found) != 1 or not found[0]:
        raise Unreadable(f"{what} without exactly one {kind.strip()!r}")
    return found[0]


def _includes(nodes: list) -> List[str]:
    """The paths the ``include`` specifiers under ``nodes`` name.  One that is not exactly a
    one-line ``file <path>`` is not understood."""
    found = []
    for label, children in nodes:
        if label == "spec include":
            if len(children) != 1 or children[0][1] or not children[0][0].startswith("file "):
                raise Unreadable(f"include not understood: {[c[0] for c in children]}")
            found.append(children[0][0][len("file ") :])
        found.extend(_includes(children))
    return found


def _define(nodes: list, modules: Tuple[str, ...], path: Path, model: Model) -> None:
    """Record what the members ``nodes`` of a translation unit or module define.  A member of
    a kind not listed is not skipped: it makes the model unreadable."""
    for label, children in nodes:
        if label == "def module":
            name = _value(children, "ident ", "module")
            model.modules.add(".".join(modules + (name,)))
            _define([c for c in children if not c[0].startswith("ident ")], modules + (name,), path, model)
        elif label == "def component":
            name = _value(children, "ident ", "component")
            model.components.setdefault(".".join(modules + (name,)), set()).add(path)
        elif label == "def component instance":
            name = _value(children, "ident ", "component instance")
            kind = _value(children, "component qual ident ", f"instance {name}")
            model.names.setdefault(".".join(modules + (name,)), []).append(Instance(kind, modules))
        elif label in _TOPOLOGIES:
            topology = Topology(".".join(modules + (_value(children, "ident ", "topology"),)), path, modules)
            for member, parts in children:
                if member == "spec interface instance" and len(parts) == 1 and parts[0][0].startswith("qual ident "):
                    topology.refs.append(("instance", parts[0][0][len("qual ident ") :]))
                elif not (member.startswith("ident ") or member == "implements" or member in _OTHER_MEMBERS):
                    topology.unknown.append(member)
            model.names.setdefault(topology.name, []).append(topology)
        elif label not in _OTHER_DEFINITIONS:
            raise Unreadable(f"{path} holds {label!r}, which this reader does not handle")


def _include_only(target: Path, source: Path) -> None:
    """Only a ``.fppi`` is known to be read through its include alone.  Whether any other file
    is a source of the build as well cannot be told, so it is not guessed."""
    if target.suffix != INCLUDE_SUFFIX:
        raise Unreadable(
            f"{source} includes {target}, which is not a {INCLUDE_SUFFIX} file: whether it is also read "
            "on its own is not known"
        )


def _nested_includes(target: Path, tool: str, included: Set[Path]) -> None:
    """Add what ``target``, itself included, includes in turn.  A file without the word has no
    include; one with it must parse on its own, or what it includes is not known."""
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise Unreadable(f"included file {target} cannot be read") from error
    if "include" not in text:
        return
    for name in _includes(syntax_tree(tool, target)):
        inner = (target.parent / name).resolve()
        _include_only(inner, target)
        if inner not in included:
            included.add(inner)
            _nested_includes(inner, tool, included)


def _read(paths: List[Path], model: Model, tool: str) -> None:
    """Add what ``paths`` define to ``model``.  A file another one includes is not read on its
    own as well: its definitions belong where it is included.  Anything not read for certain
    is noted in ``model.unreadable``."""

    def one(path: Path):
        try:
            nodes = syntax_tree(tool, path)
            names = _includes(nodes)
            return (syntax_tree(tool, path, expand=True) if names else nodes), names
        except Unreadable as error:
            return error, []

    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
        results = list(pool.map(one, paths))
    included: Set[Path] = set()
    for path, (nodes, names) in zip(paths, results):
        try:
            for name in names:
                target = (path.parent / name).resolve()
                _include_only(target, path)
                if target not in included:
                    included.add(target)
                    _nested_includes(target, tool, included)
        except Unreadable as error:
            model.unreadable.append(str(error))
    for path, (nodes, _) in zip(paths, results):
        try:
            if path in included:  # e.g. through a symbolic link named .fpp
                raise Unreadable(f"{path} is included by another file and is also a source read on its own")
            if isinstance(nodes, Unreadable):
                raise nodes
            _define(nodes, (), path, model)
        except Unreadable as error:
            model.unreadable.append(str(error))


def load(tool: str, *roots: Path, topologies: Sequence[Path] = ()) -> Model:
    """The model of the ``.fpp`` files below ``roots``.  With a project and the framework it
    builds against as ``roots`` and the topology files of one deployment of the project as
    ``topologies``, the files that deployment's build replaces are left out (``_overridden``)."""
    model = Model()
    paths: List[Path] = []
    for root in roots:
        try:
            files = _fpp_files(root)
        except Unreadable as error:
            model.unreadable.append(str(error))
            continue
        for path in files:
            if path.resolve() not in paths:
                paths.append(path.resolve())
    if len(roots) == 2:  # a project and the framework it builds against
        try:
            replaced = _overridden(roots[0], roots[1], topologies)
        except Unreadable as error:
            model.unreadable.append(str(error))
            replaced = set()
        paths = [p for p in paths if p not in replaced]
    _read(paths, model, tool)
    return model


def _resolve(name: str, scope: Tuple[str, ...], known, modules: Set[str]) -> Optional[str]:
    """The qualified name ``name`` denotes when written in the modules ``scope``, by FPP's rule:
    the innermost enclosing module that defines the first part of the name (as a module, or as
    a member of the name group ``known``) decides, and the rest is looked up inside it with no
    way back out.  ``None`` when it denotes nothing in ``known`` or is not a plain ``a.b.c``."""
    if not _QUALIFIED_RE.fullmatch(name):
        return None
    if name.startswith("."):  # absolute: looked up from the top, nowhere else
        return name[1:] if name[1:] in known else None
    parts = tuple(name.split("."))
    for depth in range(len(scope), -1, -1):
        head = ".".join(scope[:depth] + parts[:1])
        if len(parts) == 1 and head in known:
            return head
        if head in modules or head in known:
            full = ".".join(scope[:depth] + parts)
            return full if len(parts) > 1 and head in modules and full in known else None
    return None


def component_names(module: Path, tool: str) -> Dict[str, Set[Path]]:
    """Qualified names of the components the module directory defines, with their files.
    ``Unreadable`` when one of its files is not read for certain."""
    model = Model()
    _read([p.resolve() for p in sorted(module.glob("*.fpp"))], model, tool)
    if model.unreadable:
        raise Unreadable(model.unreadable[0])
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

    def is_component(definition: Instance) -> str:
        component = _resolve(definition.type, definition.scope, model.components, model.modules)
        if component is None:
            problems.append(f"component {definition.type} is not defined in a file read")
            return UNDECIDED
        if component not in components:
            return NO
        if model.components[component] != components[component]:
            problems.append(f"component {component} is defined in more than one place")
            return UNDECIDED
        return YES

    def walk(node: Topology, seen: Tuple[str, ...]) -> Tuple[str, List[str]]:
        # ``instance X`` and ``import X`` name a component instance or a topology: one name group.
        undecided = False
        if node.unknown:
            problems.append(f"topology {node.name} holds something not understood: {node.unknown[0]}")
            undecided = True
        found: Optional[List[str]] = None
        for _, ref in node.refs:
            name = _resolve(ref, node.scope, model.names, model.modules)
            if name is None:
                problems.append(f"{ref}, named by {node.name}, is not defined in a file read")
                undecided = True
                continue
            if name in seen:
                continue
            results = [
                (is_component(d), [name]) if isinstance(d, Instance) else walk(d, seen + (name,))
                for d in model.names[name]
            ]
            kinds = "instance" if all(isinstance(d, Instance) for d in model.names[name]) else "topology"
            verdict = together(f"{kinds} {name}", [r[0] for r in results])
            if verdict == YES and found is None:
                found = [node.name] + results[0][1]
            undecided |= verdict == UNDECIDED
        # Something not understood in this topology outweighs a credit; a doubt about another
        # name does not take away an instance that is the component whichever way it resolves.
        if found is not None and not node.unknown:
            return YES, found
        return (UNDECIDED if undecided else NO), []

    if model.unreadable:
        return UNDECIDED, [], list(model.unreadable)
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
    if not any(module.glob("*.fpp")):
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
    try:
        tool = fpp_syntax(framework)
        components = component_names(module, tool)
    except Unreadable as error:
        evidence.unavailable.append(str(error))
        return evidence
    if not components:
        return evidence
    directory = projects_dir(projects)
    models: Dict[Tuple[Path, Tuple[Path, ...]], Model] = {}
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
        key = (root, tuple(files))
        if key not in models:
            models[key] = load(tool, root, framework, topologies=files)
        model = models[key]
        if model.unreadable:
            more = f" (+{len(model.unreadable) - 1} more)" if len(model.unreadable) > 1 else ""
            evidence.unavailable.append(f"{deployment.name}: {model.unreadable[0]}{more}")
            continue
        definitions = model.topologies(deployment.topology)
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
