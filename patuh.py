#!/usr/bin/env python3
"""patuh - cross-project consistency checker for irvan-putra's app family.

Catches drift from the conventions Irvan approved (conventions.json) and from
each project's approved baseline (projects.json, or a repo's own patuh.json).
It reports; it never modifies a project.

What it CAN check (structural, from source metadata and image pixels):
  version alignment across build config, release tag, APK filename, gallery
  card and the icon's version badge; com.vanipy.* package IDs; declared
  Android permissions vs baseline; launcher label style; the single-variant
  launcher icon rule (exactly one 192px full-color drawable at
  res/drawable/ic_launcher.png; no density mipmap ladder, no adaptive icon
  XML, no monochrome layer) and the icon geometry of the shared family
  (rounded corner, full-width bottom strip, badge text equals the version,
  art inside the round-mask safe circle);
  release artifacts and GitHub's asset digests; the gallery catalog agreeing
  with the releases; repo hygiene (public, README, commit author; the license check was removed 2026-11-24 at the owner's request);
  that no commit on any branch carries an identity this family does not know
  (his verified addresses, the third parties recorded in conventions.json and
  bots pass, everything else fails); and that every repository carries the two
  push-guard files, byte-identical to patuh's own, that set the commit
  identity and refuse a push that does not carry it.

What it CANNOT check: that art looks right, that an app works, that wording
is good, or that an adaptive/custom icon renders correctly on a launcher.
Those stay REVIEW items for a human with screenshots. Pixel checks compare
geometry and text, not taste.

Exit code: 0 = no FAIL findings, 1 = at least one FAIL, 2 = usage error.
CLEAN in the report means every check that ran passed; skipped checks are
listed, so a clean run with skips says so.

Requirements: Python 3.8+, git. Icon pixel checks need Pillow exactly
12.3.0 and the pinned DejaVu Sans Bold (fonts/, sha256-checked on load);
without them those checks report SKIP, not pass.
"""
import argparse
import base64
import datetime
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from collections import Counter

REPO_DIR = os.path.dirname(os.path.abspath(__file__))
GH_API = "https://api.github.com"
GH_TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")


# ---------------------------------------------------------------- findings
FAIL, WARN, REVIEW, SKIP, PASS, INFO = "FAIL", "WARN", "REVIEW", "SKIP", "PASS", "INFO"


class Report:
    def __init__(self):
        self.rows = []  # (project, severity, check_id, message)

    def add(self, project, severity, check_id, message):
        # A read refused for the run's rate limit is not drift: the check could
        # not look. It reports SKIP with the reason, and the run says once that
        # the limit is why.
        # "Not measured", not "not judged": a read that was refused never looked, so there is
        # no judgement to record and the line must not be read as a finding about the thing it
        # could not read (main, 2026-12-30 21:01).
        if severity == FAIL and RATE_LIMIT["hit"] and "403" in str(message):
            severity = SKIP
            message = "%s (not measured: %s)" % (message, RATE_LIMIT["detail"])
        self.rows.append((project, severity, check_id, message))

    def counts(self):
        c = Counter(s for _, s, _, _ in self.rows)
        return c

    def text(self):
        out = []
        cur = None
        for proj, sev, cid, msg in self.rows:
            if proj != cur:
                out.append("")
                out.append("== %s ==" % proj)
                cur = proj
            out.append("%-6s %-22s %s" % (sev, cid, msg))
        c = self.counts()
        out.append("")
        line = ("summary: %d pass, %d info, %d skip, %d review, %d warn, %d fail"
                % (c[PASS], c[INFO], c[SKIP], c[REVIEW], c[WARN], c[FAIL]))
        # A count taken while reads were being refused is a floor, not a total: on 28 December
        # 2026 a run reported 383 fails with 233 skips, 27 of them the release read answering
        # "403: budget floor", and nothing on the line said a quarter of the run saw nothing.
        if any(cid == "rate-limit" for _, _, cid, _ in self.rows):
            line += (" (a floor, not a total: reads were refused at the budget floor, so this is "
                     "what the run could see)")
        out.append(line)
        out.append("NOT CLEAN" if c[FAIL] else "INCOMPLETE" if c[SKIP] or c[REVIEW] else "WARNINGS" if c[WARN] else "CLEAN")
        if c[SKIP] or c[REVIEW]:
            out.append("(skips/reviews above mean parts were not verified)")
        return "\n".join(out)


# ---------------------------------------------------------------- helpers
# One read per URL per run. Every check that reads the same issues, tree or
# file pays for it once: on 2026-12-26 the audit added several per-repository
# checks that ask the same questions, and the run's own token ran out of
# requests eight minutes in, after which every check failed closed with 403.
# Caching the reads keeps the call count near the number of distinct questions.
_API_CACHE = {}

# Set when GitHub refuses a read because the run's token has spent its limit.
# A refused read is not drift: on 2026-12-26 the audit hit the limit eight
# minutes in and reported 540 FAILs, every one of them "403: Forbidden" from a
# check that simply could not look. Those rows become SKIP, and the run says
# once, loudly, that the limit was the reason.
RATE_LIMIT = {"hit": False, "detail": ""}

# The floor the run stops reading at, so the deploy that follows it is never starved.
# On 2026-12-27 the report-page run spent the installation's whole hourly budget on the
# audit and then configure-pages answered "API rate limit exceeded for installation", so
# the page could not publish at all (11:30Z). The audit stops opening new reads once the
# remaining count reaches the floor and says so: a check that was not judged is a SKIP
# with the reason, never a silent pass. The floor is small enough to leave the deploy's
# handful of calls and large enough that the audit can finish its last check.
BUDGET = {"remaining": None,
          "reset": None,
          "floor": int(os.environ.get("PATUH_BUDGET_FLOOR") or 300),
          "stopped": 0}


def _window_time(epoch=None):
    """The rate-limit window's reset as the time a person reads.

    GitHub sends the reset as epoch seconds, and "it resets at 1700000000" is not a time
    anybody reads. An epoch that cannot be read says nothing rather than printing a number
    that means nothing, and the caller then says the window is not named.
    """
    if epoch in (None, ""):
        return ""
    try:
        when = datetime.datetime.fromtimestamp(int(float(epoch)), datetime.timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _budget_detail(epoch=None):
    """What a refused read says, in one sentence: the budget is spent, and when it turns.

    main, 2026-12-30 21:01: "When a step is refused for budget, its output must say 'not
    measured: API budget spent, window resets at <time>' and not read like a finding."
    """
    window = _window_time(epoch)
    if window:
        return "API budget spent, window resets at %s" % window
    return "API budget spent, and the window is not named"


def _note_budget(headers):
    """Remember how many requests the installation has left, from any response.

    GitHub sends the count on every answer, so the floor costs no call of its own. A
    header that is missing leaves the last known value alone: not knowing is not a reason
    to stop reading.
    """
    try:
        remaining = (headers or {}).get("x-ratelimit-remaining")
        reset = (headers or {}).get("x-ratelimit-reset")
    except Exception:
        remaining, reset = None, None
    if reset is not None:
        BUDGET["reset"] = reset
    if remaining is None:
        return
    try:
        BUDGET["remaining"] = int(str(remaining).strip())
    except (TypeError, ValueError):
        return


def _note_rate_limit(e):
    """True when this HTTP error is GitHub's rate limit rather than a refusal."""
    try:
        headers = getattr(e, "headers", None) or {}
        remaining = str(headers.get("x-ratelimit-remaining", "")).strip()
        reset = str(headers.get("x-ratelimit-reset", "")).strip()
    except Exception:
        remaining, reset = "", ""
    if remaining == "0" or getattr(e, "code", None) == 429:
        RATE_LIMIT["hit"] = True
        RATE_LIMIT["detail"] = _budget_detail(reset)
        return True
    return False


# Across runs: a repository that has not been pushed since the last run costs
# nothing. The key carries the repository's last push, so a new push re-reads
# everything that repository has, and an unchanged one is answered from the
# cache. Without this, every new per-repository check costs a request per
# repository per run, and the account only grows.
REPO_PUSHED = {}          # repo name -> pushed_at, filled from the owner listing
_FILE_CACHE = {}          # (url, pushed_at) -> parsed body, loaded from the run cache
_CACHE_DOC = None         # the whole cache file, so the new entries are saved with it


def _cross_run_key(url):
    """The cache key for a per-repository read, or None when it must be read."""
    m = re.search(r"/repos/[^/]+/([^/]+)/(?:contents|git/trees|commits)", url or "")
    if not m:
        return None
    pushed = REPO_PUSHED.get(m.group(1))
    if not pushed:
        return None
    return (url, pushed)


def _cached(key, read):
    if key in _API_CACHE:
        return _API_CACHE[key]
    cross = _cross_run_key(key[1]) if key and key[0] == "get" else None
    if cross is not None and cross in _FILE_CACHE:
        _API_CACHE[key] = _FILE_CACHE[cross]
        return _API_CACHE[key]
    value = read()
    _API_CACHE[key] = value
    if cross is not None:
        _FILE_CACHE[cross] = value
    return value


def load_file_cache(cache):
    """The per-repository reads remembered from earlier runs."""
    global _CACHE_DOC
    _CACHE_DOC = cache if isinstance(cache, dict) else {}
    for url, pushed, body in (_CACHE_DOC.get("repo_reads") or []):
        _FILE_CACHE[(url, pushed)] = body


def save_file_cache(cache):
    """Write back the per-repository reads, newest last, capped so it stays small."""
    if not isinstance(cache, dict):
        return
    rows = [[url, pushed, body] for (url, pushed), body in _FILE_CACHE.items()]
    cache["repo_reads"] = rows[-4000:]


def api_get(url):
    def read():
        # The floor first: a read that would take the last requests is not made, and the
        # check that wanted it reports SKIP with the reason rather than a FAIL it cannot
        # support. A refused read here is the same shape as a refused read from GitHub.
        if BUDGET["remaining"] is not None and BUDGET["remaining"] <= BUDGET["floor"]:
            BUDGET["stopped"] += 1
            RATE_LIMIT["hit"] = True
            RATE_LIMIT["detail"] = _budget_detail(BUDGET["reset"])
            raise urllib.error.HTTPError(url, 403, "403: budget floor", {}, None)
        req = urllib.request.Request(url, headers={"User-Agent": "patuh",
                                                   "Accept": "application/vnd.github+json"})
        if GH_TOKEN:
            req.add_header("Authorization", "Bearer " + GH_TOKEN)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                _note_budget(getattr(r, "headers", None))
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            _note_budget(getattr(e, "headers", None))
            _note_rate_limit(e)
            raise
    return _cached(("get", url), read)


def api_post(url, payload, token):
    # A read sent as POST (GraphQL) is cached too; a mutation never is.
    query = str((payload or {}).get("query") or "")
    is_read = query.lstrip().startswith("query")

    def read():
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer " + token,
                     "Content-Type": "application/json",
                     "User-Agent": "patuh-check"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    if not is_read:
        return read()
    return _cached(("post", url, json.dumps(payload, sort_keys=True)), read)


def api_get_public(url):
    """Read a public file with no credential at all.

    The workflow's own token is scoped to this repository, so a public file in
    another owner repository answers 403 to it while an anonymous request reads
    it fine. Irvan, app chat 2026-12-26 11:14: try the public route before a
    token exists; patuh holds no secret and a cross-repository token is not on
    the table.
    """
    req = urllib.request.Request(url, headers={"User-Agent": "patuh",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "patuh"})
    if GH_TOKEN and "api.github.com" in url:
        req.add_header("Authorization", "Bearer " + GH_TOKEN)
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def ensure_clone(owner, repo, workdir, offline, cache_repo=None):
    dest = os.path.join(workdir, repo)
    if os.path.isdir(os.path.join(dest, ".git")):
        return dest
    if offline and cache_repo:
        return cache_repo
    subprocess.run(["git", "clone", "-q", "--depth", "1",
                    "https://github.com/%s/%s" % (owner, repo), dest], check=True)
    return dest


def remote_head(owner, repo):
    """The repository's default-branch commit, read with git ls-remote.

    One small request per repository, no API quota. None when it cannot be
    read, which only turns the unchanged-commit skip off for that repository:
    the checks then run as they always did."""
    try:
        out = subprocess.run(["git", "ls-remote",
                              "https://github.com/%s/%s" % (owner, repo), "HEAD"],
                             capture_output=True, text=True, timeout=60,
                             check=True).stdout.strip()
    except Exception:
        return None
    return out.split()[0] if out else None


def source_key(conv, proj, head):
    """What a source check depends on: the commit, the rules and the checker.

    Any change to one of the three has to re-run the checks, so the key is a
    hash of all three and never of the commit alone. None when the commit could
    not be read."""
    if not head:
        return None
    h = hashlib.sha256()
    h.update(head.encode())
    h.update(json.dumps(conv, sort_keys=True).encode())
    h.update(json.dumps(proj, sort_keys=True).encode())
    try:
        with open(os.path.abspath(__file__), "rb") as f:
            h.update(f.read())
    except OSError:
        return None
    return h.hexdigest()


def load_cache(path):
    """The unchanged-work cache, or None when no path was given.

    A missing or unreadable file is an empty cache, never an error: the worst
    it can cost is one run that checks everything again."""
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_cache(path, cache):
    if not path or cache is None:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cache, f, indent=2, sort_keys=True)
            f.write("\n")
    except OSError as e:
        print("cache not saved: %s" % e, file=sys.stderr)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def find_file(root, *candidates):
    for rel in candidates:
        p = os.path.join(root, rel)
        if os.path.isfile(p):
            return p
    return None


