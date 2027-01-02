#!/usr/bin/env python3
"""The appender places a point through the recorder's rule, and says what it did.

The rule itself lives in tools/coverage_point.py and is tested there; these tests are about the
appender using it and about what reaches the history file.
"""
import base64
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from tools import record_coverage_point as appender  # noqa: E402


def point(commit, run_id, run_at="2027-01-02T09:00:00Z"):
    return {
        "run_id": run_id,
        "run_at": run_at,
        "commit": commit,
        "scope": "coverage-gate",
        "lines": 90.0,
        "lines_total": 100,
    }


class Main(unittest.TestCase):
    """Through main(): the verdict decides what is written, and the log says the rest."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.history = os.path.join(self.dir, "point.json")
        self.puts = []
        self.recorded = {"started": "2027-01-01", "points": [point("bbbbbbb", "2")]}
        self.verdict = ("behind", "")
        real = appender.api
        appender.api = self.fake
        self.addCleanup(setattr, appender, "api", real)
        real_placement = appender.placement
        appender.placement = self.fake_placement
        self.addCleanup(setattr, appender, "placement", real_placement)
        os.environ["GITHUB_TOKEN"] = "t"
        os.environ["GITHUB_REPOSITORY"] = "irvan-putra/x"
        self.addCleanup(os.environ.pop, "GITHUB_TOKEN", None)
        self.addCleanup(os.environ.pop, "GITHUB_REPOSITORY", None)

    def fake_placement(self, recorded, p, token, repo, api_url):
        self.assertIn("commit", p)
        self.assertEqual(token, "t")
        self.assertEqual(repo, "irvan-putra/x")
        return self.verdict

    def fake(self, method, url, token, body=None):
        if method == "GET" and "/contents/" in url:
            return {
                "content": base64.b64encode(
                    json.dumps(self.recorded).encode("utf-8")
                ).decode("ascii"),
                "sha": "filesha",
            }
        if method == "PUT":
            self.puts.append(body)
            return {}
        raise AssertionError("unexpected call " + method + " " + url)

    def write_point(self, payload):
        with open(self.history, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)

    def run_main(self):
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            code = appender.main(["--point", self.history, "--branch", "main"])
        return code, err.getvalue(), out.getvalue()

    def test_a_point_behind_the_newest_writes_nothing_and_says_why(self):
        self.write_point({"points": [point("aaaaaaa", "1")]})
        code, err, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.puts, [], "nothing written")
        self.assertIn("aaaaaaa is behind bbbbbbb", err)
        self.assertIn("this run built an older commit", out)

    def test_a_point_for_the_head_is_written(self):
        self.verdict = ("ahead", "")
        self.write_point({"points": [point("ccccccc", "3")]})
        code, _, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.puts), 1)
        written = json.loads(base64.b64decode(self.puts[0]["content"]).decode("utf-8"))
        self.assertEqual([p["run_id"] for p in written["points"]], ["2", "3"])

    def test_a_point_that_cannot_be_placed_is_written_and_the_doubt_is_logged(self):
        self.verdict = ("unknown", "compare said 'unknown'")
        self.write_point({"points": [point("aaaaaaa", "1")]})
        code, err, _ = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.puts), 1)
        self.assertIn("could not place aaaaaaa", err)
        self.assertIn("compare said 'unknown'", err)

    def test_a_run_already_recorded_is_left_alone(self):
        self.verdict = ("ahead", "")
        self.write_point({"points": [point("bbbbbbb", "2")]})
        code, _, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.puts, [])
        self.assertIn("already recorded", out)

    def test_no_uploaded_point_is_not_a_failure(self):
        code, _, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(self.puts, [])
        self.assertIn("uploaded no point", out)


if __name__ == "__main__":
    unittest.main()
