#!/usr/bin/env python3
"""Every data file a repository keeps must satisfy its own stated invariants.

A data file is a list of facts somebody reads as a number: how many repositories patuh
watches, which realms bendang has, which cards exist. A duplicate entry, an entry whose
subject no longer exists, or two entries that differ only in case changes that number
without breaking anything loudly - on 28 December 2026 `projects.json` carried `suguh`
twice and the page said 97 where GitHub had 96 (Irvan, 16:38).

Each subject below states its own invariants in words, next to the check that proves them,
so the file's owner can read what is claimed about their file. A subject that cannot state
an invariant worth having is not listed here; inventing a trivial one is worse than saying
the file has none.

    python3 tools/data_invariants.py                       # every subject, against this repo
    python3 tools/data_invariants.py --subject registry    # one subject
    python3 tools/data_invariants.py --path other/projects.json --subject registry

Exit 1 on the first subject with a problem, naming the value that broke it. Nothing here
reads the network: "the entry still exists" is answered by the caller, which is how the
tests stub GitHub without the check ever reaching it.
"""
import argparse
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def registry_problems(doc, exists=None):
    """Invariants for a repository registry: `{"projects": [{"repo": ..., ...}, ...]}`.

    Stated in words, because this is what a reader is asked to trust:

    1. No repository is listed twice. A duplicate counts twice in any total drawn from the
       file, and the reader has no way to see that the number is wrong.
    2. Every entry names a repository. An entry with an empty or missing name is a row that
       can never be checked and never be found.
    3. Two names that differ only in case are the same repository to a reader and a
       different one to a set, so they are refused.
    4. A name carries no leading or trailing space: a name with one is a name that will not
       match the repository it means.
    5. A repository appears once, whether or not it is a fork. The fork flag is a property
       of the entry, not a second row.
    6. Every entry still exists where it points, when the caller can answer (exists=). A
       deleted repository left in the registry inflates the same numbers a duplicate does.
    """
    problems = []
    entries = (doc or {}).get("projects")
    if not isinstance(entries, list):
        return ["the file has no projects list"]
    seen = {}
    lowered = {}
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            problems.append("entry %d is not an object" % index)
            continue
        name = entry.get("repo")
        if not isinstance(name, str) or not name:
            problems.append("entry %d names no repository" % index)
            continue
        if name != name.strip():
            problems.append("%r has a leading or trailing space" % name)
        if name in seen:
            problems.append("%r is listed twice (entries %d and %d)" % (name, seen[name], index))
            continue
        seen[name] = index
        key = name.lower()
        if key in lowered:
            problems.append("%r and %r differ only in case" % (lowered[key], name))
        else:
            lowered[key] = name
        if exists is not None:
            try:
                found = exists(name)
            except Exception as exc:  # a check that cannot ask is not a pass
                problems.append("%r could not be checked: %s" % (name, exc))
                continue
            if not found:
                problems.append("%r no longer exists" % name)
    return problems


