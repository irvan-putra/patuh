"""Fail only when a measure falls below the best this repository has recorded.

The coverage gate is a ratchet: the repository holds the best number it has already recorded, and
the bar only rises. It is not a threshold somebody picked.

Irvan, 31 December 2026: "with the incomplete coverage making failures too noisy, i am beginning to
think we should rachet them", and then "yeah yeah let's rachet them and let's see how many red we
will still have". That reverses the 27 December rule that the gate goes on at 100 and stays red
until it is covered: a check that is permanently red teaches everyone to ignore red. 100 stays a
goal on the coverage page and in the roadmap, not a failing gate.

This is patuh's copy, the one canonical file. A repository does not carry its own: it fetches this
at run time and installs it locally for local runs, so a change here reaches every repository the
next time it runs, and a change that would red a repository is checked against all of them here,
where the token and the network already are. Irvan, 1 January 2027: one canonical script,
installed, with the check where the network is.

The floor is the best each measure has ever recorded for a slice, and a run may sit inside the noise
the same code has already shown: two points at one source measured the same code, so the widest gap
between them is the measurement's own movement, not a regression. A measure with no same-source pair
gets no tolerance.

The floor never comes down quietly. A point that names no scope or no source is not comparable and
sets no floor, and when the figure it recorded was the best a measure had, the run prints that
figure, the run that recorded it and the day, so nobody has to read this file to learn that the bar
moved. Irvan, 1 January 2027: "treat the silent drop as the defect rather than the numbers".

Two ways in, because the repositories differ in where the figure comes from: --report reads a
coverage report in its own format, and --totals reads the file a repository's own gate wrote with
its --totals-json, which carries the scope it judged in. Both end in the same comparison.

Exit codes: 0 every measure at or above its floor, 1 a measure fell below it,
2 no usable report.
"""

import argparse
import json
import math
import os
import sys

import re
import xml.etree.ElementTree as ET

# Each format's own counter names, mapped onto the four measures a floor is kept for.
MEASURES = ("statements", "branches", "functions", "lines")

JACOCO = {"INSTRUCTION": "statements", "BRANCH": "branches", "METHOD": "functions", "LINE": "lines"}
LLVM = {"lines": "lines", "functions": "functions", "branches": "branches"}
ISTANBUL = {name: name for name in MEASURES}


# One reader per format, shared with the recorder. A report read two ways is two answers to one
# question, and this family of repositories has already paid for that once (pantau #19).

JACOCO = {"INSTRUCTION": "statements", "BRANCH": "branches", "METHOD": "functions", "LINE": "lines"}
LLVM = {"lines": "lines", "branches": "branches", "functions": "functions"}


def percentages(counts):
    """{measure: percentage} from {measure: (covered, total)}, at full precision."""
    out = {}
    for measure, pair in counts.items():
        covered, total = pair
        if total:
            out[measure] = 100.0 * covered / total
    return out


def resolution(total):
    """What one unit of a measure is worth, in percentage points.

    A tolerance is computed from counts, so it inherits their resolution: 0.41 points of a 1955-branch
    run is eight branches, and a hundredth of a point is a fifth of one. An allowance claiming that
    precision is not a measurement, so it is rounded up to the smallest step the counts can express.
    Irvan, 2 January 2027: "a tolerance computed from counts of 1955 branches cannot claim a hundredth
    of a percent of precision".
    """
    if not total or total <= 0:
        return None
    return 100.0 / float(total)


def rounded_up(value, step):
    """The smallest multiple of step at or above value. Rounding up only: an allowance never shrinks."""
    if not step or step <= 0:
        return value
    return math.ceil(value / step - 1e-9) * step


def jacoco_text(text):
    """A jacoco XML report, from its text: the report-level counters, last one wins."""
    out = {}
    for kind, name in JACOCO.items():
        found = re.findall(r'<counter type="%s" missed="(\d+)" covered="(\d+)"/>' % kind, text)
        if not found:
            continue
        missed, covered = int(found[-1][0]), int(found[-1][1])
        out[name] = (covered, missed + covered)
    return out


