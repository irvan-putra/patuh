#!/usr/bin/env python3
"""Put patuh's canonical push guard into a repository's working tree.

    python3 tools/sync_push_guard.py /path/to/clone          # write the files
    python3 tools/sync_push_guard.py --check /path/to/clone  # report drift only

ci/git-identity.sh sets the one checked commit identity and ci/push.sh refuses
to push a commit that does not carry it; MAINTAINERS is the list they read, and
ci/record-contributor.py with .github/workflows/contributors.yml records the
people a pull request brings. Every repository carries a copy because that is
where an agent's clone finds it; the copy is patuh's own file, and patuh's
push-guard check fails a repository whose copy differs. So this tool only ever
copies, never edits: the change belongs in patuh first.

CONTRIBUTORS is the one file it does not replace: every repository's list of
people is its own. It is created, empty, when a repository has none, and left
alone when it does.
"""
import argparse
import filecmp
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def commit_identity():
    with open(os.path.join(HERE, "conventions.json"), encoding="utf-8") as f:
        return json.load(f)["commit_identity"]


def guard_paths():
    return commit_identity()["guard_paths"]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("repo", help="path to a clone of the repository")
    ap.add_argument("--check", action="store_true",
                    help="report drift and change nothing; exit 1 when anything differs")
    args = ap.parse_args()
    if not os.path.isdir(os.path.join(args.repo, ".git")):
        print("%s is not a git clone" % args.repo, file=sys.stderr)
        return 2
    rule = commit_identity()
    drift = 0
    for path in rule["guard_paths"]:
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
    contributors = rule.get("contributors", "CONTRIBUTORS")
    dst = os.path.join(args.repo, contributors)
    if os.path.isfile(dst):
        print("keep    %s (this repository's own list of people)" % contributors)
    else:
        drift += 1
        if args.check:
            print("DRIFT   %s (missing)" % contributors)
        else:
            shutil.copyfile(os.path.join(HERE, contributors), dst)
            print("wrote   %s (nobody recorded yet)" % contributors)
    return 1 if (args.check and drift) else 0


if __name__ == "__main__":
    raise SystemExit(main())
