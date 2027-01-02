"""The ratchet's own tests: it holds a slice to its recorded best, and to nothing else."""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tools import coverage_ratchet as ratchet

JACOCO = """<report name="t">
  <counter type="INSTRUCTION" missed="{miss}" covered="{cov}"/>
  <counter type="BRANCH" missed="0" covered="10"/>
  <counter type="METHOD" missed="0" covered="5"/>
  <counter type="LINE" missed="0" covered="20"/>
</report>"""


class Ratchet(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.history = os.path.join(self.dir, "history.json")
        with open(self.history, "w", encoding="utf-8") as handle:
            json.dump({"points": [
                {"run_id": "1", "scope": "coverage-gate", "source": "s1", "slices": [
                    {"slice": "jacoco", "statements": 44.0, "branches": 38.0, "functions": 44.0, "lines": 41.0},
                ], "statements": 62.0, "branches": 53.0, "functions": 72.0, "lines": 78.0},
                {"run_id": "2", "scope": "coverage-gate", "source": "s2", "slices": [
                    {"slice": "jacoco", "statements": 50.0, "branches": 38.0, "functions": 44.0, "lines": 41.0},
                ], "statements": 62.0, "branches": 53.0, "functions": 72.0, "lines": 78.0},
            ]}, handle)

    def report(self, cov, miss):
        path = os.path.join(self.dir, "jacoco.xml")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(JACOCO.format(cov=cov, miss=miss))
        return path

    def test_at_the_floor_passes(self):
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(5000, 5000),
                                       "--history", self.history, "--slice", "jacoco"]), 0)

    def test_below_the_floor_fails(self):
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(4000, 6000),
                                       "--history", self.history, "--slice", "jacoco"]), 1)

    def test_a_fallen_floor_says_so_in_a_title_the_queue_can_classify(self):
        """A real drop is the code changing, and the queue files it beside the coverage-gate reds.
        The title is what tells the queue that, rather than a log line somebody would have to grep
        (main, 2 January 2027)."""
        captured = io.StringIO()
        os.environ["GITHUB_ACTIONS"] = "true"
        try:
            with contextlib.redirect_stdout(captured):
                code = ratchet.main(["--format", "jacoco", "--report", self.report(4000, 6000),
                                     "--history", self.history, "--slice", "jacoco"])
        finally:
            del os.environ["GITHUB_ACTIONS"]
        self.assertEqual(1, code)
        self.assertIn("::error title=coverage ratchet BELOW FLOOR::", captured.getvalue())
        self.assertIn("fell below the best this repository has recorded", captured.getvalue())

    def test_a_report_it_cannot_read_says_that_instead_of_claiming_a_drop(self):
        """Exit 2 is the measurement failing, not a figure that fell. The queue has to be able to
        tell those apart, and it reads the title rather than the log."""
        captured = io.StringIO()
        said = io.StringIO()
        os.environ["GITHUB_ACTIONS"] = "true"
        try:
            with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(said):
                code = ratchet.main(["--format", "jacoco",
                                     "--report", os.path.join(self.dir, "absent.xml"),
                                     "--history", self.history, "--slice", "jacoco"])
        finally:
            del os.environ["GITHUB_ACTIONS"]
        self.assertEqual(2, code)
        self.assertIn("::error title=coverage ratchet NO USABLE REPORT::", captured.getvalue())
        self.assertIn("no usable report", captured.getvalue())
        self.assertIn("no usable report", said.getvalue())

    def test_the_floor_is_the_best_ever_recorded_not_the_last(self):
        # 44.0 then 50.0: the last is higher, the best is 50.0, and 46.0 is below it.
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(4600, 5400),
                                       "--history", self.history, "--slice", "jacoco"]), 1)

    def test_a_slice_is_held_to_its_own_figures_and_not_the_combined_total(self):
        # The combined total is 62.0 statements; the jacoco slice's own best is 50.0.
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(5200, 4800),
                                       "--history", self.history, "--slice", "jacoco"]), 0)

    def test_a_difference_too_small_to_print_is_not_a_loss(self):
        """The report's percentage is a full-precision float; the page records and prints two
        decimals. 44.7685 against a floor of 44.77 prints as a tie on both sides, so it is not a
        loss - a line saying BELOW while printing the same figure twice is unreadable (main,
        1 January 2027)."""
        history = os.path.join(self.dir, "near.json")
        with open(history, "w", encoding="utf-8") as handle:
            json.dump({"points": [{"run_id": "1", "scope": "coverage-gate", "source": "s1",
                                   "slices": [
                {"slice": "jacoco", "statements": 44.77, "branches": 38.0,
                 "functions": 44.0, "lines": 41.0}]}]}, handle)
        # 447685 of 1000000 instructions is 44.7685%: below 44.77, but prints as 44.77.
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(447685, 552315),
                                       "--history", history, "--slice", "jacoco"]), 0)

    def test_a_drop_the_page_can_show_still_fails(self):
        """44.76 against a floor of 44.77 differs in the printed digits, so it is a loss."""
        history = os.path.join(self.dir, "near.json")
        with open(history, "w", encoding="utf-8") as handle:
            json.dump({"points": [{"run_id": "1", "scope": "coverage-gate", "source": "s1",
                                   "slices": [
                {"slice": "jacoco", "statements": 44.77, "branches": 38.0,
                 "functions": 44.0, "lines": 41.0}]}]}, handle)
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(447600, 552400),
                                       "--history", history, "--slice", "jacoco"]), 1)

    def test_a_point_that_names_no_scope_or_source_sets_no_floor_and_says_so(self):
        """A point missing its scope or the source it measured cannot be shown to be the same
        measurement of the same code, so it is not comparable and sets no floor."""
        path = os.path.join(self.dir, "old.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [{"run_id": "1", "slices": [
                {"slice": "jacoco", "statements": 95.0, "branches": 100.0, "functions": 100.0,
                 "lines": 100.0}]}]}, handle)
        code = ratchet.main(["--format", "jacoco", "--slice", "jacoco",
                             "--report", self.report(90, 10), "--history", path])
        # Not a pass: the history has a point and not one of them is comparable, so nothing is
        # held and the step says so rather than reading green.
        self.assertEqual(3, code)

    def test_a_not_measured_run_writes_the_marker_with_its_own_state(self):
        """The marker is how a run that held nothing is told apart from a run that passed and
        from a run that never happened: present and passed, present and not measured, or absent."""
        path = os.path.join(self.dir, "nm.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [{"run_id": "1", "slices": [
                {"slice": "jacoco", "statements": 95.0, "branches": 100.0, "functions": 100.0,
                 "lines": 100.0}]}]}, handle)
        marker = os.path.join(self.dir, "marker.txt")
        code = ratchet.main(["--format", "jacoco", "--slice", "jacoco",
                             "--report", self.report(90, 10), "--history", path,
                             "--marker", marker])
        self.assertEqual(3, code)
        with open(marker, encoding="utf-8") as handle:
            written = handle.read()
        self.assertIn("NOT MEASURED", written)
        self.assertIn("no floor is held", written)

    def test_a_not_measured_run_emits_an_annotation_the_queue_can_classify(self):
        """In Actions the run also prints an error annotation with its own title, so the queue
        reads a summary line rather than fetching an artifact or grepping a log."""
        path = os.path.join(self.dir, "ann.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [{"run_id": "1", "slices": [
                {"slice": "jacoco", "statements": 95.0, "branches": 100.0, "functions": 100.0,
                 "lines": 100.0}]}]}, handle)
        captured = io.StringIO()
        os.environ["GITHUB_ACTIONS"] = "true"
        try:
            with contextlib.redirect_stdout(captured):
                code = ratchet.main(["--format", "jacoco", "--slice", "jacoco",
                                     "--report", self.report(90, 10), "--history", path])
        finally:
            del os.environ["GITHUB_ACTIONS"]
        self.assertEqual(3, code)
        self.assertIn("::error title=coverage ratchet NOT MEASURED::", captured.getvalue())
        self.assertIn("no floor is held for jacoco", captured.getvalue())

    def test_a_best_figure_that_stops_counting_is_named_with_the_run_that_recorded_it(self):
        """A floor that comes down because a rule changed which points count is still a floor
        coming down: the run names the figure it dropped, the run that recorded it, the day and
        why, so nobody has to read the script to learn that the bar moved."""
        path = os.path.join(self.dir, "dropped.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [
                {"run_id": "52501710052", "run_at": "2026-11-30T09:12:00Z", "slices": [
                    {"slice": "jacoco", "statements": 95.0, "branches": 100.0, "functions": 100.0,
                     "lines": 100.0}]},
                {"run_id": "2", "scope": "coverage-gate", "source": "s1", "slices": [
                    {"slice": "jacoco", "statements": 90.0, "branches": 100.0, "functions": 100.0,
                     "lines": 100.0}]},
            ]}, handle)
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            code = ratchet.main(["--format", "jacoco", "--slice", "jacoco",
                                 "--report", self.report(90, 10), "--history", path])
        self.assertEqual(0, code)
        said = captured.getvalue()
        self.assertIn("statements is not held to 95.00, the best it has ever recorded", said)
        self.assertIn("run 52501710052", said)
        self.assertIn("2026-11-30", said)
        self.assertIn("no source", said)
        self.assertIn("the floor is 90.00 without it", said)

    def test_a_dropped_figure_below_the_floor_is_not_announced(self):
        """Only a figure that was actually the best is a floor coming down: an incomparable point
        that recorded less than the floor changed nothing, and the run does not cry wolf."""
        path = os.path.join(self.dir, "low.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [
                {"run_id": "1", "slices": [
                    {"slice": "jacoco", "statements": 80.0, "branches": 100.0, "functions": 100.0,
                     "lines": 100.0}]},
                {"run_id": "2", "scope": "coverage-gate", "source": "s1", "slices": [
                    {"slice": "jacoco", "statements": 90.0, "branches": 100.0, "functions": 100.0,
                     "lines": 100.0}]},
            ]}, handle)
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            code = ratchet.main(["--format", "jacoco", "--slice", "jacoco",
                                 "--report", self.report(90, 10), "--history", path])
        self.assertEqual(0, code)
        self.assertNotIn("is not held to", captured.getvalue())

    def test_two_named_scopes_are_refused_rather_than_compared(self):
        """A floor recorded in one scope and a verdict computed in another is not a comparison."""
        path = os.path.join(self.dir, "other.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [{"run_id": "1", "scope": "other-gate", "source": "s1",
                                   "slices": [
                {"slice": "jacoco", "statements": 90.0, "branches": 90.0, "functions": 90.0,
                 "lines": 90.0}]}]}, handle)
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            code = ratchet.main(["--format", "jacoco", "--slice", "jacoco",
                                 "--report", self.report(90, 10), "--history", path])
        self.assertEqual(2, code)
        self.assertIn("two scopes is not a comparison", captured.getvalue())

    def test_a_slice_that_recorded_no_figures_sets_no_floor_and_says_so(self):
        """A slice written as four Nones is a record of nothing: it cannot set a floor, and the run
        has to name it or the first real point looks like a sudden rise."""
        path = os.path.join(self.dir, "none.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"points": [{"run_id": "1", "scope": "coverage-gate", "source": "s1",
                                   "slices": [
                {"slice": "jacoco", "scope": "coverage-gate", "source": "s1",
                 "statements": None, "branches": None, "functions": None, "lines": None}]}]}, handle)
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            code = ratchet.main(["--format", "jacoco", "--slice", "jacoco",
                                 "--report", self.report(90, 10), "--history", path])
        self.assertEqual(3, code)
        self.assertIn("not comparable and set no floor", captured.getvalue())
        self.assertIn("no figures", captured.getvalue())
        self.assertIn("NOT MEASURED", captured.getvalue())

    def test_a_missing_report_is_not_a_pass(self):
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", os.path.join(self.dir, "no.xml"),
                                       "--history", self.history]), 2)

    def test_a_slice_with_no_history_records_nothing_and_passes(self):
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(1000, 9000),
                                       "--history", self.history, "--slice", "never-measured"]), 0)

    def test_a_passing_gate_writes_the_marker_its_next_step_reads(self):
        """A skipped step writes nothing, so the marker is how a gate that never ran is caught.

        tangkai and bidik check this file after the gate and fail the job when it is missing. The
        carried copies took --marker and the canonical file did not, which is how both red on
        "unrecognized arguments: --marker" the first time they fetched it (2027-01-02).
        """
        marker = os.path.join(self.dir, "coverage-ratchet.ok")
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(5000, 5000),
                                       "--history", self.history, "--slice", "jacoco",
                                       "--marker", marker]), 0)
        self.assertTrue(os.path.isfile(marker), "a passing gate writes the marker")
        self.assertIn("jacoco", open(marker, encoding="utf-8").read())

    def test_a_gate_below_its_floor_writes_no_marker(self):
        marker = os.path.join(self.dir, "coverage-ratchet.ok")
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", self.report(4000, 6000),
                                       "--history", self.history, "--slice", "jacoco",
                                       "--marker", marker]), 1)
        self.assertFalse(os.path.exists(marker), "a red gate must not leave a marker behind")

    def test_a_gate_that_judged_nothing_writes_no_marker(self):
        marker = os.path.join(self.dir, "coverage-ratchet.ok")
        self.assertEqual(ratchet.main(["--format", "jacoco", "--report", os.path.join(self.dir, "no.xml"),
                                       "--history", self.history, "--marker", marker]), 2)
        self.assertFalse(os.path.exists(marker), "nothing judged is not a pass, so no marker")


sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tools import coverage_ratchet as ratchet  # noqa: E402


class Noise(unittest.TestCase):
    """The floor is the best ever recorded; the noise is how far the figure moves by itself."""

    def history(self, points):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"points": points}, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_the_tolerance_is_the_widest_gap_between_two_points_at_one_tree(self):
        history = self.history([
            {"run_id": "1", "tree": "t1", "scope": "coverage-gate",
             "statements": 87.46, "branches": 72.73, "functions": 86.61, "lines": 87.46},
            {"run_id": "2", "tree": "t1", "scope": "coverage-gate",
             "statements": 87.56, "branches": 72.99, "functions": 86.61, "lines": 87.56},
            {"run_id": "3", "tree": "t2", "scope": "coverage-gate",
             "statements": 80.00, "branches": 60.00, "functions": 86.61, "lines": 80.00},
        ])
        noise = ratchet.tolerances(history, "total")
        self.assertAlmostEqual(noise["statements"], 0.10, places=6)
        self.assertAlmostEqual(noise["branches"], 0.26, places=6)
        # A measure that reads the same at both points has no gap to allow.
        self.assertAlmostEqual(noise["functions"], 0.00, places=6)

    def test_a_measure_with_no_same_tree_pair_has_no_tolerance(self):
        history = self.history([
            {"run_id": "1", "tree": "t1", "scope": "coverage-gate",
             "statements": 90.0, "branches": 90.0, "functions": 90.0, "lines": 90.0},
            {"run_id": "2", "tree": "t2", "scope": "coverage-gate",
             "statements": 80.0, "branches": 80.0, "functions": 80.0, "lines": 80.0},
        ])
        self.assertEqual(ratchet.tolerances(history, "total"), {})

    def test_a_run_inside_the_noise_passes_and_a_drop_past_it_fails(self):
        # pantau's own llvm-cov points: 87.54 recorded against a 87.56 floor, with 0.10 of
        # noise the same tree has already shown, is not a regression.
        current = {"statements": 87.54, "branches": 72.99, "functions": 86.86, "lines": 87.54}
        best = {"statements": 87.56, "branches": 73.04, "functions": 86.87, "lines": 87.56}
        noise = {"statements": 0.10, "branches": 0.26, "functions": 0.26, "lines": 0.10}
        _rows, short = ratchet.judge(current, best, noise)
        self.assertEqual(short, [])
        current["statements"] = 86.5
        _rows, short = ratchet.judge(current, best, noise)
        self.assertEqual([measure for measure, _shown, _floor in short], ["statements"])


sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tools import coverage_ratchet as ratchet  # noqa: E402


class Noise(unittest.TestCase):
    """The floor is the best ever recorded; the noise is how far the figure moves by itself."""

    def history(self, points):
        handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
        with handle:
            json.dump({"points": points}, handle)
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_the_tolerance_is_the_widest_gap_between_two_points_of_one_source(self):
        history = self.history([
            {"run_id": "1", "source": "s1", "scope": "coverage-gate",
             "statements": 87.46, "branches": 72.73, "functions": 86.61, "lines": 87.46},
            {"run_id": "2", "source": "s1", "scope": "coverage-gate",
             "statements": 87.56, "branches": 72.99, "functions": 86.61, "lines": 87.56},
            {"run_id": "3", "source": "s2", "scope": "coverage-gate",
             "statements": 80.00, "branches": 60.00, "functions": 86.61, "lines": 80.00},
        ])
        noise = ratchet.tolerances(history, "total")
        self.assertAlmostEqual(noise["statements"], 0.10, places=6)
        self.assertAlmostEqual(noise["branches"], 0.26, places=6)
        # A measure that reads the same at both points has no gap to allow.
        self.assertAlmostEqual(noise["functions"], 0.00, places=6)

    def test_a_measure_with_no_same_source_pair_has_no_tolerance(self):
        history = self.history([
            {"run_id": "1", "source": "s1", "scope": "coverage-gate",
             "statements": 90.0, "branches": 90.0, "functions": 90.0, "lines": 90.0},
            {"run_id": "2", "source": "s2", "scope": "coverage-gate",
             "statements": 80.0, "branches": 80.0, "functions": 80.0, "lines": 80.0},
        ])
        self.assertEqual(ratchet.tolerances(history, "total"), {})

    def test_a_run_inside_the_noise_passes_and_a_drop_past_it_fails(self):
        # pantau's own llvm-cov points: 87.54 recorded against a 87.56 floor, with 0.10 of
        # noise the same tree has already shown, is not a regression.
        current = {"statements": 87.54, "branches": 72.99, "functions": 86.86, "lines": 87.54}
        best = {"statements": 87.56, "branches": 73.04, "functions": 86.87, "lines": 87.56}
        noise = {"statements": 0.10, "branches": 0.26, "functions": 0.26, "lines": 0.10}
        _rows, short = ratchet.judge(current, best, noise)
        self.assertEqual(short, [])
        current["statements"] = 86.5
        _rows, short = ratchet.judge(current, best, noise)
        self.assertEqual([measure for measure, _shown, _floor in short], ["statements"])


    def test_two_points_at_different_trees_with_the_same_source_set_the_tolerance(self):
        # The case that bit us: pantau's run changed only the ratchet, so the whole-repo tree
        # moved while the Rust source did not. Comparability is the source hash, not the tree.
        history = self.history([
            {"run_id": "1", "tree": "tree-a", "source": "same", "scope": "coverage-gate",
             "statements": 87.56, "branches": 73.04, "functions": 86.87, "lines": 87.56},
            {"run_id": "2", "tree": "tree-b", "source": "same", "scope": "coverage-gate",
             "statements": 87.54, "branches": 72.63, "functions": 86.86, "lines": 87.54},
        ])
        noise = ratchet.tolerances(history, "total")
        self.assertAlmostEqual(noise["statements"], 0.02, places=6)
        self.assertAlmostEqual(noise["branches"], 0.41, places=6)
        current = {"statements": 87.54, "branches": 72.63, "functions": 86.86, "lines": 87.54}
        best = {"statements": 87.56, "branches": 73.04, "functions": 86.87, "lines": 87.56}
        _rows, short = ratchet.judge(current, best, noise)
        self.assertEqual(short, [])

