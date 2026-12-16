#!/usr/bin/env python3
"""C3 -- CI passes on the module's commit.

Reads the workflow runs and check runs GitHub holds for ``--sha`` in ``--repo``
(``owner/name``).  The latest run of each workflow decides; the row fails when
one has not completed or concluded with failure, cancelled, timed_out,
action_required, startup_failure or stale, and when one of its jobs did.  A
check posted through the API (the result of a run started in another
repository for this commit) counts as well, the latest of each name.

Left out: the workflow doing the checking (``--ignore-run``, default
``$GITHUB_RUN_ID``), which is still in progress, and ``workflow_run``
workflows, which GitHub files under the head of the default branch though
they report on another commit (a pull request's).

``--events`` (default ``$FPRIME_CHECKLIST_CI_EVENTS``) names the triggering
events that count, e.g. ``push,workflow_dispatch`` for a project whose CI is
started by pushes and one dispatcher; a workflow on its own schedule (a soak
test) is then not part of the commit's CI.  ``--workflow`` (default the lines
of ``$FPRIME_CHECKLIST_CI_WORKFLOWS``) names the workflows that are the
commit's CI: only they count, and one with no run fails the row.

Requires ``GITHUB_TOKEN`` (or ``GH_TOKEN``); skips with a reason when offline.
``--check-runs-json`` reads a saved API response instead (for tests and
air-gapped use).  Under GitHub Actions the response is read once per job and
kept in ``$RUNNER_TEMP``.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

from ._report import finish, make_parser

EVENTS_ENV = "FPRIME_CHECKLIST_CI_EVENTS"
WORKFLOWS_ENV = "FPRIME_CHECKLIST_CI_WORKFLOWS"
BAD = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}
PAGE_LIMIT = 50


def _get(url: str, token: str) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "fprime-component-checks",
    }
    req = urllib.request.Request(url, headers=headers)  # noqa: S310 -- fixed https://api.github.com URL
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 -- fixed https://api.github.com URL
        return json.load(resp)


def _pages(url: str, key: str, token: str) -> list:
    found: dict = {}
    for page in range(1, PAGE_LIMIT + 1):
        items = _get(f"{url}{'&' if '?' in url else '?'}per_page=100&page={page}", token).get(key, [])
        found.update({item.get("id"): item for item in items})
        if len(items) < 100:
            return list(found.values())
    raise ValueError(f"more than {PAGE_LIMIT * 100} {key} for the commit")


def fetch(repo: str, sha: str, token: str) -> dict:
    """The check runs and workflow runs of the commit, read once per GitHub Actions job."""
    temp = os.environ.get("RUNNER_TEMP")
    cache = Path(temp) / f"fprime-checklist-ci-{repo.replace('/', '_')}-{sha}.json" if temp else None
    if cache is not None and cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    api = f"https://api.github.com/repos/{repo}"
    doc = {
        "check_runs": _pages(f"{api}/commits/{sha}/check-runs", "check_runs", token),
        "workflow_runs": _pages(f"{api}/actions/runs?head_sha={sha}", "workflow_runs", token),
    }
    if cache is not None:
        partial = cache.with_name(f"{cache.name}.{os.getpid()}")
        partial.write_text(json.dumps(doc), encoding="utf-8")
        partial.replace(cache)
    return doc


def _run_id(run: dict, repo: str = "") -> str:
    """The id of the workflow run of ``repo`` a check run is a job of.

    '' for a check posted through the API: its link, if any, leads elsewhere (a run in
    another repository that was started for this commit).
    """
    owner = rf"github\.com/{re.escape(repo)}" if repo else ""
    for url in (str(run.get("html_url") or ""), str(run.get("details_url") or "")):
        found = re.search(rf"{owner}/actions/runs/([0-9]+)(?:/|$)", url, flags=re.IGNORECASE)
        if found:
            return found.group(1)
    return ""


def deciding_runs(workflow_runs: list, events: list, wanted: list, own_run: str) -> tuple:
    """The latest run of each workflow that decides the row, by name, and the wanted ones with none."""
    own = {run.get("name") for run in workflow_runs if str(run.get("id")) == own_run}
    latest: dict = {}
    for run in workflow_runs:
        name = run.get("name")
        if run.get("event") == "workflow_run" or name in own or str(run.get("id")) == own_run:
            continue
        if (events and run.get("event") not in events) or (wanted and name not in wanted):
            continue
        seen = latest.get(name)
        if seen is None or (str(run.get("created_at")), run.get("id") or 0) > (
            str(seen.get("created_at")),
            seen.get("id") or 0,
        ):
            latest[name] = run
    return latest, [name for name in wanted if name not in latest]


def evaluate(check_runs: list, ignore: set) -> list:
    failures = []
    for run in check_runs:
        name = run.get("name", "?")
        if name in ignore:
            continue
        if run.get("status") != "completed":
            failures.append(f"check '{name}' has not completed ({run.get('status')})")
        elif run.get("conclusion") in BAD:
            failures.append(f"check '{name}' concluded {run.get('conclusion')}: {run.get('html_url', '')}")
    return failures


def decide(check_runs: list, workflow_runs: list, args, events: list, wanted: list) -> list:
    latest, absent = deciding_runs(workflow_runs, events, wanted, args.ignore_run)
    deciding = {str(run.get("id")): run for run in latest.values()}
    known = {str(run.get("id")) for run in workflow_runs}
    jobs: dict = {}
    posted: dict = {}
    for run in check_runs:
        run_id = _run_id(run, args.repo or "")
        if not run_id:
            seen = posted.get(run.get("name"))
            if seen is None or (run.get("id") or 0) > (seen.get("id") or 0):
                posted[run.get("name")] = run
        # A job of a workflow run not in the list read is counted, not passed over
        elif run_id != args.ignore_run and (run_id in deciding or run_id not in known):
            # A re-run leaves the checks of its earlier attempts: the latest of a name decides
            seen = jobs.get((run_id, run.get("name")))
            if seen is None or (run.get("id") or 0) > (seen.get("id") or 0):
                jobs[(run_id, run.get("name"))] = run
    counted = [*jobs.values(), *posted.values()]
    ignore = set(args.ignore)
    failures = [f"workflow '{name}' has no run for the commit" for name in absent]
    failed_jobs = {_run_id(run, args.repo or "") for run in counted if evaluate([run], ignore)}
    for run_id, run in deciding.items():
        if run_id in failed_jobs:
            continue
        if run.get("status") != "completed":
            failures.append(f"workflow '{run.get('name')}' has not completed ({run.get('status')})")
        elif run.get("conclusion") in BAD:
            failures.append(
                f"workflow '{run.get('name')}' concluded {run.get('conclusion')}: {run.get('html_url', '')}"
            )
    if not counted and not deciding and not failures:
        failures.append(f"no check runs reported for {args.sha}")
    return failures + evaluate(counted, ignore)


def main(argv=None) -> int:
    parser = make_parser(__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"), help="owner/name")
    parser.add_argument("--sha", default=os.environ.get("GITHUB_SHA"), help="commit to inspect")
    parser.add_argument("--ignore", action="append", default=[], help="check-run name to ignore (repeatable)")
    parser.add_argument(
        "--ignore-run",
        default=os.environ.get("GITHUB_RUN_ID", ""),
        help="workflow run id whose own check runs are ignored (default: $GITHUB_RUN_ID)",
    )
    parser.add_argument(
        "--events",
        default=os.environ.get(EVENTS_ENV, ""),
        help="comma-separated triggering events whose workflow runs count, e.g. push,workflow_dispatch "
        f"(default: ${EVENTS_ENV}, else every event but workflow_run)",
    )
    parser.add_argument(
        "--workflow",
        action="append",
        default=None,
        metavar="NAME",
        help="name of a workflow that is the commit's CI: only these count and each must have a run; "
        f"repeatable (default: the lines of ${WORKFLOWS_ENV}, else every workflow)",
    )
    parser.add_argument("--check-runs-json", type=Path, default=None, help="saved check-runs API response")
    args = parser.parse_args(argv)
    if args.repo and not re.fullmatch(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*", args.repo):
        parser.error(f"--repo must be owner/name, got {args.repo!r}")
    if args.ignore_run and not re.fullmatch(r"[0-9]+", args.ignore_run):
        parser.error(f"--ignore-run must be a numeric run id, got {args.ignore_run!r}")
    events = [event.strip() for event in args.events.split(",") if event.strip()]
    for event in events:
        if not re.fullmatch(r"[a-z]+(_[a-z]+)*", event) or event == "workflow_run":
            parser.error(f"--events: {event!r} is not an event that starts a counted workflow")
    wanted = args.workflow if args.workflow is not None else os.environ.get(WORKFLOWS_ENV, "").splitlines()
    wanted = [name.strip() for name in wanted if name.strip()]
    if args.sha and not re.fullmatch(r"[0-9a-fA-F]{7,40}", args.sha):
        parser.error(f"--sha must be a 7-40 digit hex commit id, got {args.sha!r}")
    failures = []
    skipped_reason = None
    check_runs = None
    workflow_runs: list = []
    if args.check_runs_json is not None:
        saved = json.loads(args.check_runs_json.read_text(encoding="utf-8"))
        check_runs = saved.get("check_runs", [])
        workflow_runs = saved.get("workflow_runs", [])
    elif not args.repo or not args.sha:
        skipped_reason = "no --repo/--sha (or GITHUB_REPOSITORY/GITHUB_SHA)"
    else:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        if not token:
            skipped_reason = "no GITHUB_TOKEN"
        else:
            try:
                saved = fetch(args.repo, args.sha, token)
                check_runs = saved.get("check_runs", [])
                workflow_runs = saved.get("workflow_runs", [])
            except (urllib.error.URLError, OSError, ValueError) as exc:
                skipped_reason = f"GitHub API unavailable: {exc}"
    if check_runs is not None:
        failures = decide(check_runs, workflow_runs, args, events, wanted)
    return finish(
        check_id="C3",
        name="CI passes on commit",
        category="close-out",
        module=args.module,
        failures=failures,
        skipped_reason=skipped_reason,
        detail=f"{len(check_runs)} check run(s)" if check_runs is not None else "",
        json_output=args.json_output,
    )


if __name__ == "__main__":
    sys.exit(main())
