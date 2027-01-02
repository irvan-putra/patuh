#!/usr/bin/env python3
"""What is running, what is waiting, and what each waiting run is behind.

    python3 tools/queue_snapshot.py --out queue.json          # collect a snapshot
    python3 tools/queue_snapshot.py --render site/queue.html  # draw the committed snapshot

Why a snapshot rather than a live view (Irvan, app chat, 31 December 2026 20:39: everything he
was waiting on that night sat behind one long mutation run, and answering "what is blocking"
meant reading four repositories' runs by hand).

GitHub's scheduler does not honour short intervals in this account: discovery's daily cron has a
median gap of 24.0 hours and a maximum of 33.7 across its last 40 scheduled runs (Actions runs
API, read 31 December 2026), and the crons this repository cut were worse - the aggregate's
hourly cron fired once in eleven due slots (aggregate-coverage.yml, main, 29 December 2026). A
collector on a short cron therefore produces a handful of snapshots a day, not a live view. Nor
can the estate's activity wake it: workflow_run fires for the repository the workflow is in and no
other, so a collector here sees a push to this repository and never a push to one of the ninety.
The page says when its snapshot was collected and how old that is, and never implies it is current.

So the collector keeps its own clock instead (main, 1 January 2027): each run waits until the
snapshot is due, collects, and dispatches the next run, which waits the same way. --wait-until-due
is that wait and --dispatch-next is that hand-off; queue.yml wires them together.

The pool is what makes a queue visible: a GitHub Free account runs 20 concurrent standard jobs
(GitHub Actions usage limits, read 31 December 2026), and one 29-shard matrix takes most of it.
So the collector counts the jobs of every running run, not only the runs.

Public repositories only, read with the workflow's own token: no new secret, and nothing private
beyond the repository names projects.json already publishes (Irvan, app chat 2026-12-13).
"""
import argparse
import datetime
import html
import json
import os
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import api_budget  # noqa: E402

API = "https://api.github.com"
OWNER = "irvan-putra"
# GitHub Free: 20 concurrent standard jobs, 5 of them macOS at most (docs.github.com, read
# 31 December 2026). The page reports against the 20, which is what a matrix run competes for.
POOL_LIMIT = 20
# A failure older than this is history, not something a reader of this page is waiting on.
# A refusal that names a wait is not a repository that went quiet. On 31 December 2026 the
# collection after page 7 made 33 repositories answer "HTTP Error 403: Forbidden" - the extra job
# reads had tripped the secondary limit - and the page went from 212 failures to 104 without a
# single run being fixed. So a 403 waits out the window it names and reads again, and a repository
# that still cannot be read keeps what the last snapshot knew about it.
READ_ATTEMPTS = 3
READ_WAIT_LIMIT = 60.0
# How many pairs one collection may re-read the jobs of. The first collection after page 7 asked
# for every pair's jobs at once - 74 requests on top of the run listings - and GitHub answered 403
# to all 97 repositories on the next one, which is the secondary limit rather than a spent pool.
# The cap that answered that spent the reads over several collections instead, and a night's batch
# turned it into a page that could not explain itself: at 02:43 on 1 January 2027 there were 144
# pairs against a cap of 25, so the page counted runs it could not name, and the tail was never
# reached at all because the busiest pairs were read first. The limit that was hit is about how
# fast the requests arrive, not how many a collection makes, so a collection now reads every pair
# and spreads them out with a pause between reads (collect's pause and pace). The cap stays as a
# bound on a population that has grown past anything this page was built for.
PAIR_READS_PER_RUN = 250

FAILURE_WINDOW_HOURS = 24
# How many runs one request asks for. The collector reads a window, not a fixed count: it asks the
# runs endpoint for everything created since the window opened and pages while a page comes back
# full, so a busy repository cannot push its own failures out of sight.
RUNS_PER_PAGE = 100
RUNS_PAGES = 3
# What a run's status says when it has not started. GitHub uses "queued" for a run waiting for a
# runner and "waiting"/"pending" for one held by a concurrency group; all of them are waiting.
QUEUED = ("queued", "waiting", "pending", "requested")
FAILED = ("failure", "timed_out", "startup_failure")
# The collector spends about one request per repository plus one per running run, and then one per
# failure pair: about 400 on a night with 99 repositories and 144 pairs. It asks for this much room
# before it starts rather than discovering the wall a hundred requests in. The floor was 150, which
# is enough room to start and not enough to finish: at 03:57 on 1 January 2027 the collection began
# with more than 150 left, spent the pool partway through, and every repository read after that was
# refused - "API rate limit exceeded for installation" - so it published 604 failures having read
# nothing, all of them carried from the snapshot before. A snapshot that looks new and is not is
# worse than no snapshot, so the floor is now what a collection actually costs, and a job that
# cannot start with that much room waits for the window instead (api_budget.await_budget).
COST_FLOOR = 500
# How far apart the reads are. GitHub's secondary limit answers a burst, not a count, and the
# guidance is a second between requests when there are many: one pair's jobs a second, and two
# repositories a second, reads 113 pairs and 97 repositories in about three minutes - longer than
# the burst that came back 44% unread, and far cheaper than being refused.
PAIR_PAUSE = 1.0
REPO_PACE = 0.5
WIB = datetime.timezone(datetime.timedelta(hours=7))
RAW = "https://raw.githubusercontent.com/%s/patuh/main/queue.json" % OWNER
# How far past the limit the paced run wakes: the collector itself declines at `age <= limit`, so a
# wait that ended exactly on the limit could wake a second early and collect nothing.
SETTLE_SECONDS = 30.0


def stale_hours(snapshot, now=None):
    """How old a snapshot's collection is, in hours, or None when it records no moment."""
    collected = parse_iso((snapshot or {}).get("collected_at"))
    if collected is None:
        return None
    return ((now or now_utc()) - collected).total_seconds() / 3600.0


def dispatch_collector(token, repo="irvan-putra/patuh", workflow="queue.yml", api=API,
                       timeout=30, inputs=None):
    """Ask for one collection now, with the run's own token.

    The collector's cron has never fired here - ten runs of it, all workflow_dispatch, zero
    schedule events, measured 31 December 2026 - so freshness cannot rest on that scheduler. The
    page build dispatches a collection when the snapshot is stale, the same way it dispatches the
    coverage aggregate, so the page cannot sit at whatever age it reached (main, 1 January 2027).

    `inputs` is how the chain below asks for the paced run rather than an immediate one: the run
    this dispatches waits until the snapshot is due before it collects (main, 1 January 2027).
    """
    url = "%s/repos/%s/actions/workflows/%s/dispatches" % (api, repo, workflow)
    request = {"ref": "main"}
    if inputs:
        request["inputs"] = dict(inputs)
    body = json.dumps(request).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": "Bearer %s" % token,
        "Accept": "application/vnd.github+json",
        "Content-Type": "application/json",
        "User-Agent": "patuh-queue"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status


# The wait is a real sleep in a real job, so tests replace this rather than spend the minutes.
sleep = time.sleep


