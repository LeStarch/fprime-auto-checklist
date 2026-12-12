"""Which topologies of a repository instantiate a component, and which of them CI builds.

A regex-level reader like ``_fpp``: it follows ``instance`` and ``import`` statements of a
topology into the subtopologies they name, and resolves names through the enclosing modules
as FPP does.  ``include`` files are read as files of their own, not spliced in.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

import yaml

from ._fpp import strip_comments_and_strings

_TOKEN_RE = re.compile(
    r"\b(module|component|interface)\s+(\w+)\s*\{"
    r"|\b(deployment\s+)?topology\s+(\w+)\s*\{"
    r"|\binstance\s+(\w+)\s*:\s*([\w.]+)"
    r"|\b(instance|import)\s+([\w.]+)"
    r"|[{}]"
)
_ACTION_RE = re.compile(r"^nasa/fprime-actions/build(@|$)")
_HEREDOC_RE = re.compile(r"<<-?\s*[\"']?(\w+)")
_WORKSPACE = "${{ github.workspace }}"
#: Events that run a workflow as CI.  One started only by hand, by a release or by another
#: workflow is not counted.
_CI_EVENTS = {"push", "pull_request", "pull_request_target", "merge_group", "schedule"}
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


_IF_TOKEN_RE = re.compile(r"\s*(&&|\|\||==|!=|<=|>=|<|>|!|\(|\)|,|'(?:[^']|'')*'|[^\s()!&|=<>,']+|.)")
_IF_OPERATORS = (")", "&&", "||", "==", "!=", "<", ">", "<=", ">=", ",")
# Status functions, for the run in which the build is to be counted: one that went well.
_IF_STATUS = {"always": True, "success": True, "failure": False, "cancelled": False}


class _Unknown:
    """A value the run decides.  ``truth`` is set when constants still fix its truth
    (``x && false`` is falsy whatever ``x`` is)."""

    def __init__(self, truth: Optional[bool] = None):
        self.truth = truth


def _truth(value) -> Optional[bool]:
    """GitHub truthiness: ``false``, ``0``, ``-0``, ``''``, ``null`` and NaN are falsy."""
    if isinstance(value, _Unknown):
        return value.truth
    if isinstance(value, float):
        return not (value == 0 or math.isnan(value))
    return bool(value)


def _number(value) -> float:
    """GitHub's coercion to a number, used when the two sides of a comparison differ in type."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, float):
        return value
    text = value.strip()
    if text == "":
        return 0.0
    try:
        return float(int(text, 16)) if text.lower().startswith("0x") else float(text)
    except ValueError:
        return math.nan


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return str(int(value)) if value == int(value) else str(value)
    return value


def _compare(operator: str, left, right):
    """A GitHub comparison of two known values: loose, strings without regard to case."""
    if type(left) is not type(right):
        left, right = _number(left), _number(right)
    if isinstance(left, str):
        left, right = left.lower(), right.lower()
    if left is None:
        left = right = 0.0
    if isinstance(left, float) and (math.isnan(left) or math.isnan(right)):
        return operator == "!="
    return {
        "==": left == right,
        "!=": left != right,
        "<": left < right,
        ">": left > right,
        "<=": left <= right,
        ">=": left >= right,
    }[operator]


def _from_json(text: str):
    try:
        value = json.loads(text)
    except ValueError:
        return _Unknown()
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    return _Unknown()  # an object or an array: not folded


def _call(name: str, arguments: list):
    """A function over literals; anything else is decided by the run."""
    name = name.lower()
    if name in _IF_STATUS:
        return _IF_STATUS[name]
    if any(isinstance(argument, _Unknown) for argument in arguments):
        return _Unknown()
    if name in ("contains", "startswith", "endswith") and len(arguments) == 2:
        whole, part = (_text(argument).lower() for argument in arguments)
        return {"contains": part in whole, "startswith": whole.startswith(part), "endswith": whole.endswith(part)}[name]
    if name == "fromjson" and len(arguments) == 1 and isinstance(arguments[0], str):
        return _from_json(arguments[0])
    return _Unknown()


def _literal(token: str):
    """The value of one GitHub expression literal; ``_Unknown`` for a context value."""
    lowered = token.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    if lowered == "null":
        return None
    if token == "NaN":
        return math.nan
    if token.startswith("'") and token.endswith("'") and len(token) >= 2:
        return token[1:-1].replace("''", "'")
    if re.fullmatch(r"0x[0-9a-f]+|[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?", lowered):
        return _number(lowered)
    return _Unknown()