def _moment(text):
    """An ISO instant from the file, or None when it is not one."""
    if not isinstance(text, str) or not text:
        return None
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def coverage_history_problems(doc, registry=None):
    """Invariants for `coverage-history.json`, the page's aggregate.

    1. Every point names a repository and a run id: a point without either cannot be
       attributed, and the merge dedupes by run id, so a missing one is a point that can be
       written twice.
    2. No run id appears twice for one repository: the file is merged by run id, and a
       second copy of a point moves a sparkline that should not move.
    3. A point's figures are numbers, never strings: a percentage read as a string sorts and
       averages wrong without failing.
    4. `gated`, `gate_unread` and `gate_unasked` name no repository twice and do not
       contradict each other about the same one.
    5. A percentage lies between 0 and 100: a 130% line figure is a parse that went wrong, and
       the page averages these, so one broken point moves a number nobody looks at again.
    6. A point claims no more covered lines than total lines.
    7. No point was read after the file was aggregated: `aggregated_at` is not earlier than any
       point's `run_at`. A point from the future would sort to the top of a sparkline.
    8. Every name the gate lists mention is a repository the registry still has. A name left
       behind by a rename is not a second repository: `sapi` was `ajuk`'s old name and the page
       listed it as a separate, private one (28 December 2026 16:58). Given the registry's names,
       a gate list naming anything else is a name nothing answers to.
    """
    problems = []
    points = doc.get("points")
    if not isinstance(points, list):
        return ["the file has no points list"]
    seen = set()
    for index, point in enumerate(points):
        if not isinstance(point, dict):
            problems.append("point %d is not an object" % index)
            continue
        repo, run_id = point.get("repo"), point.get("run_id")
        if not isinstance(repo, str) or not repo:
            problems.append("point %d names no repository" % index)
            continue
        if run_id is None:
            problems.append("point %d for %r carries no run id" % (index, repo))
        key = (repo, run_id)
        if key in seen:
            problems.append("%r carries run %s twice" % (repo, run_id))
        seen.add(key)
        for field in ("lines", "statements", "branches", "functions"):
            value = point.get(field)
            if value is not None and not isinstance(value, (int, float)):
                problems.append("%r run %s has a non-numeric %s: %r"
                                % (repo, run_id, field, value))
        for field in ("lines", "statements", "branches", "functions"):
            value = point.get(field)
            if isinstance(value, (int, float)) and not 0 <= value <= 100:
                problems.append("%r run %s has a %s outside 0-100: %r"
                                % (repo, run_id, field, value))
        covered, total = point.get("lines_covered"), point.get("lines_total")
        if isinstance(covered, int) and isinstance(total, int) and covered > total:
            problems.append("%r run %s covers %d of %d lines"
                            % (repo, run_id, covered, total))
        run_at = _moment(point.get("run_at"))
        if point.get("run_at") and run_at is None:
            problems.append("%r run %s has an unreadable run_at: %r"
                            % (repo, run_id, point.get("run_at")))
        elif run_at is not None:
            read_at = _moment(doc.get("aggregated_at"))
            if read_at is not None and run_at > read_at:
                problems.append("%r run %s was read at %s, after the file was aggregated at %s"
                                % (repo, run_id, point.get("run_at"), doc.get("aggregated_at")))
    gated = doc.get("gated") or {}
    for field in ("gate_unread", "gate_unasked"):
        names = doc.get(field) or []
        if len(names) != len(set(names)):
            problems.append("%s names a repository twice" % field)
    both = sorted(set(doc.get("gate_unread") or []) & set(doc.get("gate_unasked") or []))
    if both:
        problems.append("gate_unread and gate_unasked both name %s" % ", ".join(both))
    if registry is not None:
        for field in ("gated", "gate_unread", "gate_unasked"):
            names = doc.get(field) or {}
            if isinstance(names, dict):
                names = list(names)
            stray = sorted(set(names) - set(registry))
            if stray:
                problems.append("%s names repositories the registry does not have: %s"
                                % (field, ", ".join(stray)))
    unknown = sorted(set(doc.get("gate_unread") or []) - set(gated))
    if unknown:
        problems.append("gate_unread names repositories the probe never answered for: %s"
                        % ", ".join(unknown))
    return problems