def wait_until_due(path, limit_hours, max_wait_minutes=50, now=None, report=print):
    """Wait until the snapshot is due, so the next collection is paced without a cron.

    GitHub's scheduler will not carry this page: no hourly cron in this account fires hourly, and
    this workflow's own fifteen-minute cron fired twice in eleven hours (measured 30 December 2026
    and 1 January 2027, .github/workflows/queue.yml). Neither can the estate's activity wake it,
    because workflow_run fires for this repository and no other, and the collector's four triggers
    were all push-driven here. So the collector keeps its own clock: each run waits until the
    snapshot has reached the limit below, collects, and dispatches the next run, which waits the
    same way (main, 1 January 2027).

    A run that starts when the snapshot is already due waits no time at all, which is what makes a
    push, a manual dispatch and the cron able to restart the chain without adding a second one.

    The limit is 45 minutes against the page's own 60 (`STALE_MINUTES` in this file). It has to sit
    under the page's line and not at it: a collection cannot start before the limit is reached, so
    a limit of 60 would leave the page reading red for however long the collection takes - about
    five minutes on a quiet estate and up to fifteen when it has to wait for the API budget's
    window.
    """
    try:
        with open(path, encoding="utf-8") as f:
            snapshot = json.load(f)
    except (OSError, ValueError):
        snapshot = None
    age = stale_hours(snapshot, now)
    if age is None:
        report("queue: the snapshot records no collection moment, so there is nothing to wait for")
        return 0
    # SETTLE_SECONDS past the limit, not at it: the collector reads the same file and declines at
    # `age <= limit`, so a wait that ended exactly on the limit could wake a second early and
    # collect nothing.
    remaining = (limit_hours - age) * 3600.0 + SETTLE_SECONDS
    if remaining <= 0:
        report(f"queue: the snapshot is {span(age * 60)} old, past the "
               f"{span(limit_hours * 60)} limit, so this run collects now")
        return 0
    seconds = min(remaining, max_wait_minutes * 60.0)
    report(f"queue: the snapshot is {span(age * 60)} old, so this run waits "
           f"{span(seconds / 60.0)} until it is due")
    waited, note = 0.0, 300.0
    while waited < seconds:
        step = min(60.0, seconds - waited)
        sleep(step)
        waited += step
        if waited >= note and waited < seconds:
            report(f"queue: {span(waited / 60.0)} waited, {span((seconds - waited) / 60.0)} to go")
            note += 300.0
    report("queue: due; this run collects now")
    return 0


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)


def iso(when):
    return when.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    if not text:
        return None
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def stamp(when):
    """The way the coverage page writes a moment: 31 Dec 2026 20:52 WIB."""
    return when.astimezone(WIB).strftime("%d %b %Y %H:%M WIB")


def minutes_between(earlier, later):
    if earlier is None or later is None:
        return None
    return (later - earlier).total_seconds() / 60.0


def span(minutes):
    """How long, in words a reader does not have to convert: 43 minutes, 2.1 hours, 3.4 days."""
    if minutes is None:
        return "unknown"
    if minutes < 1:
        return "under a minute"
    if minutes < 90:
        return "%d minute%s" % (int(minutes), "" if int(minutes) == 1 else "s")
    if minutes < 60 * 24:
        return "%.1f hours" % (minutes / 60.0)
    return "%.1f days" % (minutes / (60.0 * 24))


def short(minutes):
    """The same length in a table cell: 43 min, 2.1 h, 3.4 d. A cell is not a sentence."""
    if minutes is None:
        return "unknown"
    if minutes < 1:
        return "now"
    if minutes < 60:
        return "%d min" % int(minutes)
    if minutes < 60 * 24:
        return "%.1f h" % (minutes / 60.0)
    return "%.1f d" % (minutes / (60.0 * 24))


def get_json(url, token, timeout=30):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "patuh-queue"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def runs_url(owner, repo, page=1):
    """The runs of one repository, asked for by window rather than by a fixed count.

    It used to read the last 30 runs of every repository and count the failures among them, which
    is a lower bound that depends on how busy the repository is: on 31 December 2026, 92 of the 97
    repositories had more than 30 runs in a day, so failures from earlier in the same window were
    never counted, and the page said 113 where a direct count said 220 (Irvan asked why the numbers
    did not add up). The collector now pages until it reaches a run that finished before the window
    opened, up to RUNS_PAGES pages, so the population it counts is the one the page describes.
    """
    return "%s/repos/%s/%s/actions/runs?per_page=%d&page=%d" % (
        API, owner, repo, RUNS_PER_PAGE, page)


def jobs_url(owner, repo, run_id):
    return "%s/repos/%s/%s/actions/runs/%s/jobs?per_page=100" % (API, owner, repo, run_id)


def registry_repos(path="projects.json"):
    """The public repositories patuh already names, in registry order.

    Private repositories are not read: the page counts them and says so, and nothing about them
    beyond the count is published (patuh-public-only, 2026-12-13).
    """
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    public, private = [], 0
    for entry in doc.get("projects") or []:
        repo = entry.get("repo")
        if not repo:
            continue
        # The registry marks a private repository with visibility, not with public: false, and a
        # private repository read with the workflow's token answers 404 - which the first snapshot
        # reported as "cadang could not be read" twice an hour (main, 31 December 2026).
        if entry.get("public") is False or entry.get("visibility") == "private" or entry.get("archived"):
            private += 1
            continue
        public.append(repo)
    return public, private


def count_jobs(owner, repo, run_id, get):
    """(running, total) for one run, or (None, None) when its jobs could not be read."""
    try:
        doc = get(jobs_url(owner, repo, run_id))
    except (urllib.error.URLError, OSError, ValueError):
        return None, None
    jobs = doc.get("jobs") or []
    running = sum(1 for j in jobs if j.get("status") == "in_progress")
    return running, len(jobs)


def refusal_body(problem):
    """What the API said, when it refused: the status line alone does not name the limit."""
    if not isinstance(problem, urllib.error.HTTPError):
        return ""
    try:
        body = (problem.read() or b"").decode("utf-8", "replace").strip()
    except Exception:
        return ""
    if not body:
        return ""
    message = ""
    try:
        message = (json.loads(body).get("message") or "").strip()
    except ValueError:
        message = body
    message = " ".join(message.split())[:200]
    return (": " + message) if message else ""


def _refused_without_a_wait(problem):
    """True when the API refused the call and did not say how long to wait."""
    if not isinstance(problem, urllib.error.HTTPError) or problem.code not in (403, 429):
        return False
    return api_budget.reset_wait(getattr(problem, "headers", None)) is None


def carry_repo(snapshot, previous, repo, window_start):
    """Keep what the last snapshot knew about a repository this run could not read.

    A refusal is not evidence that a repository went quiet. Dropping its runs made the page show
    104 failures where the collection before it showed 212 (31 December 2026), and a reader cannot
    tell an estate that got better from a collector that could not look. The entries are copied
    as they were, so the page still says when each run finished.
    """
    if not previous:
        return 0
    carried = 0
    for section in ("failures", "running", "queued"):
        for entry in previous.get(section) or []:
            if entry.get("repo") != repo:
                continue
            if section == "failures":
                finished = parse_iso(entry.get("finished_at"))
                if finished is not None and finished < window_start:
                    continue
            snapshot[section].append(dict(entry))
            carried += 1
    return carried


