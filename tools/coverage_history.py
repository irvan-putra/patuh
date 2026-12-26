#!/usr/bin/env python3
"""Coverage over time: one point per measured run, and a page drawn from the record.

Irvan, app chat 2026-12-26 18:44: a chart of coverage over time, x is time and
y is the percentage. A page with one small sparkline per repository that has a
coverage gate, and a line at the top counting how many are at 100.

The data is recorded, not derived: each run that measures a repository's
coverage appends one point - repository, run time, statements, branches,
functions, lines - to coverage-history.json here, and the page is generated
from that file. The history starts on the day this was written, and the page
says so: nothing before it can be recovered from artifacts that no longer exist.

Two things the page keeps honest:

  - a repository with no coverage gate is named as having none, never drawn at
    zero: no measurement is not a measurement of zero
  - a gap in the record is a gap: a run that recorded nothing leaves a break in
    the line rather than a straight segment through it

    python3 tools/coverage_history.py --collect        # append this run's points
    python3 tools/coverage_history.py --render site/coverage.html
"""
import argparse
import base64
import datetime
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HISTORY = os.path.join(ROOT, "coverage-history.json")
GH_API = "https://api.github.com"
# The repository this collector lives in. Its own coverage-history.json is the
# merged page data, not one repository's record: reading it would attribute
# every repository's points to it.
AGGREGATOR = "patuh"

# How far apart two points can be before the line breaks. Runs are daily; a
# week with no measurement is a gap, not a slope.
GAP = datetime.timedelta(days=3)


def load(path=HISTORY):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(history, path=HISTORY):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=1, sort_keys=False)
        f.write("\n")


def point_key(point):
    """A point is identified by the repository and the run that measured it."""
    return (point["repo"], str(point["run_id"]))


def append(history, point):
    """Add a point unless that run is already recorded. Returns True when added.

    Idempotent on (repo, run_id): a re-run of the same workflow, or a re-run of
    this collector, must not duplicate the point.
    """
    have = {point_key(p) for p in history.get("points", [])}
    if point_key(point) in have:
        return False
    history.setdefault("points", []).append(point)
    history["points"].sort(key=lambda p: (p["run_at"], p["repo"]))
    return True


# ------------------------------------------------------------------ parsers
def parse_jacoco(xml):
    """The report-level counters from a JaCoCo XML report."""
    out = {}
    # The last <counter> of each type sits at report level, after every class.
    for kind in ("INSTRUCTION", "BRANCH", "METHOD", "LINE"):
        found = re.findall(r'<counter type="%s" missed="(\d+)" covered="(\d+)"/>' % kind, xml)
        if not found:
            continue
        missed, covered = found[-1]
        missed, covered = int(missed), int(covered)
        total = missed + covered
        out[kind] = round(100.0 * covered / total, 2) if total else None
    return {"statements": out.get("INSTRUCTION"), "branches": out.get("BRANCH"),
            "functions": out.get("METHOD"), "lines": out.get("LINE")}


def parse_lcov(text):
    """The totals from an lcov.info file."""
    out = {}
    for key, label in (("LF", "lines"), ("LH", "lines_hit"), ("BRF", "branches"),
                       ("BRH", "branches_hit"), ("FNF", "functions"), ("FNH", "functions_hit")):
        found = re.findall(r"^%s:(\d+)$" % key, text, re.M)
        out[label] = int(found[-1]) if found else None
    def pct(hit, total):
        return round(100.0 * hit / total, 2) if hit is not None and total else None
    return {"statements": pct(out.get("lines_hit"), out.get("lines")),
            "branches": pct(out.get("branches_hit"), out.get("branches")),
            "functions": pct(out.get("functions_hit"), out.get("functions")),
            "lines": pct(out.get("lines_hit"), out.get("lines"))}


def parse_istanbul(doc):
    """The totals from an istanbul coverage-summary.json."""
    total = (doc or {}).get("total") or {}
    def pct(key):
        v = (total.get(key) or {}).get("pct")
        return round(float(v), 2) if isinstance(v, (int, float)) else None
    return {"statements": pct("statements"), "branches": pct("branches"),
            "functions": pct("functions"), "lines": pct("lines")}


