#!/usr/bin/env python3
"""The bubble chart: coverage against activity, sized by code, coloured by language.

Irvan, app chat 2026-12-26 19:50, 19:54 and 19:55: a Gapminder-style bubble chart
as the page's first view. Vertical is coverage, horizontal is commits in the last
thirty days, bubble size is the lines of code the repository records, the bubble
itself is a pie of its languages in GitHub's own colours, and the ring around it is
the gate: green passing, red failing, grey for a gate with no point yet. It plays as
a looping GIF over every recorded sample, with the still frame beside it, and a grey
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

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

# 400 wide on purpose: that is the width a phone gives it, so the type is drawn at the
# size it is read at instead of being scaled down (Irvan's 411 by 891 view, 2026-12-26 20:27).
W, H = 400, 452
PLOT = (46, 58, 384, 330)          # left, top, right, bottom of the plot area
BAND = (46, 358, 392, 406)         # the grey band for the unmeasured
ACTIVITY_DAYS = 30

# GitHub's linguist colours, for the languages these repositories actually use.
LINGUIST = {
    "Kotlin": "#A97BFF", "Java": "#b07219", "Python": "#3572A5", "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a", "HTML": "#e34c26", "CSS": "#563d7c", "SCSS": "#c6538c",
    "Shell": "#89e051", "Dart": "#00B4AB", "Go": "#00ADD8", "Ruby": "#701516",
    "C": "#555555", "C++": "#f34b7d", "C#": "#178600", "Swift": "#F05138",
    "Rust": "#dea584", "PHP": "#4F5D95", "Dockerfile": "#384d54", "Makefile": "#427819",
    "Jupyter Notebook": "#DA5B0B", "Vue": "#41b883", "TeX": "#3D6117", "HCL": "#844FBA",
    "PowerShell": "#012456", "Batchfile": "#C1F12E", "Groovy": "#4298b8",
    "Objective-C": "#438eff", "Perl": "#0298c3", "R": "#198CE7", "Lua": "#000080",
    "Haskell": "#5e5086", "Elixir": "#6e4a7e", "Clojure": "#db5855", "Assembly": "#6E4C13",
    "CMake": "#DA3434", "Procfile": "#3B2F63", "AIDL": "#6F4E37", "JSON": "#8b8b8b",
    "Markdown": "#083fa1", "Gherkin": "#5B2063", "Jinja": "#a52a22", "Nix": "#7e7eff",
}
OTHER = "#8b8b8b"
PASSING, FAILING, NO_POINT = "#2c974b", "#cb2431", "#9a9a9a"
# Languages GitHub's palette does not name take a colour from this order, by name, so the same
# language is the same colour in every pie and in the key, and a new one is a new colour rather
# than the shared grey it used to fall into (Irvan, app chat 2026-12-27 00:13). None of these
# is OTHER, which is kept for a repository with no language data at all.
EXTRA_COLOURS = ("#7b3294", "#0b6e4f", "#b5651d", "#1f6feb", "#8a6d3b", "#a4243b",
                 "#2f4858", "#6a4c93", "#4f772d", "#9c6644", "#4361ee", "#ad1457")


def palette_for(counts):
    """One fixed colour per language: GitHub's, or the next of EXTRA_COLOURS by name."""
    palette, spare = {}, list(EXTRA_COLOURS)
    taken = {LINGUIST[name] for name in counts if name in LINGUIST}
    for name in sorted(counts):
        if name in LINGUIST:
            palette[name] = LINGUIST[name]
            continue
        for colour in spare:
            if colour not in taken:
                palette[name] = colour
                taken.add(colour)
                break
        else:
            # More unnamed languages than spare colours: reuse in order rather than crash, and
            # the key still names every language it drew.
            palette[name] = EXTRA_COLOURS[sorted(counts).index(name) % len(EXTRA_COLOURS)]
    return palette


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


def language_key(counts, palette, with_no_data=False):
    """The key: every language in the data, biggest first, with the colour it is drawn in."""
    key = [(name, palette[name]) for name in sorted(counts, key=lambda n: -counts[n])]
    if with_no_data:
        key = key + [("no language data", OTHER)]
    return key