def collect(owner=OWNER, repos=None, token=None, get=None, now=None, private=0, previous=None,
            pause=0.0, pace=0.0, sleep=time.sleep):
    """Read every public repository's recent runs and write one snapshot.

    One request per repository, plus one per running run for its job count. A repository that
    cannot be read is named in the snapshot rather than silently counted as quiet.
    """
    get = get or (lambda url: get_json(url, token))
    now = now or now_utc()
    snapshot = {
        "collected_at": iso(now),
        "owner": owner,
        "pool": {"limit": POOL_LIMIT, "in_use": 0, "runs": []},
        "running": [],
        "queued": [],
        "failures": [],
        "repos": {"read": 0, "failed": [], "carried": [], "not_public": private},
        "notes": [],
    }
    window_start = now - datetime.timedelta(hours=FAILURE_WINDOW_HOURS)
    for repo in repos or []:
        runs = []
        problem = None
        for attempt in range(1, READ_ATTEMPTS + 1):
            runs = []
            try:
                for page in range(1, RUNS_PAGES + 1):
                    doc = get(runs_url(owner, repo, page=page))
                    batch = doc.get("workflow_runs") or []
                    runs.extend(batch)
                    if len(batch) < RUNS_PER_PAGE:
                        break
                    # The window is on the finish time, so the page to stop after is the one
                    # holding a run that finished before it opened: everything after that is
                    # outside the window.
                    finished = [parse_iso(r.get("updated_at")) for r in batch]
                    finished = [f for f in finished if f]
                    if finished and min(finished) < window_start:
                        break
                problem = None
                break
            except urllib.error.HTTPError as refused:
                problem = refused
                wait = api_budget.reset_wait(getattr(refused, "headers", None))
                if refused.code not in (403, 429) or attempt == READ_ATTEMPTS:
                    break
                if wait is None or wait > READ_WAIT_LIMIT:
                    break
                snapshot["notes"].append(
                    "%s was refused (%s); waiting %.0fs and reading it again"
                    % (repo, refused, wait))
                sleep(wait)
            except (urllib.error.URLError, OSError, ValueError) as other:
                problem = other
                break
        if problem is not None:
            snapshot["repos"]["failed"].append(repo)
            snapshot["notes"].append("%s could not be read: %s%s"
                                     % (repo, problem, refusal_body(problem)))
            if carry_repo(snapshot, previous, repo, window_start):
                snapshot["repos"]["carried"].append(repo)
            if _refused_without_a_wait(problem):
                # A refusal that names no wait is the API refusing this token, not this repository.
                # Asking the other ninety repositories the same question turns one refusal into
                # ninety-seven and makes the limit last longer; stop here and keep what the last
                # snapshot knew about everything not read.
                snapshot["notes"].append(
                    "stopped reading after %s: the API refused the call and named no wait, so the "
                    "rest of the registry keeps the last snapshot's runs" % repo)
                unread = [r for r in (repos or []) if r not in snapshot["repos"]["failed"]]
                for rest in unread:
                    snapshot["repos"]["failed"].append(rest)
                    if carry_repo(snapshot, previous, rest, window_start):
                        snapshot["repos"]["carried"].append(rest)
                break
            continue
        snapshot["repos"]["read"] += 1
        if pace:
            sleep(pace)
        for run in runs:
            status = run.get("status") or ""
            workflow = run.get("name") or "(unnamed workflow)"
            common = {
                "repo": repo,
                "workflow": workflow,
                "run": run.get("run_number"),
                "url": run.get("html_url"),
                "branch": run.get("head_branch"),
                "event": run.get("event"),
            }
            if status == "in_progress":
                started = parse_iso(run.get("run_started_at")) or parse_iso(run.get("created_at"))
                running, total = count_jobs(owner, repo, run.get("id"), get)
                entry = dict(common)
                entry.update({
                    "started_at": iso(started) if started else None,
                    "elapsed_minutes": None if started is None
                    else round(minutes_between(started, now), 1),
                    "jobs_running": running,
                    "jobs_total": total,
                })
                snapshot["running"].append(entry)
            elif status in QUEUED:
                created = parse_iso(run.get("created_at"))
                entry = dict(common)
                entry.update({
                    "status": status,
                    "created_at": iso(created) if created else None,
                    "waiting_minutes": None if created is None
                    else round(minutes_between(created, now), 1),
                })
                snapshot["queued"].append(entry)
            elif status == "completed" and run.get("conclusion") in FAILED:
                finished = parse_iso(run.get("updated_at"))
                if finished and finished >= window_start:
                    entry = dict(common)
                    entry.update({
                        "id": run.get("id"),
                        "conclusion": run.get("conclusion"),
                        "finished_at": iso(finished),
                    })
                    snapshot["failures"].append(entry)
    attribute(snapshot)
    snapshot["classified"] = classify_pairs(snapshot["failures"], owner, get, previous,
                                            pause=pause, sleep=sleep)
    snapshot["causes"] = summarise_causes(snapshot["failures"], snapshot["classified"])
    snapshot["summary"] = summary(snapshot)
    return snapshot


CAUSES = (
    # The steps that mean the same thing, and what that thing is. The note is what the page says
    # under the cause, because a count without the reason is another number to go and look up.
    (("Coverage gate", "Gate coverage at 100", "Gate every class at 100", "Gate the merged figure",
      "Gate the fork's own code at 100", "Coverage by class", "Instrumented tests with coverage",
      "Gate the figure at every range covered"),
     "the coverage gate",
     # Written as what the step does, not as the rule it enforces tonight: the 100 gate is being
     # replaced by a floor, and a description that names 100 would then explain a rule nobody runs
     # (main, 31 December 2026). The last sentence says where the fix is, because a repository
     # still on a flat floor fails here every time by design and the reader would otherwise take
     # it for work on that repository (main, 1 January 2027).
     "the step that checks coverage failed: the figure the run measured is under the floor this "
     "repository sets. Where the floor is still a flat one, the fix is that repository's ratchet, "
     "not more tests"),
    (("Keep the unit test report",),
     "the unit-test report was not kept",
     "the tests, the gate and the record all passed; only the step that keeps the XML failed"),
    (("Lint, format", "Every check", "One report, one gate"),
     "a combined check step",
     # Named for what the step is, not for the list of checks it runs tonight: the list changes
     # (mutation testing is leaving the repositories) and a description that names it would go
     # stale the way the coverage one did (main, 31 December 2026).
     "one step runs several checks together, so the run says the step failed rather than which "
     "check did"),
    (("deploy-pages", "Deploy to GitHub Pages", "Configure GitHub Pages"),
     "the Pages deploy",
     "the site was built and the artifact uploaded; the deploy itself failed"),
    (("recorded identity",),
     "the identity guard",
     "a pushed commit carries an identity this repository does not record"),
    (("Record this run's coverage", "Write them into the history", "Write it into the history",
      "Record this run's point"),
     "the coverage recorder",
     "the step that writes the run's coverage point failed, so the page loses that point"),
    (("emulator", "instrumentation tests on an emulator"),
     "an emulator or device test",
     "the test needs a device or emulator and failed there"),
    (("Run the app on an emulator",), "an emulator or device test",
     "the test needs a device or emulator and failed there"),
    (("cargo-deny",), "cargo-deny", "the dependency policy check failed"),
    (("divergence table",), "the divergence check",
     "the fork's table of upstream differences failed"),
    (("Snapshot public data",), "a closed repository's schedule",
     "the repository this workflow belongs to is closed, and its schedule still fires"),
    (("Repair what collided",), "the entry pipeline",
     "the step that repairs an entry's collided fields and fills what the page says failed"),
    (("Open the pull request",), "the pull-request step",
     "the entry could not open its pull request"),
    (("refresh the coverage data",), "the page's own stale-data dispatch",
     "the page build tried to refresh the aggregate and the dispatch failed"),
    (("Two runs of every pass",), "a browser pass that disagreed with itself",
     "the same pass run twice gave two answers, which is the rule failing rather than the page"),
    (("Delta Chat's own suites",), "an upstream fork's own suites", "the upstream suite failed"),
    (("build debug APK",), "the APK build", "the app did not build"),
    (("Build and stage the kaji",), "the kaji gallery publish",
     "the gallery pages were not published"),
    (("Check generated pages are up to date",), "the kaji permalink check",
     "a generated page is out of date with its source"),
    (("Record the authors this repository does not know",), "the contributor recorder",
     "the recorder could not write the author it was told to record"),
)