def _fold(tokens: List[str]):
    """Truth of a GitHub ``if:`` expression where constants alone decide it, else ``None``.

    Literals, ``!``, ``&&``, ``||``, ``==``, ``!=``, ``<``, ``>``, ``<=``, ``>=`` (with
    GitHub's loose comparison: ``0 == ''``, ``null == false``), and ``contains``,
    ``startsWith``, ``endsWith`` and ``fromJSON`` over literals are evaluated.  ``false && x``
    is false and ``true || x`` is true whatever ``x`` is; a context value or any other
    function is unknown.  The status functions take the value they have in a run that went
    well: ``always()`` and ``success()`` are true, ``failure()`` and ``cancelled()`` false,
    since a step that runs only after a failure is not the CI build.
    """
    position = 0

    def peek():
        return tokens[position] if position < len(tokens) else None

    def take():
        nonlocal position
        position += 1
        return tokens[position - 1]

    def operand():
        token = peek()
        if token is None or token in _IF_OPERATORS:
            raise ValueError(token)
        take()
        if token == "(":
            value = either()
            if peek() != ")":
                raise ValueError("(")
            take()
            return value
        if peek() == "(":  # a function call
            take()
            arguments = []
            while peek() != ")":
                arguments.append(either())
                if peek() == ",":
                    take()
                elif peek() != ")":
                    raise ValueError("(")
            take()
            return _call(token, arguments)
        return _literal(token)

    def unary():
        if peek() == "!":
            take()
            truth = _truth(unary())
            return _Unknown() if truth is None else not truth
        return operand()

    def comparison():
        value = unary()
        while peek() in ("==", "!=", "<", ">", "<=", ">="):
            operator = take()
            other = unary()
            unknown = isinstance(value, _Unknown) or isinstance(other, _Unknown)
            value = _Unknown() if unknown else _compare(operator, value, other)
        return value

    def both():  # `a && b` is a when a is falsy, else b
        value = comparison()
        while peek() == "&&":
            take()
            other = comparison()
            first, second = _truth(value), _truth(other)
            if first is False:
                continue
            if first is True:
                value = other
            else:
                value = _Unknown(False if second is False else None)
        return value

    def either():  # `a || b` is a when a is truthy, else b
        value = both()
        while peek() == "||":
            take()
            other = both()
            first, second = _truth(value), _truth(other)
            if first is True:
                continue
            if first is False:
                value = other
            else:
                value = _Unknown(True if second is True else None)
        return value

    result = either()
    if position != len(tokens):
        raise ValueError(peek())
    return _truth(result)


def _disabled(node: dict) -> bool:
    """The ``if:`` of a step or job is false whatever the run's context is.

    Constant expressions are evaluated (``false``, ``${{ false && true }}``, ``x && false``,
    ``!true``, ``1 > 2``, ``contains('a', 'b')``, ``!always()``; see ``_fold``); a condition
    that depends on the run is taken as one that can hold.
    """
    if node.get("if") is None:
        return False
    condition = str(node["if"]).strip()
    match = re.fullmatch(r"\$\{\{(.*)\}\}", condition, re.DOTALL)
    condition = match.group(1).strip() if match else condition
    try:
        return _fold(_IF_TOKEN_RE.findall(condition)) is False
    except (ValueError, IndexError):
        return False  # not an expression this reads


def _commands(script: str):
    """``(command, runs)`` for each command of a shell script, in order.

    ``runs`` is false for a command that a literal ``false &&`` or any ``||`` guards, and for the
    tail of a pipeline.  Heredoc bodies and comments are not commands.  Quotes, ``$( )`` and
    parentheses are kept whole, so a subshell or an ``if``/``for`` body is not read as commands.
    """
    lines: List[str] = []
    tag: Optional[str] = None
    pending = ""
    for raw in script.splitlines():
        if tag is not None:
            if raw.strip() == tag:
                tag = None
            continue
        line = pending + raw.strip()
        pending = ""
        if line.endswith("\\"):
            pending = line[:-1] + " "
            continue
        if line.endswith(("&&", "||", "|")):
            pending = line + " "
            continue
        match = _HEREDOC_RE.search(line)
        if match:
            tag = match.group(1)
        lines.append(line)
    lines.append(pending)
    for line in lines:
        parts: List[Tuple[str, str]] = []  # (operator before, command)
        operator, current, quote, depth, i = ";", "", "", 0, 0
        while i < len(line):
            char = line[i]
            if quote:
                quote = "" if char == quote else quote
            elif char in "\"'":
                quote = char
            elif char in "({":
                depth += 1
            elif char in ")}":
                depth -= 1
            elif char == "#" and depth == 0 and (not current or current[-1].isspace()):
                break
            elif depth == 0 and (char in ";|" or line.startswith("&&", i)):
                parts.append((operator, current.strip()))
                operator = line[i : i + 2] if line[i : i + 2] in ("&&", "||") else char
                current = ""
                i += len(operator)
                continue
            current += char
            i += 1
        parts.append((operator, current.strip()))
        runs = True
        previous = ""
        for operator, command in parts:
            if operator == ";":
                runs = True
            elif operator == "&&":
                runs = runs and previous != "false"
            elif operator == "||":
                runs = False
            if command:
                yield command, runs and operator != "|"
            previous = command


