#!/usr/bin/env python3
"""A point for an older commit is not written, and a point that cannot be placed is."""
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


class Place(unittest.TestCase):
    """The rule itself: behind is dropped, everything undecided is kept."""

    def setUp(self):
        self.calls = []
        self.answers = {}

    def fake_api(self, method, url, token, body=None):
        self.calls.append(url)
        for suffix, answer in self.answers.items():
            if url.endswith(suffix):
                if isinstance(answer, BaseException):
                    raise answer
                return answer
        raise AssertionError("unexpected call " + url)

    def setUp_api(self):
        real = appender.api
        appender.api = self.fake_api
        self.addCleanup(setattr, appender, "api", real)

    def test_a_point_behind_the_newest_recorded_commit_is_dropped(self):
        self.setUp_api()
        self.answers["/compare/bbbbbbb...aaaaaaa"] = {"status": "behind"}
        keep, dropped, notes = appender.place(
            [point("aaaaaaa", "1")],
            [point("bbbbbbb", "2", "2027-01-02T09:30:00Z")],
            "t",
            "https://api.github.com",
            "irvan-putra/x",
        )
        self.assertEqual(keep, [])
        self.assertEqual(dropped, [("aaaaaaa", "bbbbbbb")])
        self.assertEqual(notes, [])

    def test_a_point_for_the_newest_commit_is_kept(self):
        self.setUp_api()
        keep, dropped, _ = appender.place(
            [point("bbbbbbb", "2")],
            [point("bbbbbbb", "1", "2027-01-02T09:30:00Z")],
            "t",
            "https://api.github.com",
            "irvan-putra/x",
        )
        self.assertEqual([p["run_id"] for p in keep], ["2"])
        self.assertEqual(dropped, [])
        self.assertEqual(self.calls, [], "the same commit needs no compare")

    def test_a_point_ahead_of_the_newest_recorded_commit_is_kept(self):
        self.setUp_api()
        self.answers["/compare/bbbbbbb...ccccccc"] = {"status": "ahead"}
        keep, dropped, _ = appender.place(
            [point("ccccccc", "3")],
            [point("bbbbbbb", "2")],
            "t",
            "https://api.github.com",
            "irvan-putra/x",
        )
        self.assertEqual([p["run_id"] for p in keep], ["3"])
        self.assertEqual(dropped, [])

    def test_a_point_that_cannot_be_compared_is_written_with_a_note(self):
        self.setUp_api()
        self.answers["/compare/bbbbbbb...aaaaaaa"] = SystemExit(
            "record_coverage_point: GET failed: HTTP 500"
        )
        keep, dropped, notes = appender.place(
            [point("aaaaaaa", "1")],
            [point("bbbbbbb", "2")],
            "t",
            "https://api.github.com",
            "irvan-putra/x",
        )
        self.assertEqual([p["run_id"] for p in keep], ["1"])
        self.assertEqual(dropped, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("could not place aaaaaaa", notes[0])
        self.assertIn("writing it", notes[0])

    def test_a_diverged_history_keeps_the_point(self):
        self.setUp_api()
        self.answers["/compare/bbbbbbb...aaaaaaa"] = {"status": "diverged"}
        keep, dropped, notes = appender.place(
            [point("aaaaaaa", "1")],
            [point("bbbbbbb", "2")],
            "t",
            "https://api.github.com",
            "irvan-putra/x",
        )
        self.assertEqual([p["run_id"] for p in keep], ["1"])
        self.assertEqual(notes, [], "a rewritten history is a placement, not a doubt")

    def test_an_unknown_compare_status_is_written_with_a_note(self):
        self.setUp_api()
        self.answers["/compare/bbbbbbb...aaaaaaa"] = {"status": "unknown"}
        keep, _, notes = appender.place(
            [point("aaaaaaa", "1")],
            [point("bbbbbbb", "2")],
            "t",
            "https://api.github.com",
            "irvan-putra/x",
        )
        self.assertEqual([p["run_id"] for p in keep], ["1"])
        self.assertEqual(len(notes), 1)
        self.assertIn("compare said 'unknown'", notes[0])

    def test_a_point_with_no_commit_is_kept(self):
        self.setUp_api()
        p = point(None, "1")
        keep, dropped, notes = appender.place(
            [p], [point("bbbbbbb", "2")], "t", "https://api.github.com", "irvan-putra/x"
        )
        self.assertEqual(keep, [p])
        self.assertEqual(dropped, [])
        self.assertEqual(notes, [])

    def test_no_recorded_point_at_all_keeps_everything(self):
        self.setUp_api()
        p = point("aaaaaaa", "1")
        keep, dropped, notes = appender.place(
            [p], [], "t", "https://api.github.com", "irvan-putra/x"
        )
        self.assertEqual(keep, [p])
        self.assertEqual(dropped, [])
        self.assertEqual(notes, [])


class Main(unittest.TestCase):
    """Through main(): a stale point writes nothing and says why, and a good one is written."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.history = os.path.join(self.dir, "point.json")
        self.puts = []
        self.recorded = {"started": "2027-01-01", "points": [point("bbbbbbb", "2")]}
        self.status = "behind"
        self.raises = False
        real = appender.api
        appender.api = self.fake
        self.addCleanup(setattr, appender, "api", real)
        os.environ["GITHUB_TOKEN"] = "t"
        os.environ["GITHUB_REPOSITORY"] = "irvan-putra/x"
        self.addCleanup(os.environ.pop, "GITHUB_TOKEN", None)
        self.addCleanup(os.environ.pop, "GITHUB_REPOSITORY", None)
        self.addCleanup(os.environ.pop, "GITHUB_RUN_ID", None)

    def fake(self, method, url, token, body=None):
        if "/compare/" in url:
            if self.raises:
                raise SystemExit("record_coverage_point: GET failed: HTTP 500")
            return {"status": self.status}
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

    def test_a_stale_point_writes_nothing_and_says_why(self):
        self.write_point({"points": [point("aaaaaaa", "1")]})
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            code = appender.main(["--point", self.history, "--branch", "main"])
        self.assertEqual(code, 0)
        self.assertEqual(self.puts, [], "nothing written")
        self.assertIn("aaaaaaa is behind bbbbbbb", err.getvalue())
        self.assertIn("this run built an older commit", out.getvalue())

    def test_a_point_for_the_head_is_written(self):
        self.write_point({"points": [point("ccccccc", "3")]})
        self.status = "ahead"
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            code = appender.main(["--point", self.history, "--branch", "main"])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.puts), 1)
        written = json.loads(
            base64.b64decode(self.puts[0]["content"]).decode("utf-8")
        )
        self.assertEqual([p["run_id"] for p in written["points"]], ["2", "3"])

    def test_a_point_that_cannot_be_placed_is_written_and_the_doubt_is_logged(self):
        self.raises = True
        self.write_point({"points": [point("aaaaaaa", "1")]})
        err = io.StringIO()
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = appender.main(["--point", self.history, "--branch", "main"])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.puts), 1)
        self.assertIn("could not place aaaaaaa", err.getvalue())


if __name__ == "__main__":
    unittest.main()