def failing_steps(owner, repo, run_id, get, sleep=time.sleep, attempts=3):
    """The names of the steps that failed in a run, or None when its jobs cannot be read.

    Three attempts, pausing 2 seconds after the first refusal and 4 after the second. Reading
    every pair's jobs in one pass is the burst that makes GitHub answer 403: one retry after 1.5
    seconds still left 27 of 76 pairs unread on 31 December 2026, and at 02:43 the next morning,
    when a night's batch had made the population three times bigger, 384 of 590 failed runs across
    144 pairs went unread. Retrying inside the same burst is not what fixes that - the reads are
    spaced instead (collect's pause) - and a refusal after the third attempt is reported as unread,
    never guessed at.
    """
    doc = None
    for attempt in range(1, attempts + 1):
        try:
            doc = get(jobs_url(owner, repo, run_id))
            break
        except (urllib.error.URLError, OSError, ValueError):
            if attempt == attempts:
                return None
            sleep(2.0 * attempt)
    steps = []
    for job in doc.get("jobs") or []:
        if job.get("conclusion") not in ("failure", "timed_out"):
            continue
        for step in job.get("steps") or []:
            if step.get("conclusion") == "failure":
                steps.append(step.get("name") or "")
    return steps


FAMILIES = (
    # A step nobody has seen before is still one of a few kinds of work. Matching the kind rather
    # than the exact name is what keeps the page from growing a new cause per repository as the
    # step names drift (main, 31 December 2026: the first snapshot's causes had eleven one-run
    # buckets that were all a linter, a build or a test suite under a different name).
    (("mutant", "mutation"), "mutation testing",
     "the step that changes the code on purpose and expects a test to fail"),
    (("dependabot",), "dependency updates", "the dependency update run failed"),
    (("format",), "the formatter", "the formatting check failed"),
    (("lint",), "the linter", "the lint check failed"),
    (("analysis",), "static analysis", "the analysis step failed"),
    (("pin",), "the pin check", "a pinned reference does not match what it points at"),
    (("hk run", "hook"), "the local checks", "the repository's own pre-push checks failed"),
    # Before the coverage family: a step called "Unit tests under coverage" is a test suite that
    # failed, not the gate that reads a figure.
    (("test",), "the tests", "the test suite failed"),
    (("coverage", "gate"), "the coverage gate",
     "the step that checks coverage failed: the figure the run measured is under the floor this "
     "repository sets. Where the floor is still a flat one, the fix is that repository's ratchet, "
     "not more tests"),
    # The ratchet's floor step. A run recorded before the titles existed cannot say which of the
    # two it was, so the step's own name is the cause and the note says what the two are.
    (("floor",), "the ratchet floor",
     "the step that holds this repository's coverage floor failed: either a figure fell below the "
     "best ever recorded, which is a real drop, or the step could not read a report, which is the "
     "measurement failing - a run with a title says which"),
    (("build",), "the build", "the build failed"),
)


NOT_MEASURED_TITLE = "coverage ratchet NOT MEASURED"
BELOW_FLOOR_TITLE = "coverage ratchet BELOW FLOOR"
NO_REPORT_TITLE = "coverage ratchet NO USABLE REPORT"


def annotation_titles(owner, repo, run_id, get, sleep=time.sleep, attempts=3):
    """The annotation titles a run's failed jobs carry, or None when they cannot be read.

    A step that fails with `::error title=...::` leaves a title that is a summary in its own
    right, and the queue reads it rather than fetching an artifact or grepping a step's log: a
    log line that is reworded stops matching and nothing says so, while a title is data. One jobs
    read, then one read per failed job, and only for the pairs whose failing step is the coverage
    ratchet or gate - the cost is paid where the question is.
    """
    doc = None
    for attempt in range(1, attempts + 1):
        try:
            doc = get(jobs_url(owner, repo, run_id))
            break
        except (urllib.error.URLError, OSError, ValueError):
            if attempt == attempts:
                return None
            sleep(2.0 * attempt)
    titles = []
    for job in doc.get("jobs") or []:
        if job.get("conclusion") not in ("failure", "timed_out"):
            continue
        url = job.get("check_run_url")
        if not url:
            continue
        try:
            for found in get(url + "/annotations") or []:
                titles.append(found.get("title") or "")
        except (urllib.error.URLError, OSError, ValueError):
            return None
    return titles


def classify(steps, titles=None):
    """(cause, what it is) from the failing step names of one run.

    The named causes come first, then the kind of work the step is, and only then the step's own
    name: a one-off cause is honest, but a page with thirty of them explains nothing.
    """
    if not steps:
        # The note said "what a workflow file that cannot run looks like", which the data does not
        # support: senyap's Rust CI run 53033775329 has twelve jobs that succeeded, three the
        # concurrency group cancelled, and none that failed, and it is counted here as a failure.
        # A run superseded by a newer one on the same group is the ordinary shape of this cause
        # (main, 1 January 2027: "a page that asserts what the data does not support").
        return ("no failing step recorded",
                "no job in the run failed: most often every job was cancelled by its own "
                "concurrency group when a newer run superseded it", "")
    if titles and any(t.startswith(NO_REPORT_TITLE) for t in titles):
        # The step could not read what it was asked to judge, so nothing was measured. That is not
        # a figure that fell and it is not a run that broke: it is the measurement failing, and its
        # fix is the report or the path to it.
        return ("the ratchet could not measure",
                "the step that holds the floor could not read a report, so nothing was judged - "
                "this is the measurement failing, not a figure that fell", steps[0])
    if titles and any(t.startswith(BELOW_FLOOR_TITLE) for t in titles):
        # A real drop: the figure this run measured is under the best the repository has recorded,
        # by more than the measurement's own noise. It belongs beside the coverage-gate reds.
        return ("the ratchet floor",
                "a measure fell below the best this repository has recorded, by more than that "
                "measurement's own noise - the code changed and coverage went down", steps[0])
    if titles and any(t.startswith(NOT_MEASURED_TITLE) for t in titles):
        # The step exited 3 on purpose: the history has points and not one of them is comparable,
        # so no floor is held. That is a state to fix by naming a source, not a run that broke,
        # and counting it as a failure is what makes a red stop meaning anything.
        return ("not measured",
                "the coverage ratchet held no floor: no point in this repository's history names "
                "the code it measured, so nothing was being defended", steps[0])
    # The earliest failing step decides, and the cause names that step. A later failure is usually
    # a consequence: kokok run 52995300149 failed at "cold-start public-key regression in a fresh
    # worker" and then at "Keep the unit test report" only because there was no report to keep, and
    # filing that run under the report told a reader the wrong thing (main, 31 December 2026: "the
    # first failing step wins").
    for step in steps:
        for needles, cause, note in CAUSES:
            if any(needle.lower() in step.lower() for needle in needles):
                return cause, note, step
        for needles, cause, note in FAMILIES:
            if any(needle in step.lower() for needle in needles):
                return cause, note, step
    return "other: " + steps[0][:70], "", steps[0]