class Totals(unittest.TestCase):
    """The second way in: a repository's own gate hands over the figures it judged, not a report."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.history = os.path.join(self.dir, "history.json")
        with open(self.history, "w", encoding="utf-8") as handle:
            json.dump({"points": [
                {"run_id": "1", "scope": "coverage-gate", "source": "s1", "slices": [
                    {"slice": "jacoco", "statements": 62.0, "branches": 53.0,
                     "functions": 72.0, "lines": 78.0}]},
            ]}, handle)

    def totals(self, figures, scope="coverage-gate"):
        path = os.path.join(self.dir, "totals.json")
        body = dict(figures)
        if scope is not None:
            body["scope"] = scope
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(body, handle)
        return path

    def test_a_totals_file_is_judged_the_same_way_a_report_is(self):
        """A repository whose gate writes the figures it judged hands them over instead of a
        report, and the comparison is the only thing that differs."""
        totals = self.totals({"statements": 62.0, "branches": 53.0, "functions": 72.0, "lines": 78.0})
        self.assertEqual(0, ratchet.main(["--totals", totals, "--slice", "jacoco",
                                          "--history", self.history]))

    def test_a_totals_file_below_the_floor_past_the_noise_fails(self):
        totals = self.totals({"statements": 40.0, "branches": 53.0, "functions": 72.0, "lines": 78.0})
        self.assertEqual(1, ratchet.main(["--totals", totals, "--slice", "jacoco",
                                          "--history", self.history]))

    def test_totals_that_drop_a_measure_the_history_has_are_refused(self):
        """A partial comparison is a different measurement, not a lenient one."""
        totals = self.totals({"statements": 62.0, "branches": 53.0})
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            code = ratchet.main(["--totals", totals, "--slice", "jacoco", "--history", self.history])
        self.assertEqual(2, code)
        self.assertIn("the totals carry no", captured.getvalue())

    def test_a_totals_file_that_names_its_own_scope_is_judged_in_it(self):
        totals = self.totals({"statements": 62.0, "branches": 53.0, "functions": 72.0, "lines": 78.0},
                             scope="another-scope")
        captured = io.StringIO()
        with contextlib.redirect_stderr(captured):
            code = ratchet.main(["--totals", totals, "--slice", "jacoco", "--history", self.history])
        self.assertEqual(2, code)
        self.assertIn("another-scope", captured.getvalue())

class Tolerance(unittest.TestCase):
    """The tolerance is the gap the same code has already shown, and the run is judged on it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.history = os.path.join(self.dir, "history.json")
        with open(self.history, "w", encoding="utf-8") as handle:
            json.dump({"points": [
                {"run_id": "1", "scope": "coverage-gate", "source": "s1", "slices": [
                    {"slice": "jacoco", "statements": 60.0, "branches": 50.0,
                     "functions": 70.0, "lines": 80.0}]},
                {"run_id": "2", "scope": "coverage-gate", "source": "s1", "slices": [
                    {"slice": "jacoco", "statements": 62.0, "branches": 50.0,
                     "functions": 70.0, "lines": 80.0}]},
            ]}, handle)
        self.report = os.path.join(self.dir, "jacoco.xml")
        with open(self.report, "w", encoding="utf-8") as handle:
            handle.write(JACOCO.format(cov=61, miss=39))

    def test_a_run_inside_the_derived_tolerance_passes_and_the_run_says_which(self):
        """A run 1.00 below the floor passes because the same source has moved 2.00 by itself. A
        tolerance replaced by a constant would read 0.00 and red this run, so the line the run
        prints is the proof that the number came from the history."""
        captured = io.StringIO()
        with contextlib.redirect_stdout(captured):
            code = ratchet.main(["--format", "jacoco", "--report", self.report,
                                 "--history", self.history, "--slice", "jacoco"])
        self.assertEqual(0, code)
        self.assertIn("within the noise of it (2.00 allowed)", captured.getvalue())

    def test_a_run_past_the_derived_tolerance_fails(self):
        with open(self.report, "w", encoding="utf-8") as handle:
            handle.write(JACOCO.format(cov=59, miss=41))
        self.assertEqual(1, ratchet.main(["--format", "jacoco", "--report", self.report,
                                          "--history", self.history, "--slice", "jacoco"]))

