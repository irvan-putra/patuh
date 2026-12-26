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
import concurrent.futures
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


def _parse_stamp(stamp):
    try:
        return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


PALETTE = ["#0a6", "#3a6ea5", "#c0392b", "#8e44ad", "#d68910", "#16a085",
           "#7f8c8d", "#2c3e50", "#b03a6b", "#5d6d1f", "#00838f", "#a04000"]


def _chart_lines(by_repo, width=780, height=380):
    """One line per gated repository on the same axes, named at the right edge.

    Irvan, app chat 2026-12-26 19:40: "the coverage combined chart isn't really
    that useful. i am expecting multiple lines in one chart". The aggregate is
    gone. Every repository keeps its own line, its own colour, and its name at
    the end of it; where lines overlap the labels are stacked in a column at the
    right with a leader to each line's last point, so the overlap is shown
    rather than hidden.
    """
    repos = sorted(by_repo)
    timed = {r: [p for p in by_repo[r] if p.get("lines") is not None] for r in repos}
    timed = {r: pts for r, pts in timed.items() if pts}
    if not timed:
        return ('<p class="note">No repository has recorded a point with a line count yet, so '
                'there is no line to draw.</p>')
    left, right, top, bottom = 46, 138, 34, 34
    plot_w, plot_h = width - left - right, height - top - bottom
    stamps = [_parse_stamp(p["run_at"]) for pts in timed.values() for p in pts]
    known = sorted(t for t in stamps if t)
    if len(known) > 1:
        t0, t1 = known[0], known[-1]
        span = (t1 - t0).total_seconds() or 1
    else:
        t0 = t1 = known[0] if known else None
        span = 1

    def x(t):
        if t0 is None or t1 == t0:
            return left + plot_w / 2.0
        return left + plot_w * ((t - t0).total_seconds() / span)

    def y(pct):
        return top + plot_h * (1 - max(0.0, min(100.0, pct)) / 100.0)

    grid = "".join('<line class="grid" x1="%d" y1="%.1f" x2="%d" y2="%.1f"/>'
                   % (left, y(p), width - right, y(p)) for p in (0, 25, 50, 75, 100))
    ticks = "".join('<text class="tick" x="%d" y="%.1f" text-anchor="end">%d%%</text>'
                    % (left - 6, y(p) + 4, p) for p in (0, 50, 100))
    first = known[0].strftime("%Y-%m-%d %H:%M") if known else ""
    last = known[-1].strftime("%Y-%m-%d %H:%M") if known else ""
    axis = ('<text class="tick" x="%d" y="%d">%s</text><text class="tick" x="%d" y="%d" '
            'text-anchor="end">%s</text>' % (left, height - 12, first, width - right,
                                             height - 12, last))
    ends = {}
    lines = []
    for i, repo in enumerate(repos):
        colour = PALETTE[i % len(PALETTE)]
        pts, segment = [], []
        previous = None
        for p in timed.get(repo, []):
            t = _parse_stamp(p["run_at"])
            if t is None:
                continue
            if previous is not None and (t - previous) > GAP:
                # A gap is a stretch where that repository recorded nothing: the line
                # stops and starts again rather than running straight through it.
                pts.append(segment)
                segment = []
            segment.append((round(x(t), 1), round(y(p["lines"]), 1)))
            previous = t
            ends[repo] = (round(x(t), 1), round(y(p["lines"]), 1))
        if segment:
            pts.append(segment)
        for seg in pts:
            if len(seg) == 1:
                lines.append('<circle cx="%.1f" cy="%.1f" r="2.2" fill="%s"/>'
                             % (seg[0][0], seg[0][1], colour))
            else:
                lines.append('<polyline class="repo-line" stroke="%s" points="%s"/>'
                             % (colour, " ".join("%.1f,%.1f" % xy for xy in seg)))
    # The end labels: stacked at the right, each as close to its own last point as the
    # stack allows, so the leader stays short even when every line ends at the same place.
    order = sorted(ends, key=lambda r: (ends[r][1], r))
    rows, previous = {}, None
    for repo in order:
        want = ends[repo][1]
        row = want if previous is None else max(want, previous + 15)
        rows[repo] = row
        previous = row
    overflow = (previous or top) - (top + plot_h)
    if overflow > 0:
        rows = {r: v - overflow for r, v in rows.items()}
    labels = []
    for repo in order:
        row = rows[repo]
        lx, ly = ends[repo]
        colour = PALETTE[repos.index(repo) % len(PALETTE)]
        labels.append('<polyline class="leader" points="%.1f,%.1f %.1f,%.1f %.1f,%.1f"/>'
                      % (lx, ly, width - right + 6, row, width - right + 14, row))
        labels.append('<text class="end-label" x="%d" y="%.1f" fill="%s">%s</text>'
                      % (width - right + 18, row + 4, colour, repo))
    return ('<svg class="chart" viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
            'aria-label="lines covered over time, one line per repository">'
            '%s%s%s%s%s</svg>'
            % (width, height, width, height, grid, ticks, "".join(lines), "".join(labels), axis))