def classify_pairs(failures, owner, get, previous=None, pause=0.0, sleep=time.sleep):
    """One cause per repository and workflow, read from that pair's newest failed run.

    A cause is what the failing step is called, grouped into the handful of things that actually
    go wrong. The classification is per pair rather than per run because the same step fails every
    time in the same place, and reading every run's jobs would cost a request per run; a pair whose
    newest failed run has not changed keeps the cause the previous snapshot recorded. Reads are
    spaced by pause: the API's secondary limit answers the rate the requests arrive at.
    """
    newest = {}
    for failure in failures:
        key = "%s|%s" % (failure["repo"], failure["workflow"])
        if key not in newest or (failure.get("finished_at") or "") > (newest[key].get("finished_at") or ""):
            newest[key] = failure
    known = (previous or {}).get("classified") or {}
    # Read the pairs that fail most first. A busy night puts more pairs in front of the budget than
    # one collection can read, and the page is more useful explaining the pairs that account for
    # most of the failures than a random half of them: the unread ones are then the tail.
    counts = {}
    for failure in failures:
        key = "%s|%s" % (failure["repo"], failure["workflow"])
        counts[key] = counts.get(key, 0) + 1
    classified = {}
    reads = 0
    for key, failure in sorted(newest.items(), key=lambda item: (-counts.get(item[0], 0), item[0])):
        old = known.get(key)
        # The steps are what is kept, not the cause: a cause is derived from them when the page is
        # summarised, so renaming or regrouping a cause relabels every pair without reading a
        # single run again, and a pair's label can never drift from the step it failed at.
        if old and old.get("run") == failure.get("id") and old.get("steps") is not None:
            classified[key] = old
            continue
        if reads >= PAIR_READS_PER_RUN:
            # The rest are read on the next collection: the page says "unread" for them rather
            # than spending the whole budget in one burst.
            classified[key] = {"run": failure.get("id"), "steps": None}
            continue
        reads += 1
        # The pause the collector passes was accepted and never used: it was handed to this
        # function and no read ever waited, so the only thing spacing the requests was the pace
        # between repositories. That is why the first pacing change moved 384 unread to 267
        # instead of clearing them.
        if pause and reads > 1:
            sleep(pause)
        steps = failing_steps(owner, failure["repo"], failure.get("id"), get)
        titles = None
        if steps and any("coverage" in (name or "").lower() or "ratchet" in (name or "").lower()
                         or "floor" in (name or "").lower()
                         for name in steps):
            titles = annotation_titles(owner, failure["repo"], failure.get("id"), get)
        if steps is None and old and old.get("run") == failure.get("id"):
            # The read failed, which says nothing about the run: keep the steps the last snapshot
            # had for the same run rather than replacing them with "unread".
            classified[key] = old
            continue
        classified[key] = {"run": failure.get("id"), "steps": steps, "titles": titles}
    return classified


def summarise_causes(failures, classified):
    """The failures counted by cause, with the repositories each one hits.

    The cause is derived here, from the failing steps the collector kept for the pair, so the
    newest run shown under a cause is always a run whose step is that cause: a label carried over
    from an older snapshot cannot outlive the step it described.
    """
    rows = {}
    for failure in failures:
        entry = classified.get("%s|%s" % (failure["repo"], failure["workflow"])) or {}
        steps = entry.get("steps")
        if steps is None:
            cause, note, matched = ("unread",
                                    "this run's jobs could not be read, so its cause is unknown",
                                    "")
        else:
            cause, note, matched = classify(steps, entry.get("titles"))
        row = rows.setdefault(cause, {"cause": cause, "note": note,
                                      "runs": 0, "repos": set(), "newest": None})
        row["runs"] += 1
        row["repos"].add(failure["repo"])
        if row["newest"] is None or (failure.get("finished_at") or "") > row["newest"]["finished_at"]:
            row["newest"] = {"repo": failure["repo"], "workflow": failure["workflow"],
                             "run": failure["run"], "url": failure["url"],
                             "step": matched,
                             "finished_at": failure.get("finished_at")}
    out = sorted(rows.values(), key=lambda row: (-row["runs"], row["cause"]))
    for row in out:
        row["repos"] = sorted(row["repos"])
    return out


def attribute(snapshot):
    """Say what each waiting run is behind, and who is holding the pool.

    Two causes a reader can act on: another run of the same workflow that has not finished (a
    concurrency group, which most workflows in this account set), or the account's 20-job pool
    being full. Anything else is waiting for a runner, which is GitHub's queue and not a fact
    about this account. The three are told apart by what the run list and the job counts say, not
    guessed at.
    """
    running_by_workflow = {}
    for run in snapshot["running"]:
        running_by_workflow.setdefault((run["repo"], run["workflow"]), run)
    in_use = sum(r.get("jobs_running") or 0 for r in snapshot["running"])
    snapshot["pool"]["in_use"] = in_use
    snapshot["pool"]["runs"] = sorted(
        ({"repo": r["repo"], "workflow": r["workflow"], "run": r["run"],
          "jobs_running": r.get("jobs_running"), "jobs_total": r.get("jobs_total"),
          "elapsed_minutes": r.get("elapsed_minutes")} for r in snapshot["running"]),
        key=lambda r: (-(r["jobs_running"] or 0), -(r["elapsed_minutes"] or 0)))
    for run in snapshot["queued"]:
        ahead = running_by_workflow.get((run["repo"], run["workflow"]))
        if ahead is not None:
            run["reason"] = "same workflow"
            run["behind"] = "run %s of the same workflow, %s in" % (
                ahead["run"], span(ahead.get("elapsed_minutes")))
        elif in_use >= snapshot["pool"]["limit"]:
            run["reason"] = "the pool"
            run["behind"] = "the pool: %d of %d jobs in use" % (
                in_use, snapshot["pool"]["limit"])
        else:
            run["reason"] = "GitHub's queue"
            run["behind"] = "GitHub's queue: %d of %d in use" % (
                in_use, snapshot["pool"]["limit"])
    snapshot["running"].sort(key=lambda r: -(r.get("elapsed_minutes") or 0))
    snapshot["queued"].sort(key=lambda r: -(r.get("waiting_minutes") or 0))
    snapshot["failures"].sort(key=lambda r: r.get("finished_at") or "", reverse=True)
    return snapshot


def oldest_waiting(snapshot):
    """The run a reader is waiting on: the one that has been waiting longest."""
    queued = snapshot.get("queued") or []
    return queued[0] if queued else None


def summary(snapshot):
    pool = snapshot.get("pool") or {}
    return {
        "running": len(snapshot.get("running") or []),
        "queued": len(snapshot.get("queued") or []),
        "failures": len(snapshot.get("failures") or []),
        "failure_repos": len({r.get("repo") for r in snapshot.get("failures") or []}),
        "in_use": pool.get("in_use") or 0,
        "limit": pool.get("limit") or POOL_LIMIT,
    }


