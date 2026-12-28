"""Refresh the coverage data when the picture would be older than the chart's limit.

The page's picture is drawn from coverage-history.json, which the aggregate writes. GitHub's
scheduled runs are best-effort: on 28 December 2026 the aggregate's cron fired once in two hours,
twenty-two minutes late, and then skipped a slot, which left the newest point at 11:43:34Z when the
page was ready to draw at 13:09Z. A missed slot is the platform's scheduling, not a fault in this
page, and a page that goes red for it reads as an outage.

So the page heals itself instead: when the data is stale it dispatches the aggregate once, waits
for that run with a bounded wait, takes the history that run committed, and carries on. If the
data is still stale after the wait, it fails and says what it tried and how old the newest point
is, so nobody has to guess. The ninety-minute limit stays where it is: it is the point where the
picture stops being trusted, not a tolerance for lateness.
"""

import argparse
import datetime
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"


def newest_stamp(points):
    stamps = [p.get("run_at") for p in points if p.get("run_at")]
    return max(stamps) if stamps else None


def age_minutes(points, now):
    """How old the newest point is, in minutes, or None when the file has no dated point."""
    newest = newest_stamp(points)
    if not newest:
        return None
    moment = datetime.datetime.fromisoformat(newest.replace("Z", "+00:00"))
    return (now - moment).total_seconds() / 60.0


def verdict(points, now, limit_minutes):
    """(is_stale, message) for a history as it stands."""
    age = age_minutes(points, now)
    if age is None:
        return True, "the history has no dated point at all"
    newest = newest_stamp(points)
    if age <= limit_minutes:
        return False, "the newest point is %s, %.0f minutes old" % (newest, age)
    return True, ("the newest point is %s, %.0f minutes old, past the %d-minute limit"
                  % (newest, age, limit_minutes))


def _request(url, token, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer %s" % token,
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as got:
        raw = got.read()
    return json.loads(raw) if raw.strip() else {}


def dispatch(token, repo, workflow):
    _request("%s/repos/%s/actions/workflows/%s/dispatches" % (API, repo, workflow), token,
             method="POST", body={"ref": "main"})


def run_after(token, repo, workflow, when):
    """The first run of this workflow created at or after `when`, or None."""
    runs = _request("%s/repos/%s/actions/workflows/%s/runs?per_page=10" % (API, repo, workflow),
                    token).get("workflow_runs") or []
    for run in runs:
        if (run.get("created_at") or "") >= when:
            return run
    return None


def take_committed_history(path):
    """Put the history the aggregate committed into the working tree."""
    subprocess.run(["git", "fetch", "--quiet", "origin", "main"], check=True)
    subprocess.run(["git", "checkout", "FETCH_HEAD", "--", path], check=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--history", default="coverage-history.json")
    ap.add_argument("--workflow", default="aggregate-coverage.yml")
    ap.add_argument("--limit-minutes", type=int, default=90)
    ap.add_argument("--wait-seconds", type=int, default=480)
    args = ap.parse_args(argv)

    def history():
        with open(args.history, encoding="utf-8") as f:
            return json.load(f).get("points") or []

    now = datetime.datetime.now(datetime.timezone.utc)
    stale, message = verdict(history(), now, args.limit_minutes)
    if not stale:
        print("refresh: %s, so nothing to do" % message)
        return 0
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print("refresh: %s, and there is no token or repository to dispatch the aggregate with; "
              "failing rather than drawing a picture older than the page" % message)
        return 1
    started = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print("refresh: %s; dispatching %s once" % (message, args.workflow))
    try:
        dispatch(token, repo, args.workflow)
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as problem:
        print("refresh: the dispatch failed (%s); failing rather than drawing a stale picture"
              % problem)
        return 1
    deadline = time.time() + args.wait_seconds
    run = None
    while time.time() < deadline:
        time.sleep(20)
        try:
            run = run_after(token, repo, args.workflow, started)
        except (urllib.error.HTTPError, urllib.error.URLError, OSError):
            continue
        if run and run.get("status") == "completed":
            break
    if not run or run.get("status") != "completed":
        print("refresh: dispatched %s and waited %d seconds; it did not finish, and the newest "
              "point is still %s; failing rather than drawing a stale picture"
              % (args.workflow, args.wait_seconds, newest_stamp(history())))
        return 1
    if run.get("conclusion") != "success":
        print("refresh: the dispatched %s run %s ended %s; failing rather than drawing a stale "
              "picture (newest point %s)"
              % (args.workflow, run.get("id"), run.get("conclusion"), newest_stamp(history())))
        return 1
    try:
        take_committed_history(args.history)
    except subprocess.CalledProcessError as problem:
        print("refresh: the aggregate finished but its history could not be taken (%s); failing"
              % problem)
        return 1
    stale, message = verdict(history(), datetime.datetime.now(datetime.timezone.utc),
                             args.limit_minutes)
    if stale:
        print("refresh: dispatched %s, it succeeded, and %s; failing rather than drawing a stale "
              "picture" % (args.workflow, message))
        return 1
    print("refresh: dispatched %s, it succeeded, and %s; drawing the picture" % (args.workflow,
                                                                                message))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
