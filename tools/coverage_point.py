#!/usr/bin/env python3
"""Append this run's coverage to this repository's own history file.

Irvan, app chat 2026-12-26 18:52: the history lives where the work does. Each
repository with a coverage gate writes its own summary as part of its own run,
and patuh reads those files with no credential at all.

    python3 tools/coverage_point.py --jacoco path/to/jacocoTestReport.xml
    python3 tools/coverage_point.py --lcov coverage/lcov.info
    python3 tools/coverage_point.py --istanbul coverage/coverage-summary.json

One point per run and per measurement: a re-run of the same workflow does not duplicate
the run, and a run that measured the same commit, tree and figures as a point already in
the file writes nothing at all - which is what makes a record commit that starts another
run unable to chain (sahut, 31 December 2026):

    {"started": "2026-12-26",
     "points": [{"run_id": "...", "run_at": "...", "statements": 100.0,
                 "branches": 100.0, "functions": 100.0, "lines": 100.0}]}

Run id and time come from GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT when the script
runs in Actions; outside Actions they come from --run-id and --now, so a local
run can be recorded honestly instead of pretending to be a workflow.

Every point records the scope it was measured in, coverage-gate unless the caller
names another. A point naming no scope sets no floor and is skipped by the ratchet,
so the scope is written rather than left to a flag a caller may forget. A point also
records the hash of the paths this run measured when the caller passes --source-path,
and that hash is what makes two points comparable for the tolerance: without it the
point still sets a floor, but no tolerance is read from it and it is not counted as
evidence of how far the measurement moves by itself.
"""
import argparse
import datetime
import hashlib
import json
import math
import os
import re
import json
import subprocess
import urllib.error
import urllib.request
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
# The repository this point belongs to. The script is fetched from patuh and run from a temporary
# directory, so its own location says nothing about the repository it is recording; COVERAGE_ROOT
# names it, and a run inside a checkout falls back to the directory above this file.
ROOT = os.path.abspath(os.environ.get("COVERAGE_ROOT") or os.path.dirname(HERE))
DEFAULT = os.path.join(ROOT, "coverage-history.json")


