#!/usr/bin/env python3
"""Append this run's coverage to this repository's own history file.

Irvan, app chat 2026-12-26 18:52: the history lives where the work does. Each
repository with a coverage gate writes its own summary as part of its own run,
and patuh reads those files with no credential at all.

    python3 tools/coverage_point.py --jacoco path/to/jacocoTestReport.xml
    python3 tools/coverage_point.py --lcov coverage/lcov.info
    python3 tools/coverage_point.py --istanbul coverage/coverage-summary.json

One point per run, keyed on the run id, so a re-run of the same workflow - or a
second run of this script in the same job - does not duplicate it:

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
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT = os.path.join(ROOT, "coverage-history.json")


def parse_jacoco(xml):
    out = {}
    for kind in ("INSTRUCTION", "BRANCH", "METHOD", "LINE"):
        found = re.findall(r'<counter type="%s" missed="(\d+)" covered="(\d+)"/>' % kind, xml)
        if not found:
            continue
        missed, covered = int(found[-1][0]), int(found[-1][1])
        total = missed + covered
        out[kind] = round(100.0 * covered / total, 2) if total else None
    return {"statements": out.get("INSTRUCTION"), "branches": out.get("BRANCH"),
            "functions": out.get("METHOD"), "lines": out.get("LINE")}


def parse_lcov(text):
    def last(key):
        found = re.findall(r"^%s:(\d+)$" % key, text, re.M)
        return int(found[-1]) if found else None
    lf, lh = last("LF"), last("LH")
    brf, brh = last("BRF"), last("BRH")
    fnf, fnh = last("FNF"), last("FNH")
    def pct(hit, total):
        return round(100.0 * hit / total, 2) if hit is not None and total else None
    return {"statements": pct(lh, lf), "branches": pct(brh, brf),
            "functions": pct(fnh, fnf), "lines": pct(lh, lf)}


def parse_istanbul(doc):
    total = (doc or {}).get("total") or {}
    def pct(key):
        v = (total.get(key) or {}).get("pct")
        return round(float(v), 2) if isinstance(v, (int, float)) else None
    return {"statements": pct("statements"), "branches": pct("branches"),
            "functions": pct("functions"), "lines": pct("lines")}


def load(path):
    if not os.path.exists(path):
        return {"started": datetime.date.today().isoformat(), "points": []}
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    doc.setdefault("points", [])
    doc.setdefault("started", datetime.date.today().isoformat())
    return doc


def append(doc, point):
    """True when the point was added, False when that run is already recorded."""
    key = str(point.get("run_id"))
    for existing in doc["points"]:
        if str(existing.get("run_id")) == key:
            return False
    doc["points"].append(point)
    doc["points"].sort(key=lambda p: p.get("run_at") or "")
    return True


def main(argv=None):
    ap = argparse.ArgumentParser(description="record this run's coverage in this repository")
    ap.add_argument("--jacoco")
    ap.add_argument("--lcov")
    ap.add_argument("--istanbul")
    ap.add_argument("--history", default=DEFAULT)
    ap.add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID"))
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
    if not counts or all(v is None for v in counts.values()):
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
    added = append(doc, dict(run_id=run_id, run_at=now, **counts))
    with open(args.history, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    print("coverage_point: %s run %s (%s lines)" % ("recorded" if added else "already recorded",
                                                    run_id, counts.get("lines")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