_BUILD_FLAGS = {"-v", "--verbose", "--all"}
_BUILD_FLAGS_WITH_VALUE = {"-j", "--jobs", "-r", "--build-root", "--build-cache"}


def _is_build(command: str) -> bool:
    """``fprime-util build`` of the whole directory, with only options known to leave it one.

    Accepted: ``--all``, ``-v``, ``-j``/``--jobs``, ``--build-root``, ``--build-cache``, a
    platform name, a redirection.  Any other option refuses: ``--ut`` (a unit-test build),
    ``--target`` (part of the project), ``-d``/``-p`` (another directory), ``--help``,
    ``--dry-run`` and whatever this reader does not know.
    """
    words = command.split()
    if words[:2] != ["fprime-util", "build"]:
        return False
    skip = False
    for word in words[2:]:
        if skip:
            skip = False
        elif word in _BUILD_FLAGS_WITH_VALUE or re.fullmatch(r"\d*(>>?|<)", word):
            skip = True
        elif word in _BUILD_FLAGS or re.fullmatch(r"-j\d+|--jobs=\d+|\d*(>>?|<)&?\S+", word):
            continue
        elif word.startswith("-"):
            return False
    return True


def _directory(value, root: Path) -> Optional[Path]:
    """The directory a ``working-directory:`` names; None when the reader cannot work it out
    (an expression other than the workspace) or it is not a directory of the repository."""
    if value is None:
        return root
    value = str(value).strip()
    if value == _WORKSPACE:
        return root
    if "$" in value:
        return None
    directory = (root / value).resolve()
    return directory if directory.is_dir() and _within(directory, root) else None


def _step_builds(step: dict, default, root: Path) -> List[Path]:
    """Directories in which one workflow step runs an F Prime build.

    The step's ``working-directory:`` (its own, its action input, or the job's or workflow's
    default) and the ``cd`` commands before the build give the directory.  Only a step that
    can run (no ``if: false``) counts, and in it only the fprime-actions ``build`` action or a
    command that is a plain ``fprime-util build`` and is reached; see ``_commands`` and ``_is_build``.
    """
    if _disabled(step):
        return []
    inputs = step.get("with") if isinstance(step.get("with"), dict) else {}
    start = _directory(step.get("working-directory", inputs.get("working-directory", default)), root)
    if start is None:
        return []
    if _ACTION_RE.match(str(step.get("uses", ""))):
        return [start]
    found: List[Path] = []
    cwd: Optional[Path] = start
    for command, runs in _commands(str(step.get("run", ""))):
        if not runs:
            continue
        words = command.split()
        if words[0] == "cd":
            target = words[1].strip("\"'") if len(words) == 2 else "$"
            cwd = None if cwd is None or "$" in target else (cwd / target).resolve()
            if cwd is not None and not (cwd.is_dir() and _within(cwd, root)):
                cwd = None
        elif cwd is not None and _is_build(command):
            found.append(cwd)
    return found


def _default(node: dict, key: str, inherited):
    defaults = node.get("defaults")
    run = defaults.get("run") if isinstance(defaults, dict) else None
    return run.get(key, inherited) if isinstance(run, dict) else inherited


def _default_directory(node: dict, inherited):
    return _default(node, "working-directory", inherited)


def _shell_reads(shell) -> bool:
    """The step's ``run:`` text is read by a POSIX shell: no ``shell:``, or ``bash``/``sh``."""
    return shell is None or (isinstance(shell, str) and shell.split()[:1] in (["bash"], ["sh"]))