class Resolution(unittest.TestCase):
    """The allowance is the noise rounded up to one unit of the thing counted, and it says so."""

    def test_one_unit_of_a_measure_is_a_hundredth_of_its_count(self):
        self.assertAlmostEqual(ratchet.resolution(1955), 100.0 / 1955)
        self.assertIsNone(ratchet.resolution(0))
        self.assertIsNone(ratchet.resolution(None))

    def test_rounding_up_never_shrinks_an_allowance(self):
        self.assertAlmostEqual(ratchet.rounded_up(0.41, 100.0 / 1955), 0.4603, places=3)
        self.assertAlmostEqual(ratchet.rounded_up(0.46, 100.0 / 1955), 0.4603, places=3)
        self.assertEqual(ratchet.rounded_up(0.41, None), 0.41)

    def test_a_shortfall_inside_one_unit_of_the_counts_passes_and_the_line_says_why(self):
        """0.46 below a floor, 0.41 of measured noise, 1955 branches: the noise is worth whole
        branches, so the allowance is 0.46 and the run passes - and the line names the count."""
        current = {"branches": 72.58}
        best = {"branches": 73.04}
        noise = {"branches": 0.41}
        rows, short = ratchet.judge(current, best, noise, {"branches": 1955})
        self.assertEqual([], short)
        self.assertIn("0.46 allowed: 0.41 measured, rounded up to one of 1955", rows[0][3])

    def test_without_a_count_the_allowance_is_the_measured_noise_unchanged(self):
        rows, short = ratchet.judge({"branches": 72.58}, {"branches": 73.04}, {"branches": 0.41})
        self.assertEqual(1, len(short))
        self.assertIn("BELOW by 0.46 (noise 0.41)", rows[0][3])


