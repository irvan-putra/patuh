#!/usr/bin/env python3
"""Coverage over time: one point per measured run, and a page drawn from the record.

Irvan, app chat 2026-12-26 18:44: a chart of coverage over time, x is time and
y is the percentage. A page with one small sparkline per repository that has a
coverage gate, and a line at the top counting how many are at 100.

The data is recorded, not derived: each run that measures a repository's
coverage appends one point - repository, run time, statements, branches,
functions, lines - to coverage-history.json here, and the page is generated
from that file. The history starts on the day this was written; nothing before
it can be recovered from artifacts that no longer exist.

The file keeps two facts the page does not print, because Irvan asked for the
sentences to go (app chat 2026-12-27 00:06 and 00:07): when the history starts,
and which repositories have no coverage gate at all. They stay in the file so
they can come back if he asks; the page names neither.

The page still keeps one thing honest: a gap in the record is a gap, because a
run that recorded nothing leaves a break in the line rather than a straight
segment through it.

    python3 tools/coverage_history.py --collect        # append this run's points
    python3 tools/coverage_history.py --render site/coverage.html
"""
import argparse
import concurrent.futures
import base64
import datetime
import io
import json
import time
import math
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
def _pct(covered, total):
    """A percentage floored to two decimals, never rounded up to 100.

    round() is what made 123729 of 123732 print as 100.0. The gate reads the
    counts and was always right; this is only the figure a reader sees, and a
    short count must never look complete.
    """
    if covered is None or not total:
        return None
    if covered >= total:
        return 100.0
    return math.floor(10000.0 * covered / total) / 100.0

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
        out[kind] = _pct(covered, total)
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
        return _pct(hit, total)
    return {"statements": pct(out.get("lines_hit"), out.get("lines")),
            "branches": pct(out.get("branches_hit"), out.get("branches")),
            "functions": pct(out.get("functions_hit"), out.get("functions")),
            "lines": pct(out.get("lines_hit"), out.get("lines"))}


def parse_istanbul(doc):
    """The totals from an istanbul coverage-summary.json."""
    total = (doc or {}).get("total") or {}
    def pct(key):
        v = (total.get(key) or {}).get("pct")
        return math.floor(float(v) * 100) / 100.0 if isinstance(v, (int, float)) else None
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
def _sparkline(points, width=120, height=36):
    """A repository's own record, drawn in place: no axes, no ticks, shape only.

    Irvan, app chat 2026-12-26 20:56: an inline sparkline per row, the classic kind -
    no axes, no gridlines, no tick labels, just the shape, with the last point marked so
    the eye finds where the record ended. The columns beside it carry the exact figures,
    which is the point of a sparkline.

    Inline SVG rather than jQuery or a sparkline plugin: the page is static and generated
    by this script, and twenty lines of polyline beats a dependency for one small graphic.
    """
    if not points:
        return ""
    values = [p["lines"] for p in points if p.get("lines") is not None]
    if not values:
        return ""
    lo, hi = min(values), max(values)
    # A series whose points are all the same has no shape to scale: it is drawn at its true
    # place on a 0 to 100 scale, so a repository that has been at 100 sits at the top of its
    # row and one that has been at 0 sits at the bottom. Scaling such a series to its own
    # range would put a flat 100 line at the bottom, which reads as a bad score (Irvan, app
    # chat 2026-12-26 22:58: the sparklines all looked flat). Nothing is smoothed: a flat
    # series still draws flat, it just draws where it belongs.
    flat = hi == lo
    span = (hi - lo) or 100.0
    times = [datetime.datetime.fromisoformat(p["run_at"].replace("Z", "+00:00")) for p in points]
    t0, t1 = times[0], times[-1]
    tspan = (t1 - t0).total_seconds() or 1.0

    def xy(i, p):
        x = 2 + (width - 4) * ((times[i] - t0).total_seconds() / tspan if tspan else 0)
        if flat:
            y = height - 2 - (height - 4) * (min(100.0, max(0.0, p.get("lines"))) / 100.0)
        else:
            y = height - 2 - (height - 4) * ((p.get("lines") - lo) / span)
        return (round(x, 1), round(y, 1))

    segments, current = [], []
    for i, p in enumerate(points):
        if i and (times[i] - times[i - 1]) > GAP:
            # A gap is a stretch where this repository recorded nothing: the line stops
            # and starts again rather than running straight through it.
            segments.append(current)
            current = []
        if p.get("lines") is None:
            segments.append(current)
            current = []
            continue
        current.append(xy(i, p))
    segments.append(current)
    # A faint track behind every sparkline, the full height of the box, so a short fill reads as
    # a short fill rather than as nothing (Irvan, app chat 2026-12-27 00:03).
    drawn = ['<rect x="1" y="1" width="%d" height="%d" fill="currentColor" fill-opacity="0.07"/>'
             % (width - 2, height - 2)]
    base = height - 2
    for seg in segments:
        if len(seg) > 1:
            # The area under the line is filled so the height reads at a glance, not only the
            # shape: a flat 100% is then a tall block with a line on top rather than a mark
            # floating in an empty box (Irvan, app chat 2026-12-26 23:01).
            area = list(seg) + [(seg[-1][0], base), (seg[0][0], base)]
            drawn.append('<polygon points="%s" fill="currentColor" fill-opacity="0.18" stroke="none"/>'
                         % " ".join("%s,%s" % (x, y) for x, y in area))
            drawn.append('<polyline fill="none" stroke="currentColor" stroke-width="1.6" points="%s"/>'
                         % " ".join("%s,%s" % (x, y) for x, y in seg))
        elif seg:
            # One recorded point is drawn across the width as if it were two points at the same
            # value, so its height can be read instead of it being a dot (Irvan, app chat
            # 2026-12-27 00:04). The value does not move; only the width changes.
            x, y = seg[0]
            drawn.append('<polygon points="2,{0} {1},{0} {1},{2} 2,{2}" fill="currentColor" '
                         'fill-opacity="0.18" stroke="none"/>'
                         .format(y, width - 2, base))
            drawn.append('<line x1="2" y1="%s" x2="%s" y2="%s" stroke="currentColor" '
                         'stroke-width="1.6"/>' % (y, width - 2, y))
            drawn.append('<circle cx="2" cy="%s" r="1.7" fill="currentColor"/>' % y)
    last = [xy(i, p) for i, p in enumerate(points) if p.get("lines") is not None]
    if last:
        drawn.append('<circle cx="%s" cy="%s" r="2.4" fill="currentColor"/>' % last[-1])
    return ('<svg class="spark" viewBox="0 0 %d %d" width="%d" height="%d" role="img" '
            'aria-label="this repository\'s lines covered over time, last point marked">%s</svg>'
            % (width, height, width, height, "".join(drawn)))


MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
          "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _chart_size():
    """The image's size attributes, taken from the chart that draws it.

    The chart got taller on 2026-12-27 (Irvan, app chat 09:30: "taller chart"), and the page
    reserved the old box until the picture loaded because the numbers were written in twice.
    An empty string when the chart cannot be read, so the page still renders: the browser then
    takes the size from the image itself.
    """
    try:
        import importlib.util
        import os
        here = os.path.dirname(os.path.abspath(__file__))
        spec = importlib.util.spec_from_file_location(
            "coverage_bubbles_size", os.path.join(here, "coverage_bubbles.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return 'width="%d" height="%d" ' % (module.W, module.H)
    except Exception:
        return ""


def newest_point(points):
    """The newest recorded point's time, as it reads on the page.

    "26 Dec 16:38 WIB": a number that moves says since when (Irvan, app chat 2026-12-27 00:11).
    WIB is UTC+7 with no daylight saving, so the offset is fixed rather than looked up.
    """
    stamps = [p["run_at"] for p in points if p.get("run_at")]
    if not stamps:
        return ""
    when = _parse_stamp(max(stamps))
    if when is None:
        return ""
    when = when.astimezone(datetime.timezone(datetime.timedelta(hours=7)))
    return "%d %s %02d:%02d WIB" % (when.day, MONTHS[when.month - 1], when.hour, when.minute)


def newest_point_iso(points):
    """The newest recorded point's time as an ISO stamp, for the reader's own clock.

    The page carries an absolute stamp because "5 minutes ago" is not a fact once the page is
    cached or forwarded (Irvan, 2026-12-27 18:03). That still leaves the reader to do the
    arithmetic, and a page that stopped rebuilding looks current. So the absolute stamp stays
    and the age is computed in the browser from this stamp against the clock at the moment it is
    read, with the same 90-minute limit the build enforces. Nothing here is a build-time age.
    """
    stamps = [p["run_at"] for p in points if p.get("run_at")]
    return max(stamps) if stamps else ""


def collected_iso(history):
    """When the aggregate last collected the repositories' records, as an ISO stamp.

    This is the moment the reader's question is about - is this page current - and it is not
    the same as the newest point's time: the points arrive when each repository's own coverage
    run happens, roughly daily, while the collection runs hourly and usually finds nothing new
    (main, 29 December 2026). The age is measured from this one, and red is kept for this one
    going stale; the newest point keeps its own stamp and no age at all.
    """
    value = (history or {}).get("aggregated_at")
    return value if isinstance(value, str) and value.strip() else ""


def judged_counts(report_path):
    """How many checks this build's audit judged, and how many it did not.

    A run that stopped reading at its budget floor, or whose reads were refused, leaves
    rows saying SKIP rather than a verdict. Those are not passes and must not read as a
    clean page: the count goes on the page so a run that judged 60 of 93 says so.
    """
    try:
        with open(report_path, encoding="utf-8") as f:
            rows = json.load(f)
    except Exception:
        return None
    if not isinstance(rows, list):
        return None
    counts = {}
    for row in rows:
        sev = (row or {}).get("severity")
        counts[sev] = counts.get(sev, 0) + 1
    counts["total"] = len(rows)
    return counts


def judged_note(counts):
    """The sentence the page carries about checks that were not judged, or ""."""
    if not counts:
        return ""
    not_judged = (counts.get("SKIP") or 0) + (counts.get("REVIEW") or 0)
    if not not_judged:
        return ""
    total = counts.get("total") or 0
    return ("%d of %d checks were not judged in the build behind this page (%d skip, %d review): "
            "the audit stopped reading before it could ask, so those checks were not run rather "
            "than passed." % (not_judged, total, counts.get("SKIP") or 0, counts.get("REVIEW") or 0))


def scheduled_line(run):
    """The last scheduled check, as one line: when it started, how it ended, and a link.

    A red scheduled run used to be visible only in the Actions tab, and a run that died before
    the audit left no mark anywhere at all (Irvan, app chat 2026-12-28 09:35). The page says it
    in the same voice as the other stamps, and says nothing when it has not been read.
    """
    if not run or not run.get("created_at"):
        return ""
    started = build_stamp(run["created_at"])
    conclusion = run.get("conclusion") or run.get("status") or "no conclusion"
    number = run.get("id")
    link = run.get("html_url") or ""
    # What this is, said in the line itself. It read "last scheduled check: started 14 Dec 2026
    # 23:58 WIB" beside "newest point recorded 28 Dec 15:11 WIB", two dates that disagree on one
    # screen because they answer different questions: this one is the weekly consistency check's
    # own scheduled run, and the points come from each repository's own runs (Irvan, 28 December
    # 2026 16:24).
    lead = ("weekly consistency check, last run on its own schedule: started %s, %s"
            % (started, conclusion))
    tail = " The coverage points below come from each repository's own runs, not from this check."
    if number and link:
        return ('%s - <a href="%s">run %s</a>.%s'
                % (lead, link, number, tail))
    return "%s.%s" % (lead, tail)


def build_stamp(generated_at=None):
    """When this page was built, as it reads at the top of the page.

    "27 Dec 2026 18:05 WIB": the date and the time, in the timezone he reads the page in, with
    the label, because a bare date cannot say whether a fix has deployed and "5 minutes ago"
    is not a fact once the page is cached or forwarded (Irvan, 2026-12-27 18:03).
    WIB is UTC+7 with no daylight saving, so the offset is fixed rather than looked up.
    """
    when = None
    if isinstance(generated_at, datetime.datetime):
        when = generated_at
    elif isinstance(generated_at, str):
        for fmt in ("%Y-%m-%d %H:%M UTC", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S"):
            try:
                when = datetime.datetime.strptime(generated_at, fmt)
                break
            except ValueError:
                continue
    if when is None:
        when = datetime.datetime.now(datetime.timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    when = when.astimezone(datetime.timezone(datetime.timedelta(hours=7)))
    return "%d %s %d %02d:%02d WIB" % (when.day, MONTHS[when.month - 1], when.year,
                                       when.hour, when.minute)


def _parse_stamp(stamp):
    try:
        return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def data_age_phrase(history, generated_at=None):
    """How old the collected data is at the moment this page was built, in words.

    The page already carries a live age computed in the browser, but that needs a script to run
    and it sits on the collection line further down. Main, 30 December 2026: the age belongs where
    a reader sees it, because "this data is 20 hours old" is a fact they can weigh and a red dot at
    ninety minutes is one they learn to dismiss. So the top line says it in words, at build time,
    and the browser line keeps it true after the page is cached.
    """
    collected = _parse_stamp(history.get("aggregated_at") or "")
    if collected is None:
        return ""
    if isinstance(generated_at, datetime.datetime):
        when = generated_at
    elif isinstance(generated_at, str):
        when = _parse_stamp(generated_at) or None
        if when is None:
            try:
                when = datetime.datetime.strptime(generated_at, "%Y-%m-%d %H:%M UTC").replace(
                    tzinfo=datetime.timezone.utc)
            except ValueError:
                when = None
    else:
        when = None
    if when is None:
        when = datetime.datetime.now(datetime.timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    minutes = int((when - collected).total_seconds() // 60)
    if minutes < 0:
        return ""
    if minutes < 1:
        return "under a minute"
    if minutes < 60:
        return "%d minute%s" % (minutes, "" if minutes == 1 else "s")
    hours = minutes / 60.0
    return "%.1f hours" % hours


AGGREGATE_MAX_AGE_HOURS = 2


def aggregate_age_hours(history, now=None):
    """How old the aggregate's own recorded moment is, or None when it has none."""
    value = (history or {}).get("aggregated_at")
    try:
        when = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return (now - when).total_seconds() / 3600.0


def _probe_stamp(value):
    """The moment the gate answers were recorded, in the page's own words."""
    try:
        when = datetime.datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc) + datetime.timedelta(hours=7)
    except (TypeError, ValueError):
        return value
    return "%d %s %d %02d:%02d WIB" % (when.day, MONTHS[when.month - 1], when.year,
                                       when.hour, when.minute)


def render(history, generated_at=None, judged=None, scheduled=None, registry=None):
    points = history.get("points", [])
    by_repo = {}
    for p in points:
        by_repo.setdefault(p["repo"], []).append(p)
    for rows in by_repo.values():
        rows.sort(key=lambda p: p["run_at"])
    latest = {repo: [p for p in rows if p.get("lines") is not None][-1]
              for repo, rows in by_repo.items() if any(p.get("lines") is not None for p in rows)}
    # The count comes from the gate answer, not from the repositories that happen to write a
    # point: a gated repository with no point yet is still gated (Irvan, 2026-12-26 21:26). The
    # answer is the probe's, recorded by the collect pass that ran with --check-gates; the
    # hand-written list is only what the page falls back to where the probe could not read a
    # repository, and the page says which those are.
    measured = history.get("gated") or {}
    gate_unread = sorted(history.get("gate_unread") or [])
    stale = set(history.get("gate_stale") or [])
    # Every repository the probe answered is a row and a denominator, gated or not: the page is a
    # list of what he owns, not of the ones that happen to have a gate (Irvan, 2026-12-27 14:05).
    # A repository the probe could not read keeps its row and says unknown; it is not counted in
    # the total, because no answer is not an answer.
    every = sorted(measured)
    # The probe answers only what it was asked about: a repository registered after the last probe
    # has no answer at all, and a missing row reads as a repository that does not exist
    # (Irvan, 2026-12-27 19:28). It gets a row that says so, and it stays out of the total.
    unasked = sorted(n for n in (history.get("gate_unasked") or []) if n not in measured)
    gated = sorted(n for n, ok in measured.items() if ok)
    at_hundred = sorted(r for r in gated if r in latest and latest[r]["lines"] >= 100)
    # A repository whose file could not be read is named, never dropped: a
    # silent skip on this page reads as a clean line (Irvan, 2026-12-26).
    unread = sorted(history.get("unread", []))
    pending = sorted(r for r in gated if r not in latest)
    has_tests = history.get("has_tests") or {}
    ungated = sorted(n for n, ok in measured.items() if not ok)
    ungated_with_tests = sorted(r for r in ungated if has_tests.get(r))
    reasons = history.get("pending_reasons") or {}
    series = {}
    for p in points:
        if p.get("lines") is not None:
            series[p["repo"]] = series.get(p["repo"], 0) + 1
    longest_series = max(list(series.values()) or [0])

    def why_clause(repo):
        entry = reasons.get(repo) or {}
        kind = entry.get("reason")
        if kind == "gate red":
            figure = entry.get("figure")
            return "gate red at %s" % figure if figure else "gate red, figure not in its log"
        if kind == "never run":
            return "never run" + (" (dispatch only)" if "dispatch" in (entry.get("detail") or "") else "")
        if kind == "no writer":
            return "no writer"
        # No reason worth a cell: the row's lines column already says it has no point, so this
        # stays empty instead of repeating it in different words.
        return ""
    # The chart draws at most four languages per repository, so the full list lives here, under
    # the name, where a reader who wants the detail goes (Irvan, app chat 2026-12-28 09:00).
    def _language_line(repo, hist):
        bytes_by = ((hist.get("languages") or {}).get(repo) or {}).get("bytes") or {}
        parts = sorted(((n, v) for n, v in bytes_by.items() if v > 0), key=lambda kv: -kv[1])
        if not parts:
            return ""
        total = sum(v for _n, v in parts)
        shown = ["%s %d%%" % (n, int(100.0 * v / total)) for n, v in parts[:4]]
        rest = len(parts) - len(shown)
        if rest > 0:
            shown.append("+%d more" % rest)
        return '<span class="langs">%s</span>' % " \u00b7 ".join(shown)
    # The commit count comes from the same read the bubble chart writes; the rank stays in the
    # chart. Two columns of the table carried nothing a reader could use - the rank and the point
    # count - so they are gone rather than hidden (Irvan, 2026-12-27 19:11).
    activity_cache = history.get("activity") or {}
    no_activity = sorted(r for r in gated if not isinstance(
        (activity_cache.get(r) or {}).get("commits"), int))
    # The page's own build time, not the newest point's: the two answer different questions, and
    # the one at the top is when this page updated (Irvan, 2026-12-27 18:03).
    # One alphabetical list of every repository, with its state in the Latest column: the page's
    # rule, not one build's (Irvan, 28 December 2026 16:25).
    listed = sorted(set(every) | set(unasked) | {n for n in gate_unread if n not in measured})
    # One count over every repository the page lists, private ones included and indistinguishable
    # (Irvan, 28 December 2026 17:02: counted like the rest, no separate sentence, no separate
    # grouping, nothing on the page saying which are private). A name GitHub no longer answers to
    # itself is not a second repository, and the gate lists may not carry one (28 December 2026
    # 16:58: sapi is ajuk's old name), so the row set is the registry's names plus the measured
    # history, with no flag deciding who is on it.
    # The registry is the set. A name the history still carries and the registry no longer has is
    # a name nothing answers to: sapi, ajuk's old name, kept a second row on the page until it was
    # found (28 December 2026 16:58). The history keeps its points; the page lists the registry.
    if registry is not None:
        registered = {e.get("repo") for e in registry}
        listed = [r for r in listed if r in registered]
    counted = listed
    hundred_counted = [r for r in at_hundred if r in counted]
    gate_counted = [r for r in gated if r in counted]
    stamp = build_stamp(generated_at)
    # These breaks are HTML markup, not characters in the repository names. Copying
    # either link's text therefore keeps the repository name byte-for-byte intact.
    repo_labels = {
        "hackathonmerdeka.id": "hackathon<wbr>merdeka.id",
        "irvan-putra.github.io": "irvan-putra.<wbr>github.io",
    }
    rows = []
    # One alphabetical list of every repository, with its state in the Latest column. It used to
    # be the probed ones in alphabetical order and then a second block of "not yet checked" rows
    # at the end, so a repository registered since the last probe was findable only by scrolling
    # past the end of the list: ambang sat at row 90 while Irvan looked for it among the A's
    # (28 December 2026 16:25). The rule is the page's, not today's fix: alphabetical, one list,
    # every repository in it, and a state in the column that carries state. A later grouping may
    # not move a row out of alphabetical order - tests/test_patuh.py fails if it does.
    for repo in listed:
        p = latest.get(repo)
        entry = (history.get("activity") or {}).get(repo) or {}
        commits = entry.get("commits")
        # Six cells for six columns: the rank and the point count used to share one cell, so
        # the header promised a column the rows did not have (found 2026-12-27 00:10, on the
        # served page). The rank is the one the chart drew; a repository with no rank says so.
        def latest_cell(repo, p):
            """The Latest cell: a figure, or what stands where the figure would be."""
            if p is None:
                if repo in unasked:
                    return '<span class="muted">not yet checked</span>'
                if repo in gate_unread:
                    return '<span class="muted">unknown: the probe could not read it</span>'
                if repo in ungated:
                    # No gate is a finding, not a blank: the row says so rather than leaving the
                    # reader to wonder whether the figure is missing or the gate is.
                    return '<span class="muted">no coverage gate</span>'
                if repo in pending and why_clause(repo):
                    return '<span class="muted">%s</span>' % why_clause(repo)
                # One phrase per row: the state lives here, in the column that carries it, and the
                # sparkline cell stays empty rather than saying "nothing" a second time
                # (Irvan, 2026-12-27 19:15).
                return '<span class="muted">no point recorded</span>'
            if repo in stale:
                # The read failed this run, so the figure is the last one recorded. Say so in the
                # cell rather than letting the page look fresher than it is (Irvan, 2026-12-27 14:34).
                if p.get("lines") is not None:
                    return '%s%% <span class="muted">last recorded; this run could not read it</span>' % p["lines"]
                return '<span class="muted">last recorded; this run could not read it</span>'
            if not p.get("lines_total"):
                # A percentage of nothing is not a measurement: a point with no measurable lines
                # must not read as zero (Irvan, app chat 2026-12-27 00:42).
                return '<span class="muted">no lines measured</span>'
            # The judged figure is the headline and the raw one sits beside it, labelled: the
            # gate judges 100 of the code it judges, while a point that carries branches the
            # repository says no run can take still counts them (main, 2026-12-29 20:28). A
            # trend of the judged set says whether the code is getting worse; the raw line says
            # whether it is getting bigger.
            excluded = p.get("excluded") or 0
            raw = p.get("branches")
            if excluded and raw is not None and raw < 100:
                return (
                    '%s%% <span class="muted">judged; raw %s%% on branches, '
                    "%d excluded by construction</span>" % (p["lines"], raw, excluded)
                )
            return "%s%%" % p["lines"]

        rows.append(
            '<tr role="row"><th scope="row" role="rowheader">'
            '<a href="https://github.com/irvan-putra/%s">%s</a>%s</th>'
            '<td role="cell" class="spark-cell" data-label="Lines over time">%s</td>'
            '<td role="cell" class="num" data-label="Latest">%s</td>'
            '<td role="cell" class="num" data-label="Commits (30d)">%s</td></tr>'
            % (repo, repo_labels.get(repo, repo), _language_line(repo, history),
               _sparkline(by_repo.get(repo, [])),
               latest_cell(repo, p),
               ("%d%s" % (commits, "+" if entry.get("capped") else ""))
               if isinstance(commits, int) else "unread"))
    html = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Coverage over time</title>
<style>
 body { font: 15px/1.5 system-ui, sans-serif; margin: 0; padding: 24px; color: #111; background: #fff; }
 h1 { font-size: 1.3rem; margin: 0 0 4px; }
 /* The build time, top right. It sits on the title's line when the two fit, and drops to its
    own line right aligned when they do not, which is what happens at 411px. */
 /* The updated line is the page's one fixed point: it stays at the top of the window while the
    table runs under it, with a solid background so nothing shows through and a hairline where it
    ends. --topline-h is its height, and the table's own sticky head starts below that, so the two
    never sit on each other (Irvan, 28 December 2026 16:24 and 17:00: the line was scrolling away
    with the title because it lived in an ordinary flex row). */
 :root { --topline-h: 41px; }
 .top { position: sticky; top: 0; z-index: 5; background: #fff;
        display: flex; flex-wrap: wrap; align-items: baseline; column-gap: 12px;
        min-height: var(--topline-h); box-sizing: border-box;
        padding: 4px 0 5px; margin: -4px 0 6px; box-shadow: 0 1px 0 #e5e5e5; }
 .top h1 { margin: 0; }
 .updated { color: #666; font-size: .85rem; margin: 0 0 0 auto; white-space: nowrap; }
 p.lead { margin: 0 0 18px; font-size: 1.05rem; }
 table { border-collapse: collapse; width: 100%%; max-width: 780px; }
 th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid #e5e5e5; font-weight: 400;
          white-space: nowrap; }
 thead th { position: sticky; top: var(--topline-h); background: #fff; z-index: 3;
            box-shadow: 0 -1px 0 #fff; }
 /* No overflow container: the table is capped at the same width as this box, so it never needs
    to scroll sideways here, and an overflow box would make the sticky head stick to the box
    instead of the window. The phone rule below keeps its own overflow. */
 .table-scroll { max-width: 780px; }
 td.num { text-align: right; font-variant-numeric: tabular-nums; }
 .spark { color: #0a6; display: block; }
 .spark-cell { width: 128px; }
 .muted { color: #777; font-size: .85rem; }
 /* The repository's languages, under its name: the chart draws four and sums the rest, so the
    list a reader may want is here rather than in a pie too small to hold it. */
 .langs { display: block; color: #777; font-size: .78rem; line-height: 1.3; max-width: 18ch;
          white-space: normal; }
 .bubbles { margin: 6px 0 10px; }
 .bubbles img { display: block; max-width: 100%%; height: auto; }
 /* What the chart's shapes are, one short item each, no sentence around them
    (Irvan, app chat 2026-12-27 00:08). */
 ul.key { display: flex; flex-wrap: wrap; gap: 2px 16px; margin: 0 0 14px; padding: 0;
          list-style: none; font-size: .85rem; color: #555; }
 ul.key li { display: flex; align-items: center; gap: 4px; white-space: nowrap; }
 ul.key li svg { display: block; flex: none; }

 .note { color: #555; font-size: .9rem; margin-top: 20px; max-width: 780px; }
 /* Where the chart's colours come from: a reference under the chart, not a paragraph about it
    (Irvan, app chat 2026-12-28 10:08). */
 .credit { color: #777; font-size: .78rem; margin: 0 0 14px; max-width: 780px; }
 .credit a { color: inherit; }
 /* When the newest point was recorded, right under the headline: a count that moves says
    since when (Irvan, app chat 2026-12-27 00:11). */
 .stamp { color: #666; font-size: .85rem; margin: -12px 0 16px; }
 /* The age of the newest point, read against the reader's clock rather than baked in at build
    time: a stale page has to say it is stale, not wait to be rebuilt to admit it. Red only when
    the numbers are genuinely out of date (26 hours, the cadence the schedules here actually
    deliver); waiting for the next run is ordinary colour, because it is ordinary. */
 .age { color: #666; }
 .age.stale { color: #a11212; font-weight: 600; }
 code { background: #f2f2f2; padding: 0 3px; border-radius: 3px; }
 /* A phone keeps the table a table: it gets denser rather than turning into a list. The type
    drops a size, the padding tightens, the header labels are short enough not to be the widest
    thing in the row, and the sparkline takes what is left instead of a fixed width, so the four
    columns fit 411px with no scroll anywhere (Irvan, 2026-12-27 19:31: "noooo that is bad, i
    don't want stacking"). */
 @media (max-width: 520px) {
   body { padding: 12px; }
   .table-scroll { max-width: none; overflow-x: visible; }
   table { max-width: none; }
   th, td { padding: 3px 4px; font-size: .78rem; }
   thead th { white-space: normal; line-height: 1.15; }
   /* Measured, not guessed: at 411 and at 360 the title and the updated line take two rows and
      the block is 58.6px tall, so the table's head sticks at 59 and not at the desktop 41. The
      first values (30 and 34) were too short and the head overlapped the line by 10px on a wide
      window and 25px on a phone (28 December 2026 17:08). */
   :root { --topline-h: 59px; }
   .top { padding: 3px 0 4px; }
   .spark-cell { width: auto; }
   .spark { width: 100%%; max-width: 92px; height: auto; }
 }
</style></head><body>
<div class="top"><h1>Coverage over time</h1><p class="updated">updated %(stamp)s%(data_age)s</p></div>
%(bubbles)s
%(credit)s
<p class="lead"><strong>%(hundred)d of %(total)d</strong> repositories are at 100%% lines.
%(with_gate)d of the %(total)d have a coverage gate.</p>
<p class="stamp">%(newest)s</p>
%(scheduled)s
<p class="stamp">%(probe)s</p>
<p class="stamp">%(aggregated)s%(collected_age)s</p>
<div class="table-scroll">
<table role="table">
<thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">Repository</th><th scope="col" role="columnheader">Lines over time</th><th scope="col" role="columnheader">Latest</th><th scope="col" role="columnheader">Commits</th></tr></thead>
<tbody>
%(rows)s
</tbody></table>
</div>
<p class="note">%(activity)s</p>
<p class="note">%(tests_nogate)s</p>
<p class="note">Commits are the count in the last 30 days.</p>
<p class="note">%(onepage)s</p>
<p class="note">%(disagree)s</p>
<p class="note">%(judged)s</p>
<p class="note">%(gatefallback)s</p>
<p class="note">Built %(stamp)s from <code>coverage-history.json</code>.</p>
<script>
/* How old the newest point is now, not when this page was built. A build-time "5 minutes ago"
   is wrong the moment the page is cached or forwarded, which is why the absolute stamp above
   stays; this reads that stamp against the reader's clock, so the page cannot read as current
   when nobody has rebuilt it.
   The age is measured from the collection, not from the newest point: the points arrive on each
   repository's own daily run, so a newest-point age would read "waiting" nearly always and would
   not answer whether the page is current (main, 29 December 2026).
   Two thresholds, and they are not the same thing (main, 29 December 2026). Ninety minutes is
   the internal alarm: it lives in the workflow, where a stale build fails and the aggregate is
   dispatched. Past it the page says plainly that it is waiting for the next run, in the ordinary
   colour, because a visitor has not been let down by an hour-old figure.
   Red was six hours until 30 December 2026, then eight, and now twenty-six (main, 30 December
   2026). Eight was still an ideal: a survey of every schedule in the account that night found that
   no hourly cron here fires hourly - patuh's own discover cron has a median gap of 24.1 hours and
   a maximum of 33.7 - while daily crons are honoured about daily. A red at eight hours on a daily
   cadence only teaches people to ignore red, so red is set past what the account can deliver: 26
   hours, daily plus slack. */
(function () {
  var el = document.querySelector('.age');
  if (!el) return;
  var then = Date.parse(el.getAttribute('data-point') || '');
  if (isNaN(then)) return;
  var waiting = parseInt(el.getAttribute('data-limit'), 10) || 90;
  var out_of_date = parseInt(el.getAttribute('data-stale'), 10) || 1560;
  var minutes = Math.floor((Date.now() - then) / 60000);
  var age = minutes < 1 ? 'under a minute'
          : minutes < 60 ? minutes + (minutes === 1 ? ' minute' : ' minutes')
          : (minutes / 60).toFixed(1) + ' hours';
  if (minutes > out_of_date) {
    el.textContent = ' (' + age + ' ago - out of date: nothing has been collected since)';
    el.className = 'age stale';
  } else if (minutes > waiting) {
    el.textContent = ' (' + age + ' ago - the next collection has not run yet)';
  } else {
    el.textContent = ' (' + age + ' ago)';
  }
})();
</script>
</body></html>
""" % {"hundred": len(hundred_counted), "total": len(counted),
       "with_gate": len(gate_counted),
       "rows": "\n".join(rows) or
       '<tr role="row"><td role="cell" colspan="4">no measurement recorded yet</td></tr>',
       "stamp": stamp,
       "data_age": (" - its coverage data is %s old" % data_age_phrase(history, generated_at))
                   if data_age_phrase(history, generated_at) else "",
       "newest": ("newest point across all repositories recorded %s"
                  % newest_point(points)) if points else "",
       "collected_age": ('<span class="age" data-point="%s" data-limit="90" data-stale="1560"></span>'
                         % collected_iso(history)) if collected_iso(history) else "",
       "scheduled": ('<p class="stamp">%s</p>' % scheduled_line(scheduled)) if scheduled else "",
       "aggregated": ("collected from the repositories %s"
                      % _probe_stamp(history.get("aggregated_at")))
                     if history.get("aggregated_at") else "",
       "probe": ("the gate answers this table lists were recorded %s"
                 % _probe_stamp(history.get("gate_probe_on"))) if history.get("gate_probe_on") else "",
       "bubbles": ('<figure class="bubbles"><img src="coverage-bubbles.gif" '
                   'alt="coverage against activity, one bubble per repository, animated over the '
                   'recorded samples" %(size)s'
                   'onerror="this.src=%(q)scoverage-bubbles.png%(q)s">'
                   '</figure>' % {"q": "'", "size": _chart_size()}),
       "credit": ('<p class="credit">Colours: <a href="https://vanipy.com/kaji/colour-palettes/">'
                  "Paul Tol's muted qualitative scheme</a>, from Colour Schemes, "
                  "SRON/EPS/TN/09-002, nine of the ten colours, chosen so the closest pair is as "
                  "far apart as the measurements allow across normal vision and the three "
                  "colour-blindnesses.</p>"),
       "tests_nogate": ("Tests but no coverage gate, which is a different finding: %s." %
                        ", ".join(ungated_with_tests)) if ungated_with_tests else "",
       "gatefallback": "",
       "judged": judged_note(judged),
       "onepage": ("The chart is a single picture, not an animation: no repository has recorded "
                   "a second point yet, so there is no trend to walk. The animation starts when "
                   "a repository records its second point.")
                  if longest_series < 2 else "",
       "disagree": "",
       "activity": ("Its commit count could not be read, so it has no rank on the chart and says "
                    "unread here: %s." % ", ".join(no_activity)) if no_activity else ""}
    # An empty note is a blank paragraph in the page: drop it rather than ship it.
    return re.sub(r'\n<p class="(?:note|stamp)">\s*</p>', "", html)


# ------------------------------------------------------------------ collect
class RetryBudgetSpent(Exception):
    """This build has spent the waiting it allows itself on one upstream outage."""


class RateLimited(Exception):
    """GitHub's hourly budget is spent and the window is too far off to sit on."""


# The reads are public files, so an outage is GitHub's, not the repository's: a bounded
# number of tries, each waiting longer than the last, and a ceiling on what the whole build
# will spend waiting so a broken upstream fails in minutes rather than at the job timeout.
RETRY_ATTEMPTS = 3      # the read, then two more
RETRY_PAUSE = 2.0       # seconds; doubled each try, so 2 then 4
RETRY_BUDGET = 240.0    # seconds of waiting for the whole build
RATE_LIMIT_WAIT = 120.0  # the longest shared wait for GitHub's window to reset
_retry_spent = [0.0]


def _retry_wait(seconds, what="a read"):
    """Wait, unless this build has already waited as long as it will."""
    if _retry_spent[0] + seconds > RETRY_BUDGET:
        raise RetryBudgetSpent(
            "%s: the build has already waited %d seconds on GitHub, and waiting %d more would "
            "pass its budget" % (what, int(_retry_spent[0]), int(seconds)))
    time.sleep(seconds)
    _retry_spent[0] += seconds


def _reset_after(headers):
    """Seconds until GitHub's hourly window resets, or None when it is not the budget.

    A refused read says which of the two it is in the headers: a spent budget answers 403
    (or 429) with nothing left in the window, and every other read in the build is about to
    be refused the same way, so the wait belongs to the build rather than to one file.
    """
    try:
        remaining = (headers or {}).get("x-ratelimit-remaining")
        if remaining is None or int(remaining) > 0:
            return None
        reset = int((headers or {}).get("x-ratelimit-reset") or 0)
    except (TypeError, ValueError):
        return None
    if not reset:
        return None
    return max(0.0, reset - time.time())


def _read_public(url, token=None, attempts=RETRY_ATTEMPTS, pause=RETRY_PAUSE):
    """A public file. The token is optional and only buys rate-limit headroom:
    the files are public, so the page builds with no credential at all.

    A 5xx here is GitHub being briefly unavailable, not a repository that has no file. On
    2026-12-27 a build read 89 files, got HTTP 503 on 42 of them, and stopped the publish
    because it could not count the set; the same reads succeed a moment later. So a 5xx, a
    429 or a connection that never answered is retried with a doubling pause before it is
    believed, and the waits are counted against one budget for the build. A 404 is not
    retried: that one is an answer. A spent rate limit is not a per-file failure either: the
    build waits once for the window if it is close, and says so if it is not.
    """
    headers = {"User-Agent": "patuh-coverage", "Accept": "application/vnd.github.raw"}
    if token:
        headers["Authorization"] = "Bearer " + token
    last = None
    for attempt in range(attempts):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            reset_in = _reset_after(e.headers)
            if reset_in is not None:
                if reset_in > RATE_LIMIT_WAIT:
                    raise RateLimited(
                        "%s: GitHub's hourly budget is spent and does not reset for another "
                        "%d seconds" % (url, int(reset_in)))
                _retry_wait(reset_in, url)
                continue
            if e.code < 500 and e.code != 429:
                raise
            if attempt + 1 < attempts:
                _retry_wait(pause * (2 ** attempt), url)
        except urllib.error.URLError as e:
            last = e
            if attempt + 1 < attempts:
                _retry_wait(pause * (2 ** attempt), url)
    raise last


# A gate is something in the repository that exits non-zero when coverage is below its
# threshold. The threshold is not always a word in a workflow: it lives in .c8rc.json,
# package.json, a hand-written script, a gradle verification task, or a ratchet that fails
# when a file falls below its recorded count (Irvan's inventory, 2026-12-26 21:31: 45
# repositories, and a workflow-text detector misses eleven of them).
GATE_FILES = (".c8rc.json", ".c8rc", ".c8rc.yml", "package.json", "tools/check.sh",
              ".coveragerc", "pyproject.toml", "setup.cfg", ".nycrc", ".nycrc.json",
              "codecov.yml", ".codecov.yml", ".coveralls.yml")
# The gated repositories, with the mechanism that fails the build on short coverage. This is
# Irvan's inventory, read from each repository at head (2026-12-26 21:31): 45 repositories,
# each with the file and line that carries the exit. The probe below re-checks every entry on
# every build, and a disagreement is named on the page rather than silently changing the
# count: the list is the count, the probe is the check that the list stays true.
GATES = {
    # A ratchet: a file that falls below its recorded count fails the run.
    "bidik": "ratchet",
    # tools/coverage-gate.py: instructions, branches, functions and lines, all four at 100, with
    # no exclusions, no ignore lists and no baseline to sit on. Nineteen of these were recorded
    # as ratchets in the inventory of 2026-12-26 21:31 and corrected on 2026-12-27 by reading
    # each repository's gate: every one of them runs this script, and only bidik ratchets.
    "cabang": "tools/coverage-gate.py", "jin": "tools/coverage-gate.py",
    "jumpa": "tools/coverage-gate.py", "kokok": "tools/coverage-gate.py",
    "menit": "tools/coverage-gate.py", "onda": "tools/coverage-gate.py",
    "saku": "tools/coverage-gate.py", "sapa": "tools/coverage-gate.py",
    "simak": "tools/coverage-gate.py", "tengok": "tools/coverage-gate.py",
    "kapan": "tools/coverage-gate.py",
    "unggah": "tools/coverage-gate.py", "nada": "tools/coverage-gate.py",
    "sambung": "tools/coverage-gate.py", "sanggup": "tools/coverage-gate.py",
    "semestanya": "tools/coverage-gate.py", "tagih": "tools/coverage-gate.py",
    "tampung": "tools/coverage-gate.py",
    # ajuk runs the same script and was missing from this list, which is the count the page
    # publishes: a repository named here is gated even before its first point is read
    # (found 2026-12-28, reading every repository's gate).
    "ajuk": "tools/coverage-gate.py",
    # A threshold script that fails below 100.
    "bayang": "ci/check-coverage.py", "cacah": "ci/check-coverage.py",
    "suguh": "ci/check-coverage.py", "monoton": "ci/check-coverage.py",
    "pantau": "ci/check-coverage.py", "senyap": "scripts/check-coverage.py",
    "tembung": "ci/check-coverage.py", "unggun": "ci/check-coverage.py",
    # tools/check.sh with the threshold inside it.
    "daya": "tools/check.sh", "denyut": "tools/check.sh", "masak": "tools/check.sh",
    "tuju": "tools/check.sh", "tanah": "tools/check.sh (no unexecuted line)",
    "bendang": "tools/coverage_gate.py",
    # ci/coverage.sh: coverage.py --fail-under=100, or the Go equivalent. endus, patuh, sumo and
    # wanda were missing from this list while each one's ci/coverage.sh carried the exit
    # (found 2026-12-28).
    "endus": "ci/coverage.sh", "patuh": "ci/coverage.sh", "sumo": "ci/coverage.sh",
    "wanda": "ci/coverage.sh",
    # A browser-range gate: every range the run reported has to be covered, and a range the
    # browser cannot reach has to be listed with its proof. ambang was missing from this list and
    # read as never asked until the gate was read by hand; denting and munyuk run the same shape
    # (found 2026-12-28).
    "ambang": "tools/coverage-gate.mjs", "denting": "tools/browser-coverage-gate.py",
    "munyuk": "tools/browser-coverage-gate.py",
    # Node's own coverage thresholds, in the workflow that runs the tests.
    "naung": "node --test --test-coverage-* in .github/workflows/tests.yml",
    # c8, every counter at 100 in .c8rc.json.
    "dinding": ".c8rc.json", "fantasi": ".c8rc.json", "kenong": ".c8rc.json",
    "singkap": ".c8rc.json", "sahut": ".c8rc.json",
    # coverage.py --fail-under=100 in package.json.
    "himpun": "package.json", "kaji": "package.json",
    # Gradle JaCoCo verification, minimum 1.0 on line and branch.
    "tindak": "gradle jacoco verification", "tumbuh": "gradle jacoco verification",
    "cetakan": "gradle jacoco verification", "kemas": "tools/coverage-gate.py",
    # pangkas registers coverageGate/coverageVerify and tangkai registers coverageGate; both were
    # missing from this list (found 2026-12-28). tangkai also runs the browser-range gate.
    "pangkas": "gradle jacoco verification", "tangkai": "gradle jacoco verification",
}


def is_gated(history, name):
    """Whether a repository has a gate: the hand list, or the probe's last answer.

    The hand list above is the count the page publishes, and it has been incomplete for a day at
    a time - ambang gained its gate on 2026-12-28 and the list did not name it until every gate
    was read. A repository the probe has already answered is not gateless just because the list
    has not caught up, so both are asked.
    """
    return name in GATES or bool((history.get("gated") or {}).get(name))
# Which repositories carry tests is read from the tree, not remembered. A hand-written list of it
# was wrong within a day: four of the eight names in it had gained a gate by lunchtime on
# 2026-12-27, and the page kept publishing the list's answer as if it were a measurement.
_TEST_DIRS = ("test", "tests", "spec", "specs", "__tests__", "androidtest", "testdebug", "unittest")
_TEST_FILE = re.compile(
    r"(^test_.*\.py$|.*_test\.py$|.*\.test\.[cm]?[jt]s$|.*\.spec\.[cm]?[jt]s$|"
    r".*(?:Test|Tests)\.(?:java|kt)$)")


def tree_has_tests(tree):
    """Whether a repository carries tests, read from the paths it actually has."""
    for path in tree:
        parts = path.lower().split("/")
        if any(p in _TEST_DIRS for p in parts[:-1]):
            return True
        if _TEST_FILE.search(parts[-1]):
            return True
    return False
GATE_CACHE_DAYS = 7
_UNREAD = object()
# A command that runs one of these is a gate when the file it names is itself one.
_RUNS = re.compile(r"(?:bash|sh|python3?|node|npx|npm run|mise run|\$\{?\w+\}?)\s+([\w./-]+\.(?:sh|py|js|mjs|cjs|ts))")
_NPM = re.compile(r"npm run ([\w:.-]+)")
_MISE = re.compile(r"mise run ([\w:.-]+)")
_GROUP = re.compile(r"run_group\.js ([\w:.-]+)")
_GRADLE = re.compile(r"gradlew?\b[^\n]*")
_EXITS = re.compile(r"--fail-under|fail_under|fail-under-lines|\breturn 1\b|\bexit 1\b|sys\.exit|raise SystemExit|exit\(1\)|set -e")
# A gate compares a figure against something; a script that exits 1 because a file was missing
# from a page build is not a gate (found 2026-12-26 21:48: this page's own coverage_bubbles.py
# read as one).
_THRESHOLD = re.compile(r"--fail-under|fail_under|fail-under-lines|check-coverage|minimum|"
                        r"threshold|below|unexecuted|not covered|ratchet|short|"
                        # A Go script says it in plain words: sumo's ci/coverage.sh opens
                        # "Run the tests under coverage, and fail under 100%" and then fails
                        # from an awk that exits on any block no run reached (found 2026-12-27:
                        # it read as ungated with a 100% gate in the file).
                        r"fail under|under 100|below 100|every block|no test", re.I)
_RATCHET = "coverage-ratchet"
# Kotlin DSL: register<JacocoCoverageVerification>("name"); Groovy: register('name', JacocoCoverageVerification)
# The generic is often written fully qualified - pangkas has
# register<org.gradle.testing.jacoco.tasks.JacocoCoverageVerification>("coverageVerify") - so the
# package prefix is optional (found 2026-12-27: the unqualified form only, and pangkas read as
# ungated with a 100% verification in its build).
_VERIFY_TASK = re.compile(r"register<(?:[\w.]+\.)?JacocoCoverageVerification>\(\"([^\"]+)\"\)|"
                          r"register\(\s*['\"]([\w.-]+)['\"]\s*,\s*(?:[\w.]+\.)?JacocoCoverageVerification")
_COVER_NAME = re.compile(r"coverage|jacoco|lcov|(^|[-_.])cover|(^|[-_.])gate([-_.]|$)", re.I)
# A script that records a point is not a gate, however it names itself: it writes the number,
# it does not fail on it (tindak's coverage_point.py and this page's own collector both read
# as gates to a name-and-exit detector, found 2026-12-26 21:34).
_RECORDER = re.compile(r"point|record|history|appender|publish|bubble|chart|render|spark|collect", re.I)


def _read_raw(owner, name, path):
    """A file's text from raw.githubusercontent.com.

    The contents API counts against the token budget the audit beside this page also
    spends, and a gate probe reads up to forty files per repository; the raw host serves
    public files without that budget.
    """
    url = "https://raw.githubusercontent.com/%s/%s/main/%s" % (owner, name, path)
    try:
        return _read_public(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _reads_like_a_gate(text, base=""):
    """Does this script fail the build when coverage is short?

    Both halves are needed: an exit, and something it compares a coverage figure against.
    """
    if not isinstance(text, str):
        return False
    threshold = bool(_THRESHOLD.search(text)) or bool(re.search(r"gate|check-coverage", base, re.I))
    if not threshold:
        return False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("#", "//", "*")):
            continue
        if _EXITS.search(stripped):
            return True
    return False


def _config_says_gate(text, base):
    """A threshold kept in a config file rather than in a workflow."""
    if not isinstance(text, str):
        return False
    low = text.lower()
    if base in (".c8rc.json", ".c8rc", ".c8rc.yml", ".nycrc", ".nycrc.json"):
        return '"check-coverage"' in low and "true" in low
    if base == "package.json":
        return "--fail-under" in low or "fail_under" in low or "check-coverage" in low
    if base in (".coveragerc", "pyproject.toml", "setup.cfg"):
        return "fail_under" in low or "fail-under" in low
    return False


def _on_is_dispatch_only(text):
    """Does this workflow run only when someone dispatches it by hand?"""
    if not isinstance(text, str):
        return False
    m = re.search(r"^on:\s*(.*)$", text, re.M)
    if not m:
        return False
    inline = m.group(1).strip()
    if inline and not inline.startswith("#"):
        return "workflow_dispatch" in inline and "push" not in inline
    keys = []
    for line in text[m.end():].splitlines():
        if not line.strip():
            continue
        if not line.startswith((" ", "\t")):
            break
        mm = re.match(r"^\s+([\w-]+):", line)
        if mm:
            keys.append(mm.group(1))
    return "workflow_dispatch" in keys and "push" not in keys


def _tree_paths(get, owner, name):
    """Every file path in the repository, from one tree read."""
    tree = json.loads(get("%s/repos/%s/%s/git/trees/main?recursive=1" % (GH_API, owner, name)))
    return [e.get("path", "") for e in tree.get("tree", []) if e.get("type") == "blob"]


def _gradle_gate_tasks(body, verify):
    """The tasks in one Gradle build file that reach a coverage verification.

    A verification is often wrapped rather than run directly: pangkas registers coverageGate,
    which depends on coverageFigure and is finalised by coverageVerify, so a workflow that runs
    :app:coverageGate is running the gate even though the word verify never appears on the line.
    Follow dependsOn and finalizedBy transitively from every registered task to the
    verifications (found 2026-12-27: pangkas read as ungated with a 100% gate in its build).
    """
    edges = {}
    current = None
    for raw in body.splitlines():
        m = re.search(r'tasks\.register(?:<[^>]*>)?\(\s*["\']([\w.-]+)["\']', raw)
        if m:
            current = m.group(1)
            edges.setdefault(current, set())
            continue
        if current is None:
            continue
        for ref in re.findall(r'(?:dependsOn|finalizedBy)\(\s*["\']([\w.:-]+)["\']', raw):
            edges[current].add(ref.split(":")[-1])
        for ref in re.findall(r'(?:dependsOn|finalizedBy)\s+["\']([\w.:-]+)["\']', raw):
            edges[current].add(ref.split(":")[-1])
    targets = set(verify)
    changed = True
    while changed:
        changed = False
        for name, deps in edges.items():
            if name not in targets and deps & targets:
                targets.add(name)
                changed = True
    return sorted(targets)


def probe_gate(owner, name, raw=None, get=None, tree=None):
    """(gated, manual, evidence) for one repository.

    gated: something in the repository exits non-zero when coverage is below its threshold.
    manual: the gate runs only on a manual dispatch, so nothing runs it on a push.
    evidence: the workflow line and the file that carries the exit.
    """
    read = raw or (lambda path: _read_raw(owner, name, path))
    try:
        if tree is None:
            tree = _tree_paths(get, owner, name) if get else []
    except urllib.error.HTTPError as e:
        # 404 is a repository with no files, 409 an empty Git repository: neither is a read
        # that failed, so neither leaves a gate unknown (gotong, kunjung).
        if e.code in (404, 409):
            return False, False, "no files"
        return None, False, "the tree could not be read"
    except Exception:
        return None, False, "the tree could not be read"
    workflows = [p for p in tree if p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml"))]
    scripts = [p for p in tree if _COVER_NAME.search(p.rsplit("/", 1)[-1]) and
               not _RECORDER.search(p.rsplit("/", 1)[-1]) and
               p.rsplit("/", 1)[-1].endswith((".sh", ".py", ".js", ".mjs", ".cjs"))]
    configs = [p for p in tree if p.rsplit("/", 1)[-1] in GATE_FILES]
    gradles = [p for p in tree if p.rsplit("/", 1)[-1] in ("build.gradle", "build.gradle.kts")]
    groups = [p for p in tree if p.rsplit("/", 1)[-1] in ("mise.toml", "check_groups.json")]
    wanted = list(dict.fromkeys(workflows + scripts + configs + gradles + groups))[:40]

    def fetch(path):
        try:
            text = read(path)
        except Exception:
            return path, _UNREAD
        if text is None and get is not None:
            # raw.githubusercontent answers 404 for a private repository, so a missing file
            # there is not proof it is absent: ask the contents API, which carries the token.
            try:
                doc = json.loads(get("%s/repos/%s/%s/contents/%s" % (GH_API, owner, name, path)))
                text = base64.b64decode(doc.get("content") or "").decode("utf-8", "replace") or None
            except Exception:
                text = None
        return path, text
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        texts = dict(pool.map(fetch, wanted))
    if any(t is _UNREAD for t in texts.values()):
        unknown = True
    else:
        unknown = False
    # What a workflow actually runs, and where it runs it. A run: line names its file relative to
    # the step's working-directory, and to the job's or workflow's defaults.run.working-directory
    # when the step sets none. Six repositories keep the app under android/ and say so only there
    # (nada, sambung, sanggup, semestanya, tagih and tampung, found 2026-12-27: the probe read all
    # six as ungated while each has a Coverage gate step running coverage-gate.py).
    commands = []
    for path in workflows:
        text = texts.get(path)
        if not isinstance(text, str):
            continue
        default_wd = ""
        m = re.search(r"^[ \t]+defaults:[ \t]*\n(?:[ \t]+.*\n)*?[ \t]+run:[ \t]*\n"
                      r"[ \t]+working-directory:[ \t]*(\S+)", text, re.M)
        if m:
            default_wd = m.group(1).strip("'\"")
        step_wd = default_wd
        # A run: line can be a block scalar whose command is continued with backslashes; the
        # thresholds can sit on any of those lines (naung's node --test call does), so the
        # physical lines are joined into the one command they are before anything reads them.
        logical = []
        joined = ""
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            joined = (joined + " " + stripped).strip() if joined else stripped
            if joined.endswith("\\"):
                continue
            logical.append(joined)
            joined = ""
        if joined:
            logical.append(joined)
        for line in logical:
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if stripped.startswith("- "):
                step_wd = default_wd
            wd = re.match(r"-?[ \t]*working-directory:[ \t]*(\S+)", stripped)
            if wd:
                step_wd = wd.group(1).strip("'\"")
                continue
            if re.search(r"(^|[-\s])(run|script|command):\s*\S", stripped) or re.search(
                    r"^(?:- )?(?:bash|sh|python3?|node|npx|npm|mise|\$\(|\{|cd |chmod |test |\./)", stripped):
                commands.append((path, stripped, step_wd))
    manual_only = {p: _on_is_dispatch_only(texts.get(p)) for p in workflows}
    manual = False
    def check_command(path, line, wd=""):
        # Node's own coverage, which names no script file for _RUNS to find: the thresholds live in
        # flags beside --experimental-test-coverage (naung, 2026-12-27). The flag without a
        # threshold measures and fails nothing, so it is not a gate.
        if re.search(r"--experimental-test-coverage\b", line) and re.search(
                r"--test-coverage-(?:lines|branches|functions)\s*=\s*\d+", line):
            return (path, line, "node --test with its own coverage thresholds")
        for script in _RUNS.findall(line):
            script = script.lstrip("./")
            base = script.rsplit("/", 1)[-1]
            if _RATCHET in script:
                return (path, line, script + " fails a file below its recorded count")
            # The file the line names, read where the workflow says it runs: as written, then
            # under the working-directory, then anywhere in the tree that ends the same way.
            body = None
            resolved = script
            candidates = [script]
            if wd:
                candidates.append(wd.rstrip("/") + "/" + script)
            candidates.extend(p for p in tree if p.endswith("/" + script))
            for candidate in candidates:
                if isinstance(texts.get(candidate), str):
                    resolved, body = candidate, texts[candidate]
                    break
            if body is None and resolved in tree:
                try:
                    body = read(resolved)
                except Exception:
                    body = _UNREAD
            if body is _UNREAD:
                continue
            if _RECORDER.search(base):
                continue
            if isinstance(body, str) and _COVER_NAME.search(base) and _reads_like_a_gate(body, base):
                return (path, line, resolved)
            if isinstance(body, str) and base == "check.sh" and _reads_like_a_gate(body, base):
                return (path, line, resolved)
        for group in _GROUP.findall(line) + _MISE.findall(line) + _NPM.findall(line):
            # A group is a gate when the scripts it runs include one that fails on coverage.
            for cfg_path in groups + configs:
                body = texts.get(cfg_path)
                if not isinstance(body, str):
                    continue
                for m in re.finditer(r'"%s"\s*:\s*(\[[^\]]*\]|"[^"]*")' % re.escape(group), body):
                    if re.search(r"coverage|c8|nyc|--fail-under|check-coverage", m.group(1)):
                        return (path, line, "%s in %s" % (group, cfg_path))
                if cfg_path.endswith("package.json") and re.search(
                        r'"coverage"\s*:\s*"[^"]*(c8|nyc|--fail-under)[^"]*"', body):
                    if re.search(r"(check|test)", group):
                        return (path, line, "%s runs the coverage script in %s" % (group, cfg_path))
        if "gradlew" in line or "gradle " in line:
            for gpath in gradles:
                body = texts.get(gpath)
                if not isinstance(body, str):
                    continue
                verify = [a or b for a, b in _VERIFY_TASK.findall(body)]
                if not verify:
                    continue
                reachable = _gradle_gate_tasks(body, verify)
                if (any(re.search(r"(?<![\w.-])%s(?![\w.-])" % re.escape(t), line)
                        for t in reachable)
                        or re.search(r"\b(check|build)\b", line)):
                    return (path, line, "%s (%s)" % (verify[0], gpath))
        return None

    gate_workflows = []
    for path, line, wd in commands:
        found = check_command(path, line, wd)
        if found:
            gate_workflows.append(path)
            if not all(manual_only.get(p, False) for p in gate_workflows):
                return True, False, "%s: %s -> %s" % (found[0], found[1][:110], found[2])
            manual = True
            first = "%s: %s -> %s" % (found[0], found[1][:110], found[2])
    if gate_workflows:
        # Every workflow that carries this gate runs only on a dispatch: it fails when run, but
        # nothing runs it on a push. That is a finding about the repository, not a mechanism:
        # tindak and tumbuh are the two it holds for (2026-12-27). jin was the first case and no
        # longer is - its gate moved to every push to main on 2026-12-27.
        return True, True, first
    # A threshold kept in a config file is a gate: c8, nyc and coverage.py read it themselves
    # when the suite runs, so the exit lives in the tool rather than in the workflow.
    for path in configs:
        body = texts.get(path)
        if _config_says_gate(body, path.rsplit("/", 1)[-1]):
            return True, manual, "a threshold in %s" % path
    return (None if unknown else False), manual, "nothing enforces a threshold"


def has_gate(get, owner, name, raw=None, tree=None):
    """Backwards-compatible wrapper: True, False, or None when it could not be read."""
    gated, _manual, _why = probe_gate(owner, name, raw=raw, get=get, tree=tree)
    return gated


def gate_of(get, owner, name, cache, raw=None, tree=None):
    """The gate answer, re-probed only when the cached one is a week old.

    A probe is up to ten reads per repository, and the audit beside it shares one
    token budget; caching the answer keeps the page build inside it. A week bounds
    how stale the answer can be.
    """
    entry = cache.get(name) or {}
    fresh = entry.get("on") and entry["on"] >= (
        datetime.date.today() - datetime.timedelta(days=GATE_CACHE_DAYS)).isoformat()
    # An entry with no "why" is from a probe that could not say what it found, so it is
    # re-probed rather than trusted (found 2026-12-26 21:36: a stale entry named munyuk gated).
    if fresh and isinstance(entry.get("gate"), bool) and entry.get("why"):
        return entry["gate"]
    gated, manual, why = probe_gate(owner, name, raw=raw, get=get, tree=tree)
    if gated is not None:
        cache[name] = {"gate": gated, "on": datetime.date.today().isoformat(),
                       "manual": manual, "why": why}
    return gated


_RECORD_STEP = re.compile(r"coverage_point|coverage-history\.json|Record this run's coverage|"
                          r"coverage_point\.py|append the point", re.I)


def _figure_from_log(blob, name):
    """The coverage figure a failed run printed, if it printed one.

    The last percentage in a coverage log is usually a single file's, so a line that says
    total, all files or summary wins over one that does not, and a line about lines wins over
    one about branches or functions.
    """
    best, best_rank = None, -1
    for line in blob.splitlines():
        low = line.lower()
        if "cover" not in low and "lines" not in low and "total" not in low:
            continue
        rank = 0
        if "total" in low or "all files" in low or "summary" in low:
            rank = 2
        elif "lines" in low or "line" in low:
            rank = 1
        for m in re.finditer(r"(\d+(?:\.\d+)?)\s*%", line):
            if rank >= best_rank:
                best, best_rank = m.group(1) + "%", rank
    # A gate that is red at 100% is red for some other reason (a report it could not read), so
    # that figure is not what it is red at and is not printed as if it were.
    if best and float(best.rstrip("%")) >= 100:
        return None
    return best


def pending_reason(owner, name, get, gate_why="", raw=None):
    """Why a gated repository has written no point: red, never run, no writer, or unknown.

    A point is only written by a green run, so a red gate records nothing and the page says
    which it is (Irvan, app chat 2026-12-26 22:49). Everything here is read from the
    repository and its runs; when neither answers, the reason is unknown rather than a guess.
    """
    workflow = ""
    if gate_why and ":" in gate_why:
        workflow = gate_why.split(":", 1)[0].strip()
    text = None
    if workflow:
        try:
            text = _read_raw(owner, name, workflow) if raw is None else raw(workflow)
        except Exception:
            text = None
    if not isinstance(text, str):
        return {"reason": "unknown", "detail": "its gate workflow could not be read"}
    if _on_is_dispatch_only(text):
        return {"reason": "never run", "detail": "the gate runs only on a manual dispatch"}
    if not _RECORD_STEP.search(text):
        return {"reason": "no writer", "detail": "nothing in the workflow writes a point"}
    try:
        runs = json.loads(get("%s/repos/%s/%s/actions/workflows/%s/runs?per_page=1"
                              % (GH_API, owner, name, workflow.rsplit("/", 1)[-1])))
    except Exception:
        return {"reason": "unknown", "detail": "its runs could not be read"}
    latest = (runs.get("workflow_runs") or [None])[0]
    if not latest:
        return {"reason": "never run", "detail": "the gate workflow has never run"}
    if latest.get("conclusion") == "failure":
        figure = None
        try:
            req = urllib.request.Request("%s/repos/%s/%s/actions/runs/%s/logs"
                                         % (GH_API, owner, name, latest["id"]),
                                         headers={"Authorization": "Bearer %s" % os.environ.get("GITHUB_TOKEN", "")})
            blob = urllib.request.urlopen(req, timeout=60).read()
            import zipfile
            with zipfile.ZipFile(io.BytesIO(blob)) as z:
                for entry in z.namelist():
                    try:
                        figure = figure or _figure_from_log(z.read(entry).decode("utf-8", "replace"), name)
                    except Exception:
                        continue
        except Exception:
            figure = None
        return {"reason": "gate red", "figure": figure, "run": latest["id"],
                "at": latest.get("created_at"), "url": latest.get("html_url")}
    if latest.get("status") != "completed":
        return {"reason": "unknown", "detail": "its gate run is still going",
                "run": latest["id"], "url": latest.get("html_url")}
    return {"reason": "unknown", "detail": "its last gate run was %s and wrote no point"
            % latest.get("conclusion")}


def local_repo_names(report_path="report.json", registry_path="projects.json", known=()):
    """The repositories this page covers, read from what the audit already wrote.

    The listing costs one API call, and by the time this step runs the audit has usually spent
    the hour's budget, so that call answers 403 and the build stops for a reason that has
    nothing to do with the page (2026-12-26 23:16). report.json carries every project the audit
    looked at, projects.json carries the registry, and the gate list and the history carry the
    rest; together they are the set, with no second read.
    """
    names = set(n for n in known if n)
    for path, key in ((report_path, "project"), (registry_path, None)):
        try:
            with open(path, encoding="utf-8") as f:
                doc = json.load(f)
        except Exception:
            continue
        if isinstance(doc, list):
            for row in doc:
                if isinstance(row, dict) and row.get(key):
                    names.add(row[key])
        elif isinstance(doc, dict):
            for row in doc.get("projects") or []:
                if isinstance(row, dict):
                    if row.get("repo"):
                        names.add(row["repo"])
    names |= set(GATES)
    # A family label is not a repository ("(nada family)").
    return sorted(n for n in names if n and not n.startswith("("))


def collect(history, owner="irvan-putra", get=None, repos=None, token=None, check_gates=False):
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
                # Every repository the listing returns is one he owns, private or not, and
                # the page lists them alike with nothing marking the difference (Irvan, app
                # chat 2026-12-27 21:43: "no need to make it private").
                repos += [{"name": r["name"], "fork": r.get("fork"),
                           "private": r.get("private"), "pushed_at": r.get("pushed_at")}
                          for r in batch]
        except Exception as e:
            # A refused listing is not the end of the build any more: the audit has already
            # written down which projects it looked at, so the set comes from there instead of
            # from a second API call (Irvan, app chat 2026-12-26 23:28). Only names the page
            # has evidence for are kept: a gated repository, or one the history already knew.
            known = set(history.get("no_gate", [])) | set(history.get("pending", []))
            known |= {p.get("repo") for p in history.get("points", [])}
            local = [n for n in local_repo_names(known=known)
                     if n in known or n in GATES]
            print("coverage: the repository list could not be read (%s), so the set came from "
                  "report.json and the registry: %d repositories" % (str(e)[:60], len(local)))
            # A count alone cannot be checked against anything: on 2026-12-30 this step judged
            # 56 repositories while the audit read 95, and the line said only how many, so the
            # figure covered a subset nobody could see the edge of (patuh #37). The names are
            # printed until the listing read no longer depends on what a test did with the
            # network.
            print("coverage: judged this set, not the owner listing (%d): %s"
                  % (len(local), ", ".join(local) or "none"))
            repos = [{"name": n} for n in local]
            if not repos:
                unread.append(("the repository list",
                               "could not be read: %s" % str(e)[:80]))
    if not repos:
        known = set(history.get("no_gate", [])) | set(history.get("pending", []))
        known |= {p["repo"] for p in history.get("points", [])}
        if not known:
            history["unread"] = ["the repository list could not be read, so nothing was collected"]
            return added, unread, sorted(history.get("no_gate", []))
        repos = [{"name": n} for n in sorted(known)]
    # A repository whose head has not moved since its file was read cannot have written a new
    # point, so it is not read again (Irvan, app chat 2026-12-26 23:32: "we don't cache
    # enough"). Keyed on the last push, not on a clock.
    reads = history.setdefault("coverage_reads", {})
    have_points = {p.get("repo") for p in history.get("points", [])}
    read_count, skipped_count = 0, 0
    for r in sorted(repos, key=lambda x: x["name"]):
        # A fork with its own gate and its own point file is part of the set: cacah, unggun and
        # five others are forks that carry their own threshold (found 2026-12-26 21:36, when
        # seven gated repositories were missing from the page because they are forks).
        name = r["name"]
        if name == AGGREGATOR:
            continue
        pushed = r.get("pushed_at")
        seen = (reads.get(name) or {})
        if pushed and seen.get("pushed_at") == pushed:
            skipped_count += 1
            if is_gated(history, name) and name not in have_points:
                pending.add(name)
                no_gate.discard(name)
            elif is_gated(history, name):
                no_gate.discard(name)
                pending.discard(name)
            else:
                # The head has not moved, so this pass learned nothing about the gate either
                # way: the label stays whatever the last read decided. Adding it here is how
                # seven gated repositories - denting, naung, pangkas, patuh, sumo, tangkai and
                # wanda - came to be listed as having no gate on 2026-12-28: none of them is
                # named in the hand list above, and none had been pushed since its last read.
                pending.discard(name)
            continue
        # Raw first: every public repository serves this file without spending the
        # installation's hourly API budget, and a 404 there is the answer - the repository has
        # written no point. The contents API is asked only after that 404, for a private
        # repository or a raw edge that has not caught up, and a refused contents read is not a
        # failed read: raw already answered (2026-12-26 23:16: twenty-six repositories read as
        # unread because the contents fallback got a 403 when the budget ran out).
        read_count += 1
        try:
            text = _read_raw(owner, name, "coverage-history.json")
        except urllib.error.HTTPError as e:
            if e.code != 404:
                unread.append((name, "HTTP %d" % e.code))
                continue
            text = None
        except (RetryBudgetSpent, RateLimited) as e:
            # The reads are not failing one at a time any more: GitHub is down, or the budget
            # is spent, and every repository after this one would say the same thing. Name it
            # once, say how far the set got, and let the build fail on the count.
            unread.append((name, str(e)[:200]))
            unread.append(("the rest of the set",
                           "not read: %d of %d repositories were read before this"
                           % (read_count - 1, len(repos))))
            break
        except Exception as e:
            unread.append((name, str(e)[:120]))
            continue
        if text is None:
            try:
                text = get("%s/repos/%s/%s/contents/coverage-history.json" % (GH_API, owner, name))
            except RateLimited:
                # A spent budget on the fallback is the same answer a 403 gives below: raw has
                # already said the file is absent, so this read adds nothing and is not a failure
                # to read it (2026-12-26 23:16). Letting it through as unread stopped a build on
                # 2026-12-27 12:21 with 22 repositories named for the budget rather than for
                # their files.
                text = None
            except urllib.error.HTTPError as e:
                # 403, 404 and 429 are the budget or the file talking, and raw has already
                # answered that the file is absent; anything else is a read that failed and is
                # named, so the build stops rather than counting the set without it.
                if e.code in (403, 404, 429):
                    text = None
                else:
                    unread.append((name, "HTTP %d" % e.code))
                    continue
            except Exception as e:
                unread.append((name, str(e)[:120]))
                continue
        if text is None:
            # A gated repository with no file is waiting for its first point; one without a
            # gate is gateless. The gate list decides, not the missing file. The absence is
            # cached on the head too: a repository that has not been pushed cannot have grown
            # a file since, so it is not asked about again.
            if pushed:
                reads[name] = {"pushed_at": pushed, "absent": True,
                               "on": datetime.date.today().isoformat()}
            if is_gated(history, name):
                pending.add(name)
                no_gate.discard(name)
            else:
                no_gate.add(name)
                pending.discard(name)
            continue
        no_gate.discard(name)
        pending.discard(name)
        if pushed:
            reads[name] = {"pushed_at": pushed, "on": datetime.date.today().isoformat()}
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
                     # The gate's own exclusions travel with the point, or the page cannot show
                     # a judged figure beside a raw one: the collect step used to rebuild each
                     # point from a fixed list of keys, so a repository's excluded count was
                     # dropped between its own history and this one (found 2026-12-30 02:01, on
                     # bendang's point 52532214798-js).
                     "excluded": p.get("excluded"),
                     "excluded_list": p.get("excluded_list"),
                     "source": "repo"}
            if append(history, point):
                added += 1
    print("coverage: %d file(s) read, %d skipped because the head has not moved"
          % (read_count, skipped_count))
    # The recorded no-gate list is gone from the data (Irvan, 2026-12-27 13:5x): the probe is the
    # only source of gate state now, and a repository it cannot read says unknown in its row
    # instead of borrowing an answer from a hand note.
    history["unread"] = ["%s (%s)" % (name, why) for name, why in unread]
    history["pending"] = sorted(pending)
    # The check on the gate list: probe every repository (an answer is cached for a week) and
    # name any repository where the probe and the list disagree. The count stays the list's;
    # a disagreement is a finding, not a silent edit (Irvan, 2026-12-26 21:26). It runs only
    # when asked: a probe reads a file tree per repository, and the page build shares the
    # installation's hourly API budget with the audit beside it.
    if not check_gates:
        # A repository registered since the last probe still gets a row: the page says "not yet
        # checked" rather than leaving it out, and a missing row reads as a repository that does
        # not exist (Irvan, 2026-12-27 19:28).
        history["gate_unasked"] = sorted(set(local_repo_names()) - set(history.get("gated") or {}))
        return added, unread, sorted(no_gate)
    history["gate_probe_on"] = datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    cache = history.setdefault("gates", {})
    gated_now = {}
    gate_unread = []
    stale = []
    has_tests = {}
    # The set to probe is the fresh list plus everything the committed history already answered:
    # an audit that missed a repository must not shrink the page (Irvan, 2026-12-27 14:34).
    known_gated = dict(history.get("gated") or {})
    # patuh itself is probed like the rest: the page lists what he owns, and its own gate is one
    # of them. It stays out of the points loop above, where a point would be the page measuring
    # itself (Irvan, 2026-12-27 14:05).
    for name in sorted({r["name"] for r in repos} | set(known_gated)):
        # One tree read per repository, used twice: the probe reads it for the gate, and
        # tree_has_tests reads it for whether there are tests to gate.
        try:
            tree = _tree_paths(get, owner, name)
        except Exception:
            # A tree that could not be read is not a tree with no gate in it: the row says
            # unknown rather than answering "no" from an empty listing
            # (Irvan, 2026-12-27 13:5x, the same rule as the recorded list).
            tree = None
        has_tests[name] = tree_has_tests(tree or [])
        if tree is None:
            # A read that failed keeps the answer the committed history already had, and the row
            # says the figure is last recorded rather than this run's. A repository with no
            # earlier answer says unknown; nothing is invented either way.
            if name in known_gated:
                gated_now[name] = known_gated[name]
                stale.append(name)
            else:
                gate_unread.append(name)
            continue
        answer = gate_of(get, owner, name, cache, tree=tree)
        if answer is None:
            if name in known_gated:
                gated_now[name] = known_gated[name]
                stale.append(name)
            else:
                gate_unread.append(name)
            continue
        gated_now[name] = answer
    history["gated"] = gated_now
    # A repository that is registered and was never asked about is its own state, not "no gate":
    # the page lists it and says it is not yet checked (Irvan, 2026-12-27 19:28).
    history["gate_unasked"] = sorted(set(local_repo_names()) - set(gated_now))
    history["gate_stale"] = sorted(stale)
    history["gate_unread"] = gate_unread
    history["has_tests"] = has_tests
    # Why each gated repository with no point has none: a red gate records nothing, and the
    # page says which it is rather than leaving the reader to ask (Irvan, 2026-12-26 22:49).
    have = {p.get("repo") for p in history.get("points", [])}
    history["pending_reasons"] = {
        name: pending_reason(owner, name, get, gate_why=(cache.get(name) or {}).get("why", ""))
        for name in sorted(n for n, ok in gated_now.items() if ok and n not in have)}
    return added, unread, sorted(no_gate)


def main(argv=None):
    ap = argparse.ArgumentParser(description="record coverage over time and render it")
    ap.add_argument("--history", default=HISTORY)
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--check-gates", action="store_true",
                    help="re-probe every repository's gate and record disagreements (spends API reads)")
    ap.add_argument("--render", default=None, help="write the page here")
    ap.add_argument("--scheduled", default=None,
                    help="the last scheduled check's run, as JSON, to name on the page")
    ap.add_argument("--report", default="report.json",
                    help="the audit's machine-readable report, counted so a run that did not "
                         "judge every check says so on the page")
    ap.add_argument("--require-aggregate-fresh", action="store_true",
                    help="fail when the aggregate was collected more than %d hours ago: the page "
                         "build renders the aggregate, so a stopped aggregate job is the fault"
                         % AGGREGATE_MAX_AGE_HOURS)
    ap.add_argument("--collected", action="store_true",
                    help="--collect already ran for this page (the build always passes this)")
    ap.add_argument("--owner", default="irvan-putra")
    ap.add_argument("--token", default=os.environ.get("GITHUB_TOKEN"),
                    help="optional: the files are public, this only raises the rate limit")
    args = ap.parse_args(argv)
    history = load(args.history) if os.path.exists(args.history) else {
        "started": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        "note": "One point per measured run. Started here; nothing before this date exists.",
        "points": [], "no_gate": []}
    if args.collect:
        added, skipped, no_gate = collect(history, args.owner, token=args.token,
                                          check_gates=args.check_gates)
        print("coverage: %d point(s) added, %d repositories with no gate, %d unread"
              % (added, len(no_gate), len(skipped)))
        for name, why in skipped:
            print("  %s: %s" % (name, why))
        if skipped:
            # A build that could not read a repository must not publish a page that quietly
            # counts it as absent: the number would look authoritative and be wrong (Irvan,
            # app chat 2026-12-26 22:24). The previous page stays served instead.
            print("coverage: stopping: %d repository file(s) could not be read, so this build "
                  "cannot count the set" % len(skipped))
            return 1
        # The points this run read have to be written down: the page is rendered from this file
        # in a later step, and without the save it drew the previous build's points (found
        # 2026-12-26 22:52, when the page showed fifteen repositories with no point that had
        # written one: sahut's and tuju's were in their files and never reached the page).
        save(history, args.history)
    stale_aggregate = False
    if args.render:
        os.makedirs(os.path.dirname(os.path.abspath(args.render)), exist_ok=True)
        # No badge reads: the strip is gone (Irvan, app chat 2026-12-26 20:56), so a page
        # build no longer fetches a badge per repository.
        age = aggregate_age_hours(history)
        stale_aggregate = bool(args.require_aggregate_fresh and
                               (age is None or age > AGGREGATE_MAX_AGE_HOURS))
        if stale_aggregate:
            # The page renders the aggregate, so an old one is not the page's fault: the scheduled
            # job that collects it is what stopped, and saying so is the point (Irvan, 2026-12-27
            # 19:39). The file is still written, so the page is inspectable; the build fails.
            print("coverage: the aggregate job has not collected since %s (%s hours ago), and the "
                  "page renders the aggregate: check the aggregate coverage workflow"
                  % (history.get("aggregated_at") or "no recorded moment",
                     "unknown" if age is None else "%.1f" % age))
        scheduled = None
        if args.scheduled and os.path.exists(args.scheduled):
            with open(args.scheduled, encoding="utf-8") as f:
                scheduled = json.load(f) or None
        with open(args.render, "w", encoding="utf-8") as f:
            # The registry is what the headline counts against: his public repositories as the
            # main figure, the private ones named separately. Read here, not in render, so the
            # render stays a pure function of what it is given (28 December 2026 16:38).
            try:
                with open("projects.json", encoding="utf-8") as fh:
                    registry = json.load(fh).get("projects") or []
            except Exception:
                registry = None
            f.write(render(history, judged=judged_counts(args.report), scheduled=scheduled,
                           registry=registry))
        print("coverage: wrote %s" % args.render)
        # A page rendered from the file alone is a snapshot of whenever that file was last
        # written, not the build's numbers (found 2026-12-27 00:10: a local render said 23 at
        # 100 where the served page said 27, because the build collects first). Say which one
        # this is, every time, so a number never travels without it.
        when = newest_point(history.get("points", []))
        if args.collected:
            print("coverage: newest point %s" % (when or "none recorded"))
        else:
            print("coverage: newest point %s - this is %s, not the build's numbers: the page "
                  "build runs --collect first and this render did not (pass --collected when "
                  "it has)" % (when or "none recorded", args.history), file=sys.stderr)
    return 1 if stale_aggregate else 0


if __name__ == "__main__":
    sys.exit(main())
