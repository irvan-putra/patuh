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
"""
import argparse
import datetime
import json
import math
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT = os.path.join(ROOT, "coverage-history.json")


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
    commit = args.commit or os.environ.get("GITHUB_SHA")
    if commit:
        point["commit"] = commit
    tree = args.tree or head_tree()
    if tree:
        point["tree"] = tree
    if args.repo:
        point["repo"] = args.repo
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