def render(snapshot, raw_url=RAW):
    """The page: a reader's page, so the numbers first and the explanation short.

    The tables are drawn by the page's own script from the snapshot, and that snapshot is either
    the one committed when this page was built or a newer one read from the repository when the
    page is opened. Reading the committed file at build time only would put the page a whole site
    build behind the collector, and a site build here runs about daily; the fetch is one request
    to GitHub, no token, and nothing else is contacted. A reader whose fetch fails keeps the
    snapshot that was built in, and the age line still says how old it is.
    """
    document = json.dumps(snapshot, sort_keys=True).replace("</", "<\\/")
    collected = parse_iso(snapshot.get("collected_at"))
    page = PAGE
    for name, value in (
            ("title", "Queue"),
            ("collected", html.escape(stamp(collected) if collected else "no snapshot collected yet")),
            ("point", html.escape(snapshot.get("collected_at") or "")),
            ("raw", html.escape(raw_url)),
            ("snapshot", document)):
        page = page.replace("{%s}" % name, value)
    return page


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="patuh.css">
</head><body>
<div class="top"><h1>{title}</h1><p class="updated"><b class="age" data-point="{point}" data-stamp="{collected}">collected {collected}</b></p></div>
<div id="body"><p class="note">Drawing the snapshot...</p></div>
<noscript><p class="note">This page draws its tables from the snapshot with a small script, so it
needs JavaScript. The snapshot itself is <code>queue.json</code> in the repository.</p></noscript>
<script type="application/json" id="snapshot">{snapshot}</script>
<script>
/* The page draws what the collector collected, and says when. Nothing here is live: a snapshot is
   collected on a schedule and on request, and GitHub's scheduler here does not honour short
   intervals, so the honest thing to show is the moment it was collected and how long ago that was.
   The age is read against the reader's clock rather than baked in at build time, the way the
   coverage page does it: a page cached or forwarded must still be able to say it is old. */