def source_hash(commit, paths):
    """The hash of the code this measurement covers: the tree at each measured path, combined.

    Two points are comparable for noise when they measured the same code, and the whole-repo tree
    is not that: a docs commit or a record commit moves the tree without touching a line the
    coverage tool measured. So a point carries the hash of the paths its measurement actually read.
    One path is its git tree hash; several are combined in a stable order, which is one
    implementation rather than a special case.

    Returns None when the commit or a path cannot be resolved. A point with no source is not
    comparable: the ratchet gives it no tolerance and reads no tolerance from it, though it can
    still set a floor, because a floor is the best figure recorded and needs no comparison.
    """
    if not commit or not paths:
        return None
    resolved = []
    for path in sorted(set(paths)):
        try:
            done = subprocess.run(["git", "rev-parse", "%s:%s" % (commit, path)], cwd=ROOT,
                                  capture_output=True, text=True, check=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        resolved.append((path, done.stdout.strip()))
    if len(resolved) == 1:
        return resolved[0][1]
    joined = "\n".join("%s %s" % (path, sha) for path, sha in resolved)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def parse_jacoco(xml):
    """The report-level counters, as percentages and as the raw counts.

    The counts matter: one aggregate line over every repository has to weight a
    large repository above a small one, and that cannot be done from percentages
    (Irvan, app chat 2026-12-26 19:16).
    """
    out = {}
    for kind, name in (("INSTRUCTION", "statements"), ("BRANCH", "branches"),
                       ("METHOD", "functions"), ("LINE", "lines")):
        found = re.findall(r'<counter type="%s" missed="(\d+)" covered="(\d+)"/>' % kind, xml)
        if not found:
            continue
        missed, covered = int(found[-1][0]), int(found[-1][1])
        total = missed + covered
        out[name] = covered
        out[name + "_total"] = total
    return _with_percentages(out)


def parse_lcov(text):
    def last(key):
        found = re.findall(r"^%s:(\d+)$" % key, text, re.M)
        return int(found[-1]) if found else None
    out = {}
    for name, hit_key, total_key in (("lines", "LH", "LF"), ("branches", "BRH", "BRF"),
                                     ("functions", "FNH", "FNF")):
        hit, total = last(hit_key), last(total_key)
        if hit is not None and total:
            out[name], out[name + "_total"] = hit, total
    out.setdefault("lines", out.get("statements"))
    out["statements"] = out.get("lines")
    out["statements_total"] = out.get("lines_total")
    return _with_percentages(out)


def parse_istanbul(doc):
    total = (doc or {}).get("total") or {}
    out = {}
    for name in ("statements", "branches", "functions", "lines"):
        block = total.get(name) or {}
        if isinstance(block.get("covered"), int) and isinstance(block.get("total"), int):
            out[name], out[name + "_total"] = block["covered"], block["total"]
    return _with_percentages(out)


def _pct(covered, total):
    """A percentage floored to two decimals, never rounded up to 100.

    round() is what made 123729 of 123732 print as 100.0. The gate reads the
    counts and was always right; this is only the figure a reader sees, and a
    short count must never look complete.
    """
    if covered is None or not total:
        return None
    if covered >= total:
        return 100.0
    return math.floor(10000.0 * covered / total) / 100.0


def _with_percentages(counts):
    """Both the percentages the page shows and the counts the aggregate needs."""
    out = {}
    for name in ("statements", "branches", "functions", "lines"):
        covered, total = counts.get(name), counts.get(name + "_total")
        out[name] = _pct(covered, total)
        if covered is not None and total:
            out[name + "_covered"], out[name + "_total"] = covered, total
    return out


def load(path):
    if not os.path.exists(path):
        return {"started": datetime.date.today().isoformat(), "points": []}
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    doc.setdefault("points", [])
    doc.setdefault("started", datetime.date.today().isoformat())
    return doc


def measured(point):
    """What a point is a measurement of: the commit and tree it read, and the figures.

    Not the run: the run id is what made the loop possible. A record commit started the next
    run, whose new run id made a new point, whose commit started another run (sahut, 31
    December 2026). A run that measured the same tree and got the same figures has nothing to
    add, whatever started it.
    """
    return (
        str(point.get("commit") or ""),
        str(point.get("tree") or ""),
        tuple(point.get(measure) for measure in ("statements", "branches", "functions", "lines")),
    )


def head_tree():
    """The tree of the commit being measured, or None outside a git checkout."""
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT,
                              capture_output=True, text=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def head_commit():
    """The commit this checkout is at: the tree a measurement actually read.

    GITHUB_SHA is not that commit. In a workflow_run-triggered workflow it is the default
    branch's head while the job has checked out the run that triggered it, so a point built
    from it names a commit whose tree it never saw - and the source hash cannot resolve its
    paths at that commit, so the point silently carried none (kokok and jin, 2026-01-02).
    """
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT,
                              capture_output=True, text=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def tree_of(commit):
    """The tree of the commit a point names, or None when it cannot be read.

    A retry can leave the checkout somewhere else - jin's record script resets the branch to the
    remote's head and runs the recorder again - so the tree has to come from the commit the point
    names rather than from whatever HEAD happens to be (2026-01-02: a point named 1e2f2b0 with the
    tree of the record commit the reset moved to).
    """
    if not commit:
        return None
    try:
        done = subprocess.run(["git", "rev-parse", "%s^{tree}" % commit], cwd=ROOT,
                              capture_output=True, text=True, check=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() or None


def placement(doc, point, token=None, repo=None, api_url="https://api.github.com"):
    """(verdict, note): where this point belongs against the newest one already recorded.

    A run can be queued behind others and check out a commit that is no longer the tip, so its
    point arrives after points for newer commits. Recording it as the newest would report a
    figure for a tree that is not the head. The verdict is "behind" when the newest recorded
    commit already contains this one, "ahead" when it does not, and "unknown" when neither git nor
    the API can say - a shallow clone, a rewritten history, no commit on either side. A caller
    records an unknown point rather than dropping it: a point written by mistake is visible and
    removable, and one never written leaves no trace.

    This is the one implementation of that rule. The recorder calls it with git in front of it;
    the appender, which has no checkout of the commit, passes a token so it can ask the API.
    """
    commit = point.get("commit")
    # The recorder holds the history document; the appender holds the list of points it has
    # already accepted. One rule, so it takes either rather than making the caller wrap a list.
    points = doc.get("points") if isinstance(doc, dict) else doc
    newest = max(points or [], key=lambda p: p.get("run_at") or "", default=None)
    head = (newest or {}).get("commit")
    if not commit or not head or commit == head:
        return "ahead", ""
    try:
        done = subprocess.run(
            ["git", "merge-base", "--is-ancestor", commit, head],
            cwd=ROOT, capture_output=True, text=True, timeout=30,
        )
        if done.returncode == 0:
            return "behind", ""
        if done.returncode == 1:
            return "ahead", ""
    except (OSError, subprocess.SubprocessError):
        pass
    if not (token and repo):
        return "unknown", "git could not tell and there was no token to ask"
    url = "%s/repos/%s/compare/%s...%s" % (api_url, repo, head, commit)
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            status = json.loads(r.read().decode("utf-8")).get("status")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return "unknown", str(exc)
    if status == "behind":
        return "behind", ""
    if status in ("ahead", "identical", "diverged"):
        return "ahead", ""
    return "unknown", "compare said %r" % (status,)


def append(doc, point):
    """(added, why not): a point is recorded once per run and once per measurement."""
    key = str(point.get("run_id"))
    for existing in doc["points"]:
        if str(existing.get("run_id")) == key:
            return False, "this run is already recorded"
    seen = measured(point)
    if seen[0] or seen[1]:
        for existing in doc["points"]:
            if measured(existing) == seen:
                return False, "this commit, tree and these figures are already recorded"
    if placement(doc, point)[0] == "behind":
        return False, (
            "%s is behind %s, the newest point recorded: a queued run that built an older "
            "commit has no figure for the head" % (str(point.get("commit"))[:7],
                                                   str(max(doc["points"], key=lambda p: p.get("run_at") or "").get("commit"))[:7])
        )
    doc["points"].append(point)
    doc["points"].sort(key=lambda p: p.get("run_at") or "")
    return True, ""


PRETTIER = "prettier@3.10.2"


def through_prettier(path):
    """Format the history the way the repository's own format check wants it.

    The record step wrote this file with json.dump, and Prettier puts short
    objects and arrays on one line where json.dump never does, so the next
    Code checks run failed its format group on a file the record step itself
    had produced. If Prettier cannot be reached the plain form stays: a point
    recorded in the wrong shape beats a point thrown away.
    """
    try:
        subprocess.run(
            ["npx", "--yes", PRETTIER, "--write", path],
            check=True,
            capture_output=True,
            timeout=180,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"record: prettier unavailable ({exc}); keeping the plain form", file=sys.stderr)


def main(argv=None):
    ap = argparse.ArgumentParser(description="record this run's coverage in this repository")
    ap.add_argument("--jacoco")
    ap.add_argument("--lcov")
    ap.add_argument("--istanbul")
    ap.add_argument("--history", default=DEFAULT)
    ap.add_argument(
        "--repo",
        default=None,
        help="the repository this point belongs to. Needed only where the history file holds "
        "more than one repository's points, which is the case for patuh itself: its own "
        "coverage-history.json is also the aggregate every other repository is read into.",
    )
    ap.add_argument("--scope", default="coverage-gate",
                    help="the scope these figures were measured in (default: coverage-gate). Every "
                         "point records one: a point naming no scope sets no floor, and a flag a "
                         "caller may forget is how two shapes of the same history started")
    ap.add_argument("--source-path", action="append", default=[],
                    help="a path this measurement covers, relative to the repository root. Repeat "
                         "for several. The point records the hash of these paths at the commit, "
                         "which is what makes two points comparable for the tolerance; without it "
                         "the point still sets a floor but no tolerance is read from it")
    ap.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID"))
    ap.add_argument("--commit", default=None, help="the commit this measurement belongs to "
                    "(default: GITHUB_SHA)")
    ap.add_argument("--tree", default=None, help="the tree it read (default: git rev-parse HEAD^{tree})")
    ap.add_argument("--now", default=None)
    args = ap.parse_args(argv)

    counts = None
    if args.jacoco:
        counts = parse_jacoco(open(args.jacoco, encoding="utf-8").read())
    elif args.lcov:
        counts = parse_lcov(open(args.lcov, encoding="utf-8").read())
    elif args.istanbul:
        counts = parse_istanbul(json.load(open(args.istanbul, encoding="utf-8")))
    else:
        print("coverage_point: name one of --jacoco, --lcov or --istanbul", file=sys.stderr)
        return 2
    if not counts or all(v is None for k, v in counts.items() if "_" not in k):
        print("coverage_point: no counters found, so nothing was recorded", file=sys.stderr)
        return 1

    run_id = args.run_id
    if not run_id:
        print("coverage_point: no run id (set GITHUB_RUN_ID or --run-id), so a re-run "
              "could not be told from the first run", file=sys.stderr)
        return 2
    attempt = os.environ.get("GITHUB_RUN_ATTEMPT")
    if attempt and attempt != "1":
        run_id = "%s.%s" % (run_id, attempt)
    now = args.now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    doc = load(args.history)
    point = dict(run_id=run_id, run_at=now, **counts)
    # The point names the tree it measured: the checkout first, and GITHUB_SHA only when the
    # checkout cannot be read. When the two differ, both are carried, so a reader can see that
    # the run was told about one commit and measured another.
    commit = args.commit or head_commit() or os.environ.get("GITHUB_SHA")
    if commit:
        point["commit"] = commit
    github_sha = os.environ.get("GITHUB_SHA")
    if github_sha and github_sha != commit:
        point["github_sha"] = github_sha
    tree = args.tree or tree_of(commit) or head_tree()
    if tree:
        point["tree"] = tree
    if args.repo:
        point["repo"] = args.repo
    point["scope"] = args.scope or "coverage-gate"
    source = source_hash(commit, args.source_path)
    if source:
        point["source"] = source
    elif args.source_path:
        # A point that cannot say what it measured is not comparable, and leaving the field off
        # made two repositories look like they had never passed the flag (2026-01-02). Loud.
        print("coverage_point: cannot resolve %s at commit %s, so this point would carry no "
              "source and nothing was recorded"
              % (", ".join(args.source_path), str(commit)[:7] or "(no commit)"), file=sys.stderr)
        return 1
    added, why = append(doc, point)
    with open(args.history, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
        through_prettier(args.history)
    print("coverage_point: %s run %s (%s lines)%s"
          % ("recorded" if added else "nothing to record",
             run_id, counts.get("lines"), "" if added else " - " + why))
    return 0


if __name__ == "__main__":
    sys.exit(main())