def twin_house_problems(doc):
    """Invariants for ambang's `data/twin-house.json`, the worked example's numbers.

    1. The file says where it came from: a repo, a commit and a date read. A snapshot of
       somebody else's numbers without a commit cannot be re-read, and the page's claim to
       be copied rather than measured rests on it.
    2. Every fact carries a value, a unit, what it is, and a source. A number without a
       source is a number a reader cannot check, which is the rule this page is built on.
    3. Every source names a file and a line (`#L<n>`), so a reader can go to it.
    4. Every value is a number or a yes/no fact, never a string: a string sorts and averages
       wrong without failing, and the page draws from these. A number carries its unit; a
       yes/no fact carries none, because a unit on `true` is a number that was never one.
    """
    problems = []
    read = doc.get("read") or {}
    for field in ("repo", "commit", "date"):
        if not read.get(field):
            problems.append("the read block names no %s" % field)
    facts = doc.get("facts")
    if not isinstance(facts, dict) or not facts:
        return problems + ["the file carries no facts"]
    for name, fact in sorted(facts.items()):
        if not isinstance(fact, dict):
            problems.append("%s is not an object" % name)
            continue
        value = fact.get("value")
        yes_no = isinstance(value, bool)
        if not yes_no and not isinstance(value, (int, float)):
            problems.append("%s is neither a number nor a yes/no fact: %r" % (name, value))
        if yes_no and fact.get("unit"):
            problems.append("%s is a yes/no fact with a unit: %r" % (name, fact.get("unit")))
        if not yes_no and not fact.get("unit"):
            problems.append("%s carries no unit" % name)
        for field in ("what", "source"):
            if not fact.get(field):
                problems.append("%s carries no %s" % (name, field))
        source = fact.get("source") or ""
        if source and "#L" not in source:
            problems.append("%s's source names no line: %r" % (name, source))
    return problems


# The subjects this check knows, each naming the file it checks and the invariants it holds
# it to. Another repository's file is a subject too: point --path at it.
SUBJECTS = {
    "registry": {
        "path": os.path.join(HERE, "projects.json"),
        "what": "every repository is registered once, named, and still exists",
        "check": registry_problems,
    },
    "coverage-history": {
        "path": os.path.join(HERE, "coverage-history.json"),
        "what": "every point is attributable, unique by run, numeric, and the gate lists agree",
        "check": coverage_history_problems,
    },
    # Another repository's file, checked where it lives: the invariants are written down in
    # ambang too (data/INVARIANTS.md), so the owner of that file can read what is claimed of it.
    "ambang-twin-house": {
        "path": None,
        "what": "every fact is sourced to a line, numeric, and the file says which commit it read",
        "check": twin_house_problems,
    },
}


def check(subject, path=None, exists=None):
    """Run one subject. Returns (problems, path)."""
    spec = SUBJECTS[subject]
    path = path or spec["path"]
    if not path:
        raise FileNotFoundError("this subject is another repository's file; pass --path")
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    if subject == "registry":
        return spec["check"](doc, exists=exists), path
    if subject == "coverage-history":
        # The registry next to the file is what "registered" means; without it this one invariant
        # is skipped rather than guessed, and the others still run.
        names = None
        try:
            with open(os.path.join(os.path.dirname(path) or ".", "projects.json"), encoding="utf-8") as f:
                names = {e.get("repo") for e in (json.load(f).get("projects") or [])}
        except (OSError, ValueError):
            names = None
        return spec["check"](doc, registry=names), path
    return spec["check"](doc), path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--subject", choices=sorted(SUBJECTS), action="append",
                    help="check only this subject (repeatable); default is every subject")
    ap.add_argument("--path", help="the file to check instead of the subject's own")
    ap.add_argument("--quiet", action="store_true", help="print only problems")
    args = ap.parse_args(argv)

    subjects = args.subject or sorted(SUBJECTS)
    failed = 0
    for name in subjects:
        if not args.quiet:
            print("%s: %s (%s)" % (name, SUBJECTS[name]["what"], args.path or SUBJECTS[name]["path"]))
        try:
            problems, path = check(name, args.path)
        except FileNotFoundError:
            print("%s: no such file, so nothing was proved" % (args.path or SUBJECTS[name]["path"]))
            failed += 1
            continue
        if problems:
            failed += 1
            for problem in problems:
                print("  FAIL %s: %s" % (os.path.basename(path), problem))
        elif not args.quiet:
            print("  ok")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