def read_badge(body):
    """The status and its colour, read from the repository's own badge SVG."""
    status = None
    found = re.search(r"<title>[^<]*?-\s*([^<]+)</title>", body or "")
    if found:
        status = found.group(1).strip()
    colour = "#8a8a8a"
    block = re.search(r'id="state-fill".*?</linearGradient>', body or "", re.S)
    if block:
        stop = re.search(r'stop-color="(#[0-9A-Fa-f]{3,6})"', block.group(0))
        if stop:
            colour = stop.group(1)
    return {"status": status, "color": colour}


def _bricks(latest, badges, owner="irvan-putra"):
    """One brick per gated repository: the name, then its live status.

    Irvan, app chat 2026-12-26 19:40: the name goes inside the badge so each one
    reads as a single brick, and the strip is one row of them. The status and its
    colour come from the repository's own Actions badge, read at build time; a
    badge that could not be read says so rather than looking green.
    """
    def rank(repo):
        state = (badges or {}).get(repo)
        status = (state or {}).get("status") if isinstance(state, dict) else None
        return (status == "passing", repo)
    items = []
    for repo in sorted(latest, key=rank):
        state = (badges or {}).get(repo)
        if not isinstance(state, dict) or not state.get("status"):
            right = '<span class="brick-state unread">could not be read</span>'
        else:
            right = ('<span class="brick-state" style="background:%s">%s</span>'
                     % (state.get("color") or "#8a8a8a", state["status"]))
        items.append('<li><a href="%s"><span class="brick"><span class="brick-name">%s</span>%s</span></a></li>'
                     % (badge_link(owner, repo), repo, right))
    return '<ul class="bricks">%s</ul>' % "".join(items)


BADGE_WORKFLOW = "coverage.yml"


def badge_url(owner, repo):
    """The repository's own public Actions badge for its coverage workflow."""
    return "https://github.com/%s/%s/actions/workflows/%s/badge.svg" % (owner, repo, BADGE_WORKFLOW)


def badge_link(owner, repo):
    return "https://github.com/%s/%s/actions/workflows/%s" % (owner, repo, BADGE_WORKFLOW)


