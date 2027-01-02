#!/usr/bin/env python3
"""Run a candidate ratchet against every repository's own history, before it lands.

The ratchet is one file here and every repository fetches it at a pinned commit, so the commit that
lands here is the commit every gate runs after the bump. That makes a change to it a change to eight
gates at once, and a change that reds one of them should be a red run here rather than eight reds on
eight next pushes.

    python3 tools/ratchet_dry_run.py                     # every repository with a coverage gate
    python3 tools/ratchet_dry_run.py --repo sahut        # one repository (for a single-repo run)
    python3 tools/ratchet_dry_run.py --ratchet path.py   # a candidate file, before it is committed
    python3 tools/ratchet_dry_run.py --from-dir dir      # histories on disk instead of the network

Each repository is judged the way its own coverage job judges it: the last point it recorded for a
slice, held to the floors that slice's whole history sets, with the tolerance the history's
same-source pairs allow. Nothing is written and nothing is pushed: this reads histories and prints
the verdicts.

Histories come from raw.githubusercontent, which spends no API budget. A repository with no history
file has no coverage gate and is reported as such, not as a pass - the difference matters, because
"no gate" and "gate that would pass" read the same in a summary line that does not say which.

Exit codes: 0 no repository would red, 1 at least one would (a finding), 2 nothing was judged.
"""
import argparse
import importlib.util
import inspect
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RAW = "https://raw.githubusercontent.com/irvan-putra/%s/main/coverage-history.json"
MEASURES = ("statements", "branches", "functions", "lines")


def load_ratchet(path=None):
    """The ratchet under test: the one beside this file, or a candidate given by path."""
    path = path or os.path.join(HERE, "coverage_ratchet.py")
    spec = importlib.util.spec_from_file_location("candidate_ratchet", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def repositories(registry=None):
    """Every public repository the registry lists, in the order it lists them."""
    with open(registry or os.path.join(ROOT, "projects.json"), encoding="utf-8") as handle:
        document = json.load(handle)
    names = []
    for project in document.get("projects") or []:
        if not project.get("public", True) or project.get("archived"):
            continue
        name = project.get("repo") or project.get("app")
        if name and name not in names:
            names.append(name)
    return names


def fetch_history(repo, from_dir=None):
    """(document, None) or (None, why): one repository's history, or the reason there is none."""
    if from_dir:
        path = os.path.join(from_dir, repo, "coverage-history.json")
        if not os.path.exists(path):
            return None, "no history file on disk"
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle), None
        except (OSError, ValueError) as exc:
            return None, "unreadable history (%s)" % exc
    try:
        with urllib.request.urlopen(RAW % repo, timeout=30) as response:
            return json.loads(response.read().decode("utf-8")), None
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, "no history file, so no coverage gate"
        return None, "history refused (%s)" % exc.code
    except (urllib.error.URLError, ValueError, OSError) as exc:
        return None, "history unreachable (%s)" % exc


def slices_of(document):
    """Every slice this history records, in the order it first appears."""
    names = []
    for point in document.get("points") or []:
        entries = point.get("slices") or [point]
        for entry in entries:
            name = entry.get("slice") or "point"
            if name not in names:
                names.append(name)
    return names


def last_point_for(document, slice_name):
    """The newest point that recorded this slice, and its entry."""
    found = None
    for point in document.get("points") or []:
        entries = point.get("slices") or [point]
        matching = [e for e in entries if (e.get("slice") or "point") == slice_name]
        if matching:
            found = (point, matching[0])
    return found


