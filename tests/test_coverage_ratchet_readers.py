#!/usr/bin/env python3
"""The ratchet's readers and its refusals, driven directly.

Twenty-four repositories execute this file, so the gate holds it at 100: every
format it claims to read is read here from a real document, and every refusal it
can print is produced here rather than left to be discovered by a repository
that finds out the hard way.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tools import coverage_ratchet as ratchet  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")

JACOCO = """<report name="t">
  <counter type="INSTRUCTION" missed="10" covered="90"/>
  <counter type="BRANCH" missed="5" covered="5"/>
  <counter type="METHOD" missed="1" covered="9"/>
  <counter type="LINE" missed="20" covered="80"/>
</report>"""

LLVM = {"data": [{"totals": {
    "lines": {"covered": 8, "count": 10},
    "functions": {"covered": 3, "count": 4},
    "branches": {"covered": 1, "count": 2},
}}]}

ISTANBUL_TOTAL = {"total": {
    "statements": {"covered": 9, "total": 10},
    "branches": {"covered": 1, "total": 2},
    "functions": {"covered": 4, "total": 4},
    "lines": {"covered": 8, "total": 10},
}}

ISTANBUL_MAPS = {
    "src/a.js": {
        "statementMap": {"0": {"start": {"line": 1}}, "1": {"start": {"line": 2}}},
        "s": {"0": 1, "1": 0},
        "b": {"0": [1, 0]},
        "f": {"0": 1},
    },
    "src/b.js": {
        "statementMap": {"0": {"start": {"line": 1}}},
        "s": {"0": 1},
        "b": {},
        "f": {"0": 0},
    },
    "src/not-an-entry.js": "not a coverage entry",
}


def point(run_id, run_at="2027-01-01T00:00:00Z", **extra):
    doc = {"run_id": run_id, "run_at": run_at, "commit": "c" + run_id, "tree": "t",
           "scope": "coverage-gate", "source": "s"}
    doc.update(extra)
    return doc


class Readers(unittest.TestCase):
    def test_jacoco_from_text_reads_every_counter_and_lets_the_last_one_win(self):
        twice = JACOCO + JACOCO
        counts = ratchet.jacoco_text(twice)
        self.assertEqual(counts["statements"], (90, 100))
        self.assertEqual(counts["branches"], (5, 10))
        self.assertEqual(counts["functions"], (9, 10))
        self.assertEqual(counts["lines"], (80, 100))

    def test_jacoco_from_text_leaves_out_a_counter_the_report_does_not_carry(self):
        counts = ratchet.jacoco_text('<report><counter type="LINE" missed="0" covered="5"/></report>')
        self.assertEqual(counts, {"lines": (5, 5)})

    def test_llvm_cov_reads_the_summary_totals(self):
        counts = ratchet.llvm_cov(LLVM)
        self.assertEqual(counts["lines"], (8, 10))
        self.assertEqual(counts["functions"], (3, 4))
        self.assertEqual(counts["branches"], (1, 2))

    def test_llvm_cov_without_totals_reads_nothing(self):
        self.assertEqual(ratchet.llvm_cov({}), {})
        self.assertEqual(ratchet.llvm_cov({"data": []}), {})
        self.assertEqual(ratchet.llvm_cov(None), {})

    def test_istanbul_reads_the_total_block_when_it_has_one(self):
        counts = ratchet.istanbul(ISTANBUL_TOTAL)
        self.assertEqual(counts["statements"], (9, 10))
        self.assertEqual(counts["lines"], (8, 10))

    def test_istanbul_falls_back_to_the_per_file_maps(self):
        counts = ratchet.istanbul(ISTANBUL_MAPS)
        self.assertEqual(counts["statements"], (2, 3))
        self.assertEqual(counts["branches"], (1, 2))
        self.assertEqual(counts["functions"], (1, 2))
        self.assertEqual(counts["lines"], (2, 3))

    def test_istanbul_ignores_an_entry_that_is_not_a_file_record(self):
        counts = ratchet.istanbul_maps(ISTANBUL_MAPS)
        self.assertEqual(counts["statements"], (2, 3))

    def test_a_format_with_no_measures_reads_nothing(self):
        self.assertEqual(ratchet.istanbul_maps({"src/a.js": {"s": {}, "b": {}, "f": {}}}), {})

    def test_each_totals_reader_turns_counts_into_percentages(self):
        directory = tempfile.mkdtemp()
        jacoco = os.path.join(directory, "jacoco.xml")
        with open(jacoco, "w", encoding="utf-8") as handle:
            handle.write(JACOCO)
        llvm = os.path.join(directory, "llvm.json")
        with open(llvm, "w", encoding="utf-8") as handle:
            json.dump(LLVM, handle)
        istanbul = os.path.join(directory, "coverage.json")
        with open(istanbul, "w", encoding="utf-8") as handle:
            json.dump(ISTANBUL_TOTAL, handle)
        self.assertEqual(ratchet.totals_jacoco(jacoco)["statements"], 90.0)
        self.assertEqual(ratchet.totals_llvm_cov(llvm)["lines"], 80.0)
        self.assertEqual(ratchet.totals_istanbul(istanbul)["functions"], 100.0)
        self.assertEqual(ratchet.totals_lcov(os.path.join(FIXTURES, "lcov.info"))["lines"], 80.0)


class SkipReasons(unittest.TestCase):
    def test_a_point_with_no_scope_and_no_source_names_both(self):
        self.assertEqual(ratchet.why_skipped({"run_id": "1"}, {}),
                         "no scope and no source and no figures")

    def test_a_point_with_no_figures_says_so(self):
        entry = {"scope": "coverage-gate", "source": "s"}
        self.assertEqual(ratchet.why_skipped({}, entry), "no figures")

    def test_a_point_carrying_everything_has_nothing_to_explain(self):
        entry = {"scope": "coverage-gate", "source": "s", "lines": 100.0}
        self.assertEqual(ratchet.why_skipped({}, entry), "")

    def test_the_dropped_best_names_the_highest_figure_that_stopped_counting(self):
        skipped = [({"run_id": "1", "run_at": "2027-01-01T00:00:00Z"}, {"lines": 99.0}),
                   ({"run_id": "2", "run_at": "2027-01-02T00:00:00Z"}, {"lines": 100.0})]
        dropped = ratchet.dropped_bests(skipped, {})
        self.assertEqual([(m, v) for m, v, _p, _e in dropped], [("lines", 100.0)])

    def test_a_measure_with_no_skipped_figure_is_not_reported_as_dropped(self):
        self.assertEqual(ratchet.dropped_bests([({"run_id": "1"}, {})], {}), [])


class Tolerance(unittest.TestCase):
    def history(self, points):
        path = os.path.join(tempfile.mkdtemp(), "coverage-history.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": points}, handle)
        return path

    def test_two_points_at_one_source_give_the_widest_gap(self):
        path = self.history([point("1", lines=99.0), point("2", lines=100.0),
                             point("3", source="other", lines=50.0)])
        widest = ratchet.tolerance_sources(path, "coverage-gate", "coverage-gate")
        self.assertEqual(widest["lines"][0], 1.0)
        self.assertEqual(widest["lines"][1], "s")

    def test_one_point_at_a_source_allows_nothing(self):
        path = self.history([point("1", lines=99.0)])
        self.assertEqual(ratchet.tolerance_sources(path, "coverage-gate", "coverage-gate"), {})


class Refusals(unittest.TestCase):
    def history(self, points, name="coverage-history.json"):
        path = os.path.join(tempfile.mkdtemp(), name)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": points}, handle)
        return path

    def totals(self, document):
        path = os.path.join(tempfile.mkdtemp(), "totals.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(document, handle)
        return path

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = ratchet.main(argv)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def test_a_report_without_a_format_is_refused(self):
        code, _, err = self.run_main(["--report", "x.xml"])
        self.assertEqual(2, code)
        self.assertIn("--report needs --format", err)

    def test_a_totals_file_with_a_format_is_refused(self):
        code, _, err = self.run_main(["--totals", "x.json", "--format", "jacoco"])
        self.assertEqual(2, code)
        self.assertIn("do not name one", err)

    def test_a_totals_file_without_a_slice_is_refused(self):
        code, _, err = self.run_main(["--totals", "x.json"])
        self.assertEqual(2, code)
        self.assertIn("--totals needs --slice", err)

    def test_an_unreadable_history_is_refused(self):
        code, _, err = self.run_main(["--report", os.path.join(FIXTURES, "lcov.info"),
                                      "--format", "lcov", "--history", "/nonexistent/history.json"])
        self.assertEqual(2, code)
        self.assertIn("no readable history", err)

    def test_a_totals_file_carrying_no_measure_is_refused(self):
        totals = self.totals({"scope": "coverage-gate"})
        code, _, err = self.run_main(["--totals", totals, "--slice", "coverage-gate",
                                      "--history", self.history([])])
        self.assertEqual(2, code)
        self.assertIn("carried no measure", err)

    def test_a_totals_file_that_is_not_json_is_refused(self):
        path = os.path.join(tempfile.mkdtemp(), "totals.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{not json")
        code, _, err = self.run_main(["--totals", path, "--slice", "coverage-gate",
                                      "--history", self.history([])])
        self.assertEqual(2, code)
        self.assertIn("no usable totals", err)

    def test_a_report_that_cannot_be_read_is_refused(self):
        code, _, err = self.run_main(["--report", "/nonexistent/report.xml", "--format", "jacoco",
                                      "--history", self.history([])])
        self.assertEqual(2, code)
        self.assertIn("no usable report", err)

    def test_a_history_judged_in_another_scope_is_refused(self):
        history = self.history([point("1", scope="another-scope")])
        code, _, err = self.run_main(["--report", os.path.join(FIXTURES, "lcov.info"),
                                      "--format", "lcov", "--slice", "coverage-gate",
                                      "--scope", "coverage-gate", "--history", history])
        self.assertEqual(2, code)
        self.assertIn("is not a comparison", err)

    def test_totals_missing_a_measure_the_history_has_are_refused(self):
        history = self.history([point("1", lines=90.0, lines_total=10, branches=90.0,
                                      branches_total=10)])
        totals = self.totals({"lines": 90.0, "lines_total": 10, "scope": "coverage-gate"})
        code, _, err = self.run_main(["--totals", totals, "--slice", "coverage-gate",
                                      "--history", history])
        self.assertEqual(2, code)
        self.assertIn("which the history has", err)


if __name__ == "__main__":
    unittest.main()


class Edges(unittest.TestCase):
    """The corners each reader has to handle without inventing a figure."""

    def test_a_measure_with_no_total_has_no_percentage(self):
        self.assertEqual(ratchet.percentages({"lines": (0, 0)}), {})

    def test_a_jacoco_counter_of_an_unknown_type_is_left_out(self):
        counts = ratchet.jacoco_text('<report><counter type="CLASS" missed="1" covered="1"/>'
                                     '<counter type="LINE" missed="0" covered="5"/></report>')
        self.assertEqual(counts, {"lines": (5, 5)})

    def test_llvm_cov_skips_a_measure_with_no_count(self):
        document = {"data": [{"totals": {"lines": {"covered": 0, "count": 0},
                                         "functions": {"covered": 1, "count": 2}}}]}
        self.assertEqual(ratchet.llvm_cov(document), {"functions": (1, 2)})

    def test_istanbul_falls_back_when_the_total_block_carries_nothing_readable(self):
        document = {"total": {"lines": {"covered": 0, "total": 0}}}
        self.assertEqual(ratchet.istanbul(document), {})

    def test_istanbul_maps_ignores_a_statement_with_no_line(self):
        document = {"src/a.js": {"statementMap": {"0": {}}, "s": {"0": 1}, "b": {}, "f": {}}}
        self.assertEqual(ratchet.istanbul_maps(document), {"statements": (1, 1)})

    def test_lcov_refuses_a_second_record_before_the_first_closes(self):
        with self.assertRaises(ValueError):
            ratchet.lcov("SF:a\nSF:b\nend_of_record\n")

    def test_lcov_refuses_an_end_of_record_with_nothing_open(self):
        with self.assertRaises(ValueError) as raised:
            ratchet.lcov("end_of_record\n")
        self.assertIn("no record open", str(raised.exception))

    def test_lcov_leaves_out_a_measure_no_record_counts(self):
        counts = ratchet.lcov("SF:a\nDA:1,1\nLF:1\nLH:1\nBRF:0\nBRH:0\nend_of_record\n")
        self.assertNotIn("branches", counts)
        self.assertEqual(counts["lines"], (1, 1))

    def test_a_skipped_point_with_no_figures_is_not_a_dropped_best(self):
        self.assertEqual(ratchet.dropped_bests([({"run_id": "1"}, {"scope": "x"})], {}), [])

    def test_tolerance_ignores_a_point_with_no_source(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "coverage-history.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [{"run_id": "1", "run_at": "2027-01-01T00:00:00Z",
                                   "scope": "coverage-gate", "lines": 90.0},
                                  {"run_id": "2", "run_at": "2027-01-02T00:00:00Z",
                                   "scope": "coverage-gate", "lines": 95.0}]}, handle)
        self.assertEqual(ratchet.tolerance_sources(path, "coverage-gate", "coverage-gate"), {})

    def test_a_single_point_at_a_source_allows_nothing_for_that_measure(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "coverage-history.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [
                {"run_id": "1", "run_at": "2027-01-01T00:00:00Z", "scope": "coverage-gate",
                 "source": "s", "lines": 90.0},
                {"run_id": "2", "run_at": "2027-01-02T00:00:00Z", "scope": "coverage-gate",
                 "source": "s", "lines": 95.0},
                {"run_id": "3", "run_at": "2027-01-03T00:00:00Z", "scope": "coverage-gate",
                 "source": "s", "branches": 80.0},
            ]}, handle)
        widest = ratchet.tolerance_sources(path, "coverage-gate", "coverage-gate")
        self.assertIn("lines", widest)
        self.assertNotIn("branches", widest)

    def test_a_report_carrying_no_figures_is_refused(self):
        path = os.path.join(tempfile.mkdtemp(), "jacoco.xml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("<report name='t'></report>")
        history = os.path.join(tempfile.mkdtemp(), "coverage-history.json")
        with open(history, "w", encoding="utf-8") as handle:
            json.dump({"points": []}, handle)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ratchet.main(["--report", path, "--format", "jacoco", "--history", history])
        self.assertEqual(2, code)
        self.assertIn("the report carried no figures", err.getvalue())

    def test_a_history_that_stops_being_readable_is_refused_rather_than_crashing(self):
        history = os.path.join(tempfile.mkdtemp(), "coverage-history.json")
        with open(history, "w", encoding="utf-8") as handle:
            json.dump({"points": []}, handle)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ratchet, "floors", side_effect=ValueError("gone")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ratchet.main(["--report", os.path.join(FIXTURES, "lcov.info"),
                                 "--format", "lcov", "--history", history])
        self.assertEqual(2, code)
        self.assertIn("no readable history", err.getvalue())

    def test_running_it_as_a_script_exits_through_main(self):
        import runpy
        argv = ["coverage_ratchet.py", "--report", os.path.join(FIXTURES, "lcov.info"),
                "--format", "lcov", "--history", "/nonexistent/history.json"]
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            runpy.run_path(os.path.join(HERE, "..", "tools", "coverage_ratchet.py"),
                           run_name="__main__")
        self.assertEqual(2, raised.exception.code)


class RemainingEdges(unittest.TestCase):
    def test_the_parsed_jacoco_reader_skips_a_counter_of_an_unknown_type(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "jacoco.xml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write('<report><counter type="CLASS" missed="1" covered="1"/>'
                         '<counter type="LINE" missed="0" covered="5"/></report>')
        self.assertEqual(ratchet.jacoco(path), {"lines": (5, 5)})

    def test_lcov_with_no_line_counts_records_no_lines(self):
        counts = ratchet.lcov("SF:a\nFNF:1\nFNH:1\nend_of_record\n")
        self.assertEqual(counts, {"functions": (1, 1)})

    def test_a_skipped_figure_lower_than_the_best_one_is_not_the_dropped_best(self):
        skipped = [({"run_id": "1", "run_at": "2027-01-01T00:00:00Z"}, {"lines": 100.0}),
                   ({"run_id": "2", "run_at": "2027-01-02T00:00:00Z"}, {"lines": 90.0})]
        dropped = ratchet.dropped_bests(skipped, {})
        self.assertEqual([(m, v) for m, v, _p, _e in dropped], [("lines", 100.0)])

    def test_a_narrower_gap_at_a_second_source_does_not_replace_the_widest(self):
        directory = tempfile.mkdtemp()
        path = os.path.join(directory, "coverage-history.json")
        points = [{"run_id": "1", "run_at": "2027-01-01T00:00:00Z", "scope": "coverage-gate",
                   "source": "wide", "lines": 90.0},
                  {"run_id": "2", "run_at": "2027-01-02T00:00:00Z", "scope": "coverage-gate",
                   "source": "wide", "lines": 100.0},
                  {"run_id": "3", "run_at": "2027-01-03T00:00:00Z", "scope": "coverage-gate",
                   "source": "narrow", "lines": 99.0},
                  {"run_id": "4", "run_at": "2027-01-04T00:00:00Z", "scope": "coverage-gate",
                   "source": "narrow", "lines": 99.5}]
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": points}, handle)
        widest = ratchet.tolerance_sources(path, "coverage-gate", "coverage-gate")
        self.assertEqual(widest["lines"], (10.0, "wide", 90.0, 100.0))