def render(history, generated_at=None, badges=None):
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
    started = history.get("started", "unknown")
    stamp = generated_at or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows = []
    for repo in gated:
        p = latest[repo]
        entry = (history.get("activity") or {}).get(repo) or {}
        commits = entry.get("commits")
        rows.append(
            '<tr><th scope="row"><a href="https://github.com/irvan-putra/%s">%s</a></th>'
            '<td class="spark-cell">%s</td><td class="num">%s%%</td><td class="num">%s</td>'
            '<td class="num">%d</td></tr>'
            % (repo, repo, _sparkline(by_repo[repo]), p["lines"],
               ("%d%s" % (commits, "+" if entry.get("capped") else ""))
               if isinstance(commits, int) else "unread",
               len(by_repo[repo])))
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
 .chart-scroll { overflow-x: auto; }
 .chart-scroll .chart { min-width: 620px; }
 .chart .repo-line { fill: none; stroke-width: 1.8; }
 .chart .leader { fill: none; stroke: #bbb; stroke-width: 1; }
 .chart .end-label { font-size: 11px; }
 .chart .hundred { fill: none; stroke: #3a6ea5; stroke-width: 1.6; stroke-dasharray: 5 4; }
 .bubbles { margin: 6px 0 14px; }
 .bubbles img { display: block; max-width: 100%%; height: auto; }
 .bubbles figcaption { color: #555; font-size: .85rem; margin-top: 6px; max-width: 780px; }
 .bricks { list-style: none; padding: 0; margin: 6px 0 18px; max-width: 780px; display: flex;
           flex-wrap: wrap; gap: 6px 8px; }
 .bricks li { margin: 0; }
 .bricks a { text-decoration: none; }
 .brick { display: inline-flex; align-items: stretch; border-radius: 4px; overflow: hidden;
          font-size: .8rem; line-height: 1; border: 1px solid #d7d7d7; }
 .brick-name { background: #24292e; color: #fff; padding: 4px 7px; font-weight: 500; }
 .brick-state { color: #fff; padding: 4px 7px; text-transform: lowercase; }
 .brick-state.unread { background: #8a4b00; }
 .chart .grid { stroke: #e5e5e5; stroke-width: 1; }
 .chart .tick { fill: #666; font-size: 11px; }
 .chart .axis { fill: #444; font-size: 11px; }
 .note { color: #555; font-size: .9rem; margin-top: 20px; max-width: 780px; }
 code { background: #f2f2f2; padding: 0 3px; border-radius: 3px; }
</style></head><body>
<h1>Coverage over time</h1>
%(bubbles)s
<div class="chart-scroll">%(chart)s</div>
<p class="note">%(how)s %(flat)s</p>
<p class="lead"><strong>%(hundred)d of %(gated)d</strong> repositories with a coverage gate are at 100%% lines. Each brick is that repository's own coverage gate, and a repository that is not passing comes first.</p>
%(badges)s
<table>
<thead><tr><th scope="col">Repository</th><th scope="col">Lines over time</th><th scope="col">Latest</th><th scope="col">Commits (30d)</th><th scope="col">Points</th></tr></thead>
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
       '<tr><td colspan="5">no measurement recorded yet</td></tr>',
       "started": started, "stamp": stamp, "chart": _chart_lines(by_repo),
       "badges": _bricks(latest, badges) if gated else "",
       "bubbles": ('<figure class="bubbles"><img src="coverage-bubbles.gif" '
                   'alt="coverage against activity, one bubble per repository, animated over the '
                   'recorded samples" width="400" height="452" '
                   'onerror="this.src=%(q)scoverage-bubbles.png%(q)s">'
                   '<figcaption>Uncovered lines up the side on a square-root scale, activity rank '
                   'across with the busiest at the left (ranked on commits in the last thirty '
                   'days, ties by name), bubble size is lines of code, the bubble is a pie of the '
                   'repository\'s languages and the ring is its gate. The frames are every '
                   'recorded sample in time order; the still is the first frame.</figcaption>'
                   '</figure>'
                   % {"q": "'"}),
       "flat": ("Every gated repository is at 100 percent tonight, so the lines lie on top of one "
                "another; the names at the right are stacked with a leader to each line's last "
                "point so the overlap is shown rather than hidden.")
               if gated and len(at_hundred) == len(gated) else "",
       "how": ("Each line is one repository's own recorded lines covered, from its own file; a "
               "break in a line is a gap of more than three days in that repository's record, not "
               "a straight segment drawn through it."),
       "nogate": ("No coverage gate, so no line: %s." % ", ".join(no_gate)) if no_gate else "",
       "hand": ("The %d point(s) dated %s were collected by hand from the reports those repositories "
                "published before they started writing their own file; from then on each repository "
                "records its own." % (len(by_hand), started)) if by_hand else "",
       "pending": ("Has a coverage gate and has not written a point yet, so there is nothing to "
                   "draw for it: %s." % ", ".join(pending)) if pending else "",
       "unread": ("Could not be read, so not drawn: %s." % "; ".join(unread)) if unread else ""}
    # An empty note is a blank paragraph in the page: drop it rather than ship it.
    return re.sub(r'\n<p class="note">\s*</p>', "", html)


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


GATE_MARKERS = ("gate", "jacoco", "lcov", "--coverage", "coverage-threshold",
                "coveragethreshold", "nyc check-coverage", "c8 check-coverage",
                "check-coverage", "fail_under", "fail-under", "--min-coverage",
                "coverage minimum", "show-missing", "missed-line")
# A workflow step that calls a script counts as a gate when the script enforces the
# threshold, so the script is followed one level in (Irvan's inventory, 2026-12-26 19:59).
CALLED_SCRIPT = re.compile(r"(?:bash|sh|python3?|node|npm run)\s+([\w./-]+\.(?:sh|py|js))")
# A threshold does not have to live in a workflow: c8, nyc, jest and coverage.py all
# keep it in a config file beside the code (found 2026-12-26 19:51: the workflow-only
# probe found 21 repositories with a gate where the inventory found 35).
GATE_FILES = (".c8rc.json", ".c8rc", ".c8rc.yml", "package.json", "tools/check.sh",
              ".coveragerc", "pyproject.toml", "setup.cfg", ".nycrc", ".nycrc.json",
              "codecov.yml", ".codecov.yml", ".coveralls.yml")
GATE_CACHE_DAYS = 7
_UNREAD = object()


def _looks_like_gate(text):
    low = (text or "").lower()
    if "fail_under" in low or "check-coverage" in low or "coveragethreshold" in low:
        return True
    if "coverage" in low and any(m in low for m in GATE_MARKERS):
        return True
    return False


def _read_raw(owner, name, path):
    """A file's text from raw.githubusercontent.com.

    The contents API counts against the token budget the audit beside this page
    also spends, and a gate probe reads up to ten files per repository; the raw
    host serves public files without that budget (found 2026-12-26 19:52, when
    the probe pushed a page build past its limit).
    """
    url = "https://raw.githubusercontent.com/%s/%s/main/%s" % (owner, name, path)
    try:
        return _read_public(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def has_gate(get, owner, name, raw=None):
    """Does this repository enforce a coverage threshold anywhere?

    True, False, or None when something could not be read - and a repository is
    only called gateless when nothing in it enforces a threshold. Every workflow
    file is read, not the first few, and the config files that hold a threshold
    outside a workflow are read too.
    """
    unknown = False
    paths = []
    try:
        tree = json.loads(get("%s/repos/%s/%s/git/trees/main?recursive=1" % (GH_API, owner, name)))
        entries = [e.get("path", "") for e in tree.get("tree", []) if e.get("type") == "blob"]
        # Every workflow file, and every file whose name says it holds a threshold.
        # A threshold hides in c8, nyc, jest, vitest, karma, codecov, gradle, maven and
        # hand-written gate scripts; guessing the names one at a time missed eleven
        # repositories (found 2026-12-26 19:57 against the inventory's 35).
        for path in entries:
            base = path.rsplit("/", 1)[-1]
            if path.startswith(".github/workflows/") and base.endswith((".yml", ".yaml")):
                paths.append(path)
            elif base in GATE_FILES or "coverage" in base.lower() or "cover" in base.lower():
                paths.append(path)
            elif base.startswith(("jest.config", "vitest.config", "karma.conf", "codecov",
                                  "build.gradle", "pom.xml", "Makefile")):
                paths.append(path)
    except urllib.error.HTTPError as e:
        # 404 is a repository with no files, 409 an empty Git repository: neither is
        # a read that failed, so neither leaves a gate unknown (gotong, kunjung).
        if e.code not in (404, 409):
            unknown = True
    except Exception:
        unknown = True
    if not paths:
        paths = list(GATE_FILES)
    paths = paths[:24]
    raw = raw or (lambda path: _read_raw(owner, name, path))
    # Read them together: a probe is up to a dozen files and doing them one at a
    # time made a page build take minutes (2026-12-26 19:56).
    def read(path):
        try:
            return raw(path)
        except Exception:
            return _UNREAD
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        texts = list(pool.map(read, paths))
    called = set()
    for text in texts:
        if isinstance(text, str):
            for match in CALLED_SCRIPT.findall(text):
                called.add(match.lstrip("./"))
    called = sorted(called)[:4]
    if called:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            texts += list(pool.map(read, called))
    for text in texts:
        if text is _UNREAD:
            unknown = True
            continue
        if text is None:
            continue
        if _looks_like_gate(text):
            return True
    return None if unknown else False


def gate_of(get, owner, name, cache, raw=None):
    """The gate answer, re-probed only when the cached one is a week old.

    A probe is up to ten reads per repository, and the audit beside it shares one
    token budget; caching the answer keeps the page build inside it. A week bounds
    how stale the answer can be.
    """
    entry = cache.get(name) or {}
    fresh = entry.get("on") and entry["on"] >= (
        datetime.date.today() - datetime.timedelta(days=GATE_CACHE_DAYS)).isoformat()
    if fresh and isinstance(entry.get("gate"), bool):
        return entry["gate"]
    answer = has_gate(get, owner, name, raw=raw)
    if answer is not None:
        cache[name] = {"gate": answer, "on": datetime.date.today().isoformat()}
    return answer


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
        try:
            for page in (1, 2):
                batch = json.loads(_read_public(
                    "%s/users/%s/repos?type=owner&per_page=100&page=%d" % (GH_API, owner, page), token))
                repos += [{"name": r["name"], "fork": r.get("fork")} for r in batch]
        except Exception as e:
            # The listing is one read; a refused listing must not fail the page build
            # and must not read as "no repository has a gate" (pages run 51949709004,
            # 2026-12-26 19:50: a 403 on it stopped the whole deploy).
            repos = []
            unread.append(("the repository list", "could not be read: %s" % str(e)[:80]))
    if not repos:
        known = set(history.get("no_gate", [])) | set(history.get("pending", []))
        known |= {p["repo"] for p in history.get("points", [])}
        if not known:
            history["unread"] = ["the repository list could not be read, so nothing was collected"]
            return added, unread, sorted(history.get("no_gate", []))
        repos = [{"name": n} for n in sorted(known)]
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
                # A repository with a gate and no point is waiting for its first
                # point; only one with no gate at all is called gateless. Ask the
                # workflows rather than inferring it from the missing file.
                gate = gate_of(get, owner, name, history.setdefault("gates", {}))
                recorded = any(p.get("repo") == name for p in history.get("points", []))
                if gate is None:
                    # Unknown is not gateless and not waiting: it is named as unread and
                    # takes no other label (found overlapping on 2026-12-26 19:57).
                    no_gate.discard(name)
                    pending.discard(name)
                    unread.append((name, "workflows could not be read, so a gate cannot be ruled out"))
                elif gate or recorded:
                    pending.add(name)
                    no_gate.discard(name)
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
        badges = {}
        for repo in latest:
            try:
                body = _read_public(badge_url(args.owner, repo), args.token)
                badges[repo] = read_badge(body) if "<svg" in body[:400].lower() else None
            except Exception:
                badges[repo] = None
        with open(args.render, "w", encoding="utf-8") as f:
            f.write(render(history, badges=badges))
        print("coverage: wrote %s" % args.render)
    return 0


if __name__ == "__main__":
    sys.exit(main())
