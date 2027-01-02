#!/usr/bin/env python3
"""The pre-bump check: a candidate ratchet is tried against histories already recorded.

The point of these tests is the one thing that makes the check worth running: a candidate that would
red a run a repository has already recorded comes back as a finding here, not as a red on that
repository's next push.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tools import ratchet_dry_run as dry  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
RATCHET = os.path.join(HERE, "..", "tools", "coverage_ratchet.py")


def point(run_id, statements, source="s1", scope="coverage-gate"):
    return {"run_id": run_id, "scope": scope, "source": source,
            "statements": statements, "branches": 50.0, "functions": 70.0, "lines": 80.0}


class DryRun(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.registry = os.path.join(self.dir, "projects.json")
        with open(self.registry, "w", encoding="utf-8") as handle:
            json.dump({"projects": [
                {"app": "one", "repo": "one", "public": True},
                {"app": "gone", "repo": "gone", "public": True},
                {"app": "hidden", "repo": "hidden", "public": False},
            ]}, handle)

    def history(self, repo, points):
        os.makedirs(os.path.join(self.dir, "hist", repo), exist_ok=True)
        with open(os.path.join(self.dir, "hist", repo, "coverage-history.json"), "w",
                  encoding="utf-8") as handle:
            json.dump({"points": points}, handle)

    def run_dry(self, ratchet=RATCHET):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dry.main(["--from-dir", os.path.join(self.dir, "hist"),
                             "--registry", self.registry, "--ratchet", ratchet])
        return code, out.getvalue(), err.getvalue()

    def candidate_without_tolerances(self):
        with open(RATCHET, encoding="utf-8") as handle:
            source = handle.read()
        start = source.index("def tolerance_sources(")
        end = source.index('"""', source.index('"""', start) + 3) + 3
        path = os.path.join(self.dir, "candidate.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(source[:end] + "\n    return {}" + source[end:])
        return path

    def test_a_history_that_passes_is_replayed_and_says_how_many_runs(self):
        self.history("one", [point("1", 60.0), point("2", 62.0)])
        code, said, _err = self.run_dry()
        self.assertEqual(0, code)
        self.assertIn("one", said)
        self.assertIn("PASS", said)
        self.assertIn("2 run(s) replayed", said)

    def test_a_candidate_that_would_red_a_recorded_run_is_a_finding(self):
        """Two points at one source move 2.00 by themselves; a third sits 1.00 under the floor. The
        ratchet as it is passes that run, and a candidate that drops the tolerance reds it - which is
        exactly the change this check exists to catch before eight repositories find it."""
        self.history("one", [point("1", 60.0), point("2", 62.0), point("3", 61.0)])
        code, said, _err = self.run_dry()
        self.assertEqual(0, code)
        self.assertIn("PASS", said)

        code, said, _err = self.run_dry(self.candidate_without_tolerances())
        self.assertEqual(1, code)
        self.assertIn("RED", said)
        self.assertIn("run 3", said)
        self.assertIn("would red on a run they have already recorded", said)

    def test_a_repository_with_no_history_file_is_not_a_pass(self):
        self.history("one", [point("1", 60.0)])
        code, said, _err = self.run_dry()
        self.assertIn("gone", said)
        self.assertIn("no history file", said)
        self.assertEqual(0, code)

    def test_nothing_judged_is_exit_two_not_a_pass(self):
        os.makedirs(os.path.join(self.dir, "hist"), exist_ok=True)
        code, _said, err = self.run_dry()
        self.assertEqual(2, code)
        self.assertIn("nothing was judged", err)

    def test_a_private_repository_is_not_judged_at_all(self):
        self.history("one", [point("1", 60.0)])
        self.history("hidden", [point("1", 60.0)])
        _code, said, _err = self.run_dry()
        self.assertNotIn("hidden", said)

    def test_a_candidate_missing_the_comparison_is_refused(self):
        path = os.path.join(self.dir, "empty.py")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("MEASURES = ()\n")
        code, _said, err = self.run_dry(path)
        self.assertEqual(2, code)
        self.assertIn("nothing can be judged", err)

    def test_a_point_the_gate_would_not_judge_is_not_replayed(self):
        """A point naming no scope sets no floor and is never held to one. Judging it anyway invents
        a red no run could have produced, and this tool did exactly that once."""
        self.history("one", [
            {"run_id": "1", "scope": "coverage-gate", "source": "s1", "statements": 60.0,
             "branches": 50.0, "functions": 70.0, "lines": 80.0},
            {"run_id": "2", "statements": 10.0, "branches": 5.0, "functions": 10.0, "lines": 10.0},
        ])
        code, said, _err = self.run_dry()
        self.assertEqual(0, code)
        self.assertIn("PASS", said)
        self.assertNotIn("RED", said)
        self.assertIn("1 run(s) replayed", said)


if __name__ == "__main__":
    unittest.main()