def jacoco(path):
    """A jacoco XML report, read through the parser rather than the text."""
    root = ET.parse(path).getroot()
    out = {}
    for counter in root.findall("counter"):
        name = JACOCO.get(counter.get("type"))
        if name:
            covered = int(counter.get("covered"))
            out[name] = (covered, int(counter.get("missed")) + covered)
    return out


def llvm_cov(document):
    """cargo llvm-cov --json --summary-only."""
    data = (document or {}).get("data") or []
    totals = (data[0] or {}).get("totals") if data else None
    if not totals:
        return {}
    out = {}
    for source, name in LLVM.items():
        block = totals.get(source) or {}
        covered, count = block.get("covered"), block.get("count")
        if isinstance(covered, int) and isinstance(count, int) and count:
            out[name] = (covered, count)
    return out


def istanbul(document):
    """istanbul, in either form: the summary's total block first, then the per-file maps."""
    total = (document or {}).get("total")
    if isinstance(total, dict):
        out = {}
        for name in MEASURES:
            block = total.get(name) or {}
            covered, count = block.get("covered"), block.get("total")
            if isinstance(covered, int) and isinstance(count, int) and count:
                out[name] = (covered, count)
        if out:
            return out
    return istanbul_maps(document)


def istanbul_maps(document):
    """istanbul's coverage-final.json: one entry per file carrying statementMap, s, b and f."""
    covered = dict.fromkeys(MEASURES, 0)
    totals = dict.fromkeys(MEASURES, 0)
    seen_line = {}
    for path, entry in (document or {}).items():
        if not isinstance(entry, dict):
            continue
        for hit in (entry.get("s") or {}).values():
            totals["statements"] += 1
            covered["statements"] += 1 if hit else 0
        for hits in (entry.get("b") or {}).values():
            for hit in hits or []:
                totals["branches"] += 1
                covered["branches"] += 1 if hit else 0
        for hit in (entry.get("f") or {}).values():
            totals["functions"] += 1
            covered["functions"] += 1 if hit else 0
        for statement_id, hit in (entry.get("s") or {}).items():
            loc = ((entry.get("statementMap") or {}).get(statement_id) or {}).get("start") or {}
            number = loc.get("line")
            if isinstance(number, int):
                key = (path, number)
                seen_line[key] = seen_line.get(key, False) or bool(hit)
    if seen_line:
        covered["lines"] = sum(1 for value in seen_line.values() if value)
        totals["lines"] = len(seen_line)
    return {name: (covered[name], totals[name]) for name in MEASURES if totals[name]}


def load_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


LCOV = {"lines": ("LH", "LF"), "branches": ("BRH", "BRF"), "functions": ("FNH", "FNF")}


def lcov(text):
    """An lcov tracefile, summed over its records.

    A record that starts and never reaches end_of_record is an unreadable file, not a small
    measurement, and so is a file with no records at all: both raise rather than report zero,
    because a zero here would be a figure the ratchet would hold a repository to. lcov carries no
    statement counter of its own, and the recorder names lines as statements for this format, so
    the two agree about what the point says.
    """
    records = []
    current = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("SF:"):
            if current is not None:
                raise ValueError("record %s never reached end_of_record" % current.get("SF"))
            current = {"SF": line[3:]}
        elif line == "end_of_record":
            if current is None:
                raise ValueError("end_of_record with no record open")
            records.append(current)
            current = None
        elif current is not None and ":" in line:
            key, value = line.split(":", 1)
            if value.isdigit():
                current[key] = int(value)
    if current is not None:
        raise ValueError("record %s never reached end_of_record" % current.get("SF"))
    if not records:
        raise ValueError("no records")
    out = {}
    for name, (hit_key, found_key) in LCOV.items():
        hit = sum(record.get(hit_key, 0) for record in records)
        found = sum(record.get(found_key, 0) for record in records)
        if found:
            out[name] = (hit, found)
    if "lines" in out:
        out.setdefault("statements", out["lines"])
    return out


def totals_lcov(path):
    with open(path, encoding="utf-8") as handle:
        return percentages(lcov(handle.read()))


def totals_jacoco(path):
    """The figures this run is judged on, read by the one jacoco reader in this file."""
    return percentages(jacoco(path))


def totals_llvm_cov(path):
    return percentages(llvm_cov(load_json(path)))


def totals_istanbul(path):
    return percentages(istanbul(load_json(path)))