def parse_artifact(blob):
    """Whatever coverage format the archive carries, or None."""
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = z.namelist()
        for name in names:
            if name.endswith(".xml") and "jacoco" in name.lower():
                return parse_jacoco(z.read(name).decode("utf-8", "replace"))
        for name in names:
            if name.endswith("lcov.info"):
                return parse_lcov(z.read(name).decode("utf-8", "replace"))
        for name in names:
            if name.endswith("coverage-summary.json"):
                return parse_istanbul(json.loads(z.read(name).decode("utf-8", "replace")))
    return None


# ------------------------------------------------------------------ render
def _sparkline(points, width=160, height=34):
    """An SVG polyline, broken where the record has a gap."""
    if not points:
        return ""
    values = [p["lines"] for p in points if p.get("lines") is not None]
    if not values:
        return ""
    lo = min(values)
    hi = max(values)
    span = (hi - lo) or 1.0
    times = [datetime.datetime.fromisoformat(p["run_at"].replace("Z", "+00:00")) for p in points]
    t0, t1 = times[0], times[-1]
    tspan = (t1 - t0).total_seconds() or 1.0
    def xy(i, p):
        x = 2 + (width - 4) * ((times[i] - t0).total_seconds() / tspan if tspan else 0)
        v = p.get("lines")
        if v is None:
            return None
        y = height - 2 - (height - 4) * ((v - lo) / span)
        return (round(x, 1), round(y, 1))
    segments, current = [], []
    for i, p in enumerate(points):
        if i and (times[i] - times[i - 1]) > GAP:
            if len(current) > 1:
                segments.append(current)
            current = []
        here = xy(i, p)
        if here is None:
            if len(current) > 1:
                segments.append(current)
            current = []
            continue
        current.append(here)
    if len(current) > 1:
        segments.append(current)
    polylines = "".join(
        '<polyline fill="none" stroke="currentColor" stroke-width="1.6" points="%s"/>'
        % " ".join("%s,%s" % (x, y) for x, y in seg) for seg in segments)
    dots = "".join('<circle cx="%s" cy="%s" r="1.7" fill="currentColor"/>' % xy(i, p)
                   for i, p in enumerate(points) if p.get("lines") is not None)
    return ('<svg class="spark" viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
            'aria-label="lines covered over time">%s%s</svg>' % (width, height, width, height, polylines, dots))


def _aggregate(points, gated):
    """One weighted line over every repository, and the count at 100.

    Weighted, not an average of percentages (Irvan, app chat 2026-12-26 19:16):
    covered lines summed over total lines summed, so a large repository moves the
    line more than a small one. A repository's latest point is carried forward
    until it writes a new one; it joins the aggregate at its first recorded point
    that carries counts.
    """
    timed = [p for p in points if p.get("lines_total")]
    timed.sort(key=lambda p: p["run_at"])
    samples = sorted({p["run_at"] for p in timed})
    latest, series = {}, []
    for stamp in samples:
        for p in timed:
            if p["run_at"] <= stamp:
                latest[p["repo"]] = p
        covered = sum(p["lines_covered"] for p in latest.values())
        total = sum(p["lines_total"] for p in latest.values())
        if not total:
            continue
        series.append((stamp, 100.0 * covered / total,
                       sum(1 for p in latest.values() if (p.get("lines") or 0) >= 100)))
    return series


def _parse_stamp(stamp):
    try:
        return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def _chart(series, gated_count, width=780, height=280):
    """The one chart: weighted lines covered over time, percentage on the left."""
    left, right, top, bottom = 46, 14, 34, 34
    plot_w, plot_h = width - left - right, height - top - bottom
    if not series:
        return ('<p class="note">No repository has recorded a point with line counts yet, so there '
                'is no aggregate line to draw.</p>')
    times = [_parse_stamp(s[0]) for s in series]
    known = [t for t in times if t]
    if len(known) > 1:
        t0, t1 = min(known), max(known)
        span = (t1 - t0).total_seconds() or 1
    else:
        t0 = t1 = known[0] if known else None
        span = 1

    def x(i):
        if len(series) == 1:
            return left + plot_w / 2.0
        t = times[i] or t0
        return left + plot_w * ((t - t0).total_seconds() / span)

    def y(pct):
        return top + plot_h * (1 - pct / 100.0)

    def line(values, yf, cls):
        pts = " ".join("%.1f,%.1f" % (x(i), yf(v)) for i, v in enumerate(values))
        return '<polyline class="%s" points="%s"/>' % (cls, pts)

    agg = [s[1] for s in series]
    dots = "".join('<circle class="agg-dot" cx="%.1f" cy="%.1f" r="2"/>' % (x(i), y(v))
                   for i, v in enumerate(agg))
    grid = "".join('<line class="grid" x1="%d" y1="%.1f" x2="%d" y2="%.1f"/>'
                   % (left, y(p), width - right, y(p)) for p in (0, 25, 50, 75, 100))
    labels = "".join('<text class="tick" x="%d" y="%.1f" text-anchor="end">%d%%</text>'
                     % (left - 6, y(p) + 4, p) for p in (0, 50, 100))
    first = times[0].strftime("%Y-%m-%d") if times[0] else ""
    last = times[-1].strftime("%Y-%m-%d") if times[-1] else ""
    axis = ('<text class="tick" x="%d" y="%d">%s</text><text class="tick" x="%d" y="%d" '
            'text-anchor="end">%s</text>' % (left, height - 12, first, width - right,
                                             height - 12, last))
    legend = ('<line class="agg" x1="%d" y1="12" x2="%d" y2="12"/>'
              '<text class="axis" x="%d" y="16">lines covered (%%), every gated repository weighted</text>'
              % (left, left + 20, left + 26))
    return ('<svg class="chart" viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
            'aria-label="weighted lines covered over time">'
            '%s%s%s%s%s%s</svg>'
            % (width, height, width, height, legend, grid, labels,
               line(agg, y, "agg"), dots, axis))