(function () {
  var RAW = '{raw}';
  var STALE_MINUTES = 60;
  var FAILURE_ROWS = 25;
  var built = null;
  try { built = JSON.parse(document.getElementById('snapshot').textContent); } catch (e) { built = null; }

  function minutesSince(point) {
    var then = Date.parse(point || '');
    if (isNaN(then)) return null;
    return Math.floor((Date.now() - then) / 60000);
  }
  function human(minutes) {
    if (minutes === null) return 'an unrecorded time';
    if (minutes < 1) return 'under a minute';
    if (minutes < 60) return minutes + (minutes === 1 ? ' minute' : ' minutes');
    if (minutes < 60 * 24) return (minutes / 60).toFixed(1) + ' hours';
    return (minutes / (60 * 24)).toFixed(1) + ' days';
  }
  function span(minutes) {
    if (minutes === null || minutes === undefined) return 'unknown';
    if (minutes < 1) return 'under a minute';
    if (minutes < 90) return Math.round(minutes) + (Math.round(minutes) === 1 ? ' minute' : ' minutes');
    if (minutes < 60 * 24) return (minutes / 60).toFixed(1) + ' hours';
    return (minutes / (60 * 24)).toFixed(1) + ' days';
  }
  function short(minutes) {
    if (minutes === null || minutes === undefined) return 'unknown';
    if (minutes < 1) return 'now';
    if (minutes < 60) return Math.round(minutes) + ' min';
    if (minutes < 60 * 24) return (minutes / 60).toFixed(1) + ' h';
    return (minutes / (60 * 24)).toFixed(1) + ' d';
  }
  /* The page writes its moments in WIB, the way the coverage page does, so a reader compares
     them to the clock on the wall rather than converting from UTC. */
  function wib(iso) {
    var d = new Date(iso || '');
    if (isNaN(d)) return '';
    var parts = d.toLocaleString('en-GB', {timeZone: 'Asia/Jakarta', day: '2-digit',
      month: 'short', hour: '2-digit', minute: '2-digit', hour12: false}).split(',');
    return parts.join(',').replace(',', '') + ' WIB';
  }
  /* Only the clock time: the page is read as "how long ago", and the date is one line of the
     snapshot away. */
  function clock(iso) {
    var d = new Date(iso || '');
    if (isNaN(d)) return '';
    return d.toLocaleTimeString('en-GB', {timeZone: 'Asia/Jakarta', hour: '2-digit',
      minute: '2-digit', hour12: false}) + ' WIB';
  }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function link(href, text) {
    var a = el('a', null, text);
    a.href = href;
    return a;
  }
  function table(headers, rows, cls) {
    var t = el('table', cls);
    t.setAttribute('role', 'table');
    var head = el('thead');
    head.setAttribute('role', 'rowgroup');
    var tr = el('tr');
    tr.setAttribute('role', 'row');
    headers.forEach(function (h) {
      var th = el('th', null, h);
      th.setAttribute('scope', 'col');
      th.setAttribute('role', 'columnheader');
      tr.appendChild(th);
    });
    head.appendChild(tr);
    t.appendChild(head);
    var body = el('tbody');
    rows.forEach(function (cells) {
      var row = el('tr');
      row.setAttribute('role', 'row');
      cells.forEach(function (cell, i) {
        var label = headers[i];
        var node;
        if (i === 0) {
          node = el('th', cell.cls || null);
          node.setAttribute('scope', 'row');
          node.setAttribute('role', 'rowheader');
        } else {
          node = el('td', cell.cls || null);
          node.setAttribute('role', 'cell');
        }
        if (label) node.setAttribute('data-label', label);
        if (cell.href) node.appendChild(link(cell.href, cell.text));
        else node.textContent = cell.text === undefined || cell.text === null ? '' : String(cell.text);
        (cell.subs || []).forEach(function (line) {
          if (!line) return;
          var text = typeof line === 'string' ? line : line.text;
          var cls = typeof line === 'string' ? 'sub' : 'sub ' + (line.cls || '');
          if (text) node.appendChild(el('span', cls.trim(), text));
        });
        row.appendChild(node);
      });
      body.appendChild(row);
    });
    t.appendChild(body);
    return t;
  }
  /* How many repositories the failures touch. The collector writes it into the summary, and it is
     counted here too so a snapshot taken before that field existed still says it. */
  function failureRepos(snap) {
    if ((snap.summary || {}).failure_repos) return snap.summary.failure_repos;
    var seen = {};
    (snap.failures || []).forEach(function (r) { seen[r.repo] = true; });
    return Object.keys(seen).length;
  }
  /* How many repositories the failures touch. The collector writes it into the summary, and it is
     counted here too so a snapshot taken before that field existed still says it. */
  function failureRepos(snap) {
    if ((snap.summary || {}).failure_repos) return snap.summary.failure_repos;
    var seen = {};
    (snap.failures || []).forEach(function (r) { seen[r.repo] = true; });
    return Object.keys(seen).length;
  }
  function section(title, node) {
    var wrap = document.createDocumentFragment();
    wrap.appendChild(el('h2', null, title));
    wrap.appendChild(node);
    return wrap;
  }
  function nothing(text) {
    return el('p', 'empty', text);
  }
  function draw(snap) {
    var body = document.getElementById('body');
    while (body.firstChild) body.removeChild(body.firstChild);
    var s = snap.summary || {};
    var pool = snap.pool || {};
    var age = minutesSince(snap.collected_at);
    var line = document.querySelector('.age');
    if (line) {
      /* The age, with the clock time in brackets: the date is on the line only when the reader
         has no JavaScript, because at 390px a full stamp wraps the line and the sticky table head
         then sits over the first row. */
      line.textContent = snap.collected_at
        ? 'collected ' + human(age) + ' ago (' + clock(snap.collected_at) + ')'
        : 'no snapshot collected yet';
      if (age !== null && age > STALE_MINUTES) line.className = 'age stale';
    }
    if (!snap.collected_at) {
      body.appendChild(el('p', 'note', 'No snapshot has been collected yet. The queue snapshot ' +
        'workflow writes one on a schedule and on request; this page draws whatever it last wrote.'));
      return;
    }
    var lead = el('p', 'lead');
    lead.innerHTML = '<strong>' + (s.running || 0) + '</strong> running, <strong>' +
      (s.queued || 0) + '</strong> waiting, <strong>' + (pool.in_use || 0) + ' of ' +
      (pool.limit || 20) + '</strong> job slots in use, <strong>' + (s.failures || 0) +
      '</strong> failed runs in the last 24 hours' +
      (failureRepos(snap) ? ' across ' + failureRepos(snap) + ' repositories' : '') +
      ((snap.causes || []).length ? ', in ' + snap.causes.length + ' causes' : '') + '.';
    body.appendChild(lead);
    /* A collection that could not read a repository keeps the last snapshot's runs for it, so the
       count above is a lower bound rather than a fresh read. Saying that next to the number is the
       difference between an estate that got better and a collector that could not look (31
       December 2026: 97 of 97 refused, and the page still read "104 failed"). */
    var unread = ((snap.repos || {}).failed || []).length;
    if (unread) {
      var total = unread + ((snap.repos || {}).read || 0);
      var gap = el('p', 'note');
      gap.innerHTML = '<strong>' + unread + ' of ' + total + ' repositories could not be read this ' +
        'collection</strong>, so their runs are the ones the last snapshot held: treat the count ' +
        'above as a lower bound until a collection reads them all.';
      body.appendChild(gap);
    }
    var oldest = (snap.queued || [])[0];
    var wait = el('p', 'waiting');
    if (oldest) {
      wait.innerHTML = 'Waiting longest: <b>' + escapeText(oldest.repo) + ' &middot; ' +
        escapeText(oldest.workflow) + ' &middot; run ' + escapeText(oldest.run) + '</b>, waiting ' +
        span(oldest.waiting_minutes) + ', behind ' + escapeText(oldest.behind) + '.';
    } else {
      wait.textContent = 'Nothing is waiting.';
    }
    body.appendChild(wait);

    body.appendChild(section('Running now', (snap.running || []).length ? table(
      ['Repository', 'Workflow', 'Run', 'Running for', 'Jobs', 'Branch'],
      (snap.running || []).map(function (r) {
        return [
          {text: r.repo, href: r.url},
          {text: r.workflow},
          {text: r.run},
          {text: short(r.elapsed_minutes), cls: 'num'},
          {text: (r.jobs_running === null || r.jobs_running === undefined) ? 'unread'
            : r.jobs_running + '/' + r.jobs_total, cls: 'num'},
          {text: r.branch || ''}
        ];
      }), 'wrap') : nothing('Nothing is running.')));

    body.appendChild(section('Waiting, oldest first', (snap.queued || []).length ? table(
      ['Repository', 'Workflow', 'Run', 'Waiting', 'Behind'],
      (snap.queued || []).map(function (r) {
        return [
          {text: r.repo, href: r.url},
          {text: r.workflow},
          {text: r.run},
          {text: short(r.waiting_minutes), cls: 'num'},
          {text: r.behind}
        ];
      }), 'wrap') : nothing('Nothing is waiting.')));

    var bar = el('div', 'pool');
    var filled = el('span');
    var share = pool.limit ? Math.min(100, Math.round(100 * (pool.in_use || 0) / pool.limit)) : 0;
    filled.style.width = share + '%';
    bar.appendChild(filled);
    var poolBlock = document.createDocumentFragment();
    poolBlock.appendChild(el('p', 'pool-label',
      (pool.in_use || 0) + ' of ' + (pool.limit || 20) + ' concurrent jobs in use (GitHub Free: ' +
      (pool.limit || 20) + ' standard jobs)'));
    poolBlock.appendChild(bar);
    if ((pool.runs || []).length) {
      poolBlock.appendChild(table(
        ['Repository', 'Workflow', 'Jobs running', 'Of the run', 'Running for'],
        (pool.runs || []).map(function (r) {
          return [
            {text: r.repo},
            {text: r.workflow},
            {text: r.jobs_running === null || r.jobs_running === undefined ? 'unread' : r.jobs_running, cls: 'num'},
            {text: r.jobs_total === null || r.jobs_total === undefined ? 'unread' : r.jobs_total, cls: 'num'},
            {text: short(r.elapsed_minutes), cls: 'num'}
          ];
        }), 'wrap'));
    } else {
      poolBlock.appendChild(nothing('No job is running, so the pool is free.'));
    }
    body.appendChild(section('Who is holding the pool', poolBlock));

    /* Failures are counted per repository and workflow, newest first: a red that repeats every
       push is one thing to fix, not thirty rows, and a list of a hundred rows is a queue of its
       own (Irvan asked for recent failures so a red does not hide behind the queue). The count
       says how often it has failed in the day; the link goes to the newest run. */
    var groups = [];
    var byKey = {};
    (snap.failures || []).forEach(function (r) {
      var key = r.repo + '|' + r.workflow;
      if (!byKey[key]) {
        byKey[key] = {repo: r.repo, workflow: r.workflow, url: r.url, run: r.run,
                      when: r.finished_at, count: 0, how: r.conclusion};
        groups.push(byKey[key]);
      }
      byKey[key].count += 1;
    });
    var shown = groups.slice(0, FAILURE_ROWS);
    var failureBlock = document.createDocumentFragment();
    if (groups.length) {
      failureBlock.appendChild(table(
        ['Repository', 'Workflow', 'Newest run', 'When (WIB)', 'Failures in 24h'],
        shown.map(function (g) {
          return [
            {text: g.repo, href: g.url},
            {text: g.workflow},
            {text: g.run},
            {text: wib(g.when).replace(' WIB', ''), cls: 'num when'},
            {text: g.count, cls: 'num'}
          ];
        }), 'wrap'));
      if (groups.length > shown.length) {
        failureBlock.appendChild(el('p', 'note', 'Showing the newest ' + shown.length + ' of ' +
          groups.length + ' failing repository and workflow pairs; the rest are in queue.json.'));
      }
    } else {
      failureBlock.appendChild(nothing('Nothing failed in the last 24 hours.'));
    }
    body.appendChild(section('Failed in the last 24 hours', failureBlock));

    /* The same failures counted by cause: the failures table says which repository is red, this
       one says how many distinct problems there are. Both are drawn from the one snapshot, so a
       count here and a count there cannot disagree (main, 31 December 2026). */
    var causes = snap.causes || [];
    var causeBlock = document.createDocumentFragment();
    if (causes.length) {
      causeBlock.appendChild(table(
        ['Cause', 'Failed runs', 'Newest run'],
        causes.map(function (c) {
          var repos = c.repos || [];
          return [
            {text: c.cause, subs: [c.note || '',
              repos.length ? 'In ' + repos.length + (repos.length === 1 ? ' repository' : ' repositories') : '',
              // The names are the first thing to go on a phone: the failures table above already
              // lists every repository and workflow, and fifteen names in a narrow column make a
              // row thirty lines tall (main, 31 December 2026).
              repos.length ? {text: ': ' + repos.join(', ') + '.', cls: 'repos'} : '']},
            {text: c.runs, cls: 'num'},
            {text: c.newest ? (c.newest.repo + ' \u00b7 ' + c.newest.workflow + ' \u00b7 run ' +
              c.newest.run) : '', href: c.newest ? c.newest.url : null,
             subs: [c.newest && c.newest.step ? 'failed at: ' + c.newest.step : '']}
          ];
        }), 'wrap causes'));
      causeBlock.appendChild(el('p', 'note', causes.length + ' cause' +
        (causes.length === 1 ? '' : 's') + ' in the ' + (snap.failures || []).length +
        ' failed runs above.'));
    } else {
      causeBlock.appendChild(nothing('No failure to explain.'));
    }
    body.appendChild(section('What the failures are', causeBlock));

    var repos = snap.repos || {};
    var notes = el('p', 'note');
    notes.textContent = 'Read ' + (repos.read || 0) + ' public repositories with the workflow\\'s own token. ' +
      (repos.not_public ? repos.not_public + ' private repositories are not read. ' : '') +
      ((repos.failed || []).length ? 'Could not be read this time: ' + repos.failed.join(', ') + '. ' : '') +
      ((repos.carried || []).length ? 'Their runs are the ones the last snapshot held, not a fresh read: ' +
        repos.carried.join(', ') + '. ' : '') +
      'A snapshot is collected on a schedule and on request (the queue snapshot workflow), so this ' +
      'page is not a live view: the line above says when it was collected. A failed run is a ' +
      'completed run that failed, finished in the last 24 hours.';
    body.appendChild(notes);
    var limit = el('p', 'note');
    limit.textContent = 'There is no live view without a token in the browser, and this page holds ' +
      'none: it reads one file from this repository, and nothing else.';
    body.appendChild(limit);
  }
  function escapeText(value) {
    var d = document.createElement('div');
    d.textContent = value === undefined || value === null ? '' : String(value);
    return d.innerHTML;
  }
  if (built) draw(built);
  if (window.fetch) {
    fetch(RAW, {cache: 'no-store'}).then(function (r) {
      return r.ok ? r.json() : null;
    }).then(function (snap) {
      if (!snap) return;
      if (!built || Date.parse(snap.collected_at) > Date.parse(built.collected_at)) draw(snap);
    }).catch(function () { /* the built snapshot stands, and its age line still says how old it is */ });
  }
})();
</script>
</body></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", help="write the snapshot here")
    parser.add_argument("--render", help="draw the committed snapshot into this file")
    parser.add_argument("--snapshot", default="queue.json", help="the snapshot to draw")
    parser.add_argument("--registry", default="projects.json", help="the repository registry")
    parser.add_argument("--owner", default=OWNER)
    parser.add_argument("--refresh-if-stale", action="store_true",
                        help="dispatch one collection when the snapshot is older than --stale-hours")
    parser.add_argument("--dispatch-next", action="store_true",
                        help="dispatch the next paced collection of this workflow, so the chain "
                             "does not depend on a scheduler that does not fire")
    parser.add_argument("--wait-until-due", action="store_true",
                        help="wait until the snapshot is --stale-hours old, then return")
    parser.add_argument("--max-wait-minutes", type=int, default=50,
                        help="the longest --wait-until-due sleeps, however old the snapshot is")
    parser.add_argument("--only-if-stale", action="store_true",
                        help="collect only when the snapshot is older than --stale-hours")
    parser.add_argument("--stale-hours", type=float, default=3.0)
    args = parser.parse_args(argv)
    if args.dispatch_next:
        # The chain's one link: every run hands the next one on, so freshness stops depending on
        # either a scheduler that does not fire here or a push to this repository (main,
        # 1 January 2027). The dispatched run is paced rather than immediate, so a burst of
        # triggers cannot turn into a burst of collections.
        status = dispatch_collector(os.environ.get("GITHUB_TOKEN") or "", inputs={"pace": "true"})
        print(f"queue: the next collection was dispatched ({status})")
        return 0
    if args.wait_until_due:
        return wait_until_due(args.snapshot, args.stale_hours, args.max_wait_minutes)
    if args.refresh_if_stale:
        with open(args.snapshot, encoding="utf-8") as f:
            snapshot = json.load(f)
        age = stale_hours(snapshot)
        if age is None:
            print("queue: the snapshot records no collection moment, so there is no age to judge")
            return 0
        if age <= args.stale_hours:
            print("queue: the snapshot is %.1f hours old, inside the %.1f hour limit"
                  % (age, args.stale_hours))
            return 0
        token = os.environ.get("GITHUB_TOKEN") or ""
        status = dispatch_collector(token)
        print("queue: the snapshot is %.1f hours old, so one collection was dispatched (%s)"
              % (age, status))
        return 0
    if args.render:
        with open(args.snapshot, encoding="utf-8") as f:
            snapshot = json.load(f)
        page = render(snapshot)
        os.makedirs(os.path.dirname(os.path.abspath(args.render)), exist_ok=True)
        with open(args.render, "w", encoding="utf-8") as f:
            f.write(page)
        print("queue: drew %s from a snapshot collected %s"
              % (args.render, snapshot.get("collected_at")))
        return 0
    if not args.out:
        parser.error("one of --out or --render is required")
    previous = None
    if os.path.exists(args.out):
        try:
            with open(args.out, encoding="utf-8") as f:
                previous = json.load(f)
        except (OSError, ValueError):
            previous = None
    if args.only_if_stale:
        # The chain paces the collection now, and a push, a manual dispatch and the cron all
        # restart it (main, 1 January 2027). Every one of those is a reason to look, not a reason
        # to spend: a collection costs about 400 requests of the shared installation pool, so at
        # most one every --stale-hours is affordable, and the triggers that arrive inside that
        # window decide not to collect here - before the budget is asked for, so a skipped run
        # costs nothing at all.
        age = stale_hours(previous) if previous else None
        if age is not None and age <= args.stale_hours:
            print(f"queue: the snapshot is {age:.1f} hours old, inside the "
                  f"{args.stale_hours:.1f} hour limit, so this run collects nothing")
            return 0
    repos, private = registry_repos(args.registry)
    token = os.environ.get("GITHUB_TOKEN") or ""
    api_budget.await_budget(token, floor=COST_FLOOR)
    snapshot = collect(owner=args.owner, repos=repos, token=token, private=private,
                       previous=previous, pause=PAIR_PAUSE, pace=REPO_PACE)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, indent=1, sort_keys=True)
        f.write("\n")
    unread = sum(1 for entry in (snapshot.get("classified") or {}).values()
                 if entry.get("steps") is None)
    print("queue: %d of %d failure pairs could not be read, so their cause is unknown"
          % (unread, len(snapshot.get("classified") or {})))
    s = snapshot["summary"]
    print("queue: %d running, %d waiting, %d of %d job slots in use, %d failed in %dh; "
          "%d repositories read, %d unread, %d carried"
          % (s["running"], s["queued"], s["in_use"], s["limit"], s["failures"],
             FAILURE_WINDOW_HOURS, snapshot["repos"]["read"],
             len(snapshot["repos"]["failed"]),
             len(snapshot["repos"].get("carried") or [])))
    return 0


if __name__ == "__main__":
    sys.exit(main())