def replay(ratchet, document, path, scope="coverage-gate"):
    """Every run this history records, judged by the candidate as that run would have been.

    Judging only the last point answers the wrong question: a ratchet change usually bites on a run
    that wobbles below the floor, and the last run is the one that just passed. So the history is
    replayed - each point held to the floors its own prefix sets, which is exactly what the gate
    would have done when that run finished - and a point the candidate would red is a red this
    change would have caused. Returns one dict per slice.
    """
    points = document.get("points") or []
    results = []
    for slice_name in slices_of(document):
        prefix = []
        reds = []
        skipped = 0
        worst = (0.0, None)
        for point in points:
            entries = point.get("slices") or [point]
            matching = [e for e in entries if (e.get("slice") or "point") == slice_name]
            if not matching:
                continue
            prefix.append(point)
            entry = matching[0]
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"points": prefix}, handle)
            comparable, _skipped, others = ratchet.comparable(
                ratchet.slice_entries({"points": prefix}, slice_name), scope)
            if others or not comparable:
                continue
            # Only a point the gate itself would have judged is replayed. A point naming no scope or
            # no source sets no floor and is never held to one, so judging it here would invent a
            # red no run could have produced - which is what a first version of this tool did.
            if not any(seen is point and entry is seen_entry for seen, seen_entry in comparable):
                skipped += 1
                continue
            best = ratchet.floors(path, slice_name, scope)
            noise = {m: found[0] for m, found in
                     ratchet.tolerance_sources(path, slice_name, scope).items()}
            current = {m: entry[m] for m in MEASURES if isinstance(entry.get(m), (int, float))}
            totals = {m: entry.get("%s_total" % m) for m in MEASURES
                      if isinstance(entry.get("%s_total" % m), int)}
            # An older candidate's judge takes no counts; this tool still has to be able to replay
            # one, or it cannot be used to compare a change against what is running now.
            if len(inspect.signature(ratchet.judge).parameters) >= 4:
                _rows, short = ratchet.judge(current, best, noise, totals)
            else:
                _rows, short = ratchet.judge(current, best, noise)
            if short:
                reds.append((point.get("run_id"), short))
                for measure, shown, floor in short:
                    if floor - shown > worst[0]:
                        worst = (floor - shown, (measure, shown, floor, point.get("run_id")))
        results.append({"slice": slice_name, "runs": len(prefix) - skipped, "reds": reds,
                        "worst": worst, "skipped": skipped})
    return results


def main(argv=None):
    ap = argparse.ArgumentParser(description="judge every repository against a candidate ratchet")
    ap.add_argument("--repo", action="append", default=None,
                    help="one repository (repeatable); default: every public one in projects.json")
    ap.add_argument("--ratchet", default=None, help="a candidate ratchet file (default: the one here)")
    ap.add_argument("--from-dir", default=None,
                    help="read <dir>/<repo>/coverage-history.json instead of the network")
    ap.add_argument("--registry", default=None, help="the projects registry (default: projects.json)")
    ap.add_argument("--scope", default="coverage-gate")
    args = ap.parse_args(argv)

    try:
        ratchet = load_ratchet(args.ratchet)
    except (OSError, AttributeError, ImportError) as exc:
        print("ratchet dry run: no usable ratchet (%s)" % exc, file=sys.stderr)
        return 2
    needed = ("comparable", "slice_entries", "tolerance_sources", "judge")
    missing = [name for name in needed if not hasattr(ratchet, name)]
    if missing:
        print("ratchet dry run: the candidate has no %s, so nothing can be judged"
              % ", ".join(missing), file=sys.stderr)
        return 2

    try:
        repos = args.repo or repositories(args.registry)
    except (OSError, ValueError) as exc:
        print("ratchet dry run: no readable registry (%s)" % exc, file=sys.stderr)
        return 2
    if not repos:
        print("ratchet dry run: the registry lists no repository to judge", file=sys.stderr)
        return 2

    judged = 0
    red = []
    unknown = []
    for repo in repos:
        document, why = fetch_history(repo, args.from_dir)
        if document is None:
            unknown.append((repo, why))
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
            path = handle.name
        try:
            results = replay(ratchet, document, path, args.scope)
        finally:
            os.unlink(path)
        if not results:
            unknown.append((repo, "a history with no points"))
            continue
        judged += 1
        for found in results:
            label = "-" if found["slice"] == "point" else found["slice"]
            if not found["reds"]:
                print("%-9s %-14s PASS  %d run(s) replayed" % (repo, label, found["runs"]))
                continue
            print("%-9s %-14s RED   %d of %d run(s) would red"
                  % (repo, label, len(found["reds"]), found["runs"]))
            for run_id, short in found["reds"][:3]:
                print("    run %s: %s" % (run_id, ", ".join(
                    "%s %.2f below %.2f" % (m, f - v, f) for m, v, f in short)))
            red.append((repo, label, len(found["reds"]), found["runs"], found["worst"]))

    for repo, why in unknown:
        print("%-9s %-14s not judged: %s" % (repo, "-", why))
    print()
    if red:
        print("ratchet dry run: %d of %d repositories would red on a run they have already recorded"
              % (len({r for r, _l, _c, _t, _w in red}), judged))
        for repo, label, count, total, worst in red:
            measure, shown, floor, run_id = worst[1]
            print("  %s %s: %d of %d runs; worst %s %.2f below %.2f (run %s)"
                  % (repo, label, count, total, measure, floor - shown, floor, run_id))
        return 1
    if not judged:
        print("ratchet dry run: nothing was judged", file=sys.stderr)
        return 2
    print("ratchet dry run: no repository would red under this ratchet (%d judged)" % judged)
    return 0


if __name__ == "__main__":
    sys.exit(main())