def _starts(events) -> bool:
    """A CI event that can start the workflow.

    An event filtered by ``branches-ignore`` holding ``**`` (and no ``tags`` filter), or by
    an empty ``branches``/``paths``/``types`` list, never starts it.  Other filters are
    taken as ones that can match.
    """
    if isinstance(events, str):
        events = [events]
    if not isinstance(events, (list, dict)):
        return False
    for name in events:
        if str(name) not in _CI_EVENTS:
            continue
        filters = events[name] if isinstance(events, dict) else None
        if not isinstance(filters, dict):
            return True
        ignored = filters.get("branches-ignore")
        ignored = [ignored] if isinstance(ignored, str) else ignored
        if isinstance(ignored, list) and "**" in map(str, ignored) and "tags" not in filters:
            continue
        if any(filters.get(key) == [] for key in ("branches", "paths", "types")):
            continue
        return True
    return False


def _no_matrix_jobs(job: dict) -> bool:
    """The job's matrix has an empty axis and no ``include``: it expands to no job."""
    strategy = job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    if not isinstance(matrix, dict) or matrix.get("include"):
        return False
    return any(value == [] for key, value in matrix.items() if key not in ("include", "exclude"))


def _live_jobs(jobs: dict) -> Dict[str, dict]:
    """Jobs that can run: not disabled themselves, and needing only jobs that can run.

    A job that needs a job which never runs is skipped by GitHub unless its own ``if:``
    overrides that with a status function; this reader does not weigh that and drops the
    job.  A ``needs:`` naming no job of the workflow, or a cycle, drops the job too.
    """
    live = {
        str(name): job
        for name, job in jobs.items()
        if isinstance(job, dict) and not _disabled(job) and not _no_matrix_jobs(job)
    }
    changed = True
    while changed:
        changed = False
        for name, job in list(live.items()):
            needs = job.get("needs") or []
            needs = [needs] if isinstance(needs, str) else needs
            if not isinstance(needs, list) or any(str(need) not in live for need in needs):
                del live[name]
                changed = True
    # A cycle survives the loop above; GitHub rejects such a workflow.
    def reaches(name: str, seen: Tuple[str, ...]) -> bool:
        needs = live[name].get("needs") or []
        needs = [needs] if isinstance(needs, str) else needs
        return any(str(need) in seen or reaches(str(need), seen + (str(need),)) for need in needs)

    return {name: job for name, job in live.items() if not reaches(name, (name,))}


def _workflow_builds(text: str, root: Path) -> List[Path]:
    try:
        workflow = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    if not isinstance(workflow, dict):
        return []
    # YAML 1.1 reads the key `on` as the boolean true.
    if not _starts(workflow.get("on", workflow.get(True))):
        return []
    found: List[Path] = []
    jobs = workflow.get("jobs")
    for job in _live_jobs(jobs).values() if isinstance(jobs, dict) else []:
        if not isinstance(job.get("steps"), list):
            continue
        default = _default_directory(job, _default_directory(workflow, None))
        shell = _default(job, "shell", _default(workflow, "shell", None))
        for step in job["steps"]:
            if isinstance(step, dict) and ("run" not in step or _shell_reads(step.get("shell", shell))):
                found.extend(_step_builds(step, default, root))
    return found


def ci_projects(root: Path) -> Dict[Path, str]:
    """``{directory: workflow file}`` for the directories in which the repository's CI builds.

    A workflow counts when a CI event starts it (``_CI_EVENTS``); in it, every job and step
    that is not disabled; see ``_step_builds`` for what a build is and where it runs.
    """
    root = root.resolve()
    builds: Dict[Path, str] = {}
    workflows = root / ".github" / "workflows"
    for workflow in sorted(list(workflows.glob("*.yml")) + list(workflows.glob("*.yaml"))):
        try:
            text = workflow.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for directory in _workflow_builds(text, root):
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


_CMAKE_FALSE = {"false", "0", "off", "no", "n", "ignore", "notfound", ""}
_CMAKE_TRUE = {"true", "1", "on", "yes", "y"}
_CMAKE_BRANCH_RE = re.compile(r"^\s*(if|elseif|else|endif)\s*\((.*)\)\s*$", re.IGNORECASE)
_CMAKE_ADD_RE = re.compile(r"\b(add_fprime_subdirectory|add_subdirectory|include)\s*\(\s*(\"[^\"]*\"|[^\s)]+)", re.IGNORECASE)