LOADERS = {"jacoco": totals_jacoco, "lcov": totals_lcov, "llvm-cov": totals_llvm_cov,
           "istanbul": totals_istanbul}

# The same readers, returning the counts rather than the percentages: the ratchet needs the count
# behind each figure to know what one unit of it is worth.
COUNTERS = {
    "jacoco": lambda path: jacoco(path),
    "lcov": lambda path: lcov(open(path, encoding="utf-8").read()),
    "llvm-cov": lambda path: llvm_cov(load_json(path)),
    "istanbul": lambda path: istanbul(load_json(path)),
}


def counts_totals(counts):
    """{measure: total} from a reader's {measure: (covered, total)}."""
    return {measure: pair[1] for measure, pair in counts.items() if pair and pair[1]}

def load_totals(path):
    """(figures, scope): the measures a gate wrote with its --totals-json, and the scope it judged
    them in. A totals file with no scope came from a gate older than the scope name; the points that
    gate recorded were written under "coverage-gate", so that is the scope they belong to."""
    document = load_json(path)
    figures = {m: float(document[m]) for m in MEASURES if isinstance(document.get(m), (int, float))}
    return figures, document.get("scope") or "coverage-gate"


def slice_entries(document, slice_name):
    """Every entry of one slice, with the scope it was recorded in (None if it predates scopes)."""
    entries = []
    for point in document.get("points", []):
        # A point that carries slices keeps its own figures for the whole repository, not for
        # any one slice: holding the jacoco slice to the combined total would fail every run.
        slices = point.get("slices") or []
        matching = [entry for entry in slices if entry.get("slice") == slice_name]
        candidates = matching if matching else ([point] if not slices else [])
        for entry in candidates:
            entries.append((point, entry))
    return entries


def comparable(entries, scope):
    """(usable, other_scopes): the entries this run may be judged against, and the named scopes of
    those it may not.

    A point with no scope is not a refusal. A single-slice repository has one scope, so a point
    recorded before scopes existed belongs to it - refusing it would wipe a floor that was honestly
    recorded and hand the repository a red for having a history. The refusal is for the case the
    guard exists for: a floor recorded in one scope read against a verdict computed in another,
    which is a comparison of two measurements.
    """
    usable, skipped, others = [], [], set()
    for point, entry in entries:
        named = entry.get("scope") or point.get("scope")
        source = entry.get("source") or point.get("source")
        if named and named != scope:
            others.add(named)
        elif not named or not source:
            skipped.append((point, entry))
        elif not any(isinstance(entry.get(m), (int, float)) for m in MEASURES):
            # A slice that recorded no figures is a record of nothing: it cannot set a floor, and a
            # reader has to be told, or the first real point looks like a sudden rise (pantau, 1
            # January 2027 - the webui slice was written as four Nones for weeks).
            skipped.append((point, entry))
        else:
            usable.append((point, entry))
    return usable, skipped, others


def skipped_note(skipped, slice_name):
    """The lines that say which points were left out, and why. A skip that says nothing is the same
    fault as a comparison that says nothing."""
    if not skipped:
        return []
    lines = ["coverage ratchet: %d point(s) of %s name no scope or no source, so they are not "
             "comparable and set no floor:" % (len(skipped), slice_name)]
    for point, entry in skipped[-5:]:
        why = []
        if not (entry.get("scope") or point.get("scope")):
            why.append("no scope")
        if not (entry.get("source") or point.get("source")):
            why.append("no source")
        if not any(isinstance(entry.get(m), (int, float)) for m in MEASURES):
            why.append("no figures")
        lines.append("  run %s %s: %s"
                     % (point.get("run_id"), (point.get("run_at") or "")[:10], " and ".join(why)))
    return lines


def why_skipped(point, entry):
    """Why a point is not comparable, in the words the run prints."""
    why = []
    if not (entry.get("scope") or point.get("scope")):
        why.append("no scope")
    if not (entry.get("source") or point.get("source")):
        why.append("no source")
    if not any(isinstance(entry.get(m), (int, float)) for m in MEASURES):
        why.append("no figures")
    return " and ".join(why)


