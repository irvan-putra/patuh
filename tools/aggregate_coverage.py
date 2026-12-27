"""Build the page's aggregate once, from the repositories' own records.

Each repository writes its own coverage-history.json in its own run. Reading ninety of them on
every page build is the read-side cost that kept the page fragile: a build spends the installation's
budget on the fan-out, and one unreadable file stopped the publish. This job does the fan-out once
on a schedule, merges what it read into one file in patuh, and the page is rendered from that file
with no per-repository read at all.

The write is the merge-on-write the per-repository writers do not do: read the file with its sha,
merge this run's points in, write it back with that sha, and on a lost race (409) read again, merge
again and try once more. A point that is already in the file is not written twice - the merge is by
run id, so a retry after a push that landed records nothing new.
"""
import base64
import json
import sys
import time
import urllib.error

import coverage_history as ch


BUDGET_WAIT = 900.0   # the longest this job will sit and wait for the hourly window


def _reset_wait(headers):
    """Seconds until the API's window turns, from the headers a 403 carries."""
    try:
        reset = headers.get("X-RateLimit-Reset")
        if reset:
            return max(0.0, float(reset) - time.time())
        retry = headers.get("Retry-After")
        if retry:
            return max(0.0, float(retry))
    except (TypeError, ValueError):
        return None
    return None


def _contents_json(url, token, attempts=3):
    """The contents API as JSON, which is where the sha and the base64 content live.

    Not ch._read_public: that one sends Accept: application/vnd.github.raw, so the same URL answers
    with the file body and there is no "content" key to read. That mismatch is what killed the
    hourly aggregate with a KeyError on 2026-12-27 and left the page with no fresh aggregate.

    A spent budget is not a failed run: the audit beside this job waits for the window the API
    names rather than dying, and this job had no such floor, so a shared budget made it fail where
    patuh.py would have waited (Irvan, 2026-12-27 21:41). A window further away than BUDGET_WAIT
    is a named failure instead, because a job that sleeps for an hour is a job the runner kills.
    """
    headers = {"User-Agent": "patuh-aggregate", "Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    last = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (403, 429):
                raise
            wait = _reset_wait(e.headers)
            if wait is None or wait > BUDGET_WAIT:
                raise RuntimeError(
                    "%s: GitHub refused the read (HTTP %d) and the window is %s away; the "
                    "installation's budget is shared, so this run waits for it rather than "
                    "retrying past it" % (url, e.code,
                                          "unknown" if wait is None else "%.0fs" % wait)) from e
            print("budget: waiting %.0fs for the window the API names, then reading again" % wait)
            time.sleep(wait)
    raise last


def read_remote(api, owner, repo, path, token):
    """The file and its sha, or (None, None) when it is not there.

    A file over a megabyte comes back with no inline content, so the blob API answers for that case
    by sha rather than the run failing on a missing key. An answer that is neither is a named error:
    a read that could not be made is not an empty file.
    """
    url = "%s/repos/%s/%s/contents/%s" % (api, owner, repo, path)
    try:
        payload = _contents_json(url, token)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None
        raise
    sha = payload.get("sha")
    if payload.get("content"):
        return json.loads(base64.b64decode(payload["content"]).decode("utf-8")), sha
    if sha:
        blob = _contents_json("%s/repos/%s/%s/git/blobs/%s" % (api, owner, repo, sha), token)
        return json.loads(base64.b64decode(blob["content"]).decode("utf-8")), sha
    raise RuntimeError(
        "%s: the contents API answered without content or a sha (%s), so the aggregate cannot read "
        "its own file" % (path, payload.get("message") or "no message"))


def write_remote(api, owner, repo, path, token, doc, sha, message):
    body = {
        "message": message,
        "content": base64.b64encode((json.dumps(doc, indent=2) + "\n").encode("utf-8")).decode("ascii"),
        "branch": "main",
    }
    if sha:
        body["sha"] = sha
    req = urllib.request.Request(
        "%s/repos/%s/%s/contents/%s" % (api, owner, repo, path),
        data=json.dumps(body).encode("utf-8"),
        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "User-Agent": "patuh-aggregate"},
        method="PUT")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def merge(old, fresh, when):
    """The aggregate: every point the old file had, plus every point this run read.

    A repository this run could not read keeps the points it already had, and the file records
    when it last reported, so a failed publish shows as an old point rather than a missing row.
    """
    merged = dict(old or {})
    merged.setdefault("started", fresh.get("started") or when[:10])
    by_run = {}
    for point in list(merged.get("points") or []) + list(fresh.get("points") or []):
        key = (point.get("repo"), point.get("run_id"))
        by_run[key] = point
    merged["points"] = sorted(by_run.values(),
                              key=lambda p: (p.get("run_at") or "", p.get("run_id") or ""))
    for key in ("gated", "no_gate", "pending", "pending_reasons", "gate_probe_on", "gate_unread",
                "gate_stale", "has_tests", "activity", "ranks", "gates", "gate_unasked",
                "coverage_reads"):
        if key in fresh:
            merged[key] = fresh[key]
    sources = dict(merged.get("sources") or {})
    for name, state in (fresh.get("sources") or {}).items():
        sources[name] = state
    merged["sources"] = sources
    merged["aggregated_at"] = when
    merged.pop("unread", None)
    # Only what the registry marks public reaches the page. A probe can answer for a repository
    # whose tree its token can read, and a private one answered before the flag existed stayed in
    # the committed answers and showed on the public page (found 2026-12-27 21:37: satpam). The
    # registry is the only thing that knows, so it decides here rather than at the render.
    public = ch.public_repo_names()
    if public:
        for key in ("gated", "has_tests", "gates", "pending_reasons", "activity", "ranks"):
            if isinstance(merged.get(key), dict):
                merged[key] = {n: v for n, v in merged[key].items() if n in public}
        for key in ("gate_unread", "gate_unasked", "gate_stale"):
            if isinstance(merged.get(key), list):
                merged[key] = [n for n in merged[key] if n in public]
    return merged


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    api = "https://api.github.com"
    token = ch.os.environ.get("GITHUB_TOKEN")
    owner = "irvan-putra"
    path = "coverage-history.json"
    attempts = 5
    history, sha = read_remote(api, owner, "patuh", path, token)
    fresh = dict(history or {})
    fresh.pop("sources", None)
    added, unread, no_gate = ch.collect(fresh, owner, token=token,
                                        check_gates="--check-gates" in argv)
    now = ch.datetime.datetime.now(ch.datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh["sources"] = {name: {"read": "failed" if name in [u for u, _ in unread] else "ok",
                               "read_at": now}
                        for name in {p["repo"] for p in fresh.get("points", [])}
                        | {u for u, _ in unread}}
    print("aggregate: %d point(s) added, %d unread" % (added, len(unread)))
    for name, why in unread:
        print("  %s: %s" % (name, why[:120]))
    for attempt in range(1, attempts + 1):
        merged = merge(history, fresh, now)
        try:
            write_remote(api, owner, "patuh", path, token, merged, sha,
                         "chore: the aggregate carries every repository's own points")
            print("aggregate: written on attempt %d, %d points" % (attempt, len(merged["points"])))
            return 0
        except urllib.error.HTTPError as e:
            if e.code not in (409, 422) or attempt == attempts:
                raise
            print("aggregate: the file moved under this run (%s), reading it again" % e.code)
            time.sleep(1.5 * attempt)
            history, sha = read_remote(api, owner, "patuh", path, token)
    return 1


if __name__ == "__main__":
    sys.exit(main())