if __name__ == "__main__":
    unittest.main()


class Lcov(unittest.TestCase):
    """The fourth format: an lcov tracefile, summed over its records, and loud when it cannot be read."""

    FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "lcov.info")
    TRUNCATED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures",
                             "lcov-truncated.info")
    EMPTY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "lcov-empty.info")

    def read(self, path):
        with open(path, encoding="utf-8") as handle:
            return ratchet.lcov(handle.read())

    def test_the_counts_are_summed_over_every_record(self):
        counts = self.read(self.FIXTURE)
        self.assertEqual(counts["lines"], (4, 5))
        self.assertEqual(counts["branches"], (1, 2))
        self.assertEqual(counts["functions"], (2, 3))
        self.assertEqual(counts["statements"], counts["lines"])

    def test_a_truncated_file_is_unreadable_rather_than_small(self):
        with self.assertRaises(ValueError) as raised:
            self.read(self.TRUNCATED)
        self.assertIn("never reached end_of_record", str(raised.exception))

    def test_a_file_with_no_records_is_unreadable_rather_than_zero(self):
        with self.assertRaises(ValueError) as raised:
            self.read(self.EMPTY)
        self.assertIn("no records", str(raised.exception))

    def test_the_ratchet_judges_an_lcov_report_against_the_floor(self):
        import json as _json
        import tempfile
        directory = tempfile.mkdtemp()
        history = os.path.join(directory, "coverage-history.json")
        with open(history, "w", encoding="utf-8") as handle:
            _json.dump({"points": [{"run_id": "1", "run_at": "2027-01-01T00:00:00Z",
                                    "commit": "a", "tree": "t", "scope": "coverage-gate",
                                    "source": "s", "lines": 80.0, "lines_total": 5,
                                    "statements": 80.0, "statements_total": 5,
                                    "branches": 50.0, "branches_total": 2,
                                    "functions": 66.67, "functions_total": 3}]}, handle)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ratchet.main(["--report", self.FIXTURE, "--format", "lcov",
                                 "--slice", "coverage-gate", "--scope", "coverage-gate",
                                 "--history", history])
        self.assertEqual(0, code, out.getvalue())
        self.assertIn("held to the best this slice has recorded", out.getvalue())

    def test_an_unreadable_lcov_report_fails_the_step_rather_than_recording_zero(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ratchet.main(["--report", self.TRUNCATED, "--format", "lcov",
                                 "--history", self.TRUNCATED])
        self.assertEqual(2, code)
        self.assertIn("no usable report", err.getvalue())
