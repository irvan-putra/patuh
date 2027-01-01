#!/usr/bin/env python3
"""Fail when a repository pins an older canonical than the current one.

Two pins, both of them a pin of a pin, checked across the owner's public repositories:

  - a caller of cetakan's identity-guard workflow pins cetakan by commit SHA, and one of three
    things decides the pin: the CANONICAL inside that cetakan commit names the patuh commit the
    guard copies are compared against; or, in a guard that reads the repository's own
    ci/guards.pin, that pin file records today's copies; or the guard fetches its copy from
    cetakan's main at run time, so the calling repository holds nothing that can go stale (the
    shape cetakan's reusable workflow took on 1 January 2027, where the guard exists once and is
    fetched rather than compared). A pin that names none of the three is reported as NOT
    MEASURED, never as a failure: a red has to mean something measured or it stops being read;"}, {
  - a caller of patuh's release gate pins patuh by commit SHA, and the checker ref inside that
    release-gate.yml names the patuh commit the gate runs from.

Either pin can name a commit that is older than the guard copies on patuh's main. When it does,
every repository that synced the newer copies goes red on a defect here, not in itself: on
2026-12-26 that happened twice in one night, once through CANONICAL and once through the release
gate's inner ref.

Every workflow file in the repository is read, never one file by name. On 2026-12-26 tanah, denting
and kenong called the identity guard from check.yml, pages.yml and code-checks.yml, and a sweep
that matched the file name missed all three.

    python3 tools/check_caller_pins.py             # check every public repository
    python3 tools/check_caller_pins.py --repo NAME # check one (for a single-repo run)
    python3 tools/check_caller_pins.py --ref SHA   # compare against another patuh commit

Needs GITHUB_TOKEN in the environment. Fails closed: a pin it cannot read is a failure, never a
pass. Public repositories only, the same scope discovery uses.

Exit codes say which kind of red this is: 0 every pin is current, 1 a pin names something older than
patuh's main (a finding), 2 nothing was judged because the API budget was spent, a read was
refused, or the pins name a shape this check cannot judge (not a finding). The line reads "NOT
MEASURED gate-pin: ..." and the check's annotation carries the same title, so a spent budget or an
unknown pin shape is never read as a pin that is wrong.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

# The one budget guard, beside this file: patuh's jobs share one installation pool, so a spent
# budget is one decision with one wording rather than three jobs each meeting the wall.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import api_budget  # noqa: E402

IDENTITY = re.compile(r"cetakan/\.github/workflows/identity-guard\.yml@([0-9a-f]{40})")
# A guard the workflow fetches at run time instead of comparing: the shape cetakan's reusable
# workflow took on 2026-12-31, where the guard exists once in cetakan and each run downloads it.
FETCHED = re.compile(r"raw\.githubusercontent\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/([^\s/'\"]+)"
                     r"/([A-Za-z0-9_./-]+)")
RELEASE = re.compile(r"patuh/\.github/workflows/release-gate\.yml@([0-9a-f]{40})")
CANONICAL = re.compile(r"CANONICAL:\s*([0-9a-f]{40})")
INNER = re.compile(r"repository:\s*irvan-putra/patuh,\s*ref:\s*([0-9a-f]{40})")
FALLBACK_GUARD_PATHS = [
    "ci/push.sh",
    "ci/record-contributor.py",
    ".github/workflows/contributors.yml",
    "MAINTAINERS",
    "ci/install-hooks.sh",
    "ci/hooks.pin",
]
API = "https://api.github.com"


def guard_paths():
    try:
        with open("conventions.json", encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return FALLBACK_GUARD_PATHS
    for value in doc.values():
        if isinstance(value, dict) and isinstance(value.get("guard_paths"), list):
            return value["guard_paths"]
    return FALLBACK_GUARD_PATHS


def owner():
    try:
        with open("conventions.json", encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return "irvan-putra"
    for value in doc.values():
        if isinstance(value, dict) and value.get("owner"):
            return value["owner"]
    return "irvan-putra"


def get(path, raw=False):
    """Read the API, and read a public path anonymously when the token cannot.

    The workflow's own token is scoped to this one repository, so asking it for
    another repository's contents answers 403 while the same URL read with no
    credential answers 200 (checked 2026-12-26 11:14: cetakan's hook file is 200
    anonymous and 403 with the token). patuh holds no secret, so the public
    route is the fix; a private repository still fails, because an anonymous
    read of it is a 404 (Irvan, app chat 2026-12-26 11:14).
    """
    def read(auth):
        req = urllib.request.Request(API + path)
        if auth:
            req.add_header("Authorization", "Bearer " + auth)
        req.add_header("Accept", "application/vnd.github+json")
        with urllib.request.urlopen(req) as r:
            return r.read()

    token = os.environ.get("GITHUB_TOKEN")
    try:
        body = read(token)
    except urllib.error.HTTPError as e:
        if api_budget.spent(e.headers) and token:
            # The shared budget, not a scope refusal: wait for the window the API names and retry
            # once, rather than reading anonymously and judging the pin against a different copy.
            api_budget.wait_or_fail(e.headers, where=path)
            body = read(token)
        elif e.code != 403 or not token:
            raise
        else:
            body = read(None)
    return body if raw else json.loads(body)


def text_at(repo, ref, path):
    """The file's bytes at that commit, or None when it is not there."""
    try:
        doc = get("/repos/%s/%s/contents/%s?ref=%s" % (owner(), repo, path, ref))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    if doc.get("encoding") != "base64":
        return None
    import base64

    return base64.b64decode(doc["content"])