def dropped_bests(skipped, best):
    """The best figure each measure lost because the point that recorded it is not comparable.

    A floor that comes down because a rule changed which points count is still a floor coming down,
    and the design says it cannot happen quietly. So the run names the figure it no longer holds
    itself to, the run that recorded it, the day, and why it was dropped. Returns one
    (measure, value, point) per measure whose dropped best is above the floor that is left.
    """
    dropped = []
    for measure in MEASURES:
        found = None
        for point, entry in skipped:
            value = entry.get(measure)
            if not isinstance(value, (int, float)):
                continue
            if found is None or value > found[0]:
                found = (float(value), point, entry)
        if found is None:
            continue
        floor = best.get(measure)
        if floor is not None and floor >= found[0]:
            continue
        dropped.append((measure, found[0], found[1], found[2]))
    return dropped


def floors(history, slice_name, scope=None):
    """The best each measure has ever recorded for this slice, in this run's scope."""
    with open(history, encoding="utf-8") as handle:
        document = json.load(handle)
    entries, _skipped, _others = comparable(slice_entries(document, slice_name),
                                           scope or "coverage-gate")
    best = {}
    for _point, entry in entries:
        for measure in MEASURES:
            value = entry.get(measure)
            if isinstance(value, (int, float)) and (measure not in best or value > best[measure]):
                best[measure] = float(value)
    return best


def tolerance_sources(history, slice_name, scope=None):
    """Where each tolerance came from: the widest same-source gap, and the two figures that made it.

    The number is not picked. Two points recorded at the same tree measured the same code, so
    whatever separates them is the measurement's own noise, and the widest such gap is how far a
    run may sit below its floor with nothing having regressed. A measure with no same-source pair
    in the history gets no entry at all, so nothing is excused on a guess.

    The pair travels with the figure so the run can print it: a tolerance nobody can audit is the
    same disease in a quieter form.
    """
    with open(history, encoding="utf-8") as handle:
        document = json.load(handle)
    entries, _skipped, _others = comparable(slice_entries(document, slice_name),
                                           scope or "coverage-gate")
    at_source = {}
    for point, entry in entries:
        # Every entry here came through comparable(), which is the one place that decides what is
        # comparable and puts anything without a source in skipped. A second guard here would be a
        # second rule for the same fact, and it could never fire (main, 2 January 2027).
        source = entry.get("source") or point.get("source")
        for measure in MEASURES:
            value = entry.get(measure)
            if isinstance(value, (int, float)):
                at_source.setdefault(source, {}).setdefault(measure, []).append(float(value))
    widest = {}
    for source, measures in at_source.items():
        for measure, values in measures.items():
            if len(values) < 2:
                continue
            low, high = min(values), max(values)
            gap = high - low
            if measure not in widest or gap > widest[measure][0]:
                widest[measure] = (gap, source, low, high)
    return widest


def tolerances(history, slice_name):
    """How far each measure may sit below its floor: the widest gap between two points at one tree."""
    return {measure: found[0] for measure, found in tolerance_sources(history, slice_name).items()}


def judge(current, best, noise, totals=None):
    """One line per measure: the figure, its floor, and what the measurement's own noise allows.

    The floor only rises. A run above it raises it through the history, and a run below it that
    is inside the noise passes without lowering anything. A run further below than the noise can
    explain fails, and the line says by how much.

    The allowance is the noise rounded up to one unit of the thing counted, and the line says so:
    a tolerance read from 1955 branches is worth whole branches, not fractions of one.
    """
    rows = []
    short = []
    for measure in MEASURES:
        if measure not in current:
            continue
        shown = round(current[measure], 2)
        floor = best.get(measure)
        if floor is None:
            rows.append((measure, shown, None, "no floor recorded yet"))
            continue
        floor_shown = round(floor, 2)
        measured = noise.get(measure, 0.0)
        total = (totals or {}).get(measure)
        step = resolution(total)
        allowed = round(rounded_up(measured, step), 2)
        rounded = "%.2f measured, rounded up to one of %d" % (round(measured, 2), total) \
            if step and allowed > round(measured, 2) else ""
        shortfall = round(floor_shown - shown, 2)
        if shortfall <= 0:
            state = "at or above"
        elif shortfall <= allowed:
            state = ("within the noise of it (%.2f allowed: %s)" % (allowed, rounded) if rounded
                     else "within the noise of it (%.2f allowed)" % allowed)
        else:
            state = ("BELOW by %.2f (%.2f allowed: %s)" % (shortfall, allowed, rounded) if rounded
                     else "BELOW by %.2f (noise %.2f)" % (shortfall, allowed))
            short.append((measure, shown, floor_shown))
        rows.append((measure, shown, floor_shown, state))
    return rows, short


