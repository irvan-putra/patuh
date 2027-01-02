#!/usr/bin/env python3
"""The recorder writes what the ratchet and the page both need: a scope, a source, and counts."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tools import coverage_point as recorder  # noqa: E402

JACOCO = """<report name="t">
  <counter type="INSTRUCTION" missed="10" covered="90"/>
  <counter type="BRANCH" missed="5" covered="5"/>
  <counter type="METHOD" missed="1" covered="9"/>
  <counter type="LINE" missed="20" covered="80"/>
</report>"""


class Placement(unittest.TestCase):
    """A point for a commit the history has already overtaken is not recorded."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.first = self.commit("one")
        self.second = self.commit("two")
        self.real_root = recorder.ROOT
        recorder.ROOT = self.dir
        self.addCleanup(setattr, recorder, "ROOT", self.real_root)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.dir, capture_output=True,
                              text=True, check=True).stdout.strip()

    def commit(self, name):
        with open(os.path.join(self.dir, name), "w", encoding="utf-8") as fh:
            fh.write(name)
        self.git("add", name)
        self.git("commit", "-q", "-m", name)
        return self.git("rev-parse", "HEAD")

    def doc(self, commit, run_id="1", run_at="2027-01-02T09:00:00Z"):
        return {"started": "2027-01-01", "points": [{"run_id": run_id, "run_at": run_at,
                                                     "commit": commit, "lines": 90.0}]}

    def point(self, commit, run_id="2", run_at="2027-01-02T10:00:00Z"):
        return {"run_id": run_id, "run_at": run_at, "commit": commit, "lines": 91.0}

    def test_a_point_behind_the_newest_recorded_commit_is_not_recorded(self):
        added, why = recorder.append(self.doc(self.second), self.point(self.first))
        self.assertFalse(added)
        self.assertIn("is behind", why)
        self.assertIn(self.first[:7], why)
        self.assertIn(self.second[:7], why)

    def test_a_point_ahead_of_the_newest_recorded_commit_is_recorded(self):
        added, why = recorder.append(self.doc(self.first), self.point(self.second))
        self.assertTrue(added, why)

    def test_a_point_for_the_same_commit_is_recorded(self):
        added, why = recorder.append(self.doc(self.second), self.point(self.second))
        self.assertTrue(added, why)

    def test_a_point_with_no_commit_is_recorded(self):
        added, why = recorder.append(self.doc(self.second), self.point(None))
        self.assertTrue(added, why)

    def test_placement_takes_the_history_document_or_the_list_of_points(self):
        """The recorder holds the document and the appender holds a list; one rule serves both."""
        doc = {"points": [{"run_id": "2", "run_at": "2027-01-02T09:30:00Z", "commit": self.second}]}
        as_doc, _ = recorder.placement(doc, self.point(self.first))
        as_list, _ = recorder.placement(doc["points"], self.point(self.first))
        self.assertEqual("behind", as_doc)
        self.assertEqual("behind", as_list)
        self.assertEqual("ahead", recorder.placement([], self.point(self.first))[0])

    def test_a_point_that_cannot_be_placed_is_recorded(self):
        recorder.ROOT = self.dir + "-not-a-repository"
        added, why = recorder.append(self.doc(self.second), self.point(self.first))
        self.assertTrue(added, why)


class Recorder(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.history = os.path.join(self.dir, "history.json")
        self.report = os.path.join(self.dir, "jacoco.xml")
        with open(self.report, "w", encoding="utf-8") as handle:
            handle.write(JACOCO)

    def record(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = recorder.main(["--jacoco", self.report, "--history", self.history,
                                  "--run-id", "1", "--now", "2027-01-02T00:00:00Z", *extra])
        self.assertEqual(0, code, err.getvalue())
        with open(self.history, encoding="utf-8") as handle:
            return json.load(handle)["points"][-1]

    def test_a_point_always_names_the_scope_it_was_measured_in(self):
        """A point with no scope sets no floor, so the recorder writes one rather than trusting a
        flag the caller may forget."""
        point = self.record()
        self.assertEqual("coverage-gate", point["scope"])

    def test_a_caller_can_name_another_scope(self):
        self.assertEqual("another", self.record("--scope", "another")["scope"])

    def test_without_a_source_path_the_point_sets_a_floor_and_no_tolerance(self):
        point = self.record()
        self.assertNotIn("source", point)
        self.assertIn("lines", point)

    def test_the_source_is_the_hash_of_the_paths_the_run_measured(self):
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=recorder.ROOT,
                                capture_output=True, text=True, check=True).stdout.strip()
        expected = subprocess.run(["git", "rev-parse", "HEAD:tools"], cwd=recorder.ROOT,
                                  capture_output=True, text=True, check=True).stdout.strip()
        point = self.record("--commit", commit, "--source-path", "tools")
        self.assertEqual(expected, point["source"])

    def test_several_paths_combine_in_a_stable_order(self):
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=recorder.ROOT,
                                capture_output=True, text=True, check=True).stdout.strip()
        first = self.record("--commit", commit, "--source-path", "tools", "--source-path", "ci")
        os.unlink(self.history)
        second = self.record("--commit", commit, "--source-path", "ci", "--source-path", "tools")
        self.assertEqual(first["source"], second["source"])
        self.assertNotEqual(first["source"],
                            subprocess.run(["git", "rev-parse", "HEAD:tools"], cwd=recorder.ROOT,
                                           capture_output=True, text=True, check=True).stdout.strip())

    def test_an_unresolvable_path_records_nothing_rather_than_a_point_with_no_source(self):
        """A point that cannot say what it measured is not comparable, and leaving the field off
        made two repositories look like they had never passed the flag (main, 2026-01-02): the
        recorder now refuses instead of writing a point the ratchet must skip."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = recorder.main(["--jacoco", self.report, "--history", self.history,
                                  "--run-id", "1", "--commit", "0" * 40,
                                  "--source-path", "tools"])
        self.assertEqual(1, code)
        self.assertIn("tools", err.getvalue())
        self.assertFalse(os.path.exists(self.history))

    def test_coverage_root_names_the_repository_the_point_belongs_to(self):
        """The script is fetched from patuh and run from a temporary directory, so its own location
        says nothing about the repository: COVERAGE_ROOT does, for the history and for git."""
        repo = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", repo], check=True)
        os.makedirs(os.path.join(repo, "app"), exist_ok=True)
        with open(os.path.join(repo, "app", "Main.kt"), "w", encoding="utf-8") as handle:
            handle.write("fun main() {}\n")
        subprocess.run(["git", "-C", repo, "add", "."], check=True)
        subprocess.run(["git", "-C", repo, "-c", "user.name=irvan-putra",
                        "-c", "user.email=irvan.putra@gmail.com", "commit", "-qm", "one"], check=True)
        head = subprocess.run(["git", "-C", repo, "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        env = dict(os.environ, COVERAGE_ROOT=repo)
        # main() reads ROOT when it is imported, and a real run is a fresh process, so the run here
        # is one too: that is the thing being tested.
        done = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "..",
                                                            "tools", "coverage_point.py"),
                               "--jacoco", self.report, "--run-id", "7",
                               "--now", "2027-01-02T00:00:00Z", "--commit", head,
                               "--source-path", "app"],
                              cwd=repo, env=env, capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)
        with open(os.path.join(repo, "coverage-history.json"), encoding="utf-8") as handle:
            point = json.load(handle)["points"][-1]
        self.assertEqual("coverage-gate", point["scope"])
        self.assertTrue(point.get("source"), "the point records the hash of the path it measured")



if __name__ == "__main__":
    unittest.main()
