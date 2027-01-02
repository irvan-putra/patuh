#!/usr/bin/env python3
"""Write this run's coverage point into coverage-history.json through the contents API.

The record step in the coverage workflow does not commit anything. It writes this run's
point to an artifact, and this script - run by the recorder workflow from the default
branch - puts that one file into the repository with a single-file commit.

Irvan, app chat 2026-12-27 01:20: a workflow can only run the tree of the commit that was
pushed, so a guard inside the checkout can be reverted by the very checkout that needs it,
which is what deleted test files in sapa and bidik three times on 27 December 2026. This
script never checks out a tree and never commits one: it reads the file through the API,
appends the points that are not there yet, and writes that file back. It can touch nothing
else by construction, and its own definition comes from the default branch.

    python3 tools/record_coverage_point.py --point point/point.json

A run can be queued behind others and check out a commit that is no longer the tip, so its
point arrives after points for newer commits. Appending it as the newest would report a figure
for a tree that is not the head, so a point whose commit is behind the newest recorded commit
is not written: the run's log says so. When the comparison cannot be made - the API call fails,
or the history was rewritten under it - the point is written and the doubt is logged, because a
refusal that fires on a rebase would stop recording silently.

Environment: GITHUB_TOKEN (contents: write), GITHUB_REPOSITORY, GITHUB_API_URL.
Exits non-zero on any failure. There is no fallback that commits a tree.
"""

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from typing import Any

HISTORY = "coverage-history.json"


PRETTIER = "prettier@3.10.2"


def through_prettier(text):
    """Format the record the way the repository's own format check wants it.

    The record step committed this file as json.dumps wrote it, and Prettier
    puts short objects and arrays on one line where json.dumps never does, so
    the next run failed its format group on a file the record step itself had
    produced. If Prettier cannot be reached the plain form is committed with a
    note rather than the point being lost.
    """
    handle, path = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(text)
        subprocess.run(
            ["npx", "--yes", PRETTIER, "--write", path],
            check=True,
            capture_output=True,
            timeout=180,
        )
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"record: prettier unavailable ({exc}); keeping the plain form", file=sys.stderr)
        return text
    finally:
        os.unlink(path)



def api(method: str, url: str, token: str, body: dict[str, Any] | None = None) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise SystemExit(
            f"record_coverage_point: {method} {url} failed: HTTP {e.code} {detail}"
        ) from None
    except urllib.error.URLError as e:
        raise SystemExit(
            f"record_coverage_point: {method} {url} failed: {e.reason}"
        ) from None


def place(points, recorded, token, api_url, repo):
    """Split the points into the ones to write and the ones a newer commit has overtaken.

    A point names the commit its measurement belongs to. The newest recorded point names another.
    When the incoming commit is behind that one, the incoming point describes an older tree and
    is dropped, with the reason returned so the run's log can say it. Everything that cannot be
    decided - no commit on either side, an API that will not answer, a compare that reports the
    histories diverged - keeps the point: a point written by mistake is visible and removable, a
    point never written is a run that measured and left no trace.
    """
    newest = None
    for p in recorded:
        if newest is None or (p.get("run_at") or "") > (newest.get("run_at") or ""):
            newest = p
    keep, dropped, notes = [], [], []
    for p in points:
        commit = p.get("commit")
        head = (newest or {}).get("commit")
        if not commit or not head or commit == head:
            keep.append(p)
            continue
        try:
            cmp = api("GET", f"{api_url}/repos/{repo}/compare/{head}...{commit}", token)
            status = cmp.get("status")
        except (SystemExit, KeyError, ValueError) as exc:
            notes.append(f"could not place {commit[:7]}: {exc}; writing it")
            keep.append(p)
            continue
        if status == "behind":
            dropped.append((commit, head))
        elif status in ("ahead", "identical", "diverged"):
            keep.append(p)
        else:
            notes.append(f"could not place {commit[:7]}: compare said {status!r}; writing it")
            keep.append(p)
    return keep, dropped, notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="write this run's coverage point through the API"
    )
    ap.add_argument("--point", required=True, help="the artifact this run uploaded")
    ap.add_argument("--history", default=HISTORY)
    ap.add_argument(
        "--branch", default=None, help="defaults to the repository's default branch"
    )
    args = ap.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        print(
            "record_coverage_point: GITHUB_TOKEN and GITHUB_REPOSITORY are required",
            file=sys.stderr,
        )
        return 2
    api_url = os.environ.get("GITHUB_API_URL", "https://api.github.com")

    if not os.path.exists(args.point):
        # A coverage run that measured nothing - no report to read - uploads no artifact, and that
        # is not a failure of the recorder. Anything else about the file is.
        print(
            "record_coverage_point: this run uploaded no point, so nothing is recorded"
        )
        return 0
    try:
        with open(args.point, encoding="utf-8") as f:
            incoming: dict[str, Any] = json.load(f)
    except (OSError, ValueError) as e:
        print(f"record_coverage_point: cannot read {args.point}: {e}", file=sys.stderr)
        return 1
    points: list[dict[str, Any]] = incoming.get("points") or []
    if not points:
        print(
            f"record_coverage_point: {args.point} carries no point, so nothing is recorded",
            file=sys.stderr,
        )
        return 1

    branch = args.branch
    if not branch:
        info = api("GET", f"{api_url}/repos/{repo}", token)
        branch = info.get("default_branch") or "main"

    url = f"{api_url}/repos/{repo}/contents/{args.history}?ref={branch}"
    doc: dict[str, Any]
    sha: Any
    try:
        current = api("GET", url, token)
        content = base64.b64decode(current["content"]).decode("utf-8")
        doc = json.loads(content)
        sha = current["sha"]
    except SystemExit as e:
        if "HTTP 404" not in str(e):
            raise
        doc, sha = {"started": points[0].get("run_at", "")[:10], "points": []}, None

    recorded: list[dict[str, Any]] = doc.get("points", [])
    have = {p.get("run_id") for p in recorded}
    fresh = [p for p in points if p.get("run_id") not in have]
    added, dropped, notes = place(fresh, recorded, token, api_url, repo)
    for line in notes:
        print(f"record_coverage_point: {line}", file=sys.stderr)
    for commit, head in dropped:
        print(
            "record_coverage_point: "
            f"{commit[:7]} is behind {head[:7]}, the newest point recorded, so this run's "
            "point is not written: a queued run that built an older commit has no figure for "
            "the head",
            file=sys.stderr,
        )
    if not added:
        if dropped:
            print("record_coverage_point: nothing written; this run built an older commit")
        else:
            print(
                f"record_coverage_point: run {points[0].get('run_id')} is already recorded"
            )
        return 0
    recorded.extend(added)
    recorded.sort(key=lambda p: (p.get("run_at") or "", p.get("run_id") or ""))

    body: dict[str, Any] = {
        "message": "chore: record this run's coverage",
        "content": base64.b64encode(
            through_prettier(json.dumps(doc, indent=2) + "\n").encode("utf-8")
        ).decode("ascii"),
        "branch": branch,
    }
    if sha:
        body["sha"] = sha
    api("PUT", f"{api_url}/repos/{repo}/contents/{args.history}", token, body)
    print(
        f"record_coverage_point: wrote {len(added)} point(s) for run "
        f"{added[0].get('run_id')} into {args.history}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