def unreadable(what):
    """Say a measurement could not be read, in a form the queue can classify.

    Exit 2 is the ratchet's own "no usable report" state, and the queue reads annotation titles
    rather than log lines. Without a title, a run that failed to measure is filed beside a run
    whose figure genuinely fell, which is the one thing the queue must never do (main, 2 Jan 2027).
    """
    print("coverage ratchet: " + what, file=sys.stderr)
    if os.environ.get("GITHUB_ACTIONS"):
        print("::error title=coverage ratchet NO USABLE REPORT::" + what)
    return 2


def main(argv=None):
    ap = argparse.ArgumentParser(description="fail only below the best this repository recorded")
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--report", help="a coverage report in the format --format names")
    source.add_argument("--totals", help="the file a repository's own gate wrote with --totals-json")
    ap.add_argument("--format", choices=sorted(LOADERS))
    ap.add_argument("--history", default="coverage-history.json")
    ap.add_argument("--slice", default=None, help="the slice these figures belong to (default: the format)")
    ap.add_argument("--scope", default="coverage-gate", help="the scope the figures were judged in")
    ap.add_argument("--marker", default=None,
                    help="write this file when the gate passed; a step after this one fails "
                         "the job when it is missing, so a skipped gate cannot look green")
    args = ap.parse_args(argv)
    if args.report and not args.format:
        ap.error("--report needs --format")
    if args.totals and args.format:
        ap.error("--totals carries its own format; do not name one")
    if args.totals and not args.slice:
        ap.error("--totals needs --slice: a totals file does not name the slice it measured")

    if args.totals:
        try:
            current, scope = load_totals(args.totals)
        except (OSError, ValueError) as exc:
            return unreadable("no usable totals (%s)" % exc)
        if not current:
            return unreadable("the totals carried no measure")
        with open(args.totals, encoding="utf-8") as handle:
            document = json.load(handle)
        totals = {m: document.get("%s_total" % m) for m in MEASURES
                  if isinstance(document.get("%s_total" % m), int)}
        slice_name = args.slice or "totals"
    else:
        try:
            counts = COUNTERS[args.format](args.report)
            current = percentages(counts)
            totals = counts_totals(counts)
        except (OSError, ValueError, ET.ParseError) as exc:
            return unreadable("no usable report (%s)" % exc)
        if not current:
            return unreadable("the report carried no figures")
        totals = counts_totals(counts)
        slice_name = args.slice or args.format
        scope = args.scope
    # The scope of a figure here is the measurement the gate judges: the report a job parsed, held
    # to the floor that slice has recorded. The slice name already separates the languages, so the
    # scope name is the one the points are recorded under, which is what the repository's own tests
    # and history use. A totals file names its own scope, and that one wins.
    try:
        with open(args.history, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError) as exc:
        return unreadable("no readable history (%s), so nothing can be held" % exc)
    entries, skipped, other_scopes = comparable(slice_entries(document, slice_name), scope)
    if other_scopes:
        print("coverage ratchet: this history records %s in scope %s and this run was judged in "
              "scope %s - a floor and a verdict from two scopes is not a comparison"
              % (slice_name, ", ".join(sorted(other_scopes)), scope), file=sys.stderr)
        return 2
    try:
        best = floors(args.history, slice_name, scope)
        sources = tolerance_sources(args.history, slice_name, scope)
    except (OSError, ValueError) as exc:
        return unreadable("no readable history (%s), so nothing can be held" % exc)
    if not entries and skipped:
        # A history with points and no comparable one is not a pass: nothing is held, so nothing
        # can be defended, and a green run here would be a guarantee that quietly is not there.
        # The state names itself and clears the moment one point carries a source.
        print("coverage ratchet: NOT MEASURED - %s has %d point(s) recorded and not one is "
              "comparable, so no floor is held and the figures below are not being defended"
              % (slice_name, len(entries) + len(skipped)))
        for line in skipped_note(skipped, slice_name):
            print(line)
        for measure, value, point, entry in dropped_bests(skipped, best):
            print("coverage ratchet: %s is not held to %.2f, the best it has ever recorded - run "
                  "%s on %s names %s, so it sets no floor; no floor is left for it"
                  % (measure, value, point.get("run_id"),
                     (point.get("run_at") or "a day it did not record")[:10],
                     why_skipped(point, entry)))
        print("coverage ratchet: this is not a pass. It clears when a point names its source.")
        if os.environ.get("GITHUB_ACTIONS"):
            # The queue reads this line, not the log: an annotation with its own title is a
            # summary the collector can classify without fetching an artifact or grepping a step.
            print("::error title=coverage ratchet NOT MEASURED::no floor is held for %s: %d point(s) "
                  "recorded and not one is comparable" % (slice_name, len(entries) + len(skipped)))
        if args.marker:
            # The same file the passing path writes, carrying the other state, so a reader can
            # tell a run that held nothing from a run that was never made: the collector reads
            # this file, not the log, and absent means the step did not run.
            with open(args.marker, "w", encoding="utf-8") as handle:
                handle.write("coverage ratchet NOT MEASURED for %s: no floor is held\n" % slice_name)
        return 3
    if args.totals:
        missing = [m for m in best if m not in current]
        if missing:
            return unreadable("the totals carry no %s, which the history has, so this is not the "
                              "measurement the floor was recorded for" % ", ".join(missing))
    for line in skipped_note(skipped, slice_name):
        print(line)
    for measure, value, point, entry in dropped_bests(skipped, best):
        floor = best.get(measure)
        left = ("the floor is %.2f without it" % floor if floor is not None
                else "no floor is left for it")
        print("coverage ratchet: %s is not held to %.2f, the best it has ever recorded - run %s on "
              "%s names %s, so it sets no floor; %s"
              % (measure, value, point.get("run_id"),
                 (point.get("run_at") or "a day it did not record")[:10],
                 why_skipped(point, entry), left))

    print("coverage ratchet: %s, held to the best this slice has recorded" % slice_name)
    noise = {measure: found[0] for measure, found in sources.items()}
    print("coverage ratchet: noise, read from two points recorded at one source:")
    for measure in MEASURES:
        if measure in sources:
            gap, tree, low, high = sources[measure]
            step = resolution(totals.get(measure))
            worth = ("   one of %d is %.2f" % (totals[measure], step)) if step else ""
            print("  %-11s %5.2f  source %s  %.2f and %.2f%s"
                  % (measure, round(gap, 2), tree, low, high, worth))
        else:
            print("  %-11s  0.00  no same-source pair, so nothing is allowed" % measure)
    print()
    rows, short = judge(current, best, noise, totals)
    for measure, shown, floor_shown, state in rows:
        if floor_shown is None:
            print("  %-11s %6.2f%%   %s" % (measure, shown, state))
        else:
            print("  %-11s %6.2f%%   floor %6.2f%%   %s" % (measure, shown, floor_shown, state))
    print()
    if short:
        print("coverage ratchet: FAILED - %d of %d measures fell below the best this repository "
              "has recorded by more than the measurement's own noise"
              % (len(short), len(current)))
        if os.environ.get("GITHUB_ACTIONS"):
            # The queue reads the title, not the log: a real drop belongs beside the coverage-gate
            # reds, which is not where "no usable report" belongs.
            print("::error title=coverage ratchet BELOW FLOOR::%d of %d measures fell below the "
                  "best this repository has recorded" % (len(short), len(current)))
        return 1
    print("coverage ratchet: no measure fell below its floor by more than the measurement's own "
          "noise")
    # Written only on the passing path, so the step that reads it can tell a gate that passed
    # from a gate that never ran: a skipped step writes nothing, and a failed one returns before
    # this line. The carried copies in the repositories had this flag and the canonical file did
    # not, which is how tangkai and bidik red on it the first time they fetched this file.
    if args.marker:
        with open(args.marker, "w", encoding="utf-8") as handle:
            handle.write("coverage ratchet passed for %s\n" % slice_name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