def read(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def parse_gradle(path):
    """applicationId and versionName as the build file writes them.

    The version comes back as written, whatever it is. Whether it is three
    numbers is check_module's decision, and its only one: when this function
    also refused anything else, the refusal here could never be seen and the
    one there could never be reached.
    """
    text = read(path)
    app_id = None
    m = re.search(r"applicationId\s*=?\s*\(?\s*[\"']([^\"']+)[\"']", text)
    if m:
        app_id = m.group(1)
    version = None
    m = re.search(r"versionName\s*=?\s*\(?\s*[\"']([^\"'\s()]+)[\"']", text)
    if m:
        version = m.group(1)
    else:  # versionName((project.findProperty(...) ?: '1.2.3') as String) style
        m = re.search(r"versionName.*?\?:\s*[\"']([^\"'\s()]+)[\"']", text)
        if m:
            version = m.group(1) + " (default)"
        else:  # versionName = someProperty, defined earlier in the same file
            m = re.search(r"versionName\s*=\s*([A-Za-z_][A-Za-z0-9_]*)", text)
            if m:
                ident = re.escape(m.group(1))
                m2 = re.search(r"(?:val\s+|def\s+)?" + ident + r"\s*=\s*[\"']([^\"'\s()]+)[\"']", text)
                if m2:
                    version = m2.group(1)
    return app_id, version


def manifest_facts(path):
    text = read(path)
    # A uses-permission with tools:node="remove" is an instruction to the
    # manifest merger to DROP a library-contributed permission, not to ship
    # it; the element may wrap onto a second line before the tools attribute.
    text = re.sub(r"<uses-permission\b[^>]*tools:node=\"remove\"[^>]*/?>", "", text)
    perms = sorted(set(re.findall(r"uses-permission[^>]*android:name=\"([^\"]+)\"", text)))
    m = re.search(r"android:label=\"([^\"]+)\"", text)
    label = m.group(1) if m else None
    m = re.search(r"android:icon=\"([^\"]+)\"", text)
    icon = m.group(1) if m else None
    return perms, label, icon


def resolve_string(clone, module, ref):
    if not ref or not ref.startswith("@string/"):
        return ref
    name = ref.split("/", 1)[1]
    vals = os.path.join(clone, module, "src", "main", "res", "values")
    if os.path.isdir(vals):
        for fn in os.listdir(vals):
            if fn.endswith(".xml"):
                m = re.search(r"<string name=\"%s\">([^<]+)</string>" % re.escape(name),
                              read(os.path.join(vals, fn)))
                if m:
                    return m.group(1)
    return ref


# ---------------------------------------------------------------- icon pixels
_PIL = None


def pil():
    global _PIL
    if _PIL is None:
        try:
            import PIL
            from PIL import Image, ImageDraw, ImageFont
            if PIL.__version__ != "12.3.0":
                _PIL = ("bad-version", PIL.__version__)
            else:
                _PIL = ("ok", Image, ImageDraw, ImageFont)
        except ImportError:
            _PIL = ("missing", None)
    return _PIL


def _cdist(a, b):
    return sum((a[i] - b[i]) ** 2 for i in range(3)) ** 0.5


_BADGE_CHARS = "0123456789."
_glyph_cache = {}


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _candidate_glyph(ch, size, conv, font_path):
    """One badge character rendered through the family's exact pipeline."""
    key = (ch, size)
    if key in _glyph_cache:
        return _glyph_cache[key]
    _, Image, ImageDraw, ImageFont = pil()
    big = 768
    m = Image.new("L", (big, big), 0)
    d = ImageDraw.Draw(m)
    f = ImageFont.truetype(font_path, int(big * conv["text_size"]))
    d.text((big / 2, (int(big * conv["strip_top"]) + big) / 2), ch, font=f, fill=255, anchor="mm")
    m = m.resize((size, size), Image.LANCZOS)
    mm = m.load()
    pts = set((x, y) for y in range(size) for x in range(size) if mm[x, y] > 100)
    _glyph_cache[key] = pts
    return pts


def _iou_centered(a, b):
    """IoU with b kept at its rendered size and its bbox center aligned to a's."""
    ax0, ay0, ax1, ay1 = _bbox(a)
    bx0, by0, bx1, by1 = _bbox(b)
    dx = int(round((ax0 + ax1) / 2 - (bx0 + bx1) / 2))
    dy = int(round((ay0 + ay1) / 2 - (by0 + by1) / 2))
    bb = set((x + dx, y + dy) for (x, y) in b)
    inter = len(a & bb)
    union = len(a | bb)
    return inter / union if union else 0


def read_badge(tmask, size, conv, font_path):
    """Segment the badge text mask into glyphs and classify each against the
    pinned font's digits and period. Returns (string, min glyph IoU), or
    (None, confidence) when segmentation found no glyphs. Deterministic:
    same pixels in, same reading out."""
    cols = {}
    for (x, y) in tmask:
        cols.setdefault(x, []).append(y)
    if not cols:
        return None, 0.0
    xs = sorted(cols)
    groups = [[xs[0]]]
    for x in xs[1:]:
        if x - groups[-1][-1] <= 1:
            groups[-1].append(x)
        else:
            groups.append([x])
    out = []
    worst = 1.0
    for g in groups:
        pts = set((x, y) for x in g for y in cols[x])
        scored = [(c, _iou_centered(pts, _candidate_glyph(c, size, conv, font_path)))
                  for c in _BADGE_CHARS]
        best, score = max(scored, key=lambda cs: cs[1])
        out.append(best)
        worst = min(worst, score)
    if worst < 0.4:
        return None, worst
    return "".join(out), worst


def icon_pixel_checks(img, version, conv, font_path):
    """The family geometry suite. Returns list of (ok, check_id, message).

    Calibrated 2026-11-17 against all eleven approved family icons plus the
    rejected Tumbuh 0.1.0 icon (which this suite fails, as intended).
    """
    status = pil()
    if status[0] != "ok":
        return [(None, "icon-pixels", "SKIP: Pillow 12.3.0 not available")]
    _, Image, ImageDraw, ImageFont = status
    strip_top = conv["strip_top"]
    tol = conv["strip_top_tolerance"]
    safe_r = conv["safe_radius"]
    text_size = conv["text_size"]
    im = img.convert("RGBA")
    w, h = im.size
    px = im.load()
    out = []

    # full color: the family ships one full-color drawable; a grayscale or
    # monochrome render is not it
    sv = conv.get("single_variant", {})
    min_chroma = sv.get("full_color_min_chroma", 30)
    min_frac = sv.get("full_color_min_fraction", 0.05)
    n_opaque = n_color = 0
    for yy in range(0, h, 2):
        for xx in range(0, w, 2):
            p = px[xx, yy]
            if p[3] > 200:
                n_opaque += 1
                if max(p[0], p[1], p[2]) - min(p[0], p[1], p[2]) > min_chroma:
                    n_color += 1
    frac_color = n_color / n_opaque if n_opaque else 0.0
    out.append((frac_color >= min_frac, "icon-fullcolor",
                "%.1f%% of opaque pixels are colorful (full-color rule, need >= %.0f%%)"
                % (frac_color * 100, min_frac * 100)))

    # rounded corner: measure first opaque row down the x=1 edge
    y = 0
    while y < h and px[1, y][3] < 10:
        y += 1
    r = y / h
    out.append((0.08 <= r <= 0.25 and px[1, 1][3] < 10,
                "icon-corner", "rounded corner radius %.3f (family ~0.15 at this edge)" % r))

    # strip top: strongest full-width row transition in 0.65..0.85 of height
    best = None
    for yy in range(int(h * 0.65), int(h * 0.85)):
        diff = sum(1 for x in range(2, w - 2, 2) if px[x, yy][:3] != px[x, yy - 1][:3])
        if best is None or diff > best[1]:
            best = (yy, diff)
    cols = len(range(2, w - 2, 2))
    if not best or best[1] / cols < 0.8:
        out.append((False, "icon-strip", "no full-width strip edge found - not the family badge"))
        return out
    y0 = best[0] + 1
    out.append((abs(y0 / h - strip_top) <= tol, "icon-strip-top",
                "strip top at %.3f of height (want %.2f +/- %.2f)" % (y0 / h, strip_top, tol)))
    ym = (y0 + h) // 2
    dom = Counter(px[x, yy][:3] for yy in range(y0 + 3, h - 2)
                  for x in range(0, w, 2)).most_common(1)[0][0]
    width_ok = True
    for yy in (y0 + 3, ym):
        cov = sum(1 for x in range(w) if px[x, yy][3] > 10) / w
        if cov < 0.95:
            out.append((False, "icon-strip-width", "strip row %d only %.0f%% opaque" % (yy, cov * 100)))
            width_ok = False
            break
    if width_ok:
        out.append((True, "icon-strip-width", "strip spans full width"))

    # badge text pixels: far from the strip color, clustered near one text color
    far = Counter()
    for yy in range(y0 + 3, h - 2):
        for x in range(0, w, 2):
            p = px[x, yy]
            if p[3] > 200 and _cdist(p[:3], dom) > 80:
                far[(p[0] // 48, p[1] // 48, p[2] // 48)] += 1
    if not far:
        out.append((False, "icon-badge-text", "no badge text pixels found"))
        return out
    b = far.most_common(1)[0][0]
    tc = (b[0] * 48 + 24, b[1] * 48 + 24, b[2] * 48 + 24)
    band = w * (h - y0)
    tmask = set()
    for yy in range(y0 + 3, h - 2):
        for x in range(w):
            p = px[x, yy]
            if p[3] > 200 and _cdist(p[:3], dom) > 80 and _cdist(p[:3], tc) < 100:
                tmask.add((x, yy))
    frac = len(tmask) / band
    out.append((0.002 <= frac <= 0.40, "icon-badge-text", "badge text covers %.1f%% of strip" % (frac * 100)))

    if version and w >= 144:
        # read the badge characters with the pinned font and compare to the version
        if not os.path.isfile(font_path):
            out.append((None, "icon-badge-version", "SKIP: pinned font missing at %s" % font_path))
        elif hashlib.sha256(open(font_path, "rb").read()).hexdigest() != conv["font_sha256"]:
            out.append((False, "icon-badge-version", "pinned font sha256 mismatch"))
        else:
            read_str, confidence = read_badge(tmask, w, conv, font_path)
            if read_str is None:
                out.append((None, "icon-badge-version",
                            "SKIP: badge text unreadable at this size (confidence %.2f)" % confidence))
            elif read_str == version:
                out.append((True, "icon-badge-version",
                            "badge reads %s (character confidence %.2f)" % (version, confidence)))
            else:
                out.append((False, "icon-badge-version",
                            "badge reads %r but version is %s" % (read_str, version)))

    # art above the strip stays inside the round-mask safe circle
    bg = Counter(px[x, yy][:3] for yy in range(0, y0, 3)
                 for x in range(0, w, 3)).most_common(1)[0][0]
    cx, cy = w / 2, h / 2
    rr = (safe_r * w) ** 2
    bad = 0
    for yy in range(0, y0):
        for x in range(w):
            p = px[x, yy]
            if p[3] > 8 and _cdist(p[:3], bg) > 40 and (x - cx) ** 2 + (yy - cy) ** 2 > rr:
                bad += 1
    out.append((bad == 0, "icon-safe-circle",
                "%d art pixels leave the round-mask safe circle" % bad))
    return out


# ---------------------------------------------------------------- check groups
def check_repo_hygiene(rep, proj, clone, conv, offline):
    app = proj["app"]
    if not find_file(clone, "README.md", "README"):
        rep.add(app, FAIL, "readme", "no README")
    else:
        rep.add(app, PASS, "readme", "README present")
    try:
        out = subprocess.run(["git", "-C", clone, "log", "-1", "--format=%an|%ae"],
                             capture_output=True, text=True, check=True).stdout.strip()
    except subprocess.CalledProcessError:
        out = ""
    want = conv["commit_author"]
    name, _, email = out.partition("|")
    if email == want["email"] and name in want.get("names", [want.get("name")]):
        rep.add(app, PASS, "commit-author", "last commit by %s <%s>" % (name, email))
    elif out.startswith("github-actions[bot]"):
        rep.add(app, PASS, "commit-author", "last commit by github-actions[bot] (deploy commit)")
    else:
        rep.add(app, WARN, "commit-author", "last commit by %s" % (out or "unknown"))


def check_local_checks(rep, proj, clone, conv):
    """The workflow that runs ci/local-checks.sh must check the commits the run is about.

    Two defects let the identity check pass, or fail, for the wrong reason: a checkout that takes
    GitHub's synthetic merge commit on a pull request, and a job that never tells the script which
    range to read. Both are read from the workflow file. A repo with no such workflow is not
    flagged here: the check is about the shape of a workflow that exists."""
    app = proj["app"]
    path = os.path.join(clone, ".github", "workflows", "local-checks.yml")
    if not os.path.isfile(path):
        return
    text = read(path)
    if "pull_request.head.sha" in text:
        rep.add(app, PASS, "local-checks-ref", "local-checks.yml checks out the pull request head")
    else:
        rep.add(app, FAIL, "local-checks-ref",
                "local-checks.yml checks out without the pull request head, so a pull request is "
                "checked against GitHub's merge commit, whose committer is GitHub")
    if "CHECKS_BASE" in text and "CHECKS_HEAD" in text:
        rep.add(app, PASS, "local-checks-range", "local-checks.yml passes the range the run is about")
    else:
        rep.add(app, FAIL, "local-checks-range",
                "local-checks.yml never passes CHECKS_BASE/CHECKS_HEAD, so the identity check "
                "cannot say which commits the run is about")


# Absolute roots that never belong in a test source file: a test that writes
# to one of these passes on the machine it was written on and fails anywhere
# else. A path derived from the project (build dir, temporary folder the test
# itself creates, System.getProperty) is not a literal and is not flagged.
_HARDCODED_ROOTS = ("/tmp", "/var", "/home", "/Users", "/root", "/sdcard",
                    "/mnt", "/opt", "/etc", "/private/var", "/data/local")
_TEST_SOURCE_DIRS = ("test", "androidTest", "testFixtures")
_TEST_FILE_SUFFIXES = (".java", ".kt", ".groovy")
_LITERAL_RE = re.compile(r'"((?:[^"\\\n]|\\.)*)"')
_FILE_API_HINTS = ("File(", "Files.", "Paths.get(", "FileOutputStream", "FileInputStream",
                   "FileWriter", "FileReader", "RandomAccessFile", "getPath", "toPath")
_FILE_EXT_RE = re.compile(r"\.[A-Za-z0-9]{1,6}$")


def _hardcoded_test_path(literal, line):
    """True when a string literal in a test is an absolute path outside the
    project, written out in full rather than derived."""
    if not literal.startswith("/") or len(literal) < 2:
        return False
    if "${" in literal or "%s" in literal or "{" in literal:
        return False  # built from something, not hardcoded
    for root in _HARDCODED_ROOTS:
        if literal == root or literal.startswith(root + "/"):
            return True
    # another absolute path is only suspicious when the line actually touches
    # a file, so a URL path in a web test does not trip it
    if _FILE_EXT_RE.search(literal) and any(h in line for h in _FILE_API_HINTS):
        return True
    return False


def check_test_paths(rep, proj, clone, conv):
    """No test may write to a hardcoded absolute path. A test that does passes
    on the machine that wrote it and fails on an isolated CI network, which is
    a rule this family has already paid for twice."""
    app = proj["app"]
    offenders = []
    scanned = 0
    skip_dirs = {".git", "build", ".gradle", "node_modules", ".idea"}
    for root, dirs, files in os.walk(clone):
        dirs[:] = [d for d in dirs if d not in skip_dirs]
        rel = os.path.relpath(root, clone).replace(os.sep, "/")
        parts = rel.split("/")
        # .../src/test, .../src/androidTest and anything below them
        if not any(parts[i] == "src" and parts[i + 1] in _TEST_SOURCE_DIRS
                   for i in range(len(parts) - 1)):
            continue
        for fn in files:
            if not fn.endswith(_TEST_FILE_SUFFIXES):
                continue
            scanned += 1
            path = os.path.join(root, fn)
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    for n, line in enumerate(f, 1):
                        for m in _LITERAL_RE.finditer(line):
                            if _hardcoded_test_path(m.group(1), line):
                                offenders.append((os.path.relpath(path, clone).replace(os.sep, "/"),
                                                  n, m.group(1)))
            except OSError as e:
                rep.add(app, WARN, "test-paths", "could not read %s: %s" % (fn, e))
    if scanned == 0:
        rep.add(app, SKIP, "test-paths", "no test sources found, so nothing to check")
        return
    if offenders:
        shown = "; ".join("%s:%d %s" % o for o in offenders[:6])
        more = "" if len(offenders) <= 6 else " (+%d more)" % (len(offenders) - 6)
        rep.add(app, FAIL, "test-paths",
                "%d hardcoded absolute path(s) in test sources: %s%s"
                % (len(offenders), shown, more))
    else:
        rep.add(app, PASS, "test-paths",
                "%d test source file(s), none writes to a hardcoded absolute path" % scanned)


def check_naming(rep, proj, conv):
    app = proj["app"]
    rule = conv["naming"]
    for label, name in (("app", app), ("repo", proj["repo"])):
        low = name.lower()
        bad = [c for c in rule["forbid_chars"] if c in low]
        if name[0].lower() in rule["forbid_first_chars"]:
            bad.append("leading " + name[0])
        if bad:
            rep.add(app, WARN, "naming", "%s name %r contains %s (rule is for new names)"
                    % (label, name, ", ".join(bad)))
        else:
            rep.add(app, PASS, "naming", "%s name %r fits the no-L/no-R rule" % (label, name))


def check_module(rep, proj, clone, conv, module_path, package_expected, label_expected,
                 perms_baseline, check_id_prefix="", lenient=False):
    app = proj["app"]
    gradle = None
    for fn in ("build.gradle", "build.gradle.kts"):
        p = os.path.join(clone, module_path, fn)
        if os.path.isfile(p):
            gradle = p
            break
    cid = check_id_prefix
    if not gradle:
        rep.add(app, FAIL, cid + "module", "no build.gradle in %s" % module_path)
        return
    app_id, version = parse_gradle(gradle)
    if not app_id:
        rep.add(app, FAIL, cid + "package", "no applicationId found in %s" % os.path.basename(gradle))
    elif app_id != package_expected:
        rep.add(app, FAIL, cid + "package",
                "applicationId is %s, expected %s - never rename silently; installed identity"
                % (app_id, package_expected))
    else:
        rep.add(app, PASS, cid + "package", "applicationId %s" % app_id)
    if app_id and not app_id.startswith(conv["android"]["package_prefix"]):
        rep.add(app, FAIL, cid + "namespace", "%s is outside com.vanipy.*" % app_id)
    if version:
        clean = version.replace(" (default)", "")
        if re.match(conv["android"]["version_regex"], clean):
            rep.add(app, PASS, cid + "version", "versionName %s" % version)
        elif lenient:
            rep.add(app, INFO, cid + "version", "versionName %s (extra module, not three numbers)" % version)
        else:
            rep.add(app, FAIL, cid + "version", "versionName %s is not three numbers" % version)
    else:
        rep.add(app, INFO if lenient else WARN, cid + "version", "versionName not readable from build file")
    man = os.path.join(clone, module_path, "src", "main", "AndroidManifest.xml")
    if not os.path.isfile(man):
        rep.add(app, FAIL, cid + "manifest", "no AndroidManifest.xml in %s" % module_path)
        return version
    perms, label, icon_ref = manifest_facts(man)
    if perms_baseline is not None:
        if perms == sorted(perms_baseline):
            rep.add(app, PASS, cid + "permissions",
                    "%d permissions match baseline" % len(perms) if perms else "no permissions, matches baseline")
        else:
            added = [p for p in perms if p not in perms_baseline]
            gone = [p for p in perms_baseline if p not in perms]
            rep.add(app, FAIL, cid + "permissions", "permission drift: +%s -%s" % (added, gone))
    if label_expected is not None:
        actual = resolve_string(clone, module_path, label)
        if actual is None:
            rep.add(app, WARN, cid + "label", "no android:label found")
        elif actual != label_expected:
            rep.add(app, WARN, cid + "label",
                    "launcher label %r, expected %r" % (actual, label_expected))
        else:
            rep.add(app, PASS, cid + "label", "launcher label %r" % actual)
    return version


def check_icon(rep, proj, clone, conv, version):
    app = proj["app"]
    mode = proj.get("icon_mode", "family")
    module = proj["module"]
    resdir = os.path.join(clone, module, "src", "main", "res")
    note = proj.get("icon_note")
    if note:
        rep.add(app, INFO, "icon-note", note)
    if mode == "custom":
        rep.add(app, REVIEW, "icon-custom",
                "custom icon: family geometry not applicable - visual review on change")
        return
    if mode == "adaptive":
        rep.add(app, REVIEW, "icon-adaptive",
                "adaptive icon: family style not machine-verifiable - visual review needed")
        return
    # family mode: the single-variant convention (Irvan, WhatsApp 2026-11-23)
    # ships exactly ONE launcher icon - a 192px full-color PNG at
    # res/drawable/ic_launcher.png, referenced as @drawable/ic_launcher.
    # Density mipmap ladders, adaptive-icon XML and monochrome layers are
    # findings, never optional extras. Reference: simak 0.3.4 (f0b495e).
    single = conv["icon_family"].get("single_variant", {})
    want_rel = single.get("drawable", "drawable/ic_launcher.png")
    want_size = int(single.get("size_px", 192))

    ladder, mono = [], []
    anydpi_present = False
    if os.path.isdir(resdir):
        for d in sorted(os.listdir(resdir)):
            full = os.path.join(resdir, d)
            if not os.path.isdir(full):
                continue
            files = sorted(os.listdir(full))
            if d == "mipmap-anydpi-v26":
                anydpi_present = True
                rep.add(app, FAIL, "icon-adaptive",
                        "adaptive icon XML in mipmap-anydpi-v26 (%s); the single-variant "
                        "convention forbids it - delete the dir" % ", ".join(files))
            elif d.startswith("mipmap-") or d.startswith("drawable-"):
                hits = [f for f in files if f.startswith("ic_launcher")]
                if hits:
                    ladder.append("%s (%s)" % (d, ", ".join(hits)))
            mono += ["%s/%s" % (d, f) for f in files if "monochrome" in f]
    for root, _, files in os.walk(resdir):
        for f in files:
            if f.endswith(".xml") and "<monochrome" in read(os.path.join(root, f)):
                mono.append(os.path.relpath(os.path.join(root, f), resdir)
                            + " (<monochrome> element)")
    if ladder:
        rep.add(app, FAIL, "icon-variants",
                "extra launcher icon variants: %s; only res/%s may ship"
                % ("; ".join(ladder), want_rel))
    else:
        rep.add(app, PASS, "icon-variants", "no density mipmaps or extra launcher drawables")
    if not anydpi_present:
        rep.add(app, PASS, "icon-adaptive", "no adaptive icon XML")
    if mono:
        rep.add(app, FAIL, "icon-monochrome", "monochrome layer present: %s" % "; ".join(mono))
    else:
        rep.add(app, PASS, "icon-monochrome", "no monochrome layer")

    manifest = os.path.join(clone, module, "src", "main", "AndroidManifest.xml")
    _, _, icon_ref = manifest_facts(manifest)
    if icon_ref == "@drawable/ic_launcher":
        rep.add(app, PASS, "icon-resource", "manifest icon is @drawable/ic_launcher")
    else:
        rep.add(app, FAIL, "icon-resource",
                "manifest android:icon is %s; the single-variant convention wants "
                "@drawable/ic_launcher" % (icon_ref or "unset"))

    biggest = os.path.join(resdir, "drawable", "ic_launcher.png")
    vector = os.path.join(resdir, "drawable", "ic_launcher.xml")
    if not os.path.isfile(biggest):
        if os.path.isfile(vector):
            rep.add(app, REVIEW, "icon-single",
                    "vector drawable ic_launcher.xml ships instead of the 192px PNG - "
                    "family geometry not machine-verifiable, visual review on change")
        else:
            rep.add(app, FAIL, "icon-single", "missing res/%s" % want_rel)
        return
    rep.add(app, PASS, "icon-single", "res/%s present" % want_rel)
    status = pil()
    if status[0] != "ok":
        rep.add(app, SKIP, "icon-pixels", "Pillow 12.3.0 not available - pixel checks skipped")
        return
    _, Image, _, _ = status
    img = Image.open(biggest)
    if img.size == (want_size, want_size):
        rep.add(app, PASS, "icon-size", "drawable is %dx%d" % (want_size, want_size))
    else:
        rep.add(app, FAIL, "icon-size",
                "drawable is %dx%d, want %dx%d" % (img.size[0], img.size[1], want_size, want_size))
    clean_version = version.replace(" (default)", "") if version else None
    font_path = os.path.join(REPO_DIR, "fonts", "DejaVuSans-Bold.ttf")
    for ok, cid, msg in icon_pixel_checks(img, clean_version,
                                          conv["icon_family"], font_path):
        rep.add(app, PASS if ok else (SKIP if ok is None else FAIL), cid, msg)


def asset_digest(asset):
    """GitHub's server-computed digest for a release asset ("sha256:<hex>").

    The trusted checksum source per Irvan (WhatsApp 2026-11-23 13:54, "yes,
    let's trust Github here"): the family no longer publishes its own
    .apk.sha256 sidecars or SHA256SUMS files. The latest release of an app
    must not carry one (release-sidecar); older releases are kept and ignored."""
    digest = asset.get("digest") or ""
    algo, _, hexd = digest.partition(":")
    if algo == "sha256" and re.fullmatch(r"[0-9a-fA-F]{64}", hexd or ""):
        return hexd.lower()
    return None


def pick_latest_release(releases, tag_prefix=None):
    """Newest non-draft release. tag_prefix keeps checks on one release line
    when a repo carries several (unggun: the superseded Flutter 0.1.x line
    sits next to the current native 1.0.x line)."""
    for r in releases:
        if r.get("draft"):
            continue
        if tag_prefix and not r.get("tag_name", "").startswith(tag_prefix):
            continue
        return r
    return None


def latest_release(owner, repo, tag_prefix=None):
    rels = api_get("%s/repos/%s/%s/releases?per_page=100" % (GH_API, owner, repo))
    return pick_latest_release(rels, tag_prefix)


def release_sidecars(asset_names):
    """Names of checksum sidecar assets (.sha256 files or SHA256SUMS) among a release's assets."""
    return sorted(n for n in asset_names if n.lower().endswith(".sha256") or n.lower() in ("sha256sums", "sha256sums.txt"))


def check_release(rep, proj, conv, gallery_card, verify_downloads, workdir, cache=None):
    app = proj["app"]
    owner = conv["owner"]
    andr = conv["android"]
    tag_prefix = proj.get("release_tag_prefix")
    try:
        rel = latest_release(owner, proj["repo"], tag_prefix)
    except Exception as e:
        rep.add(app, SKIP, "release", "GitHub API error: %s" % e)
        return
    if not rel:
        rep.add(app, SKIP, "release", "no release yet"
                + (" on the %s* line" % tag_prefix if tag_prefix else ""))
        return None
    tag = rel["tag_name"]
    m = re.fullmatch(r"v([0-9]+\.[0-9]+\.[0-9]+)", tag)
    if not m:
        rep.add(app, FAIL, "release-tag", "tag %r is not vX.Y.Z" % tag)
        return rel
    version = m.group(1)
    rep.add(app, PASS, "release-tag", "latest release %s%s"
            % (tag, " (%s* line)" % tag_prefix if tag_prefix else ""))
    want_apk = andr["apk_name_pattern"].format(app=app, version=version)
    assets = {a["name"]: a for a in rel.get("assets", [])}
    if want_apk in assets:
        rep.add(app, PASS, "release-apk-name", want_apk)
    elif assets:
        rep.add(app, FAIL, "release-apk-name", "assets %s; want %s" % (sorted(assets), want_apk))
    else:
        rep.add(app, FAIL, "release-apk-name", "release has no assets; want " + want_apk)
    sidecars = release_sidecars(assets)
    if sidecars:
        rep.add(app, FAIL, "release-sidecar",
                "release carries checksum file(s) %s; publish the signed APK only, GitHub's digest is the checksum" % ", ".join(sidecars))
    else:
        rep.add(app, PASS, "release-sidecar", "no checksum sidecar asset")
    sha_declared = asset_digest(assets.get(want_apk) or {})
    if sha_declared:
        rep.add(app, PASS, "release-digest",
                "checksum from GitHub's asset digest (family sidecars retired 2026-11-23)")
    elif want_apk in assets:
        rep.add(app, FAIL, "release-digest",
                "GitHub reports no sha256 digest for %s" % want_apk)
    if gallery_card is not None:
        cv = gallery_card.get("version")
        if cv == version:
            rep.add(app, PASS, "gallery-version", "gallery card matches release")
        else:
            rep.add(app, FAIL, "gallery-version",
                    "gallery says %s, latest release is %s - stale catalog?" % (cv, version))
        csha = (gallery_card.get("sha256") or "").lower()
        if sha_declared and csha:
            if csha == sha_declared.lower():
                rep.add(app, PASS, "gallery-sha256", "gallery checksum matches published checksum")
            else:
                rep.add(app, FAIL, "gallery-sha256", "gallery checksum != published checksum")
    if verify_downloads and want_apk in assets and sha_declared:
        # GitHub's asset digest is immutable for a given asset, so the same
        # digest means the same bytes we already verified: no download, and the
        # report says why instead of implying a fresh read (Irvan's review
        # choice 2026-12-11: skip unchanged work where safe).
        seen = ((cache or {}).get("apks") or {}).get(app) or {}
        if seen.get("sha256") == sha_declared and seen.get("asset") == want_apk:
            rep.add(app, PASS, "release-download",
                    "download skipped: asset digest unchanged since %s, when the bytes were verified"
                    % (seen.get("verified_at") or "")[:10])
            rep.add(app, INFO, "apk-reread",
                    "packaged package and icon not read again: same immutable asset digest")
        else:
            data = fetch_bytes(assets[want_apk]["browser_download_url"])
            digest = hashlib.sha256(data).hexdigest()
            if digest == sha_declared.lower():
                rep.add(app, PASS, "release-download", "downloaded APK sha256 matches published checksum")
            else:
                rep.add(app, FAIL, "release-download", "downloaded APK sha256 MISMATCH")
            check_packaged_package(rep, proj, data)
            check_packaged_icon(rep, proj, conv, data, version)
            if cache is not None:
                cache.setdefault("apks", {})[app] = {"asset": want_apk, "sha256": sha_declared,
                                                     "verified_at": now_iso()}
    return rel


def _axml_package(data):
    """Package attribute of a binary (compiled) AndroidManifest.xml, or None."""
    u32 = lambda o: int.from_bytes(data[o:o + 4], "little")
    u16 = lambda o: int.from_bytes(data[o:o + 2], "little")
    if len(data) < 8 or u16(0) != 0x0003:  # RES_XML_TYPE
        return None
    off, strings = 8, None
    while off + 8 <= len(data):
        ctype, csize = u16(off), u32(off + 4)
        if csize < 8 or off + csize > len(data):
            return None
        if ctype == 0x0001:  # RES_STRING_POOL_TYPE
            scount, flags = u32(off + 8), u32(off + 16)
            sstart = u32(off + 20)
            strings = []
            for i in range(scount):
                so = off + sstart + u32(off + 28 + 4 * i)
                if flags & 0x100:  # UTF-8
                    ln = data[so]; so += 1
                    if ln & 0x80:
                        ln = ((ln & 0x7F) << 8) | data[so]; so += 1
                    bln = data[so]; so += 1
                    if bln & 0x80:
                        bln = ((bln & 0x7F) << 8) | data[so]; so += 1
                    strings.append(data[so:so + bln].decode("utf-8", "replace"))
                else:
                    ln = u16(so); so += 2
                    if ln & 0x8000:
                        ln = ((ln & 0x7FFF) << 16) | u16(so); so += 2
                    strings.append(data[so:so + 2 * ln].decode("utf-16-le", "replace"))
        elif ctype == 0x0102 and strings is not None:  # RES_XML_START_ELEMENT_TYPE
            # chunk hdr 8 | lineNumber 4 | comment 4 | attrExt: ns 4 | name 4 |
            # attributeStart 2 | attributeSize 2 | attributeCount 2 | ...
            name_idx = u32(off + 20)
            if strings and name_idx < len(strings) and strings[name_idx] == "manifest":
                aoff = off + 16 + u16(off + 24)  # attrExt start + attributeStart
                for i in range(u16(off + 28)):
                    a = aoff + 20 * i
                    if strings[u32(a + 4)] == "package":
                        raw, dtype, dval = u32(a + 8), data[a + 15], u32(a + 16)
                        if raw != 0xFFFFFFFF:
                            return strings[raw]
                        if dtype == 0x03:
                            return strings[dval]
                        return None
            return None  # first element was not <manifest>
        off += csize
    return None


def apk_package(apk_bytes):
    """Package ID the APK actually declares, or None if unreadable."""
    try:
        z = zipfile.ZipFile(io.BytesIO(apk_bytes))
        return _axml_package(z.read("AndroidManifest.xml"))
    except Exception:
        return None


def check_packaged_package(rep, proj, apk_bytes):
    """The published/candidate APK's own manifest package must match the
    registry expectation - a renamed source that never rebuilt, or a stale
    artifact, must not slip through on icon and filename alone."""
    app = proj["app"]
    want = proj.get("package_expected")
    if not want:
        return
    got = apk_package(apk_bytes)
    if got == want:
        rep.add(app, PASS, "apk-package", "packaged package %s" % got)
    elif got:
        rep.add(app, FAIL, "apk-package", "packaged package %s; want %s" % (got, want))
    else:
        rep.add(app, SKIP, "apk-package", "package not readable from the APK manifest")


def check_packaged_icon(rep, proj, conv, apk_bytes, version):
    """Pixel-check the launcher icon that actually ships in the APK."""
    app = proj["app"]
    if proj.get("icon_mode", "family") != "family":
        return
    status = pil()
    if status[0] != "ok":
        rep.add(app, SKIP, "apk-icon", "Pillow 12.3.0 not available - packaged icon not checked")
        return
    _, Image, _, _ = status
    z = zipfile.ZipFile(io.BytesIO(apk_bytes))
    names = z.namelist()
    # The single-variant convention ships exactly one launcher icon:
    # res/drawable/ic_launcher.png (192px full color). Any mipmap or
    # qualified-drawable ic_launcher in the APK is an extra variant.
    single = [n for n in names if re.search(r"(^|/)drawable/ic_launcher\.png$", n)]
    extra = [n for n in names if re.search(r"(^|/)(mipmap|drawable)-[^/]*/ic_launcher\.png$", n)]
    if extra:
        rep.add(app, FAIL, "apk-icon-variants",
                "APK ships extra launcher icon variants: %s" % ", ".join(sorted(extra)))
    elif single:
        rep.add(app, PASS, "apk-icon-variants", "APK ships only the single drawable launcher icon")
    cand = single
    if not cand:
        # obfuscated resource paths: fall back to the largest square PNG
        squares = []
        for n in names:
            if n.endswith(".png"):
                try:
                    im = Image.open(io.BytesIO(z.read(n)))
                    if im.size[0] == im.size[1] and im.size[0] >= 144:
                        squares.append((im.size[0], n))
                except Exception:
                    pass
        if squares:
            # launcher icons come in density sizes; library art (e.g. the 860px
            # appcompat oversize background) is larger and is not the icon
            density_pref = [192, 432, 512, 144, 96, 72, 48]
            squares.sort(key=lambda sn: (density_pref.index(sn[0]) if sn[0] in density_pref else 50, -sn[0]))
            cand = [squares[0][1]]
            rep.add(app, INFO, "apk-icon",
                    "resource paths obfuscated; checking %dpx square PNG %s "
                    "(variant scan not possible on obfuscated paths)" % (squares[0][0], cand[0]))
    if not cand:
        rep.add(app, FAIL, "apk-icon", "no launcher icon found inside APK")
        return
    img = Image.open(io.BytesIO(z.read(cand[0])))
    if single:
        want_size = int(conv["icon_family"].get("single_variant", {}).get("size_px", 192))
        if img.size == (want_size, want_size):
            rep.add(app, PASS, "apk-icon-size", "packaged drawable is %dx%d" % (want_size, want_size))
        else:
            rep.add(app, FAIL, "apk-icon-size",
                    "packaged drawable is %dx%d, want %dx%d"
                    % (img.size[0], img.size[1], want_size, want_size))
    font_path = os.path.join(REPO_DIR, "fonts", "DejaVuSans-Bold.ttf")
    for ok, cid, msg in icon_pixel_checks(img, version, conv["icon_family"], font_path):
        rep.add(app, PASS if ok else (SKIP if ok is None else FAIL), "apk-" + cid, msg)



def live_repo_state(owner, name):
    """Whether a registered repository still exists on GitHub.

    ('present', '') when GitHub returns it, ('gone', '') only on a 404, and
    ('unknown', reason) when GitHub did not answer. Read-only: one request,
    nothing changed. A 404 is the only answer that proves deletion, so an
    unanswered lookup is never reported as gone."""
    try:
        api_get("%s/repos/%s/%s" % (GH_API, owner, name))
        return "present", ""
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return "gone", ""
        return "unknown", "HTTP %d" % e.code
    except Exception as e:
        return "unknown", str(e)


REGISTRY_WINDOW_HOURS = 24


def _span(hours):
    """How long, in the words a person reads: '4h 12m', '2d 3h'."""
    minutes = int(round(hours * 60))
    if minutes < 60:
        return "%dm" % minutes
    if minutes < 48 * 60:
        return "%dh %dm" % (minutes // 60, minutes % 60)
    return "%dd %dh" % (minutes // (24 * 60), (minutes % (24 * 60)) // 60)


def check_registry_coverage(rep, projects, repositories, repo_state=None, now=None):
    """The registry and the live owner listing must agree in both directions.
    A repository on GitHub that the registry does not know fails. So does a
    registry entry whose repository is gone: a deleted repo is pruned, never
    parked as an open REVIEW question (Irvan asked on WhatsApp 2026-12-09
    19:08 why a deleted repo was still listed as REVIEW). Only a 404
    from GitHub counts as deleted; an unanswered lookup stays REVIEW, because
    patuh never passes or fails a repository on a guess.

    A repository created inside the audit's own cadence is named, not failed
    (patuh #39, 31 December 2026). Discovery is the only thing that registers a
    new repository and the fires are not ordered, so a repository created
    between discovery and the audit is absent from the registry the audit read -
    a timing artefact that used to read as an omission and red the run for about
    a day. The registry read at the start of a run cannot contain a repository
    that did not exist when discovery last wrote it, so the judgement is the
    repository's own age: younger than the cadence is INFO with both ages
    named, older and still unregistered fails exactly as before. Re-reading the
    registry was rejected: the file is the one discovery last wrote, so a second
    read returns the same answer."""
    registered = {p["repo"] for p in projects}
    by_repo = {p["repo"]: p for p in projects}
    current = {r["name"] for r in repositories}
    created = {r["name"]: r.get("created_at") for r in repositories}
    young = set()
    now = now or datetime.datetime.now(datetime.timezone.utc)
    for name in sorted(current - registered):
        made = _parse_iso(created.get(name) or "")
        if made is not None:
            age_hours = (now - made).total_seconds() / 3600.0
            if age_hours < REGISTRY_WINDOW_HOURS:
                young.add(name)
                rep.add(name, INFO, "registry-young",
                        "created %s before this run, younger than the audit's %dh cadence, so the "
                        "registry this run read cannot hold it yet; discovery registers it on its "
                        "next fire, and it fails registry-missing only once it is older than that "
                        "window" % (_span(age_hours), REGISTRY_WINDOW_HOURS))
                continue
        rep.add(name, FAIL, "registry-missing", "owner repository absent from registry")
    absent_unexplained = []
    gone = []
    for name in sorted(registered - current):
        if by_repo[name].get("visibility") == "private":
            # The listing patuh runs against is public-only; a registered
            # private repository is expected to be absent from it.
            rep.add(name, INFO, "registry-private",
                    "private repository, absent from the public listing as expected")
            continue
        absent_unexplained.append(name)
        if repo_state is None:
            state, detail = "unknown", "no repository lookup available"
        else:
            state, detail = repo_state(name)
        if state == "gone":
            gone.append(name)
        if state == "present":
            rep.add(name, INFO, "registry-unlisted",
                    "registered repository exists on GitHub but not in the owner "
                    "listing (private, or the listing lagged); presence is not qualification")
        elif state == "gone":
            rep.add(name, FAIL, "registry-gone",
                    "registered repository no longer exists on GitHub (deleted or "
                    "renamed) - remove this entry from projects.json")
        else:
            rep.add(name, REVIEW, "registry-unconfirmed",
                    "could not confirm the registered repository still exists (%s), "
                    "so a deleted entry would not be caught" % detail)
    # The summary row is emitted on every path. On 2026-12-26 it was emitted
    # only when the registry and the listing agreed, so a run that found a
    # difference said nothing under this id at all - and the registry read that
    # silence as a rule whose check never ran (rule-not-run). A check that goes
    # quiet when it finds something is the same failure as one that skips.
    # A repository younger than the cadence is named above as registry-young and
    # is not counted here: this row is the one that decides the run, and a
    # timing artefact must not red it (patuh #39).
    missing = (current - registered) - young
    if missing or absent_unexplained or young:
        sev = FAIL if missing or gone else (INFO if young and not absent_unexplained else WARN)
        rep.add("(registry)", sev, "registry-coverage",
                "%d owner repositories, %d registered: %d unregistered on GitHub (%s), %d "
                "registered but absent from the listing (%s), and %d younger than the audit's "
                "%dh cadence, so not registered yet (%s); each is named above"
                % (len(current), len(registered), len(missing),
                   ", ".join(sorted(missing)[:6]) or "none",
                   len(absent_unexplained), ", ".join(absent_unexplained[:6]) or "none",
                   len(young), REGISTRY_WINDOW_HOURS,
                   ", ".join(sorted(young)[:6]) or "none"))
    else:
        rep.add("(registry)", PASS, "registry-coverage",
                "%d owner repositories represented; presence is not qualification" % len(current))


def check_default_branch(rep, repositories, rule):
    """Every owner repository's default branch is the expected one (main).
    Read-only: reports only. No exceptions: forks follow the same rule."""
    expected = rule.get("expected", "main")
    bad = 0
    for r in sorted(repositories, key=lambda x: x["name"]):
        name, branch = r["name"], r.get("default_branch")
        if branch != expected:
            bad += 1
            rep.add(name, FAIL, "default-branch", "default branch is %s; the family uses %s" % (branch, expected))
    if not bad:
        rep.add("(registry)", PASS, "default-branch",
                "all %d owner repositories use %s" % (len(repositories), expected))


def check_fork_names(rep, projects, repositories, rule, get=None):
    """Every fork's repo name differs from its upstream's repo name
    (Irvan, WhatsApp 2026-11-30 13:13). Fail closed: a fork whose upstream
    name cannot be read is a FAIL, never a skip or a pass. The public
    listing does not carry the parent, so each fork is read one by one.
    Registered private forks are excluded entirely (Irvan, WhatsApp
    2026-12-08 21:11: "let's exclude private repos then"): the gate has no
    token that can read them, and they can never leak into the public
    listing this check guards. No upstream name is stored in this
    repository."""
    get = get or api_get
    owner = rule.get("owner", "irvan-putra")
    seen, bad, checked = set(), 0, 0
    excluded = 0
    for r in sorted(repositories, key=lambda x: x["name"]):
        if not r.get("fork"):
            continue
        name = r["name"]
        seen.add(name)
        checked += 1
        try:
            upstream = get("%s/repos/%s/%s" % (GH_API, owner, name))["parent"]["name"]
        except Exception as e:
            bad += 1
            rep.add(name, FAIL, "fork-name", "upstream name not verified, so the fork name is not proven different: %s" % e)
            continue
        if upstream.lower() == name.lower():
            bad += 1
            rep.add(name, FAIL, "fork-name", "fork name %s is the same as its upstream's repo name; rename the fork" % name)
    for proj in sorted(projects, key=lambda x: x["repo"]):
        name = proj["repo"]
        if not proj.get("fork") or name in seen:
            continue
        if proj.get("visibility") == "private":
            excluded += 1
            rep.add(name, INFO, "fork-name",
                    "private fork, excluded from the fork-name check (private repositories are out of scope since 2026-12-08)")
            continue
        checked += 1
        try:
            upstream = get("%s/repos/%s/%s" % (GH_API, owner, name))["parent"]["name"]
        except Exception as e:
            bad += 1
            rep.add(name, FAIL, "fork-name", "registered fork missing from the public listing: upstream name not verified, so the fork name is not proven different: %s" % e)
            continue
        if upstream.lower() == name.lower():
            bad += 1
            rep.add(name, FAIL, "fork-name", "fork name %s is the same as its upstream's repo name; rename the fork" % name)
    if not bad:
        rep.add("(registry)", PASS, "fork-name",
                "all %d public forks have a repo name different from their upstream's (%d private forks excluded)" % (checked, excluded))


def check_upstream_contact(rep, projects, rule, get=None):
    """Nothing goes upstream unless the owner approved that exact item.

    Irvan, 2026-12-25: "yes, never contact upstream", and the same day: check it
    rather than promise it. For each registered fork this reads the upstream
    repository's issues and pull requests written by the owner and fails every
    one the allow-list does not name. Issues and pull requests only: comments
    and review comments are not enumerated reliably, so a comment upstream is
    outside this check and the report says so rather than implying it was read.
    An upstream that cannot be read is reported, not failed: a private upstream
    is unreadable to the workflow token, and a check that could not read is not
    a check that passed."""
    get = get or api_get
    owner = rule.get("owner", "irvan-putra")
    allow = rule.get("allow", [])
    allowed = {(a["upstream"].lower(), a.get("kind", "issue"), int(a["number"])) for a in allow}
    bad = 0
    seen = 0
    for proj in sorted(projects, key=lambda p: p.get("repo", "")):
        upstream = proj.get("upstream")
        if not upstream:
            continue
        seen += 1
        try:
            items = get("%s/repos/%s/issues?creator=%s&state=all&per_page=100"
                        % (GH_API, upstream, owner))
            if not isinstance(items, list):
                raise ValueError("unexpected response")
        except Exception as e:
            rep.add(proj["repo"], INFO, "upstream-contact",
                    "upstream %s could not be read, so its contact is unverified: %s"
                    % (upstream, e))
            continue
        extra = []
        for it in items:
            kind = "pull_request" if "pull_request" in it else "issue"
            if (upstream.lower(), kind, int(it["number"])) not in allowed:
                extra.append("%s #%s %s" % (kind.replace("_", " "), it["number"],
                                            it.get("title", "")))
        if extra:
            bad += 1
            rep.add(proj["repo"], FAIL, "upstream-contact",
                    "contact upstream %s that the owner never approved: %s"
                    % (upstream, "; ".join(extra)))
        else:
            rep.add(proj["repo"], PASS, "upstream-contact",
                    "nothing upstream %s beyond the %d item(s) he approved"
                    % (upstream, len([a for a in allowed if a[0] == upstream.lower()])))
    if not bad:
        rep.add("(registry)", PASS, "upstream-contact",
                "%d forks checked against %d approved items" % (seen, len(allowed)))
    rep.add("(registry)", INFO, "upstream-contact",
            rule.get("gap", "issues and pull requests only: comments are not enumerated"))


def unmodified_fork(name, owner, get):
    """True when a repository is a fork nobody has committed to on top of upstream.

    A fork whose head is an upstream commit holds no work of the owner's, so there is
    nothing for a declaration to be about (main, 2026-12-30 07:42). The test is the
    record, not the fact of forking: the moment the owner commits, the head stops being an
    upstream commit and the declaration is required again. Anything unreadable answers
    False, so a fork that cannot be checked is checked the ordinary way.
    """
    try:
        meta = get("%s/repos/%s/%s" % (GH_API, owner, name))
    except Exception:
        return False, ""
    if not meta.get("fork"):
        return False, ""
    parent = (meta.get("parent") or {}).get("full_name")
    if not parent:
        return False, ""
    try:
        head = get("%s/repos/%s/%s/commits?per_page=1" % (GH_API, owner, name))
        first = head[0]
        sha = first["sha"]
    except Exception:
        return False, ""
    author = ((first.get("author") or {}).get("login") or "").lower()
    email = (((first.get("commit") or {}).get("author") or {}).get("email") or "").lower()
    if author == owner.lower() or "irvan.putra" in email:
        return False, ""
    try:
        get("%s/repos/%s/commits/%s" % (GH_API, parent, sha))
    except Exception:
        return False, ""
    return True, (
        "an unmodified fork of %s: its head %s is a commit of the upstream, so nothing has "
        "been committed on top of it, and the owner has no work here to declare"
        % (parent, sha[:7])
    )


def check_ai_declaration(rep, projects, repositories, rule, get=None):
    """Every owner repository carries AI-DECLARATION.md (Irvan, WhatsApp
    2026-12-09 18:25: "let's add AI-DECLARATION.md in all our repos", then
    18:26: "also add Patuh to check all repos have that"). Read-only: it
    reports a missing file, it never adds one. Fail closed: a file that
    cannot be read is a FAIL, not a skip. Repositories listed under
    "exempt" hold no AI-written content to declare, or are the owner's own
    words; each is reported as a pass with its reason, so an exemption is
    always visible in the report. A fork whose registry entry records the
    "silent" AI stance (Irvan, 2026-12-25) is the other way round: it must
    carry no declaration at all, because its upstream asks for no AI mentions
    and the file would be one."""
    get = get or api_get
    owner = rule.get("owner", "irvan-putra")
    path = rule.get("path", "AI-DECLARATION.md")
    exempt = rule.get("exempt", {})
    stance = {p["repo"]: (p.get("ai_stance") or {}) for p in projects}
    checked, bad, exempted = 0, 0, 0
    fork_exempt = []
    for r in sorted(repositories, key=lambda x: x["name"]):
        name = r["name"]
        group = stance.get(name, {}).get("group")
        if group != "silent" and name in exempt:
            # An exemption is a pass with its reason, not a finding: the
            # repository is out of scope because something about it is written
            # down, and the reason travels with the result so it is never a
            # silent exception. A silent fork is checked before this, because
            # its group is the stricter rule: a declaration appearing there is
            # a failure whatever else the registry says.
            exempted += 1
            rep.add(name, PASS, "ai-declaration",
                    "no %s, exempt by the owner's rule: %s" % (path, exempt[name]))
            continue
        if group == "silent":
            # Its upstream asks for no AI mentions at all, so a declaration file
            # here would be the mention the group forbids. The absence is the
            # pass, and a file that cannot be read counts as absent.
            try:
                got = get("%s/repos/%s/%s/contents/%s" % (GH_API, owner, name, path))
                present = bool(got.get("path"))
            except Exception:
                present = False
            if present:
                bad += 1
                rep.add(name, FAIL, "ai-declaration",
                        "%s is present, and its silent group carries none: %s"
                        % (path, stance[name].get("allows", "")))
            else:
                rep.add(name, PASS, "ai-declaration",
                        "no %s, as its silent group requires" % path)
            continue
        checked += 1
        try:
            got = get("%s/repos/%s/%s/contents/%s" % (GH_API, owner, name, path))
            if not got.get("path"):
                raise KeyError("no path in the contents response")
        except Exception as e:
            forked, why = unmodified_fork(name, owner, get)
            if forked:
                # Visible, not silent: the repository is named with the reason it is out of
                # scope, and the summary line counts it with the other exemptions.
                exempted += 1
                fork_exempt.append(name)
                rep.add(name, PASS, "ai-declaration", "no %s, exempt: %s" % (path, why))
                continue
            bad += 1
            rep.add(name, FAIL, "ai-declaration", "%s missing or unreadable: %s" % (path, e))
            continue
        rep.add(name, PASS, "ai-declaration", "%s present" % path)
    for proj in sorted(projects, key=lambda x: x["repo"]):
        if proj.get("visibility") == "private":
            rep.add(proj["repo"], INFO, "ai-declaration",
                    "private repository, outside the public listing this check reads")
    if fork_exempt:
        rep.add("(registry)", INFO, "ai-declaration",
                "unmodified fork(s), exempt because the owner has no work in them: %s"
                % ", ".join(sorted(fork_exempt)))
    if not bad:
        rep.add("(registry)", PASS, "ai-declaration",
                "all %d public owner repositories carry %s (%d exempt, reasons listed)"
                % (checked, path, exempted))


def check_commit_day(rep, rule, post=None, now=None):
    """Every WIB day has at least one commit on some repository, public or
    private; private repositories are counted, never named. The commit-day check, moved into
    this repo (Irvan, WhatsApp 2026-12-01 10:41). Runs
    daily on its own workflow, not in the weekly audit.

    Every run grades the last completed WIB day, whatever hour it runs. The
    23:30 run therefore grades yesterday, which GitHub's contribution counts
    have had a full day to settle: the 17 Dec day read 8 commits at 01:31 and
    64 at 09:53, so an early grade of the same day can undercount it. Grading
    the day that has ended costs one day of delay and asserts exactly the same
    thing - a day with no commit fails - without ever reading a day that is
    still filling up. The output names the graded day and the run time, so a
    red is never ambiguous about which day it is about.

    Fail closed: an unreadable contributions API is a FAIL, never a
    skip."""
    import datetime
    from zoneinfo import ZoneInfo
    WIB = ZoneInfo("Asia/Jakarta")
    now = (now or datetime.datetime.now(datetime.timezone.utc)).astimezone(WIB)
    target = now.date() - datetime.timedelta(days=1)
    graded = ("graded the last completed day, run %s WIB on %s"
              % (now.strftime("%H:%M"), now.date().isoformat()))
    start = datetime.datetime(target.year, target.month, target.day, tzinfo=WIB)
    end = start + datetime.timedelta(days=1)
    token = os.environ.get("COMMIT_DAY_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
    if not token:
        rep.add("(owner)", FAIL, "commit-day",
                "no token available to read the contributions API")
        return
    query = ("query($from: DateTime!, $to: DateTime!) { user(login: \"%s\") { "
             "contributionsCollection(from: $from, to: $to) { "
             "commitContributionsByRepository(maxRepositories: 100) { "
             "repository { isPrivate } contributions(first: 1) { totalCount } } } } }"
             % rule.get("owner", "irvan-putra"))
    post = post or (lambda q, v: api_post(GH_API + "/graphql", {"query": q, "variables": v}, token))
    try:
        resp = post(query, {"from": start.isoformat(), "to": end.isoformat()})
        if resp.get("errors"):
            raise RuntimeError("graphql-errors")
        cc = resp["data"]["user"]["contributionsCollection"]["commitContributionsByRepository"]
        total = sum(c["contributions"]["totalCount"] for c in cc if not c["repository"]["isPrivate"])
    except Exception as e:
        rep.add("(owner)", FAIL, "commit-day",
                "contributions API not read, so the day is not proven: %s" % e)
        return
    if total > 0:
        rep.add("(owner)", PASS, "commit-day",
                "%s (WIB): %d commits on public repositories [%s]"
                % (target.isoformat(), total, graded))
    else:
        rep.add("(owner)", FAIL, "commit-day",
                "%s (WIB): no commits on any public repository [%s]"
                % (target.isoformat(), graded))


def check_idle_workflows(rep, projects, repositories, rule, get=None):
    """No workflow sits in the disabled_inactivity state, and no active
    scheduled workflow runs in a repository inactive idle_days or longer
    (GitHub disables schedules after 60 days without repository activity;
    the API exposes no countdown, so this is the early-warning line).
    This repo's idle-workflows check, moved in (Irvan, WhatsApp
    2026-12-01 10:10-10:11). Read-only: reports only. Fail closed: a repository whose
    workflow list cannot be read is a FAIL, never a skip. Registered
    private repositories are excluded entirely (Irvan, WhatsApp 2026-12-08
    21:11): the gate has no token that can read them."""
    import base64, datetime
    get = get or api_get
    owner = rule.get("owner", "irvan-putra")
    idle_days = rule.get("idle_days", 45)
    excluded = 0
    cutoff = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=idle_days)
    bad, checked = 0, 0

    def audit(name, repo):
        nonlocal bad, checked
        checked += 1
        try:
            wfs = get("%s/repos/%s/%s/actions/workflows?per_page=100" % (GH_API, owner, name)).get("workflows", [])
        except Exception as e:
            bad += 1
            rep.add(name, FAIL, "idle-workflows",
                    "workflow list not verified, so no idleness is proven: %s" % e)
            return
        for wf in wfs:
            if wf.get("state") == "disabled_inactivity":
                bad += 1
                rep.add(name, FAIL, "idle-workflows",
                        "workflow %s is disabled by GitHub for inactivity" % wf.get("name"))
        try:
            pushed = datetime.datetime.fromisoformat(repo["pushed_at"].replace("Z", "+00:00"))
        except Exception:
            return
        if pushed >= cutoff:
            return
        for wf in wfs:
            if wf.get("state") != "active":
                continue
            try:
                blob = get("%s/repos/%s/%s/contents/%s?ref=%s"
                           % (GH_API, owner, name, wf["path"], repo.get("default_branch") or "main"))
                src = base64.b64decode(blob["content"]).decode("utf-8", "replace")
            except Exception:
                continue
            if "schedule:" in src:
                bad += 1
                rep.add(name, FAIL, "idle-workflows",
                        "workflow %s is scheduled but the repository has been inactive %d+ days; GitHub disables schedules after 60"
                        % (wf.get("name"), idle_days))

    seen = set()
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("archived"):
            continue
        seen.add(r["name"])
        audit(r["name"], r)
    for proj in sorted(projects, key=lambda x: x["repo"]):
        name = proj["repo"]
        if proj.get("visibility") != "private" or name in seen:
            continue
        excluded += 1
        rep.add(name, INFO, "idle-workflows",
                "private repository, excluded from the idle-workflows check (private repositories are out of scope since 2026-12-08)")
    if not bad:
        rep.add("(registry)", PASS, "idle-workflows",
                "no workflow disabled for inactivity and no scheduled workflow idling across %d public repositories (%d private excluded)" % (checked, excluded))


# ---------------------------------------------------------------- commit identity
DEFAULT_COMMIT_IDENTITY = {
    "owner": "irvan-putra",
    "verified_emails": [
        "irvan.putra@gmail.com",
        "irvan-putra@users.noreply.github.com",
    ],
    "bot_patterns": ["[bot]", "noreply@github.com"],
    "maintainers": "MAINTAINERS",
    "contributors": "CONTRIBUTORS",
    # The identity guard is not here: it exists once, in cetakan's ci/pre-push-identity.sh, and a
    # repository installs it with ci/install-push-guard.sh instead of carrying a copy. What stays is
    # what every repository still carries and patuh still compares.
    "guard_paths": ["ci/push.sh",
                    "ci/record-contributor.py",
                    ".github/workflows/contributors.yml", "MAINTAINERS",
                    "ci/install-hooks.sh", "ci/hooks.pin"],
    "hook_pin": "ci/hooks.pin",
    "hook_source": "cetakan",
    "hook_paths": ["ci/hooks/pre-commit", "ci/hooks/pre-push"],
}


def _edits(a, b):
    """How many single-character edits turn one short string into the other.

    The plain Levenshtein distance, two rows at a time: the address that started
    the near-miss rule was the maintainer's with one letter missing, and the next
    typo is a different letter, so it is refused by distance rather than by name."""
    if a == b:
        return 0
    if not a or not b:
        return len(a) or len(b)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _plain_local(local):
    """An address's local part with what a mail provider ignores taken out: the
    dots Gmail does not read, and a +tag suffix."""
    return local.split("+", 1)[0].replace(".", "")


def maintainer_shaped_identity(name, email, rule):
    """Why this identity is the maintainer rather than a contributor, or None.

    The maintainer is never a contributor of his own repository (2026-12-25).
    On that day a commit carried irvan.puta@gmail.com, one letter short of the
    MAINTAINERS address, the contributors bot wrote that address into the
    repository's CONTRIBUTORS, and every check that trusts CONTRIBUTORS then
    accepted the very identity the guard exists to refuse. So an address one or
    two edits from a verified one on the same domain, the verified address with
    its dots or a tag changed, and the maintainer's own name are all refused
    here, whether or not a CONTRIBUTORS records them."""
    email = (email or "").strip().lower()
    name = (name or "").strip()
    local, _, domain = email.partition("@")
    for address in rule.get("verified_emails", []):
        address = address.strip().lower()
        m_local, _, m_domain = address.partition("@")
        if domain and domain == m_domain:
            if _edits(local, m_local) <= 2:
                return ("one or two edits from the maintainer's address %s" % address)
            if _plain_local(local) == _plain_local(m_local):
                return ("the maintainer's address %s with the dots or a tag changed" % address)
    maintainer_names = {re.sub(r"[\s_-]+", " ", n.strip().lower()).strip()
                        for n in rule.get("maintainer_names", [])}
    if name and re.sub(r"[\s_-]+", " ", name.lower()).strip() in maintainer_names:
        return "the maintainer's own name"
    return None


def unowned_identity(name, email, rule, recorded=()):
    """Why this identity belongs to nobody this family knows, or None.

    An allowlist, not a list of the addresses that have gone wrong so far. The
    blacklist this replaced named agent@instinct.com, irvan@vanipy.com and the
    name "Instinct Agent"; the next inventions were agent@instinct.local,
    singgah@users.noreply.github.com and bendang <dev@vanipy.com>, each one
    invisible to a rule written for the one before it. So what passes is only
    what the owner has verified, the people the repository itself records
    (`recorded`: the addresses in its CONTRIBUTORS), and bots. Everything else
    fails, whatever shape it takes, and the message says how to record somebody
    properly."""
    email = (email or "").strip().lower()
    name = (name or "").strip()
    if email in {e.lower() for e in rule.get("verified_emails", [])}:
        return None
    shaped = maintainer_shaped_identity(name, email, rule)
    if shaped:
        return ("%s, and the maintainer is not a contributor of his own repository, "
                "so recording it in CONTRIBUTORS does not make it somebody's" % shaped)
    if email in recorded:
        return None
    for p in rule.get("bot_patterns", []):
        p = p.lower()
        if p in email or p in name.lower():
            return None
    if not email:
        return "no address at all, so GitHub links the commit to nobody"
    return ("an address nobody here owns: not one of the owner's verified addresses, "
            "not recorded in this repository's CONTRIBUTORS, not a bot")


def repo_commit_log(owner, repo, workdir, url=None):
    """Every commit reachable from the default branch, with both identities.

    Author and committer live in the commit object, so a clone without file
    contents carries the whole history at a fraction of the repository's size.
    Its own directory: the drift check's full clone is left as it is, because
    its `git cherry` does read file contents.

    Every branch and tag, not only the default branch: an agent that pushes
    straight to a side branch writes the same wrong author there, and the
    2026-12-22 sweep found 38 such commits in kaji and sanggup. A clone does
    not fetch refs/pull, so a commit that only ever lived on a pull request's
    head is outside this check; the report says so rather than implying it was
    read."""
    dest = os.path.join(workdir, "identities-" + repo)
    if not os.path.isdir(os.path.join(dest, ".git")):
        subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none",
                        url or "https://github.com/%s/%s" % (owner, repo), dest],
                       check=True, capture_output=True, text=True, timeout=900)
    out = subprocess.run(["git", "-C", dest, "log", "--all",
                          "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%cI"],
                         capture_output=True, text=True, timeout=900)
    if out.returncode != 0:
        if "does not have any commits" in (out.stderr or ""):
            return []
        first = (out.stderr or "").strip().splitlines()
        raise RuntimeError((first[0][:200] if first else "git log failed"))
    commits = []
    for line in out.stdout.splitlines():
        if not line.strip():
            continue
        parts = (line.split("\x1f") + [""] * 6)[:6]
        commits.append({"sha": parts[0], "author": (parts[1], parts[2]),
                        "committer": (parts[3], parts[4]), "date": parts[5]})
    return commits


def local_commit_log(local_dir):
    """Every commit a local checkout carries, with both identities.

    The release gate runs offline on the caller's candidate tree, so there is no
    clone to make: this reads the checkout in front of it, which with the
    default checkout depth is the commit being pushed, and more when the caller
    fetched more. A commit that is about to land is the one worth catching."""
    def log(owner, repo, workdir):
        out = subprocess.run(["git", "-C", local_dir, "log", "--all",
                              "--format=%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%cI"],
                             capture_output=True, text=True, timeout=300)
        if out.returncode != 0:
            raise RuntimeError((out.stderr or "git log failed").strip()[:200])
        commits = []
        for line in out.stdout.splitlines():
            if not line.strip():
                continue
            parts = (line.split("\x1f") + [""] * 6)[:6]
            commits.append({"sha": parts[0], "author": (parts[1], parts[2]),
                            "committer": (parts[3], parts[4]), "date": parts[5]})
        return commits
    return log


def contributors_in(text):
    """The addresses a CONTRIBUTORS file records, lowercased.

    The file is the Linux kernel's CREDITS shape: N: the name a commit carries,
    E: the address it carries, D: what they contributed and where the record of
    it is. Only the E: lines are read, so the prose around them is free. A file
    with no E: line records nobody, which is the right answer for a repository
    every commit in is the maintainer's."""
    found = set()
    for line in (text or "").splitlines():
        m = re.match(r"^E:[ \t]*([^ \t]+)", line)
        if m:
            found.add(m.group(1).strip().lower())
    return found


def repo_contributors(workdir, repo):
    """The addresses one repository records, read from the clone the identity
    check already made: a clone without file contents still carries this file,
    fetched on demand. A repository with no CONTRIBUTORS records nobody."""
    dest = os.path.join(workdir, "identities-" + repo)
    out = subprocess.run(["git", "-C", dest, "show", "HEAD:CONTRIBUTORS"],
                         capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        return set()
    return contributors_in(out.stdout)


def local_contributors(local_dir):
    """The addresses the candidate checkout records.

    The release gate runs offline on the caller's candidate tree, so the list to
    read is the one in front of it. A tree without the file records nobody, which
    is the same answer the guard script gives."""
    def read(repo):
        path = os.path.join(local_dir, "CONTRIBUTORS")
        if not os.path.isfile(path):
            return set()
        with open(path, encoding="utf-8") as f:
            return contributors_in(f.read())
    return read


def commit_branches(workdir, repo, sha):
    """The branches a commit sits on, as the report names them."""
    dest = os.path.join(workdir, "identities-" + repo)
    out = subprocess.run(["git", "-C", dest, "branch", "-r", "--contains", sha,
                          "--format=%(refname:short)"], capture_output=True, text=True, timeout=120)
    names = [b.split("origin/", 1)[-1] for b in out.stdout.split()]
    return sorted(n for n in names if n and n != "HEAD")


def check_commit_identity(rep, repositories, rule, workdir, log=None, branches=None,
                          contributors=None, where="every branch and tag"):
    """No commit may carry an identity this family does not know.

    One FAIL per identity rather than per commit: the report names the address,
    which field carries it, how many commits, the newest one and the branches
    it sits on, because the fix is one history rewrite per address. The owner's
    verified addresses, the people the repository's own CONTRIBUTORS records, and
    bots pass untouched (his standing rule is to leave those alone). Fail closed:
    a history that cannot be read is a FAIL, never a skip, and so is a
    CONTRIBUTORS that cannot be read, because then nobody can be told apart from
    an address an agent invented.

    Family-wide by design, so it reads every repository in the owner listing
    and not only the ones with full checks: most of the repositories that
    commits land in are inventory-only. Forks are skipped: an upstream
    project's history carries its own authors and is not ours to rewrite."""
    log = log or repo_commit_log
    branches = branches or commit_branches
    contributors = contributors or (lambda repo: repo_contributors(workdir, repo))
    owner = rule.get("owner", "irvan-putra")
    fix_to = ", ".join(rule.get("verified_emails", [])) or "the verified identity"
    scanned = commits_seen = empty = unreadable = forks = 0
    dirty = []
    for r in sorted(repositories, key=lambda x: x["name"]):
        name = r["name"]
        if r.get("fork"):
            forks += 1
            continue
        try:
            commits = log(owner, name, workdir)
        except Exception as e:
            unreadable += 1
            rep.add(name, FAIL, "commit-identity",
                    "history not read, so its identities are not proven either way: %s" % e)
            continue
        if not commits:
            empty += 1
            rep.add(name, SKIP, "commit-identity", "no commit on any branch")
            continue
        try:
            recorded = contributors(name)
        except Exception as e:
            unreadable += 1
            rep.add(name, FAIL, "commit-identity",
                    "CONTRIBUTORS not read, so which addresses this repository records is not "
                    "proven either way: %s" % e)
            continue
        scanned += 1
        commits_seen += len(commits)
        offenders = {}
        for c in commits:
            for field in ("author", "committer"):
                who, email = c[field]
                why = unowned_identity(who, email, rule, recorded)
                if not why:
                    continue
                key = (field, who.strip(), email.strip().lower(), why)
                entry = offenders.setdefault(key, {"count": 0, "sha": c["sha"], "date": c.get("date")})
                entry["count"] += 1
        if not offenders:
            continue
        dirty.append(name)
        for (field, who, email, why), entry in sorted(offenders.items(),
                                                      key=lambda kv: (-kv[1]["count"], kv[0])):
            where = branches(workdir, name, entry["sha"]) or ["no branch"]
            rep.add(name, FAIL, "commit-identity",
                    "%s %s <%s> on %d of %d commits (newest %s, %s, on %s): %s; rewrite these commits "
                    "to %s, or record the address in this repository's CONTRIBUTORS with the reason "
                    "it belongs to somebody"
                    % (field, who, email, entry["count"], len(commits), entry["sha"][:7],
                       entry["date"], ", ".join(where), why, fix_to))
    if dirty:
        rep.add("(registry)", FAIL, "commit-identity",
                "an identity nobody owns carries commits in %d of %d repositories (%d commits read, "
                "%s); each row above names the address, the field and where it sits"
                % (len(dirty), scanned, commits_seen, where))
    elif not unreadable:
        rep.add("(registry)", PASS, "commit-identity",
                "no unowned identity in %d commits across %d repositories, %s, author and committer "
                "both, against each repository's own CONTRIBUTORS (%d empty repositories, %d forks "
                "skipped, pull-request heads not fetched by a clone)"
                % (commits_seen, scanned, where, empty, forks))


def repo_commit_messages(owner, repo, workdir, url=None):
    """Every commit's subject and body, from the same clone the identity check uses.

    Separate from repo_commit_log so that check's format stays as it was: this
    one reads %s and %b, which can carry anything, and joins them with a record
    separator of its own. The clone is shared, so reading the messages costs a
    second git log rather than a second clone."""
    dest = os.path.join(workdir, "identities-" + repo)
    if not os.path.isdir(os.path.join(dest, ".git")):
        subprocess.run(["git", "clone", "-q", "--no-checkout", "--filter=blob:none",
                        url or "https://github.com/%s/%s" % (owner, repo), dest],
                       check=True, capture_output=True, text=True, timeout=900)
    out = subprocess.run(["git", "-C", dest, "log", "--all",
                          "--format=%H%x1f%an%x1f%ae%x1f%aI%x1f%cI%x1f%s%x1f%b%x1e"],
                         capture_output=True, text=True, timeout=900)
    if out.returncode != 0:
        if "does not have any commits" in (out.stderr or ""):
            return []
        first = (out.stderr or "").strip().splitlines()
        raise RuntimeError((first[0][:200] if first else "git log failed"))
    return _commit_records(out.stdout)


COMMIT_LOG_FORMAT = "%H%x1f%an%x1f%ae%x1f%aI%x1f%cI%x1f%s%x1f%b%x1e"


def _commit_records(text):
    """The commits in one git log written with COMMIT_LOG_FORMAT."""
    commits = []
    for record in text.split("\x1e"):
        if not record.strip():
            continue
        parts = (record.lstrip("\n").split("\x1f") + [""] * 7)[:7]
        commits.append({"sha": parts[0], "author": (parts[1], parts[2]),
                        "author_date": parts[3], "date": parts[4],
                        "subject": parts[5].strip(), "body": parts[6].strip()})
    return commits


def clone_commit_messages(clone):
    """Every commit's subject and body, read from a clone the gate already has.

    The registry path clones a repository of its own to read its history; the
    per-repository gate is handed the checkout it is judging, so reading the
    same history costs one `git log` and no clone at all. That is what makes it
    affordable to judge commit kinds on every push rather than in a later
    registry run (2026-12-29: `fix:` landed on bendang with every gate green,
    because the per-repository gate never ran the check)."""
    out = subprocess.run(["git", "-C", clone, "log", "--all", "--format=" + COMMIT_LOG_FORMAT],
                         capture_output=True, text=True, timeout=900)
    if out.returncode != 0:
        if "does not have any commits" in (out.stderr or ""):
            return []
        first = (out.stderr or "").strip().splitlines()
        raise RuntimeError((first[0][:200] if first else "git log failed"))
    return _commit_records(out.stdout)


def check_commit_titles(rep, repositories, rule, workdir, log=None, identity_rule=None):
    """Every commit title carries the issue number it belongs to.

    Irvan, app chat 2026-12-26 10:32: every commit title and pull request title
    carries the issue number it belongs to, like "Fix the empty navigation stack
    (#6)", and when the issue is not in the title the body links to the issue
    comment. From the moment he said it: history before that instant is not
    judged, because a rule cannot be met by commits already written.

    A commit passes on either half: "(#6)" in the subject, or a link to an
    issue in the body. Bots are exempt, as they are for identity - the
    discovery commit and a workflow's own commit answer to no issue. Merge
    commits are exempt too: GitHub writes their subject, and it names the pull
    request in its own shape.

    Pull request titles are outside this check: patuh does not read pull
    requests, and the rule says so rather than passing on the half it can see.
    """
    log = log or repo_commit_messages
    owner = rule.get("owner", "irvan-putra")
    since = _parse_iso(rule.get("since")) if rule.get("since") else None
    if since is None:
        rep.add("(registry)", FAIL, "commit-title",
                "the rule names no start, so which commits it applies to is unproven")
        return
    pattern = re.compile(rule.get("pattern") or r"\(#[0-9]+(?:, *#[0-9]+)*\)")
    link = re.compile(rule.get("issue_link") or
                      r"github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[0-9]+")
    bot_patterns = (identity_rule or {}).get("bot_patterns") or ["[bot]", "noreply@github.com",
                                                                "actions@github.com"]
    # A commit that cannot be amended is named, with its reason, rather than
    # taught to pass: main is a protected branch on every repository, so a
    # message already pushed cannot be rewritten.
    skip = set()
    for entry in rule.get("cannot_be_amended") or []:
        repo = str((entry or {}).get("repo") or "").strip()
        sha = str((entry or {}).get("sha") or "").strip()
        why = str((entry or {}).get("why") or "").strip()
        if not repo or not sha or not why:
            rep.add("(registry)", FAIL, "commit-title",
                    "an entry in commit_titles.cannot_be_amended names no repository, no sha or no reason")
            continue
        skip.add((repo, sha))

    def is_bot(who, email):
        for p in bot_patterns:
            if p in (email or "") or p in (who or ""):
                return True
        return False

    scanned = judged = unreadable = 0
    bad = []
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            commits = log(owner, name, workdir)
        except Exception as e:
            unreadable += 1
            rep.add(name, FAIL, "commit-title",
                    "history not read, so its titles are not proven either way: %s" % e)
            continue
        scanned += 1
        late = []
        for c in commits:
            if (name, c.get("sha")) in skip:
                continue
            when = _parse_iso(c.get("date"))
            if when is None or when < since:
                continue
            who, email = c.get("author") or ("", "")
            if is_bot(who, email) or c.get("subject", "").startswith("Merge "):
                continue
            late.append(c)
        judged += len(late)
        missing = [c for c in late
                   if not pattern.search(c.get("subject") or "")
                   and not link.search(c.get("body") or "")]
        if not missing:
            continue
        bad.append(name)
        shown = "; ".join("%s %r" % (c["sha"][:7], c["subject"][:60]) for c in missing[:3])
        rep.add(name, FAIL, "commit-title",
                "%d of %d commits since %s carry no issue number in the title and no issue link "
                "in the body: %s%s"
                % (len(missing), len(late), rule.get("since"), shown,
                   " and %d more" % (len(missing) - 3) if len(missing) > 3 else ""))
    if bad:
        rep.add("(registry)", FAIL, "commit-title",
                "%d of %d repositories have a commit with no issue number (%d commits judged since %s)"
                % (len(bad), scanned, judged, rule.get("since")))
    elif unreadable:
        # A repository whose history could not be read already failed; a PASS
        # summary beside it would read as a clean run with a note.
        pass
    else:
        rep.add("(registry)", PASS, "commit-title",
                "every one of %d commits since %s names its issue, across %d repositories "
                "(bots and merge commits exempt, %d commit(s) named as not amendable; pull request "
                "titles are not read)"
                % (judged, rule.get("since"), scanned, len(skip)))


_ISSUE_TITLE = re.compile(r"\(#([0-9]+)\)")
_ISSUE_LINK = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/issues/([0-9]+)")


def named_issue(commit, repo):
    """(repository, number) the commit names, title first, then a body link."""
    found = _ISSUE_TITLE.search(commit.get("subject") or "")
    if found:
        return repo, int(found.group(1))
    found = _ISSUE_LINK.search(commit.get("body") or "")
    if found:
        return "%s/%s" % (found.group(1), found.group(2)), int(found.group(3))
    return None


def _no_such_issue(error):
    """The read was refused because that repository has no such issue.

    A 404 is the only answer that says the number is not an issue there. Every
    other refusal - a 403 from the budget floor, a 429, a timeout - says nothing
    about the issue, so it is kept apart and reported as a read that failed.
    """
    return isinstance(error, urllib.error.HTTPError) and getattr(error, "code", None) == 404


def check_issue_first(rep, repositories, rule, workdir, log=None, get=None, owner=None):
    """The issue existed before the commit that does the work.

    Irvan, app chat 2026-12-26 10:38: GitHub records each issue's creation
    time, so issue-first is not a matter of judgement after all. Every commit
    written since the rule started that names an issue is checked against that
    issue's created_at, and the failure says which one is later.

    The blind spot is stated rather than implied: this reads the commit, not
    the work before it. An issue opened halfway through a piece of work still
    passes, because the commit came after it. What it does catch is the case
    the rule was written for - work pushed first and an issue opened after it.

    A commit that names no issue is left to the commit-title rule rather than
    reported twice.

    A reference is only this repository's to judge when this repository has the
    issue. "(#11)" in a commit synced from the repository the work was done in
    names that repository's #11, so a 404 here means the number is not an issue
    in this repository at all: it is not a finding, and it is not counted. A
    read that fails for any other reason is reported as a read that failed, not
    as a commit out of order, because it proved nothing either way - the same
    shape as a refused read elsewhere in this file, which is a SKIP and never a
    verdict.
    """
    log = log or repo_commit_messages
    get = get or api_get
    owner = owner or rule.get("owner") or "irvan-putra"
    since = _parse_iso(rule.get("since")) if rule.get("since") else None
    if since is None:
        rep.add("(registry)", FAIL, "issue-first",
                "the rule names no start, so which commits it applies to is unproven")
        return
    issues = {}
    scanned = judged = unnamed = 0
    bad = []
    absent_repos = absent_commits = unread_repos = unread_commits = 0

    def created_at(repo, number):
        key = (repo, number)
        if key in issues:
            return issues[key]
        try:
            issue = get("%s/repos/%s/issues/%d" % (GH_API, repo, number))
            when = _parse_iso(issue.get("created_at"))
            if when is None:
                raise RuntimeError("no created_at in the reply")
            issues[key] = when
        except Exception as e:
            issues[key] = e
        return issues[key]

    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            commits = log(owner, name, workdir)
        except Exception as e:
            rep.add(name, FAIL, "issue-first",
                    "history not read, so its issues are not proven either way: %s" % e)
            continue
        scanned += 1
        late = [c for c in commits
                if (_parse_iso(c.get("author_date") or c.get("date")) or since) >= since]
        late = [c for c in late if not (c.get("subject") or "").startswith("Merge ")]
        missed = []
        absent = []
        unread = []
        for c in late:
            named = named_issue(c, "%s/%s" % (owner, name))
            if named is None:
                unnamed += 1
                continue
            judged += 1
            repo, number = named
            opened = created_at(repo, number)
            authored = _parse_iso(c.get("author_date") or c.get("date"))
            if authored is None:
                missed.append("%s has no readable author date, so its order against %s#%d is "
                              "unproven" % (c["sha"][:7], repo, number))
            elif isinstance(opened, Exception):
                if _no_such_issue(opened):
                    absent.append("%s names %s#%d, and that repository has no issue %d"
                                  % (c["sha"][:7], repo, number, number))
                else:
                    unread.append("%s names %s#%d, which could not be read: %s"
                                  % (c["sha"][:7], repo, number, opened))
            elif opened > authored:
                missed.append("%s %r was authored %s, and %s#%d was opened later at %s"
                              % (c["sha"][:7], (c.get("subject") or "")[:50],
                                 c.get("author_date"), repo, number, opened.isoformat()))
        if missed:
            bad.append(name)
            rep.add(name, FAIL, "issue-first",
                    "%d commit(s) whose issue was opened after them: %s%s"
                    % (len(missed), "; ".join(missed[:3]),
                       " and %d more" % (len(missed) - 3) if len(missed) > 3 else ""))
        if absent:
            absent_repos += 1
            absent_commits += len(absent)
            rep.add(name, REVIEW, "issue-first",
                    "%d commit(s) name an issue number this repository does not have, so the "
                    "order cannot be judged here: %s%s"
                    % (len(absent), "; ".join(absent[:3]),
                       " and %d more" % (len(absent) - 3) if len(absent) > 3 else ""))
        if unread:
            unread_repos += 1
            unread_commits += len(unread)
            rep.add(name, REVIEW, "issue-first",
                    "%d commit(s) name an issue that could not be read, so the order is unproven: "
                    "%s%s" % (len(unread), "; ".join(unread[:3]),
                              " and %d more" % (len(unread) - 3) if len(unread) > 3 else ""))
    if absent_repos:
        rep.add("(registry)", REVIEW, "issue-first",
                "%d of %d repositories name an issue number they do not have (%d commit(s)); the "
                "number belongs to a repository the work was synced from, so it is not counted "
                "against them" % (absent_repos, scanned, absent_commits))
    if unread_repos:
        rep.add("(registry)", REVIEW, "issue-first",
                "%d of %d repositories name an issue the run could not read (%d commit(s)), so "
                "their order is unproven rather than wrong" % (unread_repos, scanned, unread_commits))
    if bad:
        rep.add("(registry)", FAIL, "issue-first",
                "%d of %d repositories have a commit older than the issue it names (%d commits "
                "judged since %s, %d with no issue named and left to commit-title)"
                % (len(bad), scanned, judged, rule.get("since"), unnamed))
    elif not (absent_commits or unread_commits):
        # Not printed when a reference could not be judged: "every one names an
        # issue opened before it" beside "3 could not be read" is the report
        # claiming more than the run did. The REVIEW rows above say what was
        # read and what was not.
        rep.add("(registry)", PASS, "issue-first",
                "every one of %d commits since %s names an issue opened before it (%d with no "
                "issue named and left to commit-title); the check sees the commit, not the work "
                "before it, so an issue opened halfway through still passes"
                % (judged, rule.get("since"), unnamed))


def offline_repo_entry(name, projects):
    """The repository entry the offline gates get for one project.

    The registry records whether a repository is a fork, and the gates skip forks: an upstream's
    commits and guard files are not this family's to answer for. They can only skip one when the
    entry carries the flag, and a one-field entry silently checked a fork as if it were an ordinary
    repository, which is how unggun failed the pre-publish gate on six of upstream Obtainium's files
    (2026-12-24)."""
    proj = next((p for p in projects if p.get("repo") == name), {})
    return {"name": name, "fork": bool(proj.get("fork")), "private": bool(proj.get("private"))}


def check_push_guard(rep, repositories, rule, source_dir, get=None, reader=None):
    """Every repository carries the same guard files, byte for byte, and its own CONTRIBUTORS.

    The identity guard exists once, in cetakan, and a repository commits only the installer
    that fetches it; ci/push.sh runs that installed guard and refuses to push a commit that
    does not carry the checked identity; MAINTAINERS is the list they read, and
    ci/record-contributor.py with its workflow records the people a pull request
    brings. They live in each repository because that is where an agent's clone
    finds them, and they are copies of patuh's own files: a copy that drifts, or
    that is missing, is how an environment quietly goes back to inventing an
    address. CONTRIBUTORS is the exception, because every repository's list of
    people is its own: it is required and read, never compared. Forks and
    private repositories are outside the public listing this check reads.
    `reader` replaces the API with any callable that returns a path's bytes,
    which is how the offline release gate reads the candidate checkout it already
    has."""
    get = get or api_get
    owner = rule.get("owner", "irvan-putra")
    paths = rule.get("guard_paths", DEFAULT_COMMIT_IDENTITY["guard_paths"])
    contributors_path = rule.get("contributors", "CONTRIBUTORS")
    want = {}
    for p in paths:
        with open(os.path.join(source_dir, p), "rb") as f:
            want[p] = f.read()
    checked = forks = private = 0
    bad = 0
    for r in sorted(repositories, key=lambda x: x["name"]):
        name = r["name"]
        if r.get("fork"):
            forks += 1
            continue
        if r.get("private"):
            private += 1
            continue
        checked += 1

        def fetch(p):
            if reader is not None:
                return reader(name, p)
            got = get("%s/repos/%s/%s/contents/%s" % (GH_API, owner, name, p))
            if got.get("encoding") != "base64" or not got.get("content"):
                raise KeyError("no base64 content in the response")
            return base64.b64decode(got["content"])

        for p in paths:
            try:
                body = fetch(p)
            except Exception as e:
                bad += 1
                rep.add(name, FAIL, "push-guard", "%s missing or unreadable: %s" % (p, e))
                continue
            if body != want[p]:
                bad += 1
                rep.add(name, FAIL, "push-guard",
                        "%s differs from patuh's copy; run tools/sync_push_guard.py to replace it"
                        % p)
        # Its own list of people, so required rather than compared: a repository
        # with no contributor still carries the file, saying so.
        try:
            fetch(contributors_path)
        except Exception as e:
            bad += 1
            rep.add(name, FAIL, "push-guard",
                    "%s missing or unreadable: %s" % (contributors_path, e))
    if not bad:
        rep.add("(registry)", PASS, "push-guard",
                "all %d public owner repositories carry %s, byte-identical to patuh's, and their own "
                "%s (%d forks and %d private repositories outside)"
                % (checked, ", ".join(paths), contributors_path, forks, private))


HOOK_PIN_LINE = re.compile(r"REF=([0-9a-f]{40}) PRE_COMMIT=([0-9a-f]{64}) PRE_PUSH=([0-9a-f]{64})")


def parse_hook_pin(text):
    """The ref and the two digests ci/hooks.pin names, or None if the line is not one.

    One line, three fields, in that order: anything else is a pin nobody can
    compare, and a pin nobody can compare is a pin that has already drifted."""
    for line in text.splitlines():
        m = HOOK_PIN_LINE.search(line)
        if m:
            return {"ref": m.group(1), "pre": m.group(2), "push": m.group(3)}
    return None


def check_hook_pins(rep, repositories, rule, get=None):
    """Every repository pins the same cetakan commit, and the digests hash the hooks there.

    The hook body lives in cetakan alone and each repository carries only the
    installer and one line naming the version. The line is worth nothing if it
    can say anything, so two things are checked. The digests in cetakan's own
    line must hash the hooks actually at the commit it names: that catches a
    digest edited by hand and a cetakan commit that moved without a pin bump.
    And every other repository's line must be cetakan's line, field for field:
    that catches a repository left on an older cetakan, which would otherwise
    keep installing an older hook for as long as nobody looked.

    `get` replaces the API, the same way check_push_guard takes one."""
    get = get or api_get
    owner = rule.get("owner", "irvan-putra")
    pin_path = rule.get("hook_pin", "ci/hooks.pin")
    source = rule.get("hook_source", "cetakan")
    hooks = rule.get("hook_paths", ["ci/hooks/pre-commit", "ci/hooks/pre-push"])
    if len(hooks) != 2:
        rep.add("(registry)", SKIP, "hook-pin",
                "this check reads one pre-commit and one pre-push hook, and the rule names %d"
                % len(hooks))
        return

    def fetch(name, path, ref=None):
        url = "%s/repos/%s/%s/contents/%s" % (GH_API, owner, name, path)
        if ref:
            url += "?ref=" + ref
        try:
            got = get(url)
        except Exception as e:
            # 403 is the token's scope, not the file: a public repository reads
            # anonymously. Anything else is a real failure and stays one.
            if getattr(e, "code", None) != 403:
                raise
            got = api_get_public(url)
        if got.get("encoding") != "base64" or not got.get("content"):
            raise KeyError("no base64 content in the response")
        return base64.b64decode(got["content"])

    try:
        source_pin = parse_hook_pin(fetch(source, pin_path).decode("utf-8", "replace"))
    except Exception as e:
        rep.add("(registry)", FAIL, "hook-pin",
                "%s/%s is missing or unreadable, so nothing can be compared to it: %s"
                % (source, pin_path, e))
        return
    if source_pin is None:
        rep.add("(registry)", FAIL, "hook-pin",
                "%s/%s does not name a ref and two digests on one line" % (source, pin_path))
        return

    bad = 0
    for path, want in ((hooks[0], source_pin["pre"]), (hooks[1], source_pin["push"])):
        try:
            body = fetch(source, path, ref=source_pin["ref"])
        except Exception as e:
            bad += 1
            rep.add("(registry)", FAIL, "hook-pin",
                    "%s at %s %s is missing or unreadable, so the pin names a hook nobody can fetch: %s"
                    % (path, source, source_pin["ref"][:8], e))
            continue
        got = hashlib.sha256(body).hexdigest()
        if got != want:
            bad += 1
            rep.add("(registry)", FAIL, "hook-pin",
                    "%s at %s %s hashes to %s, but %s/%s pins %s: the pin and the hook have parted"
                    % (path, source, source_pin["ref"][:8], got, source, pin_path, want))

    checked = forks = private = 0
    for r in sorted(repositories, key=lambda x: x["name"]):
        name = r["name"]
        if r.get("fork"):
            forks += 1
            continue
        if r.get("private"):
            private += 1
            continue
        if name == source:
            continue
        checked += 1
        try:
            line = fetch(name, pin_path).decode("utf-8", "replace")
        except Exception as e:
            bad += 1
            rep.add(name, FAIL, "hook-pin", "%s missing or unreadable: %s" % (pin_path, e))
            continue
        got = parse_hook_pin(line)
        if got != source_pin:
            bad += 1
            rep.add(name, FAIL, "hook-pin",
                    "%s pins %s, and %s pins %s; the installer here would fetch a different hook"
                    % (pin_path, (got or {}).get("ref", "nothing it can read")[:8],
                       source, source_pin["ref"][:8]))
    if not bad:
        rep.add("(registry)", PASS, "hook-pin",
                "all %d public owner repositories pin %s %s, and its digests hash the hooks at that "
                "commit (%d forks and %d private repositories outside)"
                % (checked, source, source_pin["ref"][:8], forks, private))


# ---------------------------------------------------------------- branches
def branch_git_facts(owner, repo, branches, default_branch, workdir, url=None):
    """What each branch actually carries, read with git.

    `live` counts the commits on the branch whose patch is not already on the
    default branch. git cherry compares patch ids, not ancestry, and that is
    the point: after a history rewrite the old branch's commits are
    pre-rewrite objects that are no longer ancestors of main, so an ancestry
    test calls them unmerged work. A rewrite of author, date or message does
    not change a patch id, so the same work still reads as merged."""
    dest = os.path.join(workdir, "branches-" + repo)
    if not os.path.isdir(os.path.join(dest, ".git")):
        subprocess.run(["git", "clone", "-q", "--no-checkout",
                        url or "https://github.com/%s/%s" % (owner, repo), dest],
                       check=True, capture_output=True, text=True, timeout=900)
    facts = {}
    for b in branches:
        ref = "origin/" + b
        tip = subprocess.run(["git", "-C", dest, "log", "-1", "--format=%cI", ref],
                             capture_output=True, text=True, timeout=120)
        if tip.returncode != 0:
            raise RuntimeError("branch %s not readable: %s" % (b, (tip.stderr or "").strip()[:200]))
        cherry = subprocess.run(["git", "-C", dest, "cherry", "origin/" + default_branch, ref],
                                capture_output=True, text=True, timeout=300)
        if cherry.returncode != 0:
            raise RuntimeError("branch %s cannot be compared with %s: %s"
                               % (b, default_branch, (cherry.stderr or "").strip()[:200]))
        live = sum(1 for line in cherry.stdout.splitlines() if line.startswith("+"))
        facts[b] = {"tip": tip.stdout.strip(), "live": live}
    return facts


def _parse_iso(value):
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        when = datetime.datetime.fromisoformat(text)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return when


def check_branch_drift(rep, projects, repositories, rule, workdir, get=None, git_facts=None, now=None):
    """Dead branches fail; every other branch is reported and never fails.

    FAILS: a branch with no open pull request, no commit that is not already
    on the default branch, and no commit within `grace_days`. That is the
    drift cleaned up in kaji on 2026-12-18: merged work whose branch was left
    behind.

    NEVER FAILS, only reported: the head branch of an open pull request (in
    this repository, or for a fork in the upstream repository it targets), a
    branch on a fork that tracks the upstream branch of the same name, and
    any branch carrying commits that are not on the default branch.

    The trap this is built around: after a history rewrite an old leftover
    branch looks like unmerged work, because its commits are the pre-rewrite
    objects. 'On main' is therefore decided by patch id (git cherry), so a
    rewritten repository does not read as having live work."""
    get = get or api_get
    git_facts = git_facts or branch_git_facts
    owner = rule.get("owner", "irvan-putra")
    grace = int(rule.get("grace_days", 7))
    now = now or datetime.datetime.now(datetime.timezone.utc)
    scanned = branches_seen = 0
    dead = live_n = pr_n = upstream_n = recent_n = archived = 0
    for r in sorted(repositories, key=lambda x: x["name"]):
        name = r["name"]
        default = r.get("default_branch") or "main"
        if r.get("archived"):
            archived += 1
            continue
        try:
            listing = get("%s/repos/%s/%s/branches?per_page=100" % (GH_API, owner, name))
            branches = [b["name"] for b in listing]
        except Exception as e:
            dead += 1
            rep.add(name, FAIL, "branch-drift",
                    "branches not read, so drift is not proven either way: %s" % e)
            continue
        extra = sorted(b for b in branches if b != default)
        if not extra:
            continue
        scanned += 1
        branches_seen += len(extra)
        parent_branches = {}
        parent_full = None
        if r.get("fork"):
            try:
                parent_full = (get("%s/repos/%s/%s" % (GH_API, owner, name)).get("parent") or {}).get("full_name")
                if parent_full:
                    parent_branches = {b["name"]: b["commit"]["sha"]
                                       for b in get("%s/repos/%s/branches?per_page=100" % (GH_API, parent_full))}
            except Exception:
                parent_full, parent_branches = None, {}
        try:
            facts = git_facts(owner, name, extra, default, workdir)
        except Exception as e:
            dead += 1
            rep.add(name, FAIL, "branch-drift",
                    "branch contents not read, so drift is not proven either way: %s" % e)
            continue
        recent = []
        for b in extra:
            fact = facts.get(b) or {}
            live = int(fact.get("live") or 0)
            tip = fact.get("tip")
            when = _parse_iso(tip)
            age = (now - when).days if when else None
            pr = None
            try:
                hits = get("%s/repos/%s/%s/pulls?state=open&head=%s:%s&per_page=10"
                           % (GH_API, owner, name, owner, b))
                if hits:
                    pr = "#%s" % hits[0].get("number")
            except Exception:
                pr = None
            if pr:
                pr_n += 1
                rep.add(name, INFO, "branch-pr",
                        "branch %s is the head of open pull request %s here; reported, never a failure" % (b, pr))
                continue
            if r.get("fork"):
                upstream_pr = None
                if parent_full:
                    try:
                        hits = get("%s/repos/%s/pulls?state=open&head=%s:%s&per_page=10"
                                   % (GH_API, parent_full, owner, b))
                        if hits:
                            upstream_pr = "%s#%s" % (parent_full, hits[0].get("number"))
                    except Exception:
                        upstream_pr = None
                if upstream_pr:
                    pr_n += 1
                    rep.add(name, INFO, "branch-pr",
                            "branch %s is the head of upstream pull request %s; reported, never a failure"
                            % (b, upstream_pr))
                    continue
                if b in parent_branches:
                    upstream_n += 1
                    rep.add(name, INFO, "branch-upstream",
                            "branch %s tracks the upstream branch of the same name on %s; reported, never a failure"
                            % (b, parent_full))
                    continue
            if live:
                live_n += 1
                rep.add(name, INFO, "branch-live",
                        "branch %s carries %d commit(s) whose patch is not on %s; reported, never a failure"
                        % (b, live, default))
                continue
            if age is None:
                dead += 1
                rep.add(name, FAIL, "branch-drift",
                        "branch %s has no open pull request, carries nothing that is not already on %s, "
                        "and its last commit date could not be read" % (b, default))
                continue
            if age > grace:
                dead += 1
                rep.add(name, FAIL, "branch-drift",
                        "branch %s has no open pull request, carries nothing that is not already on %s, "
                        "and has had no commit for %d days (last %s); delete it or open a pull request"
                        % (b, default, age, tip))
                continue
            recent.append("%s (%d day%s)" % (b, age, "" if age == 1 else "s"))
        if recent:
            recent_n += len(recent)
            rep.add(name, INFO, "branch-merged",
                    "%d merged branch(es) with no open pull request, still inside the %d-day grace: %s"
                    % (len(recent), grace, ", ".join(recent)))
    if not dead:
        rep.add("(registry)", PASS, "branch-drift",
                "%d repositories scanned, %d with branches besides their default; no dead branch. "
                "Live work means a commit whose patch is not already on the default branch, so a "
                "rewritten history does not read as live (%d live, %d open-PR heads, %d upstream "
                "branches, %d merged within %d days, %d archived repositories skipped)"
                % (len(repositories), scanned, live_n, pr_n, upstream_n, recent_n, grace, archived))


def discovery_new_repos(projects, repositories):
    """Owner repositories the registry does not know. Discovery reports and
    proposes; enrollment stays a human decision (Irvan, WhatsApp 2026-11-23 13:13)."""
    registered = {p["repo"] for p in projects}
    return sorted(r["name"] for r in repositories if r["name"] not in registered)


def weekly_audit_overdue(scheduled_runs, now, max_age_days=7):
    """True when the weekly audit (patuh.yml's Monday schedule) has no
    scheduled run within max_age_days. Never having fired counts as
    overdue. scheduled_runs: newest-first list of run dicts with
    created_at ISO strings. Catch-up approved by Irvan (WhatsApp
    2026-11-23 13:57) after the first scheduled fire never happened."""
    import datetime
    if not scheduled_runs:
        return True
    newest = max(r["created_at"] for r in scheduled_runs)
    ts = datetime.datetime.fromisoformat(newest.replace("Z", "+00:00"))
    return (now - ts) > datetime.timedelta(days=max_age_days)


def propose_coverage(repo, tree_paths):
    """Best-guess coverage tier for an unregistered repository, from repo
    metadata and file paths. A proposal for a human, never an enrollment:
    patuh never writes a baseline or a caller workflow on its own."""
    if repo.get("archived"):
        return ("inventory-only",
                "archived repository; presence watched, nothing qualified")
    paths = set(tree_paths)
    if any(p.endswith("src/main/AndroidManifest.xml") for p in paths) or "pubspec.yaml" in paths:
        return ("android-app",
                "Android app source present; needs a qualified baseline "
                "(module, package, label, permissions, icon) before any gate")
    if "index.html" in paths or any(p.endswith(".html") for p in paths):
        return ("web-site", "HTML pages present; web hygiene and naming checks may fit")
    # A site whose pages are built rather than committed: semat commits no HTML at all, only
    # data/ and site/assets/ and a build script, and deploys _site to Pages. Judging that from a
    # Pages workflow alone would call 35 of 95 repositories a site, most of them Android apps with
    # a landing page, so the signal is the HTML validator's config: a repository that configures
    # an HTML validator and commits no HTML is building the HTML. Measured on 2026-12-30, that
    # flips exactly one repository, semat.
    if any(os.path.basename(p) in (".htmlvalidate.json", ".htmlvalidate.jsonc") for p in paths):
        return ("web-site", "an HTML validator is configured and no HTML is committed, so the "
                            "pages are built; web hygiene and naming checks may fit")
    return ("inventory-only", "no app or site signals; presence watched, nothing qualified")


def check_gallery_coverage(rep, projects, cards, apps_with_release=None):
    by_app = current_gallery_by_app(cards)
    for proj in projects:
        if proj.get("kind") != "android-app":
            continue  # the apps catalog only covers APKs, not websites
        if apps_with_release is not None and proj["app"] not in apps_with_release:
            # no published APK, so a missing card is not a defect
            continue
        if proj["app"] not in by_app:
            rep.add(proj["app"], FAIL, "gallery-card",
                    "app has a published release but no gallery card")


def check_source_tree(rep, proj, conv, workdir, offline):
    """Every check that reads the repository's own files: the clone, its
    patuh.json overrides, hygiene, naming, module/version, extra modules, icon.

    Returns (merged project, version); version is None for a website. A clone
    that fails is reported as a FAIL row and returns (None, None), which the
    caller reads as "nothing else to check for this project"."""
    app = proj["app"]
    kind = proj.get("kind")
    try:
        clone = ensure_clone(conv["owner"], proj["repo"], workdir, offline)
    except subprocess.CalledProcessError as e:
        rep.add(app, FAIL, "clone", "could not clone: %s" % e)
        return None, None
    # The commit every verdict about this repository is about (main, 2026-12-29 17:38): twice
    # today a gate line was read as current when it belonged to an older commit, and a report that
    # names the commit it read makes that mistake visible here rather than in an argument later.
    try:
        head = subprocess.check_output(
            ["git", "-C", clone, "rev-parse", "HEAD"], text=True
        ).strip()
        rep.add(app, INFO, "checked-commit", "%s@%s" % (proj["repo"], head[:12]))
    except Exception as e:
        rep.add(app, WARN, "checked-commit", "could not read the clone's HEAD: %s" % e)
    # a repo's own patuh.json overrides the registry baseline
    local = {}
    lp = os.path.join(clone, "patuh.json")
    if os.path.isfile(lp):
        try:
            local = load_json(lp).get("patuh_overrides", {})
            rep.add(app, INFO, "patuh-json", "repo patuh.json overrides applied: %s"
                    % ", ".join(sorted(local)) or "none")
        except Exception as e:
            rep.add(app, WARN, "patuh-json", "repo patuh.json unreadable: %s" % e)
    merged = dict(proj)
    merged.update(local)

    check_repo_hygiene(rep, merged, clone, conv, offline)
    # The kind of work a commit is, judged where the commit is pushed rather
    # than in a later registry run: a rule enforced somewhere other than where
    # the mistake is made is not enforced (2026-12-29, `fix:` on bendang).
    check_commit_type(rep, [offline_repo_entry(proj["repo"], [proj])],
                      conv.get("commit_type", {"owner": conv["owner"]}), workdir,
                      vocabulary=conv.get("vocabulary"),
                      log=lambda owner, name, wd: clone_commit_messages(clone))
    check_local_checks(rep, merged, clone, conv)
    check_naming(rep, merged, conv)
    check_test_paths(rep, merged, clone, conv)
    if kind == "web-site":
        # websites have no module, icon, package or APK release to check
        return merged, None
    version = check_module(rep, merged, clone, conv, merged["module"],
                           merged.get("package_expected"), merged.get("label_expected"),
                           merged.get("permissions_baseline"))
    for em in proj.get("extra_modules", []):
        check_module(rep, merged, clone, conv, em["path"], em.get("package_expected"),
                     None, None, check_id_prefix="extra:" + em["path"] + ":",
                     lenient=True)
    check_icon(rep, merged, clone, conv, version)
    return merged, version


# ---------------------------------------------------------------- rules registry
_BOARDS_Q = """query($o:String!,$n:String!){
  repository(owner:$o,name:$n){
    issues(states:OPEN, first:100){totalCount pageInfo{hasNextPage} nodes{number title createdAt bodyText}}
    projectsV2(first:20){nodes{number title id
      fields(first:30){nodes{... on ProjectV2SingleSelectField{name}}}}}
  }
}"""

_BOARD_ITEMS_Q = """query($id:ID!,$after:String){
  node(id:$id){... on ProjectV2{
    items(first:100, after:$after){
      pageInfo{hasNextPage endCursor}
      nodes{
        updatedAt
        content{__typename ... on Issue{number state createdAt}}
        fieldValues(first:30){nodes{
          ... on ProjectV2ItemFieldSingleSelectValue{name field{... on ProjectV2SingleSelectField{name}}}
        }}
      }
    }
  }}
}"""


def _board_items(post, project_id):
    """Every item on one board: its issue number, state and the status it carries."""
    items, after = [], None
    while True:
        reply = post(_BOARD_ITEMS_Q, {"id": project_id, "after": after}) or {}
        if reply.get("errors"):
            raise RuntimeError(str((reply["errors"] or [{}])[0].get("message"))[:160])
        page = (((reply.get("data") or {}).get("node") or {}).get("items") or {})
        items.extend(page.get("nodes") or [])
        if not (page.get("pageInfo") or {}).get("hasNextPage"):
            return items
        after = page["pageInfo"]["endCursor"]


_ROADMAP_HEADING = re.compile(r"^#{1,3}\s*roadmap\b", re.I)


def roadmap_section(text):
    """The body of a README's Roadmap section, or None when it has none."""
    lines = (text or "").splitlines()
    start = None
    for i, line in enumerate(lines):
        if _ROADMAP_HEADING.match(line.strip()):
            start = i
            break
    if start is None:
        return None
    level = len(lines[start]) - len(lines[start].lstrip("#"))
    body = []
    for line in lines[start + 1:]:
        heading = re.match(r"^(#{1,6})\s", line.strip())
        if heading and len(heading.group(1)) <= level:
            break
        body.append(line)
    return "\n".join(body).strip()


def issue_is_recorded(issue, text):
    """An open issue is in a roadmap when its number or its title is there."""
    text = text or ""
    if "#%d" % issue["number"] in text:
        return True
    title = re.sub(r"[^a-z0-9]+", " ", (issue.get("title") or "").lower()).strip()
    body = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return bool(title) and title in body


def _repo_file(get, fetch, owner, repo, path):
    """The file's text, read through the API first: raw.githubusercontent.com
    serves a cached copy for minutes, and a roadmap line pushed a minute ago
    must be the one judged. The raw URL stays as the fallback."""
    try:
        blob = get("%s/repos/%s/%s/contents/%s" % (GH_API, owner, repo, path))
        if blob.get("content"):
            return base64.b64decode(blob["content"]).decode("utf-8", "replace")
    except Exception:
        pass
    for branch in ("main", "master"):
        try:
            return fetch("https://raw.githubusercontent.com/%s/%s/%s/%s"
                         % (owner, repo, branch, path)).decode("utf-8", "replace")
        except Exception:
            continue
    return None


_PROVENANCE_Q = """query($o:String!,$n:String!){
  repository(owner:$o,name:$n){
    issues(states:OPEN, first:100){pageInfo{hasNextPage} nodes{number title createdAt bodyText}}
  }
}"""


_FROM_LINE = re.compile(r"(?mi)^\s*From:\s*(.+?)\s*$")
_FOLLOWS_LINE = re.compile(r"(?mi)^\s*Follows:\s*#([0-9]+)\s*$")
_STANDALONE_LINE = re.compile(r"(?mi)^\s*Standalone:\s*yes\s*$")


_TEST_FILE = re.compile(r"(Test|Tests|Spec)\.(java|kt|groovy)$|_test\.py$|^test_.*\.py$|\.(test|spec)\.(js|ts|jsx|tsx|mjs|cjs)$", re.I)
_DEVICE_TEST = re.compile(r"androidTest|instrumented", re.I)
_BROWSER_TEST = re.compile(r"(^|/)(e2e|browser|playwright|cypress)/|\.browser\.|\.e2e\.|playwright\.config|cypress\.config|puppeteer", re.I)


def _pushed_with_work(get, owner, name, since):
    """True when the repository has a commit since `since` that is not documentation."""
    try:
        commits = get("%s/repos/%s/%s/commits?since=%s&per_page=20"
                      % (GH_API, owner, name, since.isoformat())) or []
    except Exception:
        return True
    for commit in commits:
        try:
            detail = get("%s/repos/%s/%s/commits/%s" % (GH_API, owner, name, commit.get("sha"))) or {}
        except Exception:
            return True
        for f in detail.get("files") or []:
            path = f.get("filename") or ""
            if not (path.upper().startswith(("README", "ROADMAP")) or path.startswith("docs/")):
                return True
    return False


_FAKE_LINE = re.compile(r"(?mi)^[^\n]{0,40}?Fake would miss:[ \t]*\S")


def check_fake_line(rep, repositories, rule, get=None, owner=None):
    """A browser or device test says what a fake would get wrong about it.

    Irvan, app chat 2026-12-26 10:55, approved with the unit-tests-first plan:
    every test file that drives a real browser or a real device carries one line
    at the top, "Fake would miss: ...", saying what a fake would get wrong. A
    file without it fails, and so does a line with nothing after the label.

    A repository whose last real push predates the rule is reported, not failed,
    so nothing is turned red for what it already was; documentation commits do
    not count as going back to work.

    The blind spot: it reads that the line is there and has something after it.
    It cannot read whether the reason is true, which is the same blind spot the
    issue's own lines have.
    """
    owner = owner or rule.get("owner") or "irvan-putra"
    since = _parse_iso(rule.get("since")) if rule.get("since") else None
    if since is None:
        rep.add("(registry)", FAIL, "fake-line",
                "the rule names no start, so which files it applies to is unproven")
        return
    get = get or api_get
    read = missing_total = 0
    warned = 0
    bad = []
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            tree = get("%s/repos/%s/%s/git/trees/HEAD?recursive=1" % (GH_API, owner, name)) or {}
            paths = [e.get("path", "") for e in tree.get("tree", []) if e.get("type") == "blob"]
        except Exception as e:
            rep.add(name, SKIP, "fake-line",
                    "the file list could not be read, so its test files are not checked: %s" % e)
            continue
        files = [p for p in paths
                 if (_DEVICE_TEST.search(p) and p.endswith((".kt", ".java", ".groovy")))
                 or (_BROWSER_TEST.search(p) and p.endswith((".js", ".cjs", ".mjs", ".ts")))]
        if not files:
            continue
        read += len(files)
        missing = []
        for path in files:
            try:
                blob = get("%s/repos/%s/%s/contents/%s" % (GH_API, owner, name, path)) or {}
                text = base64.b64decode(blob["content"]).decode("utf-8", "replace")
            except Exception:
                missing.append("%s (unreadable)" % path)
                continue
            head = "\n".join(text.splitlines()[:12])
            if not _FAKE_LINE.search(head):
                missing.append(path)
        if not missing:
            continue
        missing_total += len(missing)
        if _pushed_with_work(get, owner, name, since):
            bad.append(name)
            rep.add(name, FAIL, "fake-line",
                    "%d browser or device test file(s) do not say what a fake would miss: %s"
                    % (len(missing), ", ".join(missing[:6])
                       + (" and %d more" % (len(missing) - 6) if len(missing) > 6 else "")))
        else:
            warned += len(missing)
            rep.add(name, WARN, "fake-line",
                    "%d browser or device test file(s) do not say what a fake would miss, which "
                    "predates the rule; they get the line with the next real change" % len(missing))
    if bad:
        rep.add("(registry)", FAIL, "fake-line",
                "%d of %d browser or device test file(s) carry no 'Fake would miss:' line in a "
                "repository pushed to since %s" % (missing_total, read, rule.get("since")))
    else:
        rep.add("(registry)", PASS, "fake-line",
                "no browser or device test file in a repository pushed to since %s is missing its "
                "line (%d file(s) read, %d reported as predating the rule and not failed)"
                % (rule.get("since"), read, warned))


def check_unit_tests_first(rep, repositories, rule, get=None, owner=None):
    """A repository's only tests may not be the ones that need a browser or a device.

    Irvan, app chat 2026-12-26 10:55: unit tests are the primary route, and a
    real browser runs only where a fake would be dishonest. So a repository
    whose whole suite drives a browser or a device has no cheap proof at all,
    and one whose only tests are like that fails.

    From the minute he said it: a repository already in that state is reported
    and not failed, so nothing is turned red for what it already was. It fails
    once the repository is pushed to again, which is when the rule can be met.

    The blind spot: it reads paths, not what a test proves. A file under
    tests/ that launches Chrome counts as a browser test whatever it asserts,
    and a unit test that fakes everything counts as a unit test.
    """
    owner = owner or rule.get("owner") or "irvan-putra"
    since = _parse_iso(rule.get("since")) if rule.get("since") else None
    if since is None:
        rep.add("(registry)", FAIL, "unit-tests-first",
                "the rule names no start, so which repositories it applies to is unproven")
        return
    get = get or api_get
    read = failed = warned = 0
    bad = []
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            tree = get("%s/repos/%s/%s/git/trees/HEAD?recursive=1" % (GH_API, owner, name)) or {}
            paths = [e.get("path", "") for e in tree.get("tree", []) if e.get("type") == "blob"]
        except Exception as e:
            rep.add(name, SKIP, "unit-tests-first",
                    "the file list could not be read, so its tests are not classified: %s" % e)
            continue
        read += 1
        device = [p for p in paths if _DEVICE_TEST.search(p) and p.endswith((".kt", ".java", ".groovy"))]
        browser = [p for p in paths if _BROWSER_TEST.search(p) and p.endswith((".js", ".cjs", ".mjs", ".ts"))]
        unit = [p for p in paths if _TEST_FILE.search(p) and p not in device and p not in browser]
        if not (device or browser) or unit:
            continue
        touched = _parse_iso(r.get("pushed_at"))
        counts = True
        if touched and touched >= since:
            # a push counts when it touched something other than the roadmap: a
            # documentation commit is not the repository going back to work
            try:
                commits = get("%s/repos/%s/%s/commits?since=%s&per_page=20"
                              % (GH_API, owner, name, since.isoformat())) or []
                real = False
                for commit in commits:
                    files = get("%s/repos/%s/%s/commits/%s"
                                % (GH_API, owner, name, commit.get("sha"))) or {}
                    for f in files.get("files") or []:
                        path = f.get("filename") or ""
                        if not (path.upper().startswith(("README", "ROADMAP")) or path.startswith("docs/")):
                            real = True
                counts = real
            except Exception:
                pass
        if not counts or (touched and touched < since):
            warned += 1
            rep.add(name, WARN, "unit-tests-first",
                    "its %d test file(s) all drive a browser or a device and it has no unit test, "
                    "which predates the rule; unit tests for the pure parts are ordinary work, and "
                    "the rule fails it once it is pushed to again"
                    % (len(device) + len(browser)))
        else:
            failed += 1
            bad.append(name)
            rep.add(name, FAIL, "unit-tests-first",
                    "its %d test file(s) all drive a browser or a device and it has no unit test, "
                    "so nothing cheap proves its logic" % (len(device) + len(browser)))
    if bad:
        rep.add("(registry)", FAIL, "unit-tests-first",
                "%d of %d repositories have browser or device tests and no unit test" % (len(bad), read))
    else:
        rep.add("(registry)", PASS, "unit-tests-first",
                "no repository's only tests are browser or device tests (%d read, %d reported as "
                "predating the rule)" % (read, warned))


def check_issue_sources(rep, repositories, rule, post=None, owner=None):
    """Two open issues that came from the same ask are shown together.

    Irvan, app chat 2026-12-26 10:55: now that an issue states where it came
    from, one ask that became two tickets is visible instead of invisible. Open
    issues are grouped by their From: line and any group with more than one is
    reported. Reported, never failed: one ask can honestly have two parts he
    approved separately, and only he can say which.

    The blind spot: it groups by what the line says. Two tickets that describe
    the same ask in different words do not group, and two genuinely separate
    asks written the same way do.
    """
    owner = owner or rule.get("owner") or "irvan-putra"
    if post is None:
        token = GH_TOKEN
        if not token:
            rep.add("(registry)", SKIP, "issue-sources", "no token, so no issue body is read")
            return
        post = lambda q, v: api_post(GH_API + "/graphql", {"query": q, "variables": v}, token)
    groups = {}
    read = 0
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            reply = post(_PROVENANCE_Q, {"o": owner, "n": name}) or {}
            if reply.get("errors"):
                raise RuntimeError(str((reply["errors"] or [{}])[0].get("message"))[:160])
            issues = (((reply.get("data") or {}).get("repository") or {}).get("issues") or {}).get("nodes") or []
        except Exception as e:
            rep.add(name, SKIP, "issue-sources",
                    "the issue list could not be read, so its sources are not grouped: %s" % e)
            continue
        read += 1
        for issue in issues:
            found = _FROM_LINE.search(issue.get("bodyText") or "")
            if not found:
                continue
            source = re.sub(r"\s+", " ", found.group(1)).strip().lower()
            if not source:
                continue
            groups.setdefault(source, []).append((name, issue.get("number")))
    shared = {k: v for k, v in groups.items() if len(v) > 1}
    for source, items in sorted(shared.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        rep.add("(registry)", INFO, "issue-sources",
                "%d open issues came from the same ask (%r): %s - one ask split into tickets, or "
                "parts he approved separately; only he can say"
                % (len(items), source[:80],
                   ", ".join("%s#%d" % (repo, num) for repo, num in items[:8])))
    rep.add("(registry)", PASS, "issue-sources",
            "%d open issue(s) state where they came from across %d repositories; %d ask(s) produced "
            "more than one (%s). Reported, never failed: the grouping reads the line, not whether "
            "the tickets are one job"
            % (sum(len(v) for v in groups.values()), read, len(shared),
               "none" if not shared else "listed above"))


def check_roadmap_budget(rep, repositories, rule, post=None, owner=None):
    """A roadmap stays an overview: 20 open items, growing from 21, failing at 41.

    Irvan, app chat 2026-12-26 10:53 and 10:54: budget 20, and he raised the
    fail line to more than forty minutes later. From 21 to 40 it is reported as
    growing and nothing moves. At 41 or more the check lists the items to move
    and moves nothing itself, because the move needs his word first.

    A repository with a board is not judged here: the board is where the items
    go, and its own check already reads it. The blind spot: this counts the
    open items and names the oldest ones over the budget. It does not judge
    whether any of them is worth keeping.
    """
    owner = owner or rule.get("owner") or "irvan-putra"
    budget = int(rule.get("budget") or 20)
    buffer = int(rule.get("buffer") or 20)
    fail_at = int(rule.get("fail_at") or (budget + buffer + 1))
    if post is None:
        token = GH_TOKEN
        if not token:
            rep.add("(registry)", SKIP, "roadmap-budget", "no token, so no roadmap is counted")
            return
        post = lambda q, v: api_post(GH_API + "/graphql", {"query": q, "variables": v}, token)
    judged = warned = 0
    bad = []
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            reply = post(_BOARDS_Q, {"o": owner, "n": name}) or {}
            if reply.get("errors"):
                raise RuntimeError(str((reply["errors"] or [{}])[0].get("message"))[:160])
            data = (reply.get("data") or {}).get("repository") or {}
        except Exception as e:
            rep.add(name, FAIL, "roadmap-budget",
                    "the issue list could not be read, so the roadmap size is not proven: %s" % e)
            bad.append(name)
            continue
        if ((data.get("projectsV2") or {}).get("nodes")) or []:
            continue
        issues = ((data.get("issues") or {}).get("nodes")) or []
        judged += 1
        count = len(issues)
        if count >= fail_at:
            ordered = sorted(issues, key=lambda i: _parse_iso(i.get("createdAt")) or datetime.datetime.max.replace(tzinfo=datetime.timezone.utc))
            move = ordered[:count - budget]
            bad.append(name)
            rep.add(name, FAIL, "roadmap-budget",
                    "%d open items in the roadmap, past the %d fail line (%d budget + %d buffer): "
                    "move %d to the project board, oldest first - %s (nothing is moved here; the move "
                    "needs his word)"
                    % (count, fail_at, budget, buffer, len(move),
                       ", ".join("#%d" % i["number"] for i in move[:12])
                       + (" and %d more" % (len(move) - 12) if len(move) > 12 else "")))
        elif count > budget:
            warned += 1
            rep.add(name, WARN, "roadmap-budget",
                    "%d open items in the roadmap, growing: past the %d budget and inside the band "
                    "that reports without moving, which fails at %d" % (count, budget, fail_at))
    if bad:
        rep.add("(registry)", FAIL, "roadmap-budget",
                "%d of %d roadmap(s) are past the %d fail line" % (len(set(bad)), judged, fail_at))
    else:
        rep.add("(registry)", PASS, "roadmap-budget",
                "no roadmap is past %d open items (%d counted, %d inside the buffer of %d over the "
                "%d budget)" % (fail_at, judged, warned, buffer, budget))


def _conventions_doc_module():
    """tools/conventions_doc.py, loaded by path: it is not a package."""
    import importlib.util
    path = os.path.join(REPO_DIR, "tools", "conventions_doc.py")
    spec = importlib.util.spec_from_file_location("patuh_conventions_doc", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def check_conventions_doc(rep, repositories, rule, get=None, fetch=None, conv=None):
    """Every repository carries the generated conventions section, and it is current.

    Irvan, app chat 2026-12-26 16:46: an agent working in one of his
    repositories has no in-repo statement of how a commit or an issue is
    written. The section is generated from conventions.json by
    tools/conventions_doc.py and carried into each repository, so there is one
    source and no hand-written copy. This fails a repository whose copy has
    drifted, and one that has none.

    The blind spot: it compares the block, not whether anyone read it.
    """
    owner = rule.get("owner") or "irvan-putra"
    get = get or api_get
    fetch = fetch or fetch_bytes
    doc = _conventions_doc_module()
    expected = doc.render(conv or load_json(os.path.join(REPO_DIR, "conventions.json")))
    present = stale = missing = 0
    exempt = rule.get("exempt") or {}
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        if name in exempt:
            rep.add(name, INFO, "conventions-doc", "exempt: %s" % exempt[name])
            continue
        # _repo_file answers None when neither the API nor the raw URL will serve
        # the file, so an unreadable copy and an absent one arrive here the same
        # way: the row below is the whole report for both.
        text = _repo_file(get, fetch, owner, name, "CONTRIBUTING.md")
        if not text:
            missing += 1
            rep.add(name, FAIL, "conventions-doc",
                    "no CONTRIBUTING.md, so the conventions have nowhere to live here")
            continue
        found = doc.BLOCK_RE.search(text)
        if not found:
            missing += 1
            rep.add(name, FAIL, "conventions-doc",
                    "CONTRIBUTING.md carries no generated conventions section (marked %r)" % doc.BEGIN)
            continue
        if found.group(0).strip() != expected.strip():
            stale += 1
            theirs = found.group(0).strip().splitlines()
            ours = expected.strip().splitlines()
            first = next((i for i, (a, b) in enumerate(zip(theirs, ours)) if a != b),
                         min(len(theirs), len(ours)))
            rep.add(name, FAIL, "conventions-doc",
                    "the conventions section has drifted from conventions.json (first difference at "
                    "line %d of the block: %r here, %r in the source)"
                    % (first + 1, theirs[first][:60] if first < len(theirs) else "<end>",
                       ours[first][:60] if first < len(ours) else "<end>"))
            continue
        present += 1
    if missing or stale:
        rep.add("(registry)", FAIL, "conventions-doc",
                "%d repositories carry the current section, %d carry none, %d carry a stale copy"
                % (present, missing, stale))
    else:
        rep.add("(registry)", PASS, "conventions-doc",
                "all %d repositories carry the current conventions section, generated from "
                "conventions.json" % present)


def check_issue_type(rep, repositories, rule, post=None, owner=None, vocabulary=None):
    """A new issue says what kind of work it is, and how its claims are supported.

    Irvan, app chat 2026-12-26 11:00: the six kinds and the three reasoning
    labels are approved. An issue opened since carries "Type: <kind>" and at
    least one reasoning label - MEASURED, ARGUED or ASSUMED - and a MEASURED
    claim names its source. A change supported only by ASSUMED fails, because
    an assumption alone is not support.

    The vocabulary is read from conventions.json, never from here: a new kind
    or label is one edit there and no code change.

    The blind spot: it reads the labels and that MEASURED has a source after
    it. It cannot read whether the measurement is real or the argument holds.
    """
    owner = owner or rule.get("owner") or "irvan-putra"
    since = _parse_iso(rule.get("since")) if rule.get("since") else None
    if since is None:
        rep.add("(registry)", FAIL, "issue-type",
                "the rule names no start, so which issues it applies to is unproven")
        return
    vocab = vocabulary or {}
    types = vocab.get("types") or []
    labels = vocab.get("reasoning") or []
    if not types or not labels:
        rep.add("(registry)", FAIL, "issue-type",
                "the vocabulary names no kinds or no reasoning labels, so nothing can be read")
        return
    type_re = re.compile(r"(?mi)^[ \t]*Type:[ \t]*(\S+)[ \t]*$")
    label_re = re.compile(r"(?mi)^[ \t]*(" + "|".join(re.escape(l) for l in labels) + r"):[ \t]*(.*)$")
    if post is None:
        token = GH_TOKEN
        if not token:
            rep.add("(registry)", SKIP, "issue-type", "no token, so no issue body is read")
            return
        post = lambda q, v: api_post(GH_API + "/graphql", {"query": q, "variables": v}, token)
    judged, bad = 0, []
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            reply = post(_PROVENANCE_Q, {"o": owner, "n": name}) or {}
            if reply.get("errors"):
                raise RuntimeError(str((reply["errors"] or [{}])[0].get("message"))[:160])
            issues = (((reply.get("data") or {}).get("repository") or {}).get("issues") or {}).get("nodes") or []
        except Exception as e:
            rep.add(name, FAIL, "issue-type",
                    "the issue list could not be read, so its kinds are not proven: %s" % e)
            bad.append(name)
            continue
        missing = []
        for issue in issues:
            opened = _parse_iso(issue.get("createdAt"))
            if opened is None or opened < since:
                continue
            judged += 1
            body = issue.get("bodyText") or ""
            kind = type_re.search(body)
            if not kind:
                missing.append("#%d has no Type: line" % issue.get("number"))
            elif kind.group(1).lower() not in [t.lower() for t in types]:
                missing.append("#%d is Type: %s, which is not one of %s"
                               % (issue.get("number"), kind.group(1), ", ".join(types)))
            claims = [(m.group(1).upper(), m.group(2).strip()) for m in label_re.finditer(body)]
            if not claims:
                missing.append("#%d carries no reasoning label" % issue.get("number"))
            else:
                for label, rest in claims:
                    if label in [x.upper() for x in (vocab.get("reasoning_source_required") or [])] and not rest:
                        missing.append("#%d has a %s claim with no source" % (issue.get("number"), label))
                only = {c[0] for c in claims}
                alone = {x.upper() for x in (vocab.get("reasoning_never_alone") or [])}
                if only and only <= alone:
                    missing.append("#%d is supported only by %s" % (issue.get("number"), ", ".join(sorted(only))))
        if missing:
            bad.append(name)
            rep.add(name, FAIL, "issue-type",
                    "%d issue(s) opened since %s do not say their kind or their support: %s"
                    % (len(missing), rule.get("since"), "; ".join(missing[:6])))
    if bad:
        rep.add("(registry)", FAIL, "issue-type",
                "%d of %d repositories have an issue with no kind or no support" % (len(set(bad)), len(set(bad)) + 1))
    else:
        rep.add("(registry)", PASS, "issue-type",
                "every one of %d issue(s) opened since %s names its kind and its support, from the "
                "vocabulary in conventions.json" % (judged, rule.get("since")))


def check_commit_type(rep, repositories, rule, workdir, log=None, vocabulary=None, owner=None):
    """A commit subject starts with the kind of work it is.

    Irvan, app chat 2026-12-26 11:00: the type is the commit subject's prefix,
    "bug: fix the empty navigation stack (#6)". The kinds come from
    conventions.json, so the vocabulary grows without a code change.

    The blind spot: it reads the prefix, not whether the commit is that kind of
    work.
    """
    owner = owner or rule.get("owner") or "irvan-putra"
    since = _parse_iso(rule.get("since")) if rule.get("since") else None
    if since is None:
        rep.add("(registry)", FAIL, "commit-type",
                "the rule names no start, so which commits it applies to is unproven")
        return
    types = (vocabulary or {}).get("types") or []
    if not types:
        rep.add("(registry)", FAIL, "commit-type",
                "the vocabulary names no kinds, so no subject can be read")
        return
    # The kind is required; a scope is optional. "kind(scope): what changed" is as valid as
    # "kind: what changed" - rejecting the scope was this rule being narrower than the
    # convention everyone writes in, not stricter about anything that matters, and our own sync
    # commits are written that way (main, 1 January 2027). The kind is still the thing checked:
    # a scoped subject whose kind is missing or outside the vocabulary still fails.
    prefix = re.compile(r"^(%s)(\([^)]*\))?:\s+\S" % "|".join(re.escape(t) for t in types), re.I)
    # The pin bump wrote a bare subject before ce1dcb3 - "Move the patuh gate pin to patuh
    # ccab430" - and landed it in 63 repositories, so those commits carry no kind and never
    # will: rewriting them means 63 force pushes, and a rewritten HEAD is exactly what a pin
    # in another workflow points at. This exempts that one shape and nothing else. It is
    # narrow on purpose: not "a machine wrote it", not "it has no kind". The tool now writes
    # "chore: move the patuh gate pin to patuh <sha>" (ce1dcb3), so nothing new matches. The
    # window it is measured against is the rule's fixed start, not a rolling one, so these
    # commits never age out: the exemption stays unless that start moves.
    PIN_BUMP = re.compile(r"^Move the patuh gate pin to patuh [0-9a-f]{7,40}$")
    # One historical subject carried trailing words: "Move the patuh gate pin to patuh fec4443
    # and sync the push guard", written in 58 repositories before ce1dcb3. It is listed here as
    # an exact string rather than widened into a pattern, because a pattern would pass any
    # subject that starts with those words - including one written tomorrow. These are
    # historical and immutable: nothing new may be added to this tuple, and the commits it
    # names are never rewritten (a rewritten HEAD is what the pins point at). Each use is
    # printed with the repository and the commit.
    HISTORICAL_PIN_BUMP = (
        "Move the patuh gate pin to patuh fec4443 and sync the push guard",
    )
    log = log or repo_commit_messages
    judged, bad, exempted, historical = 0, [], [], []
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            commits = log(owner, name, workdir)
        except Exception as e:
            rep.add(name, FAIL, "commit-type",
                    "history not read, so its subjects are not proven: %s" % e)
            bad.append(name)
            continue
        missing = []
        for c in commits:
            when = _parse_iso(c.get("author_date") or c.get("date"))
            if when is None or when < since:
                continue
            subject = c.get("subject") or ""
            if subject.startswith("Merge ") or (c.get("author") or ("", ""))[0].endswith("[bot]"):
                continue
            if PIN_BUMP.match(subject):
                exempted.append("%s %s %r" % (name, c["sha"][:7], subject[:50]))
                continue
            if subject in HISTORICAL_PIN_BUMP:
                historical.append("%s %s %r" % (name, c["sha"][:7], subject))
                continue
            judged += 1
            if not prefix.match(subject):
                missing.append("%s %r" % (c["sha"][:7], subject[:50]))
        if missing:
            bad.append(name)
            rep.add(name, FAIL, "commit-type",
                    "%d commit(s) since %s do not start with a kind: %s"
                    % (len(missing), rule.get("since"), "; ".join(missing[:5])))
    if exempted:
        # Printed, not silent: an exemption nobody can see is the one nobody accepts.
        rep.add("(registry)", PASS, "commit-type",
                "%d commit(s) matched the pin-bump exemption %r and were not judged for a kind: %s"
                % (len(exempted), PIN_BUMP.pattern, "; ".join(exempted[:8])))
    if historical:
        # Printed for the same reason as the exemption above: an allowlist nobody can see is the
        # one nobody accepts, and this one is exact so the printout says which commit used it.
        rep.add("(registry)", PASS, "commit-type",
                "%d commit(s) matched the historical pin-bump subjects exactly and were not judged "
                "for a kind: %s" % (len(historical), "; ".join(historical[:8])))
    if bad:
        rep.add("(registry)", FAIL, "commit-type",
                "%d of %d repositories have a commit with no kind in its subject" % (len(set(bad)), len(set(bad)) + 1))
    else:
        rep.add("(registry)", PASS, "commit-type",
                "every one of %d commit(s) since %s starts with a kind from conventions.json"
                % (judged, rule.get("since")))


def check_issue_provenance(rep, repositories, rule, post=None, owner=None, get=None):
    """A new issue says where it came from, and why it can be done later.

    Irvan, app chat 2026-12-26 10:50: the answer to work being avoided is a
    design, and two lines of it are the issue's own. Every issue opened since
    the rule started carries a line beginning "From:" - the conversation or the
    ask it came from - and a line beginning "Why later:" - why it can wait.

    The blind spot is the rule's own: patuh cannot read the conversation, so it
    reads that both lines are there and have something after the label. It
    cannot tell whether either is true.
    """
    owner = owner or rule.get("owner") or "irvan-putra"
    since = _parse_iso(rule.get("since")) if rule.get("since") else None
    if since is None:
        rep.add("(registry)", FAIL, "issue-provenance",
                "the rule names no start, so which issues it applies to is unproven")
        return
    labels = rule.get("lines") or ["From:", "Why later:"]
    get = get or api_get
    if post is None:
        token = GH_TOKEN
        if not token:
            rep.add("(registry)", SKIP, "issue-provenance", "no token, so no issue body is read")
            return
        post = lambda q, v: api_post(GH_API + "/graphql", {"query": q, "variables": v}, token)
    judged, bad = 0, []
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        try:
            reply = post(_PROVENANCE_Q, {"o": owner, "n": name}) or {}
            if reply.get("errors"):
                raise RuntimeError(str((reply["errors"] or [{}])[0].get("message"))[:160])
            issues = (((reply.get("data") or {}).get("repository") or {}).get("issues") or {}).get("nodes") or []
        except Exception as e:
            rep.add(name, FAIL, "issue-provenance",
                    "the issue list could not be read, so its bodies are not proven either way: %s" % e)
            bad.append(name)
            continue
        missing = []
        for issue in issues:
            opened = _parse_iso(issue.get("createdAt"))
            if opened is None or opened < since:
                continue
            judged += 1
            body = issue.get("bodyText") or ""
            lacking = [label for label in labels
                       if not re.search(r"(?mi)^[ \t]*" + re.escape(label) + r"[ \t]*\S", body)]
            follows = _FOLLOWS_LINE.search(body)
            if not follows and not _STANDALONE_LINE.search(body):
                lacking.append("Follows: #N or Standalone: yes")
            elif follows:
                target = int(follows.group(1))
                try:
                    get("%s/repos/%s/%s/issues/%d" % (GH_API, owner, name, target))
                except Exception:
                    lacking.append("Follows: #%d, which cannot be read in this repository" % target)
            if lacking:
                missing.append("#%d lacks %s" % (issue.get("number"), ", ".join(lacking)))
        if missing:
            bad.append(name)
            rep.add(name, FAIL, "issue-provenance",
                    "%d issue(s) opened since %s do not say where they came from and why they can "
                    "wait: %s%s"
                    % (len(missing), rule.get("since"), "; ".join(missing[:6]),
                       " and %d more" % (len(missing) - 6) if len(missing) > 6 else ""))
    if bad:
        rep.add("(registry)", FAIL, "issue-provenance",
                "%d of %d repositories have an issue with no stated origin" % (len(set(bad)), len(set(bad)) + 1))
    else:
        rep.add("(registry)", PASS, "issue-provenance",
                "every one of %d issue(s) opened since %s states where it came from and why it can "
                "wait (both lines present and filled; patuh cannot read the conversation, so it "
                "cannot tell whether either is true)" % (judged, rule.get("since")))


def check_issue_recorded(rep, repositories, rule, post=None, owner=None, fetch=None, get=None):
    """Every open issue is recorded: on its repository's board, or in its roadmap.

    Irvan, app chat 2026-12-26 10:40 and 10:43: new issues are fine. What
    breaks is an issue that misses the Idea column on the board, or one that
    gets forgotten. Not every repository has a board, so the roadmap is the
    fallback: a Roadmap section in the README, or a ROADMAP.md file. A
    repository with neither, and at least one open issue, fails, because then
    nothing records it. A repository with no open issues has nothing to check
    and nothing to create.

    A board is judged by its items and their Status; a roadmap by whether each
    open issue appears in it, by "#12" or by its title. A board, a README or a
    ROADMAP.md that cannot be read fails closed.

    The blind spot: this reads where the issue is recorded, not whether anyone
    will pick it up. An issue in Ideas with a status, or one line in a roadmap,
    is exactly what he asked for and exactly what this cannot judge.
    """
    owner = owner or rule.get("owner") or "irvan-putra"
    status_field = rule.get("status_field") or "Status"
    fetch = fetch or fetch_bytes
    get = get or api_get
    # The board half needs a credential that can see a user's project boards. The
    # workflow's own token cannot, and asking it answers "no board" rather than an
    # error, which reads as "this repository has no board" and falls through to the
    # roadmap. Irvan chose a read-only token for exactly this on 2026-12-26 16:36,
    # narrowing his public-only no-token rule (conventions.json board_token). A
    # missing secret is a SKIP that names it; a failed read is a FAIL with the
    # reason. Neither is a silent fall-through.
    boards_readable = True
    if post is None:
        token = os.environ.get("PATUH_PROJECT_TOKEN")
        if not token:
            boards_readable = False
            rep.add("(registry)", SKIP, "issue-recorded",
                    "the board half needs the PATUH_PROJECT_TOKEN repository secret (a classic "
                    "token with read:project), which is not set, so no board was read and only "
                    "roadmaps were; a board-only repository would read as having no board")
        else:
            post = lambda q, v: api_post(GH_API + "/graphql", {"query": q, "variables": v}, token)
    boards = roadmaps = quiet = 0
    bad = []
    for r in sorted(repositories, key=lambda x: x["name"]):
        if r.get("fork"):
            continue
        name = r["name"]
        data = {}
        if boards_readable:
            try:
                reply = post(_BOARDS_Q, {"o": owner, "n": name}) or {}
                if reply.get("errors"):
                    raise RuntimeError(str((reply["errors"] or [{}])[0].get("message"))[:160])
                data = (reply.get("data") or {}).get("repository") or {}
            except Exception as e:
                rep.add(name, FAIL, "issue-recorded",
                        "the board could not be read, so its issues are not proven either way: %s" % e)
                bad.append(name)
                continue
        else:
            # No board credential: the roadmap half still needs the open issues, and
            # they come from the REST listing rather than the GraphQL query.
            try:
                rows = get("%s/repos/%s/%s/issues?state=open&per_page=100" % (GH_API, owner, name)) or []
                data = {"issues": {"nodes": [{"number": i["number"]} for i in rows
                                             if "pull_request" not in i],
                                   "pageInfo": {"hasNextPage": False}}}
            except Exception as e:
                rep.add(name, FAIL, "issue-recorded",
                        "the open issues could not be read, so nothing is proven either way: %s" % e)
                bad.append(name)
                continue
        projects = ((data.get("projectsV2") or {}).get("nodes")) or []
        open_issues = ((data.get("issues") or {}).get("nodes")) or []
        truncated = bool(((data.get("issues") or {}).get("pageInfo") or {}).get("hasNextPage"))
        if projects:
            for project in projects:
                fields = [f.get("name") for f in ((project.get("fields") or {}).get("nodes") or [])]
                if status_field not in fields:
                    rep.add(name, SKIP, "issue-recorded",
                            "board %r has no %r field, so a status cannot be read"
                            % (project.get("title"), status_field))
                    continue
                try:
                    items = _board_items(post, project["id"])
                except Exception as e:
                    rep.add(name, FAIL, "issue-recorded",
                            "board %r could not be read, so its items are not proven either way: %s"
                            % (project.get("title"), e))
                    bad.append(name)
                    continue
                boards += 1
                on_board = {}
                ages = []
                open_numbers = {i["number"] for i in open_issues}
                for item in items:
                    content = item.get("content") or {}
                    if content.get("__typename") != "Issue":
                        continue
                    status = None
                    for value in ((item.get("fieldValues") or {}).get("nodes") or []):
                        if (value.get("field") or {}).get("name") == status_field:
                            status = value.get("name")
                    on_board[content.get("number")] = status
                    when = _parse_iso(item.get("updatedAt"))
                    if status and when and content.get("number") in open_numbers:
                        ages.append((when, content.get("number"), status))
                if ages:
                    ages.sort()
                    oldest, number, column = ages[0]
                    now = datetime.datetime.now(datetime.timezone.utc)
                    median = ages[len(ages) // 2][0]
                    rep.add(name, INFO, "issue-age",
                            "%r: %d open item(s); the oldest is #%d in %s, last changed %d day(s) "
                            "ago, and the median is %d day(s) (the item's last change, not the exact "
                            "moment it entered the column)"
                            % (project.get("title"), len(ages), number, column,
                               (now - oldest).days, (now - median).days))
                missing = [i["number"] for i in open_issues if i["number"] not in on_board]
                unset = sorted(n for n, status in on_board.items() if not status)
                if missing:
                    bad.append(name)
                    rep.add(name, FAIL, "issue-recorded",
                            "%d open issue(s) are not on %r: %s"
                            % (len(missing), project.get("title"),
                               ", ".join("#%d" % n for n in sorted(missing)[:10])
                               + (" and %d more" % (len(missing) - 10) if len(missing) > 10 else "")))
                if unset:
                    bad.append(name)
                    rep.add(name, FAIL, "issue-recorded",
                            "%d item(s) on %r have no %s set: %s"
                            % (len(unset), project.get("title"), status_field,
                               ", ".join("#%d" % n for n in unset[:10])
                               + (" and %d more" % (len(unset) - 10) if len(unset) > 10 else "")))
            if truncated:
                rep.add(name, SKIP, "issue-recorded",
                        "more than 100 open issues, so only the first 100 were compared with the board")
            continue
        if not open_issues:
            quiet += 1
            rep.add(name, INFO, "issue-recorded",
                    "no board and no open issue, so there is nothing to record and nothing to create")
            continue
        readme = (_repo_file(get, fetch, owner, name, "README.md")
                  or _repo_file(get, fetch, owner, name, "README"))
        text = roadmap_section(readme)
        file_text = _repo_file(get, fetch, owner, name, "ROADMAP.md")
        combined = "\n".join(t for t in (text, file_text) if t)
        if not combined.strip():
            bad.append(name)
            rep.add(name, FAIL, "issue-recorded",
                    "no board and no roadmap, and %d open issue(s): %s"
                    % (len(open_issues),
                       ", ".join("#%d" % i["number"] for i in sorted(open_issues, key=lambda x: x["number"])[:10])))
            continue
        roadmaps += 1
        missing = [i["number"] for i in open_issues if not issue_is_recorded(i, combined)]
        if missing:
            bad.append(name)
            rep.add(name, FAIL, "issue-recorded",
                    "%d open issue(s) have no line in the roadmap: %s"
                    % (len(missing), ", ".join("#%d" % n for n in sorted(missing)[:10])
                       + (" and %d more" % (len(missing) - 10) if len(missing) > 10 else "")))
        if truncated:
            rep.add(name, SKIP, "issue-recorded",
                    "more than 100 open issues, so only the first 100 were compared with the roadmap")
    if bad:
        rep.add("(registry)", FAIL, "issue-recorded",
                "%d of %d repositories have an open issue that is not recorded"
                % (len(set(bad)), boards + roadmaps + len(set(bad))))
    elif boards or roadmaps:
        rep.add("(registry)", PASS, "issue-recorded",
                "every open issue is recorded: %d board(s) and %d roadmap(s), %d repositories with "
                "neither a board nor an open issue; the record is read, not whether anyone will pick "
                "the item up" % (boards, roadmaps, quiet))
    else:
        rep.add("(registry)", PASS, "issue-recorded",
                "no repository has a board or an open issue, so there is nothing to record (%d read)"
                % quiet)


_WRITE_CALL = re.compile(r"\b(api_post|api_write|api_put|api_patch|api_delete)\s*\(")
_GRAPHQL_MUTATION = re.compile(r"\bmutation\b[^{}\n]{0,120}\{")
_REGISTRY_WRITE = re.compile(r"""open\([^)]*projects\.json[^)]*["']w""")


def check_declared_writes(rep, root=REPO_DIR):
    """Every network write in patuh's own source is declared.

    Irvan, app chat 2026-12-26 10:39: land the narrow check under its own name
    rather than under the wider rule it only partly covers. What this reads is
    every API write call in patuh.py and tools/, and every GraphQL document in
    them: a write call is allowed when it is one of patuh's own issues or the
    GraphQL endpoint, and a GraphQL document is allowed only when it carries no
    mutation. The registry write to projects.json is the one file write it
    makes, and it is named here rather than scanned for.

    The blind spot is the mirror of issue-first's: this reads the source, not
    the running process, so a write made by hand or by another program is
    outside it. That is why the wider rule stays a judgement entry, with this
    one named as the part that is checked.
    """
    files = [os.path.join(root, "patuh.py")]
    tdir = os.path.join(root, "tools")
    if os.path.isdir(tdir):
        files += [os.path.join(tdir, n) for n in sorted(os.listdir(tdir)) if n.endswith(".py")]
    if not os.path.isfile(files[0]):
        rep.add("(patuh)", FAIL, "declared-writes",
                "patuh.py is not here, so its writes are not proven either way")
        return
    undeclared, mutations = [], []
    graphql = issues = registry = 0
    for path in files:
        if not os.path.isfile(path):
            continue
        rel = os.path.relpath(path, root)
        text = read(path)
        if _GRAPHQL_MUTATION.search(text):
            mutations.append(rel)
        for number, line in _logical_lines(text):
            if line.lstrip().startswith(("#", "def ", "async def ")):
                continue
            if _REGISTRY_WRITE.search(line):
                registry += 1
                continue
            if not _WRITE_CALL.search(line):
                continue
            if "/graphql" in line:
                graphql += 1
            elif ("patuh/issues" in line or '["url"]' in line
                  or "['url']" in line):
                # its own issues: the repository is in the URL, or the write
                # goes to the url of an issue this code listed from its own repo
                issues += 1
            else:
                undeclared.append("%s:%d %s" % (rel, number, line.strip()[:100]))
    if mutations:
        rep.add("(patuh)", FAIL, "declared-writes",
                "a GraphQL document carries a mutation in %s: patuh reads, it does not write"
                % ", ".join(mutations))
    if undeclared:
        rep.add("(patuh)", FAIL, "declared-writes",
                "%d write call(s) that are neither patuh's own issues nor the GraphQL endpoint: %s"
                % (len(undeclared), "; ".join(undeclared)))
    if mutations or undeclared:
        return
    rep.add("(patuh)", PASS, "declared-writes",
            "%d API write call(s), all declared: %d GraphQL read(s) with no mutation, %d write(s) "
            "to patuh's own issues; the registry write to projects.json is the one file write "
            "(a write made by hand or by another program is outside what source can show)"
            % (graphql + issues, graphql, issues))


_WRITE_PIN = re.compile(r"uses:\s*([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/[^\s@]*)?@[0-9a-f]{40}\b")
_WRITE_CHECKOUT = re.compile(r"repository:\s*([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
_WRITE_GH_RUN = re.compile(r"gh\s+workflow\s+run\b[^\n]*?(?:--repo[ =]|-R\s+)([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
_WRITE_CURL = re.compile(r"curl\b[^\n]*?(?:-X\s*|--request\s+)(?:POST|PATCH|PUT|DELETE)[^\n]*?/repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
_WRITE_GH_API = re.compile(r"gh\s+api\b[^\n]*?(?:-X\s*|--method\s+)(?:POST|PATCH|PUT|DELETE)[^\n]*?repos/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
_WRITE_PUSH = re.compile(r"git\s+push\s+[^\n]*?github\.com[:/]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")
_WRITE_PATTERNS = [
    (_WRITE_PIN, "pins"),
    (_WRITE_CHECKOUT, "checks out"),
    (_WRITE_GH_RUN, "dispatches a workflow in"),
    (_WRITE_CURL, "writes to"),
    (_WRITE_GH_API, "writes to"),
    (_WRITE_PUSH, "pushes to"),
]


def _logical_lines(text):
    """(line number, text) with backslash continuations joined, so a command
    split across lines is read as the one command it is."""
    out, buf, start = [], "", 0
    for number, line in enumerate(text.splitlines(), 1):
        if not buf:
            start = number
        stripped = line.rstrip()
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
            continue
        out.append((start, buf + line))
        buf = ""
    if buf:
        out.append((start, buf))
    return out


def check_repo_writes(rep, conv, root=REPO_DIR):
    """Never write to a repository outside the account.

    Irvan, app chat 2026-12-26 09:44: "yea" to the rule that no repository
    outside irvan-putra is written to - a push, a workflow dispatch or a pin -
    with the two past writes named as exceptions rather than left as a hole in
    the check: buat-club/buat-club.github.io (pushed 2026-10-24) and
    python/python-docs-id (Transifex workflow disabled 2026-11).

    Reads are not writes and are left alone: patuh reads other people's public
    repositories by design. What is read here is the shapes this repository can
    write with - a commit pin of another repository's workflow, a checkout that
    names one, a dispatch, and an API call or push that carries an owner. The
    scope is this repository's workflows, tools and guard scripts, which is
    where patuh's own writes start; a push typed by hand in a sandbox is
    outside anything a file can prove.
    """
    rule = (conv or {}).get("repo_writes") or {}
    owners = {"irvan-putra"}
    allowed_repos = set()
    exceptions = rule.get("exceptions") or []
    problems = 0
    for entry in exceptions:
        name = str((entry or {}).get("repo") or "").strip()
        if not name or "/" not in name:
            rep.add("(patuh)", FAIL, "write-owner",
                    "an exception names no repository, so nothing can match it")
            problems += 1
            continue
        if not str(entry.get("approved") or "").strip():
            rep.add("(patuh)", FAIL, "write-owner",
                    "the exception for %s carries no date he approved it" % name)
            problems += 1
        allowed_repos.add(name)
    files = []
    for folder, suffixes in ((os.path.join(root, ".github", "workflows"), (".yml", ".yaml")),
                             (os.path.join(root, "tools"), (".py",)),
                             (os.path.join(root, "ci"), (".sh",))):
        if not os.path.isdir(folder):
            continue
        for name in sorted(os.listdir(folder)):
            if name.endswith(suffixes):
                files.append(os.path.join(folder, name))
    if not files:
        rep.add("(patuh)", FAIL, "write-owner",
                "no workflow, tool or guard script was found, so no write target is proven")
        return
    bad, seen = [], 0
    for path in files:
        rel = os.path.relpath(path, root)
        for number, line in _logical_lines(read(path)):
            if line.lstrip().startswith("#"):
                continue
            for pattern, verb in _WRITE_PATTERNS:
                for m in pattern.finditer(line):
                    owner, repo = m.group(1), m.group(2)
                    target = "%s/%s" % (owner, repo)
                    seen += 1
                    if owner not in owners and target not in allowed_repos:
                        bad.append("%s:%d %s %s" % (rel, number, verb, target))
    if bad:
        rep.add("(patuh)", FAIL, "write-owner",
                "%d write target(s) outside irvan-putra: %s" % (len(bad), "; ".join(bad)))
    elif problems:
        # An exception that cannot be read is already a FAIL; a PASS summary
        # beside it would read as a clean run with a note.
        pass
    else:
        rep.add("(patuh)", PASS, "write-owner",
                "%d write targets in %d files, every one inside irvan-putra (%d named exception(s))"
                % (seen, len(files), len(exceptions)))


def check_workflow_tokens(rep, root=REPO_DIR, rule=None):
    """patuh holds no personal token: every workflow uses only the run's own.

    Irvan, app chat 2026-12-13: "yeah patuh should be about public repositories
    only... and why need Github token then?", then "yes remove dead secret".
    The run's own GITHUB_TOKEN reads the public listing, and nothing else is
    stored here, so a second secret name is either a token nobody should have
    left behind or one that should have been deleted with the private-repo
    scope it was for.

    Every workflow file is read, not one by name: a secret can be reached from
    any of them, and the one that was deleted lived in a workflow nobody was
    looking at. The run's token is spelled secrets.GITHUB_TOKEN, and it is the
    only secret allowed.
    """
    wdir = os.path.join(root, ".github", "workflows")
    if not os.path.isdir(wdir):
        rep.add("(patuh)", FAIL, "workflow-token", "no .github/workflows in this repository")
        return
    files = sorted(f for f in os.listdir(wdir) if f.endswith((".yml", ".yaml")))
    if not files:
        rep.add("(patuh)", FAIL, "workflow-token", "no workflow files, so no token can be checked")
        return
    # One named exception, and only one: the read-only project token Irvan chose
    # on 2026-12-26 16:36 so the board half of issue-recorded can read a user's
    # boards. It narrows the public-only rule; every other check still reads with
    # no credential, and any other secret name is still a failure.
    allowed = {"GITHUB_TOKEN"} | set((rule or {}).get("allowed_secrets") or [])
    found = []
    for name in files:
        text = read(os.path.join(wdir, name))
        for m in re.finditer(r"secrets\.([A-Za-z_][A-Za-z0-9_]*)", text):
            if m.group(1) not in allowed:
                found.append("%s reads secrets.%s" % (name, m.group(1)))
    if found:
        rep.add("(patuh)", FAIL, "workflow-token",
                "%d workflow secret(s) that are not the run's own token: %s"
                % (len(found), "; ".join(sorted(set(found)))))
    else:
        extra = sorted(allowed - {"GITHUB_TOKEN"})
        rep.add("(patuh)", PASS, "workflow-token",
                "%d workflows, every one uses only the run's own token%s"
                % (len(files), ", plus the named exception(s) %s" % ", ".join(extra) if extra else ""))


RULES_PATH = os.path.join(REPO_DIR, "rules.json")
_CHECK_REF = re.compile(r"^(patuh:[a-z0-9-]+|script:[A-Za-z0-9._/-]+)$")
_TRIGGERS = {
    "schedule": re.compile(r"^\s*-\s*cron:", re.M),
    "push": re.compile(r"^\s*push:\s*$", re.M),
    "workflow_call": re.compile(r"^\s*workflow_call:\s*$", re.M),
}


def gallery_fetch(rep, conv, load=None):
    """The gallery catalog, and what to say when it cannot be read.

    A skip recorded only under gallery-fetch left the rule that owns this check reading as one
    that emitted nothing: on 28 December 2026 the catalog answered "503 Backend.max_conn reached"
    and the weekly run failed with "rule-not-run gallery-card ... gallery-version emitted
    nothing". The rule names gallery-version, so the skip is recorded under that id too: it did
    not run, and why, which is a rule not judged rather than a rule nothing enforces.
    """
    load = load or (lambda url: gallery_cards(load_json_url(url)))
    try:
        cards = load(conv["gallery"]["apps_url"])
    except Exception as e:
        rep.add("(gallery)", SKIP, "gallery-fetch", "could not fetch catalog: %s" % e)
        rep.add("(gallery)", SKIP, "gallery-version",
                "not run: the catalog could not be fetched (%s)" % e)
        return []
    rep.add("(gallery)", PASS, "gallery-fetch", "catalog fetched, %d cards" % len(cards))
    return cards


def check_rules(rep, doc, mode=None, emitted=(), skipped=None, root=REPO_DIR, source=None):
    """Read rules.json: every rule must name the check that enforces it.

    The file is the rule list; this is the reader. A rule is a promise rather
    than a gate in four ways, and each is its own failure:

      - it names no check at all;
      - it names a check nothing in patuh.py emits, or a script that is not
        in this repository;
      - the run it names no longer runs that check, or has lost the trigger
        that was supposed to make it run;
      - this run is the one that should have produced the check, and the
        check emitted nothing - unless the check was itself skipped, which is
        a rule not judged rather than a rule nothing enforces.

    A judgement entry is not a gap left open: it carries the reason a checker
    cannot decide it, and it is reported on every run so the gap stays
    visible instead of becoming a rule nobody remembers dropping.

    mode is the run asking (a key of "runs" in the file, or None for a
    standalone registry read); emitted is every check id the run has produced
    so far. Presence is judged only when mode is set, because a standalone
    read runs no other check.
    """
    rules = doc.get("rules") if isinstance(doc, dict) else None
    runs = (doc or {}).get("runs") if isinstance(doc, dict) else None
    if not isinstance(rules, list) or not rules:
        rep.add("(rules)", FAIL, "rules-registry", "rules.json names no rules")
        return
    if not isinstance(runs, dict) or not runs:
        rep.add("(rules)", FAIL, "rules-registry", "rules.json describes no run")
        return
    if source is None:
        try:
            source = read(os.path.join(root, "patuh.py"))
        except OSError:
            source = ""
    seen = set()
    enforced = judged = 0
    # This reader is itself a rule in the file, so its own row counts as run.
    ran = set(emitted) | {"rules-registry"}
    for entry in rules:
        if not isinstance(entry, dict):
            rep.add("(rules)", FAIL, "rule-malformed", "an entry is not an object")
            continue
        rid = str(entry.get("id") or "").strip()
        if not rid:
            rep.add("(rules)", FAIL, "rule-malformed", "an entry has no id")
            continue
        if rid in seen:
            rep.add("(rules)", FAIL, "rule-duplicate", "%s appears twice" % rid)
            continue
        seen.add(rid)
        if not str(entry.get("rule") or "").strip():
            rep.add("(rules)", FAIL, "rule-malformed", "%s has no rule text" % rid)
            continue
        if not str(entry.get("source") or "").strip():
            rep.add("(rules)", FAIL, "rule-no-source",
                    "%s does not say where the rule came from" % rid)
        if not str(entry.get("repos") or "").strip():
            rep.add("(rules)", FAIL, "rule-no-scope",
                    "%s does not say which repositories it covers" % rid)
        kind = entry.get("kind")
        if kind == "judgement":
            reason = str(entry.get("reason") or "").strip()
            if not reason:
                rep.add("(rules)", FAIL, "rule-undecided",
                        "%s is judgement with no reason written down" % rid)
                continue
            judged += 1
            signal = str(entry.get("signal") or "").strip().split()[0] if str(entry.get("signal") or "").strip() else ""
            if signal.startswith("patuh:"):
                # a signal beside a judgement rule narrows where to look; it has
                # to be a check that exists, or it points at nothing
                sid = signal.split(":", 1)[1]
                if ('"%s"' % sid) not in source:
                    rep.add("(rules)", FAIL, "rule-unknown-check",
                            "%s names the signal %s, which patuh.py does not emit" % (rid, sid))
            rep.add("(rules)", INFO, "rule-judgement", "%s: %s" % (rid, reason))
            continue
        if kind != "check":
            rep.add("(rules)", FAIL, "rule-malformed",
                    "%s is neither a check nor a judgement" % rid)
            continue
        ref = str(entry.get("check") or "").strip()
        if not ref:
            rep.add("(rules)", FAIL, "rule-unchecked",
                    "%s names no check, so nothing fails when it breaks" % rid)
            continue
        if not _CHECK_REF.match(ref):
            rep.add("(rules)", FAIL, "rule-unchecked",
                    "%s names %r, which is neither patuh:<check> nor script:<path>" % (rid, ref))
            continue
        where = entry.get("where")
        if isinstance(where, str):
            where = [where]
        if not isinstance(where, list) or not where:
            rep.add("(rules)", FAIL, "rule-unwired",
                    "%s does not say which run enforces it" % rid)
            continue
        ok = True
        for run in where:
            spec = runs.get(run)
            if not isinstance(spec, dict):
                rep.add("(rules)", FAIL, "rule-unwired",
                        "%s names the run %r, which rules.json does not describe" % (rid, run))
                ok = False
                continue
            workflow = str(spec.get("workflow") or "")
            path = os.path.join(root, workflow)
            if not workflow or not os.path.isfile(path):
                rep.add("(rules)", FAIL, "rule-unwired",
                        "%s: %s is not in this repository" % (rid, workflow or "its workflow"))
                ok = False
                continue
            text = read(path)
            missing = [tok for tok in (spec.get("invokes") or []) if tok not in text]
            if missing:
                rep.add("(rules)", FAIL, "rule-unwired",
                        "%s: %s no longer runs %s, so nothing enforces the rule"
                        % (rid, workflow, " ".join(missing)))
                ok = False
            trigger = spec.get("trigger")
            pattern = _TRIGGERS.get(trigger)
            if pattern is None or not pattern.search(text):
                rep.add("(rules)", FAIL, "rule-unwired",
                        "%s: %s has no %s trigger, so it does not run when its schedule says it should"
                        % (rid, workflow, trigger or "stated"))
                ok = False
        if ref.startswith("script:"):
            script = ref.split(":", 1)[1]
            if not os.path.isfile(os.path.join(root, script)):
                rep.add("(rules)", FAIL, "rule-unknown-check",
                        "%s names %s, which is not in this repository" % (rid, script))
                ok = False
        else:
            cid = ref.split(":", 1)[1]
            if ('"%s"' % cid) not in source:
                rep.add("(rules)", FAIL, "rule-unknown-check",
                        "%s names the check %s, which patuh.py does not emit" % (rid, cid))
                ok = False
            elif mode in where and cid not in ran:
                # A check that was skipped this run did not fail and did not pass: it was not
                # judged, and saying "emitted nothing" about it reads as a rule nothing enforces.
                # On 2026-12-27 the budget floor skipped the release read and two rules came back
                # as failures for it.
                if cid in (skipped or {}):
                    rep.add("(rules)", SKIP, "rule-not-judged",
                            "%s: its check %s was skipped this run (%s), so the rule is not judged"
                            % (rid, cid, (skipped or {}).get(cid) or "no reason given"))
                else:
                    rep.add("(rules)", FAIL, "rule-not-run",
                            "%s: its run is %s and this is that run, but %s emitted nothing"
                            % (rid, mode, cid))
                ok = False
        if ok:
            enforced += 1
    rep.add("(rules)", PASS, "rules-registry",
            "%d rules: %d enforced, %d judgement; every one names its check or its reason"
            % (enforced + judged, enforced, judged))


def run_owner_checks(rep, conv, all_projects, repositories, listing_error=None):
    """The checks that read the owner's repositories, each in its own try.

    Fetched together, run apart: one check failing must not silence the others.
    On 2026-12-26 a 403 on the listing inside one shared try left five checks
    with nothing emitted, and the registry read that silence as five rules
    whose check never ran - five FAILs for one failed read.
    """
    owner_checks = [
        ("registry-coverage", "live owner inventory not verified",
         lambda: check_registry_coverage(rep, all_projects, repositories,
                                         lambda name: live_repo_state(conv["owner"], name))),
        ("default-branch", "default branches not verified",
         lambda: check_default_branch(rep, repositories, conv.get("default_branch", {}))),
        ("fork-name", "fork names not verified",
         lambda: check_fork_names(rep, all_projects, repositories, conv.get("fork_names", {"owner": conv["owner"]}))),
        ("ai-declaration", "AI declarations not verified",
         lambda: check_ai_declaration(rep, all_projects, repositories, conv.get("ai_declaration", {"owner": conv["owner"]}))),
        ("upstream-contact", "upstream contacts not verified",
         lambda: check_upstream_contact(rep, all_projects, conv.get("upstream_contact", {"owner": conv["owner"]}))),
        ("idle-workflows", "idle workflows not verified",
         lambda: check_idle_workflows(rep, all_projects, repositories, conv.get("idle_workflows", {"owner": conv["owner"]}))),
    ]
    for cid, why, run in owner_checks:
        if listing_error is not None:
            rep.add("(registry)", SKIP, cid, "%s: the owner listing could not be read: %s" % (why, listing_error))
            continue
        try:
            run()
        except Exception as e:
            rep.add("(registry)", SKIP, cid, "%s: %s" % (why, e))


# ---------------------------------------------------------------- main
def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def main(argv):
    ap = argparse.ArgumentParser(description="cross-project consistency checker")
    ap.add_argument("--conventions", default=os.path.join(REPO_DIR, "conventions.json"))
    ap.add_argument("--registry", default=os.path.join(REPO_DIR, "projects.json"))
    ap.add_argument("--only", action="append", help="check only this app (repeatable)")
    ap.add_argument("--workdir", default=os.path.join(tempfile.gettempdir(), "patuh-clones"),
                    help="where to put clones")
    ap.add_argument("--apk", action="store_true",
                    help="also download release APKs: verify sha256 and the packaged icon")
    ap.add_argument("--apk-file",
                    help="verify a locally built, unpublished APK against the source: "
                         "packaged icon pixels must carry the family badge reading the "
                         "candidate versionName. Use between build and publish.")
    ap.add_argument("--apk-version",
                    help="candidate version for --apk-file when the checked-out source "
                         "predates the version stamp (stamp-at-release flows). "
                         "Default: versionName read from the source.")
    ap.add_argument("--offline", action="store_true",
                    help="skip GitHub API/release/gallery checks; source checks only")
    ap.add_argument("--commit-day", action="store_true",
                    help="run only the daily commit-day check (its own workflow)")
    ap.add_argument("--rules", action="store_true",
                    help="run only the rules registry: every rule in rules.json must name "
                         "the check that enforces it")
    ap.add_argument("--cache",
                    help="JSON file remembering the last checked commit per repository and "
                         "the verified release-asset digests, so unchanged work is skipped "
                         "instead of fetched again. Offline runs never read or write it.")
    ap.add_argument("--json", help="write the machine-readable report here")
    args = ap.parse_args(argv)

    conv = load_json(args.conventions)
    cache = None if args.offline else load_cache(args.cache)
    load_file_cache(cache)
    if args.rules:
        # The registry alone: seconds, no network, no clones. It answers one
        # question - does every rule name a check that exists and runs - so it
        # can be read on its own when a rule is added.
        rep = Report()
        try:
            check_rules(rep, load_json(RULES_PATH))
        except Exception as e:
            rep.add("(rules)", FAIL, "rules-registry", "rules.json could not be read: %s" % e)
        print(rep.text())
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump([{"project": p, "severity": s, "check": c, "message": m}
                           for p, s, c, m in rep.rows], f, indent=2)
        return 1 if rep.counts()[FAIL] else 0
    if args.commit_day:
        rep = Report()
        check_commit_day(rep, conv.get("commit_day", {"owner": conv["owner"]}))
        try:
            check_rules(rep, load_json(RULES_PATH), mode="commit-day",
                        emitted={cid for _, _, cid, _ in rep.rows})
        except Exception as e:
            rep.add("(rules)", FAIL, "rules-registry", "rules.json could not be read: %s" % e)
        print(rep.text())
        if args.json:
            with open(args.json, "w", encoding="utf-8") as f:
                json.dump([{"project": p, "severity": s, "check": c, "message": m}
                           for p, s, c, m in rep.rows], f, indent=2)
        return 1 if rep.counts()[FAIL] else 0
    projects = load_json(args.registry)["projects"]
    all_projects = projects[:]
    if args.only:
        projects = [p for p in projects if p["app"] in args.only or p["repo"] in args.only]
    if not projects:
        print("no projects selected", file=sys.stderr)
        return 2
    if args.apk_file:
        if len(projects) != 1:
            print("--apk-file needs exactly one project (--only)", file=sys.stderr)
            return 2
        if not os.path.isfile(args.apk_file):
            print("--apk-file not found: %s" % args.apk_file, file=sys.stderr)
            return 2

    rep = Report()
    cards = []
    apps_with_release = set()
    if not args.offline:
        # The repository listing is fetched once, but each check gets its own
        # try: one check failing must not silence the others. On 2026-12-26 a
        # 403 on the listing inside one shared try left five checks with
        # nothing emitted, and the registry read that silence as five rules
        # whose check never ran - five FAILs for one failed read.
        try:
            repositories = []
            page = 1
            while True:
                batch = api_get(GH_API + "/users/%s/repos?type=owner&per_page=100&page=%d" % (conv["owner"], page))
                repositories.extend(batch)
                if len(batch) < 100:
                    break
                page += 1
            REPO_PUSHED.update({r["name"]: (r.get("pushed_at") or "") for r in repositories})
            listing_error = None
        except Exception as e:
            repositories = []
            listing_error = e
        run_owner_checks(rep, conv, all_projects, repositories, listing_error)
        # What the per-repository checks read: everything, or one app's
        # repositories on a scoped run. Defined here, before any check that
        # takes it: on 2026-12-26 it was defined further down, and eight checks
        # silently SKIPped with a NameError for two report runs.
        if args.only:
            # A scoped run (the release gate's --only app) judges one app, so it
            # reads that app's own repositories and nothing else: a family-wide
            # audit would fail a release for a commit it cannot touch, while a
            # per-repository one is exactly what a push gate has to catch
            # (2026-12-22: bendang shipped 25 commits as "bendang
            # <dev@vanipy.com>" with every gate green).
            wanted = {p.get("repo") for p in projects} | {p.get("app") for p in projects}
            scoped = [r for r in repositories if r["name"] in wanted]
        else:
            scoped = repositories
        # Its own try: a listing that fails must not hide the token check, and
        # the registry would read a hidden check as a rule nothing enforces.
        try:
            check_workflow_tokens(rep, rule=conv.get("workflow_token", {}))
        except Exception as e:
            rep.add("(patuh)", SKIP, "workflow-token", "workflow tokens not verified: %s" % e)
        try:
            check_repo_writes(rep, conv)
        except Exception as e:
            rep.add("(patuh)", SKIP, "write-owner", "write targets not verified: %s" % e)
        try:
            check_declared_writes(rep)
        except Exception as e:
            rep.add("(patuh)", SKIP, "declared-writes", "patuh's own writes not verified: %s" % e)
        try:
            check_issue_recorded(rep, scoped, conv.get("issue_recorded", conv.get("board_items", {"owner": conv["owner"]})))
        except Exception as e:
            rep.add("(registry)", SKIP, "issue-recorded", "issues and boards not verified: %s" % e)
        try:
            check_issue_provenance(rep, scoped, conv.get("issue_provenance", {"owner": conv["owner"]}))
        except Exception as e:
            rep.add("(registry)", SKIP, "issue-provenance", "issue origins not verified: %s" % e)
        try:
            check_roadmap_budget(rep, scoped, conv.get("roadmap_budget", {"owner": conv["owner"]}))
        except Exception as e:
            rep.add("(registry)", SKIP, "roadmap-budget", "roadmap sizes not verified: %s" % e)
        try:
            check_issue_sources(rep, scoped, conv.get("issue_provenance", {"owner": conv["owner"]}))
        except Exception as e:
            rep.add("(registry)", SKIP, "issue-sources", "issue sources not grouped: %s" % e)
        try:
            check_unit_tests_first(rep, scoped, conv.get("unit_tests_first", {"owner": conv["owner"]}))
        except Exception as e:
            rep.add("(registry)", SKIP, "unit-tests-first", "test shapes not classified: %s" % e)
        try:
            check_fake_line(rep, scoped, conv.get("fake_line", {"owner": conv["owner"]}))
        except Exception as e:
            rep.add("(registry)", SKIP, "fake-line", "test files not checked for their line: %s" % e)
        try:
            check_conventions_doc(rep, scoped, conv.get("conventions_doc", {"owner": conv["owner"]}), conv=conv)
        except Exception as e:
            rep.add("(registry)", SKIP, "conventions-doc", "the conventions section not verified: %s" % e)
        try:
            check_issue_type(rep, scoped, conv.get("issue_type", {"owner": conv["owner"]}),
                             vocabulary=conv.get("vocabulary"))
        except Exception as e:
            rep.add("(registry)", SKIP, "issue-type", "issue kinds not verified: %s" % e)
        try:
            check_commit_type(rep, scoped, conv.get("commit_type", {"owner": conv["owner"]}),
                              args.workdir, vocabulary=conv.get("vocabulary"))
        except Exception as e:
            rep.add("(registry)", SKIP, "commit-type", "commit kinds not verified: %s" % e)
        rule = conv.get("commit_identity", DEFAULT_COMMIT_IDENTITY)
        try:
            check_commit_identity(rep, scoped, rule, args.workdir)
        except Exception as e:
            rep.add("(registry)", SKIP, "commit-identity",
                    "commit identities not verified: %s" % e)
        try:
            check_commit_titles(rep, scoped, conv.get("commit_titles", {"owner": conv["owner"]}),
                                args.workdir, identity_rule=rule)
        except Exception as e:
            rep.add("(registry)", SKIP, "commit-title", "commit titles not verified: %s" % e)
        try:
            check_issue_first(rep, scoped, conv.get("issue_first", {"owner": conv["owner"]}),
                              args.workdir, owner=conv["owner"])
        except Exception as e:
            rep.add("(registry)", SKIP, "issue-first", "issue timing not verified: %s" % e)
        try:
            check_push_guard(rep, scoped, rule, os.path.dirname(os.path.abspath(__file__)))
        except Exception as e:
            rep.add("(registry)", SKIP, "push-guard", "push guard files not verified: %s" % e)
        try:
            check_hook_pins(rep, scoped, rule)
        except Exception as e:
            rep.add("(registry)", SKIP, "hook-pin", "hook pins not verified: %s" % e)
        try:
            # Dead branches fail; open-PR heads, upstream-facing branches and
            # branches carrying work that is not on main are reported and
            # never fail. A rewritten history does not read as live work
            # because 'on main' is decided by patch id (Irvan, 2026-12-18).
            check_branch_drift(rep, all_projects, repositories,
                               conv.get("branch_drift", {"owner": conv["owner"]}),
                               args.workdir)
        except Exception as e:
            rep.add("(registry)", SKIP, "branch-drift", "branch drift not verified: %s" % e)
        # The keystore-backup check used to read the private cadang repository
        # here. Public repositories only (Irvan, app chat 2026-12-13: "why you
        # still insist for patuh to read private repos? Please remove that
        # scope"): the audit reads public repositories with the run's own
        # token, so a private repository is out of scope and no personal
        # access token is used.
    elif args.only:
        # The release gate runs offline on the caller's candidate tree. There is
        # no repository listing and no clone to make, so the identities are read
        # from the checkout in front of it: the commit being pushed is the one
        # worth catching, and it is read whether or not the checkout is shallow.
        rule = conv.get("commit_identity", DEFAULT_COMMIT_IDENTITY)
        guard_src = os.path.dirname(os.path.abspath(__file__))
        for name in sorted({p["repo"] for p in projects}):
            # The gate's workdir is already the clones directory, so the caller's
            # tree is <workdir>/<repo> there, while a local run keeps it at
            # <workdir>/clones/<repo>. Both are checked, in that order.
            candidates = [os.path.join(args.workdir, "clones", name),
                          os.path.join(args.workdir, name)]
            local = next((c for c in candidates if os.path.isdir(os.path.join(c, ".git"))), None)
            if local is None:
                rep.add(name, FAIL, "commit-identity",
                        "candidate checkout not found at %s, so its identities are not proven either way"
                        % " or ".join(candidates))
                continue
            entry = offline_repo_entry(name, projects)
            try:
                check_commit_identity(rep, [entry], rule, args.workdir,
                                      log=local_commit_log(local),
                                      contributors=local_contributors(local),
                                      branches=lambda workdir, repo, sha: ["the candidate checkout"],
                                      where="the candidate checkout")
            except Exception as e:
                rep.add(name, SKIP, "commit-identity",
                        "candidate identities not verified: %s" % e)
            try:
                check_push_guard(rep, [entry], rule, guard_src,
                                 reader=lambda repo, path: open(os.path.join(local, path), "rb").read())
            except Exception as e:
                rep.add(name, SKIP, "push-guard", "candidate push guard not verified: %s" % e)
    else:
        rep.add("(registry)", SKIP, "registry-coverage", "offline: current owner repositories not verified")
    if not args.offline:
        cards = gallery_fetch(rep, conv)
    by_app = current_gallery_by_app(cards)

    os.makedirs(args.workdir, exist_ok=True)
    for proj in projects:
        app = proj["app"]
        kind = proj.get("kind")
        if kind == "inventory":
            rep.add(app, REVIEW, "coverage", proj.get("coverage_note", "Inventory only; checks not qualified"))
            rep.add(app, INFO, "source-type", proj.get("source_type", "repository"))
            continue
        if kind not in ("android-app", "web-site"):
            rep.add(app, SKIP, "kind", "unknown kind %r" % kind)
            continue
        # Unchanged work is skipped only when it is provably unchanged: the
        # same default-branch commit, the same conventions, the same registry
        # entry and the same checker (see source_key). Then the recorded
        # findings are the findings this run would produce, and nothing is
        # cloned. Any difference re-runs every check.
        head = remote_head(conv["owner"], proj["repo"]) if cache is not None else None
        key = source_key(conv, proj, head) if head else None
        entry = ((cache or {}).get("repos") or {}).get(proj["repo"]) or {}
        merged = dict(proj)
        version = None
        if key and entry.get("key") == key and entry.get("rows"):
            merged.update(entry.get("overrides") or {})
            version = entry.get("version")
            for sev, cid, msg in entry["rows"]:
                rep.add(app, sev, cid, msg)
            rep.add(app, INFO, "source-unchanged",
                    "no new commit since %s and the rules are unchanged: recorded findings "
                    "reused, nothing fetched" % head[:7])
        else:
            start = len(rep.rows)
            merged, version = check_source_tree(rep, proj, conv, args.workdir, args.offline)
            if merged is None:
                continue
            if key:
                cache.setdefault("repos", {})[proj["repo"]] = {
                    "key": key, "head": head, "checked_at": now_iso(),
                    "overrides": {k: v for k, v in merged.items() if k not in proj},
                    "version": version,
                    "rows": [row[1:] for row in rep.rows[start:]],
                }
        if kind == "web-site":
            # websites have no package or APK release to check
            continue
        if args.apk_file:
            with open(args.apk_file, "rb") as f:
                apk_bytes = f.read()
            rep.add(app, INFO, "candidate-sha256",
                    "candidate APK sha256 %s" % hashlib.sha256(apk_bytes).hexdigest())
            base = os.path.basename(args.apk_file)
            clean_v = args.apk_version or (version.replace(" (default)", "") if version else None)
            want_name = conv["android"]["apk_name_pattern"].format(app=app, version=clean_v)
            if base == want_name:
                rep.add(app, PASS, "candidate-name", "candidate already named " + base)
            else:
                rep.add(app, INFO, "candidate-name",
                        "candidate file %s will be renamed %s at upload; the post-publish "
                        "check verifies the published name" % (base, want_name))
            check_packaged_package(rep, merged, apk_bytes)
            check_packaged_icon(rep, merged, conv, apk_bytes, clean_v)
        if not args.offline:
            rel = check_release(rep, merged, conv, by_app.get(app), args.apk, args.workdir,
                                cache=cache)
            if rel:
                apps_with_release.add(app)
    if not args.offline and cards:
        check_gallery_coverage(rep, projects, cards, apps_with_release)
    if not args.offline and not args.only:
        # The weekly audit is the run that has to notice a check that stopped
        # emitting: every other check has produced its rows by now, so a rule
        # whose check is missing from them is a rule nothing enforces.
        try:
            check_rules(rep, load_json(RULES_PATH), mode="weekly",
                        emitted={cid for _, _, cid, _ in rep.rows},
                        skipped={cid: text for _, outcome, cid, text in rep.rows
                                 if outcome == SKIP})
        except Exception as e:
            rep.add("(rules)", FAIL, "rules-registry", "rules.json could not be read: %s" % e)

    if BUDGET["stopped"]:
        rep.add("(registry)", SKIP, "budget-floor",
                "not measured: %s; %d read(s) were not made because the run reached its budget "
                "floor (%d request(s) left when it stopped, kept for the deploy), so the checks "
                "that needed them are SKIP rather than judged"
                % (_budget_detail(BUDGET["reset"]), BUDGET["stopped"], BUDGET["remaining"]))
    if RATE_LIMIT["hit"]:
        rep.add("(registry)", WARN, "rate-limit",
                "not measured: %s, so every row that says a read was refused is a SKIP, not "
                "drift, and the counts in this run are a floor. Nothing here proves those "
                "repositories are clean; re-run when the window turns." % RATE_LIMIT["detail"])
    save_file_cache(cache)
    save_cache(args.cache, cache)
    print(rep.text())
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump([{"project": p, "severity": s, "check": c, "message": m}
                       for p, s, c, m in rep.rows], f, indent=2)
    return 1 if rep.counts()[FAIL] else 0


def load_json_url(url):
    return json.loads(fetch_bytes(url).decode("utf-8"))


def current_gallery_by_app(cards):
    """Previous-build cards must never shadow the available current card."""
    out = {}
    for card in cards:
        name = card.get("name")
        if name not in out or (card.get("state") == "available" and
                               out[name].get("state") != "available"):
            out[name] = card
    return out


def gallery_cards(data):
    if isinstance(data, dict):
        return data.get("apps", [])
    return data


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
