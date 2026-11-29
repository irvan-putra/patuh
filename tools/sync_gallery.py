#!/usr/bin/env python3
"""Propose (and, on request, write) gallery and map-site updates after app releases.

This is the one place in patuh that WRITES, and it never touches an app repo.
It only edits two derived listings, in checkouts you hand it:
  --kaji DIR  checkout of irvan-putra/kaji: gallery/apps.json card fields
              version, apk, release, sha256, icon (+ icons/ file); then run
              tools/build_gallery.py there.
  --map DIR   checkout of irvan-putra/semestanya: the inline 96px icon for the
              app in index.html, then android/tools/build_map_asset.py.
Without --apply it only prints what would change (dry run).
Values come from the app's latest GitHub release: version from the tag,
checksum from GitHub's own asset digest (same source as the check_release
gallery-sha256 check), icon from res/drawable/ic_launcher.png at that tag.
Card text (tag, about) is human-written and is never changed; the report
lists cards whose version moved so a person can review that text.
Needs GITHUB_TOKEN for API limits (read-only on public repos); pillow for icons.
"""
import argparse, base64, io, json, os, re, subprocess, sys, urllib.request

OWNER = "irvan-putra"
HERE = os.path.dirname(os.path.abspath(__file__))
SEMVER = re.compile(r"^v?(\d+\.\d+\.\d+)$")


def api(path):
    req = urllib.request.Request("https://api.github.com/" + path,
                                 headers={"Accept": "application/vnd.github+json"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def fetch(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def latest_release(repo):
    for rel in api("repos/%s/%s/releases?per_page=10" % (OWNER, repo)):
        if rel.get("draft"):
            continue
        m = SEMVER.match(rel["tag_name"])
        if not m:
            continue
        want = "-v%s.apk" % m.group(1)
        for a in rel.get("assets", []):
            if a["name"].endswith(want):
                dig = (a.get("digest") or "")
                if dig.startswith("sha256:"):
                    return dict(version=m.group(1), tag=rel["tag_name"], apk=a["browser_download_url"],
                                url=rel["html_url"], sha256=dig[7:], prerelease=rel.get("prerelease"))
    return None


def icon_bytes(repo, module, tag):
    j = api("repos/%s/%s/contents/%s/src/main/res/drawable/ic_launcher.png?ref=%s" % (OWNER, repo, module, tag))
    return fetch(j["download_url"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kaji", required=True)
    ap.add_argument("--map")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--only", help="comma-separated app names")
    a = ap.parse_args()
    projects = [p for p in json.load(open(os.path.join(HERE, "..", "projects.json")))["projects"]
                if p.get("kind") == "android-app"]
    if a.only:
        keep = set(a.only.split(","))
        projects = [p for p in projects if p["app"] in keep]
    gpath = os.path.join(a.kaji, "gallery", "apps.json")
    raw = open(gpath).read()
    gal = json.loads(raw)
    cards = {c["name"]: c for c in (gal["apps"] if isinstance(gal, dict) and "apps" in gal else gal)} \
        if True else {}
    changed, review, problems = [], [], []
    mapfile = os.path.join(a.map, "index.html") if a.map else None
    mapsrc = open(mapfile).read() if mapfile else None
    for p in projects:
        app = p["app"]
        card = cards.get(app)
        if card is None:
            problems.append("%s: no gallery card (add one by hand, then rerun)" % app)
            continue
        rel = latest_release(p["repo"])
        if rel is None:
            problems.append("%s: no semver release with a GitHub sha256 digest" % app)
            continue
        if card.get("version") == rel["version"] and card.get("sha256", "").lower() == rel["sha256"].lower():
            continue
        icon_name = "%s%s.png" % (app, rel["version"].replace(".", ""))
        try:
            png = icon_bytes(p["repo"], p.get("module", "app"), rel["tag"])
        except Exception as e:
            problems.append("%s: icon fetch failed (%s)" % (app, e))
            continue
        changed.append("%s: %s -> %s, sha256 %s..., icon %s" % (app, card.get("version"), rel["version"], rel["sha256"][:12], icon_name))
        review.append(app)
        if a.apply:
            card.update(version=rel["version"], apk=rel["apk"], release=rel["url"], sha256=rel["sha256"], icon=icon_name)
            open(os.path.join(a.kaji, "site", "apk", "icons", icon_name), "wb").write(png)
            if mapsrc is not None:
                from PIL import Image
                im = Image.open(io.BytesIO(png)).convert("RGBA").resize((96, 96), Image.LANCZOS)
                buf = io.BytesIO(); im.save(buf, "PNG", optimize=True)
                b64 = base64.b64encode(buf.getvalue()).decode()
                pat = re.compile(r'(<g class="appicon"><title>%s</title><image href="data:image/png;base64,)[A-Za-z0-9+/=]*' % re.escape(app))
                if pat.search(mapsrc):
                    mapsrc = pat.sub(lambda m: m.group(1) + b64, mapsrc)
                else:
                    problems.append("%s: not on the map; add it to index.html by hand" % app)
    print("would change" if not a.apply else "changed", len(changed), "app(s)")
    for c in changed: print(" ", c)
    if review:
        print("review card text (tag/about) for:", ", ".join(review))
    for x in problems: print("PROBLEM", x)
    if a.apply and changed:
        out = json.dumps(gal, indent=1, ensure_ascii=False) + ("\n" if raw.endswith("\n") else "")
        open(gpath, "w").write(out)
        subprocess.check_call([sys.executable, os.path.join(a.kaji, "tools", "build_gallery.py")], cwd=a.kaji)
        if mapfile and mapsrc is not None:
            open(mapfile, "w").write(mapsrc)
            subprocess.check_call([sys.executable, os.path.join(a.map, "android", "tools", "build_map_asset.py")], cwd=a.map)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
