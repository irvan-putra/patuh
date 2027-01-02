#!/usr/bin/env python3
"""Move the checker ref release-gate.yml pins, so it carries today's guard copies.

    python3 tools/bump_inner_pin.py            # pin HEAD
    python3 tools/bump_inner_pin.py --to SHA   # pin another commit

Why this is a tool and not a line somebody remembers: release-gate.yml checks out patuh's
checker code at a `ref:` of its own, and every caller pins the workflow *file* by commit SHA.
A guard copy that changes on main without moving that inner ref leaves the gate comparing
callers against the old copy, so a repository that synced the new guard goes red for a defect
here, not in it. On 2026-12-26 that turned 23 repositories red at once; on 2027-01-02 it
happened again with the push route's one-line refusal, and run 53221133494 said only
"ci/push.sh: differs".

One commit cannot do it on its own: a commit cannot name its own sha, so the pin has to name a
commit that already carries the copies. The shape is therefore two commits in one push - the
copy change, then this bump - and tools/check_inner_pin.py reds the gate when the second is
missing. Run this immediately after any commit that changes a guard path.
"""
import argparse
import os
import re
import subprocess
import sys

GATE = ".github/workflows/release-gate.yml"
PIN = re.compile(r"(repository:\s*irvan-putra/patuh,\s*ref:\s*)([0-9a-f]{40})")


def git(*a):
    return subprocess.run(("git",) + a, check=True, capture_output=True).stdout.decode().strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--to", default=None, help="the commit to pin (default: HEAD)")
    ap.add_argument("--gate", default=GATE, help="the workflow whose inner ref moves")
    args = ap.parse_args(argv)
    target = git("rev-parse", args.to or "HEAD")
    git("cat-file", "-e", target + "^{commit}")
    with open(args.gate, encoding="utf-8") as f:
        text = f.read()
    found = PIN.search(text)
    if not found:
        print("bump_inner_pin: %s names no checker ref" % args.gate, file=sys.stderr)
        return 1
    old = found.group(2)
    if old == target:
        print("bump_inner_pin: already pins %s" % target[:8])
        return 0
    with open(args.gate, "w", encoding="utf-8") as f:
        f.write(PIN.sub(lambda m: m.group(1) + target, text))
    print("bump_inner_pin: %s %s -> %s" % (os.path.basename(args.gate), old[:8], target[:8]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
