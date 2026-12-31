#!/usr/bin/env python3
"""Move every repo's pin of patuh's release gate to patuh's current reviewed commit.

Each app repo calls `irvan-putra/patuh/.github/workflows/release-gate.yml@<full sha>`.
The pin stays a full commit SHA (a branch or tag can move under a release workflow that
holds a signing key). This script is the one controlled way to move all pins at once.

    python3 tools/bump_pins.py            # dry run: lists what would change
    python3 tools/bump_pins.py --apply    # edits, commits as irvan-putra, pushes to main

Needs `gh` and `git` with GH_TOKEN set (repo write on the owner's repos).
Target = patuh's main HEAD. Refused unless the checker code HEAD would run (the commit named in
release-gate.yml's own `ref:`) has the same patuh.py and conventions.json as HEAD (the registry is read live at run time); otherwise bump that inner ref in a patuh commit first. Repos that already use the
target are left alone. Does not touch release assets, tags or app code.
"""
import json
import os
import re
import subprocess
import sys
import tempfile

OWNER = "irvan-putra"
PATUH = OWNER + "/patuh"
PIN = re.compile(r"(irvan-putra/patuh/\.github/workflows/release-gate\.yml@)([0-9a-f]{40})")
AUTHOR = ["-c", "user.name=irvan-putra", "-c", "user.email=irvan.putra@gmail.com"]


def run(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout


def gh(path):
    return json.loads(run("gh", "api", path))


def main():
    apply = "--apply" in sys.argv
    head = gh("repos/%s/commits/main" % PATUH)["sha"]
    gate = run("gh", "api", "repos/%s/contents/.github/workflows/release-gate.yml?ref=%s" % (PATUH, head),
               "-H", "Accept: application/vnd.github.raw")
    inner = re.search(r"repository: irvan-putra/patuh, ref: ([0-9a-f]{40})", gate).group(1)
    for f in ("patuh.py", "conventions.json"):
        a = run("gh", "api", "repos/%s/contents/%s?ref=%s" % (PATUH, f, inner), "-H", "Accept: application/vnd.github.raw")
        b = run("gh", "api", "repos/%s/contents/%s?ref=%s" % (PATUH, f, head), "-H", "Accept: application/vnd.github.raw")
        if a != b:
            sys.exit("refused: %s differs between the gate's inner ref %s and HEAD %s; bump the inner ref first" % (f, inner[:7], head[:7]))
    print("target pin: %s (checker code at %s)" % (head, inner[:7]))
    repos = [r["name"] for r in json.loads(run("gh", "repo", "list", OWNER, "--limit", "300", "--no-archived",
                                               "--json", "name"))]
    changed = []
    for name in sorted(repos):
        if name == "patuh":
            continue
        with tempfile.TemporaryDirectory() as tmp:
            url = "https://x-access-token:%s@github.com/%s/%s.git" % (os.environ["GH_TOKEN"], OWNER, name)
            subprocess.run(["git", "clone", "-q", "--depth", "1", url, tmp + "/r"], check=True, capture_output=True)
            wf = os.path.join(tmp, "r", ".github", "workflows")
            if not os.path.isdir(wf):
                continue
            edited = []
            for fn in sorted(os.listdir(wf)):
                p = os.path.join(wf, fn)
                if not fn.endswith((".yml", ".yaml")):
                    continue
                s = open(p).read()
                n = PIN.sub(lambda m: m.group(1) + head, s)
                if n != s:
                    edited.append(fn)
                    if apply:
                        open(p, "w").write(n)
            if not edited:
                continue
            print("%s: %s" % (name, ", ".join(edited)))
            changed.append(name)
            if apply:
                run("git", *AUTHOR, "commit", "-qam", "chore: move the patuh gate pin to patuh %s" % head[:7], cwd=tmp + "/r")
                run("git", "push", "-q", "origin", "HEAD:main", cwd=tmp + "/r")
    print("%s %d repos" % ("moved" if apply else "would move", len(changed)))


if __name__ == "__main__":
    main()
