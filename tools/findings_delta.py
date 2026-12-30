#!/usr/bin/env python3
"""Fail a scheduled audit only on a finding that is not already known.

    python3 tools/findings_delta.py --report report.json
    python3 tools/findings_delta.py --report report.json --write-baseline

The estate has a standing backlog of FAIL findings, mostly open issues with no line in a
roadmap. A scheduled run that fails on all of them says the same thing every night, and a
red that means "the same 475 things as yesterday" trains everyone to ignore it - which is
worse than no check (main, 2026-12-30 07:36).

So the baseline is a recorded fact rather than a rule: the findings that were already
there on the day it was taken, each named by project, check and message. The run fails
when something appears that is not in it, and it says which. Nothing is hidden: every
finding stays in the report and on the page with its count, and a finding that gets fixed
drops out of the page by itself.

Refreshing the baseline is a deliberate act: --write-baseline rewrites the file with
today's date and the findings in front of it. Do not refresh it to make a red go away;
refresh it when the known set has genuinely changed and the date should say so.
"""
import argparse
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEFAULT = os.path.join(ROOT, "tools", "findings-baseline.json")


def finding(row):
    """One finding as a tuple: the project and the check that failed.

    The message is not part of the identity. A finding's message carries counts - "18 of 87
    commits carry no issue number" - so keying on it made every recurring finding new each
    time a commit landed, and the first real run of this tool reported 478 findings against
    474 in the baseline as if all of them were fresh (run 52741808678, 30 December 2026).
    What is new is a project and a check that were not failing before; the message is the
    detail of that failure, printed beside it rather than compared.
    """
    return (
        (row.get("project") or "").strip(),
        (row.get("check") or "").strip(),
    )


def message(row):
    return (row.get("message") or "").strip()


def as_row(item):
    if isinstance(item, dict):
        return finding(item)
    if isinstance(item, (list, tuple)) and len(item) >= 2:
        return (str(item[0]), str(item[1]))
    return ("", str(item))


def failures(rows):
    """The FAIL rows, as findings. Everything else is context, not a finding."""
    return sorted({finding(r) for r in rows if r.get("severity") == "FAIL"})


# The run's own note that it was refused reads. Both ids are written by the audit itself, so
# this asks the run what happened rather than guessing it from a count.
UNMEASURED_CHECKS = ("rate-limit", "budget-floor")


def unmeasured(rows):
    """The run's note that reads were refused, or "" when it read everything.

    A run that stopped reading did not measure the estate, and comparing it to a baseline
    reports the difference between a partial set and a full one as new findings. On
    2026-12-30 a refused read still printed as a count, so the delta compared it as if it
    were the estate (main, 2026-12-30 20:15: "When a step is refused for budget, its output
    must say 'not measured: API budget spent, window resets at <time>' and not read like a
    finding"). The note already carries that sentence, so it is printed as it stands.
    """
    for row in rows:
        if (row.get("check") in UNMEASURED_CHECKS
                and row.get("severity") in ("SKIP", "WARN", "FAIL")):
            return (row.get("message") or "").strip()
    return ""


def show(item):
    return " | ".join(item)


def load(path):
    if not os.path.exists(path):
        return {"taken": None, "findings": []}
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    doc.setdefault("findings", [])
    return doc


def compare(current, baseline):
    known = {as_row(f) for f in baseline.get("findings") or []}
    now = set(current)
    return sorted(now - known), sorted(known - now)


def write_baseline(path, current, source):
    doc = {
        "taken": datetime.date.today().isoformat(),
        "source": source,
        "why": (
            "The FAIL findings that were already there when this baseline was taken. The "
            "scheduled run fails only on a finding that is not in this list, so the alarm "
            "means drift rather than the standing backlog. Nothing is hidden: every finding "
            "stays in the report and on the page, and a fixed one drops out of the page by "
            "itself. Refresh this deliberately, with a new date, not to silence a red."
        ),
        "findings": [{"project": p, "check": c} for (p, c) in current],
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="fail only on a new finding")
    ap.add_argument("--report", required=True, help="the audit's machine-readable report")
    ap.add_argument("--baseline", default=DEFAULT)
    ap.add_argument("--write-baseline", action="store_true")
    ap.add_argument("--source", default="", help="where this set came from, for the record")
    args = ap.parse_args(argv)

    if not os.path.exists(args.report):
        print(
            "findings_delta: no report at %s, so there is nothing to compare" % args.report,
            file=sys.stderr,
        )
        return 2
    with open(args.report, encoding="utf-8") as f:
        rows = json.load(f)

    refused = unmeasured(rows)
    if refused:
        print("findings_delta: %s" % refused)
        if args.write_baseline:
            print("findings_delta: a run that was refused reads cannot write a baseline, "
                  "because the set it saw is not the estate; nothing written")
            return 2
        print("findings_delta: no comparison was made against the baseline and this run does "
              "not pass; re-run when the window turns")
        return 2

    current = failures(rows)

    if args.write_baseline:
        write_baseline(args.baseline, current, args.source)
        print("findings_delta: baseline of %d finding(s) written to %s"
              % (len(current), args.baseline))
        return 0

    baseline = load(args.baseline)
    new, gone = compare(current, baseline)
    print(
        "findings_delta: %d finding(s) now, %d in the baseline taken %s"
        % (len(current), len(baseline.get("findings") or []), baseline.get("taken") or "never")
    )
    detail = {finding(r): message(r) for r in rows if r.get("severity") == "FAIL"}
    for item in new:
        print("  NEW  %s | %s" % (show(item), detail.get(item, "")))
    for item in gone:
        print("  gone %s" % show(item))
    if new:
        print(
            "findings_delta: %d finding(s) are not in the baseline, so this run fails and "
            "names them" % len(new)
        )
        return 1
    print(
        "findings_delta: nothing new, so this run passes; the standing backlog is on the page"
        + (" (%d item(s) fixed since the baseline)" % len(gone) if gone else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