BADGE_WORKFLOW = "coverage.yml"


def badge_url(owner, repo):
    """The repository's own public Actions badge for its coverage workflow."""
    return "https://github.com/%s/%s/actions/workflows/%s/badge.svg" % (owner, repo, BADGE_WORKFLOW)


def badge_link(owner, repo):
    return "https://github.com/%s/%s/actions/workflows/%s" % (owner, repo, BADGE_WORKFLOW)


def _badge_strip(latest, badge_ok, owner="irvan-putra"):
    """One badge per gated repository, a repository that is not at 100 first.

    Irvan, app chat 2026-12-26 19:21: the count line is out; badges carrying the
    repository names say more. A badge that could not be read is said in words
    for that repository instead of drawn, because a badge that fails to load
    still looks like a badge, and a green one reads as passing.
    """
    order = sorted(latest, key=lambda r: ((latest[r].get("lines") or 0) >= 100, r))
    items = []
    for repo in order:
        state = (badge_ok or {}).get(repo)
        if state is None:
            body = '<span class="badge-missing">badge not read this build</span>'
        elif state is False:
            body = '<span class="badge-missing">badge could not be read</span>'
        else:
            body = ('<img class="badge" src="%s" alt="%s coverage gate status" loading="lazy" '
                    'height="20">' % (badge_url(owner, repo), repo))
        items.append('<li><a href="%s"><span class="repo-name">%s</span> %s</a></li>'
                     % (badge_link(owner, repo), repo, body))
    return '<ul class="badges">%s</ul>' % "".join(items)


def render(history, generated_at=None, badge_ok=None):
    points = history.get("points", [])
    by_repo = {}
    for p in points:
        by_repo.setdefault(p["repo"], []).append(p)
    for rows in by_repo.values():
        rows.sort(key=lambda p: p["run_at"])
    latest = {repo: [p for p in rows if p.get("lines") is not None][-1]
              for repo, rows in by_repo.items() if any(p.get("lines") is not None for p in rows)}
    at_hundred = sorted(r for r, p in latest.items() if p["lines"] >= 100)
    gated = sorted(latest)
    no_gate = sorted(history.get("no_gate", []))
    # A repository whose file could not be read is named, never dropped: a
    # silent skip on this page reads as a clean line (Irvan, 2026-12-26).
    unread = sorted(history.get("unread", []))
    pending = sorted(history.get("pending", []))
    by_hand = [p for p in points if p.get("source") != "repo"]
    series = _aggregate(points, len(by_repo))
    started = history.get("started", "unknown")
    stamp = generated_at or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows = []
    for repo in gated:
        p = latest[repo]
        rows.append(
            '<tr><th scope="row"><a href="https://github.com/irvan-putra/%s">%s</a></th>'
            '<td class="spark-cell">%s</td><td class="num">%s%%</td><td class="num">%d</td></tr>'
            % (repo, repo, _sparkline(by_repo[repo]), p["lines"], len(by_repo[repo])))
    html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Coverage over time</title>
