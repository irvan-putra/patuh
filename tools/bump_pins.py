#!/usr/bin/env python3
"""Move every repo's pin of patuh's own release gate to the commit that carries today's gate.

The release gate is pinned by full sha in every caller:
`irvan-putra/patuh/.github/workflows/release-gate.yml@<full sha>`. The sha stays a full
commit (a branch or tag can move under a workflow that holds a signing key), and it names
the commit where release-gate.yml last changed, never patuh's HEAD: a coverage point
landing on main does not change the gate, and a pin that follows HEAD churns on every one.

The coverage ratchet's `RATCHET_REF` is the other pin this tool once moved, and it is now
left alone unless `--with-ratchet` is given, for the same reason: it names the commit where
tools/coverage_ratchet.py last changed, not patuh's HEAD.

Every commit names the issue it answers: `--apply` refuses without `--issue N`.

    python3 tools/bump_pins.py --issue 47                      # dry run: lists what would change
    python3 tools/bump_pins.py --issue 47 --apply              # edits, commits as irvan-putra, pushes to main
    python3 tools/bump_pins.py --issue 47 --to <sha> --apply   # move to a named commit instead of HEAD

Needs `gh` and `git` with GH_TOKEN set (repo write on the owner's repos).
Target = `--to <sha>`, or patuh's main HEAD when it is omitted. Refused unless the checker code HEAD would run (the commit named in
release-gate.yml's own `ref:`) has the same patuh.py and conventions.json as HEAD (the registry is read live at run time); otherwise bump that inner ref in a patuh commit first. Repos that already use the
target are left alone. Does not touch release assets, tags or app code.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile

OWNER = "irvan-putra"
PATUH = OWNER + "/patuh"
PIN = re.compile(r"(irvan-putra/patuh/\.github/workflows/release-gate\.yml@)([0-9a-f]{40})")
RATCHET = re.compile(r"(RATCHET_REF:[ \t]*)([0-9a-f]{40})")
AUTHOR = ["-c", "user.name=irvan-putra", "-c", "user.email=irvan.putra@gmail.com"]


def run(*a, cwd=None):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout


def gh(path):
    return json.loads(run("gh", "api", path))


def bump(text, target, ratchet=False, gate=True):
    """Move the gate pin, and the ratchet pin only when asked.

    Returns (text, moved_gate, moved_ratchet). The ratchet is off by default: its pin names
    the commit where the ratchet last changed, and a sweep for the gate has no business
    moving it.
    """
    moved_gate = bool(gate) and PIN.search(text) is not None
    moved_ratchet = bool(ratchet) and RATCHET.search(text) is not None
    if gate:
        text = PIN.sub(lambda m: m.group(1) + target, text)
    if ratchet:
        text = RATCHET.sub(lambda m: m.group(1) + target, text)
    return text, moved_gate, moved_ratchet


def subject(target, moved_gate, moved_ratchet, issue=None):
    """The commit subject: which pin moved, and the issue it answers. A chore, so it passes the kind rule."""
    if moved_gate and moved_ratchet:
        line = "chore: move the patuh gate pin and RATCHET_REF to patuh %s" % target[:7]
    elif moved_ratchet:
        line = "chore: move RATCHET_REF to patuh %s" % target[:7]
    else:
        line = "chore: move the patuh gate pin to patuh %s" % target[:7]
    return line + (" (#%d)" % issue if issue else "")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Move every caller's release-gate pin to patuh's current gate.")
    ap.add_argument("--apply", action="store_true",
                    help="edit, commit and push; without it, list what would change")
    ap.add_argument("--issue", type=int, default=None,
                    help="the patuh issue this sweep answers; every commit names it, and --apply requires it")
    ap.add_argument("--to", default=None,
                    help="the patuh commit the pins move to (default: patuh's main HEAD). Name the commit where "
                         "release-gate.yml last changed, not HEAD, or the pins churn on every coverage point")
    ap.add_argument("--repo", action="append", default=[],
                    help="only these repositories (repeatable); the sweep is idempotent, so a run that ran out "
                         "of time is continued by running it again on the rest")
    ap.add_argument("--repos-file", default=None,
                    help="read the repository names from this file, one per line, instead of asking GitHub for the list")
    ap.add_argument("--with-ratchet", action="store_true",
                    help="also move RATCHET_REF; off by default, because that pin names the commit where "
                         "tools/coverage_ratchet.py last changed")
    ap.add_argument("--ratchet-only", action="store_true",
                    help="move RATCHET_REF and leave the release-gate pin alone, for a sweep whose target "
                         "changed the ratchet but not the gate")
    args = ap.parse_args(argv)
    if args.apply and not args.issue:
        sys.exit("refused: --apply needs --issue N, because every commit names the issue it answers")
    target = args.to or gh("repos/%s/commits/main" % PATUH)["sha"]
    gate = run("gh", "api", "repos/%s/contents/.github/workflows/release-gate.yml?ref=%s" % (PATUH, target),
               "-H", "Accept: application/vnd.github.raw")
    inner = re.search(r"repository: irvan-putra/patuh, ref: ([0-9a-f]{40})", gate).group(1)
    for f in ("patuh.py", "conventions.json"):
        a = run("gh", "api", "repos/%s/contents/%s?ref=%s" % (PATUH, f, inner), "-H", "Accept: application/vnd.github.raw")
        b = run("gh", "api", "repos/%s/contents/%s?ref=%s" % (PATUH, f, target), "-H", "Accept: application/vnd.github.raw")
        if a != b:
            sys.exit("refused: %s differs between the gate's inner ref %s and the target %s; bump the inner ref first"
                     % (f, inner[:7], target[:7]))
    ratchet = args.with_ratchet or args.ratchet_only
    if ratchet:
        # The ratchet a RATCHET_REF pin fetches has to exist at the commit the pin names, or the
        # sweep would point a workflow at a file that is not there.
        try:
            run("gh", "api", "repos/%s/contents/tools/coverage_ratchet.py?ref=%s" % (PATUH, target),
                "-H", "Accept: application/vnd.github.raw")
        except subprocess.CalledProcessError:
            sys.exit("refused: tools/coverage_ratchet.py is not at %s, so RATCHET_REF cannot point there" % target[:7])
    print("target pin: %s (checker code at %s%s)" % (target, inner[:7],
                                                     ", ratchet present" if args.with_ratchet else ", ratchet pin left alone"))
    if args.repos_file:
        with open(args.repos_file, encoding="utf-8") as f:
            repos = [line.strip() for line in f if line.strip()]
    else:
        repos = [r["name"] for r in json.loads(run("gh", "repo", "list", OWNER, "--limit", "300", "--no-archived",
                                                   "--json", "name"))]
    if args.repo:
        wanted = set(args.repo)
        repos = [r for r in repos if r in wanted]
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
            edited, gate_moved, ratchet_moved = [], False, False
            for fn in sorted(os.listdir(wf)):
                p = os.path.join(wf, fn)
                if not fn.endswith((".yml", ".yaml")):
                    continue
                s = open(p).read()
                n, moved_gate, moved_ratchet = bump(
                    s, target, ratchet=ratchet, gate=not args.ratchet_only
                )
                if n != s:
                    edited.append(fn)
                    gate_moved = gate_moved or moved_gate
                    ratchet_moved = ratchet_moved or moved_ratchet
                    if args.apply:
                        open(p, "w").write(n)
            if not edited:
                continue
            print("%s: %s" % (name, ", ".join(edited)))
            changed.append(name)
            if args.apply:
                run("git", *AUTHOR, "commit", "-qam", subject(target, gate_moved, ratchet_moved, args.issue), cwd=tmp + "/r")
                run("git", "push", "-q", "origin", "HEAD:main", cwd=tmp + "/r")
    print("%s %d repos" % ("moved" if args.apply else "would move", len(changed)))


if __name__ == "__main__":
    main()
