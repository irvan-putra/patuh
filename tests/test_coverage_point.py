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

    def test_an_unresolvable_path_records_no_source_rather_than_a_wrong_one(self):
        point = self.record("--commit", "0" * 40, "--source-path", "tools")
        self.assertNotIn("source", point)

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
