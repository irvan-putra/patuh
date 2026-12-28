#!/usr/bin/env python3
"""Repository discovery for patuh.

Lists the owner's PUBLIC repositories, diffs them against the registry
(projects.json) and keeps ONE GitHub issue on this repository up to date
with whatever patuh has not enrolled yet, each with a best-guess coverage
tier. Public repositories only (Irvan, app chat 2026-12-13: "why you still
insist for patuh to read private repos? Please remove that scope"):
discovery reads the public listing and the run's own token, never a private
repository and never a personal access token. It reports and proposes -
patuh never enrolls a repository, writes a baseline or adds a gate workflow
on its own; Irvan gets the first word on what a new project is (WhatsApp
2026-11-23 13:13). The weekly patuh.yml run stays the loud backstop: an
unregistered repo fails registry-missing there.

Runs hourly via .github/workflows/discover.yml and on demand. Needs the
run's own GITHUB_TOKEN, with issues:write on this repository and
actions:read for the scheduled-run catch-up.
"""
import datetime
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import patuh  # noqa: E402

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ISSUE_TITLE_PREFIX = "patuh discovery:"
TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


def api_write(method, url, payload):
    req = urllib.request.Request(
        url, method=method, data=json.dumps(payload).encode(),
        headers={"User-Agent": "patuh-discover",
                 "Accept": "application/vnd.github+json",
                 "Authorization": "Bearer " + TOKEN,
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def issue_body(rows, overdue=False, sched_runs=None):
    lines = []
    if overdue:
        last = max((r["created_at"] for r in (sched_runs or [])), default=None)
        lines += [
            "**Weekly audit overdue**: the `patuh consistency check` workflow has no",
            "scheduled run in the last 7 days (last: %s). The Monday 09:00 WIB cron"
            % (last or "never"),
            "may not be firing. Run it manually meanwhile: Actions -> patuh consistency",
            "check -> Run workflow with apk=true. This flag clears itself once a",
            "scheduled run lands.",
            "",
        ]
    if rows:
        lines += [
            "Patuh found %d repositor%s on the account that are not in its "
            "registry (`projects.json`)." % (len(rows), "y" if len(rows) == 1 else "ies"),
            "",
            "Each was auto-registered as `inventory-only` (presence watched, nothing",
            "qualified - auto-inventory approved 2026-11-23). The proposed tier is a",
            "suggestion, never an enrollment: say the word (or edit `projects.json`)",
            "to give one real checks. Discovery never writes baselines or gate",
            "workflows on its own.",
            "",
            "| repo | proposed tier | why |",
            "| --- | --- | --- |",
        ]
        for name, tier, reason in rows:
            lines.append("| [%s](https://github.com/irvan-putra/%s) | %s | %s |"
                         % (name, name, tier, reason))
        lines += [
            "",
            "Tiers: `android-app` (full source + release + icon gate), `web-site`",
            "(hygiene and naming checks), `inventory-only` (presence watched,",
            "nothing qualified). The weekly patuh run also fails registry-missing",
            "The weekly patuh run fails registry-missing for anything that",
            "stays unregistered.",
            "",
        ]
    else:
        lines += ["No unregistered repositories today.", ""]
    lines += [
        "This issue updates itself on the daily discovery run; it closes",
        "itself when nothing is flagged any more.",
    ]
    return "\n".join(lines)


def sched_runs_url(owner):
    """URL for the weekly audit's scheduled runs. The owner is part of the
    path: a one-argument format here raised TypeError on every run, so the
    catch-up read an empty list and claimed the weekly audit had never fired
    (found 2026-12-13, reported on issue #1 since 2026-11-23)."""
    return ("%s/repos/%s/patuh/actions/workflows/patuh.yml/runs?event=schedule&per_page=5"
            % (patuh.GH_API, owner))


def dedupe_registry(path, registry=None):
    """Drop a second entry for a repository already listed, and say which it dropped.

    A registration is appended by one run and pushed; when that push loses a race the run
    rebases onto the newer main and pushes again, and if the other run registered the same
    repository the rebased file carries it twice. suguh was registered twice that way
    (28 December 2026 16:38, caught by Irvan comparing the registry with the account). The
    retry has to be idempotent on the repository name, not rely on a test finding the second
    entry afterwards.
    """
    if registry is None:
        with open(path, encoding="utf-8") as f:
            registry = json.load(f)
    seen, keep, dropped = set(), [], []
    for entry in registry.get("projects") or []:
        name = entry.get("repo")
        if name in seen:
            dropped.append(name)
            continue
        seen.add(name)
        keep.append(entry)
    if dropped:
        registry["projects"] = keep
        with open(path, "w", encoding="utf-8") as f:
            json.dump(registry, f, indent=2, ensure_ascii=False)
            f.write("\n")
    return dropped


def main():
    if not TOKEN:
        print("GITHUB_TOKEN not set", file=sys.stderr)
        return 1
    if "--dedupe" in sys.argv[1:]:
        dropped = dedupe_registry(os.path.join(REPO_DIR, "projects.json"))
        print("dropped %d duplicate entr%s%s" % (
            len(dropped), "y" if len(dropped) == 1 else "ies",
            (": " + ", ".join(dropped)) if dropped else ""))
        return 0
    conv = patuh.load_json(os.path.join(REPO_DIR, "conventions.json"))
    registry = patuh.load_json(os.path.join(REPO_DIR, "projects.json"))
    owner = conv["owner"]

    repositories = []
    page = 1
    while True:
        batch = patuh.api_get("%s/users/%s/repos?type=owner&per_page=100&page=%d"
                              % (patuh.GH_API, owner, page))
        repositories.extend(batch)
        if len(batch) < 100:
            break
        page += 1

    new_names = patuh.discovery_new_repos(registry["projects"], repositories)
    rows = []
    by_name = {r["name"]: r for r in repositories}
    for name in new_names:
        try:
            tree = patuh.api_get("%s/repos/%s/%s/git/trees/HEAD?recursive=1"
                                 % (patuh.GH_API, owner, name))
            paths = [t["path"] for t in tree.get("tree", []) if t.get("type") == "blob"]
        except Exception as e:
            print("tree fetch failed for %s: %s" % (name, e))
            paths = []
        tier, reason = patuh.propose_coverage(by_name[name], paths)
        rows.append((name, tier, reason))
        print("unregistered: %s -> proposed %s (%s)" % (name, tier, reason))

    # Auto-inventory tier (his ok, WhatsApp 2026-11-23 14:00): brand-new
    # repos are auto-registered as inventory-only - presence watched,
    # nothing qualified. This never writes baselines or gate workflows;
    # upgrading a tier stays his call. The workflow commits the result.
    # The same listing backfills the flag on entries registered before it existed: a repository
    # it returned is public, so the entry can say so without anyone inferring it.
    for entry in registry["projects"]:
        if entry.get("repo") in by_name and "public" not in entry:
            entry["public"] = True
            print("marked %s public: the listing returned it" % entry.get("repo"))

    if rows:
        known = {p["repo"] for p in registry["projects"]}
        for name, tier, reason in rows:
            if name in known:
                continue
            meta = by_name[name]
            registry["projects"].append({
                "app": name,
                "repo": name,
                "kind": "inventory",
                "source_type": "repository",
                "coverage": "inventory-only",
                "coverage_note": ("Auto-registered by repo discovery (auto-inventory approved by "
                                  "Irvan, WhatsApp 2026-11-23 14:00): presence watched, nothing "
                                  "qualified. Discovery's best guess: %s - %s. Enrolling into real "
                                  "checks stays his call." % (tier, reason)),
                "fork": bool(meta.get("fork")),
                "archived": bool(meta.get("archived")),
                # The listing this came from is /users/<owner>/repos, which returns public
                # repositories only, so an entry discovery creates is public by construction. The
                # page uses this to list a repository registered since the last probe; an entry
                # with no value (added by any other route, or predating the field) is left off
                # rather than guessed at (Irvan, 2026-12-27 21:36, kawung).
                "public": True,
            })
            print("auto-registered %s as inventory-only" % name)
        today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        registry["inventory_as_of"] = today
        with open(os.path.join(REPO_DIR, "projects.json"), "w", encoding="utf-8") as f:
            json.dump(registry, f, indent=2, ensure_ascii=False)
            f.write("\n")
        print("projects.json updated for the workflow to commit")

    # catch-up: flag when the weekly audit's schedule never fires (his ok,
    # WhatsApp 2026-11-23 13:57, after the first Monday cron silently did
    # not run).
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        data = patuh.api_get(sched_runs_url(owner))
        sched_runs = data.get("workflow_runs", [])
    except Exception as e:
        sched_runs = []
        print("scheduled-run listing failed: %s" % e)
    overdue = patuh.weekly_audit_overdue(sched_runs, now)
    if overdue:
        last = max((r["created_at"] for r in sched_runs), default=None)
        print("weekly audit OVERDUE (last scheduled run: %s)" % (last or "never"))
    else:
        print("weekly audit schedule healthy")

    # The keystore-backup check used to read the private cadang repository
    # here. Public repositories only (Irvan, app chat 2026-12-13): discovery
    # no longer reads a private repository at all, so that check belongs
    # with whoever holds a cadang-scoped credential, not here.

    issues = patuh.api_get("%s/repos/%s/patuh/issues?state=open&per_page=100"
                           % (patuh.GH_API, owner))
    existing = [i for i in issues
                if i.get("title", "").startswith(ISSUE_TITLE_PREFIX)
                and "pull_request" not in i]

    if rows or overdue:
        parts = []
        if rows:
            parts.append("%d unregistered repositor%s" % (len(rows), "y" if len(rows) == 1 else "ies"))
        if overdue:
            parts.append("weekly audit overdue")
        title = "%s %s" % (ISSUE_TITLE_PREFIX, ", ".join(parts))
        body = issue_body(rows, overdue, sched_runs)
        if existing:
            issue = existing[0]
            api_write("PATCH", issue["url"], {"title": title, "body": body})
            print("updated issue #%s: %s" % (issue["number"], issue["html_url"]))
        else:
            issue = api_write("POST", "%s/repos/%s/patuh/issues" % (patuh.GH_API, owner),
                              {"title": title, "body": body})
            print("opened issue #%s: %s" % (issue["number"], issue["html_url"]))
        for extra in existing[1:]:
            api_write("PATCH", extra["url"], {"state": "closed"})
            print("closed duplicate issue #%s" % extra["number"])
    else:
        print("registry complete: %d owner repositories represented, weekly audit on time"
              % len(repositories))
        for issue in existing:
            api_write("PATCH", issue["url"], {"state": "closed"})
            print("closed issue #%s - registry complete" % issue["number"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
