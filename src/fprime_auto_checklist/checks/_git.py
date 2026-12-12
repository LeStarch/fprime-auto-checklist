"""The one way the tool calls git."""

import os
import subprocess
from pathlib import Path
from typing import List, Optional


def environment(base=None) -> dict:
    """The environment without any ``GIT_*`` variable: ``GIT_DIR``, ``GIT_WORK_TREE``,
    ``GIT_INDEX_FILE`` and the like would make git answer for another repository than the
    directory it is asked about."""
    return {name: value for name, value in (os.environ if base is None else base).items() if not name.startswith("GIT_")}


def run(arguments: List[str], cwd: Optional[Path] = None, timeout: Optional[float] = 120, check: bool = False):
    """``git <arguments>``, output captured as text.  Raises what ``subprocess.run`` raises."""
    return subprocess.run(
        ["git", *arguments], cwd=cwd, capture_output=True, text=True, timeout=timeout, check=check, env=environment()
    )