<style>
 body { font: 15px/1.5 system-ui, sans-serif; margin: 0; padding: 24px; color: #111; background: #fff; }
 h1 { font-size: 1.3rem; margin: 0 0 4px; }
 p.lead { margin: 0 0 18px; font-size: 1.05rem; }
 table { border-collapse: collapse; width: 100%%; max-width: 780px; }
 th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid #e5e5e5; font-weight: 400; }
 td.num { text-align: right; font-variant-numeric: tabular-nums; }
 .spark { color: #0a6; display: block; }
 .spark-cell { width: 180px; }
 .chart { display: block; margin: 4px 0 6px; max-width: 100%%; height: auto; }
 .chart .agg { fill: none; stroke: #0a6; stroke-width: 2; }
 .chart .hundred { fill: none; stroke: #3a6ea5; stroke-width: 1.6; stroke-dasharray: 5 4; }
 .badges { list-style: none; padding: 0; margin: 6px 0 18px; max-width: 780px; display: flex;
           flex-wrap: wrap; gap: 8px 16px; }
 .badges li { margin: 0; }
 .badges a { text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
             border: 1px solid #e5e5e5; border-radius: 6px; padding: 3px 8px; }
 .repo-name { font-size: .85rem; color: #111; }
 .badge { display: block; }
 .badge-missing { font-size: .8rem; color: #8a4b00; }
 .chart .agg-dot { fill: #0a6; }
 .chart .grid { stroke: #e5e5e5; stroke-width: 1; }
 .chart .tick { fill: #666; font-size: 11px; }
 .chart .axis { fill: #444; font-size: 11px; }
 .note { color: #555; font-size: .9rem; margin-top: 20px; max-width: 780px; }
 code { background: #f2f2f2; padding: 0 3px; border-radius: 3px; }
</style></head><body>
<h1>Coverage over time</h1>
%(chart)s
<p class="note">%(how)s %(flat)s</p>
<p class="lead"><strong>%(hundred)d of %(gated)d</strong> repositories with a coverage gate are at 100%% lines. Each badge is that repository's own coverage gate, and a repository not at 100 percent comes first.</p>
%(badges)s
<table>
<thead><tr><th scope="col">Repository</th><th scope="col">Lines over time</th><th scope="col">Latest</th><th scope="col">Points</th></tr></thead>
<tbody>
%(rows)s
</tbody></table>
<p class="note">The history starts on <strong>%(started)s</strong>. Each repository with a coverage
gate writes one point per run into its own <code>coverage-history.json</code>, and this page reads
those files; nothing before that date can be drawn, because no run recorded it. A gap in a line is
a run that recorded nothing, not a straight segment through it.</p>
<p class="note">%(hand)s</p>
<p class="note">%(pending)s</p>
<p class="note">%(unread)s</p>
<p class="note">%(nogate)s</p>
<p class="note">Generated %(stamp)s from <code>coverage-history.json</code>.</p>
</body></html>
""" % {"hundred": len(at_hundred), "gated": len(gated), "rows": "\n".join(rows) or
       '<tr><td colspan="4">no measurement recorded yet</td></tr>',
       "started": started, "stamp": stamp, "chart": _chart(series, len(gated)),
       "badges": _badge_strip(latest, badge_ok) if gated else "",
       "flat": ("Every gated repository is at 100 percent, so this line has nowhere to move "
                "until one of them slips or a new repository joins with a gate: a flat line "
                "here is the whole set passing, not nothing being measured.")
               if gated and len(at_hundred) == len(gated) else "",
       "how": ("The green line is every gated repository's covered lines summed, over every line "
               "summed, so a large repository moves it more than a small one; each repository's "
               "latest point is carried forward until it writes a new one, and a repository joins "
               "the line at its first point that carries line counts."),
       "nogate": ("No coverage gate, so no line: %s." % ", ".join(no_gate)) if no_gate else "",
       "hand": ("The %d point(s) dated %s were collected by hand from the reports those repositories "
                "published before they started writing their own file; from then on each repository "
                "records its own." % (len(by_hand), started)) if by_hand else "",
       "pending": ("A gate, and a point recorded by hand, but the repository has not written its "
                   "own file yet: %s." % ", ".join(pending)) if pending else "",
       "unread": ("Could not be read, so not drawn: %s." % "; ".join(unread)) if unread else ""}
    return html


# ------------------------------------------------------------------ collect
def _read_public(url, token=None):
    """A public file. The token is optional and only buys rate-limit headroom:
    the files are public, so the page builds with no credential at all."""
    headers = {"User-Agent": "patuh-coverage", "Accept": "application/vnd.github.raw"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def collect(history, owner="irvan-putra", get=None, repos=None, token=None):
    """Read each repository's own coverage-history.json and merge it in.

    Irvan, app chat 2026-12-26 18:52: the history lives where the work does. A
    repository with a gate writes its own summary in its own run; this only
    reads those files, so it needs no credential and nothing expires.

    A repository whose file is missing is named as having no gate - never
    skipped silently, because a silent skip reads as a clean line.
    """
    get = get or (lambda url: _read_public(url, token))
    added, unread = 0, []
    # A repository whose file could not be read keeps the name it already had:
    # a partial scan must not drop it from "no gate" and read as a clean line.
    no_gate = set(history.get("no_gate", []))
    pending = set(history.get("pending", []))
    if repos is None:
        repos = []
        for page in (1, 2):
            batch = json.loads(_read_public(
                "%s/users/%s/repos?type=owner&per_page=100&page=%d" % (GH_API, owner, page), token))
            repos += [{"name": r["name"], "fork": r.get("fork")} for r in batch]
    if not repos:
        # A scan that read nothing must not read as "no repository has a gate".
        history["unread"] = ["the repository list could not be read, so nothing was collected"]
        return added, unread, sorted(history.get("no_gate", []))
    for r in sorted(repos, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        if name == AGGREGATOR:
            continue
        try:
            text = get("%s/repos/%s/%s/contents/coverage-history.json" % (GH_API, owner, name))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                # A point already recorded here but no file yet: the repository
                # has a gate and has not written its own point. Naming it "no
                # gate" would be false; dropping it would be silent.
                if any(p.get("repo") == name for p in history.get("points", [])):
                    pending.add(name)
                else:
                    no_gate.add(name)
                    pending.discard(name)
            else:
                unread.append((name, "HTTP %d" % e.code))
            continue
        except Exception as e:
            unread.append((name, str(e)[:120])); continue
        no_gate.discard(name)
        pending.discard(name)
        try:
            doc = json.loads(text)
        except ValueError:
            unread.append((name, "coverage-history.json is not JSON")); continue
        for p in doc.get("points") or []:
            point = {"repo": name, "run_id": p.get("run_id"), "run_at": p.get("run_at"),
                     "statements": p.get("statements"), "branches": p.get("branches"),
                     "functions": p.get("functions"), "lines": p.get("lines"),
                     "lines_covered": p.get("lines_covered"),
                     "lines_total": p.get("lines_total"),
                     "source": "repo"}
            if append(history, point):
                added += 1
    history["no_gate"] = sorted(no_gate)
    history["unread"] = ["%s (%s)" % (name, why) for name, why in unread]
    history["pending"] = sorted(pending)
    return added, unread, sorted(no_gate)


def main(argv=None):
    ap = argparse.ArgumentParser(description="record coverage over time and render it")
    ap.add_argument("--history", default=HISTORY)
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--render", default=None, help="write the page here")
    ap.add_argument("--owner", default="irvan-putra")
    ap.add_argument("--token", default=os.environ.get("GITHUB_TOKEN"),
                    help="optional: the files are public, this only raises the rate limit")
    args = ap.parse_args(argv)
    history = load(args.history) if os.path.exists(args.history) else {
        "started": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        "note": "One point per measured run. Started here; nothing before this date exists.",
        "points": [], "no_gate": []}
    if args.collect:
        added, skipped, no_gate = collect(history, args.owner, token=args.token)
        save(history, args.history)
        print("coverage: %d point(s) added, %d repositories with no gate, %d unread"
              % (added, len(no_gate), len(skipped)))
        for name, why in skipped:
            print("  %s: %s" % (name, why))
    if args.render:
        os.makedirs(os.path.dirname(os.path.abspath(args.render)), exist_ok=True)
        # A badge that cannot be read is named for that repository, not drawn.
        latest = {}
        for p in history.get("points", []):
            if p.get("lines") is not None:
                latest[p["repo"]] = p
        badge_ok = {}
        for repo in latest:
            try:
                body = _read_public(badge_url(args.owner, repo), args.token)
                badge_ok[repo] = "<svg" in body[:400].lower()
            except Exception:
                badge_ok[repo] = False
        with open(args.render, "w", encoding="utf-8") as f:
            f.write(render(history, badge_ok=badge_ok))
        print("coverage: wrote %s" % args.render)
    return 0


if __name__ == "__main__":
    sys.exit(main())
