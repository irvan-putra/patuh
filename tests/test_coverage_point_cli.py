#!/usr/bin/env python3
"""The recorder's parsers, its rule and its command line, driven as its callers drive them.

Twenty-four repositories execute this file, so the gate holds it at 100: a parser
that silently drops a counter, a command line that records nothing without saying
so, and the API path the appender uses when it has no checkout are all reached
here rather than left to be discovered by a history nobody can compare.
"""
import hashlib
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tools import coverage_point as cp  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "tools", "coverage_point.py")

JACOCO = """<report name="t">
  <counter type="INSTRUCTION" missed="10" covered="90"/>
  <counter type="BRANCH" missed="5" covered="5"/>
  <counter type="METHOD" missed="1" covered="9"/>
  <counter type="LINE" missed="20" covered="80"/>
</report>"""

JACOCO_WITHOUT_BRANCHES = """<report name="t">
  <counter type="INSTRUCTION" missed="0" covered="10"/>
  <counter type="LINE" missed="0" covered="5"/>
</report>"""

LCOV = """TN:
SF:a.py
LF:10
LH:8
BRF:4
BRH:3
FNF:2
FNH:2
end_of_record
"""

LCOV_WITHOUT_BRANCHES = """TN:
SF:a.py
LF:10
LH:8
end_of_record
"""

ISTANBUL = {"total": {
    "statements": {"covered": 9, "total": 10},
    "branches": {"covered": "not a count", "total": 4},
    "lines": {"covered": 8, "total": 10},
}}


def point(commit, run_id, run_at="2027-01-02T09:00:00Z", **extra):
    doc = {"run_id": run_id, "run_at": run_at, "commit": commit,
           "scope": "coverage-gate", "lines": 90.0, "lines_total": 100}
    doc.update(extra)
    return doc


