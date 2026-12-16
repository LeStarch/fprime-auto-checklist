#!/usr/bin/env python3
"""C3 -- CI passes on the module's commit.

Queries the GitHub check-runs API for ``--sha`` in ``--repo`` (``owner/name``)
and fails if any check run is incomplete or concluded with failure,
cancelled, timed_out, or action_required.  The check runs of the workflow
run doing the checking (``--ignore-run``, default ``$GITHUB_RUN_ID``) are
left out: its own job is still in progress while it checks.  So are the check
runs of ``workflow_run`` workflows: GitHub files those under the head of the
default branch, but they report on another commit (a pull request's).
``--events`` (default ``$FPRIME_CHECKLIST_CI_EVENTS``) names the triggering
events that count, e.g. ``push,workflow_dispatch`` for a project whose CI is
started by pushes and one dispatcher: workflows on their own schedule (a soak
test) are then not part of the commit's CI.  A check posted through the API
(the result of a run in another repository) always counts.
Requires ``GITHUB_TOKEN`` (or
``GH_TOKEN``); skips with a reason when offline.  ``--check-runs-json``
reads a saved API response instead (for tests and air-gapped use).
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
BAD = {"failure", "cancelled", "timed_out", "action_required", "startup_failure"}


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
    found: list = []
    for page in range(1, 51):
        doc = _get(f"{url}{'&' if '?' in url else '?'}per_page=100&page={page}", token)
        items = doc.get(key, [])
        found.extend(items)
        if not items or len(found) >= int(doc.get("total_count", 0)):
            break
    return found


def fetch_check_runs(repo: str, sha: str, token: str) -> list:
    return _pages(f"https://api.github.com/repos/{repo}/commits/{sha}/check-runs", "check_runs", token)


def fetch_workflow_runs(repo: str, sha: str, token: str) -> list:
    return _pages(f"https://api.github.com/repos/{repo}/actions/runs?head_sha={sha}", "workflow_runs", token)


def counted_runs(workflow_runs: list, events: list) -> set:
    """Ids of the workflow runs of the commit that decide "CI passes".

    A ``workflow_run`` workflow never does: it runs on the head of the default branch
    whatever commit the workflow that triggered it ran on (a pull request's, usually).
    ``events``, when given, are the only triggering events that count.
    """
    return {
        str(run.get("id"))
        for run in workflow_runs
        if run.get("event") != "workflow_run" and (not events or run.get("event") in events)
    }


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
    parser.add_argument("--check-runs-json", type=Path, default=None, help="saved check-runs API response")
    args = parser.parse_args(argv)
    if args.repo and not re.fullmatch(r"[A-Za-z0-9][\w.-]*/[A-Za-z0-9][\w.-]*", args.repo):
        parser.error(f"--repo must be owner/name, got {args.repo!r}")
    if args.ignore_run and not re.fullmatch(r"[0-9]+", args.ignore_run):
        parser.error(f"--ignore-run must be a numeric run id, got {args.ignore_run!r}")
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
                check_runs = fetch_check_runs(args.repo, args.sha, token)
                workflow_runs = fetch_workflow_runs(args.repo, args.sha, token)
            except (urllib.error.URLError, OSError, ValueError) as exc:
                skipped_reason = f"GitHub API unavailable: {exc}"
    if check_runs is not None:
        ignore = set(args.ignore)
        events = [event.strip() for event in args.events.split(",") if event.strip()]
        counted = counted_runs(workflow_runs, events)
        known = {str(run.get("id")) for run in workflow_runs}
        others = []
        for run in check_runs:
            run_id = _run_id(run, args.repo or "")
            if run_id and run_id == args.ignore_run:
                continue
            # A job of a workflow run counts when its run does; with --events a run not in
            # the list read does not.  A check posted through the API always counts.
            if not run_id or run_id in counted or (not events and run_id not in known):
                others.append(run)
        if not others:
            failures.append(f"no check runs reported for {args.sha}")
        failures.extend(evaluate(others, ignore))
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
