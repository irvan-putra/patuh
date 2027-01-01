#!/usr/bin/env python3
"""The bubble chart: coverage against activity, sized by code, its pie by language.

Irvan, app chat 2026-12-26 19:50, 19:54 and 19:55: a Gapminder-style bubble chart
as the page's first view. Vertical is coverage, horizontal is commits in the last
thirty days, bubble size is the lines of code the repository records, the bubble
itself is a pie of its languages, one colour a major language and one neutral for the rest, and
the ring around it is the gate: green passing, red failing, grey for a gate with no point yet.
It plays as a looping GIF over every recorded sample, with the still frame beside it, and a grey
band underneath for the repositories with a gate and nothing measured.

Every read here is a public API read. A rate-limited one is named as unread for that
repository: never zero, never a default colour, never dropped.
"""
import argparse
import datetime
import json
import math
import os
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coverage_history as ch  # noqa: E402
import refresh_if_stale as fresh  # noqa: E402

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

# 400 wide on purpose: that is the width a phone gives it, so the type is drawn at the
# size it is read at instead of being scaled down (Irvan's 411 by 891 view, 2026-12-26 20:27).
# Taller on purpose too (Irvan, app chat 2026-12-27 09:30: "taller chart"): the room under
# the plot is what lets every name be drawn at full size beside its bubble instead of
# shrinking to 6px in a crowded corner.
W, H = 400, 520
PLOT = (46, 58, 384, 330)          # left, top, right, bottom of the plot area
BAND = (46, 358, 392, 406)         # the grey band for the unmeasured
# The axes are fixed for the chart, not computed per frame: uncovered lines from 1 to 10000 on a
# log scale, and the rank across 20 places (Irvan, app chat 2026-12-27 23:03). Fixed ends mean a
# frame cannot rescale under the reader and two frames can be compared by eye.
Y_MIN, Y_MAX = 1, 10000
# The rank axis in steps rather than one number (Irvan, 1 January 2027, through main): twenty
# places, then twenty-four, then the next size up, each a deliberate change rather than a frame
# that quietly squeezes one more bubble onto the last place. A chart that ranks as many
# repositories as the axis has places puts a bubble on the last place, where it reads as the edge
# of the plot rather than as a rank, so that is a build failure that says the count and the step to
# add; it never clips.
X_STEPS = (20, 24, 32)
STALE_LIMIT_MINUTES = 90
ACTIVITY_DAYS = 30

# The pie is one colour a major language, and one neutral for everything else (Irvan, app chat
# 2026-12-28 10:00). The nine are the languages that carry the chart: 97.2% of the bytes across
# the repositories measured, so a colour spent outside them buys almost nothing. A colour per
# language failed when it meant twenty-six of them - they cannot be told apart in a bubble
# seventeen pixels across - and it works at nine.
#
# The nine are a published set, not one tuned here: CARTOColors Safe at nine is also Tol muted at
# nine, and it is the only published nine that keeps every pair a CIEDE2000 distance of at least
# 10 apart in all four visions - normal, protanopia, deuteranopia and tritanopia. Those numbers
# are measured in the tests, so a later edit to this tuple has to keep them.
LANGUAGE_SLOTS = (
    ("HTML", "#CC6677"),
    ("JavaScript", "#332288"),
    ("Rust", "#DDCC77"),
    ("Java", "#117733"),
    ("Python", "#88CCEE"),
    ("Kotlin", "#882255"),
    ("Shell", "#44AA99"),
    ("Go", "#999933"),
    ("TypeScript", "#AA4499"),
)
LANGUAGE_COLOURS = dict(LANGUAGE_SLOTS)
# A repository whose languages were never read is drawn in this grey, and nothing else is.
OTHER = "#8b8b8b"
# The summed wedge, for every language outside the nine. A near-black neutral: the set's closest
# pair is 2.0 L* apart, and no comfortable mid grey stays clear of all nine - measured against
# them, this one holds 16.5, 18.2 and 17.8 in protanopia, deuteranopia and tritanopia, where
# #4D4D4D falls to 12.4 and 1.9.
OTHER_SLICES = "#1A1A1A"
OTHER_LABEL = "the rest"
PASSING, FAILING, NO_POINT = "#2c974b", "#cb2431", "#9a9a9a"