def repositories():
    out, page = [], 1
    while True:
        batch = get("/users/%s/repos?per_page=100&page=%d&type=public" % (owner(), page))
        if not batch:
            return out
        out += [r["name"] for r in batch]
        page += 1


def workflows(repo):
    try:
        listing = get("/repos/%s/%s/contents/.github/workflows?ref=main" % (owner(), repo))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []
        raise
    if not isinstance(listing, list):
        return []
    out = []
    for item in listing:
        if not item["name"].endswith((".yml", ".yaml")):
            continue
        body = text_at(repo, "main", item["path"])
        if body is not None:
            out.append((item["path"], body.decode("utf-8", "replace")))
    return out


def judge_identity_pin(guard_text):
    """How a cetakan identity pin is judged, decided from the pinned workflow's own text.

    Returns one of:
      ("canonical", sha)   the guard names the patuh commit its copies are compared against
      ("guards-pin",)      the guard compares against the calling repository's ci/guards.pin
      ("fetched", owner, repo, ref, path)  the guard is fetched at run time, so the calling
                           repository holds no copy that can be stale
      ("unknown",)         the text names none of the three, so nothing about it can be judged

    Deciding this from the text keeps the judgement in one place and testable without the API.
    """
    found = CANONICAL.search(guard_text)
    if found:
        return ("canonical", found.group(1))
    if "ci/guards.pin" in guard_text:
        return ("guards-pin",)
    fetched = FETCHED.search(guard_text)
    if fetched:
        return ("fetched",) + fetched.groups()
    return ("unknown",)


def copies(ref, paths, cache):
    """The guard copies at that commit, by path, as bytes."""
    if ref not in cache:
        cache[ref] = {p: text_at("patuh", ref, p) for p in paths}
    return cache[ref]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", action="append", default=[])
    ap.add_argument("--ref", default=None)
    args = ap.parse_args()
    try:
        return _measure(args)
    except api_budget.BudgetTooFar as e:
        # A run that could not read the pins found nothing. Printed as the same red as a bad pin,
        # it teaches people to read both as noise, and then the bad pin is the one that hides.
        return not_measured("the API budget was spent before the pins could be read, so no pin "
                            "was judged: %s" % e)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return not_measured("the API refused a read with 403 before the pins could be read, "
                                "so no pin was judged: %s" % e)
        raise


def not_measured(reason):
    """Exit 2: nothing was judged, which is not the same finding as a pin that is wrong (exit 1)."""
    print("NOT MEASURED gate-pin: %s" % reason)
    print("::error title=gate pin NOT MEASURED::%s" % reason)
    return 2