def _cmake_source(path: Path) -> str:
    """The CMake file without comments and without the branches a constant condition turns
    off (``if (FALSE) ... endif()``, the ``else()`` of ``if (TRUE)``)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    kept: List[str] = []
    # One entry per open `if`: [this branch is live, a constant-true branch was already taken]
    stack: List[List[bool]] = []
    for line in (line.split("#", 1)[0] for line in text.splitlines()):
        match = _CMAKE_BRANCH_RE.match(line)
        if match:
            keyword = match.group(1).lower()
            condition = match.group(2).strip().strip('"').lower()
            if keyword == "if":
                stack.append([condition not in _CMAKE_FALSE, condition in _CMAKE_TRUE])
            elif keyword == "endif":
                if stack:
                    stack.pop()
            elif stack:
                taken = stack[-1][1]
                stack[-1] = [not taken and (keyword == "else" or condition not in _CMAKE_FALSE), taken]
                stack[-1][1] = taken or (keyword == "elseif" and condition in _CMAKE_TRUE)
            continue
        if all(live for live, _ in stack):
            kept.append(line)
    return "\n".join(kept)


def _cmake_text(directory: Path) -> str:
    return _cmake_source(directory / "CMakeLists.txt")


def cmake_reached(root: Path) -> Set[Path]:
    """Directories whose ``CMakeLists.txt`` the build of project ``root`` reads: ``root`` and
    what its CMake adds with ``add_fprime_subdirectory``/``add_subdirectory``, also from the
    files it ``include``s, outside comments and turned-off branches.  A path written with a
    variable other than the current or the project directory is not followed."""
    root = root.resolve()
    reached: Set[Path] = set()
    files: Set[Path] = set()

    def read(path: Path, project: Path) -> None:
        if path in files or not path.is_file():
            return
        files.add(path)
        if path.name == "CMakeLists.txt":
            reached.add(path.parent)
        for command, argument in _CMAKE_ADD_RE.findall(_cmake_source(path)):
            argument = argument.strip('"')
            for variable in ("CMAKE_CURRENT_LIST_DIR", "CMAKE_CURRENT_SOURCE_DIR"):
                argument = argument.replace(f"${{{variable}}}", str(path.parent))
            for variable in ("CMAKE_SOURCE_DIR", "PROJECT_SOURCE_DIR"):
                argument = argument.replace(f"${{{variable}}}", str(project))
            if "$" in argument:
                continue
            target = (path.parent / argument).resolve()
            if command.lower() == "include":
                read(target, project)
            else:
                read(target / "CMakeLists.txt", project)

    read(root / "CMakeLists.txt", root)
    return reached


def registered(path: Path) -> bool:
    """The FPP file is named, outside a comment or a turned-off branch, by the ``CMakeLists.txt`` beside it."""
    names = {path.name, f"./{path.name}"} | {
        f"${{{var}}}/{path.name}" for var in ("CMAKE_CURRENT_LIST_DIR", "CMAKE_CURRENT_SOURCE_DIR")
    }
    return any(token in names for token in re.split(r"[\s\"'();]+", _cmake_text(path.parent)))


def _deployment_directory(top: Topology) -> Optional[Path]:
    """The topology's directory, or the one above it, that registers a deployment with CMake."""
    directory = top.path.resolve().parent
    for candidate in (directory, directory.parent):
        if _DEPLOYMENT_CMAKE_RE.search(_cmake_text(candidate)):
            return candidate
    return None


def is_deployment(top: Topology, model: Model) -> bool:
    """``deployment topology``; in a repository that never uses that keyword, a topology whose
    directory, or the one above it, registers a deployment with CMake."""
    if top.deployment or any(other.deployment for other in model.topologies.values()):
        return top.deployment
    return _deployment_directory(top) is not None


def in_project_build(top: Topology, root: Path, model: Model) -> bool:
    """The build of the topology's project reads the ``CMakeLists.txt`` that registers the
    topology and, where CMake is what makes it a deployment, the one that registers the deployment."""
    directory = top.path.resolve().parent
    reached = cmake_reached(_project_of(directory, root))
    needed = [directory]
    if not any(other.deployment for other in model.topologies.values()):
        needed.append(_deployment_directory(top) or directory)
    return all(d in reached for d in needed)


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
        if deployments and not in_project_build(top, root, model):
            continue
        kind = "deployment" if deployments else "topology"
        via = f" through {' -> '.join(chain[1:-1])}" if len(chain) > 2 else ""
        lines.append(
            f"{kind} {name} ({top.path.resolve().relative_to(root).as_posix()}) instantiates "
            f"{chain[-1]}{via}; built by CI workflow {workflow} "
            "(constant `if:` conditions are evaluated; shell control flow inside a step is not followed)"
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