def slices(langs, palette=None):
    """The pie: (colour, fraction) for each language, largest first.

    The colour comes from the palette, which is one fixed colour per language, so a slice and
    its key entry can never disagree. Without a palette the GitHub table is used, which is what
    a caller with no key to match is asking for.
    """
    total = sum(v for v in langs.values() if isinstance(v, (int, float)) and v > 0)
    if not total:
        return [(OTHER, 1.0)]
    parts = sorted(((k, v) for k, v in langs.items() if v > 0), key=lambda kv: -kv[1])
    if palette is None:
        return [(LINGUIST.get(name, OTHER), value / total) for name, value in parts]
    return [(palette.get(name, OTHER), value / total) for name, value in parts]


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
        for colour, fraction in parts:
            end = start + 360.0 * fraction
            draw.pieslice(box, start=start, end=end, fill=colour)
            start = end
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


def frame(rows, when, legend, unmeasured, ring_for, counts_on=None):
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f, fb, small = font(11), font(12, bold=True), font(9)
    plotted, at_zero = split_zero(rows)
    # Layout from the bottom up: the two boxes sit under the plot and the plot takes what is
    # left, so a long list in either box cannot push a bubble off the picture (Irvan, app
    # chat 2026-12-26 22:37: the clean repositories get their own box above the unmeasured
    # one, and the chart is left to the repositories that carry debt).
    band_lines = _wrap_names(d, unmeasured, small, W - 46 - 12, 4)
    zero_lines = _wrap_names(d, [r["repo"] for r in sorted(at_zero, key=lambda r: r["repo"])],
                             small, W - 46 - 12, 4)
    key_rows = legend_rows(d, legend, small, W - 8)
    legend_top = H - 8 - 11 * len(key_rows)
    # A box with no names in it is a heading saying nothing, so it is not drawn at all
    # (Irvan, app chat 2026-12-27 00:42: cetakan wrote its first point, and the unmeasured list
    # went empty under its own heading).
    box_bottom = legend_top - 4
    band = zero = None
    if band_lines:
        band = (46, box_bottom - (16 + 11 * len(band_lines) + 4), 392, box_bottom)
        box_bottom = band[1] - 4
    if zero_lines:
        zero = (46, box_bottom - (16 + 11 * len(zero_lines) + 4), 392, box_bottom)
        box_bottom = zero[1] - 4
    left, top, right = PLOT[0], PLOT[1], PLOT[2]
    # The rank ticks and their caption sit under the plot, above the boxes and the language key,
    # and the plot gives them as many rows as they need.
    bottom = min(box_bottom - 28, legend_top - 30)
    d.text((8, 6), "Uncovered lines against activity", font=font(14, bold=True), fill="#111")
    d.text((8, 26), "activity rank across, busiest at the left, bubble size = lines of code",
           font=small, fill="#555")
    d.text((left + 26, 40), "uncovered lines (square-root scale)", font=small, fill="#555")
    if when:
        stamp = when.replace("T", " ").replace("Z", " UTC")
        d.text((W - 8 - d.textlength(stamp, font=small), 10), stamp, font=small, fill="#333")
    if counts_on:
        note = "commits read %s" % counts_on
        d.text((W - 8 - d.textlength(note, font=small), 40), note, font=small, fill="#777")
    # The axis is uncovered lines, zero at the bottom, on a square-root scale: a linear
    # one squashes every repository but the largest into the baseline, and the scale is
    # said on the axis itself so nobody reads it as linear (Irvan, app chat 2026-12-26 20:24).
    # Repositories with nothing uncovered are not plotted at all: they are named in their own
    # box under the chart, with the count, because a bubble at zero says nothing and twenty of
    # them flattened the plot (Irvan, app chat 2026-12-26 21:21 and 22:37).
    top_uncovered = max([r["uncovered"] for r in plotted] + [1])
    # The axis starts at the lowest plotted value, not at zero: since the repositories with
    # nothing uncovered left the plot, nothing is drawn at zero and a zero tick labels empty
    # space (Irvan, app chat 2026-12-26 23:59). A zero comes back if a repository with nothing
    # uncovered is ever plotted again.
    low_uncovered = min([r["uncovered"] for r in plotted]) if plotted else 0
    span_uncovered = float(top_uncovered - low_uncovered) or 1.0

    def y_uncovered(value):
        return bottom - (bottom - top) * math.sqrt(
            max(0.0, (value - low_uncovered) / span_uncovered))
    ticks = [t for t in (1, 10, 100, 1000, 10000) if low_uncovered <= t <= top_uncovered]
    if low_uncovered == 0:
        ticks.insert(0, 0)
    if top_uncovered not in ticks:
        ticks.append(top_uncovered)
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
    count = max(1, len(plotted))
    # Ticks across the range, so every bubble has a mark under it, and one caption for
    # what the axis is (Irvan, app chat 2026-12-26 21:19: the axis had two ends and nothing
    # in between).
    tick_ranks = sorted({1, max(1, (count + 1) // 2), count})
    for rank in tick_ranks:
        x = left + (right - left) * ((rank - 1) / float(max(1, count - 1)))
        d.line([x, bottom, x, bottom + 3], fill="#c9c9c9")
        label = str(rank)
        d.text((x - d.textlength(label, font=small) / 2.0, bottom + 6), label,
               font=small, fill="#666")
    d.text((left, bottom + 18), "rank by commits, busiest at the left", font=small, fill="#666")

    # Ranked on the same thirty-day commit count, ties by name, so a bubble does not
    # move between frames for no reason.
    for i, row in enumerate(sorted(plotted, key=lambda r: (-r["commits"], r["repo"]))):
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
    # measured at the size the label is drawn at, a label shrinks to a readable floor, and it
    # hides rather than overlap. The ring is the gate and is never covered.
    boxes = []
    circles = [(row["xy"][0], row["xy"][1], row["xy"][2]) for row in plotted]

    order = sorted(plotted, key=lambda r: (-r["lines_total"], r["repo"]))
    named = 0
    keyed = []
    for row in order:
        x, y, r = row["xy"]
        got = place_label(row["repo"], x, y, r, boxes, circles, bounds=(left, top, right, bottom))
        if not got:
            # Every repository keeps a mark and a name: when no spot is free the bubble takes a
            # number and the name goes in the key under the chart, which loses nothing.
            keyed.append(row)
            continue
        size, box, anchor = got
        boxes.append(box)
        cx, cy = (box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0
        if math.hypot(cx - x, cy - y) > r + 8:
            a, b = leader(x, y, r, box)
            # A leader that would cross another bubble is not drawn, and the name goes with
            # it: a line through a pie reads as a slice (Irvan, app chat 2026-12-26 21:19).
            if any(_segment_hits_circle(a, b, other) for other in circles
                   if other[:2] != (x, y)):
                boxes.pop()
                continue
            d.line([a, b], fill="#b9b9b9")
        d.text((anchor[0], anchor[1]), row["repo"], font=font(size), fill="#111")
        named += 1
    # A numbered key for any name that could not be placed: the bubble keeps its mark, the
    # number ties it to the name, and nothing is dropped (Irvan, app chat 2026-12-26 23:56).
    if keyed:
        for i, row in enumerate(keyed, 1):
            x, y, r = row["xy"]
            d.ellipse([x - 5, y - 5, x + 5, y + 5], fill="#111")
            label = str(i)
            d.text((x - d.textlength(label, font=small) / 2.0, y - 5), label,
                   font=small, fill="white")
        lines, current = [], ""
        for i, row in enumerate(keyed, 1):
            item = "%d %s" % (i, row["repo"])
            candidate = (current + "  " + item) if current else item
            if d.textlength(candidate, font=small) > 200:
                lines.append(current)
                current = item
            else:
                current = candidate
        if current:
            lines.append(current)
        block_w = min(200, max([int(d.textlength(l, font=small)) for l in lines] or [60])) + 10
        block_h = 12 + 10 * len(lines)
        # The key is always drawn: it takes the free spot with the fewest things under it, so a
        # crowded frame cannot make it disappear and take the names with it.
        best, best_score = None, None
        for bx, by in ((left + 2, top + 2), (right - block_w - 2, top + 2),
                       (left + 2, bottom - block_h - 2),
                       (right - block_w - 2, bottom - block_h - 2),
                       (left + 2, (top + bottom) / 2 - block_h / 2),
                       (right - block_w - 2, (top + bottom) / 2 - block_h / 2)):
            box = (bx, by, bx + block_w, by + block_h)
            score = 0
            for (cx2, cy2, cr2) in circles:
                if box[0] - cr2 < cx2 < box[2] + cr2 and box[1] - cr2 < cy2 < box[3] + cr2:
                    score += 1
            for b2 in boxes:
                if not (b2[2] < box[0] or b2[0] > box[2] or b2[3] < box[1] or b2[1] > box[3]):
                    score += 1
            if best_score is None or score < best_score:
                best, best_score = box, score
            if score == 0:
                break
        if best is not None:
            box = best
            d.rectangle(box, fill="white", outline="#e2e2e2")
            d.text((box[0] + 4, box[1] + 1), "key:", font=small, fill="#444")
            for j, line in enumerate(lines):
                d.text((box[0] + 4, box[1] + 11 + 10 * j), line, font=small, fill="#333")
    # Two boxes under the chart, same shape: the clean repositories first, then the ones with
    # a gate and nothing measured. The clean box says the count and names them, so a reader
    # knows at a glance that those are the ones with nothing left to fix.
    drawn_boxes = []
    for box, heading, lines in (
            (zero, "%d at 0 uncovered - nothing left to fix:" % len(at_zero), zero_lines),
            (band, "Not measured yet - has a gate, no point recorded:", band_lines)):
        if box is None:
            continue
        drawn_boxes.append(heading)
        d.rectangle(box, fill="#f2f2f2", outline="#dcdcdc")
        d.text((box[0] + 6, box[1] + 3), heading, font=small, fill="#444")
        for i, line in enumerate(lines):
            text = line if i < len(lines) - 1 else line
            d.text((box[0] + 6, box[1] + 16 + 11 * i), text, font=small, fill="#666")
    # The language key: every language in the data, one fixed colour each, wrapped into as many
    # rows as it takes. Six of twelve used to be named, so half the pie colours had no entry
    # (Irvan, app chat 2026-12-27 00:13).
    d.text((8, legend_top + 1), "languages:", font=small, fill="#444")
    for i, row in enumerate(key_rows):
        y = legend_top + 11 * i
        for name, colour, x in row:
            d.rectangle([x, y, x + 8, y + 8], fill=colour)
            d.text((x + 11, y - 1), name, font=small, fill="#444")
    img.named = named
    img.boxes = drawn_boxes
    return img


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
    counts = {}
    for repo in latest:
        for name, n in (((languages.get(repo) or {}).get("bytes")) or {}).items():
            counts[name] = counts.get(name, 0) + n
    palette = palette_for(counts)
    rows, unread = [], []
    for repo, p in sorted(latest.items()):
        commits, capped = activity_of(get, args.owner, repo, activity)
        langs = languages_of(get, args.owner, repo, languages)
        if commits is None:
            unread.append("%s (commits unread)" % repo)
            continue
        if langs is None:
            unread.append("%s (languages unread)" % repo)
            continue
        covered, total = p.get("lines_covered"), p.get("lines_total")
        if covered is None or not total:
            unread.append("%s (no line counts recorded, so nothing to place)" % repo)
            continue
        rows.append({"repo": repo, "commits": commits, "capped": capped,
                     "coverage": p["lines"], "lines_total": total,
                     "uncovered": max(0, total - covered), "parts": slices(langs, palette)})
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

    # Every language in the data, biggest first, plus a grey entry when a repository has no
    # language data at all: a pie is never a colour the key does not name.
    legend = language_key(counts, palette,
                          with_no_data=any(not r["parts"] or r["parts"] == [(OTHER, 1.0)]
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
    images = [frame(rows_at_index(rows, by_repo, k), stamp_at(by_repo, k),
                    legend, unmeasured, ring_for, counts_on)
              for k in times] if times else []
    if not images:
        images = [frame(rows, "", legend, unmeasured, ring_for, counts_on)]
    images = distinct_frames(images)
    still = os.path.join(args.out, "coverage-bubbles.png")
    gif = os.path.join(args.out, "coverage-bubbles.gif")
    images[0].save(still)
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
    ranked = sorted(plotted_now, key=lambda r: (-r["commits"], r["repo"]))
    history["ranks"] = {row["repo"]: i + 1 for i, row in enumerate(ranked)}
    history["bubbles"] = {"frames": len(cycle), "unread": unread,
                          "seconds": round(len(cycle) * per_frame / 1000.0, 1),
                          "on": datetime.date.today().isoformat()}
    with open(args.history, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=1)
        f.write("\n")
    named = [getattr(i, "named", 0) for i in images]
    if longest < 2:
        print("bubbles: one frame (no repository has more than one point yet, so there is no "
              "trend to walk)")
    print("bubbles: %d frame(s) (%d forward, then back), %d repositories, %d unread, "
          "names %d first / %d last; "
          "%s is %d bytes"
          % (len(cycle), len(images), len(rows), len(unread), named[0], named[-1], gif,
             os.path.getsize(gif)))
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