def _measure(args):
    # Ask the shared pool before the first call: the pin reads every workflow in every
    # repository, so it is the heaviest reader here and the first to meet a spent budget.
    api_budget.await_budget(os.environ.get("GITHUB_TOKEN"))
    paths = guard_paths()
    # The reference is the commit the gate itself runs from, not patuh's main: release-gate.yml
    # checks out the checker at an inner ref, and that is the copy every caller is judged against.
    current = args.ref
    if not current:
        gate = text_at("patuh", "main", ".github/workflows/release-gate.yml")
        found = INNER.search((gate or b"").decode("utf-8", "replace"))
        if not found:
            return not_measured("cannot read the checker ref from patuh's release gate")
        current = found.group(1)
    cache = {}
    wanted = copies(current, paths, cache)
    if any(v is None for v in wanted.values()):
        return not_measured("cannot read patuh's guard copies at %s" % current)

    problems = []
    unjudged = []
    fetched_pins = []
    checked = 0
    for repo in args.repo or repositories():
        for path, text in workflows(repo):
            for pin in set(IDENTITY.findall(text)):
                checked += 1
                try:
                    guard = text_at("cetakan", pin, ".github/workflows/identity-guard.yml")
                except urllib.error.HTTPError:
                    guard = None
                if guard is None:
                    problems.append(
                        "%s %s: cannot read cetakan at %s, so the pin cannot be judged"
                        % (repo, path, pin)
                    )
                    continue
                guard_text = guard.decode("utf-8", "replace")
                verdict = judge_identity_pin(guard_text)
                if verdict[0] == "canonical":
                    canonical = verdict[1]
                    have = copies(canonical, paths, cache)
                    drift = [p for p in paths if have.get(p) != wanted.get(p)]
                    if drift:
                        problems.append(
                            "%s %s: pins cetakan %s, whose CANONICAL is patuh %s, older than %s "
                            "on %s"
                            % (repo, path, pin[:7], canonical[:7], current[:7], ", ".join(drift))
                        )
                    continue
                if verdict[0] == "fetched":
                    # The workflow downloads the guard instead of comparing a copy, so the calling
                    # repository carries nothing that can go stale. That is a judgement about what
                    # the workflow does, and it only holds while the guard is fetched from the one
                    # place the family treats as canonical: cetakan's main.
                    who, what, ref, fetched_path = verdict[1:5]
                    if (what, ref) == ("cetakan", "main"):
                        if text_at("cetakan", "main", fetched_path) is None:
                            unjudged.append(
                                "%s %s: cetakan at %s fetches %s from cetakan's main, which does "
                                "not carry it, so the pin cannot be judged"
                                % (repo, path, pin[:7], fetched_path)
                            )
                        else:
                            fetched_pins.append("%s %s (%s)" % (repo, path, fetched_path))
                        continue
                    unjudged.append(
                        "%s %s: cetakan at %s fetches %s from %s/%s at %s, which is not cetakan's "
                        "main, so there is no canonical copy to judge it against"
                        % (repo, path, pin[:7], fetched_path, who, what, ref)
                    )
                    continue
                if verdict[0] != "guards-pin":
                    unjudged.append(
                        "%s %s: cetakan at %s names no CANONICAL, reads no ci/guards.pin and "
                        "fetches no guard, so the pin cannot be judged" % (repo, path, pin[:7])
                    )
                    continue
                # A guard that reads the repository's own ci/guards.pin names no CANONICAL: it
                # compares the copies against digests the repository carries. So the pin is judged
                # by that file instead - it must exist, and every digest in it must be today's.
                body = text_at(repo, "main", "ci/guards.pin")
                if body is None:
                    problems.append(
                        "%s %s: pins cetakan %s, which reads ci/guards.pin, and this repository "
                        "carries none" % (repo, path, pin[:7])
                    )
                    continue
                recorded = {}
                for line in body.decode("utf-8", "replace").splitlines():
                    if "=" in line and not line.lstrip().startswith("#"):
                        key, _, value = line.partition("=")
                        recorded[key.strip()] = value.strip()
                stale = []
                for one in paths:
                    digest = hashlib.sha256(wanted[one] or b"").hexdigest()
                    if recorded.get(one) != digest:
                        stale.append(one)
                if stale:
                    problems.append(
                        "%s %s: pins cetakan %s and its ci/guards.pin does not record today's %s"
                        % (repo, path, pin[:7], ", ".join(stale))
                    )
            for pin in set(RELEASE.findall(text)):
                checked += 1
                try:
                    gate = text_at("patuh", pin, ".github/workflows/release-gate.yml")
                except urllib.error.HTTPError:
                    gate = None
                if gate is None:
                    problems.append(
                        "%s %s: cannot read patuh at %s, so the pin cannot be judged"
                        % (repo, path, pin)
                    )
                    continue
                found = INNER.search(gate.decode("utf-8", "replace"))
                if not found:
                    problems.append("%s %s: release gate at %s names no inner ref" % (repo, path, pin))
                    continue
                inner = found.group(1)
                have = copies(inner, paths, cache)
                drift = [p for p in paths if have.get(p) != wanted.get(p)]
                if drift:
                    problems.append(
                        "%s %s: pins release gate %s, whose checker ref is patuh %s, older than "
                        "%s on %s" % (repo, path, pin[:7], inner[:7], current[:7], ", ".join(drift))
                    )

    for message in problems:
        print("FAIL caller-pin " + message)
    for message in unjudged:
        print("NOT MEASURED caller-pin " + message)
    if fetched_pins:
        print(
            "judged caller-pin: %d pin(s) name a guard fetched at run time from cetakan's main, "
            "so no copy in the calling repository can be stale" % len(fetched_pins)
        )
    print(
        "%d pins read across %d repositories, against patuh %s"
        % (checked, len(args.repo) or len(repositories()), current[:7])
    )
    if problems:
        return 1
    if unjudged:
        # Nothing was found stale, and nothing could be read for these pins either. Saying that in
        # the same red as a stale pin teaches people to read both as noise, and then the stale pin
        # is the one that hides.
        print(
            "::error title=gate pin NOT MEASURED::%d pin(s) could not be judged and none was found "
            "stale: this is not measured, not a finding" % len(unjudged)
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
