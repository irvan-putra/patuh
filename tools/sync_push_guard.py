#!/usr/bin/env python3
"""Put patuh's canonical push guard into a repository's working tree.

    python3 tools/sync_push_guard.py /path/to/clone          # write the files
    python3 tools/sync_push_guard.py --check /path/to/clone  # report drift only

ci/git-identity.sh sets the one checked commit identity and ci/push.sh refuses
to push a commit that does not carry it. Every repository carries a copy
because that is where an agent's clone finds it; the copy is patuh's own file,
and patuh's push-guard check fails a repository whose copy differs. So this
tool only ever copies, never edits: the change belongs in patuh first.
"""
import argparse
import filecmp
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def guard_paths():
    with open(os.path.join(HERE, "conventions.json"), encoding="utf-8") as f:
        return json.load(f)["commit_identity"]["guard_paths"]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("repo", help="path to a clone of the repository")
    ap.add_argument("--check", action="store_true",
                    help="report drift and change nothing; exit 1 when anything differs")
    args = ap.parse_args()
    if not os.path.isdir(os.path.join(args.repo, ".git")):
        print("%s is not a git clone" % args.repo, file=sys.stderr)
        return 2
    drift = 0
    for path in guard_paths():
        src = os.path.join(HERE, path)
        dst = os.path.join(args.repo, path)
        if os.path.isfile(dst) and filecmp.cmp(src, dst, shallow=False):
            print("ok      %s" % path)
            continue
        drift += 1
        if args.check:
            print("DRIFT   %s" % path)
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o755)
        print("wrote   %s" % path)
    return 1 if (args.check and drift) else 0


if __name__ == "__main__":
    raise SystemExit(main())