def done(returncode=0, stdout=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


class Parsers(unittest.TestCase):
    def test_a_counter_the_report_does_not_carry_is_left_out_rather_than_read_as_zero(self):
        counts = cp.parse_jacoco(JACOCO_WITHOUT_BRANCHES)
        self.assertEqual(counts["statements"], 100.0)
        self.assertEqual(counts["statements_total"], 10)
        self.assertIsNone(counts["branches"])

    def test_every_counter_a_jacoco_report_carries_is_read(self):
        counts = cp.parse_jacoco(JACOCO)
        self.assertEqual((counts["statements"], counts["statements_total"]), (90.0, 100))
        self.assertEqual((counts["branches"], counts["branches_total"]), (50.0, 10))
        self.assertEqual((counts["functions"], counts["functions_total"]), (90.0, 10))
        self.assertEqual((counts["lines"], counts["lines_total"]), (80.0, 100))

    def test_an_lcov_report_reads_lines_branches_and_functions(self):
        counts = cp.parse_lcov(LCOV)
        self.assertEqual((counts["lines"], counts["lines_total"]), (80.0, 10))
        self.assertEqual((counts["branches"], counts["branches_total"]), (75.0, 4))
        self.assertEqual((counts["functions"], counts["functions_total"]), (100.0, 2))
        self.assertEqual(counts["statements"], 80.0)

    def test_an_lcov_report_with_no_branch_records_names_lines_as_statements(self):
        counts = cp.parse_lcov(LCOV_WITHOUT_BRANCHES)
        self.assertEqual((counts["statements"], counts["statements_total"]), (80.0, 10))
        self.assertIsNone(counts["branches"])
        self.assertIsNone(counts["functions"])

    def test_an_istanbul_report_reads_the_totals_it_can_and_skips_the_rest(self):
        counts = cp.parse_istanbul(ISTANBUL)
        self.assertEqual((counts["statements"], counts["statements_total"]), (90.0, 10))
        self.assertIsNone(counts["branches"])
        self.assertIsNone(counts["functions"])

    def test_an_empty_istanbul_report_yields_nothing(self):
        for doc in ({}, None):
            self.assertEqual({k: v for k, v in cp.parse_istanbul(doc).items() if v is not None}, {})

    def test_a_percentage_never_rounds_a_short_count_up_to_a_hundred(self):
        self.assertEqual(cp._pct(123729, 123732), 99.99)
        self.assertEqual(cp._pct(5, 5), 100.0)

    def test_a_percentage_of_nothing_is_no_figure_at_all(self):
        self.assertIsNone(cp._pct(None, 10))
        self.assertIsNone(cp._pct(0, 0))

    def test_counts_without_a_total_keep_their_percentage_and_no_count(self):
        out = cp._with_percentages({"lines": 5})
        self.assertIsNone(out["lines"])
        self.assertNotIn("lines_covered", out)


class SourceAndTree(unittest.TestCase):
    def test_the_tree_is_none_when_git_cannot_be_run(self):
        with mock.patch.object(cp.subprocess, "run", side_effect=OSError("no git")):
            self.assertIsNone(cp.head_tree())

    def test_the_tree_is_none_when_git_names_no_tree(self):
        with mock.patch.object(cp.subprocess, "run", return_value=done(0, "\n")):
            self.assertIsNone(cp.head_tree())

    def test_the_tree_of_the_commit_is_what_git_names(self):
        with mock.patch.object(cp.subprocess, "run", return_value=done(0, "abc\n")):
            self.assertEqual(cp.head_tree(), "abc")

    def test_the_commit_is_the_one_the_checkout_is_at(self):
        with mock.patch.object(cp.subprocess, "run", return_value=done(0, "abc\n")):
            self.assertEqual(cp.head_commit(), "abc")

    def test_the_checkout_names_no_commit_when_git_cannot_be_run_or_says_nothing(self):
        with mock.patch.object(cp.subprocess, "run", side_effect=OSError("no git")):
            self.assertIsNone(cp.head_commit())
        with mock.patch.object(cp.subprocess, "run", return_value=done(0, "\n")):
            self.assertIsNone(cp.head_commit())

    def test_the_tree_is_the_named_commits_own_tree(self):
        with mock.patch.object(cp.subprocess, "run", return_value=done(0, "abc123\n")):
            self.assertEqual(cp.tree_of("1e2f2b0"), "abc123")

    def test_a_tree_that_cannot_be_read_is_none(self):
        self.assertIsNone(cp.tree_of(None))
        with mock.patch.object(cp.subprocess, "run", side_effect=OSError("no git")):
            self.assertIsNone(cp.tree_of("1e2f2b0"))

    def test_a_point_with_no_commit_or_no_path_has_no_source(self):
        self.assertIsNone(cp.source_hash(None, ["a"]))
        self.assertIsNone(cp.source_hash("c", []))

    def test_a_path_that_is_not_at_the_commit_leaves_the_point_without_a_source(self):
        failed = subprocess.CalledProcessError(128, ["git"])
        with mock.patch.object(cp.subprocess, "run", side_effect=failed):
            self.assertIsNone(cp.source_hash("c", ["a"]))

    def test_one_path_is_its_own_tree_and_several_are_combined_in_a_stable_order(self):
        with mock.patch.object(cp.subprocess, "run", return_value=done(0, "abc\n")):
            self.assertEqual(cp.source_hash("c", ["a"]), "abc")
            self.assertEqual(cp.source_hash("c", ["b", "a"]), cp.source_hash("c", ["a", "b"]))
            self.assertEqual(
                cp.source_hash("c", ["a", "b"]),
                hashlib.sha256("a abc\nb abc".encode("utf-8")).hexdigest(),
            )


class PlacementWithNoCheckout(unittest.TestCase):
    """The appender's half of the rule: git cannot say, so it asks the API."""

    def doc(self):
        return {"points": [point("newest", 1)]}

    def test_git_that_says_not_an_ancestor_is_ahead(self):
        with mock.patch.object(cp.subprocess, "run", return_value=done(1)):
            self.assertEqual(cp.placement(self.doc(), point("old", 2)), ("ahead", ""))

    def test_git_that_cannot_answer_and_no_token_is_unknown(self):
        with mock.patch.object(cp.subprocess, "run", return_value=done(128)):
            verdict, note = cp.placement(self.doc(), point("old", 2))
        self.assertEqual(verdict, "unknown")
        self.assertIn("no token", note)

    def test_the_api_answers_what_git_could_not(self):
        for status, expected in (("behind", "behind"), ("ahead", "ahead"),
                                 ("identical", "ahead"), ("diverged", "ahead")):
            body = io.BytesIO(json.dumps({"status": status}).encode("utf-8"))
            reply = mock.MagicMock()
            reply.__enter__.return_value = body
            reply.__exit__.return_value = False
            with mock.patch.object(cp.subprocess, "run", return_value=done(128)), \
                    mock.patch.object(cp.urllib.request, "urlopen", return_value=reply):
                self.assertEqual(cp.placement(self.doc(), point("old", 2), token="t", repo="r"),
                                 (expected, ""))

    def test_an_answer_the_rule_does_not_know_is_unknown_and_says_what_it_read(self):
        body = io.BytesIO(json.dumps({"status": "queued"}).encode("utf-8"))
        reply = mock.MagicMock()
        reply.__enter__.return_value = body
        reply.__exit__.return_value = False
        with mock.patch.object(cp.subprocess, "run", return_value=done(128)), \
                mock.patch.object(cp.urllib.request, "urlopen", return_value=reply):
            verdict, note = cp.placement(self.doc(), point("old", 2), token="t", repo="r")
        self.assertEqual(verdict, "unknown")
        self.assertIn("queued", note)

    def test_git_that_cannot_run_at_all_still_asks_the_api(self):
        body = io.BytesIO(json.dumps({"status": "behind"}).encode("utf-8"))
        reply = mock.MagicMock()
        reply.__enter__.return_value = body
        reply.__exit__.return_value = False
        with mock.patch.object(cp.subprocess, "run", side_effect=OSError("no git")), \
                mock.patch.object(cp.urllib.request, "urlopen", return_value=reply):
            self.assertEqual(cp.placement(self.doc(), point("old", 2), token="t", repo="r"),
                             ("behind", ""))

    def test_an_api_that_cannot_be_reached_is_unknown_and_says_why(self):
        with mock.patch.object(cp.subprocess, "run", return_value=done(128)), \
                mock.patch.object(cp.urllib.request, "urlopen",
                                  side_effect=urllib.error.URLError("down")):
            verdict, note = cp.placement(self.doc(), point("old", 2), token="t", repo="r")
        self.assertEqual(verdict, "unknown")
        self.assertIn("down", note)


class Append(unittest.TestCase):
    def test_a_run_is_recorded_once(self):
        doc = {"points": [point("a", 7)]}
        self.assertEqual(cp.append(doc, point("a", 7)),
                         (False, "this run is already recorded"))

    def test_the_same_measurement_of_the_same_tree_is_recorded_once(self):
        doc = {"points": [point("a", 7, tree="t")]}
        added, why = cp.append(doc, point("a", 8, tree="t"))
        self.assertFalse(added)
        self.assertIn("already recorded", why)

    def test_a_point_carrying_nothing_measurable_is_not_deduped_against_another(self):
        doc = {"points": [{"run_id": 1, "run_at": "2027-01-02T09:00:00Z"}]}
        added, why = cp.append(doc, {"run_id": 2, "run_at": "2027-01-02T09:01:00Z"})
        self.assertTrue(added)

    def test_a_point_behind_the_newest_is_not_recorded(self):
        doc = {"points": [point("newest", 1)]}
        with mock.patch.object(cp.subprocess, "run", return_value=done(0)):
            added, why = cp.append(doc, point("old", 2))
        self.assertFalse(added)
        self.assertIn("behind", why)


class Prettier(unittest.TestCase):
    def test_a_prettier_that_cannot_run_keeps_the_plain_form_and_says_so(self):
        err = io.StringIO()
        with mock.patch.object(cp.subprocess, "run", side_effect=OSError("no npx")), \
                redirect_stderr(err):
            cp.through_prettier("history.json")
        self.assertIn("keeping the plain form", err.getvalue())


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.history = os.path.join(self.dir, "coverage-history.json")
        patcher = mock.patch.object(cp, "through_prettier")
        self.prettier = patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def run_main(self, argv, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env or {}, clear=False), \
                redirect_stdout(out), redirect_stderr(err):
            code = cp.main(argv)
        return code, out.getvalue(), err.getvalue()

    def recorded(self):
        with open(self.history, encoding="utf-8") as f:
            return json.load(f)

    def test_it_records_from_an_lcov_report(self):
        lcov = self.write("lcov.info", LCOV)
        code, out, _ = self.run_main(["--lcov", lcov, "--history", self.history, "--run-id", "7",
                                      "--commit", "abc", "--tree", "t"])
        self.assertEqual(code, 0)
        self.assertIn("recorded run 7", out)
        self.assertEqual(self.recorded()["points"][0]["lines"], 80.0)

    def test_it_records_from_an_istanbul_report(self):
        istanbul = self.write("coverage.json", json.dumps(ISTANBUL))
        code, out, _ = self.run_main(["--istanbul", istanbul, "--history", self.history,
                                      "--run-id", "7", "--commit", "abc", "--tree", "t"])
        self.assertEqual(code, 0)
        self.assertIn("recorded run 7", out)
        self.assertEqual(self.recorded()["points"][0]["statements"], 90.0)

    def test_it_refuses_when_no_report_is_named(self):
        code, _, err = self.run_main(["--history", self.history, "--run-id", "7"])
        self.assertEqual(code, 2)
        self.assertIn("name one of --jacoco, --lcov or --istanbul", err)

    def test_it_records_nothing_when_the_report_carries_no_counters(self):
        empty = self.write("jacoco.xml", "<report name='t'></report>")
        code, _, err = self.run_main(["--jacoco", empty, "--history", self.history,
                                      "--run-id", "7"])
        self.assertEqual(code, 1)
        self.assertIn("no counters found", err)

    def test_it_refuses_without_a_run_id_because_a_rerun_could_not_be_told_from_the_first(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_RUN_ID"}
        with mock.patch.dict(os.environ, env, clear=True):
            code, _, err = self.run_main(["--jacoco", jacoco, "--history", self.history])
        self.assertEqual(code, 2)
        self.assertIn("no run id", err)

    def test_a_second_attempt_is_recorded_as_a_different_run(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        code, out, _ = self.run_main(["--jacoco", jacoco, "--history", self.history,
                                      "--run-id", "7", "--commit", "abc", "--tree", "t"],
                                     env={"GITHUB_RUN_ATTEMPT": "2"})
        self.assertEqual(code, 0)
        self.assertIn("run 7.2", out)

    def test_the_repository_is_recorded_only_when_it_is_named(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        self.run_main(["--jacoco", jacoco, "--history", self.history, "--run-id", "7",
                       "--commit", "abc", "--tree", "t"])
        self.assertNotIn("repo", self.recorded()["points"][0])
        self.run_main(["--jacoco", jacoco, "--history", self.history, "--run-id", "8",
                       "--commit", "abd", "--tree", "t", "--repo", "irvan-putra/patuh"])
        self.assertEqual(self.recorded()["points"][1]["repo"], "irvan-putra/patuh")

    def test_the_tree_comes_from_the_named_commit_not_from_the_checkout(self):
        """jin's retry resets HEAD to the remote head and runs the recorder again: the point named
        its run's commit and the record commit's tree until the tree came from the commit."""
        jacoco = self.write("jacoco.xml", JACOCO)
        with mock.patch.object(cp, "head_commit", return_value="named"), \
                mock.patch.object(cp, "tree_of", return_value="tree-of-named"), \
                mock.patch.object(cp, "head_tree", return_value="tree-of-head"):
            self.run_main(["--jacoco", jacoco, "--history", self.history, "--run-id", "7",
                           "--commit", "named"])
        self.assertEqual(self.recorded()["points"][0]["tree"], "tree-of-named")

    def test_a_point_with_no_tree_and_no_source_is_still_recorded(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        with mock.patch.object(cp, "head_tree", return_value=None):
            code, out, _ = self.run_main(["--jacoco", jacoco, "--history", self.history,
                                          "--run-id", "7", "--commit", "abc"])
        self.assertEqual(code, 0)
        self.assertNotIn("tree", self.recorded()["points"][0])

    def test_a_point_with_no_commit_is_recorded_without_one(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_SHA"}
        with mock.patch.object(cp, "head_commit", return_value=None), \
                mock.patch.dict(os.environ, env, clear=True):
            code, _, _ = self.run_main(["--jacoco", jacoco, "--history", self.history,
                                        "--run-id", "7", "--tree", "t"])
        self.assertEqual(code, 0)
        self.assertNotIn("commit", self.recorded()["points"][0])

    def test_the_point_names_the_tree_it_measured_not_the_branch_head(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        with mock.patch.object(cp, "head_commit", return_value="measured"), \
                mock.patch.dict(os.environ, {"GITHUB_SHA": "branchhead"}, clear=False):
            code, _, _ = self.run_main(["--jacoco", jacoco, "--history", self.history,
                                        "--run-id", "7", "--tree", "t"])
        self.assertEqual(code, 0)
        recorded = self.recorded()["points"][0]
        self.assertEqual(recorded["commit"], "measured")
        self.assertEqual(recorded["github_sha"], "branchhead")

    def test_the_branch_head_is_not_carried_when_it_is_the_measured_commit(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        with mock.patch.object(cp, "head_commit", return_value="same"), \
                mock.patch.dict(os.environ, {"GITHUB_SHA": "same"}, clear=False):
            self.run_main(["--jacoco", jacoco, "--history", self.history, "--run-id", "7",
                           "--tree", "t"])
        self.assertNotIn("github_sha", self.recorded()["points"][0])

    def test_the_branch_head_names_the_commit_when_the_checkout_cannot_be_read(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        with mock.patch.object(cp, "head_commit", return_value=None), \
                mock.patch.dict(os.environ, {"GITHUB_SHA": "branchhead"}, clear=False):
            self.run_main(["--jacoco", jacoco, "--history", self.history, "--run-id", "7",
                           "--tree", "t"])
        self.assertEqual(self.recorded()["points"][0]["commit"], "branchhead")

    def test_an_explicit_commit_wins_and_the_branch_head_is_carried_beside_it(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        with mock.patch.object(cp, "head_commit", return_value="measured"), \
                mock.patch.dict(os.environ, {"GITHUB_SHA": "branchhead"}, clear=False):
            self.run_main(["--jacoco", jacoco, "--history", self.history, "--run-id", "7",
                           "--commit", "named", "--tree", "t"])
        recorded = self.recorded()["points"][0]
        self.assertEqual((recorded["commit"], recorded["github_sha"]), ("named", "branchhead"))

    def test_a_source_path_that_cannot_be_resolved_records_nothing_and_names_both(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        with mock.patch.object(cp, "source_hash", return_value=None):
            code, _, err = self.run_main(["--jacoco", jacoco, "--history", self.history,
                                          "--run-id", "7", "--commit", "abc", "--tree", "t",
                                          "--source-path", "app/src"])
        self.assertEqual(code, 1)
        self.assertIn("app/src", err)
        self.assertIn("abc", err)
        self.assertFalse(os.path.exists(self.history))

    def test_a_source_path_is_recorded_as_the_hash_of_that_path_at_the_commit(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        with mock.patch.object(cp, "source_hash", return_value="deadbeef"):
            self.run_main(["--jacoco", jacoco, "--history", self.history, "--run-id", "7",
                           "--commit", "abc", "--tree", "t", "--source-path", "app/src"])
        self.assertEqual(self.recorded()["points"][0]["source"], "deadbeef")

    def test_running_it_as_a_script_exits_through_main(self):
        jacoco = self.write("jacoco.xml", JACOCO)
        argv = ["coverage_point.py", "--jacoco", jacoco, "--history", self.history,
                "--run-id", "7", "--commit", "abc", "--tree", "t"]
        with mock.patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()), \
                self.assertRaises(SystemExit) as raised:
            runpy.run_path(SCRIPT, run_name="__main__")
        self.assertEqual(raised.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