def font(size, bold=False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    for path in ("/usr/share/fonts/truetype/dejavu/" + name, name):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def read_json(get, url):
    return json.loads(get(url))


def activity_of(get, owner, repo, cache):
    """Commits in the last thirty days, or None when the read was refused."""
    entry = cache.get(repo) or {}
    today = datetime.date.today().isoformat()
    if entry.get("on") == today and "commits" in entry:
        return entry["commits"], entry.get("capped", False)
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=ACTIVITY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        got = get("%s/repos/%s/%s/commits?since=%s&per_page=100" % (ch.GH_API, owner, repo, since))
        commits = json.loads(got) if isinstance(got, str) else got
        if not isinstance(commits, list):
            raise ValueError("commits response was not a list")
    except Exception:
        return None, False
    capped = len(commits) >= 100
    cache[repo] = {"commits": len(commits), "capped": capped, "on": today}
    return len(commits), capped


def languages_of(get, owner, repo, cache):
    """Bytes per language, or None when the read was refused."""
    entry = cache.get(repo) or {}
    today = datetime.date.today().isoformat()
    if entry.get("on") and entry["on"] >= (
            datetime.date.today() - datetime.timedelta(days=7)).isoformat() and entry.get("bytes"):
        return entry["bytes"]
    try:
        got = get("%s/repos/%s/%s/languages" % (ch.GH_API, owner, repo))
        langs = json.loads(got) if isinstance(got, str) else got
        if not isinstance(langs, dict):
            raise ValueError("languages response was not an object")
    except Exception:
        return None
    cache[repo] = {"bytes": langs, "on": today}
    return langs


def language_legend(with_no_data=False):
    """The key: every language that has a colour of its own, then the summed wedge."""
    key = list(LANGUAGE_SLOTS)
    key.append((OTHER_LABEL, OTHER_SLICES))
    if with_no_data:
        key.append(("no language data", OTHER))
    return key


def slices(langs):
    """The pie: (colour, fraction) for each wedge, biggest first, the rest summed at the end.

    A wedge is coloured by its language, so one language is one colour in every pie and a reader
    who learns the key once can read the whole chart. Everything outside the nine is one neutral
    wedge in OTHER_SLICES, which is not the grey a repository with no language data at all is
    drawn in.
    """
    total = sum(v for v in langs.values() if isinstance(v, (int, float)) and v > 0)
    if not total:
        return [(OTHER, 1.0)]
    parts = sorted(((k, v) for k, v in langs.items()
                    if isinstance(v, (int, float)) and v > 0), key=lambda kv: -kv[1])
    out, rest = [], 0.0
    for name, value in parts:
        colour = LANGUAGE_COLOURS.get(name)
        if colour is None:
            rest += value
            continue
        out.append((colour, value / total))
    if rest:
        out.append((OTHER_SLICES, rest / total))
    return out

def radius(lines_total, biggest):
    if not lines_total:
        return 4.0
    return max(3.5, 17.0 * math.sqrt(lines_total / float(biggest or 1)))


def draw_pie(draw, cx, cy, r, parts, ring):
    """A pie of the languages, with the gate as a ring around it."""
    box = [cx - r, cy - r, cx + r, cy + r]
    if len(parts) == 1:
        draw.ellipse(box, fill=parts[0][0])
    else:
        start = -90.0
        edges = []
        for colour, fraction in parts:
            end = start + 360.0 * fraction
            draw.pieslice(box, start=start, end=end, fill=colour)
            edges.append(start)
            start = end
        # A hairline on every boundary, so two slices are two slices even where two ranks land
        # close together, and at the 8px a small bubble gives them.
        # Not where it would be most of a slice: a one-pixel line on each side of a one-pixel
        # sliver erases it, which read as a white gap in the pie (seen 2026-12-28 08:36 on
        # kaji's 98% HTML pie). Not on the smallest bubbles either.
        if r >= 6:
            widths = [2 * math.pi * r * fraction for _colour, fraction in parts]
            for i, angle in enumerate(edges):
                if min(widths[i], widths[i - 1]) < 4:
                    continue
                rad = math.radians(angle)
                draw.line([cx, cy, cx + r * math.cos(rad), cy + r * math.sin(rad)],
                          fill="white", width=1)
    if ring:
        draw.ellipse([cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2], outline=ring, width=2)


def sample_times(points):
    return sorted({p["run_at"] for p in points if p.get("lines") is not None})


def state_at(points, when):
    """Each repository's latest point at or before `when`."""
    latest = {}
    for p in sorted(points, key=lambda p: p["run_at"]):
        if p["run_at"] <= when and p.get("lines") is not None:
            latest[p["repo"]] = p
    return latest


LABEL_FLOOR = 0.55
LABEL_BASE = 11


def label_candidates(x, y, r, gap=5, rows=5, step=13):
    """The spots tried around a bubble, in order.

    Beside it first, then above and below, then rows further down and the spots left and
    right of those rows: this chart has a large empty area under the bubbles, and the rule
    is only as good as the places it may put a name (Irvan, app chat 2026-12-26 20:22).
    """
    spots = [(x + r + gap, y, "left"), (x - r - gap, y, "right"),
             (x, y - r - gap, "center"), (x, y + r + gap, "center"),
             (x + r * 0.72 + gap, y - r * 0.72 - gap, "left"),
             (x - r * 0.72 - gap, y - r * 0.72 - gap, "right"),
             (x + r * 0.72 + gap, y + r * 0.72 + gap, "left"),
             (x - r * 0.72 - gap, y + r * 0.72 + gap, "right")]
    # Further out on the bubble's own row first: a name that cannot sit beside the bubble can
    # often sit a little further along, joined to it by a short leader (Irvan, app chat
    # 2026-12-26 23:56: every repository keeps its bubble and its name).
    for extra in (r + gap + 10, 2 * (r + gap) + 16, 3 * (r + gap) + 26):
        spots += [(x + extra, y, "left"), (x - extra, y, "right"),
                  (x + extra, y - r - gap, "left"), (x - extra, y - r - gap, "right"),
                  (x + extra, y + r + gap, "left"), (x - extra, y + r + gap, "right")]
    for k in range(1, rows + 1):
        dy = r + gap + k * step
        for dx, align in ((0, "center"), (r + gap + 8, "left"), (-(r + gap + 8), "right"),
                          (2 * (r + gap) + 18, "left"), (-2 * (r + gap) - 18, "right")):
            spots.append((x + dx, y + dy, align))
    return spots


def _segment_hits_circle(a, b, circle, pad=1.0):
    """Whether a line from a to b passes through a bubble."""
    cx, cy, cr = circle
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if not length else max(0.0, min(1.0, ((cx - ax) * dx + (cy - ay) * dy) / length))
    nx, ny = ax + t * dx, ay + t * dy
    return math.hypot(nx - cx, ny - cy) <= cr + pad


def leader(x, y, r, box):
    """A short line from a bubble to a name placed further away, so it stays attached."""
    cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
    dx, dy = cx - x, cy - y
    dist = math.hypot(dx, dy) or 1.0
    start = (x + dx / dist * (r + 3), y + dy / dist * (r + 3))
    nx = max(box[0], min(cx, box[2]))
    ny = max(box[1], min(cy, box[3]))
    return start, (nx, ny)


def _box(anchor, width, height):
    ax, ay, align = anchor
    left = ax if align == "left" else (ax - width if align == "right" else ax - width / 2.0)
    return (left, ay - height / 2.0, left + width, ay + height / 2.0)


def _free(box, boxes, circles, bounds):
    if box[0] < bounds[0] or box[2] > bounds[2] or box[1] < bounds[1] or box[3] > bounds[3]:
        return False
    for other in boxes:
        if box[0] < other[2] and box[2] > other[0] and box[1] < other[3] and box[3] > other[1]:
            return False
    for cx, cy, cr in circles:
        nx = max(box[0], min(cx, box[2]))
        ny = max(box[1], min(cy, box[3]))
        if (nx - cx) ** 2 + (ny - cy) ** 2 <= (cr + 3) ** 2:
            return False
    return True


def measure(text, size, bold=True):
    """The label's width and height at the size it will be drawn at, measured not guessed."""
    f = font(size, bold=bold)
    box = ImageDraw.Draw(Image.new("RGB", (1, 1))).textbbox((0, 0), text, font=f)
    return (box[2] - box[0], max(box[3] - box[1], size))


def place_label(text, x, y, r, boxes, circles, bounds, base=LABEL_BASE, measure_fn=None):
    """The first spot and size that fits; None when the name has to hide."""
    measure_fn = measure_fn or measure
    for size in range(int(base), int(base * LABEL_FLOOR) - 1, -1):
        w, h = measure_fn(text, size)
        for anchor in label_candidates(x, y, r):
            box = _box(anchor, w + 2, h + 2)
            if not _free(box, boxes, circles, bounds):
                continue
            ax, ay, align = anchor
            left = box[0] + 1
            top = (box[1] + box[3]) / 2.0 - h / 2.0
            return size, box, (left, top)
    return None


FAR_STEP = 6


def _segment_hits_box(a, b, box, samples=24):
    """Whether a line from a to b passes through a label's box."""
    for i in range(samples + 1):
        t = i / float(samples)
        px = a[0] + (b[0] - a[0]) * t
        py = a[1] + (b[1] - a[1]) * t
        if box[0] <= px <= box[2] and box[1] <= py <= box[3]:
            return True
    return False


def far_candidates(x, y, bounds, step=FAR_STEP):
    """Every spot in the plot, nearest the bubble first."""
    left, top, right, bottom = bounds
    spots = []
    gy = top
    while gy <= bottom:
        gx = left
        while gx <= right:
            spots.append((gx, gy))
            gx += step
        gy += step
    spots.sort(key=lambda p: ((p[0] - x) ** 2 + (p[1] - y) ** 2, p[1], p[0]))
    return spots


def place_far_label(text, x, y, r, boxes, circles, bounds, base=LABEL_BASE, measure_fn=None):
    """The nearest free spot in the plot for a name that has no room beside its bubble.

    The name keeps a leader back to its bubble, and that leader crosses no other pie: a line
    through a pie reads as a slice (Irvan, app chat 2026-12-26 21:19). It may pass another
    name, because the names are drawn last on a white patch and the line goes behind them
    (Irvan, app chat 2026-12-27 08:19: the numbered key this replaces put a black badge over
    the pie and added a box of its own, so a crowded corner read worse than the crowding it
    solved). The bubble keeps its pie, the name goes on the chart at the same readable floor
    the near spots use.
    """
    measure_fn = measure_fn or measure
    others = [c for c in circles if c[:2] != (x, y)]
    for size in range(int(base), int(base * LABEL_FLOOR) - 1, -1):
        w, h = measure_fn(text, size)
        for ax, ay in far_candidates(x, y, bounds):
            box = (ax - (w + 2) / 2.0, ay - (h + 2) / 2.0,
                   ax + (w + 2) / 2.0, ay + (h + 2) / 2.0)
            if not _free(box, boxes, circles, bounds):
                continue
            anchor = (box[0] + 1, (box[1] + box[3]) / 2.0 - h / 2.0)
            cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
            if math.hypot(cx - x, cy - y) > r + 8:
                a, b = leader(x, y, r, box)
                if any(_segment_hits_circle(a, b, other) for other in others):
                    continue
            return size, box, anchor
    return None


def label_order_ok(first, second):
    """Which name is placed first: the bigger bubble, then the name.

    The ordering rule on its own, the way Bendang's worldLabelOrderOk is, so a test can
    hand it a pair in the order that matters instead of eyeballing the picture.
    """
    return (-first["lines_total"], first["repo"]) <= (-second["lines_total"], second["repo"])


def activity_read_date(cache, repos):
    """The day the commit counts being drawn were read, or None when none were cached.

    The chart may draw from the cache written earlier the same day, so it says which read
    it came from rather than letting a cached number pass as a fresh one (2026-12-26 21:17).
    """
    days = [(cache.get(r) or {}).get("on") for r in repos]
    days = [d for d in days if d]
    return max(days) if days else None


def split_zero(rows):
    """Split the repositories into those with something uncovered and those with nothing.

    The zero-debt ones are counted in one marked cluster rather than plotted (Irvan, app chat
    2026-12-26 21:21). A row with no uncovered count is not a zero-debt repository: it raises
    rather than being swept into the cluster, because a repository nobody could measure must
    never read as a clean one.
    """
    plotted = [r for r in rows if r["uncovered"] > 0]
    at_zero = [r for r in rows if r["uncovered"] == 0]
    return plotted, at_zero


def cluster_label(count):
    """The cluster's caption. Derived from the points, never written in."""
    return "%d at 0 uncovered" % count


def _wrap_names(d, names, fnt, width, max_lines):
    """Names wrapped into lines that fit the width, with an ellipsis when they do not all fit."""
    lines, current = [], ""
    for name in names:
        candidate = (current + ", " + name) if current else name
        if d.textlength(candidate, font=fnt) > width:
            lines.append(current)
            current = name
        else:
            current = candidate
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = lines[-1] + " ..."
    return lines


def cluster_box(left, bottom, caption_width):
    """The space the cluster's marker and caption take, so a name is never drawn on them.

    The width comes from the caption as measured, so it grows when the count does.
    """
    return (left + 14, bottom - 20, left + 14 + 18 + int(caption_width) + 4, bottom - 2)


def distinct_frames(images):
    """The frames that show something new: a picture identical to the one before it is dropped.

    Irvan, app chat 2026-12-27 00:42: thirteen identical frames held one picture for 1.95 s of
    a 4.5 s loop. Nothing is padded back - a shorter loop that moves beats a longer one that
    sits still - and the first frame is always kept.
    """
    kept, previous = [], None
    for i, picture in enumerate(images):
        raw = picture.tobytes()
        if i and raw == previous:
            continue
        kept.append(picture)
        previous = raw
    return kept or list(images[:1])


def legend_rows(d, legend, fnt, width):
    """The language key, wrapped into rows that fit the width, every language in it."""
    rows, current = [], []
    x = 8 + 12 + int(d.textlength("languages:", font=fnt))
    for name, colour in legend:
        item = 11 + int(d.textlength(name, font=fnt)) + 10
        if current and x + item > width:
            rows.append(current)
            current, x = [], 8
        current.append((name, colour, x))
        x += item
    if current:
        rows.append(current)
    return rows


def widest_bounds(frames):
    """The widest y range and the widest rank across every frame of the chart.

    One pair of axes for the whole animation, so a frame cannot change scale under the reader and
    two frames can be compared by eye (Irvan, app chat 2026-12-27 22:28). The y axis is drawn on a
    square root of the uncovered count, and that transform only ever moves a value monotonically,
    so the widest range in the space actually drawn is the range between the smallest and the
    largest value any frame puts on the plot - which is what this returns. The x axis is a rank, so
    its widest range is the largest number of bubbles any one frame plots.
    """
    lows, tops, counts = [], [], []
    for rows in frames:
        plotted, _at_zero = split_zero(rows)
        if not plotted:
            continue
        lows.append(min(r["uncovered"] for r in plotted))
        tops.append(max(r["uncovered"] for r in plotted))
        counts.append(len(plotted))
    return {"low": min(lows) if lows else 0,
            "top": max(tops) if tops else 1,
            "count": max(counts) if counts else 1}


def axis_places(ranked):
    """How many places the rank axis is drawn across, for this many ranked repositories.

    The smallest step that leaves the last place free: a bubble sitting on the last place reads as
    the edge of the plot rather than as a rank, so the axis moves up a step instead. When even the
    widest step cannot hold the count, the build fails with the count in the message - a chart that
    quietly drops or clips a repository is worse than no chart.

    :param ranked: how many repositories this frame ranks
    :returns: the number of places to draw
    """
    for places in X_STEPS:
        if ranked < places:
            return places
    raise SystemExit(
        "coverage_bubbles: %d repositories are ranked and the widest axis is %d places; "
        "add a step to X_STEPS rather than clipping a bubble"
        % (ranked, X_STEPS[-1]))


def _label(row):
    """A bubble's name, and whether the reads behind its numbers were refused."""
    return row["repo"] + (" (unread)" if row.get("unread") else "")


def frame(rows, when, legend, unmeasured, ring_for, counts_on=None, bounds=None,
          plot_zero=()):
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f, fb, small = font(11), font(12, bold=True), font(9)
    plotted, at_zero = split_zero(rows)
    # A repository that carries debt in another frame is plotted here too when this frame
    # reads zero, on the floor line, so it cannot drop off the chart mid-animation and come
    # back. One that never carries debt stays off the plot as before (Irvan, 2026-12-27 23:03).
    carried = [r for r in at_zero if r["repo"] in plot_zero]
    if carried:
        plotted = plotted + carried
    # Layout from the bottom up: the box sits under the plot and the plot takes what is left, so
    # a long list in it cannot push a bubble off the picture (Irvan, app chat 2026-12-26 22:37).
    band_lines = _wrap_names(d, unmeasured, small, W - 46 - 12, 4)
    key_rows = legend_rows(d, legend, small, W - 8)
    legend_top = H - 8 - 11 * len(key_rows)
    # A box with no names in it is a heading saying nothing, so it is not drawn at all
    # (Irvan, app chat 2026-12-27 00:42: cetakan wrote its first point, and the unmeasured list
    # went empty under its own heading).
    box_bottom = legend_top - 4
    band = None
    if band_lines:
        band = (46, box_bottom - (16 + 11 * len(band_lines) + 4), 392, box_bottom)
        box_bottom = band[1] - 4
    left, top, right = PLOT[0], PLOT[1], PLOT[2]
    # The rank ticks and their caption sit under the plot, above the boxes and the language key,
    # and the plot gives them as many rows as they need.
    bottom = min(box_bottom - 28, legend_top - 30)
    d.text((8, 6), "Uncovered lines against activity", font=font(14, bold=True), fill="#111")
    # The bubble-size key is on the page under the picture, so the subtitle says only what the
    # picture itself does not: the axis runs by activity, busiest first.
    d.text((8, 26), "activity rank across, busiest at the left", font=small, fill="#555")
    d.text((left + 26, 40), "uncovered lines (log scale; 1 is nothing uncovered)",
           font=small, fill="#555")
    if when:
        stamp = when.replace("T", " ").replace("Z", " UTC")
        d.text((W - 8 - d.textlength(stamp, font=small), 10), stamp, font=small, fill="#333")
    if counts_on:
        note = "commits read %s" % counts_on
        # On the subtitle's line, not the axis caption's: the caption grew when the scale became a
        # log with a named floor, and the two ran into each other at 400px (seen 2026-12-27 23:07).
        d.text((W - 8 - d.textlength(note, font=small), 26), note, font=small, fill="#777")
    # The axis is uncovered lines, zero at the bottom, on a square-root scale: a linear
    # one squashes every repository but the largest into the baseline, and the scale is
    # said on the axis itself so nobody reads it as linear (Irvan, app chat 2026-12-26 20:24).
    # Repositories with nothing uncovered are not plotted at all: they are named in their own
    # box under the chart, with the count, because a bubble at zero says nothing and twenty of
    # them flattened the plot (Irvan, app chat 2026-12-26 21:21 and 22:37).
    # A log scale with fixed ends, the same in every frame. A value of zero has no place on a log
    # axis and none is plotted - a repository with nothing uncovered is kept out of the plot
    # entirely, so nothing sits on the floor pretending to be a real position (Irvan, app chat
    # 2026-12-27 23:03). A value past the top is drawn on the top line rather than off the picture.
    span_log = math.log10(float(Y_MAX)) - math.log10(float(Y_MIN))

    def y_uncovered(value):
        v = min(max(float(value), float(Y_MIN)), float(Y_MAX))
        return bottom - (bottom - top) * ((math.log10(v) - math.log10(float(Y_MIN))) / span_log)
    ticks = [1, 10, 100, 1000, 10000]
    for value in sorted(set(ticks)):
        y = y_uncovered(value)
        d.line([left, y, right, y], fill="#e6e6e6")
        d.text((left - 30, y - 6), str(value), font=small, fill="#666")
    biggest = max([r["lines_total"] for r in plotted] + [1])
    # The horizontal axis is each repository's rank by activity, evenly spaced, so the
    # hundred-commit cap no longer piles bubbles on the right (Irvan, app chat 2026-12-26 20:28).
    # The axis is re-ranked across the repositories that are plotted: with the clean ones gone
    # there are few enough points that a rank over all of them left the chart mostly empty
    # (Irvan, app chat 2026-12-26 22:37).
    # Twenty places, the same in every frame (Irvan, app chat 2026-12-27 23:03). The chart ranks at
    # most nineteen repositories today, so nothing is clipped; a rank past the last place would be
    # drawn on the edge, which is why the build prints the count it ranks.
    count = axis_places(len(plotted))
    # Ticks across the range, so every bubble has a mark under it, and one caption for
    # what the axis is (Irvan, app chat 2026-12-26 21:19: the axis had two ends and nothing
    # in between).
    # The marks stay, their numbers do not: the rank of a bubble is not something a reader
    # needs a number for, and the caption already says what the axis is (Irvan, app chat
    # 2026-12-27 22:00: "let's don't show x-axis any number").
    tick_ranks = sorted({1, max(1, (count + 1) // 2), count})
    for rank in tick_ranks:
        x = left + (right - left) * ((rank - 1) / float(max(1, count - 1)))
        d.line([x, bottom, x, bottom + 3], fill="#c9c9c9")
    d.text((left, bottom + 18), "rank by commits, busiest at the left", font=small, fill="#666")

    # Ranked on the same thirty-day commit count, ties by name, so a bubble does not
    # move between frames for no reason.
    for i, row in enumerate(sorted(plotted, key=lambda r: (r["commits"] is None,
                                                           -(r["commits"] or 0), r["repo"]))):
        row["rank"] = i + 1
    for row in sorted(plotted, key=lambda r: -r["lines_total"]):
        rank = row.get("rank", 1)
        r = radius(row["lines_total"], biggest)
        x = left + (right - left) * ((rank - 1) / float(max(1, count - 1)))
        x = min(max(x, left + r + 1), right - r - 1)
        # A bubble stays inside the plot: one sitting on zero must not cover the axis
        # labels under it, and zero uncovered is a real position, not an absence.
        y = min(y_uncovered(row["uncovered"]), bottom - r - 1)
        y = max(y, top + r + 1)
        draw_pie(d, x, y, r, row["parts"], ring_for(row["repo"]))
        row["xy"] = (x, y, r)
    # Labels by the Bendang rule (Irvan, app chat 2026-12-26 20:21): several candidate spots
    # around the bubble, the first that hits no placed label and no bubble wins, widths
    # measured at the size the label is drawn at, and a label shrinks to a readable floor.
    # The ring is the gate and is never covered. A name that finds no room beside its bubble
    # goes further out on a leader instead of hiding (Irvan, app chat 2026-12-27 08:19: the
    # numbered key that used to carry those names put a black badge over the pie and added a
    # box of its own, so a crowded corner read worse than the crowding it solved).
    boxes = []
    circles = [(row["xy"][0], row["xy"][1], row["xy"][2]) for row in plotted]

    order = sorted(plotted, key=lambda r: (-r["lines_total"], r["repo"]))
    unnamed = []
    placed = []
    # Names sit inside the plot, a pixel clear of the axis line: a label flush with the bottom
    # edge reads as part of the axis (Irvan, app chat 2026-12-27 08:19, the crowding the key
    # was hiding).
    label_bounds = (left, top + 1, right, bottom - 2)
    for row in order:
        x, y, r = row["xy"]
        got = place_label(_label(row), x, y, r, boxes, circles, bounds=label_bounds)
        if got:
            size, box, anchor = got
            cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
            if math.hypot(cx - x, cy - y) > r + 8:
                a, b = leader(x, y, r, box)
                # A leader that would cross another bubble is not drawn: a line through a pie
                # reads as a slice (Irvan, app chat 2026-12-26 21:19). The name is not dropped
                # with the line any more; it takes a spot further out instead.
                if any(_segment_hits_circle(a, b, other) for other in circles
                       if other[:2] != (x, y)):
                    got = None
        # A name is drawn at its full size whenever the plot holds any spot for it at that size:
        # a crowded corner shrinks only when nothing anywhere fits (Irvan, app chat 2026-12-27
        # 09:30, choosing the taller chart over names at 6px).
        if got is None or got[0] < LABEL_BASE:
            far = place_far_label(_label(row), x, y, r, boxes, circles, bounds=label_bounds)
            if far and (got is None or far[0] > got[0]):
                got = far
        if got is None:
            # Nothing in the plot is free. The build says so rather than the picture dropping
            # the name in silence, and the bubble keeps its pie either way.
            unnamed.append(row["repo"])
            continue
        size, box, anchor = got
        boxes.append(box)
        drawn_leader = None
        cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
        if math.hypot(cx - x, cy - y) > r + 8:
            drawn_leader = leader(x, y, r, box)
        placed.append((row["repo"], size, box, anchor, drawn_leader))
    # The leaders go down first and the names on top, so a line that passes a crowded corner
    # goes behind a name instead of through its letters. Nothing is drawn over a pie: every
    # name's box is clear of every bubble and its ring.
    lines = [entry[4] for entry in placed if entry[4]]
    for a, b in lines:
        d.line([a, b], fill="#b9b9b9")
    for name, size, box, anchor, own in placed:
        # Only a name a leader passes needs the white patch; every other name keeps the
        # gridlines showing behind it.
        if any(_segment_hits_box(a, b, box) for a, b in lines if (a, b) != own):
            d.rectangle(box, fill="white")
        d.text((anchor[0], anchor[1]), name, font=font(size), fill="#111")
    named = len(placed)
    # One box under the chart, for the repositories with a gate and nothing measured. The box
    # that counted the ones at 0 uncovered is gone (Irvan, app chat 2026-12-27 21:46).
    drawn_boxes = []
    for box, heading, lines in (
            (band, "Not measured yet - has a gate, no point recorded:", band_lines),):
        if box is None:
            continue
        drawn_boxes.append(heading)
        d.rectangle(box, fill="#f2f2f2", outline="#dcdcdc")
        d.text((box[0] + 6, box[1] + 3), heading, font=small, fill="#444")
        for i, line in enumerate(lines):
            text = line if i < len(lines) - 1 else line
            d.text((box[0] + 6, box[1] + 16 + 11 * i), text, font=small, fill="#666")
    # The language key: every colour a pie can draw, wrapped into as many rows as it takes. Six
    # of twelve used to be named, so half the pie colours had no entry (Irvan, app chat
    # 2026-12-27 00:13).
    d.text((8, legend_top + 1), "languages:", font=small, fill="#444")
    for i, row in enumerate(key_rows):
        y = legend_top + 11 * i
        for name, colour, x in row:
            d.rectangle([x, y, x + 8, y + 8], fill=colour)
            d.text((x + 11, y - 1), name, font=small, fill="#444")
    # How close the tightest bubble in this frame comes to the edge of the plot: a point clipped
    # at the edge is worse than an axis that rescales, so the build says the number.
    margins = [min(x - r - left, right - (x + r), y - r - top, bottom - (y + r))
               for x, y, r in (row["xy"] for row in plotted if "xy" in row)]
    img.margin = min(margins) if margins else None
    # Where the plot's own edges are, so a test can say what is drawn below the axis rather than
    # guessing at a pixel band.
    img.axis = (left, top, right, bottom)
    img.named = named
    img.unnamed = unnamed
    img.names = [(name, size) for name, size, _box, _anchor, _line in placed]
    img.placed = placed
    img.boxes = drawn_boxes
    return img


def missing_from_plot(latest, plotted):
    """Repositories with uncovered lines that the picture does not draw.

    A repository with a recorded point and debt belongs on the picture. On 28 December 2026 the
    audit before this step spent the API budget down to its floor, every read here answered 403,
    and the picture went out with twelve bubbles where twenty-six belonged: bendang, ambang,
    senyap, pantau and unggun were simply absent (Irvan asked twice). A refused read no longer
    removes a repository, so this list should be empty; when it is not, the build fails rather
    than shipping a picture that quietly leaves repositories out.
    """
    out = []
    for repo, point in latest.items():
        total, covered = point.get("lines_total"), point.get("lines_covered")
        if not isinstance(total, (int, float)) or not isinstance(covered, (int, float)):
            continue
        if total - covered > 0 and repo not in plotted:
            out.append(repo)
    return sorted(out)


def stale_by(points, now, limit_minutes=STALE_LIMIT_MINUTES):
    """How much older the newest point is than the picture would be, or None when it is fresh.

    The page's own timestamp is when it was built, not when its data was read, so a stalled
    aggregate left a picture dated 10:04 on a page dated 18:01. A picture older than the limit
    fails the build instead of shipping (Irvan, 28 December 2026 18:31).
    """
    stamps = [p.get("run_at") for p in points if p.get("run_at")]
    if not stamps:
        return None
    newest = datetime.datetime.fromisoformat(max(stamps).replace("Z", "+00:00"))
    age = now - newest
    if age > datetime.timedelta(minutes=limit_minutes):
        return ("the newest point is %s old (%s), past the %d-minute limit"
                % (str(age).split(".")[0], max(stamps), limit_minutes))
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="the bubble chart, still and animated")
    ap.add_argument("--history", default=os.path.join(ch.ROOT, "coverage-history.json"))
    ap.add_argument("--out", default=os.path.join(ch.ROOT, "site"))
    ap.add_argument("--owner", default="irvan-putra")
    ap.add_argument("--token", default=os.environ.get("GITHUB_TOKEN"))
    ap.add_argument("--frames", type=int, default=8)
    args = ap.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    history = ch.load(args.history) if os.path.exists(args.history) else {"points": []}
    get = lambda url: ch._read_public(url, args.token)  # noqa: E731
    points = history.get("points", [])
    latest = {}
    for p in sorted(points, key=lambda p: p["run_at"]):
        if p.get("lines") is not None:
            latest[p["repo"]] = p
    activity = history.setdefault("activity", {})
    languages = history.setdefault("languages", {})
    now = datetime.datetime.now(datetime.timezone.utc)
    # The age is the collection's, not the newest point's, which is the rule refresh_if_stale.py
    # already follows (main, 29 December 2026): points arrive on each repository's own daily run,
    # so a newest-point age is over the limit nearly all the time and no dispatch can bring it
    # under. This chart kept the newest-point test, and on 30 December it failed a page build
    # whose collection was 78 minutes old and perfectly current (run 52718992441).
    stale, why = fresh.verdict(history, now, STALE_LIMIT_MINUTES)
    if stale:
        print("bubbles: %s; failing rather than drawing a picture older than the page" % why)
        return 1
    rows, unread = [], []
    for repo, p in sorted(latest.items()):
        covered, total = p.get("lines_covered"), p.get("lines_total")
        if covered is None or not total:
            unread.append("%s (no line counts recorded, so nothing to place)" % repo)
            continue
        commits, capped = activity_of(get, args.owner, repo, activity)
        langs = languages_of(get, args.owner, repo, languages)
        # A refused read must never take a repository off the plot (Irvan, 28 December 2026
        # 18:33). Its last known count and languages are used, with the date they were read
        # written on the picture, and with none at all it is drawn grey and marked unread.
        row_unread = False
        if commits is None:
            known = activity.get(repo) or {}
            commits = known.get("commits") if isinstance(known.get("commits"), int) else None
            row_unread = True
            unread.append("%s (commits unread)" % repo)
        if langs is None:
            known = languages.get(repo) or {}
            langs = known.get("langs") if isinstance(known.get("langs"), dict) else {}
            row_unread = True
            unread.append("%s (languages unread)" % repo)
        rows.append({"repo": repo, "commits": commits, "capped": capped,
                     "coverage": p["lines"], "total": total,
                     "lines_total": total, "unread": row_unread,
                     "uncovered": max(0, total - covered), "langs": langs or {}})
    for row in rows:
        row["parts"] = slices(row["langs"])
    badges = history.setdefault("badges", {})
    for repo in latest:
        if repo not in badges:
            try:
                body = ch._read_public(ch.badge_url(args.owner, repo), args.token)
                badges[repo] = ch.read_badge(body)
            except Exception:
                badges[repo] = None

    def ring_for(repo):
        state = badges.get(repo)
        status = (state or {}).get("status") if isinstance(state, dict) else None
        if status == "passing":
            return PASSING
        if status == "failing":
            return FAILING
        return NO_POINT

    # Nine categories is past where a legend works as a paragraph, so the key is a wrapped row
    # of swatch and name in small type (Irvan, app chat 2026-12-28 10:00).
    legend = language_legend(with_no_data=any(not r["parts"] or r["parts"] == [(OTHER, 1.0)]
                                          for r in rows))
    unmeasured = sorted(set(history.get("pending", [])))
    # The animation walks the point index, not the calendar: frame one is every repository at
    # its earliest point, and each later frame moves each repository to its next point, holding
    # its last value once it runs out (Irvan, app chat 2026-12-27 00:01). Every point is from
    # one day, and that day still holds a trend: the sparklines carry it.
    by_repo = {}
    for p in points:
        if p.get("lines") is not None and p.get("run_at"):
            by_repo.setdefault(p["repo"], []).append(p)
    for rows_ in by_repo.values():
        rows_.sort(key=lambda p: p["run_at"])
    longest = max([len(v) for v in by_repo.values()] or [0])
    if longest < 2:
        times = []
    else:
        times = list(range(longest))
    counts_on = activity_read_date(activity, [r["repo"] for r in rows])
    # Every frame is laid out on one pair of axes, the widest the animation needs, so the picture
    # cannot rescale between frames (Irvan, app chat 2026-12-27 22:28).
    frame_rows = ([rows_at_index(rows, by_repo, k) for k in times] if times else [rows])
    bounds = widest_bounds(frame_rows)
    # The repositories that carry debt somewhere in the animation: those stay on the plot
    # in the frames where they read zero, so nothing vanishes and comes back.
    ever_debt = {r["repo"] for frame_row in frame_rows for r in frame_row
                 if r["uncovered"] > 0}
    images = [frame(r, stamp_at(by_repo, k), legend, unmeasured, ring_for, counts_on,
                    bounds=bounds, plot_zero=ever_debt)
              for k, r in zip(times, frame_rows)] if times else []
    if not images:
        images = [frame(rows, "", legend, unmeasured, ring_for, counts_on, bounds=bounds,
                        plot_zero=ever_debt)]
    # The still is the last frame, not the first: a reader who sees one image should see the
    # repositories as they are now, and the first frame is each repository at its earliest point,
    # where many of them were still at 100% and so sat off the axis. Irvan asked why bendang was
    # missing from the chart on 28 December 2026 17:17: its first point was 1069 of 1069 lines,
    # so it was one of the zero-debt rows and the still image was showing 26 December.
    still_rows = frame_rows[-1] if frame_rows else rows
    still_index = (times[-1] if times else None)
    # What the chart never shows, over every frame and not just the still: the page shows the
    # animation, so a repository that carries debt at any sample does appear there, and naming it
    # as absent would contradict the picture beside the note (found on the served page, 28
    # December 2026 17:27: the note listed kokok, tengok and tumbuh, which the animation plots).
    ever_plotted = {r["repo"] for frame_row in frame_rows for r in frame_row if r["uncovered"] > 0}
    plotted_still = sorted(ever_plotted)
    zero_still = sorted(r["repo"] for r in rows if r["repo"] not in ever_plotted)
    not_plotted = {"at_zero": zero_still, "unread": list(unread),
                   "unreadable": sorted(set(r["repo"] for r in rows) - {r["repo"] for r in still_rows})}
    missing = missing_from_plot(latest, ever_plotted)
    if missing:
        print("bubbles: %d repositories have uncovered lines and are not on the picture: %s; "
              "failing rather than drawing a picture without them"
              % (len(missing), ", ".join(missing)))
        return 1
    images = distinct_frames(images)
    still = os.path.join(args.out, "coverage-bubbles.png")
    gif = os.path.join(args.out, "coverage-bubbles.gif")
    images[-1].save(still)
    # There and back: the timeline plays forward and then the same frames play in reverse, so
    # the last frame flows into the first instead of jumping (Irvan, app chat 2026-12-26 23:03).
    # The endpoints are not repeated, so eight samples make fourteen frames.
    cycle = list(images) + list(reversed(images[1:-1]))
    # The whole cycle stays near three seconds: every frame is kept and the delay comes down.
    per_frame = max(150, int(round(3000.0 / max(1, len(cycle)))))
    cycle[0].save(gif, save_all=True, append_images=cycle[1:], duration=per_frame, loop=0,
                  optimize=True, disposal=2)
    # The rank is written down beside the commit count it came from, so the table and the
    # chart read one source instead of each deciding for itself (2026-12-26 20:58: the
    # table said "unread" for repositories the chart had ranked).
    # The rank written down is the rank on the chart: over the repositories that are plotted,
    # since the clean ones are no longer on the axis (Irvan, app chat 2026-12-26 22:37).
    plotted_now, _zero = split_zero(rows)
    ranked = sorted(plotted_now, key=lambda r: (r["commits"] is None,
                                                -(r["commits"] or 0), r["repo"]))
    history["ranks"] = {row["repo"]: i + 1 for i, row in enumerate(ranked)}
    history["bubbles"] = {"frames": len(cycle), "unread": unread,
                          "seconds": round(len(cycle) * per_frame / 1000.0, 1),
                          "on": datetime.date.today().isoformat(),
                          "still": stamp_at(by_repo, still_index) if still_index is not None else "",
                          "plotted": plotted_still, "not_plotted": not_plotted}
    with open(args.history, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=1)
        f.write("\n")
    named = [getattr(i, "named", 0) for i in images]
    unnamed = sorted({name for i in images for name in getattr(i, "unnamed", [])})
    if longest < 2:
        print("bubbles: one frame (no repository has more than one point yet, so there is no "
              "trend to walk)")
    margins = [getattr(i, "margin", None) for i in images]
    margins = [m for m in margins if m is not None]
    print("bubbles: %d frame(s) (%d forward, then back), %d repositories, %d unread, "
          "names %d first / %d last; one axis for every frame, y %s..%s over %d rank(s), "
          "tightest margin %.1fpx; %s is %d bytes"
          % (len(cycle), len(images), len(rows), len(unread), named[0], named[-1],
             bounds["low"], bounds["top"], bounds["count"],
             min(margins) if margins else float("nan"), gif, os.path.getsize(gif)))
    if unnamed:
        print("bubbles: no free spot in the plot for %d name(s): %s"
              % (len(unnamed), ", ".join(unnamed)))
    return 0


def rows_at_index(rows, by_repo, k):
    """Every repository at its k-th point, holding its last value once it has no more."""
    out = []
    for row in rows:
        series = by_repo.get(row["repo"]) or []
        if not series:
            continue
        p = series[min(k, len(series) - 1)]
        if p.get("lines_covered") is None or not p.get("lines_total"):
            continue
        copy = dict(row)
        copy["coverage"] = p["lines"]
        copy["uncovered"] = max(0, p["lines_total"] - p["lines_covered"])
        out.append(copy)
    return out


def stamp_at(by_repo, k):
    """The time this frame shows: the latest run it puts on the plot."""
    stamps = []
    for series in by_repo.values():
        if series:
            stamps.append(series[min(k, len(series) - 1)].get("run_at"))
    return max([s for s in stamps if s] or [""])


def rows_for(rows, points, when):
    """The same repositories, with the coverage each had at this sample."""
    at = state_at(points, when)
    out = []
    for row in rows:
        p = at.get(row["repo"])
        if not p or p.get("lines_covered") is None or not p.get("lines_total"):
            continue
        copy = dict(row)
        copy["coverage"] = p["lines"]
        copy["uncovered"] = max(0, p["lines_total"] - p["lines_covered"])
        out.append(copy)
    return out


if __name__ == "__main__":
    sys.exit(main())
