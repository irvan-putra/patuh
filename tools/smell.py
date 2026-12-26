#!/usr/bin/env python3
"""A small local model reads the lines that say why work can wait or what was measured.

Irvan, app chat 2026-12-26 11:01: a very small model as a smell test on the
reasoning, warn only. It reads each "Why later:" and "MEASURED:" line and
flags one that is vague, restates the issue title, or carries no detail. It
never passes or fails a rule, so a red run never depends on a model's opinion:
this script always exits 0 and prints warnings.

Three properties the pilot holds (his lines, 2026-12-26 11:01):

  weekly audit only   it runs as a step of the weekly patuh workflow, never on
                      push and never in a gate
  warn only           it prints WARN rows and a summary; the exit code is 0
                      whatever it finds
  self-hosted, free   llama.cpp and a quantised model, downloaded on the runner
                      and run on the runner's CPU: no cloud API, no metering

Everything it reads is pinned in conventions.json under "smell": the llama.cpp
release and its tarball digest, the model file and its digest, and the prompt
version. A change in verdicts therefore traces to a model change.

A wrong flag costs one line in the ledger (conventions.json smell.ledger, a
file in this repository): who overruled it and why. The next run skips that
line and reports how many the ledger holds, so the error rate is visible
instead of accumulating.

    python3 tools/smell.py                 # read the account, print warnings
    python3 tools/smell.py --lines FILE    # read lines from a JSON file
    python3 tools/smell.py --setup-only    # download and verify, run nothing
    python3 tools/smell.py --report        # summary line only, for the run page
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GH_API = "https://api.github.com"
GH_TOKEN = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")

PROMPT = """Decide whether a line from a GitHub issue carries detail, and say why in a few words.

Why later: it can wait -> BAD - says only that it can wait, and names nothing that has to happen first
Why later: needs the storage work in #14, without it every write is lost on reload -> GOOD
Why later: low priority -> BAD - gives a ranking and no reason
Why later: the image cache in #9 changes the same loop, so it is cheaper after that -> GOOD
MEASURED: it is broken -> BAD - names no measurement and no source
MEASURED: the badge reads 1.4.0 while the release page reads 1.5.2 - both fetched 2026-12-26 10:12 -> GOOD

