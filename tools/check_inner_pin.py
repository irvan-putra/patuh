#!/usr/bin/env python3
"""Fail when the checker ref that release-gate.yml pins does not carry HEAD's guard copies.

release-gate.yml checks out patuh's checker code at a `ref:` of its own, while every caller
pins the workflow *file* by commit SHA. Two pins, one inside the other: a guard copy that
changes on main without moving that inner ref leaves the gate comparing callers against the
old copy, so a repository that synced the new guard goes red for a defect here, not in it.
On 2026-12-26 that turned 23 repositories red on `push-guard` at once.

    python3 tools/check_inner_pin.py             # compare the pinned ref against HEAD
    python3 tools/check_inner_pin.py --ref SHA   # compare another ref (for the test)

Exit 0 when every guard copy at the pinned ref is byte-identical to HEAD's, 1 otherwise.
The pinned ref is read through git, so this needs the network: it is a gate step, not a unit
test. Fails closed - a ref it cannot read is a failure, never a pass.
"""
import json
import os
import re
import subprocess
import sys

GATE = ".github/workflows/release-gate.yml"
PIN = re.compile(r"repository:\s*irvan-putra/patuh,\s*ref:\s*([0-9a-f]{40})")
FALLBACK_GUARD_PATHS = [
    "ci/git-identity.sh",
    "ci/push.sh",
    "ci/record-contributor.py",
    ".github/workflows/contributors.yml",
    "MAINTAINERS",
    "ci/install-hooks.sh",
    "ci/hooks.pin",
]


def guard_paths():
    """The copies the gate compares, as the gate itself reads them."""
    try:
        with open("conventions.json", encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return FALLBACK_GUARD_PATHS
    for value in doc.values():
        if isinstance(value, dict) and isinstance(value.get("guard_paths"), list):
            return value["guard_paths"]
    return FALLBACK_GUARD_PATHS


def pinned_ref(path=GATE):
    with open(path, encoding="utf-8") as f:
        found = PIN.search(f.read())
    return found.group(1) if found else None


def git(*a):
    return subprocess.run(("git",) + a, check=True, capture_output=True).stdout


def head_sha():
    return git("rev-parse", "HEAD").decode().strip()


def have_commit(ref):
    try:
        git("cat-file", "-e", ref + "^{commit}")
        return True
    except subprocess.CalledProcessError:
        pass
    try:
        git("fetch", "--quiet", "--depth", "1", "origin", ref)
    except subprocess.CalledProcessError:
        return False
    try:
        git("cat-file", "-e", ref + "^{commit}")
        return True
    except subprocess.CalledProcessError:
        return False


def at(ref, path):
    return git("show", "%s:%s" % (ref, path))


def main():
    ref = None
    if "--ref" in sys.argv:
        ref = sys.argv[sys.argv.index("--ref") + 1]
    if ref is None:
        ref = pinned_ref()
        if not ref:
            print("check_inner_pin: %s names no checker ref; the gate cannot say what it runs" % GATE)
            return 1
    head = head_sha()
    if ref == head:
        print("check_inner_pin: the gate pins HEAD (%s), so its guard copies are HEAD's" % head[:8])
        return 0
    if not have_commit(ref):
        print("check_inner_pin: cannot read the pinned ref %s; failing closed" % ref)
        return 1
    bad = []
    for path in guard_paths():
        try:
            pinned = at(ref, path)
        except subprocess.CalledProcessError:
            bad.append((path, "missing at %s" % ref[:8]))
            continue
        try:
            with open(path, "rb") as f:
                mine = f.read()
        except OSError as e:
            bad.append((path, "unreadable here: %s" % e))
            continue
        if pinned != mine:
            bad.append((path, "differs"))
    if not bad:
        print("check_inner_pin: every guard copy at the pinned ref %s is HEAD's" % ref[:8])
        return 0
    print("check_inner_pin: %s pins %s, which does not carry today's guard copies:" % (GATE, ref[:8]))
    for path, why in bad:
        print("  %s: %s" % (path, why))
    print("check_inner_pin: bump that ref to a commit carrying them (a patuh commit of its own),")
    print("check_inner_pin: then move the callers with tools/bump_pins.py --apply. Until then the")
    print("check_inner_pin: gate judges every caller against the old copies and reds the ones that synced.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
