"""Refresh the coverage data when the picture would be older than the chart's limit.

The page's picture is drawn from coverage-history.json, which the aggregate writes. GitHub's
scheduled runs are best-effort: on 28 December 2026 the aggregate's cron fired once in two hours,
twenty-two minutes late, and then skipped a slot, which left the newest point at 11:43:34Z when the
page was ready to draw at 13:09Z. A missed slot is the platform's scheduling, not a fault in this
page, and a page that goes red for it reads as an outage.

So the page heals itself instead: when the data is stale it dispatches the aggregate once, waits
for that run with a bounded wait, takes the history that run committed, and carries on. If the
data is still stale after the wait, it fails and says what it tried and how old the collection is,
so nobody has to guess. The ninety-minute limit stays where it is: it is the point where the
picture stops being trusted, not a tolerance for lateness.

The age is the collection's, not the newest point's (main, 29 December 2026). The points arrive
on each repository's own daily run, so a newest-point age is over the limit nearly all the time
and no dispatch can bring it under: on 29 December 2026 that failed a page build whose data was
an hour and a half old and perfectly current. A dispatch refreshes the collection, so the
collection is what this judges.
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


def collected_stamp(history):
    """When the aggregate last collected the repositories' records, if the file says."""
    value = (history or {}).get("aggregated_at")
    return value if isinstance(value, str) and value.strip() else None


def newest_stamp(history):
    points = (history or {}).get("points") or []
    stamps = [p.get("run_at") for p in points if p.get("run_at")]
    return max(stamps) if stamps else None


def age_minutes(history, now):
    """How old the last collection is, in minutes.

    Measured from the collection, not from the newest point (main, 29 December 2026). The points
    arrive when each repository's own coverage run happens, roughly daily, while the collection
    runs hourly: a newest-point age therefore reads stale nearly always, and dispatching the
    aggregate cannot fix it, because the aggregate has nothing newer to collect. The collection
    is the thing a dispatch can refresh, so it is the thing this guard judges. A file with no
    recorded collection falls back to its newest point rather than claiming to be fresh.
    """
    moment = collected_stamp(history) or newest_stamp(history)
    if not moment:
        return None
    when = datetime.datetime.fromisoformat(moment.replace("Z", "+00:00"))
    return (now - when).total_seconds() / 60.0


def verdict(history, now, limit_minutes):
    """(is_stale, message) for a history as it stands."""
    age = age_minutes(history, now)
    if age is None:
        return True, "the history records no moment at all"
    collected = collected_stamp(history)
    what = "the last collection is %s" % collected if collected else \
           "the newest point is %s" % newest_stamp(history)
    if age <= limit_minutes:
        return False, "%s, %.0f minutes old" % (what, age)
    return True, "%s, %.0f minutes old, past the %d-minute limit" % (what, age, limit_minutes)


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
    # Thirty minutes, not eight. Eight was chosen when a dispatched aggregate finished in under a
    # minute, which it does when there is nothing to collect; a real estate read takes far longer.
    # Measured 2026-12-31: run 52932689188 at 08:37:07Z took 19 minutes and this step gave up at
    # eight, failing the page build with "it did not finish ... failing rather than drawing a stale
    # picture" while the aggregate was still doing exactly what it was dispatched to do.
    ap.add_argument("--wait-seconds", type=int, default=1800)
    args = ap.parse_args(argv)

    def history():
        with open(args.history, encoding="utf-8") as f:
            return json.load(f)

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