Issue title: %(title)s
Line: %(line)s
Answer GOOD, or BAD with a reason after a dash:"""


def conventions(path=None):
    with open(path or os.path.join(ROOT, "conventions.json"), encoding="utf-8") as f:
        return json.load(f)


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch(url, path, want):
    """Download url to path unless it is already there with the pinned digest."""
    if os.path.exists(path) and digest(path) == want:
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "patuh-smell"})
    with urllib.request.urlopen(req, timeout=300) as r, open(path + ".part", "wb") as f:
        for block in iter(lambda: r.read(1 << 20), b""):
            f.write(block)
    got = digest(path + ".part")
    if got != want:
        os.unlink(path + ".part")
        raise RuntimeError("digest mismatch for %s: pinned %s, got %s" % (url, want, got))
    os.replace(path + ".part", path)
    return path


def setup(spec, cache):
    """llama.cpp and the model, both at their pinned digests. Returns (binary, model)."""
    bin_path = os.path.join(cache, "llama-" + spec["llama_cpp"]["tag"], "llama-cli")
    if not os.path.exists(bin_path):
        tar = fetch(spec["llama_cpp"]["url"], os.path.join(cache, "llama.tar.gz"),
                    spec["llama_cpp"]["sha256"])
        with tarfile.open(tar) as t:
            t.extractall(cache)
    model = fetch(spec["model"]["url"], os.path.join(cache, spec["model"]["file"]),
                  spec["model"]["sha256"])
    return bin_path, model


def ask(binary, model, title, line, spec, threads):
    """One line through the model. Returns (flagged, reason, seconds)."""
    prompt = PROMPT % {"title": title.replace("\n", " ")[:200], "line": line}
    started = time.time()
    out = subprocess.run(
        [binary, "-m", model, "-c", str(spec.get("context", 1024)),
         "-n", str(spec.get("max_tokens", 48)), "--temp", "0",
         "-t", str(threads), "-st", "-p", prompt],
        capture_output=True, text=True, timeout=spec.get("timeout_seconds", 120))
    text = (out.stdout or "") + (out.stderr or "")
    took = time.time() - started
    hits = re.findall(r"(?m)^[\s*_#>`\-]*(GOOD|BAD)\b[\s*_]*\s*(?:[-\u2013\u2014]\s*)?(.*)$", text.split("[ Prompt:")[0])
    if not hits:
        return None, "the model gave no verdict", took
    verdict, reason = hits[-1]
    if verdict.upper() == "GOOD":
        return False, "", took
    return True, (" ".join(reason.split())[:200] or "flagged with no reason given"), took


def line_digest(line):
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()


def overruled(ledger, source, line):
    want = line_digest(line)
    for entry in ledger.get("overrules", []):
        if entry.get("source") == source and entry.get("line_sha256") == want:
            return entry
    return None


def read_lines_from_api(spec, owner):
    """Every Why later / MEASURED line on the account's open and closed issues."""
    def get(url):
        req = urllib.request.Request(url, headers={"User-Agent": "patuh-smell",
                                                   "Accept": "application/vnd.github+json"})
        if GH_TOKEN:
            req.add_header("Authorization", "Bearer " + GH_TOKEN)
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode())

    repos = [r["name"] for r in get(GH_API + "/users/%s/repos?per_page=100&type=owner" % owner)
             if not r.get("fork")]
    wanted = [w.lower() for w in spec.get("lines", ["Why later:", "MEASURED:"])]
    rows = []
    for name in repos:
        try:
            issues = get(GH_API + "/repos/%s/%s/issues?state=all&per_page=100" % (owner, name))
        except Exception:
            continue
        for issue in issues:
            if "pull_request" in issue:
                continue
            for raw in (issue.get("body") or "").splitlines():
                line = raw.strip().lstrip("-*").strip()
                if any(line.lower().startswith(w) for w in wanted):
                    rows.append({"source": "%s#%d" % (name, issue["number"]),
                                 "title": issue.get("title") or "",
                                 "line": line,
                                 "url": issue.get("html_url") or ""})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="warn-only smell test on Why later / MEASURED lines")
    ap.add_argument("--conventions", default=None)
    ap.add_argument("--lines", default=None, help="JSON file of {source,title,line,url}")
    ap.add_argument("--cache", default=os.environ.get("RUNNER_TEMP", tempfile.gettempdir()) + "/patuh-smell")
    ap.add_argument("--limit", type=int, default=0, help="stop after this many lines")
    ap.add_argument("--threads", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--setup-only", action="store_true")
    ap.add_argument("--report", action="store_true", help="one summary line, no per-line rows")
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)

    conv = conventions(args.conventions)
    spec = conv.get("smell") or {}
    if not spec.get("enabled"):
        print("smell: off (conventions.json smell.enabled is not true)")
        return 0
    binary, model = setup(spec, args.cache)
    if args.setup_only:
        print("smell: %s and %s ready at their pinned digests" % (spec["llama_cpp"]["tag"], spec["model"]["name"]))
        return 0

    ledger_path = os.path.join(ROOT, spec.get("ledger", "smell-overrules.json"))
    ledger = {"overrules": []}
    if os.path.exists(ledger_path):
        with open(ledger_path, encoding="utf-8") as f:
            ledger = json.load(f)

    if args.lines:
        with open(args.lines, encoding="utf-8") as f:
            rows = json.load(f)
    else:
        rows = read_lines_from_api(spec, spec.get("owner", conv.get("owner", "irvan-putra")))
    if args.limit:
        rows = rows[:args.limit]

    flagged, skipped, unread, took_all = [], 0, [], 0.0
    for row in rows:
        hit = overruled(ledger, row["source"], row["line"])
        if hit:
            skipped += 1
            continue
        try:
            flag, reason, took = ask(binary, model, row.get("title", ""), row["line"], spec, args.threads)
        except Exception as e:
            unread.append((row["source"], str(e)[:120]))
            continue
        took_all += took
        if flag is None:
            unread.append((row["source"], reason))
        elif flag:
            flagged.append(dict(row, reason=reason, seconds=round(took, 2)))
        if not args.report:
            print("%-6s %-22s %5.1fs  %s" % ("FLAG" if flag else ("??" if flag is None else "ok"),
                                             row["source"], took, row["line"][:90]))

    if not args.report:
        print()
    for f in flagged:
        print("WARN  smell  %s" % f["source"])
        print("            line:   %s" % f["line"])
        print("            reason: %s" % f["reason"])
        print("            link:   %s" % f["url"])
    print("smell: %d line(s) read, %d flagged, %d overruled before this run, %d unread, %.1fs of model time"
          % (len(rows) - skipped, len(flagged), skipped, len(unread), took_all))
    print("smell: model %s (%s), llama.cpp %s, prompt v%s, ledger %d entr%s"
          % (spec["model"]["name"], spec["model"]["quant"], spec["llama_cpp"]["tag"],
             spec.get("prompt_version", 1), len(ledger.get("overrules", [])),
             "y" if len(ledger.get("overrules", [])) == 1 else "ies"))
    for source, why in unread:
        print("INFO  smell  %s could not be read: %s" % (source, why))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump({"read": len(rows) - skipped, "flagged": flagged, "overruled": skipped,
                       "unread": [{"source": s, "why": w} for s, w in unread],
                       "model": spec["model"]["name"], "seconds": round(took_all, 1)}, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
