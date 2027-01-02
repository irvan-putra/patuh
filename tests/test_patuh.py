#!/usr/bin/env python3
"""Tests for patuh: approved icons must pass, known-bad cases must fail.

Fixtures include the actual rejected Tumbuh 0.1.0 icon and the approved
Kemas 0.2.3 icon, both extracted from their public release APKs. Synthetic
negatives are generated with the family's own pinned font and constants.

Run: python3 tests/test_patuh.py   (icon tests need pillow==12.3.0)
"""
import base64
import contextlib
import datetime
import io
import itertools
import hashlib
import collections
import json
import math
import os
import time
import pathlib
import shutil
import subprocess
import sys
import tempfile
import re
import unittest
from unittest import mock

from hypothesis import given
from hypothesis import strategies as st
import types
import urllib.error
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import patuh  # noqa: E402


def _no_network(req, *a, **k):
    """A test that reaches GitHub is a test whose result depends on a rate limit.

    Found 2026-12-26 19:22: the ai-declaration test passed all evening and then
    flipped to SKIP once this machine had spent its API budget. The socket is
    what is guarded, so a test that intercepts urlopen with its own fake keeps
    working, and anything that falls through to the real client fails loudly,
    naming the URL, instead of quietly depending on the network.
    """
    url = getattr(req, "full_url", req)
    raise AssertionError("a test reached the network: %s" % (url,))


patuh.urllib.request.urlopen = _no_network

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
FONT = os.path.join(os.path.dirname(__file__), "..", "fonts", "DejaVuSans-Bold.ttf")

with open(os.path.join(os.path.dirname(__file__), "..", "conventions.json")) as f:
    CONV = json.load(f)["icon_family"]


def results_by_id(rows):
    return {cid: ok for ok, cid, _ in rows}


def make_family_icon(version, strip=True, corner=0.2, art_outside=False):
    """Minimal re-render of the family pipeline: rounded square, bottom
    strip, badge text, one dot of art - same constants as the generator."""
    from PIL import Image, ImageDraw, ImageFont
    S = 768
    im = Image.new("RGBA", (S, S), (232, 243, 237, 255))
    d = ImageDraw.Draw(im)
    d.ellipse([S * .3, S * .3, S * .5, S * .5], fill=(58, 140, 100, 255))
    if art_outside:
        d.ellipse([S * .80, S * .02, S * .98, S * .20], fill=(58, 140, 100, 255))
    if strip:
        y0 = int(S * CONV["strip_top"])
        d.rectangle([0, y0, S, S], fill=(43, 55, 79, 255))
        f = ImageFont.truetype(FONT, int(S * CONV["text_size"]))
        d.text((S / 2, (y0 + S) / 2), version, font=f, fill=(255, 255, 255, 255), anchor="mm")
    if corner:
        from PIL import ImageChops
        m = Image.new("L", (S, S), 0)
        ImageDraw.Draw(m).rounded_rectangle([0, 0, S - 1, S - 1], radius=corner * S, fill=255)
        im.putalpha(ImageChops.multiply(im.getchannel("A"), m))
    return im.resize((192, 192), Image.LANCZOS)


def have_pillow():
    return patuh.pil()[0] == "ok"


@unittest.skipUnless(have_pillow(), "Pillow 12.3.0 not available")
class IconGeometry(unittest.TestCase):
    def test_approved_real_icon_passes(self):
        from PIL import Image
        rows = patuh.icon_pixel_checks(Image.open(os.path.join(FIX, "kemas-0.2.3-approved.png")),
                                       "0.2.3", CONV, FONT)
        for ok, cid, msg in rows:
            self.assertTrue(ok, "%s should pass: %s" % (cid, msg))

    def test_rejected_tumbuh_icon_fails(self):
        """The actual icon Irvan rejected: this suite must catch it."""
        from PIL import Image
        rows = patuh.icon_pixel_checks(Image.open(os.path.join(FIX, "tumbuh-0.1.0-rejected.png")),
                                       "0.1.0", CONV, FONT)
        by = results_by_id(rows)
        self.assertFalse(by["icon-strip"], "pill badge must fail the strip check")
        self.assertFalse(by["icon-corner"], "unbounded art must fail the corner check")

    def test_wrong_badge_version_fails(self):
        rows = patuh.icon_pixel_checks(make_family_icon("0.0.0"), "9.9.9", CONV, FONT)
        by = results_by_id(rows)
        self.assertFalse(by["icon-badge-version"], "stale badge text must fail")
        self.assertTrue(by["icon-strip-top"], "geometry itself is fine")
        self.assertTrue(by["icon-strip-width"], "geometry itself is fine")

    def test_one_digit_off_badge_fails(self):
        """The sapa incident shape: badge shows last release's version."""
        rows = patuh.icon_pixel_checks(make_family_icon("0.2.8"), "0.2.3", CONV, FONT)
        self.assertFalse(results_by_id(rows)["icon-badge-version"],
                         "a one-digit-stale badge must fail")

    def test_a_missing_pillow_skips_the_pixel_checks_by_name(self):
        saved = patuh._PIL
        self.addCleanup(lambda: setattr(patuh, "_PIL", saved))
        patuh._PIL = ("missing", None)
        rows = patuh.icon_pixel_checks(None, "1.0.0", CONV, FONT)
        self.assertEqual(rows, [(None, "icon-pixels", "SKIP: Pillow 12.3.0 not available")])

    def test_missing_strip_fails(self):
        rows = patuh.icon_pixel_checks(make_family_icon("1.0.0", strip=False), "1.0.0", CONV, FONT)
        self.assertFalse(results_by_id(rows)["icon-strip"])

    def test_square_corner_fails(self):
        rows = patuh.icon_pixel_checks(make_family_icon("1.0.0", corner=0), "1.0.0", CONV, FONT)
        self.assertFalse(results_by_id(rows)["icon-corner"])

    def test_art_outside_safe_circle_fails(self):
        rows = patuh.icon_pixel_checks(make_family_icon("1.0.0", art_outside=True), "1.0.0", CONV, FONT)
        self.assertFalse(results_by_id(rows)["icon-safe-circle"])


class Parsing(unittest.TestCase):
    def gradle(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".gradle", delete=False) as f:
            f.write(text)
        return patuh.parse_gradle(f.name)

    def test_plain(self):
        self.assertEqual(self.gradle('applicationId "com.vanipy.x"\nversionName "1.2.3"'),
                         ("com.vanipy.x", "1.2.3"))

    def test_groovy_property_default(self):
        self.assertEqual(self.gradle(
            "applicationId 'com.vanipy.x'\nversionName((project.findProperty('versionName') ?: '0.1.1') as String)"),
            ("com.vanipy.x", "0.1.1 (default)"))

    def test_kts_val_indirection(self):
        self.assertEqual(self.gradle(
            'val appVersionName = "0.1.1"\ndefaultConfig { versionName = appVersionName }'),
            (None, "0.1.1"))

    def test_a_version_indirection_with_no_definition_reads_as_nothing(self):
        # versionName = someProperty, and no val/def for someProperty anywhere:
        # the file states no version this reader can prove
        with tempfile.NamedTemporaryFile("w", suffix=".gradle", delete=False) as f:
            f.write('applicationId "com.vanipy.x"\nversionName = missingProperty\n')
        self.assertEqual(patuh.parse_gradle(f.name), ("com.vanipy.x", None))

    def test_manifest(self):
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as f:
            f.write('<manifest><uses-permission android:name="android.permission.CAMERA"/>'
                    '<application android:label="myapp" android:icon="@mipmap/ic_launcher"/></manifest>')
        perms, label, icon = patuh.manifest_facts(f.name)
        self.assertEqual(perms, ["android.permission.CAMERA"])
        self.assertEqual(label, "myapp")
        self.assertEqual(icon, "@mipmap/ic_launcher")

    def test_manifest_tools_remove_entries_are_not_permissions(self):
        with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as f:
            f.write('<manifest xmlns:tools="http://schemas.android.com/tools">'
                    '<uses-permission android:name="android.permission.WAKE_LOCK"\n'
                    '        tools:node="remove" />'
                    '<uses-permission android:name="android.permission.CAMERA"/>'
                    '<application android:label="myapp" android:icon="@mipmap/ic_launcher"/></manifest>')
        perms, label, icon = patuh.manifest_facts(f.name)
        self.assertEqual(perms, ["android.permission.CAMERA"])


class CurrentGallery(unittest.TestCase):
    def test_previous_build_does_not_shadow_available(self):
        current = {"name": "tumbuh", "version": "0.2.2", "state": "available"}
        old = {"name": "tumbuh", "version": "0.2.1", "state": "previous"}
        self.assertEqual(patuh.current_gallery_by_app([current, old])["tumbuh"], current)
        self.assertEqual(patuh.current_gallery_by_app([old, current])["tumbuh"], current)


class Checksums(unittest.TestCase):
    """GitHub's per-asset digest is the trusted checksum (Irvan, WhatsApp
    2026-11-23 13:54); family sidecars/SHA256SUMS are retired."""

    def asset(self, digest):
        return {"browser_download_url": "https://example.invalid/x.apk",
                "digest": digest}

    def test_digest_hex_extracted(self):
        self.assertEqual(patuh.asset_digest(self.asset("sha256:" + "a" * 64)), "a" * 64)

    def test_digest_uppercase_normalized(self):
        self.assertEqual(patuh.asset_digest(self.asset("sha256:" + "A" * 64)), "a" * 64)

    def test_missing_digest(self):
        self.assertIsNone(patuh.asset_digest(self.asset("")))

    def test_wrong_algorithm(self):
        self.assertIsNone(patuh.asset_digest(self.asset("sha1:" + "a" * 40)))

    def test_malformed_hex(self):
        self.assertIsNone(patuh.asset_digest(self.asset("sha256:nothex")))


class SidecarTests(unittest.TestCase):
    def test_sidecars_found(self):
        self.assertEqual(patuh.release_sidecars(["a-v1.apk", "a-v1.apk.sha256", "SHA256SUMS"]), ["SHA256SUMS", "a-v1.apk.sha256"])

    def test_apk_only_is_clean(self):
        self.assertEqual(patuh.release_sidecars(["a-v1.apk"]), [])


class DefaultBranchTests(unittest.TestCase):
    RULE = {"expected": "main"}

    def rows(self, repos):
        r = patuh.Report()
        patuh.check_default_branch(r, repos, self.RULE)
        return r.rows

    def test_all_main_passes(self):
        rows = self.rows([{"name": "a", "default_branch": "main"}, {"name": "b", "default_branch": "main"}])
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_gh_pages_and_master_fail(self):
        rows = self.rows([{"name": "old-pages", "default_branch": "gh-pages"}, {"name": "old", "default_branch": "master"},
                          {"name": "ok", "default_branch": "main"}])
        fails = [row[0] for row in rows if row[1] == patuh.FAIL]
        self.assertEqual(sorted(fails), ["old", "old-pages"])
        self.assertFalse(any(row[1] == patuh.PASS for row in rows))

    def test_fork_with_other_branch_fails(self):
        rows = self.rows([{"name": "some-fork", "default_branch": "3.14"}, {"name": "ok", "default_branch": "main"}])
        self.assertEqual([row[0] for row in rows if row[1] == patuh.FAIL], ["some-fork"])

    def test_latest_release_reads_the_list_through_the_api(self):
        saved = patuh.api_get
        self.addCleanup(lambda: setattr(patuh, "api_get", saved))
        seen = {}

        def api_get(url):
            seen["url"] = url
            return [{"tag_name": "v0.1.8", "draft": False},
                    {"tag_name": "v0.2.0", "draft": True}]

        patuh.api_get = api_get
        self.assertEqual(patuh.latest_release("me", "a")["tag_name"], "v0.1.8",
                         "a draft release is never the latest one anyone can download")
        self.assertIn("/repos/me/a/releases", seen["url"])


class ForkNameTests(unittest.TestCase):
    RULE = {"owner": "me"}

    def run_check(self, repos, parents, projects=()):
        def get(url):
            name = url.rsplit("/", 1)[1]
            v = parents[name]
            if isinstance(v, Exception):
                raise v
            return {"parent": {"name": v}}
        r = patuh.Report()
        patuh.check_fork_names(r, list(projects), repos, self.RULE, get=get)
        return r.rows

    def test_different_names_pass(self):
        rows = self.run_check([{"name": "a", "fork": True}, {"name": "x", "fork": False}], {"a": "b"})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_same_name_fails_even_with_other_case(self):
        rows = self.run_check([{"name": "Animate", "fork": True}, {"name": "ok", "fork": True}],
                              {"Animate": "animate", "ok": "other"})
        self.assertEqual([row[0] for row in rows if row[1] == patuh.FAIL], ["Animate"])
        self.assertFalse(any(row[1] == patuh.PASS for row in rows))

    def test_a_registered_project_that_is_not_a_fork_is_passed_over(self):
        # the registry pass only judges forks: an ordinary repository's name is
        # not compared with anybody's upstream, and no row is emitted for it
        rows = self.run_check([], {}, projects=[{"repo": "plain"}])
        self.assertEqual([row[0] for row in rows], ["(registry)"],
                         "only the summary: a project that is not a fork gets no row of its own")

    def test_a_registered_project_whose_fork_name_matches_its_upstream_fails(self):
        # the check runs twice: over the live listing, and over the registry, so a
        # repository missing from the listing is still judged by its own entry
        rows = self.run_check([], {"a": "a"}, projects=[{"repo": "a", "fork": True}])
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])
        self.assertIn("rename the fork", rows[0][3])

    def test_unreadable_upstream_fails_closed(self):
        rows = self.run_check([{"name": "a", "fork": True}], {"a": OSError("rate limited")})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])

    def test_missing_parent_field_fails_closed(self):
        r = patuh.Report()
        patuh.check_fork_names(r, [], [{"name": "a", "fork": True}], self.RULE, get=lambda u: {})
        self.assertEqual([row[1] for row in r.rows], [patuh.FAIL])

    def test_private_fork_is_excluded(self):
        rows = self.run_check([], {"p": "P"}, [{"repo": "p", "fork": True, "visibility": "private"}])
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])
        self.assertIn("excluded", rows[0][3])

    def test_private_fork_is_never_read(self):
        rows = self.run_check([], {"p": OSError("would 404 without access")},
                              [{"repo": "p", "fork": True, "visibility": "private"}])
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])

    def test_public_fork_missing_from_listing_still_fails_closed(self):
        rows = self.run_check([], {"p": OSError("404")}, [{"repo": "p", "fork": True}])
        self.assertEqual([row[0:2] for row in rows], [("p", patuh.FAIL)])

    def test_a_registered_entry_the_listing_already_carried_is_not_judged_twice(self):
        """The registry loop only reaches forks the listing did not: a fork seen
        in the listing, and a registered entry that is not a fork, are stepped
        over rather than checked a second time."""
        rows = self.run_check([{"name": "a", "fork": True}], {"a": "b"},
                              projects=[{"repo": "a", "fork": True}, {"repo": "n", "fork": False}])
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_two_registered_forks_are_both_judged(self):
        rows = self.run_check([], {"a": "z", "b": "y"},
                              projects=[{"repo": "a", "fork": True}, {"repo": "b", "fork": True}])
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("2 public forks", rows[0][3])

    def test_registry_stores_no_upstream_names(self):
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "projects.json")
        with open(path, encoding="utf-8") as f:
            for entry in json.load(f)["projects"]:
                self.assertNotIn("upstream_repo", entry)


class UpstreamContactTests(unittest.TestCase):
    RULE = {"owner": "me", "allow": [
        {"upstream": "up/one", "kind": "pull_request", "number": 7, "approved": "he asked"},
        {"upstream": "up/one", "kind": "issue", "number": 9, "approved": "he asked"}]}

    def run_check(self, projects, payload):
        def get(url):
            if isinstance(payload, Exception):
                raise payload
            return payload
        r = patuh.Report()
        patuh.check_upstream_contact(r, list(projects), self.RULE, get=get)
        return r.rows

    def test_only_the_approved_items_pass(self):
        rows = self.run_check([{"repo": "f", "upstream": "up/one"}],
                              [{"number": 7, "title": "a", "pull_request": {}},
                               {"number": 9, "title": "b"}])
        self.assertEqual(rows[0][0:2], ("f", patuh.PASS))

    def test_an_unapproved_item_fails(self):
        rows = self.run_check([{"repo": "f", "upstream": "up/one"}],
                              [{"number": 7, "title": "a", "pull_request": {}},
                               {"number": 12, "title": "sneaked in"}])
        self.assertEqual(rows[0][0:2], ("f", patuh.FAIL))
        self.assertIn("12", rows[0][3])

    def test_an_unreadable_upstream_is_reported_not_failed(self):
        rows = self.run_check([{"repo": "f", "upstream": "up/private"}], OSError("HTTP Error 404"))
        self.assertEqual(rows[0][0:2], ("f", patuh.INFO))

    def test_the_comment_gap_is_always_reported(self):
        rows = self.run_check([{"repo": "f", "upstream": "up/one"}], [])
        self.assertTrue(any("comments" in row[3] for row in rows if row[0] == "(registry)"))

    def test_a_fork_without_an_upstream_is_not_checked(self):
        rows = self.run_check([{"repo": "f"}], [])
        self.assertFalse(any(row[0] == "f" for row in rows))


class AIDeclarationTests(unittest.TestCase):
    RULE = {"owner": "me", "path": "AI-DECLARATION.md",
            "exempt": {"own-words": "the owner's own words"}}

    def run_check(self, repos, files, projects=()):
        def get(url):
            name = url.split("/repos/")[1].split("/")[1]
            v = files.get(name)
            if isinstance(v, Exception):
                raise v
            if v is None:
                raise OSError("HTTP Error 404: Not Found")
            return {"path": v}
        r = patuh.Report()
        patuh.check_ai_declaration(r, list(projects), repos, self.RULE, get=get)
        return r.rows

    def test_repo_with_the_file_passes(self):
        rows = self.run_check([{"name": "a"}], {"a": "AI-DECLARATION.md"})
        self.assertEqual(rows[0][0:2], ("a", patuh.PASS))
        self.assertEqual(rows[-1][0:2], ("(registry)", patuh.PASS))

    def test_missing_file_fails(self):
        rows = self.run_check([{"name": "a"}, {"name": "b"}], {"a": "AI-DECLARATION.md"})
        self.assertEqual([row[0] for row in rows if row[1] == patuh.FAIL], ["b"])
        self.assertFalse(any(row[0] == "(registry)" and row[1] == patuh.PASS for row in rows))

    def test_unreadable_file_fails_closed(self):
        rows = self.run_check([{"name": "a"}], {"a": OSError("rate limited")})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])

    def test_a_fork_with_no_parent_name_is_checked_the_ordinary_way(self):
        # unmodified_fork compares the head with the upstream's, so a fork whose metadata
        # names no parent cannot be judged unmodified: it answers no and the ordinary
        # declaration check runs, rather than the fork being passed over on a guess.
        self.assertEqual(patuh.unmodified_fork("a", "me", lambda url: {"fork": True}),
                         (False, ""))

    def test_a_commits_read_that_fails_is_checked_the_ordinary_way(self):
        # the same rule for a read that fails: a fork that cannot be checked is checked the
        # ordinary way, which is the answer that never lets work through unexamined.
        def get(url):
            if "/commits?per_page=1" in url:
                raise OSError("rate limited")
            return {"fork": True, "parent": {"full_name": "up/a"}}
        self.assertEqual(patuh.unmodified_fork("a", "me", get), (False, ""))

    def test_empty_contents_response_fails_closed(self):
        r = patuh.Report()
        patuh.check_ai_declaration(r, [], [{"name": "a"}], self.RULE, get=lambda u: {})
        self.assertEqual([row[1] for row in r.rows], [patuh.FAIL])

    def test_an_unmodified_fork_is_exempt_and_says_why(self):
        # main, 2026-12-30 07:42: petak is a fork of cyharyanto/recipe-for-buildings whose
        # every commit is the upstream author's, so there is no owner work for a declaration
        # to be about. The exemption is named in the run's own output rather than applied
        # quietly, and it disappears the moment the owner commits.
        def get(url):
            if url.endswith("/contents/AI-DECLARATION.md"):
                raise OSError("HTTP Error 404: Not Found")
            if url.endswith("/repos/me/petak"):
                return {"fork": True, "parent": {"full_name": "up/recipe"}}
            if "/commits?per_page=1" in url:
                return [{"sha": "abc1234", "author": {"login": "someone"},
                         "commit": {"author": {"email": "someone@example.com"}}}]
            if url.endswith("/repos/up/recipe/commits/abc1234"):
                return {"sha": "abc1234"}
            raise OSError("HTTP Error 404: Not Found")
        r = patuh.Report()
        patuh.check_ai_declaration(r, [], [{"name": "petak"}], self.RULE, get=get)
        rows = [row for row in r.rows if row[0] == "petak"]
        self.assertEqual(rows[0][1], patuh.PASS)
        self.assertIn("unmodified fork of up/recipe", rows[0][3])
        self.assertTrue(any(row[0] == "(registry)" and row[1] == patuh.INFO
                            and "petak" in row[3] for row in r.rows),
                        "the exemption is named, not silent")

    def test_a_fork_the_owner_has_committed_to_is_not_exempt(self):
        def get(url):
            if url.endswith("/contents/AI-DECLARATION.md"):
                raise OSError("HTTP Error 404: Not Found")
            if url.endswith("/repos/me/petak"):
                return {"fork": True, "parent": {"full_name": "up/recipe"}}
            if "/commits?per_page=1" in url:
                return [{"sha": "def5678", "author": {"login": "me"},
                         "commit": {"author": {"email": "irvan.putra@gmail.com"}}}]
            raise OSError("HTTP Error 404: Not Found")
        r = patuh.Report()
        patuh.check_ai_declaration(r, [], [{"name": "petak"}], self.RULE, get=get)
        self.assertEqual([row[1] for row in r.rows if row[0] == "petak"], [patuh.FAIL])

    def test_a_fork_with_its_own_commit_on_top_is_not_exempt(self):
        # The head is not an upstream commit, so something was committed on top of it.
        def get(url):
            if url.endswith("/contents/AI-DECLARATION.md"):
                raise OSError("HTTP Error 404: Not Found")
            if url.endswith("/repos/me/petak"):
                return {"fork": True, "parent": {"full_name": "up/recipe"}}
            if "/commits?per_page=1" in url:
                return [{"sha": "fff0000", "author": {"login": "someone"},
                         "commit": {"author": {"email": "someone@example.com"}}}]
            raise OSError("HTTP Error 404: Not Found")
        r = patuh.Report()
        patuh.check_ai_declaration(r, [], [{"name": "petak"}], self.RULE, get=get)
        self.assertEqual([row[1] for row in r.rows if row[0] == "petak"], [patuh.FAIL])

    def test_exempt_repo_passes_with_its_reason(self):
        rows = self.run_check([{"name": "own-words"}], {})
        self.assertEqual([row[1] for row in rows], [patuh.PASS, patuh.PASS])
        self.assertIn("own words", rows[0][3])

    def test_a_silent_fork_is_checked_even_when_it_is_exempt(self):
        rows = self.run_check([{"name": "own-words"}], {"own-words": "AI-DECLARATION.md"},
                              projects=[{"repo": "own-words", "ai_stance": {"group": "silent", "allows": "nothing"}}])
        self.assertEqual(rows[0][0:2], ("own-words", patuh.FAIL))

    def test_silent_fork_must_carry_no_declaration(self):
        rows = self.run_check([{"name": "quiet"}, {"name": "quiet-ok"}],
                              {"quiet": "AI-DECLARATION.md"},
                              projects=[{"repo": "quiet", "ai_stance": {"group": "silent", "allows": "nothing"}},
                                        {"repo": "quiet-ok", "ai_stance": {"group": "silent", "allows": "nothing"}}])
        self.assertEqual([row[0] for row in rows if row[1] == patuh.FAIL], ["quiet"])
        self.assertTrue(any(row[0] == "quiet-ok" and row[1] == patuh.PASS for row in rows))

    def test_unknown_fork_still_needs_its_declaration(self):
        rows = self.run_check([{"name": "unsure"}], {},
                              projects=[{"repo": "unsure", "ai_stance": {"group": "unknown", "allows": "ours here"}}])
        self.assertEqual([row[0] for row in rows if row[1] == patuh.FAIL], ["unsure"])

    def test_open_fork_with_its_declaration_passes(self):
        rows = self.run_check([{"name": "loud"}], {"loud": "AI-DECLARATION.md"},
                              projects=[{"repo": "loud", "ai_stance": {"group": "open", "allows": "ours here"}}])
        self.assertEqual([row[1] for row in rows], [patuh.PASS, patuh.PASS])

    def test_private_repo_is_outside_the_listing(self):
        rows = self.run_check([], {}, [{"repo": "p", "visibility": "private"}])
        self.assertTrue(any(row[0:2] == ("p", patuh.INFO) for row in rows))

    def test_rule_covers_every_owner_repo_except_the_named_exemptions(self):
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "conventions.json")
        with open(path, encoding="utf-8") as f:
            rule = json.load(f)["ai_declaration"]
        self.assertEqual(rule["path"], "AI-DECLARATION.md")
        self.assertTrue(rule["exempt"], "exemptions must carry their reasons")
        for name, reason in rule["exempt"].items():
            self.assertTrue(reason.strip(), "%s has no reason" % name)


class CommitIdentityTests(unittest.TestCase):
    """An identity nobody owns fails; his, a recorded third party's and a bot's never do."""
    RULE = patuh.DEFAULT_COMMIT_IDENTITY

    def run_check(self, repos, logs, recorded=None):
        def log(owner, repo, workdir):
            v = logs.get(repo)
            if isinstance(v, Exception):
                raise v
            return v or []
        recorded = recorded or {}

        def contributors(repo):
            v = recorded.get(repo, set())
            if isinstance(v, Exception):
                raise v
            return v
        r = patuh.Report()
        patuh.check_commit_identity(r, repos, self.RULE, "/tmp/none", log=log,
                                    contributors=contributors,
                                    branches=lambda workdir, repo, sha: ["main"])
        return r.rows

    @staticmethod
    def c(sha, an="irvan-putra", ae="irvan.putra@gmail.com", cn="irvan-putra",
          ce="irvan.putra@gmail.com", date="2026-12-18T10:00:00+07:00"):
        return {"sha": sha, "author": (an, ae), "committer": (cn, ce), "date": date}

    def test_the_owner_alone_passes(self):
        rows = self.run_check([{"name": "a"}], {"a": [self.c("a1"), self.c("a2")]})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("no unowned identity in 2 commits across 1 repositories", rows[0][3])

    def test_both_approved_name_forms_pass(self):
        rows = self.run_check([{"name": "a"}],
                              {"a": [self.c("a1"), self.c("a2", an="Irvan Putra")]})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_placeholder_author_fails_and_names_the_address(self):
        rows = self.run_check([{"name": "bendang"}],
                              {"bendang": [self.c("b1", "Instinct Agent", "agent@instinct.com"),
                                           self.c("b2", "Instinct Agent", "agent@instinct.com"),
                                           self.c("b3")]})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL, patuh.FAIL])
        self.assertIn("author Instinct Agent <agent@instinct.com> on 2 of 3 commits", rows[0][3])
        self.assertIn("newest b1", rows[0][3])
        self.assertIn("on main", rows[0][3])
        self.assertIn("irvan.putra@gmail.com", rows[0][3])
        self.assertEqual(rows[1][0], "(registry)")

    def test_placeholder_committer_fails_even_when_the_author_is_the_owner(self):
        rows = self.run_check([{"name": "bayang"}],
                              {"bayang": [self.c("c1", cn="Instinct Agent", ce="agent@instinct.com")]})
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("committer Instinct Agent <agent@instinct.com> on 1 of 1 commits", rows[0][3])

    def test_the_invented_address_fails(self):
        rows = self.run_check([{"name": "kaji"}],
                              {"kaji": [self.c("k1", "Irvan Putra", "irvan@vanipy.com")]})
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("irvan@vanipy.com", rows[0][3])

    def test_a_shape_the_blacklist_never_named_still_fails(self):
        """The three that the old list missed, one test each."""
        for who, email in (("Instinct", "agent@instinct.local"),
                           ("bendang", "dev@vanipy.com"),
                           ("singgah", "singgah@users.noreply.github.com"),
                           ("singgah-bot", "singgah@users.noreply.github.com")):
            rows = self.run_check([{"name": "r"}], {"r": [self.c("x1", who, email)]})
            self.assertEqual(rows[0][1], patuh.FAIL, "%s <%s> should fail" % (who, email))
            self.assertIn(email, rows[0][3])

    def test_the_message_says_how_to_record_a_real_contributor(self):
        rows = self.run_check([{"name": "a"}],
                              {"a": [self.c("a1", "Someone", "someone@example.org")]})
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("CONTRIBUTORS", rows[0][3])

    def test_the_people_the_repository_records_pass(self):
        rows = self.run_check([{"name": "sapi"}],
                              {"sapi": [self.c("s1", "Adithya Rowi", "adithyarowi@gmail.com"),
                                        self.c("s2", "Claude", "noreply@anthropic.com"),
                                        self.c("s3", "GitHub", "noreply@github.com"),
                                        self.c("s4", "dependabot[bot]",
                                               "49699333+dependabot[bot]@users.noreply.github.com"),
                                        self.c("s5", "github-actions[bot]",
                                               "41898282+github-actions[bot]@users.noreply.github.com")]},
                              recorded={"sapi": {"adithyarowi@gmail.com",
                                                 "noreply@anthropic.com"}})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_a_person_recorded_in_another_repository_still_fails(self):
        """The lists are per repository: recording somebody in adaptek says
        nothing about a commit in bendang."""
        rows = self.run_check([{"name": "bendang"}],
                              {"bendang": [self.c("b1", "Sofian Hadiwijaya",
                                                  "me.sofian.hadiwijaya@gmail.com")]},
                              recorded={"adaptek": {"me.sofian.hadiwijaya@gmail.com"}})
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("me.sofian.hadiwijaya@gmail.com", rows[0][3])

    def test_an_unreadable_contributors_fails_closed(self):
        rows = self.run_check([{"name": "a"}], {"a": [self.c("a1")]},
                              recorded={"a": OSError("rate limited")})
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("not proven either way", rows[0][3])

    def test_contributors_in_reads_the_address_field_only(self):
        text = ("# a note naming someone@example.org in prose\n"
                "N: Someone\nE: someone@example.org\nD: a pull request\n")
        self.assertEqual(patuh.contributors_in(text), {"someone@example.org"})
        self.assertEqual(patuh.contributors_in("# nobody yet\n"), set())

    def test_a_fork_is_skipped_because_its_history_is_upstreams(self):
        rows = self.run_check([{"name": "senyap", "fork": True}],
                              {"senyap": [self.c("s1", "link2xt", "link2xt@testrun.org")]})
        self.assertEqual(rows[0][1], patuh.PASS)
        self.assertIn("1 forks skipped", rows[0][3])

    def test_unreadable_history_fails_closed(self):
        rows = self.run_check([{"name": "a"}, {"name": "b"}],
                              {"a": [self.c("a1")], "b": OSError("rate limited")})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])
        self.assertIn("not proven either way", rows[0][3])

    def test_empty_repository_is_a_skip_not_a_pass(self):
        rows = self.run_check([{"name": "a"}], {"a": []})
        self.assertEqual([row[1] for row in rows], [patuh.SKIP, patuh.PASS])
        self.assertIn("1 empty repositories", rows[1][3])

    def test_a_dirty_repository_never_reads_as_a_registry_pass(self):
        rows = self.run_check([{"name": "a"}, {"name": "b"}],
                              {"a": [self.c("a1", "Instinct Agent", "agent@instinct.com")],
                               "b": [self.c("b1")]})
        self.assertFalse(any(row[0] == "(registry)" and row[1] == patuh.PASS for row in rows))


class HookPinTests(unittest.TestCase):
    """Every repository pins the same cetakan commit, and the digests hash the hooks there."""
    RULE = patuh.DEFAULT_COMMIT_IDENTITY

    def setUp(self):
        self.hooks = {p: ("canonical %s\n" % p).encode() for p in self.RULE["hook_paths"]}
        self.pin = ("REF=%s PRE_COMMIT=%s PRE_PUSH=%s\n"
                    % ("3c4ea725ebc96e3043f377973ec4c48448e1d861",
                       hashlib.sha256(self.hooks[self.RULE["hook_paths"][0]]).hexdigest(),
                       hashlib.sha256(self.hooks[self.RULE["hook_paths"][1]]).hexdigest()))

    @staticmethod
    def contents(body):
        return {"path": "x", "encoding": "base64",
                "content": base64.b64encode(body).decode()}

    def run_check(self, repos, files):
        files = dict(files)

        def get(url):
            path = url.rsplit("/contents/", 1)[-1]
            repo = None
            if "?ref=" in path:
                path, ref = path.split("?ref=", 1)
                if ref != "3c4ea725ebc96e3043f377973ec4c48448e1d861":
                    raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            for name in list(files):
                if "/%s/" % name in url:
                    repo = name
                    break
            body = files.get(repo, {}).get(path)
            if body is None:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return self.contents(body)

        r = patuh.Report()
        patuh.check_hook_pins(r, repos, self.RULE, get=get)
        return r.rows

    def files(self, *others):
        out = {"cetakan": {"ci/hooks.pin": self.pin.encode()}}
        out["cetakan"].update({p: b for p, b in self.hooks.items()})
        for name in others:
            out[name] = {"ci/hooks.pin": self.pin.encode()}
        return out

    def test_a_family_on_one_pin_passes(self):
        rows = self.run_check([{"name": "a"}, {"name": "cetakan"}], self.files("a"))
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("3c4ea725", rows[0][3])

    def test_a_repository_on_an_older_pin_fails(self):
        f = self.files("a")
        f["a"]["ci/hooks.pin"] = (
            "REF=%s PRE_COMMIT=%s PRE_PUSH=%s\n"
            % ("a858599d0476c5995edaddd8a8c9a7e8e4b08c32",
               hashlib.sha256(self.hooks[self.RULE["hook_paths"][0]]).hexdigest(),
               hashlib.sha256(self.hooks[self.RULE["hook_paths"][1]]).hexdigest())).encode()
        rows = self.run_check([{"name": "a"}, {"name": "cetakan"}], f)
        self.assertEqual(rows[0][0], "a")
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("a858599d", rows[0][3])

    def test_a_digest_that_does_not_hash_the_hook_fails(self):
        f = self.files("a")
        f["cetakan"]["ci/hooks.pin"] = (
            "REF=%s PRE_COMMIT=%s PRE_PUSH=%s\n"
            % ("3c4ea725ebc96e3043f377973ec4c48448e1d861", "0" * 64,
               hashlib.sha256(self.hooks[self.RULE["hook_paths"][1]]).hexdigest())).encode()
        rows = self.run_check([{"name": "a"}, {"name": "cetakan"}], f)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("parted", rows[0][3])

    def test_a_hook_missing_at_the_pinned_commit_fails(self):
        f = self.files("a")
        del f["cetakan"][self.RULE["hook_paths"][1]]
        rows = self.run_check([{"name": "a"}, {"name": "cetakan"}], f)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("nobody can fetch", rows[0][3])

    def test_a_repository_with_no_pin_fails(self):
        f = self.files("a")
        del f["a"]["ci/hooks.pin"]
        rows = self.run_check([{"name": "a"}, {"name": "cetakan"}], f)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("missing or unreadable", rows[0][3])

    def test_a_pin_nobody_can_read_fails(self):
        f = self.files("a")
        f["cetakan"]["ci/hooks.pin"] = b"the hooks are the ones in cetakan\n"
        rows = self.run_check([{"name": "a"}, {"name": "cetakan"}], f)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("does not name a ref", rows[0][3])

    def test_a_rule_naming_the_wrong_number_of_hooks_is_a_skip(self):
        # the check reads one pre-commit and one pre-push hook; a rule that names
        # another number is not something it can compare, and it says so
        rule = dict(self.RULE, hook_paths=["ci/hooks/pre-commit"])
        r = patuh.Report()
        patuh.check_hook_pins(r, [{"name": "a"}], rule, get=lambda url: self.contents(b""))
        self.assertEqual([row[1] for row in r.rows], [patuh.SKIP])
        self.assertIn("the rule names 1", r.rows[0][3])

    def test_a_pin_read_without_base64_content_fails(self):
        r = patuh.Report()
        patuh.check_hook_pins(r, [{"name": "a"}], self.RULE,
                              get=lambda url: {"path": "x", "encoding": "none"})
        self.assertEqual([row[1] for row in r.rows], [patuh.FAIL])
        self.assertIn("nothing can be compared to it", r.rows[0][3])

    def test_a_fork_is_outside_the_check(self):
        rows = self.run_check([{"name": "cetakan"}, {"name": "f", "fork": True}], self.files())
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("1 forks", rows[0][3])

    def test_a_private_repository_is_outside_the_pin_check(self):
        rows = self.run_check([{"name": "cetakan"}, {"name": "p", "private": True}], self.files())
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("1 private repositories outside", rows[0][3])


class PushGuardTests(unittest.TestCase):
    """Every repository carries patuh's own guard files, byte for byte, and its own CONTRIBUTORS."""
    RULE = patuh.DEFAULT_COMMIT_IDENTITY

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        for p in self.RULE["guard_paths"]:
            path = os.path.join(self.dir, p)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write("canonical %s\n" % p)

    @staticmethod
    def contents(body):
        import base64
        return {"path": "x", "encoding": "base64",
                "content": base64.b64encode(body.encode()).decode()}

    def run_check(self, repos, bodies):
        bodies = dict(bodies)
        bodies.setdefault("CONTRIBUTORS", "canonical contributors\n")

        def get(url):
            path = url.rsplit("/contents/", 1)[-1]
            body = bodies.get(path)
            if body is None:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return self.contents(body)
        r = patuh.Report()
        patuh.check_push_guard(r, repos, self.RULE, self.dir, get=get)
        return r.rows

    def canonical(self):
        out = {}
        for p in self.RULE["guard_paths"]:
            with open(os.path.join(self.dir, p), encoding="utf-8") as f:
                out[p] = f.read()
        return out

    def test_matching_copies_pass(self):
        rows = self.run_check([{"name": "a"}], self.canonical())
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("byte-identical", rows[0][3])

    def test_a_drifted_copy_fails_and_names_the_tool(self):
        bodies = self.canonical()
        bodies["ci/push.sh"] = "an older copy\n"
        rows = self.run_check([{"name": "a"}], bodies)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("ci/push.sh differs", rows[0][3])
        self.assertIn("sync_push_guard.py", rows[0][3])

    def test_a_missing_copy_fails(self):
        bodies = self.canonical()
        del bodies["ci/push.sh"]
        rows = self.run_check([{"name": "a"}], bodies)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("missing or unreadable", rows[0][3])

    def test_the_installer_and_the_pin_are_guarded(self):
        paths = patuh.DEFAULT_COMMIT_IDENTITY["guard_paths"]
        self.assertIn("ci/install-hooks.sh", paths)
        self.assertIn("ci/hooks.pin", paths)

    def test_the_identity_guard_is_installed_rather_than_copied(self):
        """The guard is not a copy any more: it exists once, in cetakan, and a repository commits
        only the installer that fetches it. So it is not in guard_paths, and what patuh carries is
        the installer, which names cetakan's guard and refuses to install anything else
        (Irvan, 1 January 2027: a stamp "is still hash and pin", and comparing copies byte for byte
        "is also a recipe for disaster")."""
        self.assertNotIn("ci/pre-push-identity.sh", patuh.DEFAULT_COMMIT_IDENTITY["guard_paths"])
        self.assertNotIn("ci/git-identity.sh", patuh.DEFAULT_COMMIT_IDENTITY["guard_paths"])
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "conventions.json"), encoding="utf-8") as f:
            paths = json.load(f)["commit_identity"]["guard_paths"]
        self.assertNotIn("ci/pre-push-identity.sh", paths)
        self.assertNotIn("ci/git-identity.sh", paths)
        with open(os.path.join(root, "ci", "install-push-guard.sh"), encoding="utf-8") as f:
            installer = f.read()
        self.assertIn("cetakan/main/ci/pre-push-identity.sh", installer)
        self.assertIn("pre-push: refusing the push", installer)

    def test_a_missing_hook_pin_fails(self):
        bodies = self.canonical()
        del bodies["ci/hooks.pin"]
        rows = self.run_check([{"name": "a"}], bodies)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("ci/hooks.pin", rows[0][3])

    def test_a_missing_installer_fails(self):
        bodies = self.canonical()
        del bodies["ci/install-hooks.sh"]
        rows = self.run_check([{"name": "a"}], bodies)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("ci/install-hooks.sh", rows[0][3])

    def test_a_missing_contributors_fails(self):
        bodies = self.canonical()
        bodies["CONTRIBUTORS"] = None
        rows = self.run_check([{"name": "a"}], bodies)
        self.assertEqual(rows[0][1], patuh.FAIL)
        self.assertIn("CONTRIBUTORS missing or unreadable", rows[0][3])

    def test_a_repositorys_own_contributors_are_not_compared(self):
        """Two repositories may record different people: only the guard files
        are byte-identical, the list of people is each repository's own."""
        bodies = self.canonical()
        bodies["CONTRIBUTORS"] = "canonical contributors\nN: Someone\nE: someone@example.org\n"
        rows = self.run_check([{"name": "a"}], bodies)
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_a_response_without_base64_content_is_a_failure_not_a_pass(self):
        # the API can answer with a path and no content (a submodule, a directory,
        # or a truncated reply); that is not a file anyone can compare
        r = patuh.Report()
        patuh.check_push_guard(r, [{"name": "a"}], self.RULE, self.dir,
                               get=lambda url: {"path": "x", "encoding": "none"})
        self.assertEqual([row[1] for row in r.rows if row[0] == "a"],
                         [patuh.FAIL] * len(self.RULE["guard_paths"]) + [patuh.FAIL])
        self.assertIn("no base64 content in the response", r.text())

    def test_forks_and_private_repositories_are_outside(self):
        rows = self.run_check([{"name": "f", "fork": True}, {"name": "p", "private": True}], {})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("1 forks and 1 private", rows[0][3])

    def test_the_offline_reader_replaces_the_api(self):
        """The release gate reads the candidate checkout it already has: with a
        reader answering, no request is made for any guard file."""
        def reader(name, path):
            if path == "CONTRIBUTORS":
                return b"canonical contributors\n"
            with open(os.path.join(self.dir, path), "rb") as f:
                return f.read()

        def no_api(url):
            raise AssertionError("the API was called: %s" % url)

        r = patuh.Report()
        patuh.check_push_guard(r, [{"name": "a"}], self.RULE, self.dir,
                               get=no_api, reader=reader)
        self.assertEqual([row[1] for row in r.rows], [patuh.PASS])
        self.assertIn("byte-identical", r.rows[0][3])


class RegistryCoverageTests(unittest.TestCase):
    def test_new_inventory_entries_do_not_seed_baselines(self):
        registry_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "projects.json")
        with open(registry_path, encoding="utf-8") as f:
            projects = json.load(f)["projects"]
        entries = {p["repo"]: p for p in projects}
        self.assertNotIn("catat", entries)  # deleted owner repo, 2026-11-24
        for name in ("jasa", "naung"):
            entry = entries[name]
            self.assertEqual(entry["kind"], "inventory")
            self.assertEqual(entry["coverage"], "inventory-only")
            self.assertFalse(set(entry) & {"package_id", "permissions", "license", "icon", "baseline_source"})
        report = patuh.Report()
        patuh.check_registry_coverage(report, projects, [{"name": n} for n in entries])
        self.assertFalse(any(row[1] == patuh.FAIL for row in report.rows))
        patuh.check_registry_coverage(report, projects, [{"name": "future-unregistered-repo"}])
        self.assertTrue(any(row[1:3] == (patuh.FAIL, "registry-missing") for row in report.rows))

    def test_the_age_a_person_reads_covers_minutes_hours_and_days(self):
        # The line a young repository is named with carries its age, so every
        # shape of that age is exercised here rather than only the one a test
        # happened to produce (patuh #39).
        self.assertEqual(patuh._span(0.5), "30m")
        self.assertEqual(patuh._span(4.1166), "4h 7m")
        self.assertEqual(patuh._span(50.5), "2d 2h")

    def test_a_repository_created_inside_the_window_is_named_not_failed(self):
        # patuh #39: discovery registers a new repository on its next fire, so a
        # repository younger than the audit's cadence is a timing artefact, not
        # an omission. It is named with its age and does not red the run.
        now = datetime.datetime(2026, 12, 31, 2, 7, tzinfo=datetime.timezone.utc)
        young = [{"name": "tumbuh", "created_at": "2026-12-30T22:00:00Z"}]
        r = patuh.Report()
        patuh.check_registry_coverage(r, [], young, now=now)
        self.assertFalse(any(row[1] == patuh.FAIL for row in r.rows))
        self.assertTrue(any(row[1:3] == (patuh.INFO, "registry-young") for row in r.rows))
        self.assertIn("4h 7m before this run", r.rows[0][3])

    def test_the_same_repository_fails_once_it_is_older_than_the_window(self):
        # The window is the cadence, not an amnesty: a repository discovery has
        # had a fire to register and did not, is missing and fails as before.
        now = datetime.datetime(2026, 12, 31, 2, 7, tzinfo=datetime.timezone.utc)
        old = [{"name": "tumbuh", "created_at": "2026-12-29T20:00:00Z"}]
        r = patuh.Report()
        patuh.check_registry_coverage(r, [], old, now=now)
        self.assertTrue(any(row[1:3] == (patuh.FAIL, "registry-missing") for row in r.rows))

    def test_missing_repo_fails_even_if_other_entries_exist(self):
        r = patuh.Report()
        patuh.check_registry_coverage(r, [{"repo": "tumbuh"}], [{"name": "tumbuh"}, {"name": "new-app"}])
        self.assertTrue(any(row[1:3] == (patuh.FAIL, "registry-missing") for row in r.rows))

    def test_all_represented_is_presence_only(self):
        r = patuh.Report()
        patuh.check_registry_coverage(r, [{"repo": "tumbuh"}], [{"name": "tumbuh"}])
        self.assertIn("presence is not qualification", r.rows[0][3])

    def test_registered_private_repo_is_not_stale(self):
        r = patuh.Report()
        patuh.check_registry_coverage(
            r, [{"repo": "signing-key-backups", "visibility": "private"}], [])
        self.assertFalse(any(row[1] == patuh.REVIEW for row in r.rows))
        self.assertTrue(any(row[2] == "registry-private" for row in r.rows))

    def test_registered_repo_deleted_on_github_fails(self):
        r = patuh.Report()
        patuh.check_registry_coverage(r, [{"repo": "removed-repo"}], [],
                                      lambda name: ("gone", ""))
        self.assertTrue(any(row[1:3] == (patuh.FAIL, "registry-gone") for row in r.rows))
        # a deleted entry must not be reported as covered, and the summary must
        # still be there: a check that goes quiet when it finds something reads
        # as a check that never ran (found 2026-12-26 16:30, rule-not-run).
        summary = [row for row in r.rows if row[2] == "registry-coverage"]
        self.assertEqual(1, len(summary))
        self.assertEqual(patuh.FAIL, summary[0][1])

    def test_registered_repo_alive_but_unlisted_is_info(self):
        r = patuh.Report()
        patuh.check_registry_coverage(r, [{"repo": "p"}], [],
                                      lambda name: ("present", ""))
        self.assertTrue(any(row[1:3] == (patuh.INFO, "registry-unlisted") for row in r.rows))
        self.assertFalse(any(row[1] == patuh.FAIL for row in r.rows))

    def test_unanswered_repo_lookup_stays_review(self):
        r = patuh.Report()
        patuh.check_registry_coverage(r, [{"repo": "p"}], [],
                                      lambda name: ("unknown", "HTTP 403"))
        self.assertTrue(any(row[1:3] == (patuh.REVIEW, "registry-unconfirmed") for row in r.rows))
        self.assertIn("HTTP 403", "".join(row[3] for row in r.rows))

    def test_live_lookup_reads_only_a_404_as_gone(self):
        orig = patuh.api_get
        try:
            def not_found(url):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            patuh.api_get = not_found
            self.assertEqual(patuh.live_repo_state("irvan-putra", "removed-repo"), ("gone", ""))

            def rate_limited(url):
                raise urllib.error.HTTPError(url, 403, "rate limited", {}, None)
            patuh.api_get = rate_limited
            state, detail = patuh.live_repo_state("irvan-putra", "bakat")
            self.assertEqual(state, "unknown")
            self.assertIn("403", detail)

            patuh.api_get = lambda url: {"name": "bakat"}
            self.assertEqual(patuh.live_repo_state("irvan-putra", "bakat"), ("present", ""))
        finally:
            patuh.api_get = orig

    def test_skips_reviews_and_warnings_not_clean(self):
        for severity, status in [(patuh.REVIEW, "INCOMPLETE"), (patuh.SKIP, "INCOMPLETE"), (patuh.WARN, "WARNINGS")]:
            r = patuh.Report()
            r.add("x", severity, "coverage", "not verified")
            self.assertIn(status, r.text())

class DrawableIconTests(unittest.TestCase):
    def test_manifest_drawable_is_pixel_checked_not_missing_mipmap(self):
        with tempfile.TemporaryDirectory() as d:
            from pathlib import Path
            root = Path(d) / "app/src/main"
            (root / "res/drawable").mkdir(parents=True)
            (root / "AndroidManifest.xml").write_text('<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application android:icon="@drawable/ic_launcher"/></manifest>')
            make_family_icon("1.2.3").save(root / "res/drawable/ic_launcher.png")
            r = patuh.Report()
            patuh.check_icon(r, {"app":"test", "module":"app"}, d, {"icon_family": CONV}, "1.2.3")
            self.assertFalse(any(row[2] == "icon-densities" for row in r.rows))
            self.assertIn((patuh.PASS, "icon-variants"), [(row[1], row[2]) for row in r.rows])
            self.assertIn((patuh.PASS, "icon-single"), [(row[1], row[2]) for row in r.rows])
            self.assertFalse(any(row[1] == patuh.FAIL for row in r.rows))
            self.assertTrue(any(row[2] == "icon-badge-version" for row in r.rows))

    def test_manifest_vector_drawable_is_review_not_fail(self):
        """A vector launcher icon (tampung's shape) is legitimate Android; the
        family geometry cannot be pixel-checked, so it is a visual REVIEW."""
        with tempfile.TemporaryDirectory() as d:
            from pathlib import Path
            root = Path(d) / "app/src/main"
            (root / "res/drawable").mkdir(parents=True)
            (root / "AndroidManifest.xml").write_text('<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application android:icon="@drawable/ic_launcher"/></manifest>')
            (root / "res/drawable/ic_launcher.xml").write_text('<vector xmlns:android="http://schemas.android.com/apk/res/android" android:width="108dp" android:height="108dp"/>')
            r = patuh.Report()
            patuh.check_icon(r, {"app": "test", "module": "app"}, d, {"icon_family": CONV}, "1.2.3")
            self.assertIn((patuh.REVIEW, "icon-single"), [(row[1], row[2]) for row in r.rows])
            self.assertFalse(any(row[1] == patuh.FAIL for row in r.rows))

    def test_manifest_drawable_missing_entirely_fails(self):
        with tempfile.TemporaryDirectory() as d:
            from pathlib import Path
            root = Path(d) / "app/src/main"
            (root / "res/drawable").mkdir(parents=True)
            (root / "AndroidManifest.xml").write_text('<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application android:icon="@drawable/ic_launcher"/></manifest>')
            r = patuh.Report()
            patuh.check_icon(r, {"app": "test", "module": "app"}, d, {"icon_family": CONV}, "1.2.3")
            self.assertIn((patuh.FAIL, "icon-single"), [(row[1], row[2]) for row in r.rows])

@unittest.skipUnless(have_pillow(), "Pillow 12.3.0 not available")
class SingleVariantIconTests(unittest.TestCase):
    """The 2026-11-23 convention: exactly one launcher icon - a 192px
    full-color drawable at res/drawable/ic_launcher.png, referenced as
    @drawable/ic_launcher. Mipmaps, adaptive XML and monochrome are FAILs."""

    def tree(self, d, manifest_icon="@drawable/ic_launcher"):
        from pathlib import Path
        root = Path(d) / "app/src/main"
        (root / "res/drawable").mkdir(parents=True)
        (root / "AndroidManifest.xml").write_text(
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android">'
            '<application android:icon="%s"/></manifest>' % manifest_icon)
        make_family_icon("1.2.3").save(root / "res/drawable/ic_launcher.png")
        return root

    def run_check(self, d):
        r = patuh.Report()
        patuh.check_icon(r, {"app": "test", "module": "app"}, d, {"icon_family": CONV}, "1.2.3")
        return {(row[1], row[2]) for row in r.rows}

    def test_reference_tree_is_fully_green(self):
        """The simak 0.3.4 shape: single drawable, nothing else."""
        with tempfile.TemporaryDirectory() as d:
            self.tree(d)
            rows = self.run_check(d)
            self.assertFalse(any(sev == patuh.FAIL for sev, _ in rows), rows)
            for cid in ("icon-single", "icon-variants", "icon-adaptive",
                        "icon-monochrome", "icon-resource", "icon-size", "icon-fullcolor"):
                self.assertIn((patuh.PASS, cid), rows)

    def test_density_mipmap_ladder_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d)
            (root / "res/mipmap-xxxhdpi").mkdir(parents=True)
            make_family_icon("1.2.3").save(root / "res/mipmap-xxxhdpi/ic_launcher.png")
            rows = self.run_check(d)
            self.assertIn((patuh.FAIL, "icon-variants"), rows)

    def test_extra_qualified_drawable_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d)
            (root / "res/drawable-night").mkdir(parents=True)
            make_family_icon("1.2.3").save(root / "res/drawable-night/ic_launcher.png")
            rows = self.run_check(d)
            self.assertIn((patuh.FAIL, "icon-variants"), rows)

    def test_adaptive_xml_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d)
            (root / "res/mipmap-anydpi-v26").mkdir(parents=True)
            (root / "res/mipmap-anydpi-v26/ic_launcher.xml").write_text(
                '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">'
                '<background android:drawable="@drawable/ic_launcher"/>'
                '<foreground android:drawable="@drawable/ic_launcher"/></adaptive-icon>')
            rows = self.run_check(d)
            self.assertIn((patuh.FAIL, "icon-adaptive"), rows)

    def test_monochrome_file_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d)
            make_family_icon("1.2.3").save(root / "res/drawable/ic_launcher_monochrome.png")
            rows = self.run_check(d)
            self.assertIn((patuh.FAIL, "icon-monochrome"), rows)

    def test_monochrome_element_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d)
            (root / "res/drawable/ic_launcher.xml").write_text(
                '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">'
                '<monochrome android:drawable="@drawable/ic_launcher"/></adaptive-icon>')
            rows = self.run_check(d)
            self.assertIn((patuh.FAIL, "icon-monochrome"), rows)

    def test_grayscale_icon_fails_fullcolor(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d)
            gray = make_family_icon("1.2.3").convert("L").convert("RGBA")
            gray.save(root / "res/drawable/ic_launcher.png")
            rows = self.run_check(d)
            self.assertIn((patuh.FAIL, "icon-fullcolor"), rows)
            self.assertNotIn((patuh.FAIL, "icon-strip"), rows)

    def test_wrong_size_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = self.tree(d)
            make_family_icon("1.2.3").resize((144, 144)).save(root / "res/drawable/ic_launcher.png")
            rows = self.run_check(d)
            self.assertIn((patuh.FAIL, "icon-size"), rows)

    def test_mipmap_manifest_ref_fails(self):
        """Manifest pointing at @mipmap/ic_launcher is the old convention."""
        with tempfile.TemporaryDirectory() as d:
            self.tree(d, manifest_icon="@mipmap/ic_launcher")
            rows = self.run_check(d)
            self.assertIn((patuh.FAIL, "icon-resource"), rows)
            # the conforming drawable still gets checked
            self.assertIn((patuh.PASS, "icon-single"), rows)


class GalleryCoverageKinds(unittest.TestCase):
    def test_web_site_projects_skip_apk_gallery_coverage(self):
        rep = patuh.Report()
        projects = [
            {"app": "kapan", "repo": "kapan", "kind": "web-site"},
            {"app": "ghost", "repo": "ghost", "kind": "android-app"},
        ]
        patuh.check_gallery_coverage(rep, projects, [])
        by_app = {}
        for app, sev, cid, msg in rep.rows:
            by_app.setdefault(app, []).append((sev, cid))
        self.assertNotIn("kapan", by_app)
        self.assertIn((patuh.FAIL, "gallery-card"), by_app["ghost"])

    def test_unreleased_app_is_not_flagged_for_missing_card(self):
        """No published APK means a missing gallery card is not a defect."""
        rep = patuh.Report()
        projects = [
            {"app": "released", "repo": "released", "kind": "android-app"},
            {"app": "unreleased", "repo": "unreleased", "kind": "android-app"},
        ]
        patuh.check_gallery_coverage(rep, projects, [], apps_with_release={"released"})
        flagged = {app for app, sev, cid, msg in rep.rows if sev == patuh.FAIL}
        self.assertEqual(flagged, {"released"})


class RegistryShape(unittest.TestCase):
    """The registry itself: qualification must be explicit and complete, and
    an inventory entry must never silently carry an approved baseline."""

    @classmethod
    def projects(cls):
        with open(os.path.join(os.path.dirname(__file__), "..", "projects.json")) as f:
            return json.load(f)["projects"]

    def test_inventory_entries_carry_no_baselines(self):
        baseline_fields = {"module", "package_expected", "label_expected",
                           "permissions_baseline", "icon_mode"}
        for p in self.projects():
            if p["kind"] == "inventory":
                self.assertFalse(baseline_fields & set(p),
                                 "inventory entry %s must not carry baseline fields" % p["app"])

    def test_qualified_android_apps_are_complete(self):
        for p in self.projects():
            if p["kind"] == "android-app":
                for field in ("module", "package_expected", "label_expected",
                              "permissions_baseline", "icon_mode"):
                    self.assertIn(field, p, "%s missing %s" % (p["app"], field))
                self.assertTrue(p["package_expected"].startswith("com.vanipy."),
                                "%s outside com.vanipy.*" % p["app"])
                self.assertEqual(p["label_expected"], p["label_expected"].lower(),
                                 "%s label not lowercase" % p["app"])

    def test_seeded_baselines_are_recorded_openly(self):
        """Entries qualified after the original thirteen must say where their
        baselines came from - never a silent inventory-to-approved flip. An
        entry with nothing to seed (a website has no package, icon or
        release) has to say that instead, so the record still explains
        itself."""
        for p in self.projects():
            if p["kind"] == "inventory" or "baseline_source" not in p:
                continue
            source = p["baseline_source"].lower()
            self.assertTrue("seed" in source or "baseline is claimed" in source,
                            "%s baseline_source does not say where its baselines came from" % p["app"])


@unittest.skipUnless(have_pillow(), "Pillow 12.3.0 not available")
class PackagedIcon(unittest.TestCase):
    def apk_bytes(self, version, path="res/mipmap-xxxhdpi/ic_launcher.png"):
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            img = io.BytesIO()
            make_family_icon(version).save(img, "PNG")
            z.writestr(path, img.getvalue())
        return buf.getvalue()

    def test_candidate_apk_badge_must_match_candidate_version(self):
        rep = patuh.Report()
        patuh.check_packaged_icon(rep, {"app": "x", "icon_mode": "family"},
                                  {"icon_family": CONV}, self.apk_bytes("1.2.3"), "1.2.3")
        self.assertIn((patuh.PASS, "apk-icon-badge-version"),
                      [(row[1], row[2]) for row in rep.rows])

    def test_candidate_apk_stale_badge_fails(self):
        rep = patuh.Report()
        patuh.check_packaged_icon(rep, {"app": "x", "icon_mode": "family"},
                                  {"icon_family": CONV}, self.apk_bytes("1.2.2"), "1.2.3")
        self.assertIn((patuh.FAIL, "apk-icon-badge-version"),
                      [(row[1], row[2]) for row in rep.rows])

    def test_obfuscated_resource_path_still_checked(self):
        rep = patuh.Report()
        patuh.check_packaged_icon(rep, {"app": "x", "icon_mode": "family"},
                                  {"icon_family": CONV}, self.apk_bytes("1.2.3", "res/ab.png"), "1.2.3")
        self.assertIn((patuh.PASS, "apk-icon-badge-version"),
                      [(row[1], row[2]) for row in rep.rows])


class ReleaseGateWorkflowShape(unittest.TestCase):
    """The reusable gate itself must keep the proven shape: the pinned patuh
    checkout, the three modes, and the byte check gated on the artifact input
    and never running post-publish."""

    @classmethod
    def doc(cls):
        import yaml
        path = os.path.join(os.path.dirname(__file__), "..",
                            ".github", "workflows", "release-gate.yml")
        with open(path) as f:
            return yaml.safe_load(f)

    @classmethod
    def steps(cls):
        return cls.doc()["jobs"]["gate"]["steps"]

    def test_pinned_patuh_checkout_is_an_immutable_commit(self):
        # A version tag is movable: the internal checker checkout must pin
        # the exact reviewed commit, or a caller pinning this workflow by
        # SHA would still execute a mutable patuh.py.
        checkouts = [s for s in self.steps()
                     if str(s.get("uses", "")).startswith("actions/checkout@")
                     and (s.get("with") or {}).get("repository") == "irvan-putra/patuh"]
        self.assertEqual(len(checkouts), 1)
        self.assertRegex(checkouts[0]["with"]["ref"], r"^[0-9a-f]{40}$")

    def test_inputs_keep_their_contract(self):
        on = self.doc().get(True, self.doc().get("on"))
        inputs = on["workflow_call"]["inputs"]
        self.assertTrue(inputs["app"]["required"])
        self.assertIs(inputs["published"]["default"], False)
        self.assertEqual(inputs["candidate_apk_artifact"]["default"], "")
        self.assertEqual(inputs["candidate_version"]["default"], "")

    def test_source_gate_is_offline_and_pre_publish_only(self):
        src = [s for s in self.steps() if "pre-publish source gate" in s.get("name", "")]
        self.assertEqual(len(src), 1)
        self.assertIn("--offline", src[0]["run"])
        self.assertIn("!inputs.published", src[0]["if"])

    def test_byte_check_uses_apk_file_and_requires_artifact(self):
        byt = [s for s in self.steps() if "--apk-file" in s.get("run", "")]
        self.assertEqual(len(byt), 1)
        self.assertIn("!inputs.published", byt[0]["if"])
        self.assertIn("candidate_apk_artifact != ''", byt[0]["if"])

    def test_post_publish_verify_uses_apk_online(self):
        post = [s for s in self.steps() if "post-publish" in s.get("name", "")]
        self.assertEqual(len(post), 1)
        self.assertIn("--apk", post[0]["run"])
        self.assertNotIn("--offline", post[0]["run"])
        self.assertIn("inputs.published", post[0]["if"])


def _build_axml(pkg):
    """Minimal binary AndroidManifest.xml declaring one package attribute."""
    import struct
    strings = ["package", pkg, "manifest"]
    blob, offsets = b"", []
    for s in strings:
        b = s.encode("utf-8")
        offsets.append(len(blob))
        blob += bytes([len(b), len(b)]) + b + b"\0"
    sstart = 28 + 4 * len(strings)
    sp = struct.pack("<HHIIIIII", 0x0001, 28, sstart + len(blob),
                     len(strings), 0, 0x100, sstart, 0)
    sp += b"".join(struct.pack("<I", o) for o in offsets) + blob
    attr = struct.pack("<IIIHBBI", 0xFFFFFFFF, 0, 1, 8, 0, 0x03, 1)
    body = struct.pack("<IIIIHHHHHH", 0, 0xFFFFFFFF, 0xFFFFFFFF, 2,
                       20, 20, 1, 0, 0, 0) + attr
    se = struct.pack("<HHI", 0x0102, 16, 8 + len(body)) + body
    return struct.pack("<HHI", 0x0003, 8, 8 + len(sp) + len(se)) + sp + se


def _apk_with_manifest(pkg):
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("AndroidManifest.xml", _build_axml(pkg))
    return buf.getvalue()


class PackagedPackageCheck(unittest.TestCase):
    """The APK's own manifest package must match the registry expectation."""

    class Rep:
        def __init__(self):
            self.rows = []

        def add(self, app, status, check, msg):
            self.rows.append((status, check, msg))

    PROJ = {"app": "x", "package_expected": "com.vanipy.x"}

    def test_reads_binary_manifest_package(self):
        self.assertEqual(patuh.apk_package(_apk_with_manifest("com.vanipy.x")),
                         "com.vanipy.x")

    def test_matching_package_passes(self):
        rep = self.Rep()
        patuh.check_packaged_package(rep, self.PROJ, _apk_with_manifest("com.vanipy.x"))
        self.assertEqual([r[0] for r in rep.rows], ["PASS"])

    def test_mismatched_package_fails(self):
        # a stale artifact from before a rename must not slip through
        rep = self.Rep()
        patuh.check_packaged_package(rep, self.PROJ, _apk_with_manifest("com.old.x"))
        self.assertEqual(rep.rows[0][0], "FAIL")

    def test_unreadable_package_skips(self):
        rep = self.Rep()
        patuh.check_packaged_package(rep, self.PROJ, b"not an apk")
        self.assertEqual(rep.rows[0][0], "SKIP")


class CallerChainValidator(unittest.TestCase):
    """The validator script: a correctly wired chain passes, and each broken
    shape it exists to catch fails."""

    def write(self, doc):
        import yaml
        f = tempfile.NamedTemporaryFile("w", suffix=".yml", delete=False)
        yaml.safe_dump(doc, f)
        f.close()
        return f.name

    def good(self):
        gate = ("irvan-putra/patuh/.github/workflows/release-gate.yml@"
                "bf8240db4905516bcbbb67c3d41798f4869d7fbe")
        return {"on": {"workflow_dispatch": None}, "jobs": {
            "consistency": {"uses": gate, "with": {"app": "x", "published": False}},
            "build": {"needs": "consistency", "steps": [{"run": "./gradlew assembleRelease"}]},
            "candidate-bytes": {"needs": "build", "uses": gate,
                                "with": {"app": "x", "published": False,
                                         "candidate_apk_artifact": "candidate-apk"}},
            "publish": {"needs": "candidate-bytes",
                        "steps": [{"uses": "actions/download-artifact@v4"},
                                  {"env": {"GH_REPO": "o/r"},
                                   "run": "gh release create v1 x.apk"}]},
            "verify": {"needs": "publish", "uses": gate,
                       "with": {"app": "x", "published": True}},
        }}

    def test_well_shaped_chain_passes(self):
        from tools import validate_caller_chain as v
        probs, notes = v.problems(self.write(self.good()))
        self.assertEqual(probs, [])

    def test_ungated_publish_fails(self):
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["jobs"]["publish"]["needs"] = "build"
        self.assertTrue(any("must gate publishing" in p
                            for p in v.problems(self.write(doc))[0]))

    def test_tag_trigger_allowed_when_gates_hold(self):
        # Trigger style is an implementation choice, not checker policy:
        # a tag-triggered release passes while the publish job stays gated.
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["on"] = {"push": {"tags": ["v*"]}}
        self.assertEqual(v.problems(self.write(doc))[0], [])

    def test_wrapped_run_scalar_still_detected(self):
        # yaml.safe_dump wraps long lines; detection must read the raw run
        # scalars so a long gh-release command still marks the publish job.
        from tools import validate_caller_chain as v
        doc = self.good()
        long_cmd = "gh release create v1 " + "--notes " + "x" * 120 + " app.apk"
        doc["jobs"]["publish"]["steps"] = [{"uses": "actions/download-artifact@v4"},
                                           {"env": {"GH_REPO": "o/r"}, "run": long_cmd}]
        self.assertEqual(v.problems(self.write(doc))[0], [])

    def test_missing_bytes_job_fails(self):
        from tools import validate_caller_chain as v
        doc = self.good()
        del doc["jobs"]["candidate-bytes"]
        self.assertTrue(any("candidate-bytes" in p for p in v.problems(self.write(doc))[0]))

    def test_tag_pinned_gate_fails(self):
        # Tags are movable: only a full reviewed commit SHA is an acceptable pin.
        from tools import validate_caller_chain as v
        doc = self.good()
        for j in doc["jobs"].values():
            if "uses" in j:
                j["uses"] = "irvan-putra/patuh/.github/workflows/release-gate.yml@v0.2.1"
        self.assertTrue(any("full reviewed commit SHA" in p
                            for p in v.problems(self.write(doc))[0]))

    def test_build_without_source_gate_needs_fails(self):
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["jobs"]["build"]["needs"] = []
        doc["jobs"]["candidate-bytes"]["needs"] = "build"
        self.assertTrue(any("must follow the source gate" in p
                            for p in v.problems(self.write(doc))[0]))

    def test_publish_without_bytes_needs_fails(self):
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["jobs"]["publish"]["needs"] = "build"
        self.assertTrue(any("must gate publishing" in p
                            for p in v.problems(self.write(doc))[0]))

    def test_outputs_reference_without_needs_fails(self):
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["jobs"]["publish"]["steps"].append(
            {"run": "gh release create v1 ${{ needs.build.outputs.apk }}"})
        self.assertTrue(any("without needing them" in p
                            for p in v.problems(self.write(doc))[0]))

    def test_publish_without_fetch_is_a_note_not_a_failure(self):
        # scripts may generate assets inline; static analysis cannot prove
        # provenance either way, so this stays a note.
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["jobs"]["publish"]["steps"] = [
            {"env": {"GH_REPO": "o/r"}, "run": "gh release create v1 x.apk"}]
        probs, notes = v.problems(self.write(doc))
        self.assertEqual(probs, [])
        self.assertTrue(any("not statically proven" in n for n in notes))

    def test_publish_gh_without_repo_context_fails(self):
        # no checkout and no explicit repo context: gh cannot resolve the
        # repository - a provable failure, not a heuristic.
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["jobs"]["publish"]["steps"] = [
            {"uses": "actions/download-artifact@v4"},
            {"run": "gh release create v1 x.apk"}]
        probs, _ = v.problems(self.write(doc))
        self.assertTrue(any("cannot resolve the repository" in p for p in probs))

    def test_publish_gh_with_gh_repo_env_passes(self):
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["jobs"]["publish"]["steps"] = [
            {"uses": "actions/download-artifact@v4"},
            {"env": {"GH_REPO": "o/r"}, "run": "gh release create v1 x.apk"}]
        probs, _ = v.problems(self.write(doc))
        self.assertEqual(probs, [])

    def test_tag_trigger_with_ungated_publish_fails(self):
        from tools import validate_caller_chain as v
        doc = self.good()
        doc["on"] = {"push": {"tags": ["v*"]}}
        doc["jobs"]["publish"]["needs"] = "build"
        self.assertTrue(any("must gate publishing" in p
                            for p in v.problems(self.write(doc))[0]))


class ReleaseLinePickTests(unittest.TestCase):
    """A repo can carry more than one release line; release_tag_prefix keeps
    checks on the current one (unggun: Flutter 0.1.x vs native 1.0.x)."""

    RELS = [
        {"tag_name": "v0.1.8", "draft": False, "prerelease": True},
        {"tag_name": "v0.1.7", "draft": False, "prerelease": True},
        {"tag_name": "v0.1.6", "draft": True},
        {"tag_name": "v1.0.2", "draft": False, "prerelease": True},
    ]

    def test_default_picks_first_non_draft(self):
        self.assertEqual(patuh.pick_latest_release(self.RELS)["tag_name"], "v0.1.8")

    def test_prefix_keeps_checks_on_the_current_line(self):
        self.assertEqual(patuh.pick_latest_release(self.RELS, "v1.")["tag_name"], "v1.0.2")

    def test_prefix_with_no_match_returns_none(self):
        self.assertIsNone(patuh.pick_latest_release(self.RELS, "v2."))

    def test_drafts_are_skipped(self):
        rels = [{"tag_name": "v9.9.9", "draft": True}] + self.RELS
        self.assertEqual(patuh.pick_latest_release(rels)["tag_name"], "v0.1.8")


class DiscoveryTests(unittest.TestCase):
    """Discovery diffs the live account against the registry and proposes a
    tier per new repo. It never enrolls on its own."""

    def test_new_repos_exclude_registered(self):
        projects = [{"repo": "tumbuh"}, {"repo": "unggun"}]
        repos = [{"name": "tumbuh"}, {"name": "unggun"},
                 {"name": "brand-new"}, {"name": "another-new"}]
        self.assertEqual(patuh.discovery_new_repos(projects, repos),
                         ["another-new", "brand-new"])

    def test_nothing_new(self):
        projects = [{"repo": "tumbuh"}]
        self.assertEqual(patuh.discovery_new_repos(projects, [{"name": "tumbuh"}]), [])

    def test_propose_android_app(self):
        tier, _ = patuh.propose_coverage({"name": "x"},
                                         ["app/src/main/AndroidManifest.xml", "README.md"])
        self.assertEqual(tier, "android-app")

    def test_propose_flutter_app(self):
        tier, _ = patuh.propose_coverage({"name": "x"}, ["pubspec.yaml", "lib/main.dart"])
        self.assertEqual(tier, "android-app")

    def test_propose_website(self):
        tier, _ = patuh.propose_coverage({"name": "x"}, ["index.html", "style.css"])
        self.assertEqual(tier, "web-site")

    def test_propose_inventory_default(self):
        tier, _ = patuh.propose_coverage({"name": "x"}, ["notes.md", "data/out.json"])
        self.assertEqual(tier, "inventory-only")

    def test_propose_a_site_whose_html_is_built_not_committed(self):
        """semat commits data/, site/assets/ and a build script that writes _site, and no .html
        file at all, so the classifier called it inventory-only while the board was live. A
        Pages workflow alone is too wide a signal: 35 of 95 repositories carry one, most of them
        Android apps with a landing page. The validator's config is the narrow one, and it cannot
        fire on a repository with no HTML tooling."""
        tier, _ = patuh.propose_coverage({"name": "x"}, ["data/entries/a.json", "site/assets/site.css",
                                                         "tools/build_site.js", ".htmlvalidate.json"])
        self.assertEqual(tier, "web-site")

        tier, _ = patuh.propose_coverage({"name": "x"}, ["data/entries/a.json", ".github/workflows/pages.yml"])
        self.assertEqual(tier, "inventory-only", "a deploy workflow alone is not a site signal")

    def test_propose_archived(self):
        tier, _ = patuh.propose_coverage({"name": "x", "archived": True},
                                         ["app/src/main/AndroidManifest.xml"])
        self.assertEqual(tier, "inventory-only")


class UnchangedWorkCacheTests(unittest.TestCase):
    """Irvan's review choice for patuh on 2026-12-11: "keep the safeguards;
    skip unchanged work where safe". An unchanged commit reuses the recorded
    source findings, an unchanged release-asset digest skips the download, and
    any change to the commit, the rules or the checker re-runs everything."""

    def conv(self):
        return {"owner": "irvan-putra",
                "android": {"apk_name_pattern": "{app}-{version}.apk"},
                "icon_family": CONV}

    def release(self, digest_hex, version="1.2.3", app="kokok"):
        name = "%s-%s.apk" % (app, version)
        return {"tag_name": "v" + version, "draft": False,
                "assets": [{"name": name,
                            "browser_download_url": "https://example.invalid/" + name,
                            "digest": "sha256:" + digest_hex}]}

    def run_release(self, rel, cache, fetch):
        orig_rel, orig_fetch = patuh.latest_release, patuh.fetch_bytes
        patuh.latest_release = lambda *a, **k: rel
        patuh.fetch_bytes = fetch
        rep = patuh.Report()
        try:
            patuh.check_release(rep, {"app": "kokok", "repo": "kokok", "icon_mode": "custom"},
                                self.conv(), None, True, tempfile.gettempdir(), cache=cache)
        finally:
            patuh.latest_release, patuh.fetch_bytes = orig_rel, orig_fetch
        return rep, {cid: (sev, msg) for _, sev, cid, msg in rep.rows}

    def test_missing_cache_is_empty_and_no_path_is_none(self):
        self.assertEqual({}, patuh.load_cache("/nonexistent/patuh-cache.json"))
        self.assertIsNone(patuh.load_cache(None))

    def test_cache_round_trip_creates_the_directory(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "nested", "verified.json")
            patuh.save_cache(path, {"repos": {"kapan": {"key": "abc"}}})
            self.assertEqual({"repos": {"kapan": {"key": "abc"}}}, patuh.load_cache(path))

    def test_source_key_covers_commit_rules_registry_and_checker(self):
        conv, proj = self.conv(), {"app": "kokok", "repo": "kokok"}
        head = "a" * 40
        key = patuh.source_key(conv, proj, head)
        self.assertEqual(key, patuh.source_key(conv, proj, head))
        self.assertNotEqual(key, patuh.source_key(conv, proj, "b" * 40))
        self.assertNotEqual(key, patuh.source_key(dict(conv, owner="someone"), proj, head))
        self.assertNotEqual(key, patuh.source_key(conv, dict(proj, module="app"), head))
        self.assertIsNone(patuh.source_key(conv, proj, None))
        import unittest.mock as mock
        with mock.patch("builtins.open", side_effect=OSError("no such file")):
            self.assertIsNone(patuh.source_key(conv, proj, head),
                              "without the checker's own bytes the key cannot cover it")

    def test_unchanged_digest_skips_the_download(self):
        digest = hashlib.sha256(b"already verified bytes").hexdigest()
        cache = {"apks": {"kokok": {"asset": "kokok-1.2.3.apk", "sha256": digest,
                                    "verified_at": "2026-12-01T00:00:00Z"}}}
        rep, rows = self.run_release(
            self.release(digest), cache,
            lambda url: self.fail("downloaded an asset whose digest was already verified"))
        self.assertEqual(patuh.PASS, rows["release-download"][0])
        self.assertIn("skipped", rows["release-download"][1])
        self.assertIn("apk-reread", rows)
        self.assertEqual(digest, cache["apks"]["kokok"]["sha256"])

    def test_changed_digest_downloads_and_is_remembered(self):
        body = b"new apk bytes"
        digest = hashlib.sha256(body).hexdigest()
        cache = {"apks": {"kokok": {"asset": "kokok-1.2.3.apk", "sha256": "0" * 64,
                                    "verified_at": "2026-12-01T00:00:00Z"}}}
        rep, rows = self.run_release(self.release(digest), cache, lambda url: body)
        self.assertEqual(patuh.PASS, rows["release-download"][0])
        self.assertIn("matches published checksum", rows["release-download"][1])
        self.assertEqual(digest, cache["apks"]["kokok"]["sha256"])
        self.assertNotIn("apk-reread", rows)

    def test_download_happens_when_no_cache_is_given(self):
        body = b"apk bytes"
        digest = hashlib.sha256(body).hexdigest()
        rep, rows = self.run_release(self.release(digest), None, lambda url: body)
        self.assertIn("matches published checksum", rows["release-download"][1])


class WeeklyAuditOverdueTests(unittest.TestCase):
    """The discovery catch-up: a weekly audit with no scheduled run in 7
    days is overdue; never having fired counts as overdue."""

    NOW = __import__("datetime").datetime(2026, 11, 23, 13, 0,
                                          tzinfo=__import__("datetime").timezone.utc)

    def test_never_fired_is_overdue(self):
        self.assertTrue(patuh.weekly_audit_overdue([], self.NOW))

    def test_recent_fire_is_healthy(self):
        runs = [{"created_at": "2026-11-23T02:00:00Z"}]
        self.assertFalse(patuh.weekly_audit_overdue(runs, self.NOW))

    def test_stale_fire_is_overdue(self):
        runs = [{"created_at": "2026-11-16T02:00:00Z"}]
        self.assertTrue(patuh.weekly_audit_overdue(runs, self.NOW))

    def test_newest_run_decides(self):
        runs = [{"created_at": "2026-11-16T02:00:00Z"},
                {"created_at": "2026-11-23T02:00:00Z"}]
        self.assertFalse(patuh.weekly_audit_overdue(runs, self.NOW))


class CommitDayTests(unittest.TestCase):
    RULE = {"owner": "me", "graded_day": "last_completed"}

    def run_check(self, resp, now, token="t"):
        import os
        def post(query, variables):
            self.variables = variables
            if isinstance(resp, Exception):
                raise resp
            return resp
        old = os.environ.get("COMMIT_DAY_TOKEN")
        os.environ["COMMIT_DAY_TOKEN"] = token
        try:
            r = patuh.Report()
            patuh.check_commit_day(r, self.RULE, post=post, now=now)
            return r.rows
        finally:
            if old is None:
                os.environ.pop("COMMIT_DAY_TOKEN", None)
            else:
                os.environ["COMMIT_DAY_TOKEN"] = old

    def cc(self, repos):
        return {"data": {"user": {"contributionsCollection": {
            "commitContributionsByRepository": [
                {"repository": {"isPrivate": priv},
                 "contributions": {"totalCount": n}}
                for priv, n in repos]}}}}

    def test_late_evening_run_grades_yesterday(self):
        from datetime import datetime, timezone
        rows = self.run_check(self.cc([(False, 3)]),
                              datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc))  # 23:30 WIB Dec 1
        self.assertEqual([r[1] for r in rows], [patuh.PASS])
        self.assertIn("2026-11-30", rows[0][3])
        self.assertIn("3 commits on public repositories", rows[0][3])
        self.assertIn("graded the last completed day", rows[0][3])
        self.assertIn("23:30 WIB", rows[0][3])
        self.assertTrue(self.variables["from"].startswith("2026-11-30T00:00:00"))
        self.assertTrue(self.variables["to"].startswith("2026-12-01T00:00:00"))

    def test_no_commits_fails(self):
        from datetime import datetime, timezone
        rows = self.run_check(self.cc([]),
                              datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc))
        self.assertEqual([r[1] for r in rows], [patuh.FAIL])
        self.assertIn("2026-11-30", rows[0][3])
        self.assertIn("no commits on any public repository", rows[0][3])

    def test_post_midnight_run_evaluates_yesterday(self):
        from datetime import datetime, timezone
        rows = self.run_check(self.cc([(False, 1)]),
                              datetime(2026, 12, 1, 17, 45, tzinfo=timezone.utc))  # 00:45 WIB Dec 2
        self.assertEqual([r[1] for r in rows], [patuh.PASS])
        self.assertIn("2026-12-01", rows[0][3])
        self.assertTrue(self.variables["from"].startswith("2026-12-01T00:00:00"))

    def test_morning_run_grades_the_day_that_ended(self):
        # The 17 Dec case: GitHub delayed the 23:30 run to 06:10 WIB, and the
        # check graded a day six hours old. It must grade the day that ended.
        from datetime import datetime, timezone
        rows = self.run_check(self.cc([(False, 1)]),
                              datetime(2026, 12, 16, 23, 10, tzinfo=timezone.utc))  # 06:10 WIB Dec 17
        self.assertEqual([r[1] for r in rows], [patuh.PASS])
        self.assertTrue(rows[0][3].startswith("2026-12-16 (WIB)"), rows[0][3])
        self.assertIn("graded the last completed day", rows[0][3])
        self.assertIn("06:10 WIB", rows[0][3])
        self.assertTrue(self.variables["from"].startswith("2026-12-16T00:00:00"))

    def test_morning_run_on_a_commit_less_day_still_fails(self):
        from datetime import datetime, timezone
        rows = self.run_check(self.cc([]),
                              datetime(2026, 12, 16, 23, 10, tzinfo=timezone.utc))  # 06:10 WIB Dec 17
        self.assertEqual([r[1] for r in rows], [patuh.FAIL])
        self.assertTrue(rows[0][3].startswith("2026-12-16 (WIB)"), rows[0][3])
        self.assertIn("no commits on any public repository", rows[0][3])

    def test_private_commits_do_not_count(self):
        from datetime import datetime, timezone
        rows = self.run_check(self.cc([(True, 2)]),
                              datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc))
        self.assertEqual([r[1] for r in rows], [patuh.FAIL])
        self.assertIn("no commits on any public repository", rows[0][3])

    def test_public_commits_alongside_private_still_pass(self):
        from datetime import datetime, timezone
        rows = self.run_check(self.cc([(True, 2), (False, 1)]),
                              datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc))
        self.assertEqual([r[1] for r in rows], [patuh.PASS])
        self.assertIn("1 commits on public repositories", rows[0][3])

    def test_api_error_fails_closed(self):
        from datetime import datetime, timezone
        rows = self.run_check(RuntimeError("boom"),
                              datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc))
        self.assertEqual([r[1] for r in rows], [patuh.FAIL])

    def test_graphql_errors_fail_closed(self):
        from datetime import datetime, timezone
        rows = self.run_check({"errors": [{"message": "x"}]},
                              datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc))
        self.assertEqual([r[1] for r in rows], [patuh.FAIL])

    def test_missing_token_fails_closed(self):
        from datetime import datetime, timezone
        rows = self.run_check(self.cc([(False, 1)]),
                              datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc), token="")
        import os
        old = os.environ.pop("GITHUB_TOKEN", None)
        try:
            rows = self.run_check(self.cc([(False, 1)]),
                                  datetime(2026, 12, 1, 16, 30, tzinfo=timezone.utc), token="")
        finally:
            if old is not None:
                os.environ["GITHUB_TOKEN"] = old
        self.assertEqual([r[1] for r in rows], [patuh.FAIL])


class DiscoveryPublicOnlyTests(unittest.TestCase):
    """Discovery reads public repositories only (Irvan, app chat 2026-12-13):
    no private repository check, and no personal access token."""

    def load_discover(self):
        import importlib.util
        import pathlib
        path = pathlib.Path(__file__).resolve().parent.parent / "tools" / "discover.py"
        spec = importlib.util.spec_from_file_location("patuh_discover", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_issue_body_carries_no_private_repo_check(self):
        body = self.load_discover().issue_body([])
        self.assertNotIn("cadang", body.lower())
        self.assertIn("No unregistered repositories today.", body)

    def test_scheduled_run_url_names_the_repo(self):
        url = self.load_discover().sched_runs_url("irvan-putra")
        self.assertIn("/repos/irvan-putra/patuh/actions/workflows/patuh.yml/runs", url)
        self.assertIn("event=schedule", url)

    def test_discovery_script_reads_no_private_repository(self):
        import pathlib
        source = (pathlib.Path(__file__).resolve().parent.parent
                  / "tools" / "discover.py").read_text()
        self.assertNotIn("/cadang/git/trees", source)
        self.assertNotIn("CADANG_TOKEN", source)


class PublicRepositoriesOnlyTests(unittest.TestCase):
    """patuh reads public repositories only (Irvan, app chat 2026-12-13: "why
    you still insist for patuh to read private repos? Please remove that
    scope"): no private repository read, and no personal access token."""

    ROOT = pathlib.Path(__file__).resolve().parent.parent

    def test_audit_reads_no_private_repository(self):
        source = (self.ROOT / "patuh.py").read_text()
        self.assertNotIn("/cadang/git/trees", source)
        self.assertFalse(hasattr(patuh, "check_backup_coverage"))

    def test_workflows_consult_no_personal_access_token(self):
        for name in ("patuh.yml", "pages.yml", "discover.yml", "commit-day.yml"):
            text = (self.ROOT / ".github" / "workflows" / name).read_text()
            self.assertNotIn("CADANG_TOKEN", text, name)
            self.assertNotIn("PRIVATE_READ_TOKEN", text, name)
            self.assertIn("secrets.GITHUB_TOKEN", text, name)


class IdleWorkflowTests(unittest.TestCase):
    RULE = {"owner": "me", "idle_days": 45}

    def run_check(self, repos, api, projects=()):
        def get(url):
            if url.endswith("actions/workflows?per_page=100"):
                name = url.split("/repos/me/")[1].split("/")[0]
                v = api.get(("workflows", name), {"workflows": []})
                if isinstance(v, Exception):
                    raise v
                return v
            if "/contents/" in url:
                name = url.split("/repos/me/")[1].split("/")[0]
                path = url.split("/contents/")[1].split("?")[0]
                v = api[("contents", name, path)]
                if isinstance(v, Exception):
                    raise v
                import base64
                return {"content": base64.b64encode(v.encode()).decode()}
            name = url.rsplit("/", 1)[1]
            v = api[("repo", name)]
            if isinstance(v, Exception):
                raise v
            return v
        r = patuh.Report()
        patuh.check_idle_workflows(r, list(projects), repos, self.RULE, get=get)
        return r.rows

    OLD = "2020-01-01T00:00:00Z"

    def test_active_repos_pass(self):
        rows = self.run_check(
            [{"name": "a", "pushed_at": "2999-01-01T00:00:00Z", "default_branch": "main"}],
            {("workflows", "a"): {"workflows": [{"name": "w", "state": "active", "path": ".github/workflows/w.yml"}]}})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_disabled_inactivity_fails(self):
        rows = self.run_check(
            [{"name": "a", "pushed_at": "2999-01-01T00:00:00Z", "default_branch": "main"}],
            {("workflows", "a"): {"workflows": [{"name": "w", "state": "disabled_inactivity", "path": "x"}]}})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])

    def test_scheduled_workflow_in_idle_repo_fails(self):
        rows = self.run_check(
            [{"name": "a", "pushed_at": self.OLD, "default_branch": "main"}],
            {("workflows", "a"): {"workflows": [{"name": "w", "state": "active", "path": "w.yml"}]},
             ("contents", "a", "w.yml"): "on:\n  schedule:\n"})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])

    def test_unscheduled_workflow_in_idle_repo_passes(self):
        rows = self.run_check(
            [{"name": "a", "pushed_at": self.OLD, "default_branch": "main"}],
            {("workflows", "a"): {"workflows": [{"name": "w", "state": "active", "path": "w.yml"}]},
             ("contents", "a", "w.yml"): "on: push\n"})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_unreadable_workflows_fail_closed(self):
        rows = self.run_check(
            [{"name": "a", "pushed_at": self.OLD, "default_branch": "main"}],
            {("workflows", "a"): OSError("rate limited")})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])

    def test_archived_repo_skipped(self):
        rows = self.run_check(
            [{"name": "a", "archived": True, "pushed_at": self.OLD, "default_branch": "main"}],
            {("workflows", "a"): {"workflows": [{"name": "w", "state": "disabled_inactivity", "path": "x"}]}})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])

    def test_registered_private_repo_is_excluded(self):
        rows = self.run_check(
            [],
            {("repo", "p"): {"name": "p", "pushed_at": self.OLD, "default_branch": "main"},
             ("workflows", "p"): {"workflows": [{"name": "w", "state": "active", "path": "w.yml"}]},
             ("contents", "p", "w.yml"): "on:\n  schedule:\n"},
            projects=[{"repo": "p", "visibility": "private"}])
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])
        self.assertIn("excluded", rows[0][3])

    def test_a_public_project_is_not_counted_as_excluded(self):
        rows = self.run_check([{"name": "a", "pushed_at": self.OLD, "default_branch": "main"}],
                              {("workflows", "a"): {"workflows": []}},
                              projects=[{"repo": "a"}])
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("0 private excluded", rows[0][3],
                      "a public repository in the registry is audited, not excluded")

    def test_registered_private_repo_is_never_read(self):
        rows = self.run_check(
            [],
            {("repo", "p"): OSError("would 404 without access")},
            projects=[{"repo": "p", "visibility": "private"}])
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])

    def test_a_registered_public_repo_is_not_an_exclusion(self):
        """This loop names only the private repositories the listing cannot
        carry: a public entry is not excluded and not read a second time."""
        rows = self.run_check([], {}, projects=[{"repo": "q", "visibility": "public"}])
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("0 private excluded", rows[0][3])


class BranchDriftTests(unittest.TestCase):
    RULE = {"owner": "me", "grace_days": 7}
    NOW = datetime.datetime(2026, 12, 18, tzinfo=datetime.timezone.utc)

    def run_check(self, repos, branches, facts, pulls=None, parents=None, projects=(), now=None):
        pulls = pulls or {}
        parents = parents or {}

        def get(url):
            if url.endswith("/branches?per_page=100"):
                full = url.split("/repos/")[1].split("/branches")[0]
                if full.startswith("me/"):
                    v = branches.get(full.split("/")[1], [])
                else:
                    v = parents.get(full, OSError("no parent"))
                if isinstance(v, Exception):
                    raise v
                return v
            if "/pulls?state=open" in url:
                full = url.split("/repos/")[1].split("/pulls")[0]
                head = url.split("head=")[1].split("&")[0]
                v = pulls.get((full, head), [])
                if isinstance(v, Exception):
                    raise v
                return v
            full = url.split("/repos/")[1]
            v = parents.get(("detail", full), {"parent": {"full_name": full}})
            if isinstance(v, Exception):
                raise v
            return v

        def git_facts(owner, repo, names, default, workdir):
            v = facts.get(repo)
            if isinstance(v, Exception):
                raise v
            return {b: v[b] for b in names if b in (v or {})}

        r = patuh.Report()
        patuh.check_branch_drift(r, list(projects), repos, self.RULE, "/tmp/none",
                                 get=get, git_facts=git_facts, now=now or self.NOW)
        return r.rows

    REPO = [{"name": "a", "default_branch": "main"}]

    def test_only_default_branch_passes(self):
        rows = self.run_check(self.REPO, {"a": [{"name": "main"}]}, {})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])
        self.assertIn("no dead branch", rows[0][3])
        self.assertIn("rewritten history", rows[0][3])

    def test_a_branch_whose_last_commit_date_cannot_be_read_fails(self):
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "not a date", "live": 0}}})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])
        self.assertIn("last commit date could not be read", rows[0][3])

    def test_a_branch_older_than_the_grace_fails_with_its_age(self):
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-11-01T00:00:00+00:00", "live": 0}}})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])
        self.assertIn("has had no commit for", rows[0][3])
        self.assertIn("delete it or open a pull request", rows[0][3])

    def test_old_merged_branch_fails(self):
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-11-01T00:00:00+00:00", "live": 0}}})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])
        self.assertIn("topic", rows[0][3])
        self.assertIn("delete it or open a pull request", rows[0][3])

    def test_branch_inside_grace_is_reported_not_failed(self):
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-12-16T00:00:00+00:00", "live": 0}}})
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])
        self.assertIn("grace", rows[0][3])

    def test_open_pull_request_head_never_fails(self):
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-01-01T00:00:00+00:00", "live": 0}}},
            pulls={("me/a", "me:topic"): [{"number": 7}]})
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])
        self.assertIn("#7", rows[0][3])

    def test_live_work_never_fails_even_when_old(self):
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-01-01T00:00:00+00:00", "live": 3}}})
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])
        self.assertIn("not on main", rows[0][3])

    def test_rewritten_leftover_reads_as_dead_not_live(self):
        # The kaji case: no commit of its own on main by ancestry, no patch
        # missing either. live=0 is what the patch-id test returns, so this
        # must be the failing drift, never 'live work'.
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "kaji/old"}]},
            {"a": {"kaji/old": {"tip": "2026-11-20T00:00:00+00:00", "live": 0}}})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])

    def test_fork_upstream_pull_request_head_never_fails(self):
        rows = self.run_check(
            [{"name": "a", "default_branch": "main", "fork": True}],
            {"a": [{"name": "main"}, {"name": "contrib"}]},
            {"a": {"contrib": {"tip": "2026-01-01T00:00:00+00:00", "live": 1}}},
            pulls={("up/thing", "me:contrib"): [{"number": 7}]},
            parents={("detail", "me/a"): {"parent": {"full_name": "up/thing"}},
                     "up/thing": [{"name": "main", "commit": {"sha": "x"}}]})
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])
        self.assertIn("upstream pull request", rows[0][3])

    def test_a_fork_whose_parent_carries_no_name_is_judged_without_it(self):
        """The parent detail can answer with no full_name at all; that is no
        upstream to compare with, and the branch is still judged on its own facts."""
        rows = self.run_check(
            [{"name": "a", "default_branch": "main", "fork": True}],
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-11-01T00:00:00+00:00", "live": 0}}},
            parents={("detail", "me/a"): {"parent": {}}})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])
        self.assertIn("delete it or open a pull request", rows[0][3])

    def test_an_upstream_pull_request_lookup_that_fails_does_not_fail_the_branch(self):
        rows = self.run_check(
            [{"name": "a", "default_branch": "main", "fork": True}],
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-12-17T00:00:00+00:00", "live": 1}}},
            pulls={("up/thing", "me:topic"): OSError("search unavailable")},
            parents={("detail", "me/a"): {"parent": {"full_name": "up/thing"}},
                     "up/thing": [{"name": "main", "commit": {"sha": "x"}}]})
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS],
                         "an unread upstream pull request leaves the branch judged on its own facts")

    def test_fork_branch_tracking_upstream_never_fails(self):
        rows = self.run_check(
            [{"name": "a", "default_branch": "main", "fork": True}],
            {"a": [{"name": "main"}, {"name": "release"}]},
            {"a": {"release": {"tip": "2026-01-01T00:00:00+00:00", "live": 0}}},
            parents={("detail", "me/a"): {"parent": {"full_name": "up/thing"}},
                     "up/thing": [{"name": "release", "commit": {"sha": "x"}}]})
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS])
        self.assertIn("upstream branch", rows[0][3])

    def test_a_fork_whose_parent_cannot_be_read_is_judged_without_it(self):
        # the parent lookup is best-effort: a 403 on the parent's detail must not
        # turn a branch into a failure, and must not invent upstream facts either
        rows = self.run_check(
            [{"name": "a", "default_branch": "main", "fork": True}],
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-11-01T00:00:00+00:00", "live": 0}}},
            parents={("detail", "me/a"): OSError("403 on the parent")})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL], "a dead branch is still dead")
        self.assertIn("topic", rows[0][3])

    def test_a_pull_request_lookup_that_fails_does_not_fail_the_branch(self):
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-12-17T00:00:00+00:00", "live": 1}}},
            pulls={("me/a", "me:topic"): OSError("search unavailable")})
        self.assertEqual([row[1] for row in rows], [patuh.INFO, patuh.PASS],
                         "an unread pull request leaves the branch judged on its own facts")

    def test_unreadable_branches_fail_closed(self):
        rows = self.run_check(self.REPO, {"a": OSError("rate limited")}, {})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])
        self.assertIn("not proven", rows[0][3])

    def test_unreadable_git_facts_fail_closed(self):
        rows = self.run_check(
            self.REPO,
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": OSError("clone failed")})
        self.assertEqual([row[1] for row in rows], [patuh.FAIL])

    def test_archived_repository_is_skipped(self):
        rows = self.run_check(
            [{"name": "a", "default_branch": "main", "archived": True}],
            {"a": [{"name": "main"}, {"name": "topic"}]},
            {"a": {"topic": {"tip": "2026-01-01T00:00:00+00:00", "live": 0}}})
        self.assertEqual([row[1] for row in rows], [patuh.PASS])


class BranchGitFactsTests(unittest.TestCase):
    """Real git: a rewritten default branch must not make an old leftover
    branch look like unmerged work."""

    def facts(self, fail_log=False, fail_cherry=False):
        """branch_git_facts with git replaced, for the two arms real git rarely
        reaches: a branch that cannot be read, and one that cannot be compared."""
        workdir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, workdir, True)
        os.makedirs(os.path.join(workdir, "branches-a", ".git"))
        saved = patuh.subprocess

        class Fake:
            CalledProcessError = subprocess.CalledProcessError

            @staticmethod
            def run(args, **k):
                class Result:
                    returncode = 0
                    stdout = ""
                    stderr = ""
                result = Result()
                if "log" in args:
                    result.stdout = "2026-01-01T00:00:00+00:00\n"
                    if fail_log:
                        result.returncode = 1
                        result.stderr = "fatal: bad revision"
                elif "cherry" in args:
                    result.stdout = "+ abc123\n"
                    if fail_cherry:
                        result.returncode = 1
                        result.stderr = "fatal: unknown revision"
                return result

        patuh.subprocess = Fake
        self.addCleanup(lambda: setattr(patuh, "subprocess", saved))
        return lambda: patuh.branch_git_facts("me", "a", ["topic"], "main", workdir)

    def test_a_branch_that_cannot_be_read_raises_with_the_branch_name(self):
        with self.assertRaises(RuntimeError) as caught:
            self.facts(fail_log=True)()
        self.assertIn("branch topic not readable", str(caught.exception))
        self.assertIn("bad revision", str(caught.exception))

    def test_a_branch_that_cannot_be_compared_raises_with_both_names(self):
        with self.assertRaises(RuntimeError) as caught:
            self.facts(fail_cherry=True)()
        self.assertIn("cannot be compared with main", str(caught.exception))

    def test_a_readable_branch_reports_its_tip_and_its_live_commits(self):
        facts = self.facts()()
        self.assertEqual(facts, {"topic": {"tip": "2026-01-01T00:00:00+00:00", "live": 1}})

    def git(self, *args, cwd):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com"] + list(args),
                              cwd=cwd, capture_output=True, text=True, check=True).stdout

    def test_rewritten_history_does_not_read_as_live_work(self):
        tmp = tempfile.mkdtemp()
        origin = os.path.join(tmp, "origin")
        os.makedirs(origin)
        self.git("init", "-q", "-b", "main", cwd=origin)
        pathlib.Path(origin, "a.txt").write_text("one\n")
        self.git("add", ".", cwd=origin)
        self.git("commit", "-qm", "a", cwd=origin)
        self.git("checkout", "-qb", "feature", cwd=origin)
        pathlib.Path(origin, "b.txt").write_text("two\n")
        self.git("add", ".", cwd=origin)
        self.git("commit", "-qm", "b", cwd=origin)
        self.git("checkout", "-q", "main", cwd=origin)
        self.git("merge", "-q", "--no-ff", "feature", "-m", "merge feature", cwd=origin)
        # The rewrite: main's commits are re-authored, trees and messages
        # unchanged, which is what the 18 Dec identity rewrite did. Only main
        # is rewritten, so the old branch still points at the pre-rewrite
        # objects - the kaji situation.
        env = dict(os.environ, FILTER_BRANCH_SQUELCH_WARNING="1")
        subprocess.run(["git", "filter-branch", "-f", "--env-filter",
                        "export GIT_AUTHOR_NAME=Other; export GIT_AUTHOR_EMAIL=o@e; "
                        "export GIT_COMMITTER_NAME=Other; export GIT_COMMITTER_EMAIL=o@e",
                        "main"], cwd=origin, env=env, capture_output=True, text=True, check=True)
        ahead = self.git("rev-list", "--count", "main..feature", cwd=origin).strip()
        self.assertNotEqual(ahead, "0", "the rewrite should break ancestry; otherwise this proves nothing")
        facts = patuh.branch_git_facts("me", "r", ["feature"], "main",
                                       os.path.join(tmp, "work"), url=origin)
        self.assertEqual(facts["feature"]["live"], 0)

    def test_unmerged_commit_reads_as_live(self):
        tmp = tempfile.mkdtemp()
        origin = os.path.join(tmp, "origin")
        os.makedirs(origin)
        self.git("init", "-q", "-b", "main", cwd=origin)
        pathlib.Path(origin, "a.txt").write_text("one\n")
        self.git("add", ".", cwd=origin)
        self.git("commit", "-qm", "a", cwd=origin)
        self.git("checkout", "-qb", "feature", cwd=origin)
        pathlib.Path(origin, "c.txt").write_text("three\n")
        self.git("add", ".", cwd=origin)
        self.git("commit", "-qm", "c", cwd=origin)
        facts = patuh.branch_git_facts("me", "r", ["feature"], "main",
                                       os.path.join(tmp, "work"), url=origin)
        self.assertEqual(facts["feature"]["live"], 1)


class PushRouteTests(unittest.TestCase):
    """ci/push.sh hands the push to the installed guard, and refuses rather than push unchecked.

    The rules are cetakan's guard and are tested there, beside the file. What is left to test here is
    the wiring: the route sources the guard a clone installs, and a clone with none is refused
    instead of pushing what nobody checked.
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def repo(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "ci"))
        shutil.copyfile(os.path.join(self.ROOT, "ci", "push.sh"),
                        os.path.join(d, "ci", "push.sh"))
        pathlib.Path(d, "MAINTAINERS").write_text("M:\tIrvan Putra <irvan.putra@gmail.com>\n")
        subprocess.run(["git", "init", "-q", "-b", "main", d], check=True)
        return d

    def test_a_clone_without_the_installed_guard_is_refused(self):
        out = subprocess.run(["sh", "ci/push.sh", "origin", "main"], cwd=self.repo(),
                             capture_output=True, text=True)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("ci/install-push-guard.sh", out.stderr)
        self.assertIn("would go out unchecked", out.stderr)

    def test_the_refusal_is_one_line_carrying_the_command_and_the_reason(self):
        """A reader mid-push needs what to run and why, not a diagnosis in two lines.

        On 1 January 2027 several pushes were refused in a row by the two-line version: the first
        line said what was missing and the second said what to run, and neither said it was once
        per clone or what skipping it costs (main, 2 January 2027).
        """
        out = subprocess.run(["sh", "ci/push.sh", "origin", "main"], cwd=self.repo(),
                             capture_output=True, text=True)
        lines = [line for line in out.stderr.strip().splitlines() if line.strip()]
        self.assertEqual(1, len(lines), out.stderr)
        self.assertIn("ci/install-push-guard.sh", lines[0])
        self.assertIn("once", lines[0], "it says the command is once per clone")
        self.assertIn("unchecked", lines[0], "it says what skipping it costs")

    def test_the_route_runs_the_guard_rather_than_carrying_its_own_rules(self):
        with open(os.path.join(self.ROOT, "ci", "push.sh"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("guard=$(git rev-parse --git-dir)/hooks/pre-push", text)
        self.assertIn('| sh "$guard"', text)
        self.assertNotIn("ci/git-identity.sh", text)



class RecordContributorTests(unittest.TestCase):
    """The recorder reads the two recorded shapes and never records a bot."""

    def module(self):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "ci", "record-contributor.py")
        spec = importlib.util.spec_from_file_location("record_contributor", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_it_reads_a_maintainer_and_a_contributor(self):
        mod = self.module()
        self.assertEqual(mod.addresses_in("M:\tIrvan Putra <irvan.putra@gmail.com>\n", "M"),
                         {"irvan.putra@gmail.com"})
        self.assertEqual(mod.addresses_in("N: Someone\nE: someone@example.org\n", "E"),
                         {"someone@example.org"})

    def test_a_bot_is_not_a_person(self):
        mod = self.module()
        self.assertTrue(mod.bot("dependabot[bot]", "1+dependabot[bot]@users.noreply.github.com"))
        self.assertTrue(mod.bot("GitHub", "noreply@github.com"))
        self.assertTrue(mod.bot("GitHub Actions Bot", "actions" + "@" + "github.com"))
        self.assertFalse(mod.bot("Someone", "someone@example.org"))

    def commit(self, author, committer=None):
        """One commit, in the shape a push payload carries it."""
        payload = {"author": {"name": author[0], "email": author[1]}}
        if committer is not None:
            payload["committer"] = {"name": committer[0], "email": committer[1]}
        return {"commit": payload}

    def test_only_the_author_is_recorded(self):
        """A committer is whoever ran the command, never the person whose work it
        is. The agent identity this family's pushes were committed under reached
        the allowlist from exactly this shape: an author the repository records
        and a committer it does not (bendang fc72de0, pull request #63)."""
        mod = self.module()
        new, refused = mod.new_entries(
            [self.commit(("irvan-putra", "irvan.putra@gmail.com"),
                         ("Instinct Agent", "agent@instinct.com"))],
            {"irvan.putra@gmail.com"})
        self.assertEqual(new, {})
        self.assertEqual(refused, [])

    def test_an_invented_address_is_refused(self):
        """Every shape an agent has invented in this family's history is refused
        by shape, not by name, so the next invention is caught too."""
        mod = self.module()
        for address in ("agent@instinct.com", "agent@instinct.local",
                        "irvan@vanipy.com", "dev@vanipy.com",
                        "singgah@users.noreply.github.com", "someone@box.local"):
            new, refused = mod.new_entries([self.commit(("Someone", address))], set())
            self.assertEqual(new, {}, address)
            self.assertEqual([email for email, _ in refused], [address], address)

    def test_a_real_author_is_recorded(self):
        """The refusals above are not the whole rule: a person still gets in."""
        mod = self.module()
        new, refused = mod.new_entries(
            [self.commit(("Someone", "someone@example.org"))], set())
        self.assertEqual(new, {"someone@example.org": "Someone"})
        self.assertEqual(refused, [])

    def test_a_github_noreply_address_with_an_account_is_a_person(self):
        mod = self.module()
        address = "12345+someone@users.noreply.github.com"
        new, refused = mod.new_entries([self.commit(("Someone", address))], set())
        self.assertEqual(new, {address: "Someone"})
        self.assertEqual(refused, [])

    def test_a_pull_request_records_nobody(self):
        """A contribution is accepted when it lands, and an open pull request has
        not landed. This is the rule the recorder broke on 2026-12-22.

        Both refs a pull request event can carry: a pull_request event's
        refs/pull/<n>/merge, and pull_request_target's, which is the base branch
        and so passes every other check here."""
        mod = self.module()
        for ref in ("refs/pull/63/merge", "refs/heads/main"):
            with self.assertRaises(mod.Refused, msg=ref):
                mod.pushed_branch({"pull_request": {"number": 63}, "ref": ref}, "main")

    def test_a_push_to_a_side_branch_records_nobody(self):
        mod = self.module()
        with self.assertRaises(mod.Refused):
            mod.pushed_branch({"ref": "refs/heads/checks/visual-geometry-main"}, "main")

    def test_a_push_to_the_default_branch_records(self):
        mod = self.module()
        self.assertEqual(mod.pushed_branch({"ref": "refs/heads/main"}, "main"), "main")

    def test_the_workflow_records_only_from_a_push_to_the_default_branch(self):
        """The trigger and the script say the same thing: a pull_request trigger
        is what ran the recorder on an open pull request, and the script refuses
        that event, but only this half stops the run happening at all."""
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        text = pathlib.Path(root, ".github", "workflows", "contributors.yml").read_text()
        triggers = text.split("\non:", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("push:", triggers)
        self.assertIn("branches: [main]", triggers)
        self.assertNotIn("pull_request", triggers)

    def test_the_maintainer_is_never_recorded(self):
        """The recorder writes the allowlist the guard reads, so recording the
        maintainer is how the allowlist starts accepting what the guard refuses.
        His name, his address, and an address one or two edits from his on the
        same domain are all refused; 2026-12-25 was irvan.puta@gmail.com, one
        letter short."""
        mod = self.module()
        maintainers = [("Irvan Putra", "irvan.putra@gmail.com")]
        for name, address in (("irvan-putra", "irvan.puta@gmail.com"),
                              ("irvan-putra", "irvan.putra@gmail.com"),
                              ("Irvan Putra", "someone@example.org"),
                              ("Someone", "irvanputra@gmail.com"),
                              ("Someone", "irvan.putra+ci@gmail.com"),
                              ("irvan-putra", "irvan-putra@users.noreply.github.com")):
            new, refused = mod.new_entries([self.commit((name, address))], set(),
                                           maintainers)
            self.assertEqual(new, {}, address)
            self.assertEqual([email for email, _ in refused], [address], address)

    def test_a_genuine_contributor_is_still_recorded(self):
        """The refusals above are not the whole rule: a person the repository
        does not record yet still gets in, even in a push that also carries the
        maintainer's mistyped address."""
        mod = self.module()
        maintainers = [("Irvan Putra", "irvan.putra@gmail.com")]
        new, refused = mod.new_entries(
            [self.commit(("Someone", "someone@example.org")),
             self.commit(("irvan-putra", "irvan.puta@gmail.com"))], set(), maintainers)
        self.assertEqual(new, {"someone@example.org": "Someone"})
        self.assertEqual([email for email, _ in refused], ["irvan.puta@gmail.com"])


class RecorderRunTests(unittest.TestCase):
    """The recorder end to end: a real contributor reaches CONTRIBUTORS, and the
    maintainer's mistyped address stops the run instead of being recorded."""

    def module(self):
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "ci", "record-contributor.py")
        spec = importlib.util.spec_from_file_location("record_contributor_run", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def run_recorder(self, authors,
                     maintainers="M:\tIrvan Putra <irvan.putra@gmail.com>\n",
                     contributors=""):
        mod = self.module()
        written = {}

        def read_file(repo, path):
            text = {"MAINTAINERS": maintainers, "CONTRIBUTORS": contributors}[path]
            return text, "sha-" + path

        def call(method, path, body=None, accept="application/vnd.github+json"):
            if method == "GET":
                return {"default_branch": "main"}
            written["body"] = body
            return {}

        mod.read_file = read_file
        mod.call = call
        # The budget guard asks the shared pool before the first call; the counters are not what
        # this test is about, so it says there is room.
        real_budget = mod.await_budget
        mod.await_budget = lambda *a, **k: "read"
        self.addCleanup(setattr, mod, "await_budget", real_budget)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        event = {"ref": "refs/heads/main",
                 "commits": [{"timestamp": "2026-12-25T05:00:00+07:00",
                              "author": {"name": n, "email": e}} for n, e in authors]}
        event_path = os.path.join(d, "event.json")
        pathlib.Path(event_path).write_text(json.dumps(event))
        keys = {"GITHUB_REPOSITORY": "irvan-putra/bendang",
                "GITHUB_EVENT_PATH": event_path, "GITHUB_TOKEN": "test"}
        saved = {k: os.environ.get(k) for k in keys}
        os.environ.update(keys)
        try:
            mod.main()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        return written

    def test_a_real_contributor_reaches_contributors(self):
        written = self.run_recorder([("Someone", "someone@example.org")])
        body = base64.b64decode(written["body"]["content"]).decode()
        self.assertIn("E: someone@example.org", body)

    def test_the_mistyped_maintainer_stops_the_run(self):
        with self.assertRaises(SystemExit) as caught:
            self.run_recorder([("irvan-putra", "irvan.puta@gmail.com")])
        self.assertIn("maintainer", str(caught.exception))


class MaintainerShapedIdentityTests(unittest.TestCase):
    """patuh's own identity check refuses the maintainer's near-miss address even
    when a repository's CONTRIBUTORS records it: recording it is what made the
    guard accept it on 2026-12-25."""

    RULE = {"verified_emails": ["irvan.putra@gmail.com",
                                "irvan-putra@users.noreply.github.com"],
            "maintainer_names": ["irvan-putra", "Irvan Putra"],
            "bot_patterns": ["[bot]", "noreply@github.com", "actions@github.com"]}

    def test_the_mistyped_address_is_refused_even_when_recorded(self):
        why = patuh.unowned_identity("irvan-putra", "irvan.puta@gmail.com",
                                     self.RULE, {"irvan.puta@gmail.com"})
        self.assertIn("one or two edits", why)

    def test_the_verified_addresses_still_pass(self):
        for address in ("irvan.putra@gmail.com",
                        "irvan-putra@users.noreply.github.com"):
            self.assertIsNone(patuh.unowned_identity("irvan-putra", address, self.RULE))

    def test_a_genuine_contributor_still_passes(self):
        self.assertIsNone(patuh.unowned_identity("Someone", "someone@example.org",
                                                 self.RULE, {"someone@example.org"}))

    def test_the_platform_senders_pass(self):
        for name, address in (("GitHub Actions Bot", "actions@github.com"),
                              ("GitHub", "noreply@github.com")):
            self.assertIsNone(patuh.unowned_identity(name, address, self.RULE))

    def test_the_maintainers_name_with_another_address_is_refused(self):
        why = patuh.unowned_identity("Irvan Putra", "someone@example.org", self.RULE,
                                     {"someone@example.org"})
        self.assertIn("own name", why)





class TestHardcodedTestPaths(unittest.TestCase):
    """A test that writes to a fixed absolute path passes on the machine that
    wrote it and fails on an isolated CI network. The check must fail on it,
    pass on a path derived from the project, and never pass by accident."""

    def _run(self, files):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        for rel, body in files.items():
            full = os.path.join(d, rel)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(body)
        rep = patuh.Report()
        patuh.check_test_paths(rep, {"app": "fixture"}, d, {})
        return [(sev, msg) for _, sev, _, msg in rep.rows]

    def test_a_test_writing_to_tmp_fails(self):
        rows = self._run({"app/src/test/java/T.java":
                          'void t() throws Exception {\n'
                          '  new FileOutputStream("/tmp/shot.png").close();\n}\n'})
        self.assertEqual("FAIL", rows[0][0])
        self.assertIn("/tmp/shot.png", rows[0][1])

    def test_a_test_writing_to_home_fails(self):
        rows = self._run({"app/src/androidTest/java/T.kt":
                          'fun t() { File("/home/runner/x.png").writeText("x") }\n'})
        self.assertEqual("FAIL", rows[0][0])

    def test_a_path_derived_from_the_project_passes(self):
        rows = self._run({"app/src/test/java/T.java":
                          'void t() throws Exception {\n'
                          '  File f = new File(projectDir, "build/shot.png");\n'
                          '  File g = new File(System.getProperty("java.io.tmpdir"), "x.png");\n'
                          '  String s = "/api/v1/items.json";\n}\n'})
        self.assertEqual("PASS", rows[0][0])

    def test_no_test_sources_is_a_skip_not_a_pass(self):
        rows = self._run({})
        self.assertEqual("SKIP", rows[0][0])

class OfflineEntryTests(unittest.TestCase):
    """The pre-publish gate gets one entry per project; it has to carry the registry's fork flag."""

    PROJECTS = [{"repo": "forked", "fork": True}, {"repo": "plain"}, {"repo": "private", "private": True}]

    def test_a_fork_reaches_the_gate_as_a_fork(self):
        self.assertTrue(patuh.offline_repo_entry("forked", self.PROJECTS)["fork"])

    def test_an_ordinary_repository_is_not_a_fork(self):
        entry = patuh.offline_repo_entry("plain", self.PROJECTS)
        self.assertFalse(entry["fork"])
        self.assertEqual(entry["name"], "plain")

    def test_a_private_repository_keeps_its_flag(self):
        self.assertTrue(patuh.offline_repo_entry("private", self.PROJECTS)["private"])

    def test_an_unregistered_name_is_neither(self):
        entry = patuh.offline_repo_entry("unknown", self.PROJECTS)
        self.assertEqual(entry, {"name": "unknown", "fork": False, "private": False})


class RulesRegistryTests(unittest.TestCase):
    """A rule is a gate only when the file names its check and the run runs it.

    The registry is the answer to rules that live in prose: it fails when an
    entry has no check, when the check does not exist, when the workflow that
    should run it no longer does, and when the run that should have produced
    it produced nothing. Each of those is one test here, plus the guard on the
    real rules.json this repository ships.
    """

    RUNS = {
        "weekly": {"workflow": ".github/workflows/patuh.yml",
                   "invokes": ["patuh.py"], "trigger": "schedule"},
        "push": {"workflow": ".github/workflows/gate-pin.yml",
                 "invokes": ["tools/check_inner_pin.py"], "trigger": "push"},
    }
    WEEKLY = 'on:\n  schedule:\n    - cron: "0 2 * * 1"\nsteps:\n  - run: python3 patuh.py\n'
    PUSH = "on:\n  push:\n    branches: [main]\nsteps:\n  - run: python3 tools/check_inner_pin.py\n"

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        os.makedirs(os.path.join(self.root, ".github", "workflows"))
        os.makedirs(os.path.join(self.root, "tools"))
        self.write(".github/workflows/patuh.yml", self.WEEKLY)
        self.write(".github/workflows/gate-pin.yml", self.PUSH)
        self.write("tools/check_inner_pin.py", "print('ok')\n")

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def rule(self, **over):
        entry = {"id": "default-branch", "rule": "The default branch is main.",
                 "kind": "check", "check": "patuh:default-branch", "where": ["weekly"],
                 "repos": "all repositories", "source": "Irvan, 2026-11-30"}
        entry.update(over)
        return entry

    def run_rules(self, rules, mode=None, emitted=(), source='"default-branch"'):
        rep = patuh.Report()
        patuh.check_rules(rep, {"runs": self.RUNS, "rules": rules}, mode=mode,
                          emitted=emitted, root=self.root, source=source)
        return rep

    def severities(self, rep, cid):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_a_rule_with_a_check_that_runs_passes(self):
        rep = self.run_rules([self.rule()], mode="weekly", emitted=("default-branch",))
        self.assertEqual([], self.severities(rep, "rule-unchecked"))
        self.assertEqual([], self.severities(rep, "rule-not-run"))
        self.assertEqual(["PASS"], self.severities(rep, "rules-registry"))

    def test_a_run_whose_workflow_is_not_here_fails(self):
        runs = {"weekly": {"workflow": ".github/workflows/missing.yml", "invokes": ["patuh.py"]}}
        rep = patuh.Report()
        patuh.check_rules(rep, {"runs": runs, "rules": [self.rule()]}, root=self.root,
                          source='"default-branch"')
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unwired"))
        self.assertIn("is not in this repository", rep.text())

    def test_a_registry_with_no_runs_fails(self):
        rep = patuh.Report()
        patuh.check_rules(rep, {"rules": [self.rule()]}, root=self.root)
        self.assertEqual(["FAIL"], self.severities(rep, "rules-registry"))
        self.assertIn("describes no run", rep.text())

    def test_a_source_that_cannot_be_read_does_not_crash(self):
        # no patuh.py under this root: the reader falls back to an empty source,
        # and a check it cannot find in it is reported rather than raised
        rep = patuh.Report()
        patuh.check_rules(rep, {"runs": self.RUNS, "rules": [self.rule()]}, root=self.root)
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unknown-check"))

    def test_an_entry_that_is_not_an_object_fails(self):
        rep = self.run_rules(["not an object"])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-malformed"))

    def test_an_entry_with_no_id_fails(self):
        rep = self.run_rules([self.rule(id="")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-malformed"))
        self.assertIn("no id", rep.text())

    def test_an_entry_with_no_rule_text_fails(self):
        rep = self.run_rules([self.rule(rule="")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-malformed"))
        self.assertIn("no rule text", rep.text())

    def test_a_judgement_naming_a_signal_patuh_does_not_emit_fails(self):
        rep = self.run_rules([self.rule(kind="judgement", reason="it is a judgement",
                                        check="", signal="patuh:no-such-check")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unknown-check"))
        self.assertIn("does not emit", rep.text())

    def test_a_kind_that_is_neither_check_nor_judgement_fails(self):
        rep = self.run_rules([self.rule(kind="opinion")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-malformed"))
        self.assertIn("neither a check nor a judgement", rep.text())

    def test_a_check_reference_of_the_wrong_shape_fails(self):
        rep = self.run_rules([self.rule(check="patuh:Default Branch")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unchecked"))
        self.assertIn("neither patuh:", rep.text())

    def test_a_run_named_as_a_string_is_read_as_one_run(self):
        rep = self.run_rules([self.rule(where="weekly")], mode="weekly",
                             emitted=("default-branch",))
        self.assertEqual([], self.severities(rep, "rule-unwired"))

    def test_a_rule_that_names_no_run_fails(self):
        rep = self.run_rules([self.rule(where=[])])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unwired"))
        self.assertIn("which run enforces it", rep.text())

    def test_a_rule_with_no_check_fails(self):
        rep = self.run_rules([self.rule(check="")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unchecked"))

    def test_a_check_nothing_emits_fails(self):
        rep = self.run_rules([self.rule(check="patuh:no-such-check")],
                             source='"default-branch"')
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unknown-check"))

    def test_a_script_that_is_not_there_fails(self):
        rep = self.run_rules([self.rule(check="script:tools/missing.py")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unknown-check"))

    def test_a_script_that_is_there_passes(self):
        rep = self.run_rules([self.rule(check="script:tools/check_inner_pin.py",
                                        where=["push"])], mode="push")
        self.assertEqual([], self.severities(rep, "rule-unknown-check"))
        self.assertEqual([], self.severities(rep, "rule-unwired"))

    def test_a_workflow_that_stopped_running_the_check_fails(self):
        self.write(".github/workflows/patuh.yml",
                   'on:\n  schedule:\n    - cron: "0 2 * * 1"\nsteps:\n  - run: echo nothing\n')
        rep = self.run_rules([self.rule()], mode="weekly", emitted=("default-branch",))
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unwired"))

    def test_a_workflow_that_lost_its_schedule_fails(self):
        self.write(".github/workflows/patuh.yml",
                   "on:\n  workflow_dispatch:\nsteps:\n  - run: python3 patuh.py\n")
        rep = self.run_rules([self.rule()], mode="weekly", emitted=("default-branch",))
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unwired"))

    def test_a_check_that_emitted_nothing_in_its_own_run_fails(self):
        rep = self.run_rules([self.rule()], mode="weekly", emitted=())
        self.assertEqual(["FAIL"], self.severities(rep, "rule-not-run"))

    def test_a_count_taken_with_reads_refused_says_it_is_a_floor(self):
        # 28 December 2026: "summary: 771 pass, ... 383 fail" on a run with 233 skips, 27 of them
        # the release read answering "403: budget floor". Nothing on the line said a quarter of the
        # run had seen nothing, so the number read as a total.
        rep = patuh.Report()
        rep.add("p", patuh.FAIL, "commit-type", "one commit does not start with a kind")
        self.assertNotIn("a floor", rep.text())
        rep.add("(registry)", patuh.WARN, "rate-limit",
                "the run stopped reading at the budget floor with 300 request(s) left")
        text = rep.text()
        self.assertIn("summary:", text)
        self.assertIn("a floor, not a total", text)
        self.assertIn("what the run could see", text)

    def test_a_gallery_catalog_that_cannot_be_read_skips_its_own_check_by_name(self):
        # 28 December 2026: the catalog answered "503 Backend.max_conn reached", the skip was
        # recorded under gallery-fetch only, and the weekly run failed with "rule-not-run
        # gallery-card ... gallery-version emitted nothing". The rule names gallery-version, so the
        # skip has to be recorded under that id or the rule reads as one nothing enforces.
        rep = patuh.Report()

        def refuse(url):
            raise OSError("503 Backend.max_conn reached")

        cards = patuh.gallery_fetch(rep, {"gallery": {"apps_url": "https://example.test/apps.json"}},
                                    load=refuse)
        self.assertEqual([], cards)
        checks = {c: (sev, text) for _, sev, c, text in rep.rows}
        self.assertIn("gallery-version", checks, "the rule's own check id says what happened")
        self.assertEqual("SKIP", checks["gallery-version"][0])
        self.assertIn("could not be fetched", checks["gallery-version"][1])
        self.assertIn("503 Backend.max_conn reached", checks["gallery-version"][1])
        self.assertEqual("SKIP", checks["gallery-fetch"][0])
        # And the harness now judges the rule as not judged rather than as not run.
        rep2 = patuh.Report()
        patuh.check_rules(rep2, {"runs": self.RUNS, "rules": [self.rule()]}, mode="weekly",
                          emitted=(), skipped={"gallery-version": "catalog could not be fetched"},
                          root=self.root, source='"gallery-version"')
        self.assertEqual([], self.severities(rep2, "rule-not-run"))

    def test_a_check_that_was_skipped_leaves_its_rule_not_judged(self):
        # The budget floor skipped the release read on 2026-12-27 and two rules whose checks live
        # inside it came back as "emitted nothing" - a rule nothing enforces - when the truth was
        # that the run could not judge them (Irvan, 2026-12-27 19:23).
        rep = patuh.Report()
        patuh.check_rules(rep, {"runs": self.RUNS, "rules": [self.rule()]}, mode="weekly",
                          emitted=(), skipped={"default-branch": "budget floor"},
                          root=self.root, source='"default-branch"')
        self.assertEqual([], self.severities(rep, "rule-not-run"))
        self.assertEqual(["SKIP"], self.severities(rep, "rule-not-judged"))
        reasons = [t for _, _, c, t in rep.rows if c == "rule-not-judged"]
        self.assertIn("budget floor", reasons[0])
        self.assertIn("not judged", reasons[0])

    def test_another_run_does_not_judge_presence(self):
        """The push run is not the weekly run: a weekly rule is not 'not run' there."""
        rep = self.run_rules([self.rule()], mode="push", emitted=())
        self.assertEqual([], self.severities(rep, "rule-not-run"))

    def test_a_standalone_read_judges_no_presence(self):
        rep = self.run_rules([self.rule()], mode=None, emitted=())
        self.assertEqual([], self.severities(rep, "rule-not-run"))

    def test_a_judgement_rule_is_reported_with_its_reason(self):
        rep = self.run_rules([self.rule(kind="judgement", check=None,
                                        reason="only a reader can tell", where=None)])
        self.assertEqual([], self.severities(rep, "rule-unchecked"))
        self.assertEqual(["INFO"], self.severities(rep, "rule-judgement"))
        self.assertEqual(["PASS"], self.severities(rep, "rules-registry"))

    def test_a_judgement_rule_without_a_reason_fails(self):
        rep = self.run_rules([self.rule(kind="judgement", check=None, reason="")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-undecided"))

    def test_a_rule_without_a_source_fails(self):
        rep = self.run_rules([self.rule(source="")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-no-source"))

    def test_a_rule_without_a_scope_fails(self):
        rep = self.run_rules([self.rule(repos="")])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-no-scope"))

    def test_a_duplicate_id_fails(self):
        rep = self.run_rules([self.rule(), self.rule()])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-duplicate"))

    def test_a_run_nobody_described_fails(self):
        rep = self.run_rules([self.rule(where=["nightly"])])
        self.assertEqual(["FAIL"], self.severities(rep, "rule-unwired"))

    def test_an_empty_registry_fails(self):
        rep = self.run_rules([])
        self.assertEqual(["FAIL"], self.severities(rep, "rules-registry"))

    def test_the_registry_this_repository_ships_is_clean(self):
        """The file, its runs and its check ids all have to agree with patuh.py."""
        with open(os.path.join(patuh.REPO_DIR, "rules.json"), encoding="utf-8") as f:
            doc = json.load(f)
        rep = patuh.Report()
        patuh.check_rules(rep, doc, mode=None, root=patuh.REPO_DIR)
        fails = [(c, m) for _, s, c, m in rep.rows if s == "FAIL"]
        self.assertEqual([], fails)
        self.assertEqual(["PASS"], self.severities(rep, "rules-registry"))
        self.assertGreaterEqual(len(doc["rules"]), 10)

    def test_the_weekly_run_is_where_the_registry_is_read(self):
        """A registry nothing runs is the same gap in another file."""
        with open(os.path.join(patuh.REPO_DIR, ".github", "workflows", "patuh.yml"),
                  encoding="utf-8") as f:
            self.assertIn("patuh.py", f.read())


class WorkflowTokenTests(unittest.TestCase):
    """patuh holds no personal token (Irvan, app chat 2026-12-13).

    The token that read private repositories was deleted; nothing checked that
    a second one never came back. Every workflow file is read, not one by name.
    """

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        os.makedirs(os.path.join(self.root, ".github", "workflows"))

    def write(self, name, text):
        with open(os.path.join(self.root, ".github", "workflows", name),
                  "w", encoding="utf-8") as f:
            f.write(text)

    def run_check(self):
        rep = patuh.Report()
        patuh.check_workflow_tokens(rep, root=self.root)
        return {cid: sev for _, sev, cid, _ in rep.rows}

    def test_the_runs_own_token_passes(self):
        self.write("a.yml", "env:\n  GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n")
        self.assertEqual("PASS", self.run_check()["workflow-token"])

    def test_any_other_secret_fails(self):
        self.write("a.yml", "env:\n  T: ${{ secrets.CADANG_TOKEN }}\n")
        self.assertEqual("FAIL", self.run_check()["workflow-token"])

    def test_one_bad_workflow_among_good_ones_fails(self):
        self.write("a.yml", "env:\n  GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n")
        self.write("b.yml", "env:\n  T: ${{ secrets.PRIVATE_READ_TOKEN }}\n")
        self.assertEqual("FAIL", self.run_check()["workflow-token"])

    def test_a_repository_with_no_workflows_directory_fails(self):
        bare = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bare)
        rep = patuh.Report()
        patuh.check_workflow_tokens(rep, root=bare)
        self.assertEqual("FAIL", {cid: sev for _, sev, cid, _ in rep.rows}["workflow-token"])

    def test_no_workflows_fails_rather_than_passing_on_nothing(self):
        self.assertEqual("FAIL", self.run_check()["workflow-token"])

    def test_this_repository_holds_no_personal_token(self):
        # One named exception since 2026-12-26 16:36: the read-only project
        # token the board half needs, declared in conventions.json. Every other
        # secret name is still a failure, which the tests above pin.
        import json as _json
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "conventions.json"), encoding="utf-8") as f:
            conv = _json.load(f)
        rep = patuh.Report()
        patuh.check_workflow_tokens(rep, rule=conv.get("workflow_token", {}))
        self.assertEqual([], [(c, m) for _, s, c, m in rep.rows if s == "FAIL"])

    def test_a_secret_outside_the_named_exception_still_fails(self):
        self.write("a.yml", "env:\n  P: ${{ secrets.PATUH_PROJECT_TOKEN }}\n")
        self.write("b.yml", "env:\n  T: ${{ secrets.CADANG_TOKEN }}\n")
        rep = patuh.Report()
        patuh.check_workflow_tokens(rep, root=self.root,
                                    rule={"allowed_secrets": ["PATUH_PROJECT_TOKEN"]})
        rows = {c: s for _, s, c, _ in rep.rows}
        self.assertEqual("FAIL", rows.get("workflow-token"),
                         "an undeclared secret must still fail")

    def test_the_named_exception_alone_passes(self):
        self.write("a.yml", "env:\n  P: ${{ secrets.PATUH_PROJECT_TOKEN }}\n")
        rep = patuh.Report()
        patuh.check_workflow_tokens(rep, root=self.root,
                                    rule={"allowed_secrets": ["PATUH_PROJECT_TOKEN"]})
        self.assertEqual("PASS", {c: s for _, s, c, _ in rep.rows}.get("workflow-token"))


class RepoWriteTests(unittest.TestCase):
    """Never write to a repository outside irvan-putra (Irvan, app chat 2026-12-26).

    Reads are left alone: patuh reads other people's public repositories by
    design. What fails is a write shape that carries another owner - a commit
    pin, a checkout, a dispatch, an API write or a push - unless the repository
    is one of the two named exceptions with the date he said so.
    """

    CONV = {"repo_writes": {"owner": "irvan-putra", "exceptions": [
        {"repo": "buat-club/buat-club.github.io", "what": "pushed the club site",
         "approved": "2026-10-24"}]}}

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        os.makedirs(os.path.join(self.root, ".github", "workflows"))
        os.makedirs(os.path.join(self.root, "tools"))
        os.makedirs(os.path.join(self.root, "ci"))
        self.write("ci/push.sh", "git push origin main\n")

    def write(self, rel, text):
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def run_check(self, conv=None):
        rep = patuh.Report()
        patuh.check_repo_writes(rep, conv or self.CONV, root=self.root)
        return rep

    def severities(self, rep, cid="write-owner"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_a_pin_of_another_owners_workflow_fails(self):
        self.write(".github/workflows/a.yml",
                   "      - uses: someone/other/.github/workflows/gate.yml@%s\n" % ("a" * 40))
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_an_exception_that_names_no_repository_fails(self):
        conv = {"repo_writes": {"owner": "irvan-putra",
                                "exceptions": [{"what": "no repo named here",
                                                "approved": "2026-10-24"}]}}
        rep = self.run_check(conv)
        self.assertEqual(["FAIL"], self.severities(rep))
        self.assertIn("names no repository", rep.text())

    def test_a_pin_inside_the_account_passes(self):
        self.write(".github/workflows/a.yml",
                   "      - uses: irvan-putra/patuh/.github/workflows/release-gate.yml@%s\n" % ("a" * 40))
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_tag_pinned_action_is_not_a_write(self):
        self.write(".github/workflows/a.yml", "      - uses: actions/checkout@v4\n")
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_checkout_of_another_repository_fails(self):
        self.write(".github/workflows/a.yml",
                   "        with: { repository: someone/other, path: x }\n")
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_a_named_exception_passes(self):
        self.write(".github/workflows/a.yml",
                   "        with: { repository: buat-club/buat-club.github.io, path: x }\n")
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_an_exception_without_a_date_fails(self):
        conv = {"repo_writes": {"exceptions": [{"repo": "buat-club/buat-club.github.io"}]}}
        self.write(".github/workflows/a.yml", "      - uses: actions/checkout@v4\n")
        self.assertIn("FAIL", self.severities(self.run_check(conv)))
        self.assertNotIn("PASS", self.severities(self.run_check(conv)))

    def test_a_dispatch_to_another_owner_fails(self):
        self.write(".github/workflows/a.yml",
                   "        run: gh workflow run deploy.yml --repo someone/other\n")
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_an_api_write_to_another_owner_fails(self):
        self.write(".github/workflows/a.yml",
                   "        run: curl -X POST https://api.github.com/repos/someone/other/dispatches\n")
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_a_write_split_over_a_continuation_fails(self):
        self.write(".github/workflows/a.yml",
                   "        run: curl -X POST \\\n          https://api.github.com/repos/someone/other/issues\n")
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_a_read_of_another_repository_passes(self):
        self.write(".github/workflows/a.yml",
                   "        run: curl -s https://api.github.com/repos/someone/other/contents/x\n")
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_commented_out_write_is_not_a_write(self):
        self.write(".github/workflows/a.yml",
                   "#   git push https://github.com/someone/other.git main\n")
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_no_files_fails_rather_than_passing_on_nothing(self):
        shutil.rmtree(os.path.join(self.root, ".github"))
        shutil.rmtree(os.path.join(self.root, "tools"))
        shutil.rmtree(os.path.join(self.root, "ci"))
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_this_repository_writes_only_inside_the_account(self):
        rep = patuh.Report()
        with open(os.path.join(patuh.REPO_DIR, "conventions.json"), encoding="utf-8") as f:
            conv = json.load(f)
        patuh.check_repo_writes(rep, conv, root=patuh.REPO_DIR)
        self.assertEqual([], [(c, m) for _, s, c, m in rep.rows if s == "FAIL"])


class CommitTitleTests(unittest.TestCase):
    """Every commit title carries its issue number (Irvan, app chat 2026-12-26 10:32).

    Judged from the minute he said it, so history already written is not
    failed. A commit passes on either half: "(#6)" in the title, or an issue
    link in the body. Bots and merge commits are exempt.
    """

    RULE = {"owner": "irvan-putra", "since": "2026-12-26T10:32:00+07:00"}
    IDENTITY = {"bot_patterns": ["[bot]", "noreply@github.com", "actions@github.com"]}

    def commit(self, subject, body="", date="2026-12-26T11:00:00+07:00",
               author=("irvan-putra", "irvan.putra@gmail.com"), sha="a" * 40):
        return {"sha": sha, "author": author, "date": date, "subject": subject, "body": body}

    def run_check(self, commits, rule=None):
        rep = patuh.Report()
        patuh.check_commit_titles(rep, [{"name": "patuh"}], rule or self.RULE, "/tmp",
                                  log=lambda owner, repo, workdir: commits,
                                  identity_rule=self.IDENTITY)
        return rep

    def severities(self, rep, cid="commit-title"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_a_title_with_an_issue_number_passes(self):
        self.assertEqual(["PASS"], self.severities(self.run_check(
            [self.commit("Fix the empty navigation stack (#6)")])))

    def test_a_title_with_no_issue_fails(self):
        # the repository's own row, then the summary row
        self.assertEqual(["FAIL", "FAIL"], self.severities(self.run_check(
            [self.commit("Fix the empty navigation stack")])))

    def test_a_body_issue_link_passes_when_the_title_has_none(self):
        self.assertEqual(["PASS"], self.severities(self.run_check(
            [self.commit("Fix the empty navigation stack",
                         "See https://github.com/irvan-putra/patuh/issues/6#issuecomment-1")])))

    def test_a_commit_before_the_rule_is_not_judged(self):
        self.assertEqual(["PASS"], self.severities(self.run_check(
            [self.commit("Old work with no issue", date="2026-12-26T10:31:00+07:00")])))

    def test_a_bot_commit_is_exempt(self):
        self.assertEqual(["PASS"], self.severities(self.run_check(
            [self.commit("Discovery: auto-register new repos as inventory-only",
                         author=("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com"))])))

    def test_a_merge_commit_is_exempt(self):
        self.assertEqual(["PASS"], self.severities(self.run_check(
            [self.commit("Merge pull request #12 from irvan-putra/branch")])))

    def test_one_untitled_commit_among_titled_ones_fails(self):
        rep = self.run_check([self.commit("Good one (#6)", sha="b" * 40),
                              self.commit("No issue here", sha="c" * 40)])
        self.assertEqual(["FAIL", "FAIL"], self.severities(rep))

    def test_a_rule_with_no_start_fails(self):
        rep = self.run_check([self.commit("Fine (#6)")], rule={"owner": "irvan-putra"})
        self.assertEqual(["FAIL"], self.severities(rep))

    def test_a_commit_named_as_not_amendable_is_skipped(self):
        rule = dict(self.RULE, cannot_be_amended=[
            {"repo": "patuh", "sha": "a" * 40,
             "why": "pushed before this half of the rule; main is a protected branch"}])
        rep = self.run_check([self.commit("No issue here")], rule=rule)
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_not_amendable_entry_with_no_reason_fails(self):
        rule = dict(self.RULE, cannot_be_amended=[{"repo": "patuh", "sha": "a" * 40}])
        rep = self.run_check([self.commit("Fine (#6)")], rule=rule)
        self.assertIn("FAIL", self.severities(rep))

    def test_a_history_that_cannot_be_read_fails(self):
        rep = patuh.Report()

        def broken(owner, repo, workdir):
            raise RuntimeError("clone failed")

        patuh.check_commit_titles(rep, [{"name": "patuh"}], self.RULE, "/tmp",
                                  log=broken, identity_rule=self.IDENTITY)
        self.assertEqual(["FAIL"], self.severities(rep))


class IssueFirstTests(unittest.TestCase):
    """The issue existed before the commit that does the work.

    GitHub records each issue's creation time (Irvan, app chat 2026-12-26
    10:38), so this is a comparison, not a judgement: the commit's author date
    against the issue's created_at. The blind spot is part of the rule - the
    check sees the commit, not the work before it.
    """

    RULE = {"owner": "irvan-putra", "since": "2026-12-26T10:32:00+07:00"}

    def commit(self, subject, author_date="2026-12-26T11:00:00+07:00", body="",
               sha="a" * 40):
        return {"sha": sha, "author": ("irvan-putra", "irvan.putra@gmail.com"),
                "author_date": author_date, "date": author_date,
                "subject": subject, "body": body}

    def run_check(self, commits, created="2026-12-26T10:00:00+07:00", fail_lookup=False):
        self.calls = []

        def get(url):
            self.calls.append(url)
            if fail_lookup:
                raise RuntimeError("404 not found")
            return {"created_at": created}

        rep = patuh.Report()
        patuh.check_issue_first(rep, [{"name": "patuh"}], self.RULE, "/tmp",
                                log=lambda owner, repo, workdir: commits, get=get)
        return rep

    def severities(self, rep, cid="issue-first"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def messages(self, rep, cid="issue-first"):
        return [m for _, _, c, m in rep.rows if c == cid]

    def test_an_issue_opened_before_the_commit_passes(self):
        self.assertEqual(["PASS"], self.severities(self.run_check(
            [self.commit("Fix the stack (#6)")])))
        # the issue is read under its owner, never as a bare repository name
        self.assertEqual(["https://api.github.com/repos/irvan-putra/patuh/issues/6"], self.calls)

    def test_an_issue_opened_after_the_commit_fails_and_names_both(self):
        rep = self.run_check([self.commit("Fix the stack (#6)")],
                             created="2026-12-26T12:00:00+07:00")
        self.assertEqual(["FAIL", "FAIL"], self.severities(rep))
        message = " ".join(self.messages(rep))
        self.assertIn("2026-12-26T12:00:00+07:00", message)
        self.assertIn("2026-12-26T11:00:00+07:00", message)

    def test_a_commit_before_the_rule_is_not_judged(self):
        rep = self.run_check([self.commit("Old work (#1)",
                                          author_date="2026-12-26T10:31:00+07:00")],
                             created="2026-12-26T12:00:00+07:00")
        self.assertEqual(["PASS"], self.severities(rep))
        self.assertEqual([], self.calls)

    def test_a_commit_naming_no_issue_is_left_to_the_title_rule(self):
        rep = self.run_check([self.commit("No issue named")])
        self.assertEqual(["PASS"], self.severities(rep))
        self.assertEqual([], self.calls)

    def test_an_issue_that_cannot_be_read_is_not_a_verdict(self):
        # Was "fails closed". A read that failed proved nothing about the order,
        # and writing it down as a failure is the same fault as the 403 budget
        # floor being read as drift: the checker could not see, and said the
        # commit was wrong (Irvan, via main, 2026-12-29 15:39).
        rep = self.run_check([self.commit("Fix the stack (#6)")], fail_lookup=True)
        self.assertNotIn("FAIL", self.severities(rep))
        self.assertIn("REVIEW", self.severities(rep))
        self.assertIn("could not be read", " ".join(self.messages(rep)))
        # and no PASS summary beside it: the run did not judge this commit
        self.assertNotIn("PASS", self.severities(rep))

    def test_a_body_link_resolves_the_issue_in_that_repository(self):
        self.run_check([self.commit("Fix the stack",
                                    body="See https://github.com/irvan-putra/kemas/issues/12")])
        self.assertEqual(["https://api.github.com/repos/irvan-putra/kemas/issues/12"], self.calls)

    def test_one_issue_is_read_once_for_many_commits(self):
        self.run_check([self.commit("One (#6)", sha="b" * 40),
                        self.commit("Two (#6)", sha="c" * 40)])
        self.assertEqual(1, len(self.calls))

    def test_a_rule_with_no_start_fails(self):
        rep = patuh.Report()
        patuh.check_issue_first(rep, [{"name": "patuh"}], {"owner": "irvan-putra"}, "/tmp",
                                log=lambda o, r, w: [], get=lambda url: {"created_at": None})
        self.assertEqual(["FAIL"], self.severities(rep))


class DeclaredWriteTests(unittest.TestCase):
    """Every network write in patuh's own source is declared (Irvan, app chat 2026-12-26 10:39).

    The narrow part of "patuh reports, it never changes a project": the API
    write calls and the GraphQL documents are in the source, so they can be
    read. A write made by hand or by another program is outside it, which is
    why the wider rule stays judgement.
    """

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        os.makedirs(os.path.join(self.root, "tools"))
        self.write("patuh.py", "def api_get(url):\n    pass\n")

    def write(self, rel, text):
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def run_check(self):
        rep = patuh.Report()
        patuh.check_declared_writes(rep, root=self.root)
        return rep

    def severities(self, rep, cid="declared-writes"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_reading_only_passes(self):
        self.write("tools/discover.py", 'x = patuh.api_get("%s/repos/o/r/issues" % base)\n')
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_write_to_its_own_issues_passes(self):
        self.write("tools/discover.py",
                   'api_write("POST", "%s/repos/o/patuh/issues" % base, {"title": "t"})\n')
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_root_with_no_tools_directory_reads_only_patuh_py(self):
        bare = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bare)
        with open(os.path.join(bare, "patuh.py"), "w", encoding="utf-8") as f:
            f.write("def api_get(url):\n    pass\n")
        rep = patuh.Report()
        patuh.check_declared_writes(rep, root=bare)
        self.assertEqual(["PASS"], [s for _, s, c, _ in rep.rows if c == "declared-writes"])

    def test_a_tools_entry_that_is_not_a_file_is_passed_over(self):
        os.makedirs(os.path.join(self.root, "tools", "notes.py"))
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_registry_write_is_counted_as_its_own_kind(self):
        self.write("tools/record.py", 'open("projects.json", "w")\n')
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_final_line_ending_in_a_backslash_is_still_returned(self):
        lines = patuh._logical_lines("first \\\n")
        self.assertEqual(1, len(lines))
        self.assertTrue(lines[0][1].startswith("first "), lines)

    def test_a_write_to_another_repository_fails(self):
        self.write("tools/discover.py",
                   'api_write("POST", "%s/repos/someone/other/issues" % base, {"title": "t"})\n')
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_a_graphql_read_passes(self):
        self.write("patuh.py", 'q = "query { viewer { login } }"\napi_post(GH_API + "/graphql", {"query": q}, token)\n')
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_graphql_mutation_fails(self):
        self.write("patuh.py", 'q = "mutation { addStar(input: {}) { clientMutationId } }"\n'
                               'api_post(GH_API + "/graphql", {"query": q}, token)\n')
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_the_word_mutation_in_prose_is_not_a_document(self):
        self.write("tools/discover.py", '# a mutation made by hand is outside what source shows\n')
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_definition_is_not_a_call(self):
        self.write("tools/discover.py", "def api_write(method, url, payload):\n    pass\n")
        self.assertEqual(["PASS"], self.severities(self.run_check()))

    def test_a_missing_patuh_py_fails_rather_than_passing_on_nothing(self):
        os.remove(os.path.join(self.root, "patuh.py"))
        self.assertEqual(["FAIL"], self.severities(self.run_check()))

    def test_this_repository_declares_every_write(self):
        rep = patuh.Report()
        patuh.check_declared_writes(rep)
        self.assertEqual([], [(c, m) for _, s, c, m in rep.rows if s == "FAIL"])


class IssueRecordedTests(unittest.TestCase):
    """Every open issue is recorded: on its board, or in its roadmap.

    Irvan, app chat 2026-12-26 10:40 and 10:43. New issues are fine; an issue
    that misses the board's Idea column or gets forgotten is not. Where there is
    no board the roadmap carries it, and where there is neither the repository
    fails while an issue is open.
    """

    RULE = {"owner": "irvan-putra", "status_field": "Status"}

    def project(self, fields=("Status",), pid="P_1", title="Roadmap"):
        return {"id": pid, "number": 1, "title": title,
                "fields": {"nodes": [{"name": f} for f in fields]}}

    def item(self, number, status="Ideas", typename="Issue"):
        values = [{"name": status, "field": {"name": "Status"}}] if status else []
        return {"content": {"__typename": typename, "number": number},
                "fieldValues": {"nodes": values}}

    def run_check(self, projects, issues, item_pages, error=None, files=None):
        calls = {"items": 0}

        def post(query, variables):
            if error:
                return {"errors": [{"message": error}]}
            if "projectsV2" in query:
                return {"data": {"repository": {
                    "issues": {"nodes": [{"number": n, "title": "Issue %d" % n} for n in issues],
                               "pageInfo": {"hasNextPage": False}},
                    "projectsV2": {"nodes": projects}}}}
            page = item_pages[min(calls["items"], len(item_pages) - 1)]
            calls["items"] += 1
            last = calls["items"] >= len(item_pages)
            return {"data": {"node": {"items": {
                "pageInfo": {"hasNextPage": not last, "endCursor": "c"},
                "nodes": page}}}}

        def fetch(url):
            for path, body in (files or {}).items():
                if url.endswith("/" + path):
                    return body.encode()
            raise RuntimeError("404")

        def get(url):
            raise RuntimeError("no API in this test, the raw fallback is the one under test")

        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "bendang"}], self.RULE,
                                   post=post, fetch=fetch, get=get)
        return rep

    def severities(self, rep, cid="issue-recorded"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def messages(self, rep, cid="issue-recorded"):
        return " | ".join(m for _, _, c, m in rep.rows if c == cid)

    # -- a board -----------------------------------------------------------------
    def test_a_complete_board_passes(self):
        rep = self.run_check([self.project()], [1, 2], [[self.item(1), self.item(2)]])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_an_open_issue_missing_from_the_board_fails(self):
        rep = self.run_check([self.project()], [1, 7], [[self.item(1)]])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("#7", self.messages(rep))

    def test_an_item_with_no_status_fails(self):
        rep = self.run_check([self.project()], [1, 5], [[self.item(1), self.item(5, status=None)]])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("#5", self.messages(rep))

    def test_a_board_without_a_status_field_is_a_skip_not_a_pass(self):
        rep = self.run_check([self.project(fields=("Area",))], [1], [[self.item(1)]])
        self.assertIn("SKIP", self.severities(rep))
        self.assertIn("no 'Status' field", self.messages(rep))

    def test_an_unreadable_board_fails_closed(self):
        rep = self.run_check([self.project()], [1], [[self.item(1)]], error="Resource not accessible")
        self.assertIn("FAIL", self.severities(rep))

    def test_a_second_page_of_items_is_read(self):
        rep = self.run_check([self.project()], [1, 2], [[self.item(1)], [self.item(2)]])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_pull_request_on_the_board_is_not_an_issue(self):
        rep = self.run_check([self.project()], [1],
                             [[self.item(1), self.item(9, typename="PullRequest")]])
        self.assertEqual(["PASS"], self.severities(rep))

    # -- a roadmap ---------------------------------------------------------------
    def test_a_roadmap_that_names_the_issue_number_passes(self):
        rep = self.run_check([], [3], [[]],
                             files={"README.md": "## Roadmap\n\n- [#3 Do the thing](https://x/3)\n"})
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_roadmap_that_names_the_title_passes(self):
        rep = self.run_check([], [3], [[]],
                             files={"README.md": "## Roadmap\n\n- Issue 3, in prose\n"})
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_roadmap_missing_an_issue_fails_and_names_it(self):
        rep = self.run_check([], [3, 4], [[]],
                             files={"README.md": "## Roadmap\n\n- [#3 Do the thing](https://x/3)\n"})
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("#4", self.messages(rep))

    def test_a_roadmap_file_is_read_when_the_readme_has_no_section(self):
        rep = self.run_check([], [4], [[]],
                             files={"README.md": "# Project\n\nNothing here.\n",
                                    "ROADMAP.md": "# Roadmap\n\n- [#4 Do it](https://x/4)\n"})
        self.assertEqual(["PASS"], self.severities(rep))

    def test_no_board_and_no_roadmap_with_an_issue_fails(self):
        rep = self.run_check([], [1, 2], [[]], files={"README.md": "# Project\n"})
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("no board and no roadmap", self.messages(rep))

    def test_no_board_and_no_open_issue_has_nothing_to_check(self):
        rep = self.run_check([], [], [[]])
        self.assertEqual(["INFO", "PASS"], self.severities(rep))
        self.assertIn("nothing to record", self.messages(rep))


class IssueProvenanceTests(unittest.TestCase):
    """A new issue says where it came from and why it can wait (Irvan, 2026-12-26 10:50)."""

    RULE = {"owner": "irvan-putra", "since": "2026-12-26T10:50:00+07:00",
            "lines": ["From:", "Why later:"]}

    def run_check(self, issues):
        def post(query, variables):
            return {"data": {"repository": {"issues": {"nodes": issues}}}}
        rep = patuh.Report()
        patuh.check_issue_provenance(rep, [{"name": "patuh"}], self.RULE, post=post)
        return rep

    def issue(self, number=1, created="2026-12-26T11:00:00+07:00", body=""):
        return {"number": number, "createdAt": created, "bodyText": body}

    def severities(self, rep, cid="issue-provenance"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_both_lines_passes(self):
        rep = self.run_check([self.issue(body="From: the app chat, 10:50\nWhy later: it needs the budget number\nStandalone: yes\n")])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_missing_line_fails(self):
        rep = self.run_check([self.issue(body="From: the app chat\nStandalone: yes\n")])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("Why later:", " ".join(m for _, _, c, m in rep.rows if c == "issue-provenance"))

    def test_a_label_with_nothing_after_it_fails(self):
        rep = self.run_check([self.issue(body="From: the app chat\nWhy later:\nStandalone: yes\n")])
        self.assertIn("FAIL", self.severities(rep))

    def test_an_issue_before_the_rule_is_not_judged(self):
        rep = self.run_check([self.issue(created="2026-12-26T10:49:00+07:00", body="no lines at all")])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_rule_with_no_start_fails_before_reading_anything(self):
        rep = patuh.Report()
        patuh.check_issue_provenance(rep, [{"name": "patuh"}], {"owner": "irvan-putra"},
                                     post=lambda q, v: self.fail("read an issue"))
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.FAIL)])
        self.assertIn("names no start", rep.rows[0][3])

    def test_no_post_and_no_token_is_a_skip(self):
        saved = patuh.GH_TOKEN
        patuh.GH_TOKEN = ""
        self.addCleanup(setattr, patuh, "GH_TOKEN", saved)
        rep = patuh.Report()
        patuh.check_issue_provenance(rep, [{"name": "patuh"}], self.RULE)
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.SKIP)])
        self.assertIn("no token", rep.rows[0][3])

    def test_no_post_with_a_token_asks_the_api(self):
        saved_token, saved_post = patuh.GH_TOKEN, patuh.api_post
        patuh.GH_TOKEN = "t"
        calls = []

        def fake_post(url, payload, token):
            calls.append((url, payload, token))
            return {"data": {"repository": {"issues": {"nodes": []}}}}

        patuh.api_post = fake_post
        self.addCleanup(setattr, patuh, "GH_TOKEN", saved_token)
        self.addCleanup(setattr, patuh, "api_post", saved_post)
        rep = patuh.Report()
        patuh.check_issue_provenance(rep, [{"name": "patuh"}], self.RULE)
        self.assertEqual(1, len(calls), "the built-in poster is used when none is passed")
        self.assertTrue(calls[0][0].endswith("/graphql"))

    def test_a_fork_is_outside_the_judging(self):
        rep = patuh.Report()
        patuh.check_issue_provenance(rep, [{"name": "f", "fork": True}], self.RULE,
                                     post=lambda q, v: self.fail("a fork is not read"))
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_a_graphql_error_fails_closed(self):
        rep = patuh.Report()
        patuh.check_issue_provenance(rep, [{"name": "patuh"}], self.RULE,
                                     post=lambda q, v: {"errors": [{"message": "boom"}]})
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("not proven either way", rep.text())

    def test_a_long_list_says_how_many_more_it_did_not_name(self):
        """semat had nine issues with no stated origin; the message named six and stopped, so it
        read as the whole list. The count and the names must agree."""
        issues = [self.issue(number=n, body="From: the build\n") for n in range(1, 10)]
        rep = self.run_check(issues)
        text = " ".join(m for _, _, c, m in rep.rows if c == "issue-provenance")
        self.assertIn("9 issue(s)", text)
        self.assertIn("and 3 more", text)

    def test_an_issue_with_neither_follows_nor_standalone_fails(self):
        rep = self.run_check([self.issue(body="From: the app chat\nWhy later: it waits\n")])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("Follows: #N or Standalone: yes", rep.text())

    def test_a_follows_target_that_cannot_be_read_fails(self):
        def post(query, variables):
            return {"data": {"repository": {"issues": {"nodes": [
                self.issue(body="From: the app chat\nWhy later: it waits\nFollows: #7\n")]}}}}

        def get(url):
            raise OSError("404")

        rep = patuh.Report()
        patuh.check_issue_provenance(rep, [{"name": "patuh"}], self.RULE, post=post, get=get)
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("Follows: #7, which cannot be read", rep.text())


class RoadmapBudgetTests(unittest.TestCase):
    """20 open items, growing from 21, fail at 41 (Irvan, app chat 2026-12-26 10:53 and 10:54)."""

    RULE = {"owner": "irvan-putra", "budget": 20, "buffer": 20, "fail_at": 41}

    def run_check(self, count, has_board=False):
        issues = [{"number": n, "title": "Issue %d" % n,
                   "createdAt": "2026-12-%02dT10:00:00+07:00" % (1 + n % 25)} for n in range(1, count + 1)]
        projects = [{"id": "P", "title": "Board", "fields": {"nodes": [{"name": "Status"}]}}] if has_board else []

        def post(query, variables):
            return {"data": {"repository": {"issues": {"nodes": issues}, "projectsV2": {"nodes": projects}}}}

        rep = patuh.Report()
        patuh.check_roadmap_budget(rep, [{"name": "daya"}], self.RULE, post=post)
        return rep

    def severities(self, rep, cid="roadmap-budget"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_at_the_budget_it_passes(self):
        self.assertEqual(["PASS"], self.severities(self.run_check(20)))

    def test_inside_the_band_it_warns_and_moves_nothing(self):
        rep = self.run_check(25)
        self.assertEqual(["WARN", "PASS"], self.severities(rep))
        self.assertIn("growing", " ".join(m for _, _, c, m in rep.rows if c == "roadmap-budget"))

    def test_the_top_of_the_band_still_only_warns(self):
        self.assertEqual(["WARN", "PASS"], self.severities(self.run_check(40)))

    def test_past_the_fail_line_it_fails_and_lists_the_oldest(self):
        rep = self.run_check(41)
        self.assertIn("FAIL", self.severities(rep))
        text = " ".join(m for _, _, c, m in rep.rows if c == "roadmap-budget")
        self.assertIn("move 21 to the project board", text)

    def test_a_repository_with_a_board_is_not_counted(self):
        self.assertEqual(["PASS"], self.severities(self.run_check(40, has_board=True)))

    def test_no_post_and_no_token_is_a_skip(self):
        saved = patuh.GH_TOKEN
        patuh.GH_TOKEN = ""
        self.addCleanup(setattr, patuh, "GH_TOKEN", saved)
        rep = patuh.Report()
        patuh.check_roadmap_budget(rep, [{"name": "daya"}], self.RULE)
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.SKIP)])
        self.assertIn("no token", rep.rows[0][3])

    def test_no_post_with_a_token_asks_the_api(self):
        saved_token, saved_post = patuh.GH_TOKEN, patuh.api_post
        patuh.GH_TOKEN = "t"
        calls = []

        def fake_post(url, payload, token):
            calls.append((url, payload, token))
            return {"data": {"repository": {"issues": {"nodes": []}, "projectsV2": {"nodes": []}}}}

        patuh.api_post = fake_post
        self.addCleanup(setattr, patuh, "GH_TOKEN", saved_token)
        self.addCleanup(setattr, patuh, "api_post", saved_post)
        rep = patuh.Report()
        patuh.check_roadmap_budget(rep, [{"name": "daya"}], self.RULE)
        self.assertEqual(1, len(calls), "the built-in poster is used when none is passed")
        self.assertTrue(calls[0][0].endswith("/graphql"))

    def test_a_fork_is_outside_the_count(self):
        def post(query, variables):
            raise AssertionError("a fork is not read")
        rep = patuh.Report()
        patuh.check_roadmap_budget(rep, [{"name": "f", "fork": True}], self.RULE, post=post)
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_a_graphql_error_fails_closed(self):
        def post(query, variables):
            return {"errors": [{"message": "boom"}]}
        rep = patuh.Report()
        patuh.check_roadmap_budget(rep, [{"name": "daya"}], self.RULE, post=post)
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("not proven", rep.text())


class IssueSourceTests(unittest.TestCase):
    """Two open issues from the same ask are shown together (Irvan, 2026-12-26 10:55)."""

    RULE = {"owner": "irvan-putra"}

    def run_check(self, issues):
        def post(query, variables):
            return {"data": {"repository": {"issues": {"nodes": issues}}}}
        rep = patuh.Report()
        patuh.check_issue_sources(rep, [{"name": "patuh"}], self.RULE, post=post)
        return rep

    def issue(self, number, body):
        return {"number": number, "bodyText": body}

    def test_one_ask_behind_two_issues_is_reported(self):
        rep = self.run_check([self.issue(1, "From: the 10:40 board correction\nWhy later: x\n"),
                              self.issue(2, "From: The 10:40 board correction\nWhy later: y\n")])
        info = [m for _, s, c, m in rep.rows if s == "INFO"]
        self.assertEqual(1, len(info))
        self.assertIn("same ask", info[0])

    def test_different_asks_are_not_grouped(self):
        rep = self.run_check([self.issue(1, "From: one ask\n"), self.issue(2, "From: another ask\n")])
        self.assertEqual([], [m for _, s, c, m in rep.rows if s == "INFO"])
        self.assertIn("PASS", [s for _, s, c, _ in rep.rows if c == "issue-sources"])

    def test_no_post_and_no_token_is_a_skip(self):
        saved = patuh.GH_TOKEN
        patuh.GH_TOKEN = ""
        self.addCleanup(setattr, patuh, "GH_TOKEN", saved)
        rep = patuh.Report()
        patuh.check_issue_sources(rep, [{"name": "patuh"}], self.RULE)
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.SKIP)])
        self.assertIn("no token", rep.rows[0][3])

    def test_no_post_with_a_token_asks_the_api(self):
        saved_token, saved_post = patuh.GH_TOKEN, patuh.api_post
        patuh.GH_TOKEN = "t"
        calls = []

        def fake_post(url, payload, token):
            calls.append((url, payload, token))
            return {"data": {"repository": {"issues": {"nodes": []}}}}

        patuh.api_post = fake_post
        self.addCleanup(setattr, patuh, "GH_TOKEN", saved_token)
        self.addCleanup(setattr, patuh, "api_post", saved_post)
        rep = patuh.Report()
        patuh.check_issue_sources(rep, [{"name": "patuh"}], self.RULE)
        self.assertEqual(1, len(calls), "the built-in poster is used when none is passed")
        self.assertTrue(calls[0][0].endswith("/graphql"))
        self.assertEqual("t", calls[0][2])

    def test_a_fork_is_outside_the_grouping(self):
        def post(query, variables):
            raise AssertionError("a fork is not read")
        rep = patuh.Report()
        patuh.check_issue_sources(rep, [{"name": "f", "fork": True}], self.RULE, post=post)
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_a_graphql_error_is_reported_as_unread(self):
        def post(query, variables):
            return {"errors": [{"message": "rate limited"}]}
        rep = patuh.Report()
        patuh.check_issue_sources(rep, [{"name": "patuh"}], self.RULE, post=post)
        self.assertEqual("SKIP", [s for _, s, c, _ in rep.rows if c == "issue-sources"][0])
        self.assertIn("rate limited", rep.text())

    def test_an_empty_source_after_the_from_line_is_not_grouped(self):
        rep = self.run_check([self.issue(1, "From:   \n"), self.issue(2, "From:   \n")])
        self.assertEqual([], [m for _, s, c, m in rep.rows if s == "INFO"])

    def test_an_issue_with_no_from_line_is_not_grouped(self):
        rep = self.run_check([self.issue(1, "no lines"), self.issue(2, "no lines either")])
        self.assertIn("PASS", [s for _, s, c, _ in rep.rows if c == "issue-sources"])


class UnitTestsFirstTests(unittest.TestCase):
    """Only browser or device tests, and no unit test (Irvan, 2026-12-26 10:55)."""

    RULE = {"owner": "irvan-putra", "since": "2026-12-26T10:56:00+07:00"}

    def run_check(self, paths, pushed="2026-12-26T11:30:00+07:00"):
        def get(url):
            return {"tree": [{"path": p, "type": "blob"} for p in paths]}
        rep = patuh.Report()
        patuh.check_unit_tests_first(rep, [{"name": "denting", "pushed_at": pushed}],
                                     self.RULE, get=get)
        return rep

    def severities(self, rep, cid="unit-tests-first"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_a_repo_pushed_since_the_rule_with_only_browser_tests_fails(self):
        rep = self.run_check(["tests/browser/a.test.cjs", "tests/browser/b.test.cjs"])
        self.assertIn("FAIL", self.severities(rep))

    def test_a_repo_untouched_since_the_rule_is_reported_not_failed(self):
        rep = self.run_check(["tests/browser/a.test.cjs"], pushed="2026-12-25T10:00:00+07:00")
        self.assertEqual(["WARN", "PASS"], self.severities(rep))

    def test_a_repo_with_unit_tests_passes(self):
        rep = self.run_check(["tests/browser/a.test.cjs", "core/engine.test.js"])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_repo_with_no_tests_at_all_is_not_this_rule(self):
        rep = self.run_check(["README.md"])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_rule_with_no_start_fails_before_reading_anything(self):
        """Without a start there is no repository the rule can be said to apply
        to, so the check says that instead of guessing one."""
        rep = patuh.Report()
        patuh.check_unit_tests_first(rep, [{"name": "a"}], {"owner": "irvan-putra"},
                                     get=lambda url: self.fail("read %s" % url))
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.FAIL)])
        self.assertIn("names no start", rep.rows[0][3])

    def test_a_push_that_touched_real_code_fails_it(self):
        """A commit since the rule that touched something other than the roadmap
        is the repository going back to work, so the rule fails it now."""
        def get(url):
            if "/git/trees/" in url:
                return {"tree": [{"path": "tests/browser/a.test.cjs", "type": "blob"}]}
            if "/commits?" in url:
                return [{"sha": "abc"}]
            if url.endswith("/commits/abc"):
                return {"files": [{"filename": "README.md"}, {"filename": "core/engine.js"}]}
            raise RuntimeError("404")

        rep = patuh.Report()
        patuh.check_unit_tests_first(rep, [{"name": "denting", "pushed_at": "2026-12-26T11:30:00+07:00"}],
                                     self.RULE, get=get)
        self.assertIn("FAIL", self.severities(rep))

    def test_a_fork_is_outside_the_classification(self):
        rep = patuh.Report()
        patuh.check_unit_tests_first(rep, [{"name": "f", "fork": True}], self.RULE,
                                     get=lambda url: self.fail("a fork is not read: %s" % url))
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_an_unreadable_file_list_is_a_skip_not_a_pass(self):
        def get(url):
            raise OSError("rate limited")
        rep = patuh.Report()
        patuh.check_unit_tests_first(rep, [{"name": "denting", "pushed_at": "2026-12-26T11:30:00+07:00"}],
                                     self.RULE, get=get)
        self.assertEqual("SKIP", self.severities(rep)[0],
                         "an unread list is a skip for that repository, never a pass")
        self.assertIn("could not be read", rep.text())


class FakeLineTests(unittest.TestCase):
    """A browser or device test says what a fake would miss (Irvan, 2026-12-26 10:55)."""

    RULE = {"owner": "irvan-putra", "since": "2026-12-26T10:55:00+07:00"}

    def run_check(self, files, pushed="2026-12-25T10:00:00+07:00"):
        def get(url):
            if "/git/trees/" in url:
                return {"tree": [{"path": p, "type": "blob"} for p in files]}
            if "/commits?" in url:
                return [{"sha": "abc"}] if pushed.startswith("2026-12-26T11") else []
            if url.endswith("/commits/abc"):
                return {"files": [{"filename": "core/engine.js"}]}
            for path, body in files.items():
                if url.endswith("/contents/" + path):
                    import base64 as b64
                    return {"content": b64.b64encode(body.encode()).decode()}
            raise RuntimeError("404")
        repo = {"name": "denting", "pushed_at": pushed}
        rep = patuh.Report()
        patuh.check_fake_line(rep, [repo], self.RULE, get=get)
        return rep

    def severities(self, rep, cid="fake-line"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_a_file_with_the_line_passes(self):
        rep = self.run_check({"tests/browser/a.cjs": "// Fake would miss: the DOM wiring\ncode\n"},
                             pushed="2026-12-26T11:30:00+07:00")
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_file_without_the_line_fails_once_the_repo_is_pushed(self):
        rep = self.run_check({"tests/browser/a.cjs": "code\n"}, pushed="2026-12-26T11:30:00+07:00")
        self.assertIn("FAIL", self.severities(rep))

    def test_a_file_that_predates_the_rule_is_reported(self):
        rep = self.run_check({"tests/browser/a.cjs": "code\n"})
        self.assertEqual(["WARN", "PASS"], self.severities(rep))

    def test_an_empty_label_fails(self):
        rep = self.run_check({"tests/browser/a.cjs": "// Fake would miss:\n"},
                             pushed="2026-12-26T11:30:00+07:00")
        self.assertIn("FAIL", self.severities(rep))

    def test_a_file_with_no_browser_or_device_test_is_not_checked(self):
        rep = self.run_check({"core/engine.test.js": "code\n"},
                             pushed="2026-12-26T11:30:00+07:00")
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_rule_with_no_start_fails_before_reading_anything(self):
        rep = patuh.Report()
        patuh.check_fake_line(rep, [{"name": "a"}], {"owner": "irvan-putra"},
                              get=lambda url: self.fail("read %s" % url))
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.FAIL)])
        self.assertIn("names no start", rep.rows[0][3])

    def test_a_fork_is_outside_the_check(self):
        rep = patuh.Report()
        patuh.check_fake_line(rep, [{"name": "f", "fork": True}], self.RULE,
                              get=lambda url: self.fail("a fork is not read: %s" % url))
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_an_unreadable_file_list_is_a_skip_not_a_pass(self):
        def get(url):
            raise OSError("rate limited")
        rep = patuh.Report()
        patuh.check_fake_line(rep, [{"name": "denting"}], self.RULE, get=get)
        self.assertEqual("SKIP", self.severities(rep)[0],
                         "an unread list is a skip for that repository, never a pass")
        self.assertIn("could not be read", rep.text())

    def test_a_test_file_that_cannot_be_read_is_named_unreadable(self):
        """A test file the API will not serve is reported as unread, never as a
        file that has its line."""
        def get(url):
            if "/git/trees/" in url:
                return {"tree": [{"path": "tests/browser/a.cjs", "type": "blob"}]}
            raise OSError("404")
        rep = patuh.Report()
        patuh.check_fake_line(rep, [{"name": "denting"}], self.RULE, get=get)
        self.assertIn("tests/browser/a.cjs (unreadable)", rep.text())




class IssueTypeTests(unittest.TestCase):
    """A new issue says its kind and how its claims are supported (Irvan, 2026-12-26 11:00)."""

    RULE = {"owner": "irvan-putra", "since": "2026-12-26T11:00:00+07:00"}
    VOCAB = {"types": ["bug", "feature", "test", "docs", "chore", "refactor"],
             "reasoning": ["MEASURED", "ARGUED", "ASSUMED"],
             "reasoning_source_required": ["MEASURED"],
             "reasoning_never_alone": ["ASSUMED"]}

    def run_check(self, issues):
        def post(query, variables):
            return {"data": {"repository": {"issues": {"nodes": issues}}}}
        rep = patuh.Report()
        patuh.check_issue_type(rep, [{"name": "patuh"}], self.RULE, post=post, vocabulary=self.VOCAB)
        return rep

    def issue(self, number=1, created="2026-12-26T11:05:00+07:00", body=""):
        return {"number": number, "createdAt": created, "bodyText": body}

    def severities(self, rep, cid="issue-type"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def messages(self, rep, cid="issue-type"):
        return " ".join(m for _, _, c, m in rep.rows if c == cid)

    def test_a_kind_and_a_measured_claim_passes(self):
        rep = self.run_check([self.issue(body="Type: bug\nMEASURED: the stack empties on reload - the 10:40 trace\n")])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_no_kind_fails(self):
        rep = self.run_check([self.issue(body="MEASURED: the stack empties - the trace\n")])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("no Type: line", self.messages(rep))

    def test_a_kind_outside_the_vocabulary_fails(self):
        rep = self.run_check([self.issue(body="Type: improvement\nARGUED: it would read better\n")])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("not one of", self.messages(rep))

    def test_a_measured_claim_with_no_source_fails(self):
        rep = self.run_check([self.issue(body="Type: bug\nMEASURED:\n")])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("no source", self.messages(rep))

    def test_an_assumption_alone_fails(self):
        rep = self.run_check([self.issue(body="Type: feature\nASSUMED: people want this\n")])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("only by ASSUMED", self.messages(rep))

    def test_an_assumption_beside_a_measurement_passes(self):
        rep = self.run_check([self.issue(body="Type: feature\nMEASURED: 3 of 4 callers pass null - the grep\nASSUMED: the fourth will too\n")])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_an_issue_opened_before_the_rule_is_not_judged(self):
        rep = self.run_check([self.issue(created="2026-12-26T10:30:00+07:00", body="no kind here\n")])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_rule_with_no_start_fails_before_reading_anything(self):
        rep = patuh.Report()
        patuh.check_issue_type(rep, [{"name": "patuh"}], {"owner": "irvan-putra"},
                               post=lambda q, v: self.fail("read an issue"),
                               vocabulary=self.VOCAB)
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.FAIL)])
        self.assertIn("names no start", rep.rows[0][3])

    def test_no_post_and_no_token_is_a_skip(self):
        saved = patuh.GH_TOKEN
        patuh.GH_TOKEN = ""
        self.addCleanup(setattr, patuh, "GH_TOKEN", saved)
        rep = patuh.Report()
        patuh.check_issue_type(rep, [{"name": "patuh"}], self.RULE, vocabulary=self.VOCAB)
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.SKIP)])
        self.assertIn("no token", rep.rows[0][3])

    def test_no_post_with_a_token_asks_the_api(self):
        saved_token, saved_post = patuh.GH_TOKEN, patuh.api_post
        patuh.GH_TOKEN = "t"
        calls = []

        def fake_post(url, payload, token):
            calls.append((url, payload, token))
            return {"data": {"repository": {"issues": {"nodes": []}}}}

        patuh.api_post = fake_post
        self.addCleanup(setattr, patuh, "GH_TOKEN", saved_token)
        self.addCleanup(setattr, patuh, "api_post", saved_post)
        rep = patuh.Report()
        patuh.check_issue_type(rep, [{"name": "patuh"}], self.RULE, vocabulary=self.VOCAB)
        self.assertEqual(1, len(calls), "the built-in poster is used when none is passed")
        self.assertTrue(calls[0][0].endswith("/graphql"))

    def test_a_fork_is_outside_the_judging(self):
        rep = patuh.Report()
        patuh.check_issue_type(rep, [{"name": "f", "fork": True}], self.RULE,
                               post=lambda q, v: self.fail("a fork is not read"),
                               vocabulary=self.VOCAB)
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_a_graphql_error_fails_closed(self):
        rep = patuh.Report()
        patuh.check_issue_type(rep, [{"name": "patuh"}], self.RULE,
                               post=lambda q, v: {"errors": [{"message": "boom"}]},
                               vocabulary=self.VOCAB)
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("not proven", self.messages(rep))

    def test_an_issue_with_a_kind_and_no_reasoning_label_fails(self):
        rep = self.run_check([self.issue(body="Type: bug\n")])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("no reasoning label", self.messages(rep))

    def test_an_empty_vocabulary_fails_rather_than_passing(self):
        rep = patuh.Report()
        patuh.check_issue_type(rep, [{"name": "patuh"}], self.RULE,
                               post=lambda q, v: {"data": {}}, vocabulary={})
        self.assertIn("FAIL", self.severities(rep))


class CloneCommitMessagesTests(unittest.TestCase):
    """The per-repository gate reads history from the checkout it was handed (#24, #25).

    clone_commit_messages is what lets a push be judged on its commits without cloning the
    repository again. Two of its paths decide whether a red is honest, and neither had a test:
    a repository with no commits yet is not a failure, and a git log that fails for any other
    reason must raise with the first line git printed rather than return an empty history,
    which the gate would read as a clean one.
    """

    def done(self, returncode, stdout="", stderr=""):
        class Done:
            pass
        d = Done()
        d.returncode = returncode
        d.stdout = stdout
        d.stderr = stderr
        return d

    def test_a_repository_with_no_commits_yet_has_no_records(self):
        err = "fatal: your current branch 'main' does not have any commits yet\n"
        with mock.patch.object(patuh.subprocess, "run", return_value=self.done(1, stderr=err)):
            self.assertEqual([], patuh.clone_commit_messages("/tmp/patuh-test-clone"))

    def test_a_failed_git_log_raises_with_the_first_line_git_printed(self):
        err = "fatal: not a git repository (or any of the parent directories)\nsecond line\n"
        with mock.patch.object(patuh.subprocess, "run", return_value=self.done(128, stderr=err)):
            with self.assertRaises(RuntimeError) as caught:
                patuh.clone_commit_messages("/tmp/patuh-test-clone")
        self.assertIn("fatal: not a git repository", str(caught.exception))
        self.assertNotIn("second line", str(caught.exception))

    def test_a_failed_git_log_with_no_output_still_raises(self):
        with mock.patch.object(patuh.subprocess, "run", return_value=self.done(1, stderr="")):
            with self.assertRaises(RuntimeError) as caught:
                patuh.clone_commit_messages("/tmp/patuh-test-clone")
        self.assertIn("git log failed", str(caught.exception))


class BumpPinsTests(unittest.TestCase):
    """One sweep moves every caller's pin of patuh's own release gate.

    The release gate was the only pin until 2027-01-02, when the coverage ratchet became a file
    fetched at RATCHET_REF. On 2 January the sweep was told to leave RATCHET_REF alone: a pin
    names the commit where the pinned thing last changed, and patuh records a coverage point on
    most runs, so a pin that followed patuh's HEAD would churn every time.
    """

    HEAD = "18b01ec4bd64f8216ed91e663b3586d8a187b87b"
    GATE = "irvan-putra/patuh/.github/workflows/release-gate.yml@"
    OLD = "0" * 40

    def setUp(self):
        import sys as _sys
        _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
        from tools import bump_pins
        self.mod = bump_pins

    def test_both_pins_move_in_one_file_when_the_ratchet_is_asked_for(self):
        text = "RATCHET_REF: %s\nuses: %s%s\n" % (self.OLD, self.GATE, self.OLD)
        new, gate, ratchet = self.mod.bump(text, self.HEAD, ratchet=True)
        self.assertEqual("RATCHET_REF: %s\nuses: %s%s\n" % (self.HEAD, self.GATE, self.HEAD), new)
        self.assertTrue(gate and ratchet)

    def test_the_ratchet_is_left_alone_unless_it_is_asked_for(self):
        """The gate sweep must not drag the ratchet pin with it (Irvan, 2027-01-02)."""
        text = "RATCHET_REF: %s\nuses: %s%s\n" % (self.OLD, self.GATE, self.OLD)
        new, gate, ratchet = self.mod.bump(text, self.HEAD)
        self.assertEqual("RATCHET_REF: %s\nuses: %s%s\n" % (self.OLD, self.GATE, self.HEAD), new)
        self.assertTrue(gate)
        self.assertFalse(ratchet)

    def test_a_repository_with_only_the_ratchet_moves_only_that(self):
        new, gate, ratchet = self.mod.bump("env:\n  RATCHET_REF: %s\n" % self.OLD, self.HEAD, ratchet=True)
        self.assertIn(self.HEAD, new)
        self.assertFalse(gate)
        self.assertTrue(ratchet)

    def test_a_repository_with_only_the_ratchet_is_untouched_by_a_gate_sweep(self):
        text = "env:\n  RATCHET_REF: %s\n" % self.OLD
        new, gate, ratchet = self.mod.bump(text, self.HEAD)
        self.assertEqual(text, new)
        self.assertFalse(gate or ratchet)

    def test_a_file_with_no_pin_is_untouched(self):
        text = "name: whatever\n"
        new, gate, ratchet = self.mod.bump(text, self.HEAD)
        self.assertEqual(text, new)
        self.assertFalse(gate or ratchet)

    def test_the_subject_says_which_pin_moved_and_is_a_kind(self):
        both = self.mod.subject(self.HEAD, True, True)
        only_ratchet = self.mod.subject(self.HEAD, False, True)
        only_gate = self.mod.subject(self.HEAD, True, False)
        self.assertEqual("chore: move the patuh gate pin and RATCHET_REF to patuh 18b01ec", both)
        self.assertEqual("chore: move RATCHET_REF to patuh 18b01ec", only_ratchet)
        self.assertEqual("chore: move the patuh gate pin to patuh 18b01ec", only_gate)
        for subject in (both, only_ratchet, only_gate):
            self.assertTrue(subject.startswith("chore: "), subject)

    def test_the_subject_names_the_issue_the_sweep_answers(self):
        """Every one of those commits names one existing issue, not sixty-two (Irvan, 2027-01-02)."""
        self.assertEqual("chore: move the patuh gate pin to patuh 18b01ec (#47)",
                         self.mod.subject(self.HEAD, True, False, 47))

    def test_a_ratchet_only_sweep_leaves_the_gate_pin_where_it_is(self):
        """A commit that changes the ratchet did not change the gate, so the gate pin stays."""
        text = "RATCHET_REF: %s\nuses: %s%s\n" % (self.OLD, self.GATE, self.OLD)
        new, gate, ratchet = self.mod.bump(text, self.HEAD, ratchet=True, gate=False)
        self.assertEqual("RATCHET_REF: %s\nuses: %s%s\n" % (self.HEAD, self.GATE, self.OLD), new)
        self.assertFalse(gate)
        self.assertTrue(ratchet)

    def test_apply_without_an_issue_is_refused_before_anything_is_read(self):
        with self.assertRaises(SystemExit) as caught:
            self.mod.main(["--apply"])
        self.assertNotEqual(0, caught.exception.code)
        self.assertIn("--issue", str(caught.exception.code))

    def test_a_dry_run_needs_no_issue(self):
        """The dry run only lists, so it must not demand the issue it would name."""
        import inspect
        source = inspect.getsource(self.mod.main)
        self.assertIn("if args.apply and not args.issue", source)


class InnerPinTests(unittest.TestCase):
    """The checker ref release-gate.yml pins carries today's guard copies.

    Two pins, one inside the other: every caller pins the workflow file by sha, and the gate
    checks out patuh's checker code at a ref of its own. A guard copy that changes on main
    without moving that ref leaves the gate comparing callers against the old copy - 23
    repositories red at once on 2026-12-26, and again on 2027-01-02 with the push route's
    one-line refusal, where the caller's run said only "ci/push.sh: differs".
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def setUp(self):
        import sys as _sys
        _sys.path.insert(0, os.path.join(self.ROOT, "tools"))
        import bump_inner_pin
        self.tool = bump_inner_pin

    def gate(self, ref):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "release-gate.yml")
        with open(path, "w", encoding="utf-8") as f:
            f.write("      - uses: actions/checkout@v4\n"
                    "        with: { repository: irvan-putra/patuh, ref: %s, path: patuh }\n" % ref)
        return path

    def test_the_pin_moves_to_the_commit_it_is_given(self):
        old = "0" * 40
        new = "1" * 40
        path = self.gate(old)
        self.assertEqual(0, self.tool.main(["--to", "HEAD", "--gate", path]))
        with open(path, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("ref: " + self.tool.git("rev-parse", "HEAD"), text)
        self.assertNotIn(old, text)

    def test_a_pin_that_already_names_the_target_is_left_alone(self):
        head = self.tool.git("rev-parse", "HEAD")
        path = self.gate(head)
        before = open(path, encoding="utf-8").read()
        self.assertEqual(0, self.tool.main(["--to", "HEAD", "--gate", path]))
        self.assertEqual(before, open(path, encoding="utf-8").read())

    def test_a_gate_with_no_pin_is_not_silently_ignored(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "release-gate.yml")
        open(path, "w", encoding="utf-8").write("name: no pin here\n")
        self.assertEqual(1, self.tool.main(["--gate", path]))

    def test_the_pin_the_repository_carries_is_one_head_can_read(self):
        """The real file, not a fixture: whatever it pins must be a commit git can show."""
        import re
        with open(os.path.join(self.ROOT, ".github", "workflows", "release-gate.yml"),
                  encoding="utf-8") as f:
            text = f.read()
        ref = re.search(r"repository: irvan-putra/patuh, ref: ([0-9a-f]{40})", text).group(1)
        self.assertRegex(ref, r"^[0-9a-f]{40}$")


class CommitTypeTests(unittest.TestCase):
    """A commit subject starts with its kind (Irvan, 2026-12-26 11:00)."""

    RULE = {"owner": "irvan-putra", "since": "2026-12-26T11:00:00+07:00"}
    VOCAB = {"types": ["bug", "feature", "test", "docs", "chore", "refactor"]}

    def run_check(self, commits):
        def log(owner, name, workdir):
            return commits
        rep = patuh.Report()
        patuh.check_commit_type(rep, [{"name": "patuh"}], self.RULE, "/tmp", log=log, vocabulary=self.VOCAB)
        return rep

    def commit(self, subject, sha="abc1234", when="2026-12-26T11:10:00+07:00", author=("Irvan Putra", "i@x")):
        return {"sha": sha, "subject": subject, "author_date": when, "author": author}

    def severities(self, rep, cid="commit-type"):
        return [s for _, s, c, _ in rep.rows if c == cid]

    def test_a_subject_with_a_kind_passes(self):
        rep = self.run_check([self.commit("bug: fix the empty navigation stack (#6)")])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_the_pin_bump_shape_is_exempt_and_the_gate_says_so(self):
        """bump_pins.py wrote a bare subject before ce1dcb3 and landed it in 63
        repositories; rewriting them would force-push 63 HEADs, which is what the
        pins point at. The exemption is this exact shape, and it is printed."""
        rep = self.run_check([self.commit("Move the patuh gate pin to patuh ccab430")])
        # Two rows: the repository's own PASS, and the exemption's, which names itself.
        self.assertEqual(["PASS", "PASS"], self.severities(rep))
        said = " ".join(m for _, _, c, m in rep.rows if c == "commit-type")
        self.assertIn("pin-bump exemption", said)
        self.assertIn("Move the patuh gate pin to patuh", said)

    def test_nothing_near_the_pin_bump_shape_is_exempt(self):
        """A general pass for machine commits is not what this is: the subject has
        to be that shape and nothing else."""
        for subject in ("Move the patuh gate pin to patuh",
                        "Move the patuh gate pin to patuh ccab430 please",
                        "move the patuh gate pin to patuh ccab430",
                        "chore: move the patuh gate pin to patuh ccab430 extra"):
            with self.subTest(subject=subject):
                if subject.startswith("chore: "):
                    continue  # that one passes on its kind, not on the exemption
                rep = self.run_check([self.commit(subject)])
                self.assertIn("FAIL", self.severities(rep), subject)

    def test_a_subject_with_no_kind_fails(self):
        rep = self.run_check([self.commit("Fix the empty navigation stack (#6)")])
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("do not start with a kind", " ".join(m for _, _, c, m in rep.rows if c == "commit-type"))

    def test_a_scoped_subject_passes_because_the_kind_is_what_is_checked(self):
        """`kind(scope): what changed` is conventional commits, and our own sync commits are
        written that way. Rejecting the scope made the rule narrower than the convention, not
        stricter about anything that matters (main, 1 January 2027)."""
        for subject in ("bug(parser): fix the empty navigation stack (#6)",
                        "chore(guards): the push guard is copied in (#12)",
                        "docs: no scope at all still passes"):
            with self.subTest(subject=subject):
                rep = self.run_check([self.commit(subject)])
                self.assertEqual(["PASS"], self.severities(rep), subject)

    def test_a_scoped_subject_still_needs_a_kind(self):
        """The scope is optional; the kind is not. A scoped subject with no kind, or with one
        outside the vocabulary, fails exactly as an unscoped one does."""
        for subject in ("(parser): fix the empty navigation stack (#6)",
                        "fix(parser): the empty navigation stack (#6)",
                        "Fix(parser): the empty navigation stack (#6)"):
            with self.subTest(subject=subject):
                rep = self.run_check([self.commit(subject)])
                self.assertIn("FAIL", self.severities(rep), subject)

    def test_the_historical_pin_bump_with_trailing_words_is_exempt_and_printed(self):
        """One subject carried trailing words in 58 repositories before ce1dcb3. It is an exact
        string in an allowlist, not a pattern, and every use is printed."""
        subject = "Move the patuh gate pin to patuh fec4443 and sync the push guard"
        rep = self.run_check([self.commit(subject)])
        self.assertEqual(["PASS", "PASS"], self.severities(rep))
        said = " ".join(m for _, _, c, m in rep.rows if c == "commit-type")
        self.assertIn("historical pin-bump subjects exactly", said)
        self.assertIn(subject, said)

    def test_the_historical_allowlist_is_exact_and_does_not_widen(self):
        """A pattern would pass any subject starting with those words; a fixed list cannot."""
        for subject in ("Move the patuh gate pin to patuh fec4443 and sync the push guard please",
                        "Move the patuh gate pin to patuh fec4444 and sync the push guard",
                        "Move the patuh gate pin to patuh fec4443 and sync the push guard now"):
            with self.subTest(subject=subject):
                rep = self.run_check([self.commit(subject)])
                self.assertIn("FAIL", self.severities(rep), subject)

    def test_a_commit_before_the_rule_is_not_judged(self):
        rep = self.run_check([self.commit("Fix the stack (#6)", when="2026-12-26T10:40:00+07:00")])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_bot_commit_is_exempt(self):
        rep = self.run_check([self.commit("chore(deps): bump", author=("dependabot[bot]", "bot@github"))])
        self.assertEqual(["PASS"], self.severities(rep))

    def clone_with(self, subjects):
        """A clone with one commit per subject, read the way the per-repository
        gate reads the checkout it was handed."""
        d = tempfile.mkdtemp()
        env = dict(os.environ, GIT_AUTHOR_NAME="Irvan Putra", GIT_AUTHOR_EMAIL="irvan.putra@gmail.com",
                   GIT_COMMITTER_NAME="Irvan Putra", GIT_COMMITTER_EMAIL="irvan.putra@gmail.com",
                   GIT_AUTHOR_DATE="2026-12-29T02:00:00+07:00",
                   GIT_COMMITTER_DATE="2026-12-29T02:00:00+07:00")
        subprocess.run(["git", "init", "-q", "-b", "main", d], check=True)
        for i, subject in enumerate(subjects):
            pathlib.Path(d, "f%d" % i).write_text("x")
            subprocess.run(["git", "-C", d, "add", "."], check=True)
            subprocess.run(["git", "-C", d, "commit", "-q", "-m", subject], check=True, env=env)
        return d

    def run_on_clone(self, clone):
        rep = patuh.Report()
        patuh.check_commit_type(rep, [{"name": "patuh"}], self.RULE, "/tmp",
                                vocabulary=self.VOCAB,
                                log=lambda owner, name, workdir: patuh.clone_commit_messages(clone))
        return rep

    def test_a_wrong_kind_fails_the_repository_gate(self):
        """`fix:` is not one of the six, and it landed green on 2026-12-29
        because only the registry run judged kinds. The per-repository gate
        reads the clone it already has and refuses it here."""
        rep = self.run_on_clone(self.clone_with(["bug: one thing (#1)", "fix: another thing (#2)"]))
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("fix: another thing", " ".join(m for _, _, c, m in rep.rows if c == "commit-type"))

    def test_every_kind_from_the_vocabulary_passes_the_repository_gate(self):
        rep = self.run_on_clone(self.clone_with(
            ["bug: one (#1)", "feature: two (#2)", "test: three (#3)",
             "docs: four (#4)", "chore: five (#5)", "refactor: six (#6)"]))
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_merge_commit_is_exempt(self):
        rep = self.run_check([self.commit("Merge pull request #9 from x/y")])
        self.assertEqual(["PASS"], self.severities(rep))

    def test_a_kind_outside_the_vocabulary_fails(self):
        rep = self.run_check([self.commit("improvement: tidy (#6)")])
        self.assertIn("FAIL", self.severities(rep))

    def test_a_rule_with_no_start_fails_before_reading_anything(self):
        rep = patuh.Report()
        patuh.check_commit_type(rep, [{"name": "patuh"}], {"owner": "irvan-putra"}, "/tmp",
                                log=lambda *a: self.fail("read history"),
                                vocabulary=self.VOCAB)
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.FAIL)])
        self.assertIn("names no start", rep.rows[0][3])

    def test_an_empty_vocabulary_fails_rather_than_passing(self):
        rep = patuh.Report()
        patuh.check_commit_type(rep, [{"name": "patuh"}], self.RULE, "/tmp",
                                log=lambda *a: self.fail("read history"), vocabulary={})
        self.assertEqual([(row[0], row[1]) for row in rep.rows], [("(registry)", patuh.FAIL)])
        self.assertIn("no kinds", rep.rows[0][3])

    def test_a_fork_is_outside_the_check(self):
        rep = patuh.Report()
        patuh.check_commit_type(rep, [{"name": "f", "fork": True}], self.RULE, "/tmp",
                                log=lambda *a: self.fail("a fork is not read"),
                                vocabulary=self.VOCAB)
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_unreadable_history_fails_closed(self):
        def log(owner, name, workdir):
            raise RuntimeError("clone failed")

        rep = patuh.Report()
        patuh.check_commit_type(rep, [{"name": "patuh"}], self.RULE, "/tmp",
                                log=log, vocabulary=self.VOCAB)
        self.assertIn("FAIL", self.severities(rep))
        self.assertIn("history not read", rep.text())


class SmellTests(unittest.TestCase):
    """The small-model smell test warns and never fails a run (Irvan, 2026-12-26 11:01)."""

    def setUp(self):
        import importlib.util, os
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(os.path.dirname(here), "tools", "smell.py")
        spec = importlib.util.spec_from_file_location("patuh_smell", path)
        self.smell = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.smell)
        self.spec = {"context": 512, "max_tokens": 16, "timeout_seconds": 5}

    def fake_run(self, text):
        class Out:
            def __init__(self, t):
                self.stdout, self.stderr = t, ""
        return lambda *a, **k: Out(text)

    def test_a_bold_flag_is_read_as_a_flag(self):
        self.smell.subprocess.run = self.fake_run("**BAD -** names no measurement and no source.\n")
        flag, reason, _ = self.smell.ask("llama-cli", "m.gguf", "t", "MEASURED: it is broken", self.spec, 1)
        self.assertTrue(flag)
        self.assertIn("no measurement", reason)

    def test_a_good_line_is_not_flagged(self):
        self.smell.subprocess.run = self.fake_run("GOOD\n")
        flag, reason, _ = self.smell.ask("llama-cli", "m.gguf", "t", "Why later: needs #14", self.spec, 1)
        self.assertFalse(flag)
        self.assertEqual("", reason)

    def test_no_verdict_is_unread_not_a_pass(self):
        self.smell.subprocess.run = self.fake_run("I think this line is fine because...\n")
        flag, reason, _ = self.smell.ask("llama-cli", "m.gguf", "t", "Why later: x", self.spec, 1)
        self.assertIsNone(flag)
        self.assertIn("no verdict", reason)

    def test_an_overruled_line_is_skipped_by_source_and_text(self):
        line = "Why later: the seven browser files already prove the page works"
        ledger = {"overrules": [{"source": "denting#4",
                                 "line_sha256": self.smell.line_digest(line),
                                 "who": "Irvan", "why": "it names what covers the work"}]}
        self.assertTrue(self.smell.overruled(ledger, "denting#4", line))
        self.assertFalse(self.smell.overruled(ledger, "denting#5", line))
        self.assertFalse(self.smell.overruled(ledger, "denting#4", line + " more"))

    def test_a_flag_never_fails_the_run(self):
        import json as _json, os, tempfile
        tmp = tempfile.mkdtemp()
        lines = os.path.join(tmp, "lines.json")
        with open(lines, "w", encoding="utf-8") as f:
            _json.dump([{"source": "patuh#1", "title": "t", "line": "Why later: it can wait", "url": "u"}], f)
        conv = os.path.join(tmp, "conventions.json")
        with open(conv, "w", encoding="utf-8") as f:
            _json.dump({"owner": "irvan-putra", "smell": {"enabled": True, "model": {"name": "m", "quant": "Q4", "file": "m.gguf"},
                                                          "llama_cpp": {"tag": "b1"}, "ledger": "none.json"}}, f)
        self.smell.setup = lambda spec, cache: ("llama-cli", "m.gguf")
        self.smell.ask = lambda *a: (True, "says only that it can wait", 1.0)
        code = self.smell.main(["--lines", lines, "--conventions", conv, "--cache", tmp, "--json", os.path.join(tmp, "o.json")])
        self.assertEqual(0, code)
        with open(os.path.join(tmp, "o.json"), encoding="utf-8") as f:
            out = _json.load(f)
        self.assertEqual(1, len(out["flagged"]))
        self.assertEqual("patuh#1", out["flagged"][0]["source"])


class AlwaysRunsTests(unittest.TestCase):
    """A step that fails must not hide the independent checks behind it (28 December 2026 23:23)."""

    def test_the_independent_checks_carry_always(self):
        import yaml
        wanted = {
            "patuh.yml": ["the pinned checker ref carries HEAD's guard copies",
                          "the estate, read once, with the APKs when asked",
                          "small-model smell test (warn only)"],
            "commit-day.yml": ["commit-day check"],
            "gate-pin.yml": ["every caller pins a canonical that carries HEAD's guard copies"],
        }
        for name, steps in wanted.items():
            path = os.path.join(patuh.REPO_DIR, ".github", "workflows", name)
            with open(path, encoding="utf-8") as f:
                doc = yaml.safe_load(f)
            for job in doc["jobs"].values():
                by_name = {s.get("name"): s for s in job.get("steps") or []}
                for step in steps:
                    if step not in by_name:
                        continue
                    condition = str(by_name[step].get("if") or "")
                    self.assertIn("always()", condition,
                                  "%s / %s must run even when a step before it failed"
                                  % (name, step))

    def test_the_estate_is_read_once(self):
        """Two full passes in one job cannot both read the pool (#25).

        The weekly check ran patuh.py twice - once plain, once with --apk - so the second pass
        read an estate the first had already spent the budget on and reported 230 rows skipped at
        "403: budget floor" with a count that read as the estate's own. --apk adds the download
        and packaged-icon checks, so one invocation carries both. This fails if a second patuh.py
        step comes back, whichever order it sits in.
        """
        import yaml
        with open(os.path.join(patuh.REPO_DIR, ".github", "workflows", "patuh.yml"),
                  encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        invocations = []
        for job in doc["jobs"].values():
            for step in job.get("steps") or []:
                body = str(step.get("run") or "")
                if any("patuh.py" in line and not line.strip().startswith("#")
                       for line in body.splitlines()):
                    invocations.append((step.get("name"), body))
        self.assertEqual(1, len(invocations),
                         "the estate must be read once per run; found %r"
                         % ([name for name, _ in invocations],))
        name, body = invocations[0]
        self.assertIn("--apk", body, "the single pass must be able to verify APKs: %s" % name)


class WorkflowFileTests(unittest.TestCase):
    """Every workflow file must parse the way GitHub parses it.

    On 28 December 2026 I added a second top-level `permissions:` block to pages.yml. PyYAML
    silently keeps the last one, so every local check passed, while GitHub rejected the file and
    created a run named after its path with no jobs: the page stopped building. This rejects a
    duplicate key at any level, which is the thing that got through.
    """

    def test_no_workflow_file_has_a_duplicate_key(self):
        import yaml

        class Strict(yaml.SafeLoader):
            pass

        def no_duplicates(loader, node, deep=False):
            mapping = {}
            for key_node, value_node in node.value:
                key = loader.construct_object(key_node, deep=deep)
                if key in mapping:
                    raise AssertionError("duplicate key %r at %s"
                                         % (key, key_node.start_mark))
                mapping[key] = loader.construct_object(value_node, deep=deep)
            return mapping

        Strict.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, no_duplicates)
        folder = os.path.join(patuh.REPO_DIR, ".github", "workflows")
        files = sorted(f for f in os.listdir(folder) if f.endswith(".yml"))
        self.assertTrue(files, "there are workflow files to check")
        for name in files:
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                text = f.read()
            try:
                yaml.load(text, Loader=Strict)
            except AssertionError as problem:
                self.fail("%s: %s" % (name, problem))

    def test_the_page_reads_the_last_scheduled_check_before_the_audit_spends_the_budget(self):
        import yaml
        path = os.path.join(patuh.REPO_DIR, ".github", "workflows", "pages.yml")
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        steps = doc["jobs"]["build"]["steps"]
        names = [s.get("name") or s.get("uses") or "" for s in steps]
        read = next(i for i, n in enumerate(names) if n.startswith("note the last scheduled check"))
        audit = next(i for i, n in enumerate(names) if n.startswith("run checks"))
        chart = next(i for i, n in enumerate(names) if n.startswith("draw the bubble chart"))
        self.assertLess(read, audit, "the read comes before the audit spends the budget")
        self.assertLess(read, chart, "and before the chart, which reads too")

    def test_the_page_build_may_dispatch_the_aggregate(self):
        """The self-healing path needs actions: write, and with read it could never heal.

        On 29 December 2026 the build finally reached the dispatch - the data was stale for the
        first time since the guard went in - and the run's read-only token answered 403, so the
        guard failed the build instead of refreshing it. A permission the step needs is part of
        the step, not something to discover when it first fires.
        """
        import yaml
        with open(os.path.join(patuh.REPO_DIR, ".github", "workflows", "pages.yml"),
                  encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        self.assertEqual("write", (doc.get("permissions") or {}).get("actions"),
                         "dispatching the aggregate needs actions: write, not read")
        build = " ".join(str(step.get("run", "")) for step in doc["jobs"]["build"]["steps"])
        self.assertIn("tools/refresh_if_stale.py", build,
                      "the build heals itself by dispatching the aggregate")


class KeepCoverageFreshTests(unittest.TestCase):
    """The watchdog exists because a stalled aggregate also stops the page from building.

    It is a hand dispatch now (main, 29 December 2026): its cron fired once in the twelve hours
    from 22:00 WIB on 28 December, against twenty-four due slots, so it was a backstop that was
    not there. Discovery's completion is the one schedule the page rides.
    """

    def test_the_watchdog_is_a_hand_dispatch_and_can_write_actions(self):
        import yaml
        path = os.path.join(patuh.REPO_DIR, ".github", "workflows", "keep-coverage-fresh.yml")
        with open(path, encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        # PyYAML reads a bare `on:` key as True, so both spellings are looked for.
        triggers = doc.get("on") or doc.get(True) or {}
        self.assertIn("workflow_dispatch", triggers)
        self.assertNotIn("schedule", triggers,
                         "its cron is gone: it fired once in twelve hours, so it was not a backstop")
        self.assertEqual("write", doc["permissions"]["actions"],
                         "dispatching the aggregate needs actions: write")
        run = " ".join(str(step.get("run", "")) for step in doc["jobs"]["refresh"]["steps"])
        self.assertIn("tools/refresh_if_stale.py", run)


class RefreshIfStaleTests(unittest.TestCase):
    """The page dispatches the aggregate once when its data is stale (28 December 2026 20:11)."""

    def setUp(self):
        import importlib.util
        path = os.path.join(patuh.REPO_DIR, "tools", "refresh_if_stale.py")
        spec = importlib.util.spec_from_file_location("patuh_refresh", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        import datetime
        self.now = datetime.datetime(2026, 12, 28, 13, 9, tzinfo=datetime.timezone.utc)

    def test_the_wait_covers_a_real_estate_read(self):
        """Eight minutes was shorter than the job it waits for (30 December 2026 - 31 December).

        A dispatched aggregate finishes in under a minute when there is nothing to collect, which
        is why eight looked generous. Measured on 2026-12-31: run 52932689188 at 08:37:07Z took 19
        minutes, and the page build at 08:33:45Z failed at 08:45 with "waited 480 seconds; it did
        not finish" while that run was still reading the estate. The wait now covers the measured
        runtime with headroom.
        """
        import argparse
        parser_waits = []
        source = open(os.path.join(patuh.REPO_DIR, "tools", "refresh_if_stale.py"),
                      encoding="utf-8").read()
        for line in source.splitlines():
            if '"--wait-seconds"' in line and "default=" in line:
                parser_waits.append(int(line.split("default=")[1].strip().rstrip(")")))
        self.assertEqual([1800], parser_waits,
                         "the wait must exceed the 19-minute estate read measured on 2026-12-31")

    def test_a_fresh_collection_is_left_alone(self):
        history = {"aggregated_at": "2026-12-28T13:00:00Z",
                   "points": [{"run_at": "2026-12-27T09:00:00Z"}]}
        stale, message = self.mod.verdict(history, self.now, 90)
        self.assertFalse(stale)
        self.assertIn("9 minutes old", message)
        self.assertIn("last collection", message)

    def test_a_stale_collection_says_how_old_and_what_the_limit_is(self):
        history = {"aggregated_at": "2026-12-28T11:30:00Z", "points": []}
        stale, message = self.mod.verdict(history, self.now, 90)
        self.assertTrue(stale, "ninety-nine minutes is past the ninety-minute limit")
        self.assertIn("2026-12-28T11:30:00Z", message)
        self.assertIn("90-minute limit", message)

    def test_a_daily_point_under_a_fresh_collection_is_not_stale(self):
        """The points arrive daily and the collection hourly, so the collection is what is judged.

        On 29 December 2026 this guard failed a page build whose data was ninety minutes old and
        perfectly current: the newest point was that old, and no dispatch could make it newer
        because the repositories had not run since. A dispatch refreshes the collection.
        """
        history = {"aggregated_at": "2026-12-28T13:00:00Z",
                   "points": [{"run_at": "2026-12-27T13:00:00Z"}]}
        stale, _ = self.mod.verdict(history, self.now, 90)
        self.assertFalse(stale, "a day-old point under an hour-old collection is not stale")

    def test_a_history_with_no_dated_moment_is_stale_rather_than_fresh(self):
        stale, message = self.mod.verdict({"points": [{"repo": "daya"}]}, self.now, 90)
        self.assertTrue(stale)
        self.assertIn("no moment", message)

    def test_a_history_with_no_collection_falls_back_to_its_newest_point(self):
        stale, message = self.mod.verdict({"points": [{"run_at": "2026-12-28T13:00:00Z"}]},
                                          self.now, 90)
        self.assertFalse(stale)
        self.assertIn("newest point is", message)


class CoverageBubbleTests(unittest.TestCase):
    """The bubble chart: coverage against activity, sized by code, pie by language,
    ring by gate (Irvan, app chat 2026-12-26 19:50 to 19:55)."""

    def setUp(self):
        import importlib.util
        path = os.path.join(patuh.REPO_DIR, "tools", "coverage_bubbles.py")
        spec = importlib.util.spec_from_file_location("patuh_bubbles", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)

    def test_the_chart_refuses_to_be_drawn_without_a_repository_that_has_debt(self):
        # 28 December 2026 18:01: the audit before the chart step spent the API budget down to its
        # floor, sixteen repositories could not be placed, and the picture went out with twelve
        # bubbles instead of twenty-six. Irvan asked twice why bendang was missing. A picture
        # missing a repository is worse than no picture, so this fails and names them.
        latest = {"bendang": {"lines_total": 119760, "lines_covered": 119647},
                  "daya": {"lines_total": 810, "lines_covered": 810}}
        self.assertEqual([], self.mod.missing_from_plot(latest, {"bendang", "daya"}),
                         "everything with debt is drawn")
        self.assertEqual([], self.mod.missing_from_plot(latest, {"bendang"}),
                         "a repository with nothing uncovered may be left off")
        missing = self.mod.missing_from_plot(latest, {"daya"})
        self.assertEqual(["bendang"], missing, "debt and not drawn is the failure")

    def test_the_chart_refuses_to_be_drawn_from_data_older_than_its_limit(self):
        # The picture carried a 10:04 stamp on a page stamped 18:01, because the aggregate had
        # stopped running and nothing compared the two (Irvan, 28 December 2026 18:31).
        import datetime as dt
        now = dt.datetime(2026, 12, 28, 11, 30, tzinfo=dt.timezone.utc)
        fresh = [{"run_at": "2026-12-28T11:00:00Z"}]
        self.assertIsNone(self.mod.stale_by(fresh, now), "half an hour is fresh")
        self.assertIsNone(self.mod.stale_by([{"run_at": "2026-12-28T10:04:16Z"}], now),
                          "eighty-six minutes is still inside the ninety")
        problem = self.mod.stale_by([{"run_at": "2026-12-28T09:00:00Z"}], now)
        self.assertIsNotNone(problem, "two and a half hours is stale")
        self.assertIn("2026-12-28T09:00:00Z", problem)
        self.assertIn("90-minute", problem)
        self.assertIsNone(self.mod.stale_by([], now), "no points is not a staleness verdict")


    def test_the_chart_judges_the_collection_not_the_newest_point(self):
        """An old newest point with a fresh collection is not stale.

        Points arrive on each repository's own daily run while the collection runs hourly, so a
        newest-point age is over the limit nearly all the time and no dispatch can bring it
        under. refresh_if_stale.py was changed for that on 29 December 2026; this chart kept the
        newest-point test, and on 30 December it failed a page build whose collection was 78
        minutes old and perfectly current (run 52718992441): "the newest point is 1:56:24 old,
        past the 90-minute limit".
        """
        import datetime as dt
        import refresh_if_stale as fresh
        now = dt.datetime(2026, 12, 30, 9, 14, tzinfo=dt.timezone.utc)
        history = {
            "aggregated_at": "2026-12-30T07:55:52Z",
            "points": [{"repo": "kemas", "run_at": "2026-12-30T07:17:51Z", "lines": 100.0,
                        "lines_covered": 10, "lines_total": 10}],
        }
        stale, why = fresh.verdict(history, now, self.mod.STALE_LIMIT_MINUTES)
        self.assertFalse(stale, "a 78-minute-old collection is current: %s" % why)
        old = {"aggregated_at": "2026-12-30T05:00:00Z", "points": history["points"]}
        stale, why = fresh.verdict(old, now, self.mod.STALE_LIMIT_MINUTES)
        self.assertTrue(stale, "a four-hour-old collection is not")
        self.assertIn("2026-12-30T05:00:00Z", why)

    def test_the_pie_is_sliced_by_language_bytes(self):
        parts = self.mod.slices({"Kotlin": 750, "Python": 250})
        self.assertEqual(2, len(parts))
        self.assertEqual(self.mod.LANGUAGE_COLOURS["Kotlin"], parts[0][0],
                         "the bigger language comes first")
        self.assertAlmostEqual(0.75, parts[0][1])
        self.assertEqual(self.mod.LANGUAGE_COLOURS["Python"], parts[1][0])

    def test_a_single_language_repository_is_one_slice(self):
        self.assertEqual([(self.mod.LANGUAGE_COLOURS["Python"], 1.0)],
                         self.mod.slices({"Python": 10}))

    def test_a_repository_with_no_language_data_is_one_grey_slice(self):
        self.assertEqual([(self.mod.OTHER, 1.0)], self.mod.slices({}))

    def test_a_bigger_repository_gets_a_bigger_bubble(self):
        small = self.mod.radius(100, 10000)
        large = self.mod.radius(10000, 10000)
        self.assertLess(small, large)
        self.assertGreaterEqual(small, 3.5, "a bubble stays visible")

    # The wedges are coloured by language, not by rank (Irvan, app chat 2026-12-28 10:00): nine
    # majors, each with one published colour, and one neutral for the rest. The palette is
    # measured here rather than described in a comment - CIEDE2000, in the three dichromacies as
    # well as normal vision, with Machado's matrices at full severity.
    PROTAN = ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216),
              (-0.003882, -0.048116, 1.051998))
    DEUTAN = ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413),
              (-0.011820, 0.042940, 0.968881))
    TRITAN = ((1.255528, -0.076749, -0.178779), (-0.078411, 0.930809, 0.147602),
              (0.004733, 0.691367, 0.303900))
    VISIONS = {"normal": None, "protanopia": PROTAN, "deuteranopia": DEUTAN,
               "tritanopia": TRITAN}

    @staticmethod
    def _lin(channel):
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    @staticmethod
    def _unlin(channel):
        return 12.92 * channel if channel <= 0.0031308 else 1.055 * channel ** (1 / 2.4) - 0.055

    @staticmethod
    def _channels(colour):
        return [int(colour[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]

    def _seen(self, colour, matrix):
        """The colour as that vision sees it."""
        if matrix is None:
            return colour
        rgb = [self._lin(c) for c in self._channels(colour)]
        out = [sum(matrix[i][j] * rgb[j] for j in range(3)) for i in range(3)]
        return "#%02X%02X%02X" % tuple(
            int(round(max(0.0, min(1.0, self._unlin(c))) * 255)) for c in out)

    def _lab(self, colour):
        def f(t):
            return t ** (1 / 3) if t > (6 / 29) ** 3 else t / (3 * (6 / 29) ** 2) + 4 / 29
        r, g, b = (self._lin(c) for c in self._channels(colour))
        x = r * 0.4124564 + g * 0.3575761 + b * 0.1804375
        y = r * 0.2126729 + g * 0.7151522 + b * 0.0721750
        z = r * 0.0193339 + g * 0.1191920 + b * 0.9503041
        fx, fy, fz = f(x / 0.95047), f(y), f(z / 1.08883)
        return (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))

    def _ciede2000(self, first, second):
        L1, a1, b1 = self._lab(first)
        L2, a2, b2 = self._lab(second)
        C1, C2 = math.hypot(a1, b1), math.hypot(a2, b2)
        mean = (C1 + C2) / 2.0
        g = 0.5 * (1 - math.sqrt(mean ** 7 / (mean ** 7 + 25 ** 7))) if mean else 0.0
        a1p, a2p = (1 + g) * a1, (1 + g) * a2
        C1p, C2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
        h1p = math.degrees(math.atan2(b1, a1p)) % 360 if C1p else 0.0
        h2p = math.degrees(math.atan2(b2, a2p)) % 360 if C2p else 0.0
        dLp, dCp = L2 - L1, C2p - C1p
        if C1p * C2p == 0:
            dhp = 0.0
        elif abs(h2p - h1p) <= 180:
            dhp = h2p - h1p
        elif h2p > h1p:
            dhp = h2p - h1p - 360
        else:
            dhp = h2p - h1p + 360
        dHp = 2 * math.sqrt(C1p * C2p) * math.sin(math.radians(dhp / 2.0))
        Lbp, Cbp = (L1 + L2) / 2.0, (C1p + C2p) / 2.0
        if C1p * C2p == 0:
            hbp = h1p + h2p
        elif abs(h1p - h2p) <= 180:
            hbp = (h1p + h2p) / 2.0
        elif h1p + h2p < 360:
            hbp = (h1p + h2p + 360) / 2.0
        else:
            hbp = (h1p + h2p - 360) / 2.0
        t = (1 - 0.17 * math.cos(math.radians(hbp - 30))
             + 0.24 * math.cos(math.radians(2 * hbp))
             + 0.32 * math.cos(math.radians(3 * hbp + 6))
             - 0.20 * math.cos(math.radians(4 * hbp - 63)))
        dtheta = 30 * math.exp(-(((hbp - 275) / 25.0) ** 2))
        rc = 2 * math.sqrt(Cbp ** 7 / (Cbp ** 7 + 25 ** 7)) if Cbp else 0.0
        sl = 1 + (0.015 * (Lbp - 50) ** 2) / math.sqrt(20 + (Lbp - 50) ** 2)
        sc, sh = 1 + 0.045 * Cbp, 1 + 0.015 * Cbp * t
        rt = -math.sin(math.radians(2 * dtheta)) * rc
        return math.sqrt((dLp / sl) ** 2 + (dCp / sc) ** 2 + (dHp / sh) ** 2
                         + rt * (dCp / sc) * (dHp / sh))

    def _palette(self):
        return [colour for _name, colour in self.mod.LANGUAGE_SLOTS] + [self.mod.OTHER_SLICES]

    def test_no_two_colours_in_the_palette_are_close_in_any_of_four_visions(self):
        colours = self._palette()
        for vision, matrix in self.VISIONS.items():
            worst, pair = 999.0, None
            for i, one in enumerate(colours):
                for other in colours[i + 1:]:
                    gap = self._ciede2000(self._seen(one, matrix), self._seen(other, matrix))
                    if gap < worst:
                        worst, pair = gap, (one, other)
            self.assertGreaterEqual(worst, 10.0,
                                    "%s: %s are only %.1f apart" % (vision, pair, worst))

    def test_the_neutral_is_as_far_from_the_nine_as_they_are_from_each_other(self):
        # Irvan, app chat 2026-12-28 10:00: "at least as far from all nine as they are from each
        # other". Measured in every vision, so the neutral can never be the pair a reader cannot
        # tell apart.
        nine = [colour for _name, colour in self.mod.LANGUAGE_SLOTS]
        for vision, matrix in self.VISIONS.items():
            gaps = [self._ciede2000(self._seen(one, matrix), self._seen(other, matrix))
                    for i, one in enumerate(nine) for other in nine[i + 1:]]
            neutral = min(self._ciede2000(self._seen(self.mod.OTHER_SLICES, matrix),
                                          self._seen(colour, matrix)) for colour in nine)
            self.assertGreaterEqual(neutral, min(gaps),
                                    "%s: the neutral is the close pair" % vision)

    def test_every_language_outside_the_nine_is_one_neutral_wedge(self):
        parts = self.mod.slices({"HTML": 60, "Pkl": 20, "C": 10, "Vue": 10})
        self.assertEqual(2, len(parts), "one major and one wedge for everything else")
        self.assertEqual(self.mod.OTHER_SLICES, parts[1][0])
        self.assertAlmostEqual(0.4, parts[1][1])

    def test_the_same_language_is_the_same_colour_in_two_pies(self):
        first = self.mod.slices({"HTML": 980, "JavaScript": 20})
        second = self.mod.slices({"HTML": 40, "JavaScript": 60})
        self.assertEqual(self.mod.LANGUAGE_COLOURS["HTML"], first[0][0])
        self.assertEqual(self.mod.LANGUAGE_COLOURS["HTML"], second[1][0],
                         "colour follows the language, not the rank")

    def test_every_recorded_pie_draws_only_colours_from_the_key(self):
        with open(os.path.join(patuh.REPO_DIR, "coverage-history.json")) as f:
            history = json.load(f)
        allowed = set(self._palette())
        pies = 0
        for repo, entry in (history.get("languages") or {}).items():
            bytes_by = (entry or {}).get("bytes") or {}
            if not bytes_by:
                continue
            parts = self.mod.slices(bytes_by)
            pies += 1
            colours = [colour for colour, _fraction in parts]
            self.assertTrue(set(colours) <= allowed, "%s draws a colour the key has not got" % repo)
            self.assertEqual(len(colours), len(set(colours)), "%s draws one colour twice" % repo)
            self.assertLessEqual(len(parts), len(self.mod.LANGUAGE_SLOTS) + 1,
                                 "%s draws more wedges than the key has colours" % repo)
            self.assertAlmostEqual(1.0, sum(f for _c, f in parts))
        self.assertGreaterEqual(pies, 10, "the recorded data still has pies to check")

    def test_the_key_names_the_nine_and_the_rest(self):
        key = self.mod.language_legend(with_no_data=False)
        self.assertEqual([name for name, _colour in self.mod.LANGUAGE_SLOTS]
                         + [self.mod.OTHER_LABEL], [label for label, _colour in key])
        self.assertEqual([colour for _name, colour in self.mod.LANGUAGE_SLOTS]
                         + [self.mod.OTHER_SLICES], [colour for _label, colour in key])
        self.assertEqual(self.mod.OTHER, self.mod.language_legend(with_no_data=True)[-1][1],
                         "the no-data grey is named only when a repository has no language data")

    def test_the_nine_are_the_nine_languages_asked_for(self):
        self.assertEqual(["HTML", "JavaScript", "Rust", "Java", "Python", "Kotlin", "Shell",
                          "Go", "TypeScript"], [name for name, _colour in self.mod.LANGUAGE_SLOTS])
        self.assertEqual(9, len(set(colour for _name, colour in self.mod.LANGUAGE_SLOTS)),
                         "one colour each")

    def test_a_boundary_between_two_slices_is_drawn_white(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (40, 40), "white")
        d = ImageDraw.Draw(img)
        one, other = self.mod.LANGUAGE_COLOURS["HTML"], self.mod.LANGUAGE_COLOURS["Python"]
        self.mod.draw_pie(d, 20, 20, 12, [(one, 0.5), (other, 0.5)], None)
        self.assertEqual((255, 255, 255), img.getpixel((20, 12)),
                         "the boundary between the halves is drawn")
        self.assertEqual(tuple(int(one[i:i + 2], 16) for i in (1, 3, 5)),
                         img.getpixel((25, 20)), "and the slices are not")
        self.assertEqual(tuple(int(other[i:i + 2], 16) for i in (1, 3, 5)),
                         img.getpixel((15, 20)))

    def test_the_smallest_bubbles_get_no_boundary_line(self):
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (40, 40), "white")
        d = ImageDraw.Draw(img)
        one, other = self.mod.LANGUAGE_COLOURS["HTML"], self.mod.LANGUAGE_COLOURS["Python"]
        self.mod.draw_pie(d, 20, 20, 5, [(one, 0.5), (other, 0.5)], None)
        self.assertNotIn((255, 255, 255), [img.getpixel((20, 17)), img.getpixel((20, 23))],
                         "a line that wide would be most of a five-pixel bubble")

    def test_a_sliver_keeps_its_pixel_instead_of_being_lined_away(self):
        # kaji's pie is 98% HTML: a line on each side of the 2% JavaScript sliver erased it and
        # the pie read as a white gap beside the purple (seen 2026-12-28 08:36).
        from PIL import Image, ImageDraw
        img = Image.new("RGB", (40, 40), "white")
        d = ImageDraw.Draw(img)
        one, other = self.mod.LANGUAGE_COLOURS["HTML"], self.mod.LANGUAGE_COLOURS["Python"]
        self.mod.draw_pie(d, 20, 20, 12, [(one, 0.98), (other, 0.02)], None)
        fill = tuple(int(one[i:i + 2], 16) for i in (1, 3, 5))
        self.assertNotEqual((255, 255, 255), img.getpixel((20, 12)),
                            "no line where it would be most of a slice")
        self.assertEqual(fill, img.getpixel((26, 20)), "the 98% slice is still one colour")

    def test_two_neighbours_of_similar_lightness_are_split_by_a_white_line(self):
        # The nine's closest pair is 2.0 L* apart, so two neighbours can be the same weight and a
        # different hue (Irvan, app chat 2026-12-28 10:00). The hairline is what keeps them apart
        # where lightness cannot be leaned on.
        from PIL import Image, ImageDraw
        nine = [colour for _name, colour in self.mod.LANGUAGE_SLOTS]
        gap, one, other = min((abs(self._lab(a)[0] - self._lab(b)[0]), a, b)
                              for i, a in enumerate(nine) for b in nine[i + 1:])
        self.assertLess(gap, 5, "the pair this checks is the close one: %.1f L*" % gap)
        img = Image.new("RGB", (40, 40), "white")
        d = ImageDraw.Draw(img)
        self.mod.draw_pie(d, 20, 20, 12, [(one, 0.5), (other, 0.5)], None)
        self.assertEqual((255, 255, 255), img.getpixel((20, 12)),
                         "two similar-weight neighbours are split")

    def test_a_frame_that_shows_nothing_new_is_dropped(self):
        # Irvan, app chat 2026-12-27 00:42: thirteen identical frames held one picture for
        # 1.95 s of a 4.5 s loop. A repeated picture is not a frame.
        from PIL import Image as _Image
        a = _Image.new("RGB", (4, 4), "white")
        b = _Image.new("RGB", (4, 4), "black")
        self.assertEqual(3, len(self.mod.distinct_frames([a, a, b, b, a])),
                         "the first of each run is kept, the repeats are not")
        self.assertEqual(1, len(self.mod.distinct_frames([a, a, a])),
                         "a loop with one picture is one frame, not a still that repeats")
        self.assertEqual([], self.mod.distinct_frames([]), "no frames in, no frames out")

    def test_a_box_with_no_names_is_not_drawn(self):
        # Irvan, app chat 2026-12-27 00:42: cetakan wrote its first point, so the unmeasured
        # list went empty under its own heading and the heading stayed.
        rows = [{"repo": "kemas", "uncovered": 40, "lines_total": 400, "commits": 9,
                 "lines": 90.0, "parts": [("#3572A5", 1.0)]}]
        clean = self.mod.frame(rows, "", [], [], lambda repo: None)
        self.assertEqual([], clean.boxes, "nothing to say, so no box")
        rows.append({"repo": "bidik", "uncovered": 0, "lines_total": 300, "commits": 3,
                     "lines": 100.0, "parts": [("#3572A5", 1.0)]})
        got = self.mod.frame(rows, "", [], ["cetakan"], lambda repo: None)
        self.assertEqual(1, len(got.boxes), "only the unmeasured box is drawn")
        self.assertTrue(any("Not measured yet" in b for b in got.boxes),
                        "the unmeasured list has a name, so its box is drawn")
        only_clean = self.mod.frame(rows, "", [], [], lambda repo: None)
        self.assertEqual([], only_clean.boxes,
                         "the box counting the ones at 0 uncovered is gone (Irvan, 2026-12-27 21:46)")

    def test_the_widest_bounds_cover_every_frame(self):
        # Irvan, app chat 2026-12-27 22:28: the axes take the widest range across all frames and
        # every frame uses it.
        first = [{"repo": "kemas", "uncovered": 40, "lines_total": 400, "commits": 9},
                 {"repo": "bidik", "uncovered": 120, "lines_total": 300, "commits": 3}]
        later = [{"repo": "kemas", "uncovered": 900, "lines_total": 400, "commits": 9},
                 {"repo": "bidik", "uncovered": 120, "lines_total": 300, "commits": 3},
                 {"repo": "cacah", "uncovered": 5000, "lines_total": 900, "commits": 2},
                 {"repo": "saku", "uncovered": 7, "lines_total": 90, "commits": 1}]
        got = self.mod.widest_bounds([first, later])
        self.assertEqual(7, got["low"], "the lowest value any frame plots")
        self.assertEqual(5000, got["top"], "the highest value any frame plots")
        self.assertEqual(4, got["count"], "the widest rank any frame plots")

    def test_a_frame_keeps_the_axis_it_is_given(self):
        rows_a = [{"repo": "kemas", "uncovered": 100, "lines_total": 400, "commits": 9,
                   "lines": 75.0, "parts": [("#3572A5", 1.0)]}]
        rows_b = [{"repo": "kemas", "uncovered": 100, "lines_total": 400, "commits": 9,
                   "lines": 75.0, "parts": [("#3572A5", 1.0)]},
                  {"repo": "cacah", "uncovered": 4000, "lines_total": 900, "commits": 2,
                   "lines": 10.0, "parts": [("#3572A5", 1.0)]}]
        bounds = self.mod.widest_bounds([rows_a, rows_b])
        a = self.mod.frame(rows_a, "", [], [], lambda repo: None, bounds=bounds)
        b = self.mod.frame(rows_b, "", [], [], lambda repo: None, bounds=bounds)
        y_a = a.placed[0][1]
        y_b = [p[1] for p in b.placed if p[0] == "kemas"][0]
        self.assertEqual(y_a, y_b,
                         "the same value sits at the same height in both frames")

    def test_no_bubble_falls_outside_a_fixed_axis(self):
        frames = [[{"repo": "kemas", "uncovered": 1, "lines_total": 400, "commits": 9,
                    "lines": 99.0, "parts": [("#3572A5", 1.0)]}],
                  [{"repo": "cacah", "uncovered": 9000, "lines_total": 20000, "commits": 2,
                    "lines": 55.0, "parts": [("#3572A5", 1.0)]},
                   {"repo": "kemas", "uncovered": 400, "lines_total": 400, "commits": 9,
                    "lines": 0.0, "parts": [("#3572A5", 1.0)]}]]
        bounds = self.mod.widest_bounds(frames)
        for rows in frames:
            img = self.mod.frame(rows, "", [], [], lambda repo: None, bounds=bounds)
            self.assertIsNotNone(img.margin)
            self.assertGreaterEqual(img.margin, 0,
                                    "a bubble inside the plot in every frame: %r" % (img.margin,))

    def test_the_y_axis_is_a_log_scale_with_fixed_ends(self):
        # Irvan, app chat 2026-12-27 23:03: log from 1 to 10000, the same ticks in every frame.
        rows = [{"repo": "kemas", "uncovered": 40, "lines_total": 4000, "commits": 9,
                 "lines": 90.0, "parts": [("#3572A5", 1.0)]}]
        drawn = []

        class Recorder:
            def textlength(self, text, font=None):
                return 6.0 * len(str(text))

            def text(self, xy, text, **kw):
                drawn.append(str(text))

            def textbbox(self, xy, text=None, font=None, **kw):
                return (xy[0], xy[1], xy[0] + 6.0 * len(str(text or "")), xy[1] + 9)

            def __getattr__(self, name):
                return lambda *a, **kw: None

        real = self.mod.ImageDraw.Draw
        self.mod.ImageDraw.Draw = lambda img: Recorder()
        self.addCleanup(setattr, self.mod.ImageDraw, "Draw", real)
        self.mod.frame(rows, "", [], [], lambda repo: None)
        for tick in ("1", "10", "100", "1000", "10000"):
            self.assertIn(tick, drawn, "the tick at %s is drawn" % tick)

    def test_a_value_past_the_top_stays_inside_the_plot(self):
        rows = [{"repo": "kemas", "uncovered": 50000, "lines_total": 60000, "commits": 9,
                 "lines": 10.0, "parts": [("#3572A5", 1.0)]}]
        img = self.mod.frame(rows, "", [], [], lambda repo: None)
        self.assertGreaterEqual(img.margin, 0, "a value past 10000 is drawn on the top line")

    def test_a_repository_that_reaches_zero_stays_on_the_floor(self):
        # Irvan, app chat 2026-12-27 23:03: one that carries debt in another frame must not fall
        # off the axis mid-animation; one that never carries debt stays off the plot.
        with_debt = [{"repo": "kemas", "uncovered": 0, "lines_total": 400, "commits": 9,
                      "lines": 100.0, "parts": [("#3572A5", 1.0)]},
                     {"repo": "kapan", "uncovered": 300, "lines_total": 400, "commits": 8,
                      "lines": 25.0, "parts": [("#3572A5", 1.0)]}]
        img = self.mod.frame(with_debt, "", [], [], lambda repo: None, plot_zero={"kemas"})
        self.assertIn("kemas", [n for n, _s in img.names],
                      "a repository that had debt is still on the plot at zero")
        _left, top, _right, bottom = img.axis
        x, y, r = [row["xy"] for row in with_debt if row["repo"] == "kemas"][0]
        # The drawing lifts a bubble clear of the axis by its own radius, so the floor for its
        # centre is bottom - r - 1: it sits there, not off the picture.
        self.assertAlmostEqual(bottom - r - 1, y, delta=2,
                               msg="it sits on the floor line, not off it")
        alone = self.mod.frame(with_debt, "", [], [], lambda repo: None, plot_zero=set())
        self.assertNotIn("kemas", [n for n, _s in alone.names],
                         "a repository that never carried debt stays off the plot")

    def test_the_x_axis_covers_twenty_places(self):
        # Irvan, app chat 2026-12-27 23:03: the rank runs 1 to 20 whatever the frame holds.
        rows = [{"repo": "r%02d" % i, "uncovered": 10 + i, "lines_total": 400, "commits": 20 - i,
                 "lines": 50.0, "parts": [("#3572A5", 1.0)]} for i in range(3)]
        img = self.mod.frame(rows, "", [], [], lambda repo: None)
        _left, _top, right, _bottom = img.axis
        xs = sorted(xy[0] for _n, _s, _b, xy, _l in img.placed)
        self.assertLess(max(xs), right, "three bubbles sit in the left fifth of twenty places")
        self.assertLess(max(xs) - min(xs), (right - _left) / 4.0,
                        "twenty places, so three bubbles are close together")

    def test_the_axis_grows_in_steps_and_never_puts_a_bubble_on_the_last_place(self):
        # Irvan, 1 January 2027, through main: twenty places, then twenty-four, then the next size
        # up, and a point landing on the last place is a build failure that says the count rather
        # than a bubble drawn on the edge of the plot.
        self.assertEqual(20, self.mod.axis_places(0))
        self.assertEqual(20, self.mod.axis_places(19))
        self.assertEqual(24, self.mod.axis_places(20), "the last place must stay free")
        self.assertEqual(24, self.mod.axis_places(23))
        self.assertEqual(32, self.mod.axis_places(24))
        self.assertEqual(32, self.mod.axis_places(31))
        with self.assertRaises(SystemExit) as caught:
            self.mod.axis_places(32)
        self.assertIn("32 repositories are ranked", str(caught.exception))
        self.assertIn("add a step to X_STEPS", str(caught.exception))

    def test_a_frame_ranking_more_than_the_axis_holds_fails_rather_than_clipping(self):
        rows = [{"repo": "r%02d" % i, "uncovered": 10 + i, "lines_total": 400,
                 "commits": 40 - i, "lines": 50.0, "parts": [("#3572A5", 1.0)]}
                for i in range(32)]
        with self.assertRaises(SystemExit) as caught:
            self.mod.frame(rows, "", [], [], lambda repo: None)
        self.assertIn("32 repositories are ranked", str(caught.exception))

    def test_the_x_axis_shows_no_numbers(self):
        # Irvan, app chat 2026-12-27 22:00: "let's don't show x-axis any number". The marks and
        # the caption stay; every numeric label under the axis goes.
        rows = [{"repo": n, "uncovered": u, "lines_total": 400, "commits": c,
                 "lines": 90.0, "parts": [("#3572A5", 1.0)]}
                for n, u, c in (("kemas", 40, 9), ("bidik", 120, 3), ("cacah", 300, 1))]
        drawn = []

        class Recorder:
            def textlength(self, text, font=None):
                return 6.0 * len(str(text))

            def text(self, xy, text, **kw):
                drawn.append((xy[0], xy[1], str(text)))

            def textbbox(self, xy, text=None, font=None, **kw):
                w = 6.0 * len(str(text or ""))
                return (xy[0], xy[1], xy[0] + w, xy[1] + 9)

            def __getattr__(self, name):
                return lambda *a, **kw: None

        real = self.mod.ImageDraw.Draw
        self.mod.ImageDraw.Draw = lambda img: Recorder()
        self.addCleanup(setattr, self.mod.ImageDraw, "Draw", real)
        img = self.mod.frame(rows, "", [], [], lambda repo: None)
        texts = [t for _x, _y, t in drawn]
        self.assertIn("rank by commits, busiest at the left", texts, "the caption stays")
        # The y ticks are numbers by design; what must not appear is a number drawn below the
        # axis line, which is where the rank labels used to go.
        _left, _top, _right, bottom = img.axis
        below = [t for _x, y, t in drawn if bottom <= y <= bottom + 16 and t.strip().isdigit()]
        self.assertEqual([], below, "no rank number under the axis: %r" % (below,))

    def test_the_zero_debt_box_is_gone_from_the_chart(self):
        # Irvan, app chat 2026-12-27 21:46: "remove 'nothing left to fix' box at combined chart".
        # The repositories at 0 uncovered stay out of the plot as before; only the box that
        # counted and named them is removed.
        rows = [{"repo": "kemas", "uncovered": 40, "lines_total": 400, "commits": 9,
                 "lines": 90.0, "parts": [("#3572A5", 1.0)]},
                {"repo": "bidik", "uncovered": 0, "lines_total": 300, "commits": 3,
                 "lines": 100.0, "parts": [("#3572A5", 1.0)]}]
        img = self.mod.frame(rows, "", [], [], lambda repo: None)
        self.assertEqual([], img.boxes, "no box says anything about the ones at 0 uncovered")
        self.assertFalse(any("nothing left to fix" in b for b in img.boxes))
        self.assertEqual(["kemas"], [n for n, _size in img.names],
                         "the repository that carries debt is still plotted")

    def test_a_language_is_the_same_colour_whatever_else_is_in_the_pie(self):
        first = self.mod.slices({"Pkl": 3, "Kotlin": 1})
        second = self.mod.slices({"Kotlin": 1, "Pkl": 9})
        kotlin = self.mod.LANGUAGE_COLOURS["Kotlin"]
        self.assertEqual([kotlin, self.mod.OTHER_SLICES], [c for c, _f in first])
        self.assertEqual([kotlin, self.mod.OTHER_SLICES], [c for c, _f in second],
                         "the language decides the colour, not the rank")

    def test_the_key_wraps_into_rows_instead_of_dropping_names(self):
        from PIL import ImageDraw, Image
        d = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        legend = [("Language%d" % i, "#000000") for i in range(14)]
        rows = self.mod.legend_rows(d, legend, self.mod.font(9), self.mod.W - 8)
        self.assertGreater(len(rows), 1, "fourteen names do not fit one row")
        self.assertEqual(14, sum(len(r) for r in rows), "and none is dropped")

    def test_each_frame_shows_the_coverage_of_that_sample(self):
        points = [{"repo": "a", "run_at": "2026-12-26T09:00:00Z", "lines": 90.0},
                  {"repo": "a", "run_at": "2026-12-26T12:00:00Z", "lines": 100.0}]
        self.assertEqual(90.0, self.mod.state_at(points, "2026-12-26T10:00:00Z")["a"]["lines"])
        self.assertEqual(100.0, self.mod.state_at(points, "2026-12-26T13:00:00Z")["a"]["lines"])

    # The Bendang label rule (Irvan, app chat 2026-12-26 20:21): candidate spots, first
    # fit wins, measured widths, shrink to a floor, hide rather than overlap.
    def fake_measure(self, width_per_size=10):
        return lambda text, size: (size * width_per_size, size)

    def test_a_name_that_fits_is_placed_at_full_size(self):
        got = self.mod.place_label("kemas", 100, 100, 10, [], [], bounds=(0, 0, 400, 400),
                                   measure_fn=self.fake_measure())
        self.assertIsNotNone(got)
        size, box, anchor = got
        self.assertEqual(11, size, "it fits, so it is not shrunk")
        cx, cy, cr = 100, 100, 10
        nx = max(box[0], min(cx, box[2]))
        ny = max(box[1], min(cy, box[3]))
        self.assertGreater((nx - cx) ** 2 + (ny - cy) ** 2, (cr + 2) ** 2,
                           "a label never touches its bubble or its ring")

    def test_a_crowded_name_shrinks_before_it_moves_or_hides(self):
        # Everything but a narrow strip beside the bubble is taken, so only a smaller
        # size fits there.
        boxes = [(0, 0, 400, 88), (0, 112, 400, 400), (185, 88, 400, 112)]
        got = self.mod.place_label("kemas", 100, 100, 10, boxes, [], bounds=(0, 0, 400, 400),
                                   measure_fn=self.fake_measure())
        self.assertIsNotNone(got, "it should still be placed, smaller")
        self.assertLess(got[0], 11, "the size came down rather than overlapping")

    def test_a_name_with_nowhere_to_go_hides_rather_than_overlap(self):
        boxes = [(0, 0, 400, 400)]
        self.assertIsNone(self.mod.place_label("kemas", 100, 100, 10, boxes, [],
                                               bounds=(0, 0, 400, 400),
                                               measure_fn=self.fake_measure()))

    def test_a_name_that_would_run_off_the_edge_is_not_placed_there(self):
        # A bubble hard against the right edge: the beside-it spot falls outside, so the
        # first fit is a spot that stays inside the chart.
        got = self.mod.place_label("kemas", 395, 200, 8, [], [], bounds=(0, 0, 400, 400),
                                   measure_fn=self.fake_measure())
        self.assertIsNotNone(got)
        self.assertLessEqual(got[1][2], 400)

    # The cluster rule (Irvan, app chat 2026-12-26 21:21): repositories with nothing
    # uncovered are counted in one marked cluster instead of plotted, so one outlier cannot
    # flatten the rest, and nothing is dropped silently.
    def test_zero_debt_repositories_are_clustered_not_plotted(self):
        rows = [{"repo": "bidik", "uncovered": 2980},
                {"repo": "onda", "uncovered": 4},
                {"repo": "kemas", "uncovered": 0},
                {"repo": "tumbuh", "uncovered": 0}]
        plotted, at_zero = self.mod.split_zero(rows)
        self.assertEqual(["bidik", "onda"], [r["repo"] for r in plotted])
        self.assertEqual(2, len(at_zero), "the cluster says how many are in it")

    def test_the_cluster_caption_is_derived_from_the_points(self):
        self.assertEqual("23 at 0 uncovered", self.mod.cluster_label(23))

    def test_the_reserved_space_grows_with_the_caption(self):
        narrow = self.mod.cluster_box(10, 400, 70)
        wide = self.mod.cluster_box(10, 400, 96)
        self.assertGreater(wide[2], narrow[2],
                           "a wider count reserves more room, so no name lands on it")

    def test_a_repository_with_no_counts_is_not_counted_as_zero(self):
        # An unmeasured repository is not a clean one; it must not slip into the cluster.
        with self.assertRaises(KeyError):
            self.mod.split_zero([{"repo": "denting"}])

    def test_the_ordering_rule_puts_the_bigger_bubble_first(self):
        big = {"repo": "kemas", "lines_total": 900}
        small = {"repo": "kapan", "lines_total": 50}
        self.assertTrue(self.mod.label_order_ok(big, small))
        self.assertFalse(self.mod.label_order_ok(small, big))
        self.assertTrue(self.mod.label_order_ok({"repo": "a", "lines_total": 1},
                                                {"repo": "b", "lines_total": 1}),
                        "a tie is broken by name, so the order is stable")

    def test_the_vertical_axis_is_uncovered_lines_with_zero_at_the_bottom(self):
        # Irvan, app chat 2026-12-26 20:24: the axis is how many elements are left
        # uncovered, not the percentage, and the scale is said on the axis.
        import inspect
        src = inspect.getsource(self.mod)
        # Irvan, app chat 2026-12-27 23:03: a log scale with fixed ends, so the caption says log
        # and the floor is named on the axis rather than left to a reader to guess.
        self.assertIn("uncovered lines (log scale; 1 is nothing uncovered)", src)
        self.assertIn("Y_MIN, Y_MAX = 1, 10000", src)
        self.assertIn('"uncovered"', src)

    def test_a_repository_with_no_line_counts_is_named_not_put_on_zero(self):
        # Zero uncovered and not measured look identical on this axis, so an unmeasured
        # repository must never be plotted at zero.
        self.assertEqual(0, self.mod.state_at(
            [{"repo": "a", "run_at": "2026-12-26T09:00:00Z", "lines": 100.0}],
            "2026-12-26T10:00:00Z")["a"].get("lines_covered") or 0)

    def test_a_leader_that_would_cross_another_bubble_is_refused(self):
        # A line through a pie reads as a slice (found 2026-12-26 21:19).
        self.assertTrue(self.mod._segment_hits_circle((0, 0), (100, 0), (50, 0, 10)))
        self.assertFalse(self.mod._segment_hits_circle((0, 0), (100, 0), (50, 40, 10)))

    # The numbered key is gone (Irvan, app chat 2026-12-27 08:19: it put a black badge over the
    # pie and added a box of its own, so a crowded corner read worse than the crowding). A name
    # with no room beside its bubble moves further out at full size instead.
    def test_a_crowded_name_moves_further_out_instead_of_taking_a_number(self):
        boxes = [(0, 0, 400, 320)]
        got = self.mod.place_far_label("kemas", 100, 100, 10, boxes, [],
                                       bounds=(0, 0, 400, 400), measure_fn=self.fake_measure())
        self.assertIsNotNone(got, "the name is placed, not hidden behind a number")
        self.assertEqual(11, got[0], "it keeps its size by moving out")
        self.assertGreater(got[1][1], 320, "and it sits in the free part of the plot")

    def test_a_far_name_is_not_put_behind_another_pie(self):
        boxes = [(0, 0, 400, 320)]
        bounds = (0, 0, 200, 400)
        reachable = self.mod.place_far_label("kemas", 100, 100, 10, boxes, [], bounds=bounds,
                                             measure_fn=self.fake_measure())
        self.assertIsNotNone(reachable, "the free strip below the bubble is reachable")
        behind_a_pie = self.mod.place_far_label("kemas", 100, 100, 10, boxes, [(100, 250, 60)],
                                                bounds=bounds, measure_fn=self.fake_measure())
        self.assertIsNone(behind_a_pie, "a leader through a pie is refused, not drawn")

    def test_a_name_is_drawn_at_full_size_when_the_plot_has_room_for_it(self):
        # Irvan, app chat 2026-12-27 09:30, choosing the taller chart: a crowded corner shrinks
        # a name only when nothing anywhere in the plot holds it at the size it is read at.
        rows = [{"repo": name, "uncovered": 10, "lines_total": 3000, "commits": 5,
                 "lines": 99.0, "parts": [("#3572A5", 1.0)]}
                for name in ("kemas", "senyap", "cabang", "tumbuh", "onda", "saku")]
        img = self.mod.frame(rows, "", [], [], lambda repo: None)
        self.assertEqual(6, img.named, "every name is placed")
        self.assertEqual({self.mod.LABEL_BASE}, {size for _n, size in img.names},
                         "and every one at the chart's own label size")

    def test_every_bubble_keeps_its_pie_and_its_name(self):
        # A crowded frame: the pie is still a pie (no badge drawn over it) and every name is on
        # the chart, so nothing is left for a key to carry.
        # On a log axis two values a third apart sit almost on top of each other, so the two are
        # a decade apart here: the test is about the pie and the name, not about crowding.
        rows = [{"repo": "kemas", "uncovered": 30, "lines_total": 4000, "commits": 9,
                 "lines": 90.0, "parts": [("#3572A5", 1.0)]},
                {"repo": "kapan", "uncovered": 3000, "lines_total": 3000, "commits": 8,
                 "lines": 95.0, "parts": [("#A97BFF", 1.0)]}]
        img = self.mod.frame(rows, "", [], [], lambda repo: None)
        self.assertEqual(2, img.named, "every bubble keeps its name")
        self.assertEqual([], img.unnamed, "and none is dropped for a key to carry")
        px = img.load()
        for row in rows:
            x, y, _r = row["xy"]
            self.assertEqual((0x35, 0x72, 0xA5) if row["repo"] == "kemas" else (0xA9, 0x7B, 0xFF),
                             px[int(x), int(y)],
                             "the bubble is its pie, not a badge drawn over it")

    def test_the_chart_says_which_day_its_commit_counts_were_read(self):
        cache = {"kemas": {"commits": 5, "on": "2026-12-26"}, "kapan": {"commits": 2, "on": "2026-12-25"}}
        self.assertEqual("2026-12-26", self.mod.activity_read_date(cache, ["kemas", "kapan"]))
        self.assertIsNone(self.mod.activity_read_date({}, ["kemas"]))

    def test_a_refused_commit_read_is_none_and_never_zero(self):
        def get(url):
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        cache = {}
        self.assertEqual((None, False), self.mod.activity_of(get, "irvan-putra", "kemas", cache))
        self.assertEqual({}, cache, "a refused read is not cached as a zero")


class OwnerChecksIsolationTests(unittest.TestCase):
    """One failed read must not silence the checks beside it (found in CI, 2026-12-26 11:12)."""

    CONV = {"owner": "irvan-putra"}

    def test_a_failed_listing_skips_every_check_it_would_have_fed(self):
        rep = patuh.Report()
        patuh.run_owner_checks(rep, self.CONV, [], [], listing_error=RuntimeError("403 Forbidden"))
        skipped = {c for _, s, c, _ in rep.rows if s == "SKIP"}
        self.assertEqual({"registry-coverage", "default-branch", "fork-name", "ai-declaration",
                          "upstream-contact", "idle-workflows"}, skipped)
        self.assertIn("403", " ".join(m for _, _, c, m in rep.rows if c == "default-branch"))

    def test_one_check_raising_does_not_stop_the_next(self):
        rep = patuh.Report()
        real = patuh.check_default_branch
        real_get = patuh.api_get
        patuh.check_default_branch = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
        # A fake read, not GitHub: this test is about isolation between checks, and it
        # used to pass or fail depending on whether the API budget was spent.
        patuh.api_get = lambda url: {"path": "AI-DECLARATION.md"} if "AI-DECLARATION" in url else {}
        try:
            patuh.run_owner_checks(rep, self.CONV, [], [{"name": "patuh", "default_branch": "main"}])
        finally:
            patuh.check_default_branch = real
            patuh.api_get = real_get
        rows = {(c, s) for _, s, c, _ in rep.rows}
        self.assertIn(("default-branch", "SKIP"), rows)
        self.assertIn(("ai-declaration", "PASS"), rows)


class HookPinPublicFallbackTests(unittest.TestCase):
    """A public hook reads anonymously when the token's scope answers 403
    (Irvan, app chat 2026-12-26 11:14)."""

    RULE = {"owner": "irvan-putra", "hook_pin": "ci/hooks.pin", "hook_source": "cetakan",
            "hook_paths": ["ci/hooks/pre-commit", "ci/hooks/pre-push"]}

    def setUp(self):
        import hashlib as _h
        self.hooks = {p: ("hook %s\n" % p).encode() for p in self.RULE["hook_paths"]}
        self.pin = ("REF=3c4ea725ebc96e3043f377973ec4c48448e1d861 PRE_COMMIT=%s PRE_PUSH=%s\n"
                    % (_h.sha256(self.hooks[self.RULE["hook_paths"][0]]).hexdigest(),
                       _h.sha256(self.hooks[self.RULE["hook_paths"][1]]).hexdigest()))

    def contents(self, body):
        return {"encoding": "base64", "content": base64.b64encode(body).decode()}

    def test_a_403_falls_back_to_the_public_read(self):
        import hashlib as _h
        calls = []

        def get(url):
            calls.append(url)
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)

        def public(url):
            path = url.rsplit("/contents/", 1)[-1].split("?ref=")[0]
            if path == "ci/hooks.pin":
                return self.contents(self.pin.encode())
            return self.contents(self.hooks[path])

        real = patuh.api_get_public
        patuh.api_get_public = public
        try:
            rep = patuh.Report()
            patuh.check_hook_pins(rep, [{"name": "cetakan"}, {"name": "patuh"}], self.RULE, get=get)
        finally:
            patuh.api_get_public = real
        self.assertNotIn("FAIL", [s for _, s, c, _ in rep.rows if c == "hook-pin"])
        self.assertTrue(any("/cetakan/contents/ci/hooks/pre-commit" in u for u in calls))

    def test_a_404_is_not_retried_anonymously(self):
        def get(url):
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        def public(url):
            raise AssertionError("must not read anonymously after a 404")

        real = patuh.api_get_public
        patuh.api_get_public = public
        try:
            rep = patuh.Report()
            patuh.check_hook_pins(rep, [{"name": "cetakan"}], self.RULE, get=get)
        finally:
            patuh.api_get_public = real
        self.assertIn("FAIL", [s for _, s, c, _ in rep.rows if c == "hook-pin"])


class CallerPinTokenScopeTests(unittest.TestCase):
    """A public read falls back to an anonymous request when the token answers
    403 (found in CI 2026-12-26 11:15; Irvan, app chat 11:14)."""

    def setUp(self):
        import importlib.util, os
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(os.path.dirname(here), "tools", "check_caller_pins.py")
        spec = importlib.util.spec_from_file_location("patuh_caller_pins", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)

    def test_a_403_reads_anonymously(self):
        import io, json as _json
        seen = []

        class Resp:
            def __init__(self, body):
                self.body = body
            def read(self):
                return self.body
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake_urlopen(req):
            seen.append(req.get_header("Authorization"))
            if len(seen) == 1:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
            return Resp(_json.dumps({"ok": True}).encode())

        real_open, real_token = self.mod.urllib.request.urlopen, os.environ.get("GITHUB_TOKEN")
        self.mod.urllib.request.urlopen = fake_urlopen
        os.environ["GITHUB_TOKEN"] = "t"
        try:
            got = self.mod.get("/repos/irvan-putra/cetakan/contents/ci/hooks.pin")
        finally:
            self.mod.urllib.request.urlopen = real_open
            if real_token is None:
                os.environ.pop("GITHUB_TOKEN", None)
            else:
                os.environ["GITHUB_TOKEN"] = real_token
        self.assertEqual({"ok": True}, got)
        self.assertEqual(2, len(seen))
        self.assertIsNone(seen[1])

    def test_a_404_does_not_fall_back(self):
        class Resp:
            def read(self):
                return b"{}"
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        calls = []

        def fake_urlopen(req):
            calls.append(req.full_url)
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)

        real_open, real_token = self.mod.urllib.request.urlopen, os.environ.get("GITHUB_TOKEN")
        self.mod.urllib.request.urlopen = fake_urlopen
        os.environ["GITHUB_TOKEN"] = "t"
        try:
            with self.assertRaises(urllib.error.HTTPError):
                self.mod.get("/repos/irvan-putra/x/contents/y")
        finally:
            self.mod.urllib.request.urlopen = real_open
            if real_token is None:
                os.environ.pop("GITHUB_TOKEN", None)
            else:
                os.environ["GITHUB_TOKEN"] = real_token
        self.assertEqual(1, len(calls))


class MainOrderTests(unittest.TestCase):
    """Every name main() uses is defined before the line that uses it.

    Two report runs skipped eight checks with "cannot access local variable
    'scoped'" because the definition sat below the checks that take it, and a
    check that SKIPs looks like a check that had nothing to say. Found
    2026-12-26 13:11 in the published report.
    """

    def test_scoped_is_defined_before_its_first_use(self):
        import inspect, re as _re
        src = inspect.getsource(patuh.main)
        lines = [_re.sub(r"#.*$", "", l) for l in src.splitlines()]
        first_use = next(i for i, l in enumerate(lines)
                         if _re.search(r"\bscoped\b", l) and not _re.search(r"\bscoped = ", l))
        first_def = next(i for i, l in enumerate(lines) if _re.search(r"\bscoped = ", l))
        self.assertLess(first_def, first_use,
                        "main() uses scoped on line %d before defining it on line %d" % (first_use, first_def))


class BoardTokenTests(unittest.TestCase):
    """The board half needs its own read-only token, and never falls through
    silently when it is missing or the read fails (Irvan, 2026-12-26 16:36)."""

    RULE = {"owner": "irvan-putra", "status_field": "Status"}

    def setUp(self):
        self.saved = os.environ.pop("PATUH_PROJECT_TOKEN", None)

    def tearDown(self):
        os.environ.pop("PATUH_PROJECT_TOKEN", None)
        if self.saved is not None:
            os.environ["PATUH_PROJECT_TOKEN"] = self.saved

    def fake_get(self, issues, files=None):
        files = files or {}
        def get(url):
            if "/issues?state=open" in url:
                return [{"number": n} for n in issues]
            for path, body in files.items():
                if url.endswith("/contents/" + path):
                    import base64 as b64
                    return {"encoding": "base64", "content": b64.b64encode(body.encode()).decode()}
            raise RuntimeError("404")
        return get

    def test_a_missing_secret_is_a_skip_that_names_it(self):
        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "denyut"}], self.RULE,
                                   get=self.fake_get([], {"README.md": "# Project\n"}))
        skip = [m for _, s, c, m in rep.rows if s == "SKIP" and c == "issue-recorded"]
        self.assertTrue(skip, "no SKIP row for the missing secret")
        self.assertIn("PATUH_PROJECT_TOKEN", " ".join(skip))

    def test_the_roadmap_half_still_reads_without_the_secret(self):
        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "patuh"}], self.RULE,
                                   get=self.fake_get([7], {"README.md": "# P\n\n## Roadmap\n\n- [#7 Do it](u)\n"}))
        summary = [m for _, s, c, m in rep.rows if s == "PASS" and c == "issue-recorded"]
        self.assertTrue(summary, "no PASS summary: %r" % (rep.rows,))
        self.assertIn("1 roadmap(s)", summary[0])
        self.assertIn("0 repositories with neither", summary[0])

    def test_a_secret_lets_the_board_half_read(self):
        """With the repository secret set and no poster passed, the check builds
        its own poster and asks the API with that token."""
        os.environ["PATUH_PROJECT_TOKEN"] = "t"
        saved_post = patuh.api_post
        calls = []

        def fake_post(url, payload, token):
            calls.append((url, payload, token))
            return {"data": {"repository": {"issues": {"nodes": []}, "projectsV2": {"nodes": []}}}}

        patuh.api_post = fake_post
        self.addCleanup(setattr, patuh, "api_post", saved_post)
        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "denyut"}], self.RULE, get=self.fake_get([]))
        self.assertEqual(1, len(calls), "the built-in poster is used when none is passed")
        self.assertEqual("t", calls[0][2], "it asks with the project token, not the run token")

    def test_a_fork_is_outside_the_check(self):
        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "f", "fork": True}], self.RULE,
                                   get=lambda url: self.fail("a fork is not read: %s" % url),
                                   fetch=lambda url: self.fail("a fork is not read: %s" % url))
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_an_unreadable_issue_list_fails_closed_without_the_secret(self):
        def get(url):
            raise OSError("rate limited")

        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "denyut"}], self.RULE, get=get)
        fails = [m for _, s, c, m in rep.rows if s == "FAIL" and c == "issue-recorded"]
        self.assertTrue(fails, "no FAIL row for an unread issue list: %r" % (rep.rows,))
        self.assertIn("rate limited", " ".join(fails))

    def test_a_board_whose_items_cannot_be_read_fails_closed(self):
        os.environ["PATUH_PROJECT_TOKEN"] = "t"

        def post(query, variables):
            if "id" in variables:
                raise RuntimeError("HTTP 502")
            return {"data": {"repository": {
                "issues": {"nodes": [], "pageInfo": {"hasNextPage": False}},
                "projectsV2": {"nodes": [{"id": "P", "title": "Board",
                                          "fields": {"nodes": [{"name": "Status"}]}}]}}}}

        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "bendang"}], self.RULE, post=post,
                                   get=self.fake_get([]))
        fails = [m for _, s, c, m in rep.rows if s == "FAIL" and c == "issue-recorded"]
        self.assertTrue(fails)
        self.assertIn("could not be read", " ".join(fails))

    def test_an_item_with_a_status_and_an_age_is_reported(self):
        os.environ["PATUH_PROJECT_TOKEN"] = "t"

        def post(query, variables):
            if "id" in variables:
                return {"data": {"node": {"items": {"nodes": [
                    {"content": {"__typename": "Issue", "number": 7},
                     "fieldValues": {"nodes": [{"field": {"name": "Priority"}, "name": "High"},
                                               {"field": {"name": "Status"}, "name": "Idea"}]},
                     "updatedAt": "2026-12-20T00:00:00+00:00"}],
                    "pageInfo": {"hasNextPage": False}}}}}
            return {"data": {"repository": {
                "issues": {"nodes": [{"number": 7}], "pageInfo": {"hasNextPage": False}},
                "projectsV2": {"nodes": [{"id": "P", "title": "Board",
                                          "fields": {"nodes": [{"name": "Status"}]}}]}}}}

        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "bendang"}], self.RULE, post=post,
                                   get=self.fake_get([]))
        info = [m for _, s, c, m in rep.rows if c == "issue-age"]
        self.assertTrue(info, "no issue-age row: %r" % (rep.rows,))
        self.assertIn("#7", info[0])
        self.assertIn("Idea", info[0])

    def test_a_truncated_issue_list_on_the_board_path_is_a_skip(self):
        os.environ["PATUH_PROJECT_TOKEN"] = "t"

        def post(query, variables):
            if "id" in variables:
                return {"data": {"node": {"items": {"nodes": [], "pageInfo": {"hasNextPage": False}}}}}
            return {"data": {"repository": {
                "issues": {"nodes": [{"number": 7}], "pageInfo": {"hasNextPage": True}},
                "projectsV2": {"nodes": [{"id": "P", "title": "Board",
                                          "fields": {"nodes": [{"name": "Status"}]}}]}}}}

        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "bendang"}], self.RULE, post=post,
                                   get=self.fake_get([]))
        skips = [m for _, s, c, m in rep.rows if s == "SKIP" and c == "issue-recorded"]
        self.assertTrue(any("more than 100 open issues" in m for m in skips), rep.rows)

    def test_a_truncated_issue_list_on_the_roadmap_path_is_a_skip(self):
        os.environ["PATUH_PROJECT_TOKEN"] = "t"

        def post(query, variables):
            return {"data": {"repository": {
                "issues": {"nodes": [{"number": 7}], "pageInfo": {"hasNextPage": True}},
                "projectsV2": {"nodes": []}}}}

        rep = patuh.Report()
        patuh.check_issue_recorded(
            rep, [{"name": "bendang"}], self.RULE, post=post,
            get=self.fake_get([7], {"README.md": "# P\n\n## Roadmap\n\n- [#7 Do it](u)\n"}))
        skips = [m for _, s, c, m in rep.rows if s == "SKIP" and c == "issue-recorded"]
        self.assertTrue(any("compared with the roadmap" in m for m in skips), rep.rows)

    def test_a_failed_board_read_is_a_fail_with_the_reason(self):
        os.environ["PATUH_PROJECT_TOKEN"] = "t"
        def post(query, variables):
            raise RuntimeError("HTTP 401: Bad credentials")
        rep = patuh.Report()
        patuh.check_issue_recorded(rep, [{"name": "bendang"}], self.RULE, post=post,
                                   get=self.fake_get([]))
        fails = [m for _, s, c, m in rep.rows if s == "FAIL" and c == "issue-recorded"]
        self.assertTrue(fails)
        self.assertIn("Bad credentials", " ".join(fails))


class ConventionsDocTests(unittest.TestCase):
    """Every repository carries the generated conventions section, and it is
    current (Irvan, app chat 2026-12-26 16:46)."""

    RULE = {"owner": "irvan-putra"}

    def setUp(self):
        self.doc = patuh._conventions_doc_module()
        self.block = self.doc.render(patuh.load_json(os.path.join(patuh.REPO_DIR, "conventions.json")))

    def run_check(self, files):
        def get(url):
            for path, body in files.items():
                if url.endswith("/contents/" + path):
                    import base64 as b64
                    return {"encoding": "base64", "content": b64.b64encode(body.encode()).decode()}
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        def fetch(url):
            raise RuntimeError("no network in this test")
        rep = patuh.Report()
        patuh.check_conventions_doc(rep, [{"name": "patuh"}], self.RULE, get=get, fetch=fetch)
        return rep

    def rows(self, rep):
        return [m for _, s, c, m in rep.rows if c == "conventions-doc"]

    def test_a_current_copy_passes(self):
        rep = self.run_check({"CONTRIBUTING.md": "# Adding a contributor\n\nBody.\n\n" + self.block + "\n"})
        self.assertTrue(any("all 1 repositories carry the current" in m for m in self.rows(rep)))

    def test_a_missing_file_fails(self):
        rep = self.run_check({})
        self.assertTrue(any("no CONTRIBUTING.md" in m for m in self.rows(rep)))

    def test_a_file_without_the_section_fails(self):
        rep = self.run_check({"CONTRIBUTING.md": "# Adding a contributor\n\nBody.\n"})
        self.assertTrue(any("no generated conventions section" in m for m in self.rows(rep)))

    def test_a_stale_copy_fails_and_names_the_first_difference(self):
        stale = self.block.replace("`read:project`", "`read:repo`").replace("Types: `bug`", "Types: `defect`")
        rep = self.run_check({"CONTRIBUTING.md": stale + "\n"})
        messages = " ".join(self.rows(rep))
        self.assertIn("drifted", messages)
        self.assertIn("line", messages)

    def test_a_fork_is_outside_the_check(self):
        rep = patuh.Report()
        patuh.check_conventions_doc(rep, [{"name": "f", "fork": True}], self.RULE,
                                    get=lambda url: self.fail("a fork is not read: %s" % url),
                                    fetch=lambda url: self.fail("a fork is not read: %s" % url))
        self.assertEqual([], [row for row in rep.rows if row[0] == "f"])

    def test_an_exempt_repository_says_why_it_is_exempt(self):
        rule = dict(self.RULE, exempt={"legacy": "the old style, until it is rewritten"})
        rep = patuh.Report()
        patuh.check_conventions_doc(rep, [{"name": "legacy"}], rule,
                                    get=lambda url: self.fail("an exempt repository is not read"),
                                    fetch=lambda url: self.fail("an exempt repository is not read"))
        self.assertEqual([(row[0], row[1]) for row in rep.rows if row[0] == "legacy"],
                         [("legacy", patuh.INFO)])
        self.assertIn("until it is rewritten", " ".join(self.rows(rep)))

    def test_a_file_nobody_can_serve_is_a_missing_file_not_a_crash(self):
        """_repo_file answers None when both the API and the raw URL refuse the
        file, so the check reports it as missing. There is no separate arm for a
        reader that raises, because the reader does not raise."""
        def refuse(url):
            raise OSError("403")

        rep = patuh.Report()
        patuh.check_conventions_doc(rep, [{"name": "patuh"}], self.RULE,
                                    get=refuse, fetch=refuse)
        self.assertTrue(any("no CONTRIBUTING.md" in m for m in self.rows(rep)),
                        "an unreadable file is reported as missing, not as a crash")

    def test_the_append_keeps_what_was_there(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "CONTRIBUTING.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write("# Adding a contributor\n\nThe old body.\n")
        new, action = self.doc.put(self.block, path)
        self.assertEqual("appended", action)
        self.assertIn("The old body.", new)
        self.assertIn(self.doc.BEGIN, new)


class ApiCacheTests(unittest.TestCase):
    """One read per URL per run: the audit's own token ran out at 09:53 on
    2026-12-26 because several checks asked the same question separately."""

    def setUp(self):
        patuh._API_CACHE.clear()
        self.addCleanup(patuh._API_CACHE.clear)

    def test_a_get_is_read_once(self):
        calls = []
        real = patuh.urllib.request.urlopen
        class Resp:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        def fake(req, timeout=None):
            calls.append(req.full_url)
            return Resp(b'{"ok": 1}')
        patuh.urllib.request.urlopen = fake
        try:
            self.assertEqual({"ok": 1}, patuh.api_get("https://api.github.com/x"))
            self.assertEqual({"ok": 1}, patuh.api_get("https://api.github.com/x"))
        finally:
            patuh.urllib.request.urlopen = real
        self.assertEqual(1, len(calls))

    def test_a_graphql_read_is_read_once_and_a_mutation_never_cached(self):
        calls = []
        real = patuh.urllib.request.urlopen
        class Resp:
            def read(self): return b'{"data": {}}'
            def __enter__(self): return self
            def __exit__(self, *a): return False
        def fake(req, timeout=None):
            calls.append(req.full_url)
            return Resp()
        patuh.urllib.request.urlopen = fake
        try:
            q = {"query": "query { viewer { login } }", "variables": {"a": 1}}
            patuh.api_post("https://api.github.com/graphql", q, "t")
            patuh.api_post("https://api.github.com/graphql", q, "t")
            m = {"query": "mutation { addStar(input: {}) { clientMutationId } }"}
            patuh.api_post("https://api.github.com/graphql", m, "t")
            patuh.api_post("https://api.github.com/graphql", m, "t")
        finally:
            patuh.urllib.request.urlopen = real
        self.assertEqual(3, len(calls), "two reads once each, two mutations never cached")


class RateLimitTests(unittest.TestCase):
    """A read refused for the run's rate limit is a SKIP, not drift
    (found 2026-12-26 17:00: 540 FAILs, all "403: Forbidden")."""

    def setUp(self):
        patuh.RATE_LIMIT["hit"] = False
        patuh.RATE_LIMIT["detail"] = ""
        self.addCleanup(patuh.RATE_LIMIT.update, {"hit": False, "detail": ""})

    def test_a_403_with_no_requests_left_marks_the_run(self):
        e = urllib.error.HTTPError("u", 403, "Forbidden",
                                   {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1799"}, None)
        self.assertTrue(patuh._note_rate_limit(e))
        self.assertTrue(patuh.RATE_LIMIT["hit"])
        # The window is a time, not the epoch GitHub sends: "it resets at 1700000000" is not a
        # time anybody reads (main, 2026-12-30 21:01).
        self.assertIn("window resets at 1970-01-01T00:29:59Z", patuh.RATE_LIMIT["detail"])

    def test_a_refusal_with_no_window_says_the_window_is_not_named(self):
        e = urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)
        self.assertTrue(patuh._note_rate_limit(e))
        self.assertEqual("API budget spent, and the window is not named", patuh.RATE_LIMIT["detail"])

    def test_the_window_time_is_empty_when_the_epoch_cannot_be_read(self):
        self.assertEqual("", patuh._window_time(None))
        self.assertEqual("", patuh._window_time(""))
        self.assertEqual("", patuh._window_time("not-a-number"))
        self.assertEqual("2026-12-30T14:11:13Z", patuh._window_time("1798639873"))

    def test_a_plain_403_is_not_a_rate_limit(self):
        e = urllib.error.HTTPError("u", 403, "Forbidden",
                                   {"x-ratelimit-remaining": "4999"}, None)
        self.assertFalse(patuh._note_rate_limit(e))
        self.assertFalse(patuh.RATE_LIMIT["hit"])

    def test_a_failed_read_becomes_a_skip_while_limited(self):
        patuh.RATE_LIMIT["hit"] = True
        patuh.RATE_LIMIT["detail"] = "this run's token spent its request limit"
        rep = patuh.Report()
        rep.add("bendang", patuh.FAIL, "push-guard", "CONTRIBUTORS missing or unreadable: HTTP Error 403: Forbidden")
        severity = rep.rows[-1][1]
        self.assertEqual(patuh.SKIP, severity)
        self.assertIn("not measured", rep.rows[-1][3])

    def test_a_real_finding_is_not_downgraded(self):
        patuh.RATE_LIMIT["hit"] = True
        rep = patuh.Report()
        rep.add("bendang", patuh.FAIL, "commit-title", "1 commit carries no issue number")
        self.assertEqual(patuh.FAIL, rep.rows[-1][1])


class BudgetFloorTests(unittest.TestCase):
    """The run stops reading before it spends the budget the deploy needs.

    On 2026-12-27 the report-page run spent the installation's whole hourly budget on the
    audit and configure-pages then answered "API rate limit exceeded for installation", so
    the page could not publish at all. The floor is the guard; a check it stops is a SKIP
    with the reason, never a silent pass.
    """

    def setUp(self):
        patuh.BUDGET.update({"remaining": None, "reset": None, "stopped": 0})
        patuh.BUDGET["floor"] = 300
        patuh.RATE_LIMIT["hit"] = False
        patuh.RATE_LIMIT["detail"] = ""
        patuh._API_CACHE.clear()
        self.addCleanup(patuh.BUDGET.update, {"remaining": None, "stopped": 0})
        self.addCleanup(patuh.RATE_LIMIT.update, {"hit": False, "detail": ""})
        self.addCleanup(patuh._API_CACHE.clear)

    def test_a_read_below_the_floor_is_not_made_and_is_counted(self):
        patuh.BUDGET["remaining"] = 250
        called = []
        real = patuh.urllib.request.urlopen
        patuh.urllib.request.urlopen = lambda *a, **k: called.append(1)
        try:
            with self.assertRaises(urllib.error.HTTPError):
                patuh.api_get("https://api.github.com/repos/irvan-putra/patuh/commits")
        finally:
            patuh.urllib.request.urlopen = real
        self.assertEqual([], called, "no request left the machine")
        self.assertEqual(1, patuh.BUDGET["stopped"])
        self.assertTrue(patuh.RATE_LIMIT["hit"])
        self.assertIn("API budget spent", patuh.RATE_LIMIT["detail"])

    def test_the_window_is_remembered_from_a_response_and_named_at_the_floor(self):
        class Resp:
            headers = {"x-ratelimit-remaining": "5", "x-ratelimit-reset": "1798639873"}
            def read(self): return b'{"ok": 1}'
            def __enter__(self): return self
            def __exit__(self, *a): return False
        real = patuh.urllib.request.urlopen
        patuh.urllib.request.urlopen = lambda *a, **k: Resp()
        try:
            patuh.api_get("https://api.github.com/repos/a/b/commits")
        finally:
            patuh.urllib.request.urlopen = real
        self.assertEqual("1798639873", patuh.BUDGET["reset"])
        with self.assertRaises(urllib.error.HTTPError):
            patuh.api_get("https://api.github.com/repos/a/b/issues")
        self.assertEqual("API budget spent, window resets at 2026-12-30T14:11:13Z",
                         patuh.RATE_LIMIT["detail"])

    def test_a_read_above_the_floor_is_made(self):
        patuh.BUDGET["remaining"] = 301
        real = patuh.urllib.request.urlopen

        class Resp:
            headers = {"x-ratelimit-remaining": "300"}
            def read(self): return b'{"ok": 1}'
            def __enter__(self): return self
            def __exit__(self, *a): return False
        patuh.urllib.request.urlopen = lambda *a, **k: Resp()
        try:
            self.assertEqual({"ok": 1}, patuh.api_get("https://api.github.com/repos/a/b/commits"))
        finally:
            patuh.urllib.request.urlopen = real
        self.assertEqual(300, patuh.BUDGET["remaining"], "the count comes from the response")
        self.assertEqual(0, patuh.BUDGET["stopped"])

    def test_the_check_that_needed_a_stopped_read_is_a_skip_not_a_pass(self):
        patuh.BUDGET["remaining"] = 10
        rep = patuh.Report()
        try:
            patuh.api_get("https://api.github.com/repos/a/b/commits")
        except urllib.error.HTTPError as e:
            rep.add("a", patuh.FAIL, "commit-identity", "could not read: HTTP Error 403: %s" % e)
        self.assertEqual(patuh.SKIP, rep.rows[-1][1])
        self.assertIn("not measured", rep.rows[-1][3])

    def test_the_run_reports_what_the_floor_stopped(self):
        patuh.BUDGET["stopped"] = 4
        patuh.BUDGET["remaining"] = 12
        rep = patuh.Report()
        if patuh.BUDGET["stopped"]:
            rep.add("(registry)", patuh.SKIP, "budget-floor",
                    "%d read(s) were not made" % patuh.BUDGET["stopped"])
        self.assertEqual(patuh.SKIP, rep.rows[-1][1])
        self.assertIn("4 read(s)", rep.rows[-1][3])


class CrossRunCacheTests(unittest.TestCase):
    """An unchanged repository costs nothing on the next run (Irvan, app chat
    2026-12-26 17:04)."""

    def setUp(self):
        patuh._API_CACHE.clear()
        patuh._FILE_CACHE.clear()
        patuh.REPO_PUSHED.clear()
        self.addCleanup(patuh._API_CACHE.clear)
        self.addCleanup(patuh._FILE_CACHE.clear)
        self.addCleanup(patuh.REPO_PUSHED.clear)
        self.calls = []
        self.real = patuh.urllib.request.urlopen
        calls = self.calls
        class Resp:
            def read(self): return b'{"encoding": "base64", "content": "eA=="}'
            def __enter__(self): return self
            def __exit__(self, *a): return False
        def fake(req, timeout=None):
            calls.append(req.full_url)
            return Resp()
        patuh.urllib.request.urlopen = fake
        self.addCleanup(setattr, patuh.urllib.request, "urlopen", self.real)

    def read(self, repo, path="CONTRIBUTING.md"):
        return patuh.api_get("https://api.github.com/repos/irvan-putra/%s/contents/%s" % (repo, path))

    def test_a_commit_walk_is_cached_on_the_last_push_too(self):
        # The commit walks are what spent the installation's budget on 2026-12-27: every
        # check that reads history re-walked every commit of every project on every run.
        patuh.REPO_PUSHED["patuh"] = "2026-12-27T10:00:00Z"
        url = "https://api.github.com/repos/irvan-putra/patuh/commits?per_page=100"
        patuh.api_get(url)
        patuh._API_CACHE.clear()          # a new run, same push
        patuh.api_get(url)
        self.assertEqual(1, len(self.calls), "the second run read it from the cache")
        patuh.REPO_PUSHED["patuh"] = "2026-12-27T11:00:00Z"
        patuh._API_CACHE.clear()
        patuh.api_get(url)
        self.assertEqual(2, len(self.calls), "a new push reads it again")

    def test_an_unchanged_repository_is_not_read_again(self):
        patuh.REPO_PUSHED["patuh"] = "2026-12-26T10:00:00Z"
        self.read("patuh")
        self.assertEqual(1, len(self.calls))
        patuh._API_CACHE.clear()          # a new run
        self.read("patuh")
        self.assertEqual(1, len(self.calls), "the second run read it again")

    def test_a_new_push_reads_it_again(self):
        patuh.REPO_PUSHED["patuh"] = "2026-12-26T10:00:00Z"
        self.read("patuh")
        patuh._API_CACHE.clear()
        patuh.REPO_PUSHED["patuh"] = "2026-12-26T11:00:00Z"
        self.read("patuh")
        self.assertEqual(2, len(self.calls))

    def test_a_repository_with_no_known_push_is_always_read(self):
        self.read("patuh")
        patuh._API_CACHE.clear()
        self.read("patuh")
        self.assertEqual(2, len(self.calls))

    def test_the_cache_survives_a_save_and_load(self):
        patuh.REPO_PUSHED["patuh"] = "2026-12-26T10:00:00Z"
        self.read("patuh")
        doc = {}
        patuh.save_file_cache(doc)
        self.assertIn("repo_reads", doc)
        patuh._FILE_CACHE.clear()
        patuh._API_CACHE.clear()
        patuh.load_file_cache(doc)
        self.read("patuh")
        self.assertEqual(1, len(self.calls), "the reloaded cache did not answer the read")

    def test_a_cache_file_that_is_not_a_document_is_left_alone(self):
        """The cache file is whatever a previous run or a hand edit left behind:
        a value that is not a dict has nowhere to hold the reads, so it is not
        written into and nothing raises."""
        patuh._FILE_CACHE[("https://api.github.com/x", None)] = b"body"
        patuh.save_file_cache(None)
        patuh.save_file_cache(["not", "a", "dict"])
        self.assertIn(("https://api.github.com/x", None), patuh._FILE_CACHE,
                      "a save into a non-dict must not disturb the in-memory reads")

    def test_an_issue_read_is_not_cached_across_runs(self):
        patuh.REPO_PUSHED["patuh"] = "2026-12-26T10:00:00Z"
        patuh.api_get("https://api.github.com/repos/irvan-putra/patuh/issues?state=open")
        patuh._API_CACHE.clear()
        patuh.api_get("https://api.github.com/repos/irvan-putra/patuh/issues?state=open")
        self.assertEqual(2, len(self.calls), "an issue list must not be remembered across runs")


class ConventionsLintTests(unittest.TestCase):
    """The generated section passes the markdownlint rules the repositories run
    (Irvan, app chat 2026-12-26 17:55: MD040 on the fence, and check the whole
    section rather than the one line that surfaced)."""

    def setUp(self):
        self.doc = patuh._conventions_doc_module()
        self.block = self.doc.render(patuh.load_json(os.path.join(patuh.REPO_DIR, "conventions.json")))

    def test_no_fence_without_a_language(self):
        for line in self.block.splitlines():
            if line.strip().startswith("```"):
                self.assertRegex(line.strip(), r"^```[a-zA-Z0-9]+$|^```$")
                if line.strip() == "```":
                    # only a closing fence may stand bare: the next opener must carry a word
                    continue
        openers = [l.strip() for l in self.block.splitlines() if l.strip().startswith("```")]
        self.assertEqual(0, len(openers) % 2, "unbalanced fences")
        for opener in openers[0::2]:
            self.assertGreater(len(opener), 3, "a fenced block opens with no language word")

    def test_blank_lines_surround_every_fence(self):
        lines = self.block.splitlines()
        fences = [i for i, l in enumerate(lines) if l.strip().startswith("```")]
        for n, i in enumerate(fences):
            opening = n % 2 == 0
            if opening:
                self.assertTrue(i > 0 and lines[i - 1].strip() == "",
                                "no blank line before the fence at line %d" % (i + 1))
                self.assertTrue(i + 1 < len(lines) and lines[i + 1].strip() != "",
                                "nothing inside the fence at line %d" % (i + 1))
            else:
                self.assertTrue(i + 1 < len(lines) and lines[i + 1].strip() == "",
                                "no blank line after the fence at line %d" % (i + 1))

    def test_headings_step_by_one(self):
        levels = [len(l) - len(l.lstrip("#")) for l in self.block.splitlines() if l.startswith("#")]
        for prev, cur in zip(levels, levels[1:]):
            self.assertLessEqual(cur - prev, 1, "a heading skips a level: %r" % levels)

    def test_no_trailing_spaces_and_no_bare_urls(self):
        for line in self.block.splitlines():
            self.assertEqual(line, line.rstrip(), "trailing space in %r" % line[:40])
            self.assertNotIn("http://", line.replace("](http://", ""),
                             "a bare URL would fail MD034: %r" % line[:60])


class GalleryDocumentTests(unittest.TestCase):
    """load_json_url and gallery_cards: the two shapes the catalog arrives in."""

    def test_a_url_is_fetched_and_parsed(self):
        real = patuh.fetch_bytes
        patuh.fetch_bytes = lambda url: b'{"apps": [{"name": "x"}]}'
        self.addCleanup(setattr, patuh, "fetch_bytes", real)
        self.assertEqual({"apps": [{"name": "x"}]},
                         patuh.load_json_url("https://example.invalid/apps.json"))

    def test_a_document_with_an_apps_list_and_a_bare_list_are_both_read(self):
        self.assertEqual([{"name": "x"}], patuh.gallery_cards({"apps": [{"name": "x"}]}))
        self.assertEqual([{"name": "x"}], patuh.gallery_cards([{"name": "x"}]))


class PublicReadRetryTests(unittest.TestCase):
    """A 5xx on a public read is GitHub being briefly unavailable, not a missing file.

    On 2026-12-27 a build got HTTP 503 on 42 of 89 coverage files and stopped the publish
    because it could not count the set; the same reads succeed a moment later.
    """

    def setUp(self):
        import importlib.util
        path = os.path.join(patuh.REPO_DIR, "tools", "coverage_history.py")
        spec = importlib.util.spec_from_file_location("patuh_coverage_history_retry", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.real = self.mod.urllib.request.urlopen
        self.sleeps = []
        self.real_sleep = self.mod.time.sleep
        self.mod.time.sleep = lambda s: self.sleeps.append(s)
        self.addCleanup(setattr, self.mod.urllib.request, "urlopen", self.real)
        self.addCleanup(setattr, self.mod.time, "sleep", self.real_sleep)

    def run_with(self, codes):
        calls = []
        def fake(req, timeout=None):
            code = codes[min(len(calls), len(codes) - 1)]
            calls.append(code)
            if code == 200:
                class R:
                    def read(self): return b'{"ok": 1}'
                    def __enter__(self): return self
                    def __exit__(self, *a): return False
                return R()
            raise urllib.error.HTTPError(req.full_url, code, "boom", {}, None)
        self.mod.urllib.request.urlopen = fake
        return calls

    def test_a_503_is_retried_and_then_read(self):
        calls = self.run_with([503, 200])
        self.assertEqual('{"ok": 1}', self.mod._read_public("https://x/y"))
        self.assertEqual([503, 200], calls)
        self.assertEqual([2.0], self.sleeps, "one pause before the retry")

    def test_the_pause_doubles_with_each_try(self):
        calls = self.run_with([503, 502, 200])
        self.assertEqual('{"ok": 1}', self.mod._read_public("https://x/y"))
        self.assertEqual([503, 502, 200], calls)
        self.assertEqual([2.0, 4.0], self.sleeps)

    def test_a_404_is_not_retried(self):
        calls = self.run_with([404, 200])
        with self.assertRaises(urllib.error.HTTPError):
            self.mod._read_public("https://x/y")
        self.assertEqual([404], calls)

    def test_a_5xx_that_never_clears_is_raised_after_the_attempts(self):
        calls = self.run_with([503])
        with self.assertRaises(urllib.error.HTTPError):
            self.mod._read_public("https://x/y", attempts=3)
        self.assertEqual([503, 503, 503], calls)

    def test_a_spent_budget_waits_once_for_the_window_and_then_reads(self):
        # 403 with nothing left in the window: the whole build is refused, not this file, so
        # the wait is the window's and the read is tried again after it.
        reset = int(time.time()) + 30
        calls = []
        def fake(req, timeout=None):
            calls.append(1)
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {
                    "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)}, None)
            class R:
                def read(self): return b'{"ok": 1}'
                def __enter__(self): return self
                def __exit__(self, *a): return False
            return R()
        self.mod.urllib.request.urlopen = fake
        self.assertEqual('{"ok": 1}', self.mod._read_public("https://x/y"))
        self.assertEqual(2, len(calls))
        self.assertEqual(1, len(self.sleeps))
        self.assertAlmostEqual(30.0, self.sleeps[0], delta=2.0)

    def test_a_spent_budget_that_resets_too_far_off_says_so_instead_of_waiting(self):
        reset = int(time.time()) + 3600
        def fake(req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {
                "x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)}, None)
        self.mod.urllib.request.urlopen = fake
        with self.assertRaises(self.mod.RateLimited):
            self.mod._read_public("https://x/y")
        self.assertEqual([], self.sleeps, "it does not sit on the runner for an hour")

    def test_the_waiting_stops_at_the_build_budget(self):
        self.mod.urllib.request.urlopen = lambda req, timeout=None: (_ for _ in ()).throw(
            urllib.error.HTTPError(req.full_url, 503, "down", {}, None))
        self.mod.RETRY_BUDGET = 5.0
        with self.assertRaises(self.mod.RetryBudgetSpent):
            for _ in range(10):
                self.mod._read_public("https://x/y")
        self.assertLessEqual(sum(self.sleeps), 5.0, "the budget is what it says it is")

    def test_a_spent_budget_on_the_contents_fallback_is_not_an_unread_file(self):
        # raw answered 404, so the file is absent; the contents fallback then hits a spent budget.
        # That is not a repository that could not be read, and on 2026-12-27 it stopped a build
        # with 22 repositories named for the budget instead of for their files.
        real = self.mod._read_raw
        def raw(owner, name, path):
            raise urllib.error.HTTPError("https://raw", 404, "not found", {}, None)
        self.mod._read_raw = raw
        self.addCleanup(setattr, self.mod, "_read_raw", real)
        def get(url, token=None):
            raise self.mod.RateLimited("%s: GitHub's hourly budget is spent" % url)
        history = {"started": "2026-12-26", "points": [], "no_gate": []}
        added, unread, no_gate = self.mod.collect(history, get=get, repos=[{"name": "no-gate-here"}])
        self.assertEqual([], unread, "the budget is not a file that could not be read")
        self.assertEqual(["no-gate-here"], no_gate, "and the repository is counted, gateless")

    def test_the_aggregate_keeps_an_answer_for_a_private_repository(self):
        # He wants the private repositories on the page, marked rather than hidden, so the aggregate
        # keeps every registered repository's answer (Irvan, 2026-12-27 21:42, "it is okay to have
        # them in"). The registry's public flag is a label for the render, not a filter here.
        import sys as _sys
        _sys.path.insert(0, "tools")
        import aggregate_coverage as _agg
        merged = _agg.merge(
            {"gated": {"kemas": True, "satpam": True},
             "gate_unread": ["kemas"],
             "has_tests": {"satpam": True},
             "points": []},
            {}, "2026-12-27T00:00:00Z")
        self.assertEqual({"kemas": True, "satpam": True}, merged["gated"])
        self.assertEqual({"satpam": True}, merged["has_tests"])

    def test_a_collect_that_runs_out_of_budget_names_the_file_and_stops(self):
        self.mod.RETRY_BUDGET = 5.0
        self.mod.urllib.request.urlopen = lambda req, timeout=None: (_ for _ in ()).throw(
            urllib.error.HTTPError(req.full_url, 503, "down", {}, None))
        history = {"started": "2026-12-26", "points": [], "no_gate": []}
        repos = [{"name": n} for n in ("bayang", "kemas", "saku", "tuju")]
        added, unread, _ = self.mod.collect(history, repos=repos)
        names = [n for n, _ in unread]
        self.assertIn("bayang", names)
        self.assertIn("the rest of the set", names)
        self.assertNotIn("tuju", names, "the loop stops rather than naming every repository")
        self.assertTrue(any("waited" in why for _, why in unread))


class CoverageHistoryTests(unittest.TestCase):
    """Coverage over time: recorded, not derived; gaps stay gaps; no gate is
    named rather than drawn at zero (Irvan, app chat 2026-12-26 18:44)."""

    def setUp(self):
        import importlib.util
        path = os.path.join(patuh.REPO_DIR, "tools", "coverage_history.py")
        spec = importlib.util.spec_from_file_location("patuh_coverage_history", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        # The invariants check, loaded the same way so a test drives the real module rather than
        # a copy of its rules (28 December 2026 16:48).
        ipath = os.path.join(patuh.REPO_DIR, "tools", "data_invariants.py")
        ispec = importlib.util.spec_from_file_location("patuh_data_invariants", ipath)
        self.invariants = importlib.util.module_from_spec(ispec)
        ispec.loader.exec_module(self.invariants)
        # The baseline comparison, loaded the same way: the scheduled run's own rule.
        dpath = os.path.join(patuh.REPO_DIR, "tools", "findings_delta.py")
        dspec = importlib.util.spec_from_file_location("patuh_findings_delta", dpath)
        self.delta = importlib.util.module_from_spec(dspec)
        dspec.loader.exec_module(self.delta)
        # The probe's answers are the only source of gate state now, so the fixture carries them
        # the way collect() records them: every repository answered, gated or not
        # (Irvan, 2026-12-27 14:05).
        self.history = {"started": "2026-12-26", "points": [],
                        "gated": {name: True for name in self.mod.GATES}}

    # A red scheduled run used to be visible only in the Actions tab, and a run that died before
    # the audit left no mark anywhere (Irvan, app chat 2026-12-28 09:35). The page says when the
    # last one started and how it ended.
    def test_the_page_names_the_last_scheduled_check(self):
        run = {"id": 50760597012, "created_at": "2026-12-21T08:30:05Z", "conclusion": "failure",
               "html_url": "https://github.com/irvan-putra/patuh/actions/runs/50760597012"}
        line = self.mod.scheduled_line(run)
        self.assertIn("weekly consistency check, last run on its own schedule", line)
        self.assertIn("come from each repository's own runs", line,
                      "the line says what it is, so it cannot be read as the page's own age")
        self.assertIn("failure", line, "how it ended is the point of the line")
        self.assertIn("21 Dec 2026", line, "when it started, in the timezone he reads the page in")
        self.assertIn("run 50760597012", line)
        self.assertIn("50760597012", line)
        self.assertEqual("", self.mod.scheduled_line({}), "nothing read, nothing said")
        self.assertEqual("", self.mod.scheduled_line(None))
        unlinked = self.mod.scheduled_line({"id": 1, "created_at": "2026-12-21T08:30:05Z",
                                            "conclusion": "success"})
        self.assertNotIn("<a ", unlinked, "no link invented for a run that carried none")
        self.assertIn("success", unlinked)

    def test_a_page_built_without_a_scheduled_run_says_nothing_about_one(self):
        self.history["points"] = [self.point()]
        quiet = self.mod.render(self.history, generated_at="2026-12-28T02:00:00Z")
        self.assertNotIn("weekly consistency check", quiet)
        loud = self.mod.render(self.history, generated_at="2026-12-28T02:00:00Z",
                               scheduled={"id": 7, "created_at": "2026-12-21T08:30:05Z",
                                          "conclusion": "failure"})
        self.assertIn("weekly consistency check", loud)

    def test_a_refused_run_is_unmeasured_rather_than_a_set_of_new_findings(self):
        """A refused run did not measure the estate, so it cannot be compared to a baseline.

        On 2026-12-30 a refused read still printed as a count and the delta compared it as if
        it were the estate (main, 2026-12-30 20:15).
        """
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        report = os.path.join(d, "report.json")
        with open(report, "w", encoding="utf-8") as f:
            json.dump([
                {"project": "(registry)", "severity": "WARN", "check": "rate-limit",
                 "message": "not measured: API budget spent, window resets at 2026-12-30T14:11:13Z, "
                            "so every row that says a read was refused is a SKIP"},
                {"project": "semat", "severity": "FAIL", "check": "commit-title",
                 "message": "4 commits carry no issue number"},
            ], f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.delta.main(["--report", report, "--baseline", os.path.join(d, "b.json")])
        text = out.getvalue()
        self.assertEqual(2, code, "a run that could not read does not pass")
        self.assertIn("not measured: API budget spent, window resets at 2026-12-30T14:11:13Z", text)
        self.assertIn("no comparison was made", text)
        self.assertNotIn("NEW", text, "a refused run reports no new finding")

    def test_a_refused_run_does_not_write_a_baseline(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        report = os.path.join(d, "report.json")
        with open(report, "w", encoding="utf-8") as f:
            json.dump([{"project": "(registry)", "severity": "SKIP", "check": "budget-floor",
                        "message": "not measured: API budget spent, window resets at 2026-12-30T14:11:13Z"}], f)
        baseline = os.path.join(d, "b.json")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.delta.main(["--report", report, "--baseline", baseline,
                                    "--write-baseline"])
        self.assertEqual(2, code)
        self.assertIn("cannot write a baseline", out.getvalue())
        self.assertFalse(os.path.exists(baseline), "a partial set is never recorded as the known set")

    def test_the_fallback_listing_names_the_set_it_judged(self):
        """56 repositories against the estate's 95, and a count nobody could check (patuh #37)."""
        def refuse(url, token=None):
            raise OSError("a test reached the network")
        real = self.mod._read_public
        self.mod._read_public = refuse
        self.addCleanup(setattr, self.mod, "_read_public", real)
        history = {"started": "2026-12-26", "points": [], "no_gate": ["bayang", "kemas"]}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.mod.collect(history)
        text = out.getvalue()
        self.assertIn("the set came from report.json and the registry", text)
        self.assertIn("judged this set, not the owner listing", text)
        self.assertIn("bayang", text)
        self.assertIn("kemas", text)

    def point(self, repo="kemas", run_id=1, when="2026-12-26T11:00:00Z", lines=99.5):
        return {"repo": repo, "run_id": run_id, "run_at": when,
                "statements": lines, "branches": lines, "functions": lines, "lines": lines}

    def test_appending_the_same_run_twice_adds_one_point(self):
        self.assertTrue(self.mod.append(self.history, self.point()))
        self.assertFalse(self.mod.append(self.history, self.point()))
        self.assertEqual(1, len(self.history["points"]))

    def test_a_different_run_of_the_same_repo_is_a_new_point(self):
        self.mod.append(self.history, self.point(run_id=1))
        self.assertTrue(self.mod.append(self.history, self.point(run_id=2, when="2026-12-26T12:00:00Z")))

    def test_jacoco_counters_are_read(self):
        xml = ('<report><counter type="INSTRUCTION" missed="1" covered="99"/>'
               '<counter type="BRANCH" missed="1" covered="1"/>'
               '<counter type="METHOD" missed="0" covered="4"/>'
               '<counter type="LINE" missed="1" covered="3"/></report>')
        got = self.mod.parse_jacoco(xml)
        self.assertEqual(99.0, got["statements"])
        self.assertEqual(50.0, got["branches"])
        self.assertEqual(100.0, got["functions"])
        self.assertEqual(75.0, got["lines"])

    def test_long_repository_names_have_copy_safe_break_opportunities(self):
        self.history["gated"] = {"hackathonmerdeka.id": True,
                                 "irvan-putra.github.io": True}
        page = self.mod.render(self.history)
        self.assertIn('href="https://github.com/irvan-putra/hackathonmerdeka.id">'
                      'hackathon<wbr>merdeka.id</a>', page)
        self.assertIn('href="https://github.com/irvan-putra/irvan-putra.github.io">'
                      'irvan-putra.<wbr>github.io</a>', page)

    def test_lcov_totals_are_read(self):
        got = self.mod.parse_lcov("LF:10\nLH:9\nBRF:4\nBRH:2\nFNF:5\nFNH:5\n")
        self.assertEqual(90.0, got["lines"])
        self.assertEqual(50.0, got["branches"])
        self.assertEqual(100.0, got["functions"])

    def test_a_repository_with_no_gate_is_not_drawn_at_zero(self):
        # Irvan, app chat 2026-12-27 00:07: the sentence naming them goes. The fact stays in
        # the file; the page neither draws them nor names them.
        self.history["no_gate"] = ["tumpuk"]
        page = self.mod.render(self.history)
        self.assertNotIn(">tumpuk<", page, "a repository with no gate must not be a row")
        self.assertNotIn("tumpuk", page, "and it is not named in a note either")

    def test_the_page_reserves_the_size_the_chart_draws(self):
        # The chart got taller on 2026-12-27 (Irvan, app chat 09:30) and the page carried its
        # own copy of the old number, so the box was reserved at the old height until the
        # picture loaded. The image's size comes from the chart itself.
        import importlib.util
        path = os.path.join(patuh.REPO_DIR, "tools", "coverage_bubbles.py")
        spec = importlib.util.spec_from_file_location("patuh_bubbles_size", path)
        chart = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(chart)
        page = self.mod.render(self.history)
        self.assertIn('width="%d" height="%d"' % (chart.W, chart.H), page)
        self.assertGreater(chart.H, 452, "the chart is taller than it was before 2026-12-27")

    def test_a_gap_breaks_the_line(self):
        pts = [self.point(run_id=1, when="2026-12-26T00:00:00Z"),
               self.point(run_id=2, when="2026-12-26T06:00:00Z"),
               self.point(run_id=3, when="2026-12-30T06:00:00Z"),
               self.point(run_id=4, when="2026-12-30T12:00:00Z")]
        svg = self.mod._sparkline(pts)
        self.assertEqual(2, svg.count("<polyline"), "a four-day gap must break the line")

    def test_a_repository_the_audit_missed_keeps_its_row(self):
        # Irvan, 2026-12-27 14:34: an audit that did not list a repository must not shrink the
        # page, so the set to probe is the fresh list plus what the history already answered.
        self.history["gated"] = {"kemas": True, "tumpuk": False}
        self.mod.collect(self.history, get=self.gate_get({}), repos=[{"name": "kemas"}],
                         check_gates=True)
        self.assertIn("tumpuk", self.history["gated"],
                      "the repository the fresh list missed keeps its answer")
        page = self.mod.render(self.history)
        self.assertIn('href="https://github.com/irvan-putra/tumpuk"', page)

    def test_a_read_that_fails_keeps_the_last_answer_and_says_so(self):
        # An API failure shows the last recorded figure rather than dropping the row, and the row
        # says which it is (Irvan, 2026-12-27 14:34).
        def get(url):
            raise urllib.error.HTTPError(url, 503, "no", {}, None)
        self.history["gated"] = {"kemas": True}
        self.history["points"] = [self.point(repo="kemas", lines=99.0)]
        self.mod.collect(self.history, get=get, repos=[{"name": "kemas"}], check_gates=True)
        self.assertIs(True, self.history["gated"]["kemas"], "the last answer stands")
        self.assertIn("kemas", self.history["gate_stale"])
        page = self.mod.render(self.history)
        start = page.index('href="https://github.com/irvan-putra/kemas"')
        row = page[start:page.index("</tr>", start)]
        self.assertIn("last recorded", row, "the row says the figure is not this run's")
        self.assertIn("99.0%", row, "and still shows the figure")

    def test_the_count_at_the_top_is_against_every_repository_not_only_the_gated_ones(self):
        # Irvan, 2026-12-28 16:27: the denominator is the repository set the page lists, all of
        # them, so a repository with no gate counts in the total rather than dropping out of the
        # sum. That supersedes the 2026-12-27 rule that left an unreadable repository out of the
        # count: the page lists it, so it is in the total, and its row says why it has no figure.
        self.history["gated"] = {"kemas": True, "tuju": True, "tumpuk": False, "kostum": False}
        self.history["gate_unread"] = ["kaca"]
        self.history["points"] = [self.point(repo="kemas", run_id=1, lines=100.0),
                                  self.point(repo="tuju", run_id=1, lines=99.5)]
        page = self.mod.render(self.history)
        self.assertIn("<strong>1 of 5</strong>", page,
                      "every repository the page lists is in the denominator")
        self.assertIn("repositories are at 100% lines", page)
        self.assertIn("2 of the 5 have a coverage gate", page,
                      "how many have a gate at all is its own number, with its own words")

    def test_the_headline_says_when_the_newest_point_was_recorded(self):
        # Irvan, app chat 2026-12-27 00:11: a count that moves says since when. WIB is UTC+7.
        self.history["points"] = [self.point(run_id=1, when="2026-12-26T09:38:00Z"),
                                  self.point(run_id=2, when="2026-12-26T04:00:00Z")]
        page = self.mod.render(self.history)
        self.assertIn("newest point across all repositories recorded 26 Dec 16:38 WIB", page)
        start = page.index('<p class="stamp">')
        self.assertLess(start, page.index('class="table-scroll"'),
                        "the stamp sits with the headline, not at the foot of the page")

    def test_the_page_says_how_many_checks_were_not_judged(self):
        # A run that stopped reading at its budget floor judged fewer checks; the page says
        # how many rather than looking clean (Irvan, 2026-12-27).
        page = self.mod.render(self.history, judged={"SKIP": 3, "REVIEW": 0, "PASS": 60, "total": 93})
        self.assertIn("3 of 93 checks were not judged", page)
        clean = self.mod.render(self.history, judged={"SKIP": 0, "REVIEW": 0, "PASS": 93, "total": 93})
        self.assertNotIn("were not judged", clean)

    def test_the_page_says_when_it_was_built_in_his_timezone(self):
        # Irvan, 2026-12-27 18:03: the page carries the time it was updated, at the top right,
        # as a date and a time in WIB. Not a relative phrase, not a bare date, not UTC.
        page = self.mod.render(self.history, generated_at="2026-12-27 11:05 UTC")
        self.assertIn("updated 27 Dec 2026 18:05 WIB", page)
        self.assertIn("Built 27 Dec 2026 18:05 WIB", page,
                      "the footnote reads the same instant in the same form")
        self.assertLess(page.index("updated 27 Dec 2026 18:05 WIB"),
                        page.index('class="table-scroll"'),
                        "the build time sits at the top, not at the foot of the page")
        self.assertNotIn("UTC", page, "one timezone on the page, and it is his")

    def test_a_page_with_no_points_carries_no_stamp(self):
        self.assertNotIn('class="stamp"', self.mod.render(self.history))

    def test_the_page_ages_the_collection_and_stamps_the_newest_point(self):
        """Two readings, and they must not be confused (main, 29 December 2026).

        The reader's question is whether the page is current, which is when the aggregate last
        collected, not how old the freshest point is: the points arrive on each repository's own
        daily run, so a newest-point age would read "waiting" nearly always. So the age is on the
        collection line and the newest point keeps its own absolute stamp with no age. Red is
        kept for the collection going stale, and the wording is computed in the browser from the
        stamp, because a build-time "5 minutes ago" is not a fact once the page is cached
        (Irvan, 2026-12-27 18:03).
        """
        self.history["points"] = [self.point(when="2026-12-27T09:38:00Z")]
        self.history["aggregated_at"] = "2026-12-27T10:30:00Z"
        page = self.mod.render(self.history, generated_at="2026-12-27T11:05:00Z")
        self.assertIn("newest point across all repositories recorded 27 Dec 16:38 WIB", page,
                      "the newest point keeps its own time and carries no age")
        self.assertIn("collected from the repositories 27 Dec 2026 17:30 WIB", page)
        self.assertIn('class="age" data-point="2026-12-27T10:30:00Z" data-limit="90"', page,
                      "the age is measured from the collection, not from the newest point")
        self.assertIn('data-stale="1560"', page,
                      "26 hours: no hourly cron in this account fires hourly, and daily ones are "
                      "honoured about daily, so eight hours was still an ideal (30 December 2026)")
        self.assertIn("the next collection has not run yet", page,
                      "past ninety minutes it says the collection is due, in the ordinary colour")
        self.assertIn("out of date", page,
                      "past twenty-six hours it says the numbers are old: the schedules here "
                      "deliver about daily, not hourly (30 December 2026)")
        with open(os.path.join(patuh.REPO_DIR, "web", "patuh.css"), encoding="utf-8") as f:
            self.assertIn(".age.stale", f.read(),
                          "and the out-of-date form is styled, not only described")

    def test_the_age_of_the_data_is_stated_where_a_reader_sees_it(self):
        """Main, 30 December 2026: not only in a status field.

        "This data is 20 hours old" is a fact a reader can weigh; a red dot at ninety minutes is
        one they learn to dismiss. So the top line says it in words at build time, above the
        bubbles and the table, and the browser line keeps it true once the page is cached.
        """
        self.history["points"] = [self.point(when="2026-12-27T09:38:00Z")]
        self.history["aggregated_at"] = "2026-12-27T10:30:00Z"
        page = self.mod.render(self.history, generated_at="2026-12-28T07:00:00Z")
        self.assertIn("its coverage data is 20.5 hours old", page)
        self.assertLess(page.index("its coverage data is 20.5 hours old"),
                        page.index('class="table-scroll"'),
                        "the age is at the top, not at the foot of the page")

        page = self.mod.render(self.history, generated_at="2026-12-27T11:05:00Z")
        self.assertIn("its coverage data is 35 minutes old", page)

        page = self.mod.render(self.history, generated_at="2026-12-27T10:30:00Z")
        self.assertIn("its coverage data is under a minute old", page)

    def test_a_page_with_no_collection_states_no_age(self):
        self.history["points"] = [self.point(when="2026-12-27T09:38:00Z")]
        page = self.mod.render(self.history, generated_at="2026-12-28T07:00:00Z")
        self.assertNotIn("its coverage data is", page,
                         "no recorded collection, so there is no age to state")

    def test_a_page_with_no_collection_carries_no_age(self):
        self.history["points"] = [self.point(when="2026-12-27T09:38:00Z")]
        page = self.mod.render(self.history, generated_at="2026-12-27T11:05:00Z")
        self.assertNotIn('class="age"', page,
                         "no recorded collection, no age to read against the clock")
        self.assertIn("newest point across all repositories", page)

    def test_the_newest_point_for_the_clock_is_the_latest_one(self):
        points = [self.point(run_id=1, when="2026-12-26T09:38:00Z"),
                  self.point(run_id=2, when="2026-12-27T09:38:00Z")]
        self.assertEqual("2026-12-27T09:38:00Z", self.mod.newest_point_iso(points))
        self.assertEqual("", self.mod.newest_point_iso([]),
                         "no points, no stamp to read the clock against")

    def test_the_page_build_carries_its_own_cron(self):
        """The page build schedules itself, and the cron is daily because hourly is starved here.

        Measured from 22:00 WIB on 28 December to 09:57 the next morning: the aggregate's hourly
        cron fired once in eleven slots, the watchdog once in twenty-four, and the page's own
        daily cron never fired at all, so main cut them to one on 29 December and the page rode
        discovery's completion. On 30 December that failed in the other direction: discovery's
        :17 arrived 97 minutes late, and between 00:31Z and 13:40Z it did not arrive at all, so
        the newest point reached 363 minutes and the page read out of date for six hours on a
        quiet evening. Main, 30 December 2026: the page build gets a cron of its own, because the
        guard that goes red on old data cannot fire without a build.

        Hourly was tried the same evening and never fired once - 0 of its runs were schedule
        events - and the survey of every schedule in the account found no hourly cron here that
        delivers hourly, so the cron is daily at 20:53 UTC (03:53 WIB), after the audit's run and
        before the morning, on its own minute rather than a shared one (Irvan, 30 December 2026:
        "bring all less daily to daily, spread it around, not same hour"). It matches the
        26-hour red line the page was given. The other two keep no cron of their own: the
        aggregate is dispatched, and the watchdog is a hand dispatch.
        """
        import yaml
        def triggers(name):
            with open(os.path.join(patuh.REPO_DIR, ".github", "workflows", name),
                      encoding="utf-8") as f:
                doc = yaml.safe_load(f)
            return doc.get("on") or doc.get(True) or {}
        for name in ("aggregate-coverage.yml", "keep-coverage-fresh.yml"):
            self.assertNotIn("schedule", triggers(name),
                             "%s must not carry a cron: it is dispatched, not scheduled" % name)
            self.assertIn("workflow_dispatch", triggers(name),
                          "%s keeps a hand dispatch for on-demand freshness" % name)
        page_cron = triggers("pages.yml").get("schedule")
        self.assertEqual([{"cron": "53 20 * * *"}], page_cron,
                         "the page build fires daily at 20:53 UTC, after the audit and before the "
                         "morning: hourly was starved here and never fired once")
        self.assertIn("workflow_dispatch", triggers("pages.yml"),
                      "the page keeps a hand dispatch too")
        self.assertIn("schedule", triggers("discover.yml"),
                      "discovery's cron is the other one that fires, and the page rides its completion")
        self.assertIn("workflow_run", triggers("aggregate-coverage.yml"),
                      "the path the page depends on is discovery's completion")

    def test_the_page_refresh_rides_discovery_because_its_own_cron_never_fires(self):
        """Measured on 30 December 2026: the page's own cron has produced no run at all.

        The cron landed at 112c155 (06:40:59Z, "37 * * * *"). Six slots came due - 07:37, 08:37,
        09:37, 10:37, 11:37, 12:37Z - and the workflow's run list (id 428599242) held no schedule
        event at all, every run being push or workflow_run, while discovery's :17 cron fired at
        07:54:43Z. The schedule block is on the default branch, the workflow state is active,
        nothing excludes the trigger and the YAML parses, so the page's freshness is carried by
        discovery's scheduled run instead, and the page's own cron stays only to see whether GitHub
        ever honours it.
        """
        import yaml
        with open(os.path.join(patuh.REPO_DIR, ".github", "workflows", "discover.yml"),
                  encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        jobs = doc.get("jobs") or {}
        carriers = [name for name, job in jobs.items()
                    if "gh workflow run pages.yml" in json.dumps(job)]
        self.assertEqual(["refresh-page"], carriers,
                         "discovery carries the page refresh, and exactly one job does")
        job = jobs["refresh-page"]
        self.assertEqual("discover", job.get("needs"))
        self.assertIn("github.event_name == 'schedule'", job.get("if") or "",
                      "a hand dispatch of discovery is not a page refresh")
        self.assertIn("always()", job.get("if") or "",
                      "a red discovery must not take the page's freshness with it")
        self.assertEqual("write", (job.get("permissions") or {}).get("actions"),
                         "dispatching a workflow needs actions: write on the run's own token")

    def test_the_gate_probe_rides_the_run_that_already_happens(self):
        """The probe had a cron of its own, and that cron never fired (main, 29 December 2026).

        Its answers - gate_probe_on and gate_unasked, which put the gate-answers stamp and the
        not-yet-checked row on the page - are written only by a probe pass, so with the cron
        silent the page could not show them at all. It now rides the aggregate run that discovery's
        completion already starts; a cron for it would be the same scheduler that keeps missing.
        """
        import yaml
        with open(os.path.join(patuh.REPO_DIR, ".github", "workflows", "aggregate-coverage.yml"),
                  encoding="utf-8") as f:
            doc = yaml.safe_load(f)
        steps = doc["jobs"]["aggregate"]["steps"]
        probe = [st for st in steps if "PROBE" in (st.get("env") or {})]
        self.assertEqual(1, len(probe), "one step decides whether this run probes")
        value = str(probe[0]["env"]["PROBE"])
        self.assertIn("workflow_run", value,
                      "the probe rides discovery's completion, the run that already happens")
        self.assertNotIn("github.event.schedule", value,
                         "no probe on a cron slot: that scheduler is the unreliable part")
        body = str(probe[0].get("run") or "")
        self.assertIn("--check-gates", body, "the probe is what writes the gate answers")

    def test_a_render_without_a_collect_says_it_is_not_the_builds_numbers(self):
        # Found 2026-12-27 00:10: a local render said 23 at 100 where the served page said 27,
        # because the build collects first. A render now says which one it is.
        import contextlib, io, json as _json, os as _os, tempfile
        path = _os.path.join(tempfile.mkdtemp(), "h.json")
        with open(path, "w", encoding="utf-8") as f:
            _json.dump({"started": "2026-12-26",
                        "points": [self.point(run_id=1, when="2026-12-26T09:38:00Z")]}, f)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.mod.main(["--history", path, "--render", path + ".html"])
        self.assertIn("not the build's numbers", err.getvalue())
        self.assertIn("26 Dec 16:38 WIB", err.getvalue())
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.mod.main(["--history", path, "--render", path + ".html", "--collected"])
        self.assertNotIn("not the build's numbers", err.getvalue())
        self.assertIn("newest point 26 Dec 16:38 WIB", out.getvalue())

    def test_the_page_carries_no_history_paragraph(self):
        # Irvan, app chat 2026-12-27 00:07: the paragraph goes in full, and so does the code
        # that built it. The date stays in the file, not on the page.
        page = self.mod.render(self.history)
        self.assertNotIn("The history starts on <strong>", page)
        self.assertNotIn("The history starts on <strong>",
                         open("tools/coverage_history.py").read())

    # Each repository writes its own file in its own run; the collector only
    # reads them (Irvan, app chat 2026-12-26 18:52).
    def fake_get(self, files):
        self.raw_files({})  # no config file carries a threshold here
        def get(url):
            if "git/trees/main" in url:
                return json.dumps({"tree": []})  # no workflow, so no gate
            for name, value in files.items():
                if url.endswith("/%s/contents/coverage-history.json" % name):
                    if isinstance(value, Exception):
                        raise value
                    return json.dumps(value)
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return get

    def test_a_repository_whose_file_is_missing_is_named_not_skipped(self):
        get = self.fake_get({"kemas": {"points": [self.point()]}})
        added, unread, no_gate = self.mod.collect(
            self.history, get=get, repos=[{"name": "kemas"}, {"name": "tumpuk"}])
        self.assertEqual(1, added)
        self.assertEqual(["tumpuk"], no_gate, "a missing file is still named to the caller")
        self.assertNotIn("no_gate", self.history,
                         "the recorded fallback list is gone from the data (Irvan, 2026-12-27 13:5x)")

    def test_the_collector_does_not_read_its_own_merged_file(self):
        # patuh's own coverage-history.json holds every repository's points; reading it as
        # one repository's record attributed all of them to patuh (found 2026-12-26).
        doc = {"points": [{"run_id": 1, "run_at": "2026-12-26T11:00:00Z", "lines": 100.0}]}
        get = self.fake_get({"patuh": doc, "kemas": doc})
        added, unread, no_gate = self.mod.collect(
            self.history, get=get, repos=[{"name": "patuh"}, {"name": "kemas"}])
        self.assertEqual(["kemas"], [p["repo"] for p in self.history["points"]])
        self.assertNotIn("patuh", no_gate, "it is not a repository with no gate either")

    def test_the_baseline_tells_a_new_finding_from_a_known_one(self):
        # main, 2026-12-30 07:36: a red that means "the same 475 things as yesterday" trains
        # everyone to ignore the page, so the scheduled run fails only on what is not known.
        known = [{"project": "kemas", "check": "coverage", "message": "the old one",
                  "severity": "FAIL"}]
        base = {"taken": "2026-12-30", "findings": [{"project": "kemas", "check": "coverage"}]}
        new, gone = self.delta.compare(self.delta.failures(known), base)
        self.assertEqual([], new)
        self.assertEqual([], gone)
        new, gone = self.delta.compare(
            self.delta.failures(known + [{"project": "petak", "check": "ai-declaration",
                                          "message": "missing", "severity": "FAIL"}]),
            base)
        self.assertEqual([("petak", "ai-declaration")], new)
        new, gone = self.delta.compare([], base)
        self.assertEqual([], new)
        self.assertEqual([("kemas", "coverage")], gone)

    def test_a_recurring_finding_with_new_counts_is_not_new(self):
        # The message carries counts ("18 of 87 commits carry no issue number"), so keying a
        # finding on its message made every recurring one new as soon as a commit landed: the
        # first real run reported 478 against 474 as if all of them were fresh (run 52741808678).
        base = {"taken": "2026-12-30",
                "findings": [{"project": "ambang", "check": "commit-title"}]}
        today = [{"project": "ambang", "check": "commit-title",
                  "message": "18 of 87 commits carry no issue number", "severity": "FAIL"}]
        self.assertEqual(([], []), self.delta.compare(self.delta.failures(today), base))

    def test_a_message_with_a_separator_stays_one_finding(self):
        # The first version joined project, check and message into one string, and a message
        # containing " | " then split into two findings (found 2026-12-30 07:38).
        rows = [{"project": "a", "check": "b", "message": "x | y", "severity": "FAIL"}]
        self.assertEqual([("a", "b")], self.delta.failures(rows),
                         "a finding is its project and check, whatever its message says")

    def test_only_a_fail_is_a_finding(self):
        rows = [{"project": "a", "check": "b", "message": "m", "severity": "WARN"},
                {"project": "a", "check": "b", "message": "n", "severity": "FAIL"}]
        self.assertEqual([("a", "b")], self.delta.failures(rows))

    def test_the_collected_point_carries_what_the_gate_excluded(self):
        # bendang, 30 December 2026 02:01: the collect step rebuilt each point from a fixed list
        # of keys, so a repository's excluded count was dropped between its own history and
        # this one, and the page could not show a judged figure beside the raw one.
        doc = {"points": [{"run_id": 8, "run_at": "2026-12-29T13:50:30Z",
                           "statements": 100.0, "branches": 99.94,
                           "functions": 100.0, "lines": 100.0,
                           "excluded": 10,
                           "excluded_list": "tools/unreachable_ranges.json"}]}
        get = self.fake_get({"kemas": doc})
        self.mod.collect(self.history, get=get, repos=[{"name": "kemas"}])
        point = self.history["points"][0]
        self.assertEqual(10, point["excluded"])
        self.assertEqual("tools/unreachable_ranges.json", point["excluded_list"])

    def test_a_repositorys_point_reaches_the_aggregate_whole(self):
        """A round trip, so the next field a point grows fails here rather than on the page.

        A fixed key list in collect() has eaten a field twice: bendang's excluded count
        (2026-12-30), and bidik's slices (2027-01-01). The point a repository writes is the point
        the aggregate keeps; collect() adds only the two fields that say where it came from. The
        invented key at the end is the point of the test: it stands for whatever a point grows
        next, and it has to travel without anybody remembering to add it here.
        """
        written = {"run_id": 53150566383, "run_at": "2027-01-01T14:40:12Z",
                   "statements": 100.0, "branches": 100.0, "functions": 100.0, "lines": 100.0,
                   "lines_covered": 5148, "lines_total": 5148,
                   "slices": [{"slice": "jvm", "scope": "jvm", "lines": 100.0,
                               "counts": {"lines": [5148, 5148]}}],
                   "excluded": 3, "excluded_list": "tools/unreachable_ranges.json",
                   "a_field_a_point_grows_later": {"kept": True}}
        get = self.fake_get({"kemas": {"points": [written]}})
        self.mod.collect(self.history, get=get, repos=[{"name": "kemas"}])
        self.assertEqual(dict(written, repo="kemas", source="repo"), self.history["points"][0])

    def test_a_slice_point_that_arrived_through_collect_is_not_the_rows_figure(self):
        """The collector and the renderer agree, on the point bidik's own history carries.

        bidik's row read 100.0% on the page built 1 January 2027 23:34 because collect() dropped
        the slice before the renderer saw it, not because the renderer chose the wrong point.
        """
        doc = {"points": [{"run_id": "2", "run_at": "2027-01-01T14:40:12Z",
                           "statements": 100.0, "branches": 100.0, "functions": 100.0,
                           "lines": 100.0, "lines_total": 5148,
                           "slices": [{"slice": "jvm", "scope": "jvm", "lines": 100.0,
                                       "counts": {"lines": [5148, 5148]}}]}]}
        get = self.fake_get({"bidik": doc})
        self.mod.collect(self.history, get=get, repos=[{"name": "bidik"}])
        row = self.row_for(self.mod.render(self.history))
        self.assertIn("no whole-repository point yet", row)
        self.assertNotIn("100.0%", row, "the JVM half is not the repository's figure")

    def test_a_repository_that_writes_its_own_file_is_read(self):
        doc = {"points": [{"run_id": 7, "run_at": "2026-12-26T12:00:00Z",
                           "statements": 100.0, "branches": 100.0,
                           "functions": 100.0, "lines": 100.0}]}
        get = self.fake_get({"kemas": doc})
        self.mod.collect(self.history, get=get, repos=[{"name": "kemas"}])
        self.assertEqual(1, len(self.history["points"]))
        self.assertEqual("repo", self.history["points"][0]["source"])
        self.assertEqual(100.0, self.history["points"][0]["lines"])

    def test_reading_the_same_files_twice_adds_one_point(self):
        doc = {"points": [{"run_id": 7, "run_at": "2026-12-26T12:00:00Z", "lines": 99.0}]}
        get = self.fake_get({"kemas": doc})
        self.mod.collect(self.history, get=get, repos=[{"name": "kemas"}])
        self.assertEqual(0, self.mod.collect(self.history, get=get, repos=[{"name": "kemas"}])[0])
        self.assertEqual(1, len(self.history["points"]))

    def test_a_repository_that_could_not_be_read_stops_the_build(self):
        # A build that cannot read a repository must not publish a page that quietly counts it
        # as absent: the previous page stays served (Irvan, app chat 2026-12-26 22:24).
        get = self.fake_get({"kemas": urllib.error.HTTPError("u", 500, "Server Error", {}, None)})
        added, unread, no_gate = self.mod.collect(self.history, get=get, repos=[{"name": "kemas"}])
        self.assertEqual([], no_gate, "a failed read is not the same as having no gate")
        self.assertEqual(["kemas (HTTP 500)"], self.history["unread"])
        self.assertNotIn("Could not be read", self.mod.render(self.history),
                         "the unread list belongs in the log, not on the page")
        # and the command itself fails, so the deploy step never runs
        import io, contextlib, tempfile, os as _os
        path = _os.path.join(tempfile.mkdtemp(), "h.json")
        real_read_public, real_raw = self.mod._read_public, self.mod._read_raw
        self.mod._read_public = lambda url, token=None: (
            json.dumps([{"name": "kemas"}]) if "repos?" in url
            else (_ for _ in ()).throw(urllib.error.HTTPError(url, 500, "no", {}, None)))
        self.mod._read_raw = lambda owner, name, p: (_ for _ in ()).throw(
            urllib.error.HTTPError(p, 500, "no", {}, None))
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = self.mod.main(["--history", path, "--collect"])
        finally:
            self.mod._read_public, self.mod._read_raw = real_read_public, real_raw
        self.assertEqual(1, code, "an incomplete read fails the build")
        self.assertIn("cannot count the set", out.getvalue())

    def test_an_empty_scan_does_not_clear_the_no_gate_list(self):
        self.history["no_gate"] = ["tumpuk"]
        self.mod.collect(self.history, get=self.fake_get({}), repos=[])
        self.assertEqual(["tumpuk"], self.history["no_gate"],
                         "a scan that read no repository must not empty the list")

    def test_a_repository_whose_head_has_not_moved_is_not_read_again(self):
        # Irvan, app chat 2026-12-26 23:32: we do not cache enough. The coverage file is cached
        # on each repository's last push, so an unchanged head costs no read at all.
        self.raw_files({})
        reads = []
        real = self.mod._read_raw
        def counting(owner, name, path):
            reads.append((name, path))
            return real(owner, name, path)
        self.mod._read_raw = counting
        self.addCleanup(setattr, self.mod, "_read_raw", real)
        listing = json.dumps([{"name": "kemas", "pushed_at": "2026-12-26T10:00:00Z"},
                              {"name": "tumpuk", "pushed_at": "2026-12-26T10:00:00Z"}])
        real_public = self.mod._read_public
        def public(url, token=None):
            if "/users/" in url and "repos?" in url:
                return listing
            raise urllib.error.HTTPError(url, 404, "no", {}, None)
        self.mod._read_public = public
        self.addCleanup(setattr, self.mod, "_read_public", real_public)
        def get(url):
            raise urllib.error.HTTPError(url, 404, "no", {}, None)
        self.mod.collect(self.history, get=get)
        first = len(reads)
        self.assertGreater(first, 0, "the first run reads")
        reads.clear()
        self.mod.collect(self.history, get=get)
        self.assertEqual([], reads, "an unchanged head is not read again")

    def test_a_refused_repository_list_still_checks_what_the_file_already_knows(self):
        # The listing is one read; a 403 on it stopped a whole deploy on
        # 2026-12-26 19:50, so it now falls back to the repositories on file.
        def get(url):
            if "git/trees/main" in url:
                return json.dumps({"tree": []})
            if "users/irvan-putra/repos" in url:
                raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        self.raw_files({})
        self.history["no_gate"] = ["tumpuk"]
        added, unread, no_gate = self.mod.collect(self.history, get=get)
        self.assertEqual(["tumpuk"], no_gate, "the known repository is still checked and kept")
        # A refused listing no longer stops the build: the audit has already written which
        # projects it looked at, so the set comes from there (Irvan, 2026-12-26 23:28).
        self.assertEqual([], self.history["unread"],
                         "the fallback means no failed read to report")

    def raw_files(self, files):
        """Install a fake raw reader: path -> text, None for absent."""
        real = self.mod._read_raw
        self.mod._read_raw = lambda owner, name, path: files.get(path)
        self.addCleanup(setattr, self.mod, "_read_raw", real)

    def gate_get(self, workflows):
        """A read that answers the file tree, with the files themselves from raw."""
        self.raw_files({".github/workflows/" + n: body for n, body in workflows.items()})
        return self.tree_get([".github/workflows/" + n for n in workflows])

    def tree_get(self, paths):
        def get(url):
            if "git/trees/main" in url:
                return json.dumps({"tree": [{"path": p, "type": "blob"} for p in paths]})
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return get

    def test_a_threshold_in_a_config_file_is_a_gate(self):
        # dinding, kenong, fantasi, cetakan, singkap and sahut keep it in .c8rc.json
        # (found 2026-12-26 19:51: the workflow-only probe missed fourteen repositories).
        self.raw_files({".github/workflows/deploy.yml": "steps:\n  - run: echo hi\n",
                        ".c8rc.json": json.dumps({"check-coverage": True, "lines": 100})})
        get = self.tree_get([".github/workflows/deploy.yml", ".c8rc.json"])
        self.assertTrue(self.mod.has_gate(get, "irvan-putra", "dinding"))

    def test_a_package_json_script_is_a_gate(self):
        self.raw_files({"package.json": json.dumps(
            {"scripts": {"test": "c8 --check-coverage --lines 100 node --test"}})})
        get = self.tree_get(["package.json"])
        self.assertTrue(self.mod.has_gate(get, "irvan-putra", "daya"))

    def test_every_workflow_file_is_read_not_just_the_first_few(self):
        files = {"a%d.yml" % i: "steps:\n  - run: echo hi\n" for i in range(10)}
        files["z-gate.yml"] = "steps:\n  - name: coverage gate\n    run: python3 tools/coverage-ratchet.py\n"
        self.raw_files({".github/workflows/" + n: body for n, body in files.items()})
        get = self.tree_get([".github/workflows/" + n for n in files])
        self.assertTrue(self.mod.has_gate(get, "irvan-putra", "late"),
                        "a gate in the eleventh file still counts")

    def test_a_repository_with_nothing_enforcing_a_threshold_is_gateless(self):
        self.raw_files({".github/workflows/deploy.yml": "steps:\n  - run: echo hi\n",
                        "package.json": json.dumps({"scripts": {"test": "node --test"}})})
        get = self.tree_get([".github/workflows/deploy.yml", "package.json"])
        self.assertFalse(self.mod.has_gate(get, "irvan-putra", "tumpuk"))

    def test_a_gate_under_a_step_working_directory_is_found(self):
        # nada, sambung, sanggup, semestanya, tagih and tampung keep the app under android/ and
        # say so in the step, not in the path (found 2026-12-27: the probe read all six as
        # ungated while each has a Coverage gate step running coverage-gate.py).
        self.raw_files({
            ".github/workflows/coverage.yml":
                "jobs:\n  coverage:\n    steps:\n"
                "      - name: Coverage gate\n        working-directory: android\n"
                "        run: python3 tools/coverage-gate.py\n",
            "android/tools/coverage-gate.py":
                "import sys\nif short:\n    print('not covered')\n    sys.exit(1)\n",
        })
        get = self.tree_get([".github/workflows/coverage.yml", "android/tools/coverage-gate.py"])
        self.assertTrue(self.mod.has_gate(get, "irvan-putra", "nada"),
                        "the gate is where the step says it runs, not where the path starts")

    def test_a_gate_under_a_job_default_working_directory_is_found(self):
        self.raw_files({
            ".github/workflows/coverage.yml":
                "jobs:\n  coverage:\n    defaults:\n      run:\n"
                "        working-directory: android\n    steps:\n"
                "      - run: python3 tools/coverage-gate.py\n",
            "android/tools/coverage-gate.py":
                "import sys\nif short:\n    print('not covered')\n    sys.exit(1)\n",
        })
        get = self.tree_get([".github/workflows/coverage.yml", "android/tools/coverage-gate.py"])
        self.assertTrue(self.mod.has_gate(get, "irvan-putra", "sambung"),
                        "a defaults.run working-directory counts for the steps under it")

    def test_a_working_directory_does_not_invent_a_gate(self):
        self.raw_files({
            ".github/workflows/coverage.yml":
                "jobs:\n  coverage:\n    steps:\n      - working-directory: android\n"
                "        run: python3 tools/coverage-gate.py\n",
            "android/tools/coverage-gate.py": "print('coverage report written')\n",
        })
        get = self.tree_get([".github/workflows/coverage.yml", "android/tools/coverage-gate.py"])
        self.assertFalse(self.mod.has_gate(get, "irvan-putra", "tumpuk"),
                         "a file found through the working-directory is still read for an exit")

    def test_an_unreadable_workflow_does_not_hide_the_gate_in_another(self):
        files = {
            ".github/workflows/coverage.yml":
                "jobs:\n  coverage:\n    steps:\n      - working-directory: android\n"
                "        run: python3 tools/coverage-gate.py\n",
            "android/tools/coverage-gate.py":
                "import sys\nif short:\n    print('not covered')\n    sys.exit(1)\n",
        }
        real = self.mod._read_raw

        def reader(owner, name, path):
            if path.endswith("broken.yml"):
                raise OSError("the read failed")
            return files.get(path)

        self.mod._read_raw = reader
        self.addCleanup(setattr, self.mod, "_read_raw", real)
        get = self.tree_get([".github/workflows/coverage.yml",
                             ".github/workflows/broken.yml",
                             "android/tools/coverage-gate.py"])
        self.assertTrue(self.mod.has_gate(get, "irvan-putra", "tagih"),
                        "one unread file is not an answer about the others")

    def test_a_gate_answer_is_cached_and_re_probed_after_a_week(self):
        cache = {}
        calls = []
        self.raw_files({})
        def get(url):
            calls.append(url)
            if "git/trees/main" in url:
                return json.dumps({"tree": []})
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        self.assertFalse(self.mod.gate_of(get, "irvan-putra", "tumpuk", cache))
        first = len(calls)
        self.mod.gate_of(get, "irvan-putra", "tumpuk", cache)
        self.assertEqual(first, len(calls), "a fresh answer is not probed again")
        cache["tumpuk"]["on"] = "2020-01-01"
        self.mod.gate_of(get, "irvan-putra", "tumpuk", cache)
        self.assertGreater(len(calls), first, "a week-old answer is probed again")

    def test_a_repository_with_a_gate_and_no_point_is_named_as_waiting_not_gateless(self):
        # bidik's gate lives in its unit-check workflow, not in a coverage.yml
        # (found 2026-12-26 19:44: the page called six gated repositories gateless).
        get = self.gate_get({"unit-check.yml": "steps:\n  - name: JVM coverage gate\n    run: x\n"})
        added, unread, no_gate = self.mod.collect(self.history, get=get, repos=[{"name": "bidik"}])
        self.assertEqual([], no_gate, "it has a gate, so it must not be called gateless")
        self.assertEqual(["bidik"], self.history["pending"])
        page = self.mod.render(self.history)
        self.assertNotIn("Gated and no point recorded yet", page)
        self.assertIn('href="https://github.com/irvan-putra/bidik"', page,
                      "it keeps its row")
        self.assertIn("no point recorded", page, "and the row says why it has no line")

    def test_a_private_repository_is_collected_and_listed_with_no_mark(self):
        # A private repository is his like the rest, so it is collected and listed with no mark
        # saying it is private (Irvan, app chat 2026-12-27 21:43: "no need to make it private").
        real = self.mod._read_public
        def listing(url, token=None):
            if "/users/" in url and "repos?" in url:
                return json.dumps([{"name": "satpam", "private": True, "fork": True},
                                   {"name": "tumpuk", "private": False, "fork": False}])
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        self.mod._read_public = listing
        self.addCleanup(setattr, self.mod, "_read_public", real)
        self.raw_files({})
        added, unread, no_gate = self.mod.collect(self.history)
        self.assertIn("tumpuk", no_gate)
        self.assertIn("satpam", no_gate)
        page = self.mod.render(self.history)
        self.assertIn("satpam", page)
        self.assertNotIn("private", page.lower())

    def test_a_repository_with_no_coverage_workflow_at_all_is_named_as_having_no_gate(self):
        get = self.gate_get({"deploy.yml": "steps:\n  - run: echo hi\n"})
        added, unread, no_gate = self.mod.collect(self.history, get=get, repos=[{"name": "tumpuk"}])
        self.assertEqual(["tumpuk"], no_gate)
        self.assertEqual([], self.history["pending"])

    def test_a_repository_with_no_workflows_at_all_is_named_as_having_no_gate(self):
        get = self.gate_get({})
        added, unread, no_gate = self.mod.collect(self.history, get=get, repos=[{"name": "tumpuk"}])
        self.assertEqual(["tumpuk"], no_gate)

    def test_a_repository_whose_gate_cannot_be_read_is_not_guessed_at(self):
        # The gate list decides the count; the probe is the check. When the probe cannot read
        # a repository it says so instead of guessing, and the page records no disagreement.
        def get(url):
            raise urllib.error.HTTPError(url, 403, "no", {}, None)
        self.assertIsNone(self.mod.has_gate(get, "irvan-putra", "tumpuk"))
        added, unread, no_gate = self.mod.collect(self.history, get=get, repos=[{"name": "tumpuk"}],
                                                  check_gates=True)
        self.assertNotIn("gate_disagreements", self.history,
                         "the disagreement record went with the recorded list")
        self.assertIn("tumpuk", self.history["gate_unread"],
                      "an unread repository is named as unread")
        self.assertNotIn("tumpuk", self.history["gated"],
                         "and gets no answer, because there was none to give")

    def test_a_gated_repository_with_no_file_yet_is_named_as_pending(self):
        # tuju is gated (tools/check.sh) and has written no point.
        self.history["points"] = [dict(self.point(repo="kemas"), artifact="coverage-report")]
        added, unread, no_gate = self.mod.collect(
            self.history, get=self.fake_get({}), repos=[{"name": "tuju"}])
        self.assertEqual([], no_gate, "it has a gate, so it is not named as having none")
        page = self.mod.render(self.history)
        self.assertIn('href="https://github.com/irvan-putra/tuju"', page,
                      "the gated repository with no point keeps its row")
        self.assertNotIn("Gated and no point recorded yet", page)

    # One line per repository (Irvan, app chat 2026-12-26 19:40: the aggregate is not
    # useful, he expects multiple lines in one chart).
    def counted(self, repo, run_id, when, lines, covered, total):
        return {"repo": repo, "run_id": run_id, "run_at": when, "lines": lines,
                "lines_covered": covered, "lines_total": total}

    def brick(self, status="passing", color="#2C974B"):
        return {"status": status, "color": color}

    def spark_points(self, *values, gap_after=None):
        out = []
        for i, v in enumerate(values):
            day = 26 + (4 if gap_after is not None and i > gap_after else 0)
            out.append({"repo": "kemas", "run_id": i, "run_at": "2026-12-%02dT09:00:00Z" % day,
                        "lines": v})
        return out

    def test_a_sparkline_has_no_axes_and_marks_its_last_point(self):
        svg = self.mod._sparkline(self.spark_points(99.0, 99.5, 100.0))
        self.assertIn("<polyline", svg)
        self.assertIn('r="2.4"', svg, "the last point is marked")
        for word in ("axis", "grid", "tick"):
            self.assertNotIn('class="%s' % word, svg, "a sparkline carries no %s" % word)

    def test_a_gap_in_the_record_breaks_the_sparkline(self):
        svg = self.mod._sparkline(self.spark_points(99.0, 99.5, 100.0, gap_after=1))
        self.assertEqual(1, svg.count("<polyline"), "the line stops at the gap")
        self.assertEqual(2, svg.count("<circle"),
                         "the point after the gap is a dot, not joined to the line")

    def test_a_single_point_draws_a_dot(self):
        svg = self.mod._sparkline(self.spark_points(99.5))
        self.assertNotIn("<polyline", svg)
        self.assertIn("<circle", svg)

    # The gate list is the count and the probe is the check (Irvan, 2026-12-26 21:26: the
    # probe counted 25, the inventory 45, the page drew 30 points for one set).
    def test_the_gate_list_holds_the_inventory_of_fifty_five(self):
        # Forty four until 28 December 2026, when every repository's gate was read one by one:
        # eleven were gated and missing from this list - ajuk, ambang, denting, endus, munyuk,
        # naung, pangkas, patuh, sumo, tangkai and wanda. Before that, sapi left on 28 December:
        # it is ajuk's old name, GitHub answers it with a redirect to ajuk, and a gate entry
        # under a name nothing answers to put a second, private-looking row on the page.
        self.assertEqual(55, len(self.mod.GATES))
        self.assertTrue(all(self.mod.GATES.values()), "every entry names its mechanism")
        self.assertEqual(55, len(set(self.mod.GATES)))
        self.assertNotIn("sapi", self.mod.GATES)
        for name in ("ajuk", "ambang", "denting", "endus", "munyuk", "naung", "pangkas",
                     "patuh", "sumo", "tangkai", "wanda"):
            self.assertIn(name, self.mod.GATES, "read as gated on 2026-12-28")

    def test_the_inventory_names_every_repository_that_ratchets(self):
        """Seven ratchet, not one: pantau, kemas, onda, saku, bayang, sahut and bidik. The list
        said "bidik" alone until 1 January 2027, so the page understated the rollout by six."""
        ratcheting = sorted(name for name, mechanism in self.mod.GATES.items()
                            if mechanism == "ratchet")
        self.assertEqual(["bayang", "bidik", "kemas", "onda", "pantau", "sahut", "saku"],
                         ratcheting)

    def test_a_repository_the_probe_gated_is_not_gateless_when_the_list_misses_it(self):
        # The hand list is the count, and it has been incomplete for a day at a time: ambang
        # gained its gate on 2026-12-28 and the list did not name it. The probe's own answer
        # counts too, so a repository is never called gateless while the record says it is gated.
        self.assertTrue(self.mod.is_gated({}, "ambang"))
        self.assertTrue(self.mod.is_gated({"gated": {"denting": True}}, "denting"))
        self.assertFalse(self.mod.is_gated({"gated": {"tumpuk": False}}, "tumpuk"))

    def test_a_repository_whose_head_has_not_moved_keeps_the_label_it_had(self):
        # Seven gated repositories - denting, naung, pangkas, patuh, sumo, tangkai and wanda -
        # were listed as having no gate on 2026-12-28: their heads had not moved since the last
        # read, none is named in the hand list, and the skip branch wrote them into the no-gate
        # list as if the pass had proved something. It has no evidence either way, so the label
        # the last read decided stays, and a gated one is not called gateless.
        self.history["coverage_reads"] = {"denting": {"pushed_at": "2026-12-28T10:00:00Z"},
                                          "tumpuk": {"pushed_at": "2026-12-28T10:00:00Z"}}
        self.history["gated"] = {"denting": True}
        self.history["no_gate"] = ["denting", "tumpuk"]
        get = self.fake_get({})
        added, unread, no_gate = self.mod.collect(
            self.history, get=get,
            repos=[{"name": "denting", "pushed_at": "2026-12-28T10:00:00Z"},
                   {"name": "tumpuk", "pushed_at": "2026-12-28T10:00:00Z"}])
        self.assertEqual(["tumpuk"], no_gate,
                         "the gated one is not called gateless, and the other keeps its label")
        self.assertEqual(0, added)

    def test_a_pending_entry_says_why_there_is_no_point(self):
        # Irvan, app chat 2026-12-26 22:49: a red gate records nothing, and the page says so
        # rather than leaving him to ask. One short clause beside each name.
        self.history["pending_reasons"] = {
            "bendang": {"reason": "gate red", "figure": "87.4%"},
            "jin": {"reason": "never run", "detail": "the gate runs on every push to main"},
            "tindak": {"reason": "never run", "detail": "the gate runs only on a manual dispatch"},
            "cetakan": {"reason": "no writer", "detail": "nothing writes a point"},
            "sahut": {"reason": "unknown", "detail": "its last gate run was success"},
        }
        page = self.mod.render(self.history)
        # The clause sits in the row's own cell now that the sentence is gone (Irvan, app chat
        # 2026-12-27 00:07). The row is found by its link and read to its end.
        def row(repo):
            start = page.index('href="https://github.com/irvan-putra/%s"' % repo)
            return page[start:page.index("</tr>", start)]
        self.assertIn("gate red at 87.4%", row("bendang"))
        self.assertIn("never run", row("jin"))
        self.assertIn("never run (dispatch only)", row("tindak"))
        self.assertIn("no writer", row("cetakan"))
        self.assertIn("no point recorded", row("sahut"),
                      "a reason it cannot name is left out, not invented, and the row still says "
                      "it has no line")
        self.assertNotIn("no writer", row("cetakan")[row("cetakan").index("no writer") + 9:],
                         "the reason appears once in the row")

    def test_a_gate_red_at_one_hundred_prints_no_figure(self):
        # A gate red at 100% is red for another reason, so that number is not what it is red at.
        self.assertIsNone(self.mod._figure_from_log("Total lines 100.00%", "x"))
        self.assertEqual("41.67%", self.mod._figure_from_log("Total lines 41.67%", "x"))

    def test_a_probe_answer_is_what_the_page_shows_and_no_disagreement_sentence_remains(self):
        # The recorded list is gone, so there is nothing left to disagree with: the probe's "no"
        # is the row's answer and the paragraph that compared the two is gone with the list
        # (Irvan, 2026-12-27 13:5x).
        self.history["gated"] = {"kemas": True, "tindak": False}
        page = self.mod.render(self.history)
        self.assertNotIn("The gate probe disagrees with the list", page)
        self.assertNotIn("gate_disagreements", open("tools/coverage_history.py").read())
        start = page.index('href="https://github.com/irvan-putra/tindak"')
        row = page[start:page.index("</tr>", start)]
        self.assertIn("no coverage gate", row)

    def test_tests_without_a_gate_are_named_and_the_plain_list_is_gone(self):
        # Irvan, app chat 2026-12-27 00:07: the "no coverage gate, so no line" block goes. The
        # tests-without-a-gate finding stays, because it answers a different question. Both
        # halves now come from the measurement: which repositories are gated, and which have
        # tests at all.
        self.history["gated"] = {"denting": False, "kemas": True}
        self.history["has_tests"] = {"denting": True, "kemas": True}
        page = self.mod.render(self.history)
        self.assertIn("Tests but no coverage gate, which is a different finding: denting.", page)
        self.assertNotIn("No coverage gate, so no line", page)

    def test_a_repository_with_no_tests_and_no_gate_is_not_named(self):
        # Irvan, 2026-12-27: the finding is about tests nobody measures, so a repository with
        # neither must not be in the sentence.
        self.history["gated"] = {"tumpuk": False}
        self.history["has_tests"] = {"tumpuk": False}
        page = self.mod.render(self.history)
        self.assertNotIn("Tests but no coverage gate", page)

    def test_a_gate_the_probe_could_not_read_says_so(self):
        # Nothing stands in for an answer the probe could not give: the row keeps its place and
        # says unknown (Irvan, 2026-12-27 13:5x, and the page carries no fallback note).
        self.history["gated"] = {"kemas": True}
        self.history["gate_unread"] = ["tindak"]
        page = self.mod.render(self.history)
        start = page.index('href="https://github.com/irvan-putra/tindak"')
        row = page[start:page.index("</tr>", start)]
        self.assertIn("unknown: the probe could not read it", row)
        self.assertNotIn("rather than a measurement", page)

    def test_node_test_coverage_flags_are_a_gate(self):
        # naung, 2026-12-27: the thresholds live in Node's own flags, and no script file is named
        # for the file-reading probe to find.
        self.raw_files({".github/workflows/tests.yml":
                        "jobs:\n  unit:\n    steps:\n      - run: node --test "
                        "--experimental-test-coverage --test-coverage-lines=100 "
                        "--test-coverage-branches=100 --test-coverage-functions=100\n"})
        get = self.tree_get([".github/workflows/tests.yml"])
        self.assertTrue(self.mod.has_gate(get, "irvan-putra", "naung"))

    def test_node_test_coverage_flags_split_over_continued_lines_are_a_gate(self):
        # naung's real shape: the command is a YAML block scalar continued with backslashes, so
        # the flag and the thresholds are on different physical lines.
        self.raw_files({".github/workflows/tests.yml":
                        "jobs:\n  unit:\n    steps:\n      - run: |\n"
                        "          node --test --experimental-test-coverage \\\n"
                        "            --test-coverage-exclude='*.test.cjs' \\\n"
                        "            --test-coverage-lines=100 \\\n"
                        "            --test-coverage-branches=100\n"})
        get = self.tree_get([".github/workflows/tests.yml"])
        self.assertTrue(self.mod.has_gate(get, "irvan-putra", "naung"))

    def test_node_test_coverage_without_a_threshold_is_not_a_gate(self):
        # It measures and fails nothing, so it is not a gate.
        self.raw_files({".github/workflows/tests.yml":
                        "jobs:\n  unit:\n    steps:\n      - run: node --test "
                        "--experimental-test-coverage\n"})
        get = self.tree_get([".github/workflows/tests.yml"])
        self.assertFalse(self.mod.has_gate(get, "irvan-putra", "tumpuk"))

    def test_tests_are_read_from_the_tree(self):
        # A hand-written list of which repositories have tests was wrong within a day, so the
        # answer comes from the paths: a test directory, a spec file, a JUnit-style class.
        self.assertTrue(self.mod.tree_has_tests(["app/src/test/java/A.java"]))
        self.assertTrue(self.mod.tree_has_tests(["tools/v8-coverage.test.cjs"]))
        self.assertTrue(self.mod.tree_has_tests(["pkg/handler_test.py"]))
        self.assertTrue(self.mod.tree_has_tests(["app/src/androidTest/java/MainTest.kt"]))
        self.assertFalse(self.mod.tree_has_tests(["docs/index.html", "README.md"]))

    def test_a_point_with_no_measurable_lines_is_not_drawn_as_zero(self):
        # Irvan, app chat 2026-12-27 00:42: a percentage of nothing is not a measurement. bayang
        # is a real zero (0 of 1714 lines); a point carrying no lines at all must not look the
        # same as it.
        self.history["points"] = [dict(self.point(repo="kemas"), lines=0.0,
                                       lines_total=0, lines_covered=0)]
        page = self.mod.render(self.history)
        self.assertIn("no lines measured", page)
        self.assertNotIn(">0.0%<", page)

    def test_a_point_that_records_exclusions_still_draws_one_number(self):
        # Irvan, 1 January 2027, through main: the page must not carry a per-repository
        # explanation at all - one number per repository per measure, the same shape on every
        # row, and nothing saying how many branches were excluded. Until that day the cell read
        # "100.0% judged; raw 99.94% on branches, 10 excluded by construction" for a point like
        # this one; the excluded count is still recorded, it is just not the page's to explain.
        self.history["points"] = [dict(
            self.point(repo="kemas"), lines=100.0, lines_total=1714, lines_covered=1714,
            branches=99.94, excluded=10,
        )]
        page = self.mod.render(self.history)
        self.assertIn("100.0%", page)
        self.assertNotIn("excluded by construction", page)
        self.assertNotIn("judged; raw", page)

    def test_a_gated_repository_with_no_point_is_named_and_gets_no_line(self):
        self.assertEqual("", self.mod._sparkline([]))
        self.history["points"] = [self.point()]
        page = self.mod.render(self.history)
        self.assertIn("tuju", page, "the gated repository with no point is named")
        self.assertIn("no point recorded", page, "its row says so rather than drawing a line")

    def test_collecting_writes_the_points_down_for_the_render_step(self):
        # The page is rendered from the file in a later step, so a collect that does not save
        # draws the previous build's points (2026-12-26 22:52: fifteen repositories read as
        # having no point when they had written one).
        import io, contextlib, tempfile, os as _os, json as _json
        path = _os.path.join(tempfile.mkdtemp(), "h.json")
        real_read_public, real_raw = self.mod._read_public, self.mod._read_raw
        self.mod._read_public = lambda url, token=None: (
            _json.dumps([{"name": "kemas"}]) if "repos?" in url
            else _json.dumps({"points": [{"run_id": 1, "run_at": "2026-12-26T09:00:00Z",
                                          "lines": 100.0}]}))
        self.mod._read_raw = lambda owner, name, p: _json.dumps(
            {"points": [{"run_id": 1, "run_at": "2026-12-26T09:00:00Z", "lines": 100.0}]})
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = self.mod.main(["--history", path, "--collect"])
        finally:
            self.mod._read_public, self.mod._read_raw = real_read_public, real_raw
        self.assertEqual(0, code)
        saved = _json.load(open(path))
        self.assertEqual(["kemas"], [p["repo"] for p in saved["points"]])

    def test_a_flat_series_draws_where_it_belongs_not_at_the_bottom(self):
        # Irvan, app chat 2026-12-26 22:58: the sparklines all looked flat. A series of 100s
        # was being scaled to its own range and so drawn at the bottom of the row.
        hundred = self.mod._sparkline([{"repo": "a", "run_at": "2026-12-26T09:00:00Z", "lines": 100.0},
                                       {"repo": "a", "run_at": "2026-12-26T10:00:00Z", "lines": 100.0}])
        zero = self.mod._sparkline([{"repo": "a", "run_at": "2026-12-26T09:00:00Z", "lines": 0.0}])
        self.assertIn("2.0,2.0", hundred, "100 sits at the top of its row")
        self.assertIn("34", zero, "0 sits at the baseline of a 36 pixel box")
        self.assertIn("<circle", zero, "one point still gets a mark")

    def test_a_climb_keeps_its_own_range(self):
        climb = self.mod._sparkline([{"repo": "a", "run_at": "2026-12-26T09:00:00Z", "lines": 59.58},
                                     {"repo": "a", "run_at": "2026-12-26T10:00:00Z", "lines": 69.31}])
        self.assertIn("polyline", climb)
        self.assertNotIn("2.0,2.0", climb, "a climb is not flattened to the top")

    def test_a_series_with_one_point_says_there_is_no_animation(self):
        # The condition is the series, not the calendar: a day full of runs still has a trend
        # (Irvan, app chat 2026-12-27 00:01).
        self.history["points"] = [self.point(repo="kemas", run_id=1, lines=100.0)]
        self.assertIn("single picture, not an animation", self.mod.render(self.history))

    def test_a_second_point_on_the_same_day_is_a_trend(self):
        a = self.point(repo="kemas", run_id=1, lines=99.0)
        b = dict(self.point(repo="kemas", run_id=2, lines=100.0), run_at="2026-12-26T10:00:00Z")
        self.history["points"] = [a, b]
        self.assertNotIn("single picture, not an animation", self.mod.render(self.history))

    def test_the_chart_carries_no_caption_paragraph(self):
        # Irvan, app chat 2026-12-27 00:06: the paragraph goes, and so does the code that built
        # it. It is not replaced by a shorter version of itself.
        page = self.mod.render(self.history)
        self.assertNotIn("Uncovered lines up the side", page)
        self.assertNotIn("<figcaption", page)
        self.assertNotIn("figcaption", open("tools/coverage_history.py").read())

    def test_the_page_carries_no_pending_sentence(self):
        # Irvan, app chat 2026-12-27 00:07: the block goes in full, and the code that built it.
        # The condition he set is that cetakan must not disappear with it: its row stays, and
        # its state sits in the row's own cell.
        self.history["pending_reasons"] = {
            "cetakan": {"reason": "no writer", "detail": "nothing writes a point"}}
        page = self.mod.render(self.history)
        self.assertNotIn("Gated and no point recorded yet", page)
        self.assertNotIn("Gated and no point recorded yet",
                         open("tools/coverage_history.py").read())
        start = page.index('href="https://github.com/irvan-putra/cetakan"')
        row = page[start:page.index("</tr>", start)]
        self.assertIn("no writer", row, "and the row says why")
        self.assertNotIn("no point recorded", row,
                         "the row says it once, in the column that carries the state")
        self.assertIn('data-label="Lines over time"></td>', row,
                      "and the sparkline cell is left empty rather than saying nothing twice")

    def test_the_page_carries_no_gateless_sentence(self):
        # Irvan, app chat 2026-12-27 00:07: the block goes in full, and the code that built it.
        # The list stays in the file.
        self.history["no_gate"] = ["tumpuk", "denting"]
        page = self.mod.render(self.history)
        self.assertNotIn("No coverage gate, so no line", page)
        self.assertNotIn("No coverage gate, so no line",
                         open("tools/coverage_history.py").read())
        self.assertEqual(["tumpuk", "denting"], self.history["no_gate"],
                         "the fact stays in the file")

    def test_a_page_with_no_points_draws_no_shape_key(self):
        self.assertNotIn("gate passing", self.mod.render(self.history))

    def test_the_page_credits_the_palette_under_the_chart(self):
        # Irvan, app chat 2026-12-28 10:08: the colours are a published scheme and the page says
        # so, linking the Kaji page that carries the sources and the measurements rather than
        # the scheme's PDF.
        page = self.mod.render(self.history)
        self.assertIn("Colours: <a href=\"https://vanipy.com/kaji/colour-palettes/\">"
                      "Paul Tol's muted qualitative scheme</a>, from Colour Schemes, "
                      "SRON/EPS/TN/09-002, nine of the ten colours", page)
        self.assertLess(page.index('class="bubbles"'), page.index('class="credit"'),
                        "the credit sits under the chart")
        self.assertNotIn("tol-colors", page.lower(), "the Kaji page is the reference, not the PDF")

    def slice_point(self, repo="bidik", run_id="2", when="2027-01-01T14:40:00Z",
                    lines=100.0, lines_total=5148, name="jvm", whole=False):
        entry = {"slice": name, "scope": name, "lines": lines,
                 "counts": {"lines": [lines_total, lines_total]}}
        if whole:
            entry["whole"] = True
        return {"repo": repo, "run_id": run_id, "run_at": when,
                "statements": lines, "branches": lines, "functions": lines, "lines": lines,
                "lines_total": lines_total, "slices": [entry]}

    def whole_point(self, repo="bidik", run_id="1", when="2027-01-01T12:52:00Z",
                    lines=97.58, lines_total=7558):
        return {"repo": repo, "run_id": run_id, "run_at": when,
                "statements": lines, "branches": lines, "functions": lines, "lines": lines,
                "lines_total": lines_total}

    def row_for(self, page, repo="bidik"):
        start = page.index('href="https://github.com/irvan-putra/%s"' % repo)
        return page[start:page.index("</tr>", start)]

    def test_a_slice_point_after_a_whole_point_does_not_become_the_row_figure(self):
        """bidik's JVM half ran after its merged report and the page reported the half.

        The JVM report cannot contain the classes only a device runs, so its 100.0 is measured
        over 5148 of the app's 7558 lines. The row read 100.0% on the page built 1 January 2027
        22:46 while the repository was at 97.58 (main, same day).
        """
        self.history["points"] = [
            self.slice_point(run_id="1", when="2027-01-01T12:52:00Z", name="merged",
                             lines=97.58, lines_total=7558, whole=True),
            self.slice_point(run_id="2", when="2027-01-01T14:40:00Z"),
        ]
        page = self.mod.render(self.history)
        row = self.row_for(page)
        self.assertIn("97.58%", row)
        self.assertNotIn("100.0%", row, "the half that ran last is not the repository's figure")

    def test_a_repository_whose_points_all_measured_a_slice_has_no_figure(self):
        """No whole point is not a number, and it is not the same as no point at all."""
        self.history["points"] = [self.slice_point()]
        page = self.mod.render(self.history)
        row = self.row_for(page)
        self.assertIn("no whole-repository point yet", row)
        self.assertNotIn("100.0%", row, "half the app is not a figure for the repository")
        self.assertNotIn("no point recorded", row, "it did record a point, just not a whole one")

    def test_a_point_that_marks_its_slice_whole_is_the_repository_figure(self):
        """A repository that records its halves says which one covers everything."""
        self.history["points"] = [self.whole_point(run_id="0", when="2027-01-01T09:00:00Z"),
                                  self.slice_point(run_id="1", name="merged", lines=97.58,
                                                   lines_total=7558, whole=True),
                                  self.slice_point(run_id="2", when="2027-01-01T14:40:00Z")]
        page = self.mod.render(self.history)
        row = self.row_for(page)
        self.assertIn("97.58%", row, "the marked slice is the repository's figure")
        self.assertNotIn("100.0%", row)

    def test_a_repository_that_records_slices_does_not_fall_back_to_a_pre_split_point(self):
        """bidik's pre-split points were its JVM half at 74.3, and they carry no slices.

        Falling back to one of those would put a stale figure in the row where the honest answer
        is that no whole-repository point exists yet (1 January 2027).
        """
        old = self.whole_point(run_id="0", when="2027-01-01T06:00:00Z", lines=74.3,
                               lines_total=7558)
        self.history["points"] = [old, self.slice_point(run_id="1")]
        page = self.mod.render(self.history)
        row = self.row_for(page)
        self.assertIn("no whole-repository point yet", row)
        self.assertNotIn("74.3%", row, "a pre-split point is a different measurement")

    def test_a_point_with_no_slices_is_still_the_repository_figure(self):
        """Every repository that recorded before the split writes no slices, and keeps working."""
        self.history["points"] = [self.whole_point(run_id="1", lines=88.0)]
        page = self.mod.render(self.history)
        self.assertIn("88.0%", self.row_for(page))

    def test_every_row_has_a_cell_for_every_column(self):
        # Found 2026-12-27 00:10 on the served page: the rank and the point count shared one
        # cell, so the table promised six columns and drew five. The two columns that carried
        # nothing a reader could use are gone entirely (Irvan, 2026-12-27 19:11), so the table
        # is four columns and every row has four cells.
        self.history["points"] = [self.point(repo="kemas")]
        self.history["ranks"] = {"kemas": 3}
        page = self.mod.render(self.history)
        headers = __import__("re").findall(r'<th scope="col"[^>]*>([^<]+)</th>', page)
        self.assertEqual(["Repository", "Lines over time", "Latest", "Commits"], headers)
        rows = __import__("re").findall(r"<tr role=\"row\"><th scope=\"row\".*?</tr>", page,
                                        __import__("re").S)
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(len(headers), len(__import__("re").findall(r"<t[dh][ >]", row)),
                             row[:80])
        kemas = [r for r in rows if ">kemas<" in r][0]
        self.assertNotIn(">3<", kemas, "the rank stays in the chart, not in the table")

    def test_a_repository_the_probe_never_answered_for_is_listed_as_not_yet_checked(self):
        # kawung was registered at 18:41 and the probe had last answered at 10:17, so it had no row
        # at all and a reader could not tell that from a repository that does not exist
        # (Irvan, 2026-12-27 19:28).
        self.history["gated"] = {"kemas": True}
        self.history["gate_unasked"] = ["kawung"]
        page = self.mod.render(self.history)
        self.assertIn('href="https://github.com/irvan-putra/kawung"', page, "it has a row")
        start = page.index('href="https://github.com/irvan-putra/kawung"')
        row = page[start:page.index("</tr>", start)]
        self.assertIn("not yet checked", row)
        self.assertNotIn("no coverage gate", row, "no answer is not the same as no gate")
        self.assertIn("0 of 2</strong> repositories are at 100% lines.", page,
                      "and it counts in the total: the page lists every repository it knows")

    def test_the_table_is_one_alphabetical_list_of_every_repository(self):
        # The page had the probed repositories alphabetically and then a second block of "not yet
        # checked" rows at the end, so ambang sat at row 90 while Irvan looked for it among the A's
        # (28 December 2026 16:25). The rule he set is the page's, not that day's fix: alphabetical,
        # one list, every repository in it, the state in the Latest column - and a later change may
        # not reintroduce a separate list or move a row out of alphabetical order.
        self.history["gated"] = {"kemas": True, "ayak": True, "bendang": True}
        self.history["gate_unasked"] = ["ambang", "kawung", "sabet"]
        self.history["gate_unread"] = ["zzz-unread"]
        self.history["points"] = [self.point(repo="kemas")]
        page = self.mod.render(self.history)
        rows = __import__("re").findall(r"<tr role=\"row\"><th scope=\"row\".*?</tr>", page,
                                        __import__("re").S)
        names = [__import__("re").search(r"github.com/irvan-putra/([^\"]+)", row).group(1)
                 for row in rows]
        self.assertEqual(sorted(names), names, "every row is in alphabetical order, one list")
        expected = {"kemas", "ayak", "bendang", "ambang", "kawung", "sabet", "zzz-unread"}
        self.assertEqual(expected, set(names), "every repository the page knows has a row")
        self.assertEqual(len(expected), len(names), "one row per repository, no duplicates")
        for repo in ("ambang", "kawung", "sabet"):
            row = [r for r in rows if "github.com/irvan-putra/%s\"" % repo in r][0]
            self.assertIn("not yet checked", row, "its state is in the Latest column, not a block")

    def test_the_denominator_the_row_count_and_the_repositories_agree(self):
        # Irvan, 2026-12-28 16:27: the headline said "27 of 89" while he has 94 public
        # repositories, because 89 was the registry's count and the five newest were missing from
        # it. The denominator must be the set the page lists, so these three numbers agree: the
        # denominator in the sentence, the number of rows, and the repositories the page knows.
        self.history["gated"] = {"ayak": True, "bendang": False, "kemas": True}
        self.history["gate_unasked"] = ["ambang", "sabet"]
        self.history["gate_unread"] = ["kawung"]
        self.history["points"] = [self.point(repo="kemas", lines=100.0)]
        page = self.mod.render(self.history)
        rows = __import__("re").findall(r"<tr role=\"row\"><th scope=\"row\".*?</tr>", page,
                                        __import__("re").S)
        known = {"ayak", "bendang", "kemas", "ambang", "sabet", "kawung"}
        match = __import__("re").search(r"<strong>\d+ of (\d+)</strong> repositories", page)
        self.assertIsNotNone(match, "the headline carries a denominator")
        self.assertEqual(len(known), int(match.group(1)),
                         "the denominator is the repository set the page lists")
        self.assertEqual(len(known), len(rows), "and one row per repository")
        self.assertIn("2 of the 6 have a coverage gate", page,
                      "the gate count is separate and uses its own words")

    def test_a_retried_registration_cannot_leave_a_repository_in_twice(self):
        # The duplicate suguh entry came from a registration whose push lost a race: the retry
        # rebased onto a main that already carried the same repository and pushed both. The
        # retry is idempotent on the repository name now, so the registry test is a second line
        # of defence rather than the only one (28 December 2026 16:38).
        import tempfile
        root = pathlib.Path(__file__).resolve().parent.parent
        sys.path.insert(0, str(root / "tools"))
        import discover
        registry = {"projects": [{"repo": "ajuk"}, {"repo": "suguh"}, {"repo": "suguh"},
                                 {"repo": "kawung"}, {"repo": "suguh"}]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "projects.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(registry, f)
            dropped = discover.dedupe_registry(path)
            kept = json.load(open(path, encoding="utf-8"))["projects"]
        self.assertEqual(["suguh", "suguh"], dropped, "it says which entries it dropped")
        self.assertEqual(["ajuk", "suguh", "kawung"], [e["repo"] for e in kept],
                         "the first entry stays, the later copies go, order is kept")
        self.assertEqual([], discover.dedupe_registry("/dev/null", {"projects": [{"repo": "a"}]}),
                         "a clean registry drops nothing and writes nothing")

    def test_the_registry_lists_no_repository_twice(self):
        # suguh was in projects.json twice, both entries auto-registered by discovery, and the
        # page's headline counted 97 where GitHub has 96 owned repositories (Irvan, 28 December
        # 2026 16:38). A duplicate row changes a number somebody reads, so it is a test.
        root = pathlib.Path(__file__).resolve().parent.parent
        registry = json.loads((root / "projects.json").read_text())["projects"]
        names = [e["repo"] for e in registry]
        self.assertEqual(sorted(names), sorted(set(names)),
                         "every repository is registered once: %s"
                         % [n for n, c in collections.Counter(names).items() if c > 1])

    # Property tests over the registry and the page build, beside the concrete cases rather than
    # instead of them: a concrete test only catches the shape somebody thought of, and the
    # duplicate suguh entry (28 December 2026 16:38) was not that shape. Hypothesis, because this
    # suite is Python and a second toolchain for one file is the heavier path.
    @st.composite
    def registry_docs(draw, allow_duplicates=False, allow_blank=False):
        """A generated registry: names, sometimes repeated, sometimes blank or padded."""
        names = st.sampled_from(["ajuk", "ambang", "sabet", "kawung", "suguh", "kaca", "wujud"])
        count = draw(st.integers(min_value=0, max_value=6))
        entries = []
        for _ in range(count):
            if allow_blank and draw(st.booleans()):
                entries.append({"repo": draw(st.sampled_from(["", " ", None]))})
                continue
            name = draw(names)
            if allow_duplicates and draw(st.booleans()):
                entries.append({"repo": name})
            if draw(st.booleans()):
                name = draw(names).upper() if draw(st.booleans()) else name
            entries.append({"repo": name, "public": draw(st.booleans())})
        return {"projects": entries}

    @given(st.data())
    def test_property_a_registry_the_check_passes_lists_every_repository_once(self, data):
        doc = data.draw(self.registry_docs())
        names = [e.get("repo") for e in doc["projects"]]
        problems = self.invariants.registry_problems(doc)
        if problems:
            self.assertTrue(
                any(n for n in names if not isinstance(n, str) or not n)
                or len(names) != len(set(n for n in names if isinstance(n, str)))
                or any(isinstance(n, str) and n != n.strip() for n in names)
                or len({n.lower() for n in names if isinstance(n, str)}) != len(
                    {n for n in names if isinstance(n, str)}),
                "refused a registry with no fault in it: %r -> %r" % (doc, problems))

    def test_a_gate_list_naming_a_repository_the_registry_lost_is_refused(self):
        # sapi was ajuk's old name: GitHub answers /repos/irvan-putra/sapi with a redirect to
        # ajuk, and the page listed sapi as a separate repository and called it private (28
        # December 2026 16:58). A name left behind by a rename is not a second repository, so the
        # gate lists may only name repositories the registry still has.
        good = {
            "aggregated_at": "2026-12-28T09:22:13Z",
            "points": [{"repo": "daya", "run_id": "1", "run_at": "2026-12-28T08:32:58Z",
                        "lines": 100.0, "lines_covered": 810, "lines_total": 810}],
            "gated": {"daya": True}, "gate_unread": [], "gate_unasked": ["tumpuk"],
        }
        registry = {"daya", "tumpuk"}
        self.assertEqual([], self.invariants.coverage_history_problems(good, registry=registry),
                         "the real shape passes")
        for field in ("gate_unasked", "gate_unread", "gated"):
            doc = json.loads(json.dumps(good))
            if field == "gated":
                doc["gated"]["sapi"] = True
            else:
                doc[field] = doc[field] + ["sapi"]
            problems = self.invariants.coverage_history_problems(doc, registry=registry)
            self.assertTrue(any("sapi" in p and field in p for p in problems),
                            "%s naming an unregistered repository was accepted: %r"
                            % (field, problems))
        doc = json.loads(json.dumps(good))
        doc["gate_unasked"].append("sapi")
        self.assertEqual([], self.invariants.coverage_history_problems(doc),
                         "with no registry to compare against, the check says nothing")

    def test_the_page_carries_no_note_under_the_chart_and_no_shape_key(self):
        # Irvan wants neither the sentence and list about who is not on the chart, nor the three
        # items saying what a bubble, a ring and a pie mean (28 December 2026 17:38). The chart
        # itself and everything else on the page stay as they are.
        history = {"points": [], "bubbles": {"still": "2026-12-28T10:04:16Z",
                                             "not_plotted": {"at_zero": ["ajuk"], "unread": [],
                                                             "unreadable": []}}}
        page = self.mod.render(history)
        self.assertNotIn("Not on the chart", page)
        self.assertNotIn("still image is the last recorded sample", page)
        self.assertNotIn("bubble size", page)
        self.assertNotIn("ring = its gate", page)
        self.assertNotIn("pie = its languages", page)
        self.assertIn("coverage-bubbles.gif", page, "the chart itself stays")
        # The key under the chart goes entirely, swatches and all: "gate passing", "gate failing",
        # "no gate badge", "12k lines", "29.9k lines", "119.8k lines" are what a ring and a
        # bubble's size mean in other words, and Irvan wants the chart to stand on its own
        # (28 December 2026 17:57). No key at all, so nothing asserts its wording.
        with_points = {"points": [{"repo": "daya", "run_id": "1",
                                   "run_at": "2026-12-28T08:32:58Z", "lines": 99.0,
                                   "lines_covered": 99, "lines_total": 100}],
                       "badges": {"daya": {"status": "passing"}}}
        keyed = self.mod.render(with_points)
        for item in ("gate passing", "gate failing", "no gate badge", "12k lines",
                     "29.9k lines", "119.8k lines"):
            self.assertNotIn(item, keyed, "%s must not be drawn" % item)
        self.assertNotIn('<ul class="key">', keyed, "no key list under the chart at all")

    def test_a_gate_list_naming_a_repository_the_registry_lost_is_refused(self):
        # sapi was ajuk's old name: GitHub answers /repos/irvan-putra/sapi with a redirect to
        # ajuk, and the page listed sapi as a separate repository and called it private (28
        # December 2026 16:58). A name left behind by a rename is not a second repository, so the
        # gate lists may only name repositories the registry still has.
        good = {
            "aggregated_at": "2026-12-28T09:22:13Z",
            "points": [{"repo": "daya", "run_id": "1", "run_at": "2026-12-28T08:32:58Z",
                        "lines": 100.0, "lines_covered": 810, "lines_total": 810}],
            "gated": {"daya": True}, "gate_unread": [], "gate_unasked": ["tumpuk"],
        }
        registry = {"daya", "tumpuk"}
        self.assertEqual([], self.invariants.coverage_history_problems(good, registry=registry),
                         "the real shape passes")
        for field in ("gate_unasked", "gate_unread", "gated"):
            doc = json.loads(json.dumps(good))
            if field == "gated":
                doc["gated"]["sapi"] = True
            else:
                doc[field] = doc[field] + ["sapi"]
            problems = self.invariants.coverage_history_problems(doc, registry=registry)
            self.assertTrue(any("sapi" in p and field in p for p in problems),
                            "%s naming an unregistered repository was accepted: %r"
                            % (field, problems))
        doc = json.loads(json.dumps(good))
        doc["gate_unasked"].append("sapi")
        self.assertEqual([], self.invariants.coverage_history_problems(doc),
                         "with no registry to compare against, the check says nothing")

    def test_a_name_the_registry_lost_is_not_a_row_and_a_private_entry_is_one_like_any_other(self):
        # sapi was ajuk's old name: GitHub answers it with a redirect, the registry does not have
        # it, and the page kept a second row for it and called it private (28 December 2026
        # 16:58). The registry is the set now, and a private repository is a row like the rest
        # with nothing on the page saying which is which (Irvan, 17:02).
        registry = [{"repo": "ajuk", "public": True}, {"repo": "cadang", "public": False}]
        history = {"points": [], "gated": {"ajuk": True, "cadang": True, "sapi": True},
                   "gate_unread": [], "gate_unasked": ["sapi"], "unread": []}
        page = self.mod.render(history, registry=registry)
        rows = re.findall(r"github.com/irvan-putra/([^\"]+)", page)
        self.assertIn("ajuk", rows)
        self.assertIn("cadang", rows, "a private repository is a row like any other")
        self.assertNotIn("sapi", rows, "a name the registry lost is not a row")
        self.assertNotIn("private", page.lower(), "and nothing says which are private")
        self.assertIn("<strong>0 of 2</strong> repositories are at 100% lines", page)

    @given(st.data())
    def test_property_the_page_is_a_permutation_of_the_registry_in_alphabetical_order(self, data):
        doc = data.draw(self.registry_docs())
        names = sorted({e["repo"] for e in doc["projects"]
                        if isinstance(e.get("repo"), str) and e.get("repo")})
        # A generated entry is public here because the property is about the row set, and the
        # page no longer distinguishes the two: one count over the registry, private entries in
        # the same table with no label (Irvan, 28 December 2026 17:02).
        registry = [{"repo": n, "public": True} for n in names]
        history = {"points": [], "gated": {n: True for n in names}, "gate_unread": [],
                   "gate_unasked": [], "unread": []}
        page = self.mod.render(history, registry=registry)
        rows = __import__("re").findall(r"<tr role=\"row\"><th scope=\"row\".*?</tr>", page,
                                        __import__("re").S)
        drawn = [__import__("re").search(r"github.com/irvan-putra/([^\"]+)", r).group(1)
                 for r in rows]
        self.assertEqual(names, drawn,
                         "the table is the registry: same set, alphabetical, nothing added")
        match = __import__("re").search(r"<strong>\d+ of (\d+)</strong>", page)
        self.assertIsNotNone(match, "a headline with a denominator")
        self.assertEqual(len(names), int(match.group(1)),
                         "the denominator is the number of rows")

    @given(st.data())
    def test_property_an_entry_that_no_longer_exists_is_refused(self, data):
        doc = data.draw(self.registry_docs())
        names = [e["repo"] for e in doc["projects"] if isinstance(e.get("repo"), str)]
        missing = set(names[:1])
        problems = self.invariants.registry_problems(doc, exists=lambda n: n not in missing)
        if missing:
            self.assertTrue(any("no longer exists" in p for p in problems),
                            "a deleted entry passed: %r -> %r" % (sorted(missing), problems))

    @given(st.data())
    def test_property_a_duplicate_or_a_case_only_difference_is_refused_not_rendered(self, data):
        doc = data.draw(self.registry_docs())
        # The bad cases are put in deliberately as well as drawn at random: a property that only
        # ever sees well-formed input proves nothing (28 December 2026 16:41).
        entries = list(doc["projects"])
        if entries:
            entries.append(dict(entries[0]))            # a duplicate
            entries.append({"repo": entries[0]["repo"].upper()})   # a case-only difference
        entries.append({"repo": " "})                    # a padded blank
        doc = {"projects": entries}
        problems = self.invariants.registry_problems(doc)
        names = [e.get("repo") for e in doc["projects"]]
        faults = (
            [n for n in names if not isinstance(n, str) or not n]
            + [n for n in names if isinstance(n, str) and n != n.strip()]
            + [n for n, c in collections.Counter(names).items() if c > 1]
            + [n for n, c in collections.Counter(
                n.lower() for n in names if isinstance(n, str)).items() if c > 1]
        )
        if faults:
            self.assertTrue(problems, "a faulty registry was accepted: %r" % (doc,))

    @given(st.data())
    def test_property_one_injected_fault_alone_is_enough_to_refuse_the_registry(self, data):
        # One fault at a time, because a registry with three faults is refused for whichever the
        # check happens to test first, and a property like that passes on a technicality: with
        # duplicate detection removed the mixed case above still failed on the blank name
        # (measured 28 December 2026 16:50).
        doc = data.draw(self.registry_docs())
        entries = [dict(e) for e in doc["projects"]
                   if isinstance(e.get("repo"), str) and e.get("repo") and e["repo"] == e["repo"].strip()]
        names = [e["repo"] for e in entries]
        fault = data.draw(st.sampled_from(["duplicate", "case", "blank", "space", "deleted"]))
        if not names:
            return
        if fault == "duplicate":
            entries.append(dict(entries[0]))
        elif fault == "case":
            entries.append({"repo": names[0].upper() if names[0].upper() != names[0]
                            else names[0].lower()})
        elif fault == "blank":
            entries.append({"repo": ""})
        elif fault == "space":
            entries.append({"repo": names[0] + " "})
        else:
            entries.append({"repo": "gone-repository"})
        problems = self.invariants.registry_problems(
            {"projects": entries}, exists=lambda n: n != "gone-repository")
        self.assertTrue(problems, "one %s fault was accepted: %r" % (fault, entries))
        self.assertTrue(any(names[0] in p or "gone-repository" in p or "names no" in p
                            for p in problems),
                        "refused without naming the value that broke it: %r" % (problems,))

    def test_a_coverage_point_outside_its_own_bounds_is_refused(self):
        # Second pass over coverage-history.json (28 December 2026 16:52): the first pass held a
        # point to a name, a run id and a number, and said nothing about the number's range or its
        # date. The page averages these, so one point at 130% or one dated after the aggregate
        # moves a figure nobody reads again.
        good = {
            "aggregated_at": "2026-12-28T09:22:13Z",
            "points": [{"repo": "daya", "run_id": "52257514637", "run_at": "2026-12-28T08:32:58Z",
                        "statements": 100.0, "branches": None, "functions": None, "lines": 100.0,
                        "lines_covered": 810, "lines_total": 810, "source": "repo"}],
            "gated": {}, "gate_unread": [], "gate_unasked": [],
        }
        self.assertEqual([], self.invariants.coverage_history_problems(good), "the real shape passes")
        faults = {
            "a percentage above 100": lambda d: d["points"][0].update({"lines": 130.0}),
            "a negative percentage": lambda d: d["points"][0].update({"statements": -1.0}),
            "more covered lines than total": lambda d: d["points"][0].update(
                {"lines_covered": 900, "lines_total": 810}),
            "a point read after the aggregate": lambda d: d["points"][0].update(
                {"run_at": "2099-01-01T00:00:00Z"}),
            "an unreadable run_at": lambda d: d["points"][0].update({"run_at": "last tuesday"}),
        }
        for label, mutate in faults.items():
            doc = json.loads(json.dumps(good))
            mutate(doc)
            problems = self.invariants.coverage_history_problems(doc)
            self.assertTrue(problems, "%s was accepted" % label)
            self.assertTrue(any("daya" in p for p in problems),
                            "%s was refused without naming the point: %r" % (label, problems))

    def test_ambang_s_twin_house_facts_each_name_a_source_line_and_a_value(self):
        # ambang draws its worked example from numbers copied out of another repository, and the
        # page's whole claim is that they are copied rather than measured: a fact with no source
        # line is a number a reader cannot check (28 December 2026 16:51). One fault at a time,
        # because a file with five faults is refused for whichever the check tests first.
        good = {
            "read": {"repo": "https://github.com/cyharyanto/recipe-for-buildings",
                     "commit": "c58bd6a", "date": "2026-12-28"},
            "facts": {
                "plotWidth": {"value": 12000, "unit": "mm", "what": "two plots side by side",
                              "source": "examples/twin-house/README.md#L3"},
                "wcOnEntranceStorey": {"value": True, "what": "there is a WC on the entry floor",
                                       "source": "examples/twin-house/project.json#L41"},
            },
        }
        self.assertEqual([], self.invariants.twin_house_problems(good), "the real shape passes")
        faults = {
            "a source with no line": lambda d: d["facts"]["plotWidth"].update({"source": "README.md"}),
            "a string value": lambda d: d["facts"]["plotWidth"].update({"value": "12000"}),
            "no unit": lambda d: d["facts"]["plotWidth"].pop("unit"),
            "a yes/no fact with a unit": lambda d: d["facts"]["wcOnEntranceStorey"].update({"unit": "mm"}),
            "no commit read": lambda d: d["read"].pop("commit"),
            "no source": lambda d: d["facts"]["plotWidth"].pop("source"),
        }
        for label, mutate in faults.items():
            doc = json.loads(json.dumps(good))
            mutate(doc)
            problems = self.invariants.twin_house_problems(doc)
            self.assertTrue(problems, "%s was accepted" % label)
            self.assertTrue(any("plotWidth" in p or "wcOnEntranceStorey" in p or "commit" in p
                                for p in problems),
                            "%s was refused without naming the fact: %r" % (label, problems))

    def test_the_deliberate_bad_cases_are_each_refused_with_the_value_named(self):
        cases = {
            "a duplicate": [{"repo": "suguh"}, {"repo": "suguh"}],
            "an empty name": [{"repo": ""}],
            "a trailing space": [{"repo": "suguh "}],
            "a case-only difference": [{"repo": "Suguh"}, {"repo": "suguh"}],
            "a fork and a normal entry": [{"repo": "cacah", "fork": True},
                                          {"repo": "cacah", "fork": False}],
        }
        for label, entries in cases.items():
            problems = self.invariants.registry_problems({"projects": entries})
            self.assertTrue(problems, "%s was accepted" % label)
            self.assertTrue(any("suguh" in p.lower() or "cacah" in p.lower() or "names no" in p
                                for p in problems),
                            "%s was refused without naming the value: %r" % (label, problems))

    def test_a_stale_aggregate_fails_the_page_build_and_names_the_aggregate_job(self):
        # The page renders the aggregate, so an old one is the scheduled job's fault and not the
        # page's (Irvan, 2026-12-27 19:39). Two hours, because the job runs hourly at :23.
        import datetime as _dt
        when = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=5)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        fresh = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertGreater(self.mod.aggregate_age_hours({"aggregated_at": when}), 2)
        self.assertLess(self.mod.aggregate_age_hours({"aggregated_at": fresh}), 2)
        self.assertIsNone(self.mod.aggregate_age_hours({}), "no recorded moment is not fresh")

    def test_the_page_says_when_the_points_were_collected(self):
        self.history["gated"] = {"kemas": True}
        self.history["aggregated_at"] = "2026-12-27T12:39:00Z"
        page = self.mod.render(self.history)
        self.assertIn("collected from the repositories 27 Dec 2026 19:39 WIB", page)

    def test_the_page_says_when_the_gate_answers_were_recorded(self):
        self.history["gated"] = {"kemas": True}
        self.history["gate_probe_on"] = "2026-12-27T02:17:00Z"
        page = self.mod.render(self.history)
        self.assertIn("recorded 27 Dec 2026 09:17 WIB", page)

    def test_each_value_carries_its_column_name_for_the_stacked_view(self):
        # The narrow form labels every value from the cell itself, so a reader on a phone never
        # has to guess which column a figure belongs to (Irvan, 2026-12-27 19:11).
        self.history["points"] = [self.point(repo="kemas")]
        page = self.mod.render(self.history)
        for label in ("Lines over time", "Latest", "Commits (30d)"):
            self.assertIn('data-label="%s"' % label, page)

    def test_the_narrow_layout_stays_a_table_and_gets_denser(self):
        # At 411px the table was 442px inside a 368px scroll box with nothing marking the scroll,
        # so the commits column was invisible. He said no to stacked rows for this page
        # (Irvan, 2026-12-27 19:31), so the table stays a table and loses width instead: smaller
        # type, tighter cells, a short header and a sparkline that takes what is left.
        #
        # The rules moved into the site's one stylesheet on 31 December 2026, when the queue page
        # needed them too (Irvan, 2026-12-20: "let's centralize"): the page links the file, and
        # the test reads the file, because a rule that is not in the file a page links is a rule
        # the page does not have.
        page = self.mod.render(self.history)
        self.assertIn('<link rel="stylesheet" href="patuh.css">', page)
        self.assertNotIn("<style>", page, "the rules live in the shared stylesheet now")
        with open(os.path.join(patuh.REPO_DIR, "web", "patuh.css"), encoding="utf-8") as f:
            sheet = f.read()
        self.assertIn("@media (max-width: 520px)", sheet)
        narrow = sheet[sheet.index("@media (max-width: 520px)"):]
        narrow = narrow[:narrow.index("\n }\n")]
        self.assertIn("overflow-x: visible", narrow)
        self.assertNotIn("display: block", narrow, "no stacking")
        self.assertNotIn("display: none", narrow, "nothing is hidden at 411px")
        self.assertIn("font-size: .78rem", narrow)
        self.assertIn(".spark-cell { width: auto; }", narrow)
        self.assertIn('role="table"', page)
        self.assertIn('role="cell"', page)

    def test_the_page_does_not_explain_where_the_early_points_came_from(self):
        # Irvan, app chat 2026-12-26 22:40: the sentence goes, and so does the code that builds
        # it. The points stay; the explanation does not.
        hand = dict(self.point(), artifact="coverage-report")
        self.history["points"] = [hand]
        page = self.mod.render(self.history)
        self.assertNotIn("collected by hand", page)
        self.assertNotIn("collected by hand", open("tools/coverage_history.py").read())

class MainEntry(unittest.TestCase):
    """main(argv): the routing, the except around each check, the exit code.

    Each check main() would run is replaced for the length of one call, so what
    these measure is main's own decisions: which check runs for which mode,
    what a raising check turns into, which rows a cache hit reuses, and what the
    exit code says. Nothing here reaches the network or clones anything.
    """

    CHECKS = [
        "check_workflow_tokens", "check_repo_writes", "check_declared_writes",
        "check_issue_recorded", "check_issue_provenance", "check_roadmap_budget",
        "check_issue_sources", "check_unit_tests_first", "check_fake_line",
        "check_conventions_doc", "check_issue_type", "check_commit_type",
        "check_commit_identity", "check_commit_titles", "check_issue_first",
        "check_push_guard", "check_hook_pins", "check_branch_drift",
    ]
    STUBBED = CHECKS + [
        "api_get", "run_owner_checks", "load_json_url", "gallery_cards",
        "remote_head", "source_key", "check_source_tree", "check_release",
        "check_gallery_coverage", "check_rules", "check_commit_day",
        "load_cache", "save_cache", "load_file_cache", "save_file_cache",
        "check_packaged_package", "check_packaged_icon",
        "offline_repo_entry", "local_commit_log", "local_contributors",
        "RATE_LIMIT", "RULES_PATH",
    ]

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.workdir = os.path.join(self.dir, "clones")
        self.conventions = os.path.join(self.dir, "conventions.json")
        self.registry = os.path.join(self.dir, "projects.json")
        with open(self.conventions, "w", encoding="utf-8") as f:
            json.dump({"owner": "vanipy",
                       "gallery": {"apps_url": "https://example.invalid/apps.json"},
                       "android": {"apk_name_pattern": "{app}-{version}.apk"}}, f)
        self.projects([{"app": "alpha", "repo": "alpha", "kind": "android-app"}])
        self.saved = {name: getattr(patuh, name) for name in self.STUBBED}
        self.addCleanup(self.restore)

    def restore(self):
        for name, value in self.saved.items():
            setattr(patuh, name, value)

    def projects(self, projects):
        with open(self.registry, "w", encoding="utf-8") as f:
            json.dump({"projects": projects}, f)

    def stub(self, **values):
        for name, value in values.items():
            setattr(patuh, name, value)

    def quiet_stubs(self, **over):
        """Every check a no-op, and the inputs main() reads faked."""
        base = {name: (lambda *a, **k: None) for name in self.CHECKS}
        base.update({
            "api_get": lambda url: [],
            "run_owner_checks": lambda *a, **k: None,
            "load_json_url": lambda url: [],
            "gallery_cards": lambda data: [{"name": "alpha", "state": "available"}],
            "remote_head": lambda owner, repo: "abc1234",
            "source_key": lambda conv, proj, head: "K",
            "check_source_tree": lambda rep, proj, conv, workdir, offline: (dict(proj), "1.0.0"),
            "check_release": lambda *a, **k: True,
            "check_gallery_coverage": lambda *a, **k: None,
            "check_packaged_package": lambda *a, **k: None,
            "check_packaged_icon": lambda *a, **k: None,
            "check_rules": lambda *a, **k: None,
            "load_cache": lambda path: {},
            "save_cache": lambda path, cache: None,
            "load_file_cache": lambda cache: None,
            "save_file_cache": lambda cache: None,
            "RATE_LIMIT": {"hit": False, "detail": ""},
        })
        base.update(over)
        self.stub(**base)

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = patuh.main(argv)
        return code, out.getvalue() + err.getvalue()

    def base_argv(self):
        return ["--workdir", self.workdir,
                "--conventions", self.conventions,
                "--registry", self.registry]

    def test_the_rules_registry_can_be_read_on_its_own(self):
        report = os.path.join(self.dir, "rules-report.json")
        code, text = self.run_main(["--rules", "--json", report, "--conventions", self.conventions])
        self.assertIn(code, (0, 1))
        self.assertIsInstance(json.load(open(report, encoding="utf-8")), list)
        self.assertIn("rules", text.lower())

    def test_a_rules_file_that_cannot_be_read_is_a_fail_not_a_crash(self):
        broken = os.path.join(self.dir, "rules.json")
        with open(broken, "w", encoding="utf-8") as f:
            f.write("not json")
        self.stub(RULES_PATH=broken)
        code, text = self.run_main(["--rules", "--conventions", self.conventions])
        self.assertEqual(code, 1)
        self.assertIn("rules.json could not be read", text)

    def test_commit_day_writes_its_report_when_asked(self):
        self.stub(check_commit_day=lambda rep, rule: rep.add("(patuh)", patuh.PASS, "commit-day", "the day is clean"),
                  check_rules=lambda *a, **k: None)
        report = os.path.join(self.dir, "commit-day.json")
        code, text = self.run_main(["--commit-day", "--json", report, "--conventions", self.conventions])
        self.assertEqual(code, 0)
        rows = json.load(open(report, encoding="utf-8"))
        self.assertEqual(["commit-day"], [row["check"] for row in rows])

    def test_a_listing_over_one_page_is_paged_through(self):
        self.quiet_stubs()
        pages = []

        def api_get(url):
            pages.append(url)
            if "/users/" not in url:
                return []
            if url.endswith("page=1"):
                return [{"name": "r%d" % i, "pushed_at": ""} for i in range(100)]
            return [{"name": "last", "pushed_at": ""}]

        self.stub(api_get=api_get)
        self.run_main(self.base_argv())
        self.assertEqual(2, len([u for u in pages if "/users/" in u]),
                         "a full page is followed by the next one")

    def test_a_scoped_run_passes_only_that_apps_repositories(self):
        self.quiet_stubs()
        self.stub(api_get=lambda url: [{"name": "alpha", "pushed_at": ""},
                                       {"name": "other", "pushed_at": ""}])
        seen = []
        self.stub(check_issue_recorded=lambda rep, repos, rule, **k:
                  seen.extend(r["name"] for r in repos))
        self.run_main(self.base_argv() + ["--only", "alpha"])
        self.assertEqual(["alpha"], seen, "the other repository is outside a scoped run")

    def test_a_release_that_is_not_found_does_not_stop_the_next_app(self):
        self.quiet_stubs()
        self.projects([{"app": "alpha", "repo": "alpha", "kind": "android-app"},
                       {"app": "beta", "repo": "beta", "kind": "android-app"}])
        answers = {"alpha": False, "beta": True}
        calls = []

        def check_release(rep, proj, conv, card, apk, workdir, cache=None):
            calls.append(proj["app"])
            return answers[proj["app"]]

        self.stub(check_release=check_release)
        self.run_main(self.base_argv())
        self.assertEqual(["alpha", "beta"], calls)

    def test_a_rules_registry_that_cannot_be_read_fails_the_weekly_run(self):
        self.quiet_stubs()

        def boom(*a, **k):
            raise RuntimeError("rules.json is not there")

        self.stub(check_rules=boom)
        code, text = self.run_main(self.base_argv())
        self.assertEqual(1, code)
        self.assertIn("rules.json could not be read", text)

    def test_a_run_that_stopped_on_the_budget_floor_says_so(self):
        self.quiet_stubs()
        saved = dict(patuh.BUDGET)
        patuh.BUDGET["stopped"] = 3
        patuh.BUDGET["remaining"] = 1
        self.addCleanup(lambda: patuh.BUDGET.update(saved))
        code, text = self.run_main(self.base_argv())
        self.assertIn("budget floor", text)

    def test_an_offline_candidate_that_cannot_be_verified_is_a_skip(self):
        self.quiet_stubs()
        os.makedirs(os.path.join(self.workdir, "clones", "alpha", ".git"))

        def boom(*a, **k):
            raise RuntimeError("no history in this checkout")

        self.stub(check_commit_identity=boom, check_push_guard=boom)
        code, text = self.run_main(self.base_argv() + ["--offline", "--only", "alpha"])
        self.assertIn("candidate identities not verified", text)
        self.assertIn("candidate push guard not verified", text)

    def test_the_script_entry_point_runs_as_main(self):
        import runpy
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "patuh.py")
        saved_argv = sys.argv
        sys.argv = ["patuh.py", "--help"]
        self.addCleanup(setattr, sys, "argv", saved_argv)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as caught:
            runpy.run_path(path, run_name="__main__")
        self.assertEqual(0, caught.exception.code)
        self.assertIn("usage", out.getvalue().lower())

    def test_commit_day_runs_its_own_check(self):
        self.stub(check_commit_day=lambda rep, rule: rep.add("(patuh)", patuh.PASS, "commit-day", "the day is clean"))
        code, text = self.run_main(["--commit-day", "--conventions", self.conventions])
        self.assertEqual(code, 0)
        self.assertIn("commit-day", text)

    def test_commit_day_with_a_rules_file_that_cannot_be_read_still_exits_one(self):
        broken = os.path.join(self.dir, "rules.json")
        with open(broken, "w", encoding="utf-8") as f:
            f.write("not json")
        self.stub(RULES_PATH=broken,
                  check_commit_day=lambda rep, rule: rep.add("(patuh)", patuh.PASS, "commit-day", "clean"))
        code, text = self.run_main(["--commit-day", "--conventions", self.conventions])
        self.assertEqual(code, 1)
        self.assertIn("rules.json could not be read", text)

    def test_a_weekly_run_routes_every_kind_of_project(self):
        self.projects([
            {"app": "alpha", "repo": "alpha", "kind": "android-app"},
            {"app": "inv", "repo": "inv", "kind": "inventory"},
            {"app": "odd", "repo": "odd", "kind": "strange"},
            {"app": "site", "repo": "site", "kind": "web-site"},
        ])
        self.quiet_stubs()
        report = os.path.join(self.dir, "report.json")
        code, text = self.run_main(self.base_argv() + ["--json", report])
        self.assertEqual(code, 0)
        rows = json.load(open(report, encoding="utf-8"))
        checks = {row["check"] for row in rows}
        self.assertIn("gallery-fetch", checks)
        self.assertIn("coverage", checks, "an inventory project is reported, not checked")
        self.assertIn("source-type", checks)
        self.assertIn("kind", checks, "an unknown kind is skipped by name")

    def test_a_check_that_raises_becomes_a_skip_instead_of_silence(self):
        def boom(*a, **k):
            raise RuntimeError("the read was refused")
        self.quiet_stubs(**{name: boom for name in self.CHECKS})
        self.stub(api_get=boom, load_json_url=boom)
        code, text = self.run_main(self.base_argv())
        self.assertEqual(code, 0, "a check that could not run is not a failure of the project")
        self.assertIn("workflow-token", text)
        self.assertIn("could not fetch catalog", text)

    def test_no_project_matching_only_exits_two(self):
        code, text = self.run_main(self.base_argv() + ["--offline", "--only", "nothing"])
        self.assertEqual(code, 2)
        self.assertIn("no projects selected", text)

    def test_apk_file_needs_exactly_one_project_and_a_file_that_exists(self):
        self.projects([{"app": "alpha", "repo": "alpha", "kind": "android-app"},
                       {"app": "beta", "repo": "beta", "kind": "android-app"}])
        code, text = self.run_main(self.base_argv() + ["--offline", "--apk-file", os.path.join(self.dir, "x.apk")])
        self.assertEqual(code, 2)
        self.assertIn("exactly one project", text)

        self.projects([{"app": "alpha", "repo": "alpha", "kind": "android-app"}])
        code, text = self.run_main(self.base_argv() + ["--offline", "--apk-file", os.path.join(self.dir, "x.apk")])
        self.assertEqual(code, 2)
        self.assertIn("not found", text)

    def test_a_candidate_apk_named_right_is_told_so(self):
        apk = os.path.join(self.dir, "alpha-1.0.0.apk")
        with open(apk, "wb") as f:
            f.write(b"PK\x03\x04 candidate")
        self.quiet_stubs()
        code, text = self.run_main(self.base_argv() + ["--offline", "--apk-file", apk])
        self.assertEqual(code, 0)
        self.assertIn("candidate-sha256", text)
        self.assertIn("candidate already named alpha-1.0.0.apk", text)

    def test_a_candidate_apk_named_wrong_is_renamed_at_upload(self):
        apk = os.path.join(self.dir, "weird.apk")
        with open(apk, "wb") as f:
            f.write(b"PK\x03\x04 candidate")
        self.quiet_stubs()
        code, text = self.run_main(self.base_argv() + ["--offline", "--apk-file", apk])
        self.assertEqual(code, 0)
        self.assertIn("will be renamed alpha-1.0.0.apk at upload", text)

        # a candidate version given by hand, and a tree that states none
        code, text = self.run_main(self.base_argv() + ["--offline", "--apk-file", apk, "--apk-version", "2.0.0"])
        self.assertIn("will be renamed alpha-2.0.0.apk", text)
        self.quiet_stubs(check_source_tree=lambda rep, proj, conv, workdir, offline: (dict(proj), None))
        code, text = self.run_main(self.base_argv() + ["--offline", "--apk-file", apk])
        self.assertIn("will be renamed alpha-None.apk", text)

    def test_a_scoped_offline_run_reads_the_candidate_checkout(self):
        self.quiet_stubs(
            offline_repo_entry=lambda name, projects: {"app": name, "repo": name},
            local_commit_log=lambda local: ["sha one"],
            local_contributors=lambda local: [],
        )
        code, text = self.run_main(self.base_argv() + ["--offline", "--only", "alpha"])
        self.assertEqual(code, 1)
        self.assertIn("candidate checkout not found", text)

        os.makedirs(os.path.join(self.workdir, "alpha", ".git"))
        code, text = self.run_main(self.base_argv() + ["--offline", "--only", "alpha"])
        self.assertEqual(code, 0, "with a checkout in front of it, the gate judges the checkout")

    def test_an_offline_weekly_run_says_the_listing_was_not_verified(self):
        self.quiet_stubs()
        code, text = self.run_main(self.base_argv() + ["--offline"])
        self.assertEqual(code, 0)
        self.assertIn("registry-coverage", text)

    def test_a_cache_hit_reuses_the_recorded_rows_and_fetches_nothing(self):
        self.quiet_stubs(load_cache=lambda path: {"repos": {"alpha": {
            "key": "K", "head": "abc1234", "version": "1.0.0",
            "rows": [["PASS", "sha256", "recorded findings"]], "overrides": {}}}})
        code, text = self.run_main(self.base_argv())
        self.assertEqual(code, 0)
        self.assertIn("source-unchanged", text)
        self.assertIn("recorded findings", text)

    def test_a_source_tree_that_cannot_be_read_ends_that_project(self):
        self.quiet_stubs(check_source_tree=lambda *a, **k: (None, None))
        code, text = self.run_main(self.base_argv())
        self.assertEqual(code, 0)
        self.assertNotIn("sha256", text)

    def test_a_rate_limit_that_bit_is_reported_as_a_gap(self):
        self.quiet_stubs()
        self.stub(RATE_LIMIT={"hit": True, "detail": "403 on the listing"})
        code, text = self.run_main(self.base_argv())
        self.assertIn("rate-limit", text)
        self.assertIn("403 on the listing", text)

class ModuleCheck(unittest.TestCase):
    """check_module: the per-module facts, one row at a time.

    Every arm here is a tree a real repository can be in: no build file, the
    wrong applicationId, a version that is not three numbers, no manifest, a
    permission set that drifted, and a launcher label that is a string resource
    or a literal or absent.
    """

    CONV = {"android": {"package_prefix": "com.vanipy.",
                        "version_regex": "^[0-9]+\\.[0-9]+\\.[0-9]+$"}}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clone = os.path.join(self.dir, "clone")
        os.makedirs(os.path.join(self.clone, "app"))

    def tree(self, gradle=None, manifest=None, strings=None, module="app"):
        d = os.path.join(self.clone, module)
        os.makedirs(os.path.join(d, "src", "main"), exist_ok=True)
        if gradle is not None:
            with open(os.path.join(d, "build.gradle"), "w", encoding="utf-8") as f:
                f.write(gradle)
        if manifest is not None:
            with open(os.path.join(d, "src", "main", "AndroidManifest.xml"), "w", encoding="utf-8") as f:
                f.write(manifest)
        if strings is not None:
            vals = os.path.join(d, "src", "main", "res", "values")
            os.makedirs(vals, exist_ok=True)
            with open(os.path.join(vals, "strings.xml"), "w", encoding="utf-8") as f:
                f.write(strings)

    def check(self, package_expected="com.vanipy.alpha", label_expected=None,
              perms_baseline=None, module="app", **kw):
        rep = patuh.Report()
        patuh.check_module(rep, {"app": "alpha"}, self.clone, self.CONV, module,
                           package_expected, label_expected, perms_baseline, **kw)
        return {row[2]: (row[1], row[3]) for row in rep.rows}

    def test_no_build_file_is_a_fail_that_names_the_module(self):
        rows = self.check()
        self.assertEqual(rows["module"][0], patuh.FAIL)
        self.assertIn("no build.gradle in app", rows["module"][1])

    def test_a_kotlin_build_file_is_read_too(self):
        os.remove(os.path.join(self.clone, "app")) if os.path.isfile(os.path.join(self.clone, "app")) else None
        d = os.path.join(self.clone, "app", "src", "main")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(self.clone, "app", "build.gradle.kts"), "w", encoding="utf-8") as f:
            f.write('applicationId = "com.vanipy.alpha"\nversionName = "1.2.3"\n')
        rows = self.check()
        self.assertEqual(rows["package"], (patuh.PASS, "applicationId com.vanipy.alpha"))

    def test_a_build_file_with_a_version_and_no_application_id_produces_its_row(self):
        # The weekly run crashed here on 2026-12-27: the namespace check ran
        # app_id.startswith() on None, so a module that states a version and no
        # applicationId took the whole run down instead of reporting the module.
        self.tree(gradle='versionName "1.2.3"\n',
                  manifest='<manifest><application android:label="alpha"/></manifest>')
        rows = self.check()
        self.assertEqual(rows["package"][0], patuh.FAIL)
        self.assertIn("no applicationId found", rows["package"][1])
        self.assertNotIn("namespace", rows, "a module with no applicationId has no namespace to judge")
        self.assertEqual(rows["version"], (patuh.PASS, "versionName 1.2.3"))

    def test_the_wrong_application_id_is_a_fail_that_says_never_rename_silently(self):
        self.tree(gradle='applicationId "com.other.x"\nversionName "1.2.3"\n',
                  manifest='<manifest><application android:label="alpha"/></manifest>')
        rows = self.check()
        self.assertEqual(rows["package"][0], patuh.FAIL)
        self.assertIn("never rename silently", rows["package"][1])
        self.assertEqual(rows["namespace"][0], patuh.FAIL)
        self.assertIn("outside com.vanipy.*", rows["namespace"][1])

    def test_a_default_version_still_counts_as_three_numbers(self):
        # parse_gradle only ever returns a three-number version, and marks a
        # property default with a suffix; the row shows the version as written.
        self.tree(gradle="applicationId \"com.vanipy.alpha\"\n"
                         "versionName((project.findProperty('versionName') ?: '0.1.1') as String)\n",
                  manifest='<manifest><application android:label="alpha"/></manifest>')
        rows = self.check()
        self.assertEqual(rows["version"], (patuh.PASS, "versionName 0.1.1 (default)"))

    def test_a_version_that_is_not_three_numbers_is_decided_here(self):
        # parse_gradle hands the version over as written; this is the one place
        # that decides whether three numbers is what it says.
        self.tree(gradle='applicationId "com.vanipy.alpha"\nversionName "1.2-beta"\n',
                  manifest='<manifest><application android:label="alpha"/></manifest>')
        rows = self.check()
        self.assertEqual(rows["version"], (patuh.FAIL, "versionName 1.2-beta is not three numbers"))
        rows = self.check(lenient=True)
        self.assertEqual(rows["version"],
                         (patuh.INFO, "versionName 1.2-beta (extra module, not three numbers)"))

    def test_a_version_that_cannot_be_read_is_a_warning_but_only_a_note_when_lenient(self):
        self.tree(gradle='applicationId "com.vanipy.alpha"\n',
                  manifest='<manifest><application android:label="alpha"/></manifest>')
        rows = self.check()
        self.assertEqual(rows["version"][0], patuh.WARN)
        rows = self.check(lenient=True)
        self.assertEqual(rows["version"][0], patuh.INFO)

    def test_no_manifest_is_a_fail_and_the_version_still_comes_back(self):
        self.tree(gradle='applicationId "com.vanipy.alpha"\nversionName "1.2.3"\n')
        rep = patuh.Report()
        version = patuh.check_module(rep, {"app": "alpha"}, self.clone, self.CONV, "app",
                                     "com.vanipy.alpha", None, None)
        self.assertEqual(version, "1.2.3")
        self.assertIn("no AndroidManifest.xml", rep.text())

    def test_permissions_that_match_the_baseline_pass_and_drift_fails(self):
        manifest = ('<manifest><uses-permission android:name="android.permission.CAMERA"/>'
                    '<application android:label="alpha"/></manifest>')
        self.tree(gradle='applicationId "com.vanipy.alpha"\nversionName "1.2.3"\n', manifest=manifest)
        rows = self.check(perms_baseline=["android.permission.CAMERA"])
        self.assertEqual(rows["permissions"], (patuh.PASS, "1 permissions match baseline"))
        rows = self.check(perms_baseline=["android.permission.INTERNET"])
        self.assertEqual(rows["permissions"][0], patuh.FAIL)
        self.assertIn("+['android.permission.CAMERA']", rows["permissions"][1])
        self.assertIn("-['android.permission.INTERNET']", rows["permissions"][1])

    def test_no_permissions_at_all_still_matches_an_empty_baseline(self):
        self.tree(gradle='applicationId "com.vanipy.alpha"\nversionName "1.2.3"\n',
                  manifest='<manifest><application android:label="alpha"/></manifest>')
        rows = self.check(perms_baseline=[])
        self.assertEqual(rows["permissions"], (patuh.PASS, "no permissions, matches baseline"))

    def test_the_launcher_label_is_resolved_and_compared(self):
        strings = '<resources><string name="app_name">alpha</string></resources>'
        manifest = '<manifest><application android:label="@string/app_name"/></manifest>'
        self.tree(gradle='applicationId "com.vanipy.alpha"\nversionName "1.2.3"\n',
                  manifest=manifest, strings=strings)
        rows = self.check(label_expected="alpha")
        self.assertEqual(rows["label"], (patuh.PASS, "launcher label 'alpha'"))
        rows = self.check(label_expected="beta")
        self.assertEqual(rows["label"][0], patuh.WARN)
        self.assertIn("expected 'beta'", rows["label"][1])

    def test_a_manifest_with_no_label_is_a_warning(self):
        self.tree(gradle='applicationId "com.vanipy.alpha"\nversionName "1.2.3"\n',
                  manifest='<manifest><application/></manifest>')
        rows = self.check(label_expected="alpha")
        self.assertEqual(rows["label"], (patuh.WARN, "no android:label found"))

class RepoChecks(unittest.TestCase):
    """check_repo_hygiene and check_local_checks: what a clone says about itself."""

    CONV = {"commit_author": {"email": "irvan@vanipy.com", "names": ["Irvan Putra", "Irvan"]}}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clone = os.path.join(self.dir, "clone")
        os.makedirs(self.clone)

    def write(self, path, text):
        full = os.path.join(self.clone, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.clone] + list(args),
                              capture_output=True, text=True, check=True)

    def commit(self, author):
        self.git("init", "-q")
        self.write("f.txt", "x")
        self.git("add", "f.txt")
        self.git("-c", "user.name=someone", "-c", "user.email=someone@example.com",
                 "commit", "-q", "-m", "a commit", "--author=" + author)

    def rows(self, fn, *args):
        rep = patuh.Report()
        fn(rep, {"app": "alpha"}, self.clone, self.CONV, *args)
        return {row[2]: (row[1], row[3]) for row in rep.rows}

    def test_a_missing_readme_fails_and_a_present_one_passes(self):
        self.write("README", "hello")
        rows = self.rows(patuh.check_repo_hygiene, True)
        self.assertEqual(rows["readme"], (patuh.PASS, "README present"))
        os.remove(os.path.join(self.clone, "README"))
        rows = self.rows(patuh.check_repo_hygiene, True)
        self.assertEqual(rows["readme"], (patuh.FAIL, "no README"))

    def test_the_last_commit_by_the_owner_passes(self):
        self.write("README.md", "hello")
        self.commit("Irvan Putra <irvan@vanipy.com>")
        rows = self.rows(patuh.check_repo_hygiene, True)
        self.assertEqual(rows["commit-author"],
                         (patuh.PASS, "last commit by Irvan Putra <irvan@vanipy.com>"))

    def test_a_deploy_commit_by_the_bot_passes_too(self):
        self.write("README.md", "hello")
        self.commit("github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>")
        rows = self.rows(patuh.check_repo_hygiene, True)
        self.assertEqual(rows["commit-author"][0], patuh.PASS)
        self.assertIn("deploy commit", rows["commit-author"][1])

    def test_a_commit_by_someone_else_warns(self):
        self.write("README.md", "hello")
        self.commit("Someone Else <someone@example.com>")
        rows = self.rows(patuh.check_repo_hygiene, True)
        self.assertEqual(rows["commit-author"][0], patuh.WARN)
        self.assertIn("Someone Else", rows["commit-author"][1])

    def test_a_clone_that_is_not_a_repository_warns_without_naming_an_author(self):
        self.write("README.md", "hello")
        rows = self.rows(patuh.check_repo_hygiene, True)
        self.assertEqual(rows["commit-author"], (patuh.WARN, "last commit by unknown"))

    def test_a_repository_with_no_local_checks_workflow_is_not_flagged(self):
        self.assertEqual(self.rows(patuh.check_local_checks), {})

    def test_the_local_checks_workflow_must_read_the_pull_request_head_and_pass_the_range(self):
        self.write(".github/workflows/local-checks.yml",
                   "on: pull_request\n"
                   "jobs:\n  checks:\n    steps:\n"
                   "      - uses: actions/checkout@v4\n"
                   "        with: { ref: ${{ github.event.pull_request.head.sha }} }\n"
                   "      - run: sh ci/local-checks.sh\n"
                   "        env: { CHECKS_BASE: ${{ github.event.pull_request.base.sha }}, CHECKS_HEAD: HEAD }\n")
        rows = self.rows(patuh.check_local_checks)
        self.assertEqual(rows["local-checks-ref"][0], patuh.PASS)
        self.assertEqual(rows["local-checks-range"][0], patuh.PASS)

    def test_a_workflow_that_reads_neither_is_a_fail_on_both_counts(self):
        self.write(".github/workflows/local-checks.yml",
                   "on: push\njobs:\n  checks:\n    steps:\n      - run: sh ci/local-checks.sh\n")
        rows = self.rows(patuh.check_local_checks)
        self.assertEqual(rows["local-checks-ref"][0], patuh.FAIL)
        self.assertIn("merge commit", rows["local-checks-ref"][1])
        self.assertEqual(rows["local-checks-range"][0], patuh.FAIL)
        self.assertIn("CHECKS_BASE/CHECKS_HEAD", rows["local-checks-range"][1])

class SourceTree(unittest.TestCase):
    """check_source_tree: which check runs, what a clone failure does, what the
    repo's own patuh.json can override, and what a website skips."""

    CONV = {"owner": "vanipy", "android": {"package_prefix": "com.vanipy.",
                                           "version_regex": "^[0-9]+\\.[0-9]+\\.[0-9]+$"}}
    INNER = ["check_repo_hygiene", "check_local_checks", "check_naming",
             "check_test_paths", "check_module", "check_icon", "ensure_clone"]

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clone = os.path.join(self.dir, "clone")
        os.makedirs(self.clone)
        self.saved = {name: getattr(patuh, name) for name in self.INNER}
        self.addCleanup(self.restore)
        self.calls = []
        self.stub(ensure_clone=lambda owner, repo, workdir, offline, cache_repo=None: self.clone)

    def restore(self):
        for name, value in self.saved.items():
            setattr(patuh, name, value)

    def stub(self, **values):
        for name, value in values.items():
            setattr(patuh, name, value)

    def quiet(self, **over):
        base = {name: (lambda *a, **k: None) for name in
                ["check_repo_hygiene", "check_local_checks", "check_naming", "check_test_paths"]}
        base["check_module"] = lambda *a, **k: self.calls.append(a[4]) or "1.2.3"
        base["check_icon"] = lambda *a, **k: None
        base.update(over)
        self.stub(**base)

    def tree(self, projects_json=None):
        if projects_json is not None:
            with open(os.path.join(self.clone, "patuh.json"), "w", encoding="utf-8") as f:
                f.write(projects_json)

    def run_tree(self, proj, offline=True):
        rep = patuh.Report()
        merged, version = patuh.check_source_tree(rep, proj, self.CONV, self.dir, offline)
        return rep, merged, version

    def test_a_clone_that_fails_is_reported_and_stops_that_project(self):
        def boom(*a, **k):
            raise subprocess.CalledProcessError(128, "git clone")
        self.stub(ensure_clone=boom)
        rep, merged, version = self.run_tree({"app": "alpha", "repo": "alpha", "kind": "android-app"})
        self.assertEqual(merged, None)
        self.assertEqual(version, None)
        self.assertIn("could not clone", rep.text())

    def test_a_clone_whose_head_cannot_be_read_warns_rather_than_stopping(self):
        # the commit the verdict is about is reported when it can be read, and a warning when
        # it cannot: the repository is still checked, and the report says the commit is
        # missing rather than printing a verdict with no commit behind it.
        self.quiet()
        real = patuh.subprocess.check_output

        def boom(*a, **k):
            raise OSError("git is not here")

        patuh.subprocess.check_output = boom
        self.addCleanup(setattr, patuh.subprocess, "check_output", real)
        rep, merged, version = self.run_tree({"app": "alpha", "repo": "alpha", "kind": "android-app",
                                              "module": "app"})
        self.assertIn("could not read the clone's HEAD", rep.text())
        self.assertEqual(version, "1.2.3")

    def test_a_repository_patuh_json_overrides_the_registry_entry(self):
        self.quiet()
        self.tree('{"patuh_overrides": {"label_expected": "alpha", "module": "app"}}')
        rep, merged, version = self.run_tree({"app": "alpha", "repo": "alpha", "kind": "android-app"})
        self.assertEqual(merged["label_expected"], "alpha")
        self.assertEqual(version, "1.2.3")
        self.assertIn("patuh-json", rep.text())

    def test_a_patuh_json_that_cannot_be_read_warns_and_the_registry_entry_stands(self):
        self.quiet()
        self.tree("not json")
        rep, merged, version = self.run_tree({"app": "alpha", "repo": "alpha", "kind": "android-app",
                                              "module": "app"})
        self.assertIn("patuh.json unreadable", rep.text())
        self.assertNotIn("label_expected", merged)

    def test_a_website_is_checked_for_its_files_and_returns_no_version(self):
        self.quiet()
        rep, merged, version = self.run_tree({"app": "site", "repo": "site", "kind": "web-site"})
        self.assertEqual(version, None)
        self.assertEqual(self.calls, [], "a website has no module to check")

    def test_extra_modules_are_checked_after_the_main_one_and_leniently(self):
        self.quiet()
        rep, merged, version = self.run_tree({"app": "alpha", "repo": "alpha", "kind": "android-app",
                                              "module": "app",
                                              "extra_modules": [{"path": "wear"}, {"path": "tv"}]})
        self.assertEqual(self.calls, ["app", "wear", "tv"])
        self.assertEqual(version, "1.2.3")

    def test_the_gallery_card_is_required_only_for_a_published_android_app(self):
        cards = [{"name": "beta", "state": "available"}]
        projects = [{"app": "alpha", "kind": "android-app"}, {"app": "beta", "kind": "android-app"},
                    {"app": "site", "kind": "web-site"}]
        rep = patuh.Report()
        patuh.check_gallery_coverage(rep, projects, cards, apps_with_release={"alpha", "beta"})
        text = rep.text()
        self.assertIn("alpha", text)
        self.assertIn("no gallery card", text)
        self.assertNotIn("beta", text)

        # an app with no published release is not a defect, and with no release
        # set given at all every android app is judged
        rep = patuh.Report()
        patuh.check_gallery_coverage(rep, projects, cards, apps_with_release=set())
        self.assertEqual(rep.rows, [])
        rep = patuh.Report()
        patuh.check_gallery_coverage(rep, projects, cards)
        self.assertEqual(len(rep.rows), 1)

class CommitLogs(unittest.TestCase):
    """repo_commit_log and local_commit_log: the two ways patuh reads history."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def repo(self, name="origin", commits=1):
        path = os.path.join(self.dir, name)
        os.makedirs(path, exist_ok=True)
        # The identity is this fixture's, not the caller's. A push script that exports
        # GIT_COMMITTER_NAME wins over `-c user.name`, so the commit below carried the caller's
        # committer and the assertion read the environment instead of the repository. Found
        # 2026-12-27 19:22: the suite failed in exactly the shells that export an identity and
        # passed everywhere else, which is what looked like a flake.
        env = {k: v for k, v in os.environ.items()
               if k not in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME",
                            "GIT_COMMITTER_EMAIL", "GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE")}
        def run(*args):
            return subprocess.run(["git", "-C", path] + list(args),
                                  capture_output=True, text=True, check=True, env=env)
        run("init", "-q")
        for i in range(commits):
            with open(os.path.join(path, "f.txt"), "w", encoding="utf-8") as f:
                f.write("x%d" % i)
            run("add", "f.txt")
            run("-c", "user.name=Irvan", "-c", "user.email=irvan@vanipy.com",
                "commit", "-q", "-m", "commit %d" % i,
                "--author=Irvan <irvan@vanipy.com>")
        return path

    def test_repo_commit_log_clones_once_and_reads_both_identities(self):
        origin = self.repo(commits=2)
        workdir = os.path.join(self.dir, "work")
        commits = patuh.repo_commit_log("vanipy", "alpha", workdir, url="file://" + origin)
        self.assertEqual(len(commits), 2)
        self.assertEqual(commits[0]["author"], ("Irvan", "irvan@vanipy.com"))
        self.assertEqual(commits[0]["committer"], ("Irvan", "irvan@vanipy.com"))
        self.assertTrue(commits[0]["sha"])
        self.assertTrue(commits[0]["date"])
        # a second read reuses the clone it made rather than cloning again
        again = patuh.repo_commit_log("vanipy", "alpha", workdir, url="file:///nowhere")
        self.assertEqual(len(again), 2)

    def test_the_fixture_ignores_an_identity_exported_in_the_environment(self):
        # The check reads a repository's own commits, so the fixture has to own the identity:
        # with a push script's GIT_COMMITTER_NAME exported, this used to read that name back and
        # fail, which read as a flaky test rather than an environment leak (2026-12-27 19:22).
        keys = ("GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
        saved = {k: os.environ.get(k) for k in keys}
        os.environ["GIT_COMMITTER_NAME"] = "irvan-putra"
        os.environ["GIT_COMMITTER_EMAIL"] = "irvan.putra@gmail.com"
        try:
            origin = self.repo(commits=1)
            commits = patuh.repo_commit_log("vanipy", "alpha", os.path.join(self.dir, "w"),
                                            url="file://" + origin)
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        self.assertEqual(commits[0]["committer"], ("Irvan", "irvan@vanipy.com"))

    def test_a_repository_with_no_commits_reads_as_no_commits(self):
        empty = os.path.join(self.dir, "empty")
        os.makedirs(empty)
        subprocess.run(["git", "-C", empty, "init", "-q"], check=True)
        commits = patuh.repo_commit_log("vanipy", "empty", os.path.join(self.dir, "work2"),
                                        url="file://" + empty)
        self.assertEqual(commits, [])

    def test_a_clone_directory_that_is_not_a_repository_raises_with_gits_own_words(self):
        dest = os.path.join(self.dir, "work3", "identities-broken")
        os.makedirs(os.path.join(dest, ".git"))
        with self.assertRaises(RuntimeError) as caught:
            patuh.repo_commit_log("vanipy", "broken", os.path.join(self.dir, "work3"))
        self.assertIn("git", str(caught.exception))

    def test_local_commit_log_reads_the_checkout_in_front_of_it(self):
        # local_commit_log returns the reader, which main passes as check_commit_identity's log=
        path = self.repo("local", commits=2)
        commits = patuh.local_commit_log(path)("vanipy", "local", self.dir)
        self.assertEqual(len(commits), 2)
        self.assertEqual(commits[1]["author"], ("Irvan", "irvan@vanipy.com"))

    def test_a_checkout_that_cannot_be_read_raises(self):
        read = patuh.local_commit_log(self.dir)
        with self.assertRaises(RuntimeError):
            read("vanipy", "alpha", self.dir)

    def test_a_short_or_blank_log_line_is_tolerated(self):
        real = patuh.subprocess

        class Fake:
            CalledProcessError = subprocess.CalledProcessError

            @staticmethod
            def run(*a, **k):
                class Result:
                    returncode = 0
                    stderr = ""
                    stdout = ("\n"
                              "sha1\x1fIrvan\x1firvan@vanipy.com\x1fIrvan\x1firvan@vanipy.com"
                              "\x1f2026-01-01T00:00:00Z\n"
                              "\n"
                              "sha2\n")
                return Result()

        patuh.subprocess = Fake
        self.addCleanup(lambda: setattr(patuh, "subprocess", real))
        commits = patuh.local_commit_log(self.dir)("vanipy", "alpha", self.dir)
        self.assertEqual(len(commits), 2)
        self.assertEqual(commits[0]["author"], ("Irvan", "irvan@vanipy.com"))
        self.assertEqual(commits[1]["sha"], "sha2")
        self.assertEqual(commits[1]["author"], ("", ""), "a line with no identities is padded, not dropped")

    def fake_git(self, returncode, stdout="", stderr=""):
        real = patuh.subprocess

        class Fake:
            CalledProcessError = subprocess.CalledProcessError

            @staticmethod
            def run(*a, **k):
                class Result:
                    pass
                Result.returncode = returncode
                Result.stdout = stdout
                Result.stderr = stderr
                return Result()

        patuh.subprocess = Fake
        self.addCleanup(lambda: setattr(patuh, "subprocess", real))

    def test_a_log_that_says_there_are_no_commits_reads_as_no_commits(self):
        """A clone with nothing in it makes git log exit non-zero and say so:
        that is an empty history, not a history nobody could read."""
        dest = os.path.join(self.dir, "work-empty", "identities-empty")
        os.makedirs(os.path.join(dest, ".git"))
        self.fake_git(128, stderr="fatal: your current branch 'main' does not have any commits yet\n")
        self.assertEqual(patuh.repo_commit_log("vanipy", "empty", os.path.join(self.dir, "work-empty")), [])

    def test_a_blank_line_in_the_log_output_is_skipped(self):
        dest = os.path.join(self.dir, "work-blank", "identities-blank")
        os.makedirs(os.path.join(dest, ".git"))
        line = "\x1f".join(["sha1", "Irvan", "irvan@vanipy.com", "Irvan", "irvan@vanipy.com",
                            "2026-01-01T00:00:00Z"])
        self.fake_git(0, stdout="\n%s\n\nsha2\n" % line)
        commits = patuh.repo_commit_log("vanipy", "blank", os.path.join(self.dir, "work-blank"))
        self.assertEqual([c["sha"] for c in commits], ["sha1", "sha2"],
                         "the blank line is not a commit")


    def test_repo_commit_messages_reads_subject_and_body_from_the_same_clone(self):
        origin = self.repo(commits=1)
        workdir = os.path.join(self.dir, "work4")
        # the identity check clones first; the message reader must reuse that clone
        patuh.repo_commit_log("vanipy", "alpha", workdir, url="file://" + origin)
        commits = patuh.repo_commit_messages("vanipy", "alpha", workdir, url="file:///nowhere")
        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0]["subject"], "commit 0")
        self.assertEqual(commits[0]["body"], "")
        self.assertTrue(commits[0]["author_date"])
        self.assertTrue(commits[0]["date"])

    def test_the_message_reader_clones_when_no_identity_clone_exists_yet(self):
        origin = self.repo(commits=1)
        workdir = os.path.join(self.dir, "work-messages-fresh")
        commits = patuh.repo_commit_messages("vanipy", "alpha", workdir, url="file://" + origin)
        self.assertEqual(len(commits), 1)
        self.assertTrue(os.path.isdir(os.path.join(workdir, "identities-alpha", ".git")),
                        "it made the clone the identity check would reuse")

    def test_a_body_that_runs_over_several_lines_survives(self):
        path = self.repo("bodies", commits=1)
        with open(os.path.join(path, "f.txt"), "w", encoding="utf-8") as f:
            f.write("y")
        subprocess.run(["git", "-C", path, "add", "f.txt"], check=True)
        subprocess.run(["git", "-C", path, "-c", "user.name=Irvan", "-c", "user.email=irvan@vanipy.com",
                        "commit", "-q", "-m", "a subject\n\nfirst paragraph\n\nsecond paragraph"],
                       check=True)
        commits = patuh.repo_commit_messages("vanipy", "bodies", os.path.join(self.dir, "work5"),
                                             url="file://" + path)
        self.assertEqual(commits[0]["subject"], "a subject")
        self.assertIn("first paragraph", commits[0]["body"])
        self.assertIn("second paragraph", commits[0]["body"])

    def test_no_commits_and_a_directory_that_is_not_a_repository(self):
        empty = os.path.join(self.dir, "empty2")
        os.makedirs(empty)
        subprocess.run(["git", "-C", empty, "init", "-q"], check=True)
        self.assertEqual(patuh.repo_commit_messages("vanipy", "empty2",
                                                    os.path.join(self.dir, "work6"),
                                                    url="file://" + empty), [])
        dest = os.path.join(self.dir, "work7", "identities-broken2")
        os.makedirs(os.path.join(dest, ".git"))
        with self.assertRaises(RuntimeError):
            patuh.repo_commit_messages("vanipy", "broken2", os.path.join(self.dir, "work7"))

    def test_the_message_reader_reads_an_empty_repository_as_no_commits(self):
        dest = os.path.join(self.dir, "work-messages-empty", "identities-empty3")
        os.makedirs(os.path.join(dest, ".git"))
        self.fake_git(128, stderr="fatal: your current branch 'main' does not have any commits yet\n")
        self.assertEqual(patuh.repo_commit_messages("vanipy", "empty3",
                                                    os.path.join(self.dir, "work-messages-empty")), [])

    def test_a_record_with_only_a_sha_is_padded_and_a_blank_record_skipped(self):
        real = patuh.subprocess

        class Fake:
            CalledProcessError = subprocess.CalledProcessError

            @staticmethod
            def run(*a, **k):
                class Result:
                    returncode = 0
                    stderr = ""
                    stdout = ("\nsha1\x1fIrvan\x1firvan@vanipy.com\x1f2026-01-01T00:00:00Z"
                              "\x1f2026-01-01T00:00:00Z\x1f  subject here  \x1f  body here  \x1e"
                              "\n\x1e"
                              "\nsha2\x1e")
                return Result()

        patuh.subprocess = Fake
        self.addCleanup(lambda: setattr(patuh, "subprocess", real))
        commits = patuh.repo_commit_messages("vanipy", "alpha", self.dir)
        self.assertEqual(len(commits), 2)
        self.assertEqual(commits[0]["subject"], "subject here")
        self.assertEqual(commits[0]["body"], "body here")
        self.assertEqual(commits[1]["author"], ("", ""))

class IconModes(unittest.TestCase):
    """check_icon's first decisions: a note, a custom icon, an adaptive icon, and
    the directories the single-variant convention forbids."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clone = os.path.join(self.dir, "clone")
        self.res = os.path.join(self.clone, "app", "src", "main", "res")
        os.makedirs(self.res)
        with open(os.path.join(self.clone, "app", "src", "main", "AndroidManifest.xml"),
                  "w", encoding="utf-8") as f:
            f.write('<manifest><application android:icon="@drawable/ic_launcher"/></manifest>')

    def rows(self, proj):
        rep = patuh.Report()
        patuh.check_icon(rep, dict({"app": "alpha", "module": "app"}, **proj),
                         self.clone, {"icon_family": CONV}, "1.2.3")
        return {row[2]: (row[1], row[3]) for row in rep.rows}

    def test_a_note_is_reported_before_the_mode(self):
        rows = self.rows({"icon_note": "the family badge is the same, art differs"})
        self.assertEqual(rows["icon-note"][0], patuh.INFO)
        self.assertIn("art differs", rows["icon-note"][1])

    def test_a_custom_icon_is_a_visual_review_and_nothing_more(self):
        rows = self.rows({"icon_mode": "custom"})
        self.assertEqual(rows["icon-custom"][0], patuh.REVIEW)
        self.assertNotIn("icon-variants", rows, "a custom icon has no family geometry to measure")

    def test_an_adaptive_icon_is_a_visual_review_and_nothing_more(self):
        rows = self.rows({"icon_mode": "adaptive"})
        self.assertEqual(rows["icon-adaptive"][0], patuh.REVIEW)
        self.assertNotIn("icon-variants", rows)

    def test_adaptive_icon_xml_in_the_family_mode_is_a_fail(self):
        d = os.path.join(self.res, "mipmap-anydpi-v26")
        os.makedirs(d)
        with open(os.path.join(d, "ic_launcher.xml"), "w", encoding="utf-8") as f:
            f.write("<adaptive-icon/>")
        rows = self.rows({})
        self.assertEqual(rows["icon-adaptive"][0], patuh.FAIL)
        self.assertIn("mipmap-anydpi-v26", rows["icon-adaptive"][1])
        self.assertIn("ic_launcher.xml", rows["icon-adaptive"][1])

    def test_a_density_ladder_is_a_fail_that_names_every_variant(self):
        d = os.path.join(self.res, "drawable-xxhdpi")
        os.makedirs(d)
        with open(os.path.join(d, "ic_launcher.png"), "wb") as f:
            f.write(b"png")
        rows = self.rows({})
        self.assertEqual(rows["icon-variants"][0], patuh.FAIL)
        self.assertIn("drawable-xxhdpi (ic_launcher.png)", rows["icon-variants"][1])
        self.assertEqual(rows["icon-adaptive"], (patuh.PASS, "no adaptive icon XML"))

    def test_a_monochrome_layer_is_found_in_a_file_name_and_in_an_element(self):
        d = os.path.join(self.res, "drawable")
        os.makedirs(d)
        with open(os.path.join(d, "ic_launcher_monochrome.png"), "wb") as f:
            f.write(b"png")
        rows = self.rows({})
        self.assertEqual(rows["icon-monochrome"][0], patuh.FAIL)
        self.assertIn("ic_launcher_monochrome.png", rows["icon-monochrome"][1])

        with open(os.path.join(d, "layers.xml"), "w", encoding="utf-8") as f:
            f.write("<layer-list><monochrome/></layer-list>")
        rows = self.rows({})
        self.assertIn("layers.xml (<monochrome> element)", rows["icon-monochrome"][1])

    def test_a_resource_directory_that_is_missing_or_holds_a_plain_file(self):
        shutil.rmtree(self.res)
        rows = self.rows({})
        self.assertEqual(rows["icon-single"], (patuh.FAIL, "missing res/drawable/ic_launcher.png"))
        self.assertEqual(rows["icon-variants"][0], patuh.PASS, "nothing to walk, nothing to report")

        os.makedirs(self.res)
        with open(os.path.join(self.res, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("a file where a resource directory would be")
        rows = self.rows({})
        self.assertEqual(rows["icon-variants"][0], patuh.PASS, "a plain file in res/ is not a density dir")

    def test_a_drawable_directory_without_a_launcher_icon_is_not_a_variant(self):
        d = os.path.join(self.res, "drawable-hdpi")
        os.makedirs(d)
        with open(os.path.join(d, "other.png"), "wb") as f:
            f.write(b"png")
        rows = self.rows({})
        self.assertEqual(rows["icon-variants"], (patuh.PASS, "no density mipmaps or extra launcher drawables"))

    def test_a_vector_drawable_instead_of_the_png_is_a_visual_review(self):
        d = os.path.join(self.res, "drawable")
        os.makedirs(d)
        with open(os.path.join(d, "ic_launcher.xml"), "w", encoding="utf-8") as f:
            f.write("<vector/>")
        rows = self.rows({})
        self.assertEqual(rows["icon-single"][0], patuh.REVIEW)
        self.assertIn("vector drawable", rows["icon-single"][1])

    def test_a_drawable_that_is_the_right_size_still_skips_when_pillow_is_absent(self):
        d = os.path.join(self.res, "drawable")
        os.makedirs(d)
        make_family_icon("1.2.3").save(os.path.join(d, "ic_launcher.png"))
        saved = patuh._PIL
        self.addCleanup(lambda: setattr(patuh, "_PIL", saved))
        patuh._PIL = ("missing", None)
        rows = self.rows({})
        self.assertEqual(rows["icon-single"][0], patuh.PASS)
        self.assertEqual(rows["icon-pixels"][0], patuh.SKIP)
        self.assertIn("Pillow", rows["icon-pixels"][1])


class ReleaseCheck(unittest.TestCase):
    """check_release: one arm per shape a release can be in.

    latest_release is replaced, so these judge check_release's own decisions:
    what a refused read, an absent release, a bad tag, a missing or misnamed
    asset, a sidecar, a missing digest, a stale gallery card and an unchanged
    download each become.
    """

    CONV = {"owner": "vanipy", "android": {"apk_name_pattern": "{app}-v{version}.apk"}}
    DATA = b"an apk, honestly"
    SHA = hashlib.sha256(DATA).hexdigest()

    def setUp(self):
        self.saved = {name: getattr(patuh, name) for name in
                      ["latest_release", "fetch_bytes", "check_packaged_package",
                       "check_packaged_icon"]}
        self.addCleanup(self.restore)
        self.packaged = []
        self.stub(latest_release=lambda owner, repo, prefix=None: None,
                  fetch_bytes=lambda url: self.DATA,
                  check_packaged_package=lambda *a: self.packaged.append("package"),
                  check_packaged_icon=lambda *a: self.packaged.append("icon"))

    def restore(self):
        for name, value in self.saved.items():
            setattr(patuh, name, value)

    def stub(self, **values):
        for name, value in values.items():
            setattr(patuh, name, value)

    def release(self, tag="v1.2.3", assets=None):
        rel = {"tag_name": tag, "assets": assets if assets is not None else []}
        self.stub(latest_release=lambda owner, repo, prefix=None: rel)
        return rel

    def asset(self, name="alpha-v1.2.3.apk", digest=None):
        return {"name": name, "digest": "sha256:" + (digest if digest is not None else self.SHA),
                "browser_download_url": "https://example.invalid/" + name}

    def run_release(self, verify=False, cache=None, gallery=None, proj=None):
        rep = patuh.Report()
        rel = patuh.check_release(rep, dict({"app": "alpha", "repo": "alpha"}, **(proj or {})),
                                  self.CONV, gallery, verify, "/tmp", cache=cache)
        return rel, {row[2]: (row[1], row[3]) for row in rep.rows}

    def test_a_refused_read_is_a_skip_not_a_failure(self):
        def boom(*a, **k):
            raise RuntimeError("403")
        self.stub(latest_release=boom)
        rel, rows = self.run_release()
        self.assertEqual(rel, None)
        self.assertEqual(rows["release"][0], patuh.SKIP)
        self.assertIn("GitHub API error: 403", rows["release"][1])

    def test_no_release_yet_is_a_skip_that_names_the_line(self):
        rel, rows = self.run_release()
        self.assertEqual(rows["release"], (patuh.SKIP, "no release yet"))
        _, rows = self.run_release(proj={"release_tag_prefix": "v2"})
        self.assertEqual(rows["release"][1], "no release yet on the v2* line")

    def test_a_tag_that_is_not_vX_Y_Z_fails_and_the_release_still_comes_back(self):
        rel = self.release(tag="1.2.3")
        got, rows = self.run_release()
        self.assertEqual(rows["release-tag"], (patuh.FAIL, "tag '1.2.3' is not vX.Y.Z"))
        self.assertIs(got, rel)

    def test_a_clean_release_passes_every_release_row(self):
        self.release(assets=[self.asset()])
        _, rows = self.run_release()
        self.assertEqual(rows["release-tag"], (patuh.PASS, "latest release v1.2.3"))
        self.assertEqual(rows["release-apk-name"], (patuh.PASS, "alpha-v1.2.3.apk"))
        self.assertEqual(rows["release-sidecar"], (patuh.PASS, "no checksum sidecar asset"))
        self.assertIn("asset digest", rows["release-digest"][1])

    def test_a_prefixed_line_says_so_on_the_tag_row(self):
        self.release(assets=[self.asset()])
        _, rows = self.run_release(proj={"release_tag_prefix": "v1"})
        self.assertEqual(rows["release-tag"][1], "latest release v1.2.3 (v1* line)")

    def test_a_misnamed_or_absent_asset_fails_with_what_was_there(self):
        self.release(assets=[self.asset("alpha-1.2.3.apk")])
        _, rows = self.run_release()
        self.assertEqual(rows["release-apk-name"][0], patuh.FAIL)
        self.assertIn("want alpha-v1.2.3.apk", rows["release-apk-name"][1])

        self.release(assets=[])
        _, rows = self.run_release()
        self.assertEqual(rows["release-apk-name"],
                         (patuh.FAIL, "release has no assets; want alpha-v1.2.3.apk"))

    def test_a_checksum_sidecar_is_a_fail(self):
        self.release(assets=[self.asset(), self.asset("alpha-v1.2.3.apk.sha256")])
        _, rows = self.run_release()
        self.assertEqual(rows["release-sidecar"][0], patuh.FAIL)
        self.assertIn("alpha-v1.2.3.apk.sha256", rows["release-sidecar"][1])

    def test_an_asset_with_no_digest_fails_where_a_missing_asset_says_nothing(self):
        self.release(assets=[{"name": "alpha-v1.2.3.apk", "digest": None,
                              "browser_download_url": "https://example.invalid/x"}])
        _, rows = self.run_release()
        self.assertEqual(rows["release-digest"][0], patuh.FAIL)
        self.assertIn("no sha256 digest", rows["release-digest"][1])

        self.release(assets=[])
        _, rows = self.run_release()
        self.assertNotIn("release-digest", rows, "nothing was published to digest")

    def test_a_stale_gallery_card_and_a_mismatched_checksum_fail(self):
        self.release(assets=[self.asset()])
        _, rows = self.run_release(gallery={"version": "1.2.2", "sha256": "0" * 64})
        self.assertEqual(rows["gallery-version"][0], patuh.FAIL)
        self.assertIn("gallery says 1.2.2", rows["gallery-version"][1])
        self.assertEqual(rows["gallery-sha256"], (patuh.FAIL, "gallery checksum != published checksum"))

        _, rows = self.run_release(gallery={"version": "1.2.3", "sha256": self.SHA.upper()})
        self.assertEqual(rows["gallery-version"], (patuh.PASS, "gallery card matches release"))
        self.assertEqual(rows["gallery-sha256"][0], patuh.PASS)

        _, rows = self.run_release(gallery={"version": "1.2.3"})
        self.assertNotIn("gallery-sha256", rows, "a card with no checksum claims nothing to compare")

    def test_an_unchanged_asset_digest_skips_the_download_and_says_why(self):
        self.release(assets=[self.asset()])
        cache = {"apks": {"alpha": {"asset": "alpha-v1.2.3.apk", "sha256": self.SHA,
                                    "verified_at": "2026-12-01T00:00:00Z"}}}
        _, rows = self.run_release(verify=True, cache=cache)
        self.assertEqual(rows["release-download"][0], patuh.PASS)
        self.assertIn("download skipped", rows["release-download"][1])
        self.assertEqual(rows["apk-reread"][0], patuh.INFO)
        self.assertEqual(self.packaged, [], "the bytes were not read again")

    def test_a_fresh_download_is_hashed_and_its_contents_checked(self):
        self.release(assets=[self.asset()])
        cache = {}
        _, rows = self.run_release(verify=True, cache=cache)
        self.assertEqual(rows["release-download"],
                         (patuh.PASS, "downloaded APK sha256 matches published checksum"))
        self.assertEqual(self.packaged, ["package", "icon"])
        self.assertEqual(cache["apks"]["alpha"]["sha256"], self.SHA)

    def test_a_download_that_does_not_match_is_a_mismatch(self):
        self.release(assets=[self.asset(digest="0" * 64)])
        _, rows = self.run_release(verify=True, cache={})
        self.assertEqual(rows["release-download"], (patuh.FAIL, "downloaded APK sha256 MISMATCH"))

class PackagedIcon(unittest.TestCase):
    """check_packaged_icon: the launcher icon that actually ships inside the APK."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        from PIL import Image
        self.Image = Image
        self.saved = {name: getattr(patuh, name) for name in ["pil"]}
        self.addCleanup(lambda: [setattr(patuh, k, v) for k, v in self.saved.items()])

    def png(self, size=192, color=(58, 140, 100, 255)):
        buf = io.BytesIO()
        self.Image.new("RGBA", (size, size), color).save(buf, "PNG")
        return buf.getvalue()

    def apk(self, entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data in entries.items():
                z.writestr(name, data)
        return buf.getvalue()

    def rows(self, apk_bytes, proj=None):
        rep = patuh.Report()
        patuh.check_packaged_icon(rep, dict({"app": "alpha"}, **(proj or {})),
                                  {"icon_family": CONV}, apk_bytes, "1.2.3")
        return {row[2]: (row[1], row[3]) for row in rep.rows}

    def test_a_custom_icon_is_not_measured_and_a_missing_pillow_skips(self):
        apk = self.apk({"res/drawable/ic_launcher.png": self.png()})
        self.assertEqual(self.rows(apk, {"icon_mode": "custom"}), {},
                         "a custom icon has no family geometry to measure")

        patuh.pil = lambda: ("missing",)
        rows = self.rows(apk)
        self.assertEqual(rows["apk-icon"][0], patuh.SKIP)
        self.assertIn("Pillow", rows["apk-icon"][1])

    def test_extra_variants_inside_the_apk_are_a_fail(self):
        apk = self.apk({"res/drawable/ic_launcher.png": self.png(),
                        "res/mipmap-xxhdpi/ic_launcher.png": self.png(144)})
        rows = self.rows(apk)
        self.assertEqual(rows["apk-icon-variants"][0], patuh.FAIL)
        self.assertIn("mipmap-xxhdpi/ic_launcher.png", rows["apk-icon-variants"][1])

    def test_the_single_drawable_is_measured_against_the_convention(self):
        rows = self.rows(self.apk({"res/drawable/ic_launcher.png": self.png(192)}))
        self.assertEqual(rows["apk-icon-variants"],
                         (patuh.PASS, "APK ships only the single drawable launcher icon"))
        self.assertEqual(rows["apk-icon-size"], (patuh.PASS, "packaged drawable is 192x192"))

        rows = self.rows(self.apk({"res/drawable/ic_launcher.png": self.png(96)}))
        self.assertEqual(rows["apk-icon-size"][0], patuh.FAIL)
        self.assertIn("want 192x192", rows["apk-icon-size"][1])

    def test_obfuscated_paths_fall_back_to_the_density_sized_square(self):
        apk = self.apk({"res/aB.png": self.png(192), "res/cD.png": self.png(432)})
        rows = self.rows(apk)
        self.assertEqual(rows["apk-icon"][0], patuh.INFO)
        self.assertIn("resource paths obfuscated", rows["apk-icon"][1])
        self.assertIn("192px", rows["apk-icon"][1])

    def test_a_square_that_is_not_a_density_size_still_gets_read(self):
        # 200px is not a launcher density, so it sorts after the known sizes
        apk = self.apk({"res/aB.png": self.png(200)})
        rows = self.rows(apk)
        self.assertEqual(rows["apk-icon"][0], patuh.INFO)
        self.assertIn("200px", rows["apk-icon"][1])

    def test_an_entry_that_is_not_an_image_is_passed_over(self):
        apk = self.apk({"res/aB.png": b"not a png at all", "res/cD.png": self.png(192)})
        rows = self.rows(apk)
        self.assertIn("192px", rows["apk-icon"][1])

    def test_a_small_or_oblong_png_is_not_a_launcher_candidate(self):
        """The obfuscated-path fallback takes square PNGs of at least 144px: a
        small square and an oblong one are stepped over, and the real icon is
        still the one that gets measured."""
        oblong = io.BytesIO()
        self.Image.new("RGBA", (200, 100), (58, 140, 100, 255)).save(oblong, "PNG")
        apk = self.apk({"res/aB.png": self.png(96), "res/eF.png": oblong.getvalue(),
                        "res/cD.png": self.png(192)})
        rows = self.rows(apk)
        self.assertEqual(rows["apk-icon"][0], patuh.INFO)
        self.assertIn("192px", rows["apk-icon"][1])

    def test_an_apk_with_no_icon_at_all_fails(self):
        rows = self.rows(self.apk({"res/values/strings.xml": b"<resources/>"}))
        self.assertEqual(rows["apk-icon"], (patuh.FAIL, "no launcher icon found inside APK"))

class Plumbing(unittest.TestCase):
    """The small pieces every check stands on: the rate-limit note, api_get,
    ensure_clone, remote_head, source_key and the cache files."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.saved = {"urlopen": patuh.urllib.request.urlopen, "subprocess": patuh.subprocess,
                      "GH_TOKEN": patuh.GH_TOKEN, "RATE_LIMIT": dict(patuh.RATE_LIMIT)}
        self.addCleanup(self.restore)
        patuh.RATE_LIMIT.update({"hit": False, "detail": ""})

    def restore(self):
        patuh.urllib.request.urlopen = self.saved["urlopen"]
        patuh.subprocess = self.saved["subprocess"]
        patuh.GH_TOKEN = self.saved["GH_TOKEN"]
        patuh.RATE_LIMIT.update(self.saved["RATE_LIMIT"])

    def http_error(self, code, headers=None):
        import email.message
        hdrs = email.message.Message()
        for key, value in (headers or {}).items():
            hdrs[key] = value
        return urllib.error.HTTPError("https://api.github.com/x", code, "refused", hdrs, None)

    def test_the_rate_limit_note_reads_the_headers_and_the_status(self):
        patuh._note_rate_limit(self.http_error(403, {"x-ratelimit-remaining": "0",
                                                     "x-ratelimit-reset": "1700000000"}))
        self.assertTrue(patuh.RATE_LIMIT["hit"])
        self.assertIn("window resets at 2023-11-14T22:13:20Z", patuh.RATE_LIMIT["detail"])

        patuh.RATE_LIMIT.update({"hit": False, "detail": ""})
        patuh._note_rate_limit(self.http_error(429))
        self.assertTrue(patuh.RATE_LIMIT["hit"])
        self.assertNotIn("resets", patuh.RATE_LIMIT["detail"])

        patuh.RATE_LIMIT.update({"hit": False, "detail": ""})
        patuh._note_rate_limit(self.http_error(500))
        self.assertFalse(patuh.RATE_LIMIT["hit"], "a server error is not a spent budget")

    def test_a_refusal_with_unreadable_headers_is_not_a_rate_limit(self):
        class BadHeaders:
            def get(self, key, default=None):
                raise RuntimeError("no headers here")

        class Refusal:
            headers = BadHeaders()
            code = None

        patuh._note_rate_limit(Refusal())
        self.assertFalse(patuh.RATE_LIMIT["hit"])

    def test_api_get_returns_json_and_raises_a_rate_limit(self):
        seen = {}

        class Response:
            def read(self):
                return b'{"ok": true}'

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake(req, timeout=None):
            seen["req"] = req
            return Response()

        patuh.GH_TOKEN = "a-token"
        patuh.urllib.request.urlopen = fake
        self.assertEqual(patuh.api_get("https://api.github.com/plumbing-one"), {"ok": True})
        self.assertEqual(seen["req"].get_header("Authorization"), "Bearer a-token")

        patuh.GH_TOKEN = ""
        patuh.api_get("https://api.github.com/plumbing-two")
        self.assertIsNone(seen["req"].get_header("Authorization"),
                          "no token, no authorization header")

        def refused(req, timeout=None):
            raise self.http_error(403, {"x-ratelimit-remaining": "0"})

        patuh.urllib.request.urlopen = refused
        with self.assertRaises(urllib.error.HTTPError):
            patuh.api_get("https://api.github.com/plumbing-three")
        self.assertTrue(patuh.RATE_LIMIT["hit"], "the refusal is recorded as the rate limit it is")

    def test_ensure_clone_reuses_then_clones_then_falls_back_to_the_cache(self):
        workdir = os.path.join(self.dir, "work")
        os.makedirs(os.path.join(workdir, "alpha", ".git"))
        self.assertEqual(patuh.ensure_clone("vanipy", "alpha", workdir, True),
                         os.path.join(workdir, "alpha"))

        calls = []

        class Fake:
            CalledProcessError = subprocess.CalledProcessError

            @staticmethod
            def run(args, **k):
                calls.append(args)
                os.makedirs(os.path.join(workdir, "beta", ".git"))

        patuh.subprocess = Fake
        self.assertEqual(patuh.ensure_clone("vanipy", "beta", workdir, False),
                         os.path.join(workdir, "beta"))
        self.assertIn("https://github.com/vanipy/beta", calls[0])

        cached = os.path.join(self.dir, "already-here")
        os.makedirs(cached)
        self.assertEqual(patuh.ensure_clone("vanipy", "gamma", workdir, True, cache_repo=cached), cached)

    def test_remote_head_reads_ls_remote_and_says_nothing_when_it_cannot(self):
        class Fake:
            CalledProcessError = subprocess.CalledProcessError

            @staticmethod
            def run(args, **k):
                class Out:
                    stdout = "abc1234def\tHEAD\n"
                return Out()

        patuh.subprocess = Fake
        self.assertEqual(patuh.remote_head("vanipy", "alpha"), "abc1234def")

        class Empty:
            CalledProcessError = subprocess.CalledProcessError

            @staticmethod
            def run(args, **k):
                class Out:
                    stdout = ""
                return Out()

        patuh.subprocess = Empty
        self.assertIsNone(patuh.remote_head("vanipy", "alpha"))

        class Broken:
            CalledProcessError = subprocess.CalledProcessError

            @staticmethod
            def run(args, **k):
                raise subprocess.CalledProcessError(128, "git")

        patuh.subprocess = Broken
        self.assertIsNone(patuh.remote_head("vanipy", "alpha"))

    def test_the_source_key_covers_the_commit_the_rules_and_the_checker(self):
        conv = {"owner": "vanipy"}
        proj = {"app": "alpha", "repo": "alpha"}
        self.assertIsNone(patuh.source_key(conv, proj, None), "no commit, no key")
        key = patuh.source_key(conv, proj, "abc1234")
        self.assertEqual(len(key), 64)
        self.assertEqual(key, patuh.source_key(conv, proj, "abc1234"))
        self.assertNotEqual(key, patuh.source_key(conv, proj, "def5678"))
        self.assertNotEqual(key, patuh.source_key(conv, dict(proj, module="wear"), "abc1234"))
        self.assertNotEqual(key, patuh.source_key(dict(conv, owner="other"), proj, "abc1234"))

    def test_the_cache_file_is_read_leniently_and_written_atomically_enough(self):
        self.assertIsNone(patuh.load_cache(None))
        missing = os.path.join(self.dir, "nothing.json")
        self.assertEqual(patuh.load_cache(missing), {})
        not_a_dict = os.path.join(self.dir, "list.json")
        with open(not_a_dict, "w", encoding="utf-8") as f:
            f.write("[1, 2, 3]")
        self.assertEqual(patuh.load_cache(not_a_dict), {})
        good = os.path.join(self.dir, "cache.json")
        patuh.save_cache(good, {"repos": {}})
        with open(good, encoding="utf-8") as f:
            written = f.read()
        self.assertEqual(json.loads(written), {"repos": {}})
        self.assertTrue(written.endswith("\n"))
        patuh.save_cache(None, {"repos": {}})
        patuh.save_cache(good, None)

        blocker = os.path.join(self.dir, "blocker")
        with open(blocker, "w", encoding="utf-8") as f:
            f.write("a file where a directory would go")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            patuh.save_cache(os.path.join(blocker, "cache.json"), {"repos": {}})
        self.assertIn("cache not saved", err.getvalue())

class SmallHelpers(unittest.TestCase):
    """resolve_string and pil: what a label reference resolves to, and what the
    pixel checks do when Pillow is the wrong version or absent."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.saved_pil = patuh._PIL
        self.addCleanup(lambda: setattr(patuh, "_PIL", self.saved_pil))
        self.saved_modules = dict(sys.modules)

    def tearDown(self):
        for name in ("PIL", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFont"):
            if name in self.saved_modules:
                sys.modules[name] = self.saved_modules[name]
            elif name in sys.modules:
                del sys.modules[name]

    def values(self, body, name="strings.xml"):
        vals = os.path.join(self.dir, "app", "src", "main", "res", "values")
        os.makedirs(vals, exist_ok=True)
        with open(os.path.join(vals, name), "w", encoding="utf-8") as f:
            f.write(body)

    def test_a_reference_that_is_not_a_string_resource_is_returned_as_it_is(self):
        self.assertIsNone(patuh.resolve_string(self.dir, "app", None))
        self.assertEqual(patuh.resolve_string(self.dir, "app", "@drawable/ic_launcher"),
                         "@drawable/ic_launcher")

    def test_a_non_xml_file_in_values_is_passed_over(self):
        # The values directory holds only the non-XML file first, so the loop has to pass over it
        # and reach the end: with both files present the result depended on os.listdir's order, and
        # on 28 December 2026 the scheduled run reported patuh.py's one uncovered branch as
        # 423->422, this loop's back edge, while the test that was meant to cover it passed.
        vals = os.path.join(self.dir, "app", "src", "main", "res", "values")
        os.makedirs(vals, exist_ok=True)
        with open(os.path.join(vals, "notes.txt"), "w", encoding="utf-8") as f:
            f.write("not a resource file")
        self.assertEqual(patuh.resolve_string(self.dir, "app", "@string/app_name"),
                         "@string/app_name", "a non-XML file is not a resource file")
        self.values("<resources><string name=\"app_name\">alpha</string></resources>")
        self.assertEqual(patuh.resolve_string(self.dir, "app", "@string/app_name"), "alpha")

    def test_a_string_reference_resolves_or_stays_a_reference(self):
        self.assertEqual(patuh.resolve_string(self.dir, "app", "@string/app_name"), "@string/app_name",
                         "no values directory yet")
        self.values("<resources><string name=\"other\">x</string></resources>")
        self.assertEqual(patuh.resolve_string(self.dir, "app", "@string/app_name"), "@string/app_name",
                         "a values file without that name leaves the reference alone")
        self.values("<resources><string name=\"app_name\">alpha</string></resources>")
        self.assertEqual(patuh.resolve_string(self.dir, "app", "@string/app_name"), "alpha")

    def test_pillow_the_wrong_version_is_named_not_used(self):
        patuh._PIL = None
        sys.modules["PIL"] = types.SimpleNamespace(__version__="9.9.9", Image=object(),
                                                   ImageDraw=object(), ImageFont=object())
        self.assertEqual(patuh.pil(), ("bad-version", "9.9.9"))

    def test_pillow_absent_is_reported_as_missing(self):
        patuh._PIL = None
        sys.modules["PIL"] = None
        self.assertEqual(patuh.pil(), ("missing", None))

    def test_pillow_the_expected_version_is_used(self):
        patuh._PIL = None
        self.assertEqual(patuh.pil()[0], "ok")
        self.assertEqual(patuh.pil(), patuh._PIL, "the answer is remembered, not recomputed")

class BadgeReading(unittest.TestCase):
    """read_badge and icon_pixel_checks when the pixels are not a clean badge.

    A masked-out badge, a badge made of noise, a font that is missing or is not
    the pinned one: each is a state the weekly run can meet on a real icon, and
    each has to end as a SKIP or a FAIL with its reason rather than a crash.
    """

    def test_no_text_pixels_at_all_reads_as_nothing_with_no_confidence(self):
        self.assertEqual(patuh.read_badge(set(), 192, CONV, FONT), (None, 0.0))

    def test_a_mask_that_is_noise_reads_as_nothing_rather_than_a_wrong_reading(self):
        import random
        rnd = random.Random(7)
        mask = set((rnd.randrange(120, 180), rnd.randrange(150, 190)) for _ in range(400))
        text, confidence = patuh.read_badge(mask, 192, CONV, FONT)
        self.assertIsNone(text, "noise is not a badge character")
        self.assertLess(confidence, 0.4)

    def test_a_missing_pinned_font_skips_the_badge_reading(self):
        from PIL import Image
        img = make_family_icon("1.2.3")
        out = patuh.icon_pixel_checks(img, "1.2.3", CONV,
                                      os.path.join(os.path.dirname(FONT), "no-such-font.ttf"))
        badge = [row for row in out if row[1] == "icon-badge-version"]
        self.assertEqual(badge[0][0], None)
        self.assertIn("pinned font missing", badge[0][2])

    def test_a_font_that_is_not_the_pinned_one_fails(self):
        img = make_family_icon("1.2.3")
        out = patuh.icon_pixel_checks(img, "1.2.3", CONV, os.path.join(os.path.dirname(FONT), "..",
                                                                     "conventions.json"))
        badge = [row for row in out if row[1] == "icon-badge-version"]
        self.assertEqual(badge[0][0], False)
        self.assertIn("sha256 mismatch", badge[0][2])

    def test_an_icon_with_no_version_asked_for_is_not_version_checked(self):
        """Nothing to compare against means no badge-version row at all, and the
        safe-circle check that follows it still runs."""
        out = patuh.icon_pixel_checks(make_family_icon("1.2.3"), "", CONV, FONT)
        self.assertNotIn("icon-badge-version", results_by_id(out),
                         "no version was asked for, so there is nothing to compare")
        self.assertIn("icon-safe-circle", results_by_id(out),
                      "skipping the version row must not skip the rest of the checks")

    def test_an_icon_too_narrow_to_read_a_badge_is_not_version_checked(self):
        """Below 144px the characters cannot be separated, so the version row is
        left out rather than guessed from a smear."""
        from PIL import Image
        img = make_family_icon("1.2.3").resize((128, 128), Image.LANCZOS)
        out = patuh.icon_pixel_checks(img, "1.2.3", CONV, FONT)
        self.assertNotIn("icon-badge-version", results_by_id(out))

class DamagedIcons(unittest.TestCase):
    """icon_pixel_checks on icons that are the family shape but not a clean badge.

    A strip with a hole in it, a strip with no text, and a strip full of noise
    are all things a render can produce, and each has to be reported as what it
    is rather than read as a passing icon or a wrong version.
    """

    def rows(self, img, font=None):
        out = patuh.icon_pixel_checks(img, "1.2.3", CONV, font or FONT)
        return {cid: (ok, msg) for ok, cid, msg in out}

    def test_a_strip_row_that_is_not_opaque_fails_by_name(self):
        from PIL import ImageDraw
        img = make_family_icon("1.2.3")
        y0 = int(192 * CONV["strip_top"])
        # a band, not one row: the strip top is detected from the pixels, so the
        # row it lands on can be a pixel either side of the nominal one
        ImageDraw.Draw(img).rectangle([0, y0 + 2, 120, y0 + 8], fill=(0, 0, 0, 0))
        rows = self.rows(img)
        self.assertEqual(rows["icon-strip-width"][0], False)
        self.assertIn("only", rows["icon-strip-width"][1])
        self.assertIn("opaque", rows["icon-strip-width"][1])

    def test_a_strip_with_no_text_says_so_and_stops(self):
        from PIL import ImageDraw
        img = make_family_icon("1.2.3")
        y0 = int(192 * CONV["strip_top"])
        ImageDraw.Draw(img).rectangle([0, y0 + 3, 191, 189], fill=(43, 55, 79, 255))
        rows = self.rows(img)
        self.assertEqual(rows["icon-badge-text"], (False, "no badge text pixels found"))
        self.assertNotIn("icon-badge-version", rows, "nothing to read, so nothing is claimed")

    def test_a_strip_full_of_noise_is_an_unreadable_badge_not_a_wrong_version(self):
        import random
        from PIL import ImageDraw
        rnd = random.Random(11)
        img = make_family_icon("1.2.3")
        y0 = int(192 * CONV["strip_top"])
        draw = ImageDraw.Draw(img)
        for _ in range(900):
            x = rnd.randrange(20, 172)
            y = rnd.randrange(y0 + 6, 186)
            draw.point((x, y), fill=(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256), 255))
        rows = self.rows(img)
        ok, message = rows["icon-badge-version"]
        self.assertIsNone(ok, "an unreadable badge is a skip, not a pass or a failure")
        self.assertIn("unreadable", message)

class TestPaths(unittest.TestCase):
    """check_test_paths and check_naming: a test that writes outside its project,
    and a name that breaks the no-L/no-R rule."""

    CONV = {"naming": {"forbid_chars": ["l", "r"], "forbid_first_chars": ["i"]}}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clone = os.path.join(self.dir, "clone")
        os.makedirs(self.clone)

    def test_what_counts_as_a_hardcoded_path(self):
        hard = patuh._hardcoded_test_path
        self.assertFalse(hard("relative/path", ""), "not absolute")
        self.assertFalse(hard("/", ""), "a bare slash is nothing to write to")
        self.assertTrue(hard("/tmp", 'new File("/tmp")'), "a known root on its own")
        self.assertTrue(hard("/tmp/x.txt", 'new File("/tmp/x.txt")'), "under a known root")
        self.assertFalse(hard("/tmp/${name}", ""), "built from something, not hardcoded")
        self.assertFalse(hard("/tmp/%s", ""))
        self.assertFalse(hard("/tmp/{0}", ""))
        self.assertTrue(hard("/srv/data.txt", 'new File("/srv/data.txt")'),
                        "an absolute path with a file extension on a line that touches a file")
        self.assertFalse(hard("/srv/data.txt", 'assertEquals("/srv/data.txt", x)'),
                         "the same path on a line that touches no file")
        self.assertFalse(hard("/srv/data", 'new File("/srv/data")'),
                         "no extension, so nothing that looks like a file to write")

    def write(self, rel, text):
        path = os.path.join(self.clone, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def rows(self):
        rep = patuh.Report()
        patuh.check_test_paths(rep, {"app": "alpha"}, self.clone, self.CONV)
        return {row[2]: (row[1], row[3]) for row in rep.rows}

    def test_no_test_sources_is_a_skip_not_a_pass(self):
        self.write("app/src/main/Main.kt", "class Main")
        rows = self.rows()
        self.assertEqual(rows["test-paths"][0], patuh.SKIP)
        self.assertIn("no test sources", rows["test-paths"][1])

    def test_a_resource_file_in_a_test_directory_is_not_a_test_source(self):
        self.write("app/src/test/A.kt", "val x = 1\n")
        self.write("app/src/test/notes.txt", "a resource, not a test\n")
        rows = self.rows()
        self.assertEqual(rows["test-paths"][0], patuh.PASS)
        self.assertIn("1 test source file(s)", rows["test-paths"][1])

    def test_a_clean_test_source_passes_with_its_count(self):
        self.write("app/src/test/A.kt", "val x = 1\n")
        self.write("app/src/androidTest/B.java", "class B {}\n")
        rows = self.rows()
        self.assertEqual(rows["test-paths"][0], patuh.PASS)
        self.assertIn("2 test source file(s)", rows["test-paths"][1])

    def test_offenders_are_listed_and_a_long_list_is_cut(self):
        body = "".join('val p%d = new File("/tmp/x%d.txt")\n' % (i, i) for i in range(8))
        self.write("app/src/test/Bad.kt", body)
        rows = self.rows()
        self.assertEqual(rows["test-paths"][0], patuh.FAIL)
        self.assertIn("8 hardcoded absolute path(s)", rows["test-paths"][1])
        self.assertIn("(+2 more)", rows["test-paths"][1])

    def test_build_output_and_git_directories_are_not_read(self):
        self.write("app/build/src/test/Generated.kt", 'val p = new File("/tmp/x.txt")\n')
        self.write(".git/src/test/Odd.kt", 'val p = new File("/tmp/x.txt")\n')
        rows = self.rows()
        self.assertEqual(rows["test-paths"][0], patuh.SKIP, "nothing to read outside the sources")

    def test_a_test_source_that_cannot_be_read_is_a_warning(self):
        # a dangling symlink with a test suffix: listed by the walk, unreadable when opened
        self.write("app/src/test/Real.kt", "val x = 1\n")
        os.symlink(os.path.join(self.clone, "gone.kt"),
                   os.path.join(self.clone, "app/src/test/Locked.kt"))
        rep = patuh.Report()
        patuh.check_test_paths(rep, {"app": "alpha"}, self.clone, self.CONV)
        warnings = [row for row in rep.rows if row[1] == patuh.WARN]
        self.assertEqual(len(warnings), 1, "the file is named, not silently skipped")
        self.assertIn("could not read Locked.kt", warnings[0][3])
        self.assertIn("2 test source file(s)", rep.text(), "the unreadable one is still counted")

    def test_a_name_with_a_forbidden_letter_or_a_leading_i_warns(self):
        rep = patuh.Report()
        patuh.check_naming(rep, {"app": "lampu", "repo": "sorot"}, self.CONV)
        text = rep.text()
        self.assertIn("contains l", text)
        self.assertIn("contains r", text)

        rep = patuh.Report()
        patuh.check_naming(rep, {"app": "ikan", "repo": "ikan"}, self.CONV)
        self.assertIn("leading i", rep.text())

        rep = patuh.Report()
        patuh.check_naming(rep, {"app": "bendang", "repo": "bendang"}, self.CONV)
        self.assertNotIn("WARN", rep.text())

class RegistryChecks(unittest.TestCase):
    """live_repo_state, check_registry_coverage and check_default_branch: the
    registry against the live owner listing, in both directions."""

    def rows(self, projects, repositories, repo_state=None):
        rep = patuh.Report()
        patuh.check_registry_coverage(rep, projects, repositories, repo_state)
        return rep

    def test_a_404_is_the_only_answer_that_proves_deletion(self):
        def present(url):
            return {"name": "alpha"}

        def gone(url):
            raise urllib.error.HTTPError(url, 404, "not found", None, None)

        def refused(url):
            raise urllib.error.HTTPError(url, 500, "server error", None, None)

        def offline(url):
            raise RuntimeError("no route to host")

        saved = patuh.api_get
        self.addCleanup(lambda: setattr(patuh, "api_get", saved))
        for fn, want in ((present, ("present", "")), (gone, ("gone", "")),
                         (refused, ("unknown", "HTTP 500")), (offline, ("unknown", "no route to host"))):
            patuh.api_get = fn
            self.assertEqual(patuh.live_repo_state("vanipy", "alpha"), want)

    def test_the_listing_and_the_registry_must_agree_both_ways(self):
        projects = [{"repo": "alpha", "app": "alpha"},
                    {"repo": "private-one", "app": "p", "visibility": "private"},
                    {"repo": "old-one", "app": "o"}]
        repositories = [{"name": "alpha"}, {"name": "new-one"}]
        rep = self.rows(projects, repositories, lambda name: ("gone", ""))
        text = rep.text()
        self.assertIn("owner repository absent from registry", text)
        self.assertIn("private repository, absent from the public listing as expected", text)
        self.assertIn("registered repository no longer exists on GitHub", text)
        self.assertIn("registry-coverage", text)

    def test_an_unanswered_lookup_is_a_review_not_a_failure(self):
        rep = self.rows([{"repo": "alpha", "app": "alpha"}], [], lambda name: ("unknown", "HTTP 500"))
        self.assertIn("could not confirm the registered repository still exists (HTTP 500)", rep.text())
        self.assertIn("1 registered but absent", rep.text())

    def test_with_no_lookup_available_it_says_so_rather_than_guessing(self):
        rep = self.rows([{"repo": "alpha", "app": "alpha"}], [], None)
        self.assertIn("no repository lookup available", rep.text())

    def test_a_registered_repository_that_exists_but_is_unlisted_is_not_qualified(self):
        rep = self.rows([{"repo": "alpha", "app": "alpha"}], [], lambda name: ("present", ""))
        self.assertIn("presence is not qualification", rep.text())

    def test_agreement_passes_with_a_count(self):
        rep = self.rows([{"repo": "alpha", "app": "alpha"}], [{"name": "alpha"}])
        self.assertIn("1 owner repositories represented", rep.text())
        self.assertNotIn("FAIL", rep.text())

    def test_a_default_branch_that_is_not_the_expected_one_fails(self):
        rep = patuh.Report()
        patuh.check_default_branch(rep, [{"name": "alpha", "default_branch": "main"},
                                         {"name": "beta", "default_branch": "master"}],
                                   {"expected": "main"})
        text = rep.text()
        self.assertIn("beta", text)
        self.assertIn("default branch is master", text)
        self.assertNotIn("alpha", text)

class IdleWorkflows(unittest.TestCase):
    """check_idle_workflows: a workflow GitHub disabled, and a scheduled one in a
    repository that has gone quiet. Fail closed when the list cannot be read."""

    RULE = {"owner": "irvan-putra", "idle_days": 45}

    def repo(self, name="alpha", pushed="2026-01-01T00:00:00Z", archived=False):
        return {"name": name, "pushed_at": pushed, "archived": archived, "default_branch": "main"}

    def getter(self, workflows=None, source="on:\n  schedule:\n    - cron: '0 0 * * *'\n",
               fail_list=False, fail_blob=False):
        def get(url):
            if "/actions/workflows" in url:
                if fail_list:
                    raise RuntimeError("403 on the workflow list")
                return {"workflows": workflows if workflows is not None else []}
            if fail_blob:
                raise RuntimeError("404 on the contents")
            return {"content": base64.b64encode(source.encode()).decode()}
        return get

    def run_check(self, repositories, projects=None, **kw):
        rep = patuh.Report()
        patuh.check_idle_workflows(rep, projects or [], repositories, self.RULE, self.getter(**kw))
        return rep.text()

    def test_a_workflow_list_that_cannot_be_read_fails_closed(self):
        text = self.run_check([self.repo()], fail_list=True)
        self.assertIn("workflow list not verified", text)
        self.assertIn("403 on the workflow list", text)

    def test_a_workflow_github_disabled_for_inactivity_fails(self):
        text = self.run_check([self.repo()],
                              workflows=[{"name": "weekly.yml", "state": "disabled_inactivity", "path": "x"}])
        self.assertIn("weekly.yml is disabled by GitHub for inactivity", text)

    def test_a_scheduled_workflow_in_a_quiet_repository_fails(self):
        text = self.run_check([self.repo()],
                              workflows=[{"name": "weekly.yml", "state": "active", "path": ".github/workflows/weekly.yml"}])
        self.assertIn("is scheduled but the repository has been inactive 45+ days", text)

    def test_a_scheduled_workflow_in_an_active_repository_is_left_alone(self):
        text = self.run_check([self.repo(pushed="2099-01-01T00:00:00Z")],
                              workflows=[{"name": "weekly.yml", "state": "active", "path": "x"}])
        self.assertNotIn("inactive", text)
        self.assertIn("no workflow disabled for inactivity", text)

    def test_a_quiet_repository_whose_workflow_cannot_be_read_is_passed_over(self):
        text = self.run_check([self.repo()],
                              workflows=[{"name": "weekly.yml", "state": "active", "path": "x"}],
                              fail_blob=True)
        self.assertNotIn("is scheduled but", text)

    def test_a_quiet_repository_whose_push_time_cannot_be_read_is_passed_over(self):
        text = self.run_check([self.repo(pushed="not a date")],
                              workflows=[{"name": "weekly.yml", "state": "active", "path": "x"}])
        self.assertNotIn("is scheduled but", text)

    def test_an_archived_repository_is_not_audited_at_all(self):
        text = self.run_check([self.repo(archived=True)], fail_list=True)
        self.assertNotIn("workflow list not verified", text)

    def test_a_registered_private_repository_is_excluded_by_name(self):
        text = self.run_check([], projects=[{"repo": "secret", "visibility": "private"}])
        self.assertIn("private repository, excluded from the idle-workflows check", text)
        self.assertIn("1 private excluded", text)

class UpstreamContact(unittest.TestCase):
    """check_upstream_contact: nothing goes upstream unless the owner approved
    that exact item, and an upstream that cannot be read is reported, not failed."""

    RULE = {"owner": "irvan-putra", "allow": [{"upstream": "up/proj", "number": 7}],
            "gap": "issues and pull requests only"}

    def run_check(self, projects, items=None, fail=False):
        def get(url):
            if fail:
                raise RuntimeError("private upstream")
            if items is None:
                raise ValueError("unexpected response")
            return items
        rep = patuh.Report()
        patuh.check_upstream_contact(rep, projects, self.RULE, get)
        return rep.text()

    def test_an_approved_item_passes_with_the_count_of_approved_items(self):
        text = self.run_check([{"repo": "alpha", "upstream": "up/proj"}],
                              items=[{"number": 7, "title": "approved fix"}])
        self.assertIn("nothing upstream up/proj beyond the 1 item(s) he approved", text)
        self.assertIn("1 forks checked against 1 approved items", text)
        self.assertIn("issues and pull requests only", text,
                      "the report says what the check did not read")

    def test_an_unapproved_item_fails_and_is_named(self):
        text = self.run_check([{"repo": "alpha", "upstream": "up/proj"}],
                              items=[{"number": 7, "title": "approved"},
                                     {"number": 8, "title": "never asked",
                                      "pull_request": {"url": "x"}}])
        self.assertIn("contact upstream up/proj that the owner never approved", text)
        self.assertIn("pull request #8 never asked", text)

    def test_an_upstream_that_cannot_be_read_is_reported_not_failed(self):
        text = self.run_check([{"repo": "alpha", "upstream": "up/proj"}], fail=True)
        self.assertIn("upstream up/proj could not be read", text)
        self.assertIn("private upstream", text)
        self.assertNotIn("never approved", text)

    def test_a_response_that_is_not_a_list_is_unverified(self):
        text = self.run_check([{"repo": "alpha", "upstream": "up/proj"}], items={"message": "Not Found"})
        self.assertIn("could not be read", text)
        self.assertIn("unexpected response", text)

    def test_a_project_with_no_upstream_is_not_counted(self):
        text = self.run_check([{"repo": "alpha"}], items=[])
        self.assertIn("0 forks checked against 1 approved items", text)

class IdentityRules(unittest.TestCase):
    """_edits, _plain_local, maintainer_shaped_identity and unowned_identity: the
    rules that decide whether a commit identity belongs to somebody."""

    RULE = {"verified_emails": ["irvan@vanipy.com"], "maintainer_names": ["Irvan Putra"],
            "bot_patterns": ["[bot]", "actions@github.com"]}

    def test_the_edit_distance_is_the_plain_one(self):
        self.assertEqual(patuh._edits("same", "same"), 0)
        self.assertEqual(patuh._edits("", ""), 0)
        self.assertEqual(patuh._edits("abc", ""), 3)
        self.assertEqual(patuh._edits("", "abc"), 3)
        self.assertEqual(patuh._edits("irvan", "irvn"), 1)
        self.assertEqual(patuh._edits("irvan", "ivan"), 1)
        self.assertEqual(patuh._edits("irvan", "xxxxx"), 5)

    def test_a_local_part_is_compared_without_dots_or_a_tag(self):
        self.assertEqual(patuh._plain_local("irvan.putra"), "irvanputra")
        self.assertEqual(patuh._plain_local("irvan+github"), "irvan")
        self.assertEqual(patuh._plain_local("irvan.putra+ci"), "irvanputra")

    def test_a_near_miss_of_the_maintainers_address_is_refused(self):
        self.assertIn("one or two edits from the maintainer's address",
                      patuh.maintainer_shaped_identity("x", "irvan@vanipy.com".replace("irvan", "irvn"), self.RULE))
        # four edits away, so the distance rule does not catch it: only the dots do
        self.assertIn("with the dots or a tag changed",
                      patuh.maintainer_shaped_identity("x", "i.r.v.a.n@vanipy.com", self.RULE))
        self.assertIn("with the dots or a tag changed",
                      patuh.maintainer_shaped_identity("x", "irvan+github@vanipy.com", self.RULE))
        self.assertIn("the maintainer's own name",
                      patuh.maintainer_shaped_identity("Irvan-Putra", "someone@example.com", self.RULE))
        self.assertIsNone(patuh.maintainer_shaped_identity("Someone", "someone@example.com", self.RULE))

    def test_an_identity_belongs_to_somebody_only_when_the_family_knows_it(self):
        rule = self.RULE
        self.assertIsNone(patuh.unowned_identity("Irvan", "irvan@vanipy.com", rule))
        self.assertIn("not a contributor of his own repository",
                      patuh.unowned_identity("Irvan", "i.r.v.a.n@vanipy.com", rule))
        self.assertIsNone(patuh.unowned_identity("A Friend", "friend@example.com", rule,
                                                 recorded=["friend@example.com"]))
        self.assertIsNone(patuh.unowned_identity("dependabot[bot]", "bot@example.com", rule))
        self.assertEqual(patuh.unowned_identity("Nobody", "", rule),
                         "no address at all, so GitHub links the commit to nobody")
        self.assertIn("an address nobody here owns",
                      patuh.unowned_identity("Nobody", "nobody@example.com", rule))

class ContributorsAndBranches(unittest.TestCase):
    """repo_contributors, local_contributors and commit_branches: the small git
    readers the identity check uses, against real repositories."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)

    def repo(self, name="origin", contributors=None, branches=()):
        path = os.path.join(self.dir, name)
        os.makedirs(path, exist_ok=True)

        def run(*args):
            return subprocess.run(["git", "-C", path] + list(args),
                                  capture_output=True, text=True, check=True)
        run("init", "-q")
        run("config", "user.name", "Irvan")
        run("config", "user.email", "irvan@vanipy.com")
        with open(os.path.join(path, "f.txt"), "w", encoding="utf-8") as f:
            f.write("x")
        if contributors is not None:
            with open(os.path.join(path, "CONTRIBUTORS"), "w", encoding="utf-8") as f:
                f.write(contributors)
        run("add", "-A")
        run("commit", "-q", "-m", "first")
        for branch in branches:
            run("branch", branch)
        return path

    def test_a_repositorys_contributors_are_read_from_its_clone(self):
        origin = self.repo(contributors="N: Irvan Putra\nE: irvan@vanipy.com\n"
                                       "N: A Friend\nE: friend@example.com\n")
        workdir = os.path.join(self.dir, "work")
        os.makedirs(workdir)
        os.symlink(origin, os.path.join(workdir, "identities-alpha"))
        found = patuh.repo_contributors(workdir, "alpha")
        self.assertIn("irvan@vanipy.com", found)
        self.assertIn("friend@example.com", found)

    def test_a_repository_with_no_contributors_file_records_nobody(self):
        origin = self.repo(name="plain")
        workdir = os.path.join(self.dir, "work2")
        os.makedirs(workdir)
        os.symlink(origin, os.path.join(workdir, "identities-plain"))
        self.assertEqual(patuh.repo_contributors(workdir, "plain"), set())

    def test_the_local_contributors_are_read_from_the_checkout(self):
        origin = self.repo(name="local", contributors="N: A Friend\nE: friend@example.com\n")
        self.assertEqual(patuh.local_contributors(origin)("local"), {"friend@example.com"})
        bare = os.path.join(self.dir, "bare")
        os.makedirs(bare)
        self.assertEqual(patuh.local_contributors(bare)("local"), set(),
                         "a tree without the file records nobody")

    def test_the_branches_a_commit_sits_on_are_named_without_the_remote(self):
        origin = self.repo(name="branched", branches=["side", "other"])
        workdir = os.path.join(self.dir, "work3")
        os.makedirs(workdir)
        os.symlink(origin, os.path.join(workdir, "identities-branched"))
        sha = subprocess.run(["git", "-C", origin, "rev-parse", "HEAD"],
                             capture_output=True, text=True, check=True).stdout.strip()
        # the reader lists remote branches; point origin at itself so there are some
        subprocess.run(["git", "-C", origin, "update-ref", "refs/remotes/origin/main", sha], check=True)
        subprocess.run(["git", "-C", origin, "update-ref", "refs/remotes/origin/side", sha], check=True)
        self.assertEqual(patuh.commit_branches(workdir, "branched", sha), ["main", "side"])
        self.assertEqual(patuh.commit_branches(workdir, "branched", "0" * 40), [],
                         "a commit on no branch is on no branch")

class CommitTitles(unittest.TestCase):
    """check_commit_titles and named_issue: every commit since the rule started
    names the issue it belongs to, in its title or by a link in its body."""

    RULE = {"owner": "irvan-putra", "since": "2026-12-01T00:00:00Z"}

    def commit(self, sha, subject, body="", date="2026-12-20T00:00:00Z",
               author=("Irvan", "irvan@vanipy.com")):
        return {"sha": sha, "subject": subject, "body": body, "date": date, "author": author}

    def run_check(self, repositories, commits, rule=None, fail=False):
        def log(owner, name, workdir):
            if fail:
                raise RuntimeError("history not readable")
            return commits
        rep = patuh.Report()
        patuh.check_commit_titles(rep, repositories, dict(self.RULE, **(rule or {})), "/tmp", log=log)
        return rep.text()

    def test_a_rule_with_no_start_proves_nothing_and_fails(self):
        rep = patuh.Report()
        patuh.check_commit_titles(rep, [], {"owner": "x"}, "/tmp", log=lambda *a: [])
        self.assertIn("the rule names no start", rep.text())

    def test_a_commit_naming_its_issue_passes_and_one_that_does_not_fails(self):
        text = self.run_check([{"name": "alpha"}],
                              [self.commit("a" * 40, "fix: the thing (#6)"),
                               self.commit("b" * 40, "fix: another thing",
                                           body="see github.com/o/r/issues/7")])
        self.assertIn("every one of 2 commits since", text)

        text = self.run_check([{"name": "alpha"}], [self.commit("c" * 40, "fix: no issue here")])
        self.assertIn("1 of 1 commits since", text)
        self.assertIn("carry no issue number in the title and no issue link", text)

    def test_a_title_naming_several_issues_in_one_pair_of_parentheses_passes(self):
        """semat's 3b5c36a says "(#1, #2, #3, #4, #5)" and the check called it a commit with no
        issue number, because the pattern read one issue in one pair of parentheses. The rule
        asks for the issue number in the title; a list is that same statement, so the list is
        read. What the rule refuses is a number with no parentheses at all, which is still
        refused here, so widening the pattern did not empty the rule."""
        text = self.run_check([{"name": "alpha"}],
                              [self.commit("a" * 40, "docs: the board and the roadmap (#1, #2, #3, #4, #5)")])
        self.assertIn("every one of 1 commits since", text)

        text = self.run_check([{"name": "alpha"}], [self.commit("b" * 40, "fix: the thing #6")])
        self.assertIn("1 of 1 commits since", text)
        self.assertIn("carry no issue number in the title and no issue link", text)

    def test_bots_merges_old_commits_and_named_exceptions_are_exempt(self):
        commits = [self.commit("d" * 40, "chore: dependabot", author=("dependabot[bot]", "bot@x")),
                   self.commit("e" * 40, "Merge pull request #12 from o/branch"),
                   self.commit("f" * 40, "old work with no issue", date="2026-11-01T00:00:00Z"),
                   self.commit("1" * 40, "pushed before the rule with no issue")]
        text = self.run_check([{"name": "alpha"}], commits,
                              rule={"cannot_be_amended": [{"repo": "alpha", "sha": "1" * 40,
                                                           "why": "already pushed to a protected branch"}]})
        self.assertIn("every one of 0 commits since", text)
        self.assertIn("1 commit(s) named as not amendable", text)

    def test_an_exception_without_a_repository_a_sha_or_a_reason_fails(self):
        text = self.run_check([{"name": "alpha"}], [],
                              rule={"cannot_be_amended": [{"repo": "alpha", "sha": "", "why": "x"}]})
        self.assertIn("names no repository, no sha or no reason", text)

    def test_history_that_cannot_be_read_fails_rather_than_passing_quietly(self):
        text = self.run_check([{"name": "alpha"}], [], fail=True)
        self.assertIn("history not read, so its titles are not proven either way", text)
        self.assertNotIn("every one of", text)

    def test_a_fork_is_not_judged_and_a_long_list_says_how_many_more(self):
        commits = [self.commit(str(i) * 40, "no issue %d" % i) for i in range(1, 6)]
        text = self.run_check([{"name": "forked", "fork": True}, {"name": "alpha"}], commits)
        self.assertNotIn("forked", text)
        self.assertIn("and 2 more", text)

    def test_the_issue_a_commit_names_is_read_from_the_title_then_a_body_link(self):
        self.assertEqual(patuh.named_issue(self.commit("a" * 40, "fix (#6)"), "alpha"), ("alpha", 6))
        self.assertEqual(patuh.named_issue(self.commit("a" * 40, "fix",
                                                       body="closes github.com/up/proj/issues/9"), "alpha"),
                         ("up/proj", 9))
        self.assertIsNone(patuh.named_issue(self.commit("a" * 40, "fix"), "alpha"))

class IssueFirst(unittest.TestCase):
    """check_issue_first: the issue existed before the commit that does the work.

    Every state is here: a rule with no start, history that cannot be read, an
    issue opened before the commit and one opened after it, an issue that cannot
    be read or whose reply carries no creation time, a commit with no issue
    named, a commit with no readable author date, a merge commit, a fork, and a
    commit older than the rule.
    """

    RULE = {"owner": "irvan-putra", "since": "2026-12-01T00:00:00Z"}

    def commit(self, sha, subject, date="2026-12-20T00:00:00Z", body=""):
        return {"sha": sha, "subject": subject, "body": body, "date": date, "author_date": date,
                "author": ("Irvan", "irvan@vanipy.com")}

    def run_check(self, repositories, commits, rule=None, opened=None, get=None, fail=False):
        def log(owner, name, workdir):
            if fail:
                raise RuntimeError("history not readable")
            return commits
        calls = []

        def default_get(url):
            calls.append(url)
            if isinstance(opened, Exception):
                raise opened
            return {"created_at": opened}

        rep = patuh.Report()
        patuh.check_issue_first(rep, repositories, dict(self.RULE, **(rule or {})), "/tmp",
                                log=log, get=get or default_get)
        return rep.text(), calls

    def test_a_rule_with_no_start_and_unreadable_history_both_fail(self):
        rep = patuh.Report()
        patuh.check_issue_first(rep, [], {"owner": "x"}, "/tmp", log=lambda *a: [])
        self.assertIn("the rule names no start", rep.text())

        text, _ = self.run_check([{"name": "alpha"}], [], fail=True)
        self.assertIn("history not read, so its issues are not proven either way", text)

    def test_an_issue_opened_before_the_commit_passes(self):
        text, calls = self.run_check([{"name": "alpha"}],
                                     [self.commit("a" * 40, "fix: the thing (#6)")],
                                     opened="2026-12-10T00:00:00Z")
        self.assertIn("every one of 1 commits since", text)
        self.assertEqual(len(calls), 1)

    def test_an_issue_opened_after_the_commit_fails_with_the_order(self):
        text, _ = self.run_check([{"name": "alpha"}],
                                 [self.commit("b" * 40, "fix: the thing (#6)")],
                                 opened="2026-12-25T00:00:00Z")
        self.assertIn("whose issue was opened after them", text)
        self.assertIn("was opened later at", text)

    def test_an_issue_that_cannot_be_read_says_the_read_failed(self):
        # Not "opened after": a refused read is unproven, and the row says which
        # read it was rather than turning it into a verdict (main, 2026-12-29).
        text, _ = self.run_check([{"name": "alpha"}],
                                 [self.commit("c" * 40, "fix (#6)")],
                                 opened=RuntimeError("403"))
        self.assertIn("which could not be read: 403", text)
        self.assertIn("so the order is unproven", text)
        self.assertNotIn("whose issue was opened after them", text)

    def test_a_number_the_repository_does_not_have_is_not_a_finding(self):
        # The synced commit "docs: give the conventions fence a language (#11)"
        # lands in every repository carrying the source repository's #11, which
        # does not exist there. 62 of the estate's 73 issue-first rows were that
        # one commit, counted as 62 commits out of order (main, 2026-12-29).
        missing = urllib.error.HTTPError("https://api.github.com/x", 404, "Not Found", {}, None)
        text, _ = self.run_check([{"name": "alpha"}],
                                 [self.commit("9" * 40, "docs: the fence (#11)")],
                                 opened=missing)
        self.assertIn("and that repository has no issue 11", text)
        self.assertIn("name an issue number they do not have", text)
        self.assertNotIn("whose issue was opened after them", text)

    def test_a_real_order_failure_is_still_counted_beside_an_absent_number(self):
        missing = urllib.error.HTTPError("https://api.github.com/y", 404, "Not Found", {}, None)

        def get(url):
            if url.endswith("/issues/6"):
                return {"created_at": "2026-12-25T00:00:00Z"}
            raise missing

        text, _ = self.run_check([{"name": "alpha"}],
                                 [self.commit("7" * 40, "fix (#6)"),
                                  self.commit("8" * 40, "docs: the fence (#11)")],
                                 get=get)
        self.assertIn("1 commit(s) whose issue was opened after them", text)

    def test_many_absent_and_unread_references_are_summarised(self):
        missing = urllib.error.HTTPError("https://api.github.com/z", 404, "Not Found", {}, None)

        def get(url):
            number = int(url.rsplit("/", 1)[1])
            if number % 2:
                raise missing
            raise RuntimeError("429 rate limited")

        commits = [self.commit("%040d" % (10 + i), "fix (#%d)" % (10 + i)) for i in range(10)]
        text, _ = self.run_check([{"name": "alpha"}], commits, get=get)
        self.assertIn("and 2 more", text)
        self.assertIn("could not be read, so the order is unproven", text)

    def test_only_a_404_says_the_repository_lacks_the_issue(self):
        self.assertFalse(patuh._no_such_issue(RuntimeError("404")))
        self.assertFalse(patuh._no_such_issue(
            urllib.error.HTTPError("https://api.github.com/x", 403, "floor", {}, None)))
        self.assertTrue(patuh._no_such_issue(
            urllib.error.HTTPError("https://api.github.com/x", 404, "gone", {}, None)))

    def test_a_reply_with_no_creation_time_is_a_failure_not_a_pass(self):
        text, _ = self.run_check([{"name": "alpha"}],
                                 [self.commit("d" * 40, "fix (#6)")],
                                 get=lambda url: {"number": 6})
        self.assertIn("no created_at in the reply", text)

    def test_a_commit_with_no_readable_author_date_is_unproven(self):
        commit = self.commit("e" * 40, "fix (#6)")
        commit["author_date"] = None
        commit["date"] = None
        text, _ = self.run_check([{"name": "alpha"}], [commit], opened="2026-12-10T00:00:00Z")
        self.assertIn("has no readable author date", text)

    def test_unnamed_merges_forks_and_old_commits_are_left_to_other_rules(self):
        text, calls = self.run_check(
            [{"name": "forked", "fork": True}, {"name": "alpha"}],
            [self.commit("f" * 40, "no issue named here"),
             self.commit("2" * 40, "Merge pull request #12 from o/b"),
             self.commit("3" * 40, "old work (#6)", date="2026-11-01T00:00:00Z")],
            opened="2026-12-10T00:00:00Z")
        self.assertEqual(calls, [], "nothing named an issue since the start, so nothing was read")
        self.assertIn("1 with no issue named and left to commit-title", text)
        self.assertIn("every one of 0 commits since", text)

    def test_the_same_issue_is_read_once_for_two_commits(self):
        text, calls = self.run_check([{"name": "alpha"}],
                                     [self.commit("4" * 40, "fix (#6)"),
                                      self.commit("5" * 40, "fix again (#6)")],
                                     opened="2026-12-10T00:00:00Z")
        self.assertEqual(len(calls), 1, "the answer is remembered for the run")
        self.assertIn("every one of 2 commits since", text)

class PublicRouteAndBytes(unittest.TestCase):
    """api_get_public, fetch_bytes and the checker-file arm of source_key: the
    three small readers a check uses when the token is the wrong tool for it."""

    def setUp(self):
        self.saved = {"urlopen": patuh.urllib.request.urlopen, "GH_TOKEN": patuh.GH_TOKEN}
        self.addCleanup(self.restore)

    def restore(self):
        patuh.urllib.request.urlopen = self.saved["urlopen"]
        patuh.GH_TOKEN = self.saved["GH_TOKEN"]

    def capture(self, body=b'{"ok": true}'):
        seen = {}

        class Response:
            def read(self):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake(req, timeout=None):
            seen["req"] = req
            seen["timeout"] = timeout
            return Response()

        patuh.urllib.request.urlopen = fake
        return seen

    def test_the_public_route_reads_json_without_a_token(self):
        seen = self.capture()
        patuh.GH_TOKEN = "a-token"
        self.assertEqual(patuh.api_get_public("https://api.github.com/x"), {"ok": True})
        self.assertIsNone(seen["req"].get_header("Authorization"),
                          "the public route is anonymous on purpose: a scoped token answers 403")
        self.assertEqual(seen["timeout"], 30)

    def test_fetch_bytes_sends_the_token_only_to_the_api(self):
        seen = self.capture(b"bytes")
        patuh.GH_TOKEN = "a-token"
        self.assertEqual(patuh.fetch_bytes("https://api.github.com/repos/x"), b"bytes")
        self.assertEqual(seen["req"].get_header("Authorization"), "Bearer a-token")
        self.assertEqual(seen["timeout"], 120)

        patuh.fetch_bytes("https://example.invalid/asset.apk")
        self.assertIsNone(seen["req"].get_header("Authorization"),
                          "a download host never sees the token")

        patuh.GH_TOKEN = ""
        patuh.fetch_bytes("https://api.github.com/repos/x")
        self.assertIsNone(seen["req"].get_header("Authorization"))
class BinaryManifest(unittest.TestCase):
    """_axml_package: the package attribute of a compiled AndroidManifest.xml.

    Built byte by byte here, because the reader walks chunk headers and a string
    pool: a wrong offset in the reader shows up as a wrong package name, which is
    exactly the failure this test exists to catch.
    """

    def u16(self, v):
        return v.to_bytes(2, "little")

    def u32(self, v):
        return v.to_bytes(4, "little")

    def pool(self, strings, utf8=True):
        data, offsets = b"", []
        for text in strings:
            offsets.append(len(data))
            if utf8:
                raw = text.encode("utf-8")
                # a length of 0x80 or more is written in two bytes, high bit first
                def length(n):
                    return bytes([n]) if n < 0x80 else bytes([0x80 | (n >> 8), n & 0xFF])
                data += length(len(text)) + length(len(raw)) + raw + b"\x00"
            else:
                if len(text) < 0x8000:
                    data += self.u16(len(text))
                else:
                    data += self.u16(0x8000 | (len(text) >> 16)) + self.u16(len(text) & 0xFFFF)
                data += text.encode("utf-16-le")
        start = 28 + 4 * len(strings)
        head = (self.u16(0x0001) + self.u16(28) + self.u32(start + len(data))
                + self.u32(len(strings)) + self.u32(0) + self.u32(0x100 if utf8 else 0)
                + self.u32(start) + self.u32(0))
        return head + b"".join(self.u32(o) for o in offsets) + data

    def element(self, name_idx, attrs):
        body = (self.u32(0) + self.u32(0) + self.u32(0xFFFFFFFF) + self.u32(name_idx)
                + self.u16(20) + self.u16(20) + self.u16(len(attrs))
                + self.u16(0) + self.u16(0) + self.u16(0))
        for ns, name, raw, dtype, dval in attrs:
            body += (self.u32(ns) + self.u32(name) + self.u32(raw)
                     + self.u16(8) + bytes([0, dtype]) + self.u32(dval))
        return self.u16(0x0102) + self.u16(16) + self.u32(8 + len(body)) + body

    def file(self, chunks):
        body = b"".join(chunks)
        return self.u16(0x0003) + self.u16(8) + self.u32(8 + len(body)) + body

    STRINGS = ["manifest", "package", "com.vanipy.alpha"]

    def manifest(self, raw=2, dtype=0x03, dval=2, utf8=True, name_idx=0):
        attrs = [(0xFFFFFFFF, 1, raw, dtype, dval)]
        return self.file([self.pool(self.STRINGS, utf8=utf8), self.element(name_idx, attrs)])

    def test_a_manifest_named_by_a_string_reference_reads_its_package(self):
        self.assertEqual(patuh._axml_package(self.manifest(raw=2)), "com.vanipy.alpha")

    def test_a_manifest_whose_package_is_a_typed_string_reads_it_too(self):
        self.assertEqual(patuh._axml_package(self.manifest(raw=0xFFFFFFFF, dtype=0x03, dval=2)),
                         "com.vanipy.alpha")
        self.assertIsNone(patuh._axml_package(self.manifest(raw=0xFFFFFFFF, dtype=0x12, dval=2)),
                          "a typed value that is not a string names no package")

    def test_a_long_utf8_name_is_read_from_its_two_byte_lengths(self):
        # both the character count and the byte count cross 0x80, which is the
        # two-byte form the reader has to follow
        long_name = "x" * 200
        strings = ["manifest", "package", long_name]
        file_bytes = self.file([self.pool(strings), self.element(0, [(0xFFFFFFFF, 1, 2, 0x03, 2)])])
        self.assertEqual(patuh._axml_package(file_bytes), long_name)

    def test_a_long_utf16_name_is_read_from_its_high_bit_length(self):
        long_name = "y" * 32768
        strings = ["manifest", "package", long_name]
        file_bytes = self.file([self.pool(strings, utf8=False),
                                self.element(0, [(0xFFFFFFFF, 1, 2, 0x03, 2)])])
        self.assertEqual(patuh._axml_package(file_bytes), long_name)

    def test_a_utf16_string_pool_is_read_as_well(self):
        self.assertEqual(patuh._axml_package(self.manifest(utf8=False)), "com.vanipy.alpha")

    def test_anything_that_is_not_a_compiled_manifest_is_none(self):
        self.assertIsNone(patuh._axml_package(b""), "too short to hold a header")
        self.assertIsNone(patuh._axml_package(self.u16(0x0004) + self.u16(8) + self.u32(16)),
                          "not an XML chunk")
        self.assertIsNone(patuh._axml_package(self.manifest(name_idx=1)),
                          "the first element is not <manifest>")
        broken = self.u16(0x0003) + self.u16(8) + self.u32(24) + self.u16(0x0001) + self.u16(28) + self.u32(4)
        self.assertIsNone(patuh._axml_package(broken), "a chunk shorter than its own header")
        overrun = self.u16(0x0003) + self.u16(8) + self.u32(24) + self.u16(0x0001) + self.u16(28) + self.u32(999)
        self.assertIsNone(patuh._axml_package(overrun), "a chunk that runs past the file")

    def test_a_manifest_with_no_package_attribute_is_none(self):
        file_bytes = self.file([self.pool(self.STRINGS), self.element(0, [])])
        self.assertIsNone(patuh._axml_package(file_bytes))

    def test_an_element_chunk_with_no_string_pool_before_it_is_none(self):
        """A file whose first chunk is the element itself carries no names, so
        the reader gives up instead of reading a package out of nothing."""
        file_bytes = self.file([self.element(0, [(0xFFFFFFFF, 1, 2, 0x03, 2)])])
        self.assertIsNone(patuh._axml_package(file_bytes))

    def test_an_attribute_ahead_of_package_is_stepped_over(self):
        """package is not always the first attribute on <manifest>: the reader
        walks past the ones it does not want and still finds it."""
        strings = ["manifest", "versionName", "package", "com.vanipy.alpha"]
        attrs = [(0xFFFFFFFF, 1, 0xFFFFFFFF, 0x03, 1), (0xFFFFFFFF, 2, 3, 0x03, 3)]
        file_bytes = self.file([self.pool(strings), self.element(0, attrs)])
        self.assertEqual(patuh._axml_package(file_bytes), "com.vanipy.alpha")


class IsoTimestamps(unittest.TestCase):
    """_parse_iso: every shape a timestamp arrives in, and the shapes that are
    not timestamps at all."""

    def test_a_timestamp_with_a_z_is_utc(self):
        when = patuh._parse_iso("2026-12-27T10:00:00Z")
        self.assertEqual(when.isoformat(), "2026-12-27T10:00:00+00:00")

    def test_a_timestamp_with_an_offset_keeps_it(self):
        when = patuh._parse_iso("2026-12-27T10:00:00+07:00")
        self.assertEqual(when.utcoffset().total_seconds(), 7 * 3600)

    def test_a_timestamp_with_no_zone_is_read_as_utc(self):
        when = patuh._parse_iso("2026-12-27T10:00:00")
        self.assertEqual(when.tzinfo, datetime.timezone.utc)

    def test_surrounding_space_is_tolerated(self):
        self.assertEqual(patuh._parse_iso("  2026-12-27T10:00:00Z  ").hour, 10)

    def test_nothing_and_nonsense_are_both_none(self):
        self.assertIsNone(patuh._parse_iso(""))
        self.assertIsNone(patuh._parse_iso(None))
        self.assertIsNone(patuh._parse_iso("not a date"))

class RoadmapSection(unittest.TestCase):
    """roadmap_section, issue_is_recorded and _repo_file: reading a README's
    Roadmap section, deciding whether an issue is in it, and reading the file
    itself when the API will not serve it."""

    def test_the_section_ends_at_the_next_heading_of_the_same_level(self):
        text = ("# Project\n\n## Roadmap\n\n- #1 one\n- #2 two\n\n### detail\n\nmore\n"
                "\n## Elsewhere\n\nnot this\n")
        self.assertEqual(patuh.roadmap_section(text), "- #1 one\n- #2 two\n\n### detail\n\nmore")

    def test_a_readme_with_no_roadmap_heading_has_no_section(self):
        self.assertIsNone(patuh.roadmap_section("# Project\n\nnothing to see\n"))
        self.assertIsNone(patuh.roadmap_section(""))
        self.assertIsNone(patuh.roadmap_section(None))

    def test_the_heading_is_matched_at_any_level_and_case(self):
        for heading in ("# ROADMAP", "## roadmap", "### Roadmap"):
            self.assertEqual(patuh.roadmap_section(heading + "\n- #1 one\n"), "- #1 one")

    def test_an_issue_is_recorded_by_number_or_by_title(self):
        issue = {"number": 7, "title": "the widget: it wobbles!"}
        self.assertTrue(patuh.issue_is_recorded(issue, "- #7 the widget"))
        self.assertTrue(patuh.issue_is_recorded(issue, "- the widget it wobbles"),
                        "punctuation and case do not matter")
        self.assertFalse(patuh.issue_is_recorded(issue, "- #8 something else"))
        self.assertFalse(patuh.issue_is_recorded(issue, ""))
        self.assertFalse(patuh.issue_is_recorded({"number": 7, "title": ""}, "- nothing"),
                         "an issue with no title is only recorded by its number")

    def test_the_raw_fallback_tries_main_then_master(self):
        tried = []

        def fetch(url):
            tried.append(url)
            if url.endswith("/main/README.md"):
                raise RuntimeError("404 on main")
            return b"from master\n"

        def get(url):
            raise RuntimeError("403")

        self.assertEqual(patuh._repo_file(get, fetch, "me", "a", "README.md"), "from master\n")
        self.assertTrue(any(u.endswith("/master/README.md") for u in tried))

    def test_the_file_is_read_through_the_api_first_and_raw_as_the_fallback(self):
        calls = []

        def get(url):
            calls.append(("get", url))
            return {"content": base64.b64encode(b"from the api\n").decode()}

        def fetch(url):
            calls.append(("fetch", url))
            return b"from raw\n"

        self.assertEqual(patuh._repo_file(get, fetch, "me", "a", "README.md"), "from the api\n")

        def get_fails(url):
            raise RuntimeError("403")

        self.assertEqual(patuh._repo_file(get_fails, fetch, "me", "a", "README.md"), "from raw\n")
        self.assertIn(("fetch", "https://raw.githubusercontent.com/me/a/main/README.md"), calls)

        def fetch_fails(url):
            raise RuntimeError("404")

        self.assertIsNone(patuh._repo_file(get_fails, fetch_fails, "me", "a", "README.md"),
                          "unreadable both ways is None, not an empty document")

    def test_an_api_answer_with_no_content_falls_through_to_raw(self):
        """A directory, a submodule or a truncated reply comes back with a path
        and no content: that is not the file, so the raw URL is read instead."""
        def get(url):
            return {"path": "README.md", "encoding": "none"}

        def fetch(url):
            return b"from raw\n"

        self.assertEqual(patuh._repo_file(get, fetch, "me", "a", "README.md"), "from raw\n")

class PushedWithWork(unittest.TestCase):
    """_pushed_with_work: whether a repository has a commit since a date that is
    not documentation. It fails open on purpose - a read that cannot be made is
    treated as work, because a documentation-only commit is the exception a
    test-line rule is allowed to skip, never the safe assumption."""

    SINCE = datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc)

    def run_helper(self, get):
        return patuh._pushed_with_work(get, "me", "a", self.SINCE)

    def test_a_commit_touching_code_is_work(self):
        def get(url):
            if "/commits?" in url:
                return [{"sha": "one"}]
            return {"files": [{"filename": "app/Main.java"}]}
        self.assertTrue(self.run_helper(get))

    def test_commits_touching_only_documentation_are_not_work(self):
        def get(url):
            if "/commits?" in url:
                return [{"sha": "one"}, {"sha": "two"}]
            return {"files": [{"filename": "README.md"}, {"filename": "docs/notes.md"}]}
        self.assertFalse(self.run_helper(get))

    def test_a_repository_with_no_commits_since_has_no_work(self):
        self.assertFalse(self.run_helper(lambda url: []))

    def test_a_read_that_cannot_be_made_counts_as_work(self):
        def list_fails(url):
            raise RuntimeError("403")
        self.assertTrue(self.run_helper(list_fails), "a refused listing is not evidence of a docs-only push")

        def detail_fails(url):
            if "/commits?" in url:
                return [{"sha": "one"}]
            raise RuntimeError("403")
        self.assertTrue(self.run_helper(detail_fails), "a refused commit detail is not evidence either")

    def test_a_commit_detail_with_no_files_is_passed_over(self):
        def get(url):
            if "/commits?" in url:
                return [{"sha": "one"}, {"sha": "two"}]
            return {"files": []}
        self.assertFalse(self.run_helper(get), "nothing to judge is not work")


class RequestBudget(unittest.TestCase):
    """_note_budget: how many requests the installation has left, remembered from
    any response so the run can stop before it starves the deploy."""

    def setUp(self):
        self.saved = dict(patuh.BUDGET)
        self.addCleanup(lambda: patuh.BUDGET.update(self.saved))
        patuh.BUDGET.update({"remaining": None, "floor": 300, "stopped": 0})

    def test_a_count_in_the_headers_is_remembered(self):
        patuh._note_budget({"x-ratelimit-remaining": " 1234 "})
        self.assertEqual(patuh.BUDGET["remaining"], 1234)

    def test_no_header_leaves_the_last_known_value_alone(self):
        patuh.BUDGET["remaining"] = 900
        patuh._note_budget({})
        self.assertEqual(patuh.BUDGET["remaining"], 900, "not knowing is not a reason to stop reading")

    def test_headers_that_cannot_be_read_are_not_a_crash(self):
        class BadHeaders:
            def get(self, key, default=None):
                raise RuntimeError("no headers")
        patuh._note_budget(BadHeaders())
        self.assertIsNone(patuh.BUDGET["remaining"])

    def test_a_count_that_is_not_a_number_is_ignored(self):
        patuh.BUDGET["remaining"] = 7
        patuh._note_budget({"x-ratelimit-remaining": "lots"})
        self.assertEqual(patuh.BUDGET["remaining"], 7)
        patuh._note_budget({"x-ratelimit-remaining": None})
        self.assertEqual(patuh.BUDGET["remaining"], 7)

class BoardItems(unittest.TestCase):
    """_board_items: a board read page by page, and a GraphQL error that must not
    read as an empty board."""

    def test_every_page_is_read(self):
        pages = [
            {"data": {"node": {"items": {"nodes": [{"n": 1}], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}}},
            {"data": {"node": {"items": {"nodes": [{"n": 2}], "pageInfo": {"hasNextPage": False}}}}},
        ]
        seen = []

        def post(query, variables):
            seen.append(variables.get("after"))
            return pages[len(seen) - 1]

        self.assertEqual(patuh._board_items(post, "P1"), [{"n": 1}, {"n": 2}])
        self.assertEqual(seen, [None, "c1"], "the second read asks for the page after the first")

    def test_a_graphql_error_raises_rather_than_reading_as_an_empty_board(self):
        def post(query, variables):
            return {"errors": [{"message": "Could not resolve to a node"}]}
        with self.assertRaises(RuntimeError) as caught:
            patuh._board_items(post, "P1")
        self.assertIn("Could not resolve to a node", str(caught.exception))

    def test_a_reply_with_no_data_is_an_empty_board(self):
        self.assertEqual(patuh._board_items(lambda q, v: {}, "P1"), [])



class ApiBudgetTests(unittest.TestCase):
    """One guard for one shared pool: the counters are free to read, so a job asks before it calls
    (Irvan, app chat 2026-12-27 21:44)."""

    def setUp(self):
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(os.path.dirname(here), "tools", "api_budget.py")
        spec = importlib.util.spec_from_file_location("patuh_api_budget", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.slept = []
        self.said = []

    def answer(self, remaining, wait):
        return lambda token, api=None, timeout=None: (remaining, wait)

    def ask(self, remaining, wait, **kw):
        return self.mod.await_budget("t", floor=200, pool_fn=self.answer(remaining, wait),
                                     log=self.said.append, sleep=self.slept.append, **kw)

    def test_room_in_the_pool_calls_at_once(self):
        self.assertEqual("read", self.ask(4000, 120.0))
        self.assertEqual([], self.slept)
        self.assertIn("4000 left", self.said[0])

    def test_a_spent_pool_waits_for_the_window_and_says_so(self):
        self.assertEqual("waited", self.ask(0, 120.0))
        self.assertEqual([120.0], self.slept)
        self.assertTrue(any("waiting 120s for the window" in s for s in self.said), self.said)
        self.assertTrue(any("waited 120s for the window; reading now" in s for s in self.said), self.said)

    def test_a_pool_with_room_for_one_call_is_not_room_enough(self):
        self.assertEqual("waited", self.ask(1, 60.0))

    def test_a_window_past_the_bound_is_a_named_failure(self):
        with self.assertRaises(self.mod.BudgetTooFar) as caught:
            self.ask(0, 4000.0, wait_limit=900.0)
        self.assertIn("4000s away", str(caught.exception))
        self.assertIn("past the 900s this job will wait", str(caught.exception))
        self.assertIn("stopping without calling", str(caught.exception))
        self.assertEqual([], self.slept)

    def test_an_unreadable_pool_still_calls(self):
        def broken(*a, **k):
            raise OSError("no route to host")
        state = self.mod.await_budget("t", pool_fn=broken, log=self.said.append,
                                      sleep=self.slept.append)
        self.assertEqual("read", state)
        self.assertIn("could not be read", self.said[0])
        self.assertEqual([], self.slept)

    def test_a_refusal_about_scope_is_not_a_spent_budget(self):
        self.assertFalse(self.mod.spent({"x-ratelimit-remaining": "4999"}))
        self.assertFalse(self.mod.spent({}))
        self.assertFalse(self.mod.spent(None))
        self.assertTrue(self.mod.spent({"x-ratelimit-remaining": "0"}))

    def test_a_refusal_waits_once_for_the_window(self):
        headers = {"X-RateLimit-Reset": str(int(time.time()) + 42)}
        self.assertEqual("waited", self.mod.wait_or_fail(headers, where="GET /x",
                                                         log=self.said.append,
                                                         sleep=self.slept.append))
        self.assertEqual(1, len(self.slept))
        self.assertTrue(41 <= self.slept[0] <= 42, self.slept)
        self.assertIn("GET /x", self.said[0])

    def test_a_refusal_with_no_window_is_a_named_failure(self):
        with self.assertRaises(self.mod.BudgetTooFar) as caught:
            self.mod.wait_or_fail({}, where="GET /x", log=self.said.append,
                                  sleep=self.slept.append)
        self.assertIn("the window is not named", str(caught.exception))
        self.assertEqual([], self.slept)


class ApiBudgetWiringTests(unittest.TestCase):
    """Every job that reads the API asks the same guard, and a refusal about the budget is waited
    for once rather than turned into a red check about something else."""

    def load(self, *parts):
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(os.path.dirname(here), *parts)
        spec = importlib.util.spec_from_file_location("patuh_" + parts[-1].replace("-", "_"), path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def spent_403(self, url):
        return urllib.error.HTTPError(url, 403, "Forbidden", {"x-ratelimit-remaining": "0"}, None)

    def test_the_recorder_waits_and_retries_a_spent_budget(self):
        mod = self.load("ci", "record-contributor.py")
        waited = []
        real_wait = mod.wait_or_fail
        mod.wait_or_fail = lambda headers, **k: waited.append(headers) or "waited"
        self.addCleanup(setattr, mod, "wait_or_fail", real_wait)
        calls = []

        class Resp:
            def read(self):
                return b'{"ok": true}'
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake(req, **kw):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise self.spent_403(req.full_url)
            return Resp()

        real_open = mod.urllib.request.urlopen
        mod.urllib.request.urlopen = fake
        saved = os.environ.get("GITHUB_TOKEN")
        os.environ["GITHUB_TOKEN"] = "t"
        try:
            got = mod.call("GET", "/repos/irvan-putra/patuh")
        finally:
            mod.urllib.request.urlopen = real_open
            if saved is None:
                os.environ.pop("GITHUB_TOKEN", None)
            else:
                os.environ["GITHUB_TOKEN"] = saved
        self.assertEqual({"ok": True}, got)
        self.assertEqual(2, len(calls))
        self.assertEqual(1, len(waited))

    def test_the_recorder_stops_after_one_wait(self):
        mod = self.load("ci", "record-contributor.py")
        mod.wait_or_fail = lambda headers, **k: "waited"
        calls = []

        def fake(req, **kw):
            calls.append(req.full_url)
            raise self.spent_403(req.full_url)

        real_open = mod.urllib.request.urlopen
        mod.urllib.request.urlopen = fake
        saved = os.environ.get("GITHUB_TOKEN")
        os.environ["GITHUB_TOKEN"] = "t"
        try:
            with self.assertRaises(SystemExit) as caught:
                mod.call("GET", "/repos/irvan-putra/patuh")
        finally:
            mod.urllib.request.urlopen = real_open
            if saved is None:
                os.environ.pop("GITHUB_TOKEN", None)
            else:
                os.environ["GITHUB_TOKEN"] = saved
        self.assertEqual(2, len(calls))
        self.assertIn("after waiting for the budget window", str(caught.exception))

    def test_the_pin_retries_with_the_token_when_the_budget_is_spent(self):
        mod = self.load("tools", "check_caller_pins.py")
        waited = []
        mod.api_budget.wait_or_fail = lambda headers, **k: waited.append(headers) or "waited"
        seen = []

        class Resp:
            def read(self):
                return b'{"ok": true}'
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake(req, **kw):
            seen.append(req.get_header("Authorization"))
            if len(seen) == 1:
                raise self.spent_403(req.full_url)
            return Resp()

        real_open, real_token = mod.urllib.request.urlopen, os.environ.get("GITHUB_TOKEN")
        mod.urllib.request.urlopen = fake
        os.environ["GITHUB_TOKEN"] = "t"
        try:
            got = mod.get("/repos/irvan-putra/cetakan/contents/ci/hooks.pin")
        finally:
            mod.urllib.request.urlopen = real_open
            if real_token is None:
                os.environ.pop("GITHUB_TOKEN", None)
            else:
                os.environ["GITHUB_TOKEN"] = real_token
        self.assertEqual({"ok": True}, got)
        self.assertEqual(1, len(waited))
        self.assertEqual(2, len(seen))
        self.assertEqual("Bearer t", seen[1])

    def test_the_aggregate_waits_once_on_a_spent_budget(self):
        mod = self.load("tools", "aggregate_coverage.py")
        waited = []
        mod.api_budget.wait_or_fail = lambda headers, **k: waited.append(headers) or "waited"
        calls = []

        class Resp:
            def read(self):
                return b'{"content": null, "sha": "abc"}'
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False

        def fake(req, timeout=None):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise self.spent_403(req.full_url)
            return Resp()

        real_open = mod.urllib.request.urlopen
        mod.urllib.request.urlopen = fake
        try:
            got = mod._contents_json("https://api.github.com/x", "t")
        finally:
            mod.urllib.request.urlopen = real_open
        self.assertEqual("abc", got["sha"])
        self.assertEqual(2, len(calls))
        self.assertEqual(1, len(waited))

    def test_the_aggregate_does_not_retry_past_the_one_wait(self):
        mod = self.load("tools", "aggregate_coverage.py")
        mod.api_budget.wait_or_fail = lambda headers, **k: "waited"
        calls = []

        def fake(req, timeout=None):
            calls.append(req.full_url)
            raise self.spent_403(req.full_url)

        real_open = mod.urllib.request.urlopen
        mod.urllib.request.urlopen = fake
        try:
            with self.assertRaises(urllib.error.HTTPError):
                mod._contents_json("https://api.github.com/x", "t")
        finally:
            mod.urllib.request.urlopen = real_open
        self.assertEqual(2, len(calls))


class CallerPinOutcomeTests(unittest.TestCase):
    """A red that says "not measured" must not read like a red that says "found something"
    (main, 2026-12-30 18:57). On 2026-12-30 the gate pin went red twice on a spent API budget and
    printed a traceback, which reads as a crash in the pin, not as "no pin was read"."""

    def load(self):
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(os.path.dirname(here), "tools", "check_caller_pins.py")
        spec = importlib.util.spec_from_file_location("patuh_caller_pins_outcome", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def run_main(self, mod, argv=("check_caller_pins.py",)):
        import contextlib, io
        saved = sys.argv
        sys.argv = list(argv)
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                code = mod.main()
        finally:
            sys.argv = saved
        return code, out.getvalue()

    def test_a_spent_budget_exits_two_and_says_not_measured(self):
        mod = self.load()
        def spent(token, **k):
            raise mod.api_budget.BudgetTooFar("the installation's budget is spent")
        mod.api_budget.await_budget = spent
        code, out = self.run_main(mod)
        self.assertEqual(2, code, "not measured is its own outcome, not a finding")
        self.assertIn("NOT MEASURED gate-pin", out)
        self.assertIn("::error title=gate pin NOT MEASURED::", out)
        self.assertNotIn("FAIL caller-pin", out)

    def test_guard_copies_that_cannot_be_read_exit_two_rather_than_one(self):
        mod = self.load()
        mod.api_budget.await_budget = lambda *a, **k: "read"
        mod.guard_paths = lambda: ["ci/push.sh"]
        mod.text_at = lambda repo, ref, path: None
        code, out = self.run_main(mod, ("check_caller_pins.py", "--ref", "b" * 40))
        self.assertEqual(2, code)
        self.assertIn("NOT MEASURED gate-pin: cannot read patuh's guard copies", out)

    def test_a_pin_naming_nothing_it_can_be_judged_by_is_not_measured(self):
        # A red has to mean something measured, or it stops being read (main, 2027-01-01 22:30):
        # on that day 110 of 114 caller-pin failures were this shape, and none of them was a pin
        # that had drifted.
        mod = self.load()
        mod.api_budget.await_budget = lambda *a, **k: "read"
        mod.guard_paths = lambda: ["ci/push.sh"]
        mod.repositories = lambda: ["alpha"]
        mod.workflows = lambda repo: [("w.yml", "uses: irvan-putra/cetakan/.github/workflows/"
                                                 "identity-guard.yml@" + "a" * 40)]
        mod.text_at = lambda repo, ref, path: b"name: guard\non: push\n"
        code, out = self.run_main(mod, ("check_caller_pins.py", "--ref", "b" * 40))
        self.assertEqual(2, code, "a pin it cannot judge is not measured, not a finding")
        self.assertIn("NOT MEASURED caller-pin alpha w.yml", out)
        self.assertNotIn("FAIL caller-pin", out)

    def test_a_stale_canonical_pin_still_exits_one(self):
        mod = self.load()
        mod.api_budget.await_budget = lambda *a, **k: "read"
        mod.guard_paths = lambda: ["ci/push.sh"]
        mod.repositories = lambda: ["alpha"]
        mod.workflows = lambda repo: [("w.yml", "uses: irvan-putra/cetakan/.github/workflows/"
                                                 "identity-guard.yml@" + "a" * 40)]
        mod.text_at = lambda repo, ref, path: b"old copy" if ref == "c" * 40 else b"new copy"
        guard = "name: guard\nCANONICAL: " + "c" * 40 + "\n"
        mod.text_at = (lambda repo, ref, path, real=mod.text_at:
                       guard.encode() if ref == "a" * 40 else real(repo, ref, path))
        code, out = self.run_main(mod, ("check_caller_pins.py", "--ref", "b" * 40))
        self.assertEqual(1, code, "a pin that names an older canonical is a finding")
        self.assertIn("FAIL caller-pin alpha w.yml", out)
        self.assertNotIn("NOT MEASURED", out)

    def test_a_guard_fetched_at_run_time_from_cetakan_main_is_judged_current(self):
        # cetakan's reusable workflow (1 January 2027) fetches the guard instead of comparing a
        # copy, so the calling repository holds nothing that can go stale.
        mod = self.load()
        mod.api_budget.await_budget = lambda *a, **k: "read"
        mod.guard_paths = lambda: ["ci/push.sh"]
        mod.repositories = lambda: ["alpha"]
        mod.workflows = lambda repo: [("w.yml", "uses: irvan-putra/cetakan/.github/workflows/"
                                                 "identity-guard.yml@" + "a" * 40)]
        guard = ("name: identity guard\non: workflow_call\nurl=https://raw.githubusercontent.com/"
                 "irvan-putra/cetakan/main/ci/pre-push-identity.sh\n")

        def text_at(repo, ref, path):
            if repo == "cetakan" and ref == "a" * 40:
                return guard.encode()
            if (repo, ref) == ("cetakan", "main"):
                return b"#!/bin/sh\n"
            return b"a copy\n"
        mod.text_at = text_at
        code, out = self.run_main(mod, ("check_caller_pins.py", "--ref", "b" * 40))
        self.assertEqual(0, code)
        self.assertIn("judged caller-pin: 1 pin(s)", out)
        self.assertNotIn("FAIL caller-pin", out)
        self.assertNotIn("NOT MEASURED", out)

    def test_a_fetch_from_somewhere_other_than_cetakan_main_is_not_measured(self):
        mod = self.load()
        mod.api_budget.await_budget = lambda *a, **k: "read"
        mod.guard_paths = lambda: ["ci/push.sh"]
        mod.repositories = lambda: ["alpha"]
        mod.workflows = lambda repo: [("w.yml", "uses: irvan-putra/cetakan/.github/workflows/"
                                                 "identity-guard.yml@" + "a" * 40)]
        guard = ("name: identity guard\nurl=https://raw.githubusercontent.com/someone/else/edge/"
                 "ci/pre-push.sh\n")

        def text_at(repo, ref, path):
            if repo == "cetakan" and ref == "a" * 40:
                return guard.encode()
            return b"a copy\n"
        mod.text_at = text_at
        code, out = self.run_main(mod, ("check_caller_pins.py", "--ref", "b" * 40))
        self.assertEqual(2, code)
        self.assertIn("NOT MEASURED caller-pin alpha w.yml", out)
        self.assertNotIn("FAIL caller-pin", out)

    def test_a_pin_whose_guard_fetches_from_cetakan_main_but_is_missing_there_is_not_measured(self):
        mod = self.load()
        mod.api_budget.await_budget = lambda *a, **k: "read"
        mod.guard_paths = lambda: ["ci/push.sh"]
        mod.repositories = lambda: ["alpha"]
        mod.workflows = lambda repo: [("w.yml", "uses: irvan-putra/cetakan/.github/workflows/"
                                                 "identity-guard.yml@" + "a" * 40)]
        guard = ("name: identity guard\non: workflow_call\nurl=https://raw.githubusercontent.com/"
                 "irvan-putra/cetakan/main/ci/pre-push-identity.sh\n")

        def text_at(repo, ref, path):
            if repo == "cetakan" and ref == "a" * 40:
                return guard.encode()
            if (repo, ref) == ("cetakan", "main"):
                return None
            return b"a copy\n"
        mod.text_at = text_at
        code, out = self.run_main(mod, ("check_caller_pins.py", "--ref", "b" * 40))
        self.assertEqual(2, code)
        self.assertIn("NOT MEASURED caller-pin alpha w.yml", out)

class CoveragePointTests(unittest.TestCase):
    """The recorder refuses a point it already has (sahut's loop, 31 December 2026).

    The record step used to dedupe on the run id alone, so each record commit started the next
    run, whose new run id made a new point, whose commit started another run. Keying on what was
    measured makes that impossible whatever triggered the run.
    """

    def load(self):
        import importlib.util
        import pathlib
        path = pathlib.Path(patuh.REPO_DIR) / "tools" / "coverage_point.py"
        spec = importlib.util.spec_from_file_location("patuh_coverage_point", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def setUp(self):
        self.mod = self.load()

    def point(self, run_id="1", commit="a" * 40, tree="b" * 40, statements=100.0):
        return {"run_id": run_id, "run_at": "2026-12-31T16:00:00Z",
                "commit": commit, "tree": tree, "statements": statements,
                "branches": 100.0, "functions": 100.0, "lines": 100.0}

    def test_a_second_run_that_measured_the_same_tree_writes_nothing(self):
        doc = {"started": "2026-12-31", "points": []}
        added, why = self.mod.append(doc, self.point(run_id="1"))
        self.assertTrue(added)
        added, why = self.mod.append(doc, self.point(run_id="2"))
        self.assertFalse(added, "a new run id is not a new measurement")
        self.assertIn("already recorded", why)
        self.assertEqual(1, len(doc["points"]))

    def test_the_same_run_is_still_recorded_once(self):
        doc = {"started": "2026-12-31", "points": []}
        self.mod.append(doc, self.point(run_id="1"))
        added, why = self.mod.append(doc, self.point(run_id="1", commit="c" * 40, tree="d" * 40))
        self.assertFalse(added)
        self.assertIn("run", why)

    def test_a_different_figure_on_the_same_tree_is_recorded(self):
        doc = {"started": "2026-12-31", "points": []}
        self.mod.append(doc, self.point(run_id="1", statements=90.0))
        added, why = self.mod.append(doc, self.point(run_id="2", statements=95.0))
        self.assertTrue(added, "a different figure is a different measurement")
        self.assertEqual(2, len(doc["points"]))

    def test_a_point_with_no_commit_falls_back_to_the_run(self):
        doc = {"started": "2026-12-31", "points": []}
        old = {"run_id": "1", "run_at": "2026-12-31T16:00:00Z", "statements": 100.0,
               "branches": 100.0, "functions": 100.0, "lines": 100.0}
        self.mod.append(doc, old)
        added, _ = self.mod.append(doc, dict(old, run_id="2"))
        self.assertTrue(added, "without a commit there is nothing to compare, so it records")

    def test_measured_ignores_the_run_and_the_time(self):
        a = self.mod.measured(self.point(run_id="1"))
        b = self.mod.measured(self.point(run_id="99"))
        self.assertEqual(a, b)


class QueuePageTests(unittest.TestCase):
    """The queue page: what is running, what is waiting and what is behind what (issue #43).

    Irvan, app chat, 31 December 2026 20:39: everything he was waiting on that night sat behind one
    long mutation run, and answering "what is blocking" meant reading four repositories' runs by
    hand. The collector reads every public repository's runs, the page draws the snapshot, and
    every number on it is one of the four questions he asked: what is running, what is waiting and
    behind what, how much of the 20-job pool is in use and by whom, and what failed recently.
    """

    NOW = datetime.datetime(2026, 12, 31, 13, 0, tzinfo=datetime.timezone.utc)

    def load(self):
        import importlib.util
        import pathlib
        path = pathlib.Path(patuh.REPO_DIR) / "tools" / "queue_snapshot.py"
        spec = importlib.util.spec_from_file_location("patuh_queue", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def setUp(self):
        self.mod = self.load()

    def run_doc(self, **fields):
        base = {
            "id": 1,
            "name": "CI",
            "run_number": 7,
            "html_url": "https://github.com/irvan-putra/alpha/actions/runs/1",
            "head_branch": "main",
            "event": "push",
            "status": "completed",
            "conclusion": "success",
            "created_at": "2026-12-31T12:00:00Z",
            "run_started_at": "2026-12-31T12:01:00Z",
            "updated_at": "2026-12-31T12:10:00Z",
        }
        base.update(fields)
        return base

    def collect(self, runs, jobs=None, repos=("alpha",), private=0):
        def get(url):
            if "/jobs?per_page=100" in url:
                run_id = url.split("/runs/")[1].split("/")[0]
                value = (jobs or {}).get(run_id, {"jobs": []})
                if isinstance(value, Exception):
                    raise value
                return value
            if "actions/runs?per_page=" in url:
                repo = url.split("/repos/irvan-putra/")[1].split("/")[0]
                value = runs.get(repo, {"workflow_runs": []})
                if isinstance(value, Exception):
                    raise value
                return value
            raise AssertionError("the collector asked for %s, which it should not" % url)
        return self.mod.collect(repos=list(repos), get=get, now=self.NOW, private=private)

    # ---- what it reads ---------------------------------------------------------------

    def test_a_repository_the_registry_marks_private_is_never_read(self):
        """The registry says visibility: private, not public: false, and the first snapshot asked
        for cadang and satpam and got a 404 every collection (main, 31 December 2026)."""
        import tempfile
        doc = {"projects": [
            {"repo": "alpha", "public": True},
            {"repo": "cadang", "visibility": "private"},
            {"repo": "satpam", "visibility": "private", "fork": True},
        ]}
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "projects.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(doc, f)
            public, private = self.mod.registry_repos(path)
        self.assertEqual(["alpha"], public)
        self.assertEqual(2, private)

    def test_a_jobs_read_is_tried_once_more_before_it_says_unread(self):
        calls = []

        def get(url):
            calls.append(url)
            if len(calls) == 1:
                raise urllib.error.HTTPError("u", 403, "secondary rate limit", {}, None)
            return {"jobs": [{"conclusion": "failure", "status": "completed",
                              "steps": [{"conclusion": "failure", "name": "Coverage gate"}]}]}
        steps = self.mod.failing_steps("irvan-putra", "alpha", 1, get, sleep=lambda s: None)
        self.assertEqual(["Coverage gate"], steps)
        self.assertEqual(2, len(calls))

    def test_a_jobs_read_is_tried_three_times_before_it_says_unread(self):
        """One retry was not enough: at 02:43 on 1 January 2027, 384 runs were unread because a
        night's batch had tripled the number of pairs and the burst was refused."""
        calls = []

        def get(url):
            calls.append(url)
            raise urllib.error.HTTPError("u", 403, "secondary rate limit", {}, None)
        steps = self.mod.failing_steps("irvan-putra", "alpha", 1, get, sleep=lambda s: None)
        self.assertIsNone(steps)
        self.assertEqual(3, len(calls))

    def test_the_registry_names_public_repositories_only(self):
        import tempfile
        doc = {"projects": [
            {"repo": "alpha", "public": True},
            {"repo": "secret", "public": False},
            {"repo": "old", "public": True, "archived": True},
            {"app": "no-repo", "public": True},
            {"repo": "beta"},
        ]}
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "projects.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(doc, f)
            public, private = self.mod.registry_repos(path)
        self.assertEqual(["alpha", "beta"], public)
        self.assertEqual(2, private, "a private or archived entry is counted, never read")

    def test_the_collector_asks_for_one_repository_at_a_time(self):
        asked = []

        def get(url):
            asked.append(url)
            return {"workflow_runs": []}
        self.mod.collect(repos=["alpha", "beta"], get=get, now=self.NOW)
        self.assertEqual(
            ["https://api.github.com/repos/irvan-putra/alpha/actions/runs?per_page=100&page=1",
             "https://api.github.com/repos/irvan-putra/beta/actions/runs?per_page=100&page=1"], asked)

    def test_a_failure_past_the_first_hundred_runs_is_still_counted(self):
        # The collector used to read 30 runs and call the failures among them the whole picture.
        # A busy repository pushed its own earlier failures out of that window and the page
        # undercounted - 113 against a direct count of 220 on 31 December 2026.
        def run(number, finished):
            return self.run_doc(
                id=number,
                run_number=number,
                conclusion="failure",
                updated_at=finished,
                created_at=finished,
            )

        def get(url):
            if "&page=1" in url:
                return {"workflow_runs": [run(n, "2026-12-31T12:30:00Z") for n in range(100)]}
            if "&page=2" in url:
                return {"workflow_runs": [run(200, "2026-12-31T09:00:00Z")]}
            return {"workflow_runs": []}

        snapshot = self.mod.collect(repos=["alpha"], get=get, now=self.NOW)
        self.assertEqual(101, len(snapshot["failures"]), "the run on the second page counts")
        self.assertEqual(101, snapshot["summary"]["failures"])

    def test_the_paging_stops_at_a_run_that_finished_before_the_window(self):
        asked = []

        def get(url):
            asked.append(url)
            return {"workflow_runs": [
                self.run_doc(id=1, conclusion="success", updated_at="2026-12-30T09:00:00Z"),
            ] + [self.run_doc(id=n) for n in range(2, 101)]}

        self.mod.collect(repos=["alpha"], get=get, now=self.NOW)
        self.assertEqual(1, len(asked), "one page is enough when it reaches past the window")

    def test_a_repository_that_cannot_be_read_is_named_rather_than_counted_quiet(self):
        snapshot = self.collect({"alpha": urllib.error.HTTPError("u", 404, "gone", {}, None)})
        self.assertEqual(["alpha"], snapshot["repos"]["failed"])
        self.assertEqual(0, snapshot["repos"]["read"])
        self.assertIn("alpha could not be read", snapshot["notes"][0])
        self.assertEqual([], snapshot["running"])

    def test_a_403_that_names_a_wait_is_read_again_instead_of_dropped(self):
        # 31 December 2026: the collection after page 7 made 33 repositories answer 403, and the
        # page fell from 212 failures to 104 with nothing fixed. A refusal that says how long to
        # wait is waited out, not recorded as a repository that went quiet.
        slept = []
        asked = []

        def get(url):
            if "/jobs?per_page=100" in url:
                return {"jobs": []}
            asked.append(url)
            if len(asked) == 1:
                headers = {"X-RateLimit-Reset": str(int(time.time()) + 30)}
                raise urllib.error.HTTPError("u", 403, "Forbidden", headers, None)
            return {"workflow_runs": [self.run_doc(id=9, conclusion="failure",
                                                   updated_at="2026-12-31T12:30:00Z")]}

        snapshot = self.mod.collect(repos=["alpha"], get=get, now=self.NOW,
                                    sleep=slept.append)
        self.assertEqual([], snapshot["repos"]["failed"])
        self.assertEqual(1, snapshot["repos"]["read"])
        self.assertEqual(1, snapshot["summary"]["failures"])
        self.assertTrue(slept, "it waited for the window the refusal named")
        self.assertTrue(any("was refused" in note for note in snapshot["notes"]))

    def test_a_repository_that_stays_unread_keeps_what_the_last_snapshot_knew(self):
        previous = {
            "failures": [
                {"repo": "alpha", "workflow": "CI", "run": 3, "url": "u",
                 "finished_at": "2026-12-31T12:30:00Z", "conclusion": "failure"},
                {"repo": "beta", "workflow": "CI", "run": 4, "url": "u",
                 "finished_at": "2026-12-31T12:30:00Z", "conclusion": "failure"},
            ],
            "running": [{"repo": "alpha", "workflow": "CI", "run": 5, "url": "u2"}],
            "queued": [],
        }

        def get(url):
            raise urllib.error.HTTPError("u", 403, "Forbidden", {}, None)

        snapshot = self.mod.collect(repos=["alpha"], get=get, now=self.NOW,
                                    previous=previous, sleep=lambda _: None)
        self.assertEqual(["alpha"], snapshot["repos"]["failed"])
        self.assertEqual(["alpha"], snapshot["repos"]["carried"])
        self.assertEqual(1, snapshot["summary"]["failures"],
                         "the failure the last snapshot knew about is still counted")
        self.assertEqual(1, snapshot["summary"]["running"])
        self.assertEqual("alpha", snapshot["failures"][0]["repo"])

    def test_a_refusal_with_no_named_wait_stops_the_collection(self):
        # 31 December 2026: 97 of 97 repositories answered 403 in one collection, because the run
        # before it had asked for every pair's jobs at once. Asking the other ninety the same
        # question turns one refusal into ninety-seven, so the collector stops at the first one.
        previous = {
            "failures": [{"repo": "beta", "workflow": "CI", "run": 3, "url": "u",
                          "finished_at": "2026-12-31T12:30:00Z", "conclusion": "failure"}],
            "running": [],
            "queued": [],
        }

        def get(url):
            raise urllib.error.HTTPError("u", 403, "Forbidden", {}, None)

        snapshot = self.mod.collect(repos=["alpha", "beta"], get=get, now=self.NOW,
                                    previous=previous, sleep=lambda _: None)
        self.assertEqual(0, snapshot["repos"]["read"])
        self.assertEqual(["alpha", "beta"], snapshot["repos"]["failed"])
        self.assertEqual(["beta"], snapshot["repos"]["carried"])
        self.assertEqual(1, snapshot["summary"]["failures"],
                         "the repository that could not be read keeps its last known failure")
        self.assertTrue(any("stopped reading after alpha" in note for note in snapshot["notes"]))

    def test_only_a_capped_number_of_pairs_is_read_per_collection(self):
        failures = [{"repo": "r%d" % i, "workflow": "CI", "run": i, "id": i, "url": "u",
                     "finished_at": "2026-12-31T12:30:00Z"} for i in range(30)]
        asked = []

        def get(url):
            asked.append(url)
            return {"jobs": [{"name": "Lint", "conclusion": "failure", "status": "completed",
                              "steps": [{"name": "Lint", "conclusion": "failure"}]}]}

        with mock.patch.object(self.mod, "PAIR_READS_PER_RUN", 25):
            classified = self.mod.classify_pairs(failures, "irvan-putra", get)
        self.assertEqual(25, len(asked),
                         "one collection asks for at most the cap's worth of job lists")
        self.assertEqual(30, len(classified), "every pair is still on the page")
        unread = [key for key, entry in classified.items() if entry.get("steps") is None]
        self.assertEqual(5, len(unread),
                         "the pairs past the cap say unread rather than being dropped")

    def test_the_pairs_that_fail_most_are_read_first(self):
        """A night puts more pairs in front of the budget than one collection can read. The pairs
        that fail most are read first, so the unread ones are the tail rather than an arbitrary
        half of them (main, 1 January 2027)."""
        failures = []
        for repo, count in (("quiet", 1), ("busy", 5), ("middle", 3)):
            for i in range(count):
                failures.append({"repo": repo, "workflow": "CI", "run": i, "id": i, "url": "u",
                                 "finished_at": "2026-12-31T12:3%d:00Z" % i})
        asked = []

        def get(url):
            asked.append(url)
            return {"jobs": [{"name": "Lint", "conclusion": "failure", "status": "completed",
                              "steps": [{"name": "Lint", "conclusion": "failure"}]}]}

        with mock.patch.object(self.mod, "PAIR_READS_PER_RUN", 2):
            classified = self.mod.classify_pairs(failures, "irvan-putra", get)
        self.assertEqual(2, len(asked), "the budget decides how many pairs are read")
        read = [url.split("/repos/irvan-putra/")[1].split("/")[0] for url in asked]
        self.assertEqual(["busy", "middle"], read,
                         "the pairs with the most failures are the ones that were read")
        unread = [key for key, entry in classified.items() if entry.get("steps") is None]
        self.assertEqual(["quiet"], [key.split("|")[0] for key in unread],
                         "the pair that failed once is the tail, not the busiest")
        self.assertEqual(3, len(classified), "every pair is still on the page")

    def test_the_collector_asks_for_enough_room_to_finish_its_own_collection(self):
        # 1 January 2027, 03:57: the collection started with more than the old floor of 150 left,
        # spent the pool partway through, and had every repository read refused after that. It
        # published 604 failures having read none of them, all carried from the snapshot before.
        self.assertGreaterEqual(self.mod.COST_FLOOR, 400,
                                "the floor is what a collection costs, not what it starts with")
        self.assertGreater(self.mod.COST_FLOOR, 150, "the floor that let that happen was 150")

    def test_a_collection_reads_every_pair_and_spaces_the_reads_out(self):
        # 1 January 2027, 02:43: 144 pairs against a cap of 25 left 44% of the page unread, and the
        # pairs at the tail were never reached because the busiest came first. The cap was the
        # wrong lever - the limit that was hit answers how fast the requests arrive, not how many
        # a collection makes - so a collection reads every pair and waits between the reads. The
        # pause was handed to classify_pairs and never used until this test existed.
        failures = [{"repo": f"r{i}", "workflow": "CI", "run": i, "id": i, "url": "u",
                     "finished_at": "2026-12-31T12:30:00Z"} for i in range(144)]
        asked = []
        slept = []

        def get(url):
            asked.append(url)
            return {"jobs": [{"name": "Lint", "conclusion": "failure", "status": "completed",
                              "steps": [{"name": "Lint", "conclusion": "failure"}]}]}

        classified = self.mod.classify_pairs(failures, "irvan-putra", get,
                                             pause=self.mod.PAIR_PAUSE, sleep=slept.append)
        self.assertEqual(144, len(asked), "every pair is read in one collection")
        self.assertEqual([self.mod.PAIR_PAUSE] * 143, slept,
                         "each read waits for the one before it, and nothing waits after the last")
        self.assertEqual(144, len(classified))
        self.assertFalse([key for key, entry in classified.items() if entry.get("steps") is None],
                         "nothing is left unread when the reads are allowed to be slow")
        self.assertGreaterEqual(self.mod.PAIR_READS_PER_RUN, 144,
                                "the cap is a bound on a population past what the page was built "
                                "for, not the thing that decides what a collection may explain")

    def test_a_pair_whose_jobs_cannot_be_read_keeps_the_steps_it_had(self):
        failures = [{"repo": "alpha", "workflow": "CI", "run": 7, "id": 700, "url": "u",
                     "finished_at": "2026-12-31T12:30:00Z"}]
        previous = {"classified": {"alpha|CI": {"run": 700, "steps": ["Lint"]}}}

        def get(url):
            raise urllib.error.HTTPError("u", 403, "Forbidden", {}, None)

        classified = self.mod.classify_pairs(failures, "irvan-putra", get, previous)
        self.assertEqual(["Lint"], classified["alpha|CI"]["steps"],
                         "a failed read says nothing about the run")

    # ---- what is running -------------------------------------------------------------

    def test_a_running_run_carries_how_long_it_has_run_and_its_jobs(self):
        snapshot = self.collect(
            {"alpha": {"workflow_runs": [self.run_doc(status="in_progress",
                                                      run_started_at="2026-12-31T12:00:00Z")]}},
            jobs={"1": {"jobs": [{"status": "in_progress"}] * 12 + [{"status": "queued"}] * 17}})
        run = snapshot["running"][0]
        self.assertEqual(60.0, run["elapsed_minutes"])
        self.assertEqual(12, run["jobs_running"])
        self.assertEqual(29, run["jobs_total"],
                         "29 shards of one matrix is what takes most of the pool")
        self.assertEqual("alpha", run["repo"])
        self.assertEqual("CI", run["workflow"])
        self.assertEqual(7, run["run"])

    def test_jobs_that_cannot_be_read_say_unread_rather_than_zero(self):
        snapshot = self.collect(
            {"alpha": {"workflow_runs": [self.run_doc(status="in_progress")]}},
            jobs={"1": urllib.error.URLError("no")})
        self.assertIsNone(snapshot["running"][0]["jobs_running"])
        self.assertIsNone(snapshot["running"][0]["jobs_total"])

    def test_a_run_with_no_start_time_has_no_elapsed(self):
        snapshot = self.collect({"alpha": {"workflow_runs": [
            self.run_doc(status="in_progress", run_started_at=None, created_at=None)]}})
        self.assertIsNone(snapshot["running"][0]["elapsed_minutes"])

    # ---- what is waiting -------------------------------------------------------------

    def test_every_waiting_status_is_waiting(self):
        for status in ("queued", "waiting", "pending", "requested"):
            snapshot = self.collect({"alpha": {"workflow_runs": [
                self.run_doc(status=status, created_at="2026-12-31T12:00:00Z")]}})
            self.assertEqual(1, len(snapshot["queued"]), status)
            self.assertEqual(60.0, snapshot["queued"][0]["waiting_minutes"], status)

    def test_a_waiting_run_is_behind_the_run_of_its_own_workflow(self):
        snapshot = self.collect({"alpha": {"workflow_runs": [
            self.run_doc(status="in_progress", run_number=9, run_started_at="2026-12-31T12:30:00Z"),
            self.run_doc(status="queued", run_number=10, id=2, created_at="2026-12-31T12:40:00Z"),
        ]}})
        waiting = snapshot["queued"][0]
        self.assertEqual("same workflow", waiting["reason"])
        self.assertIn("run 9 of the same workflow", waiting["behind"])
        self.assertIn("30 minutes in", waiting["behind"])

    def test_a_waiting_run_is_behind_a_full_pool_when_the_pool_is_full(self):
        runs = [self.run_doc(status="in_progress", name="run %d" % n, id=n,
                             run_started_at="2026-12-31T12:30:00Z") for n in range(20)]
        runs.append(self.run_doc(status="queued", name="another", id=99,
                                 created_at="2026-12-31T12:50:00Z"))
        jobs = {str(n): {"jobs": [{"status": "in_progress"}]} for n in range(20)}
        snapshot = self.collect({"alpha": {"workflow_runs": runs}}, jobs=jobs)
        self.assertEqual(20, snapshot["pool"]["in_use"])
        waiting = snapshot["queued"][0]
        self.assertEqual("the pool", waiting["reason"])
        self.assertIn("20 of 20 jobs in use", waiting["behind"])

    def test_a_waiting_run_behind_neither_says_so_instead_of_guessing(self):
        snapshot = self.collect({"alpha": {"workflow_runs": [
            self.run_doc(status="queued", created_at="2026-12-31T12:50:00Z")]}})
        waiting = snapshot["queued"][0]
        self.assertEqual("GitHub's queue", waiting["reason"])
        self.assertIn("GitHub's queue: 0 of 20 in use", waiting["behind"])

    def test_the_oldest_waiting_run_is_first(self):
        snapshot = self.collect({"alpha": {"workflow_runs": [
            self.run_doc(status="queued", run_number=1, id=1, created_at="2026-12-31T12:50:00Z"),
            self.run_doc(status="queued", run_number=2, id=2, created_at="2026-12-31T11:00:00Z"),
        ]}})
        self.assertEqual([2, 1], [r["run"] for r in snapshot["queued"]])
        self.assertEqual(2, self.mod.oldest_waiting(snapshot)["run"])

    # ---- what failed -----------------------------------------------------------------

    def test_a_failure_in_the_window_is_reported_newest_first(self):
        snapshot = self.collect({"alpha": {"workflow_runs": [
            self.run_doc(conclusion="failure", run_number=1, id=1, updated_at="2026-12-31T10:00:00Z"),
            self.run_doc(conclusion="timed_out", run_number=2, id=2, updated_at="2026-12-31T12:00:00Z"),
            self.run_doc(conclusion="success", run_number=3, id=3),
        ]}})
        self.assertEqual([2, 1], [r["run"] for r in snapshot["failures"]])
        self.assertEqual("timed_out", snapshot["failures"][0]["conclusion"])

    def test_a_failure_older_than_the_window_is_history(self):
        snapshot = self.collect({"alpha": {"workflow_runs": [
            self.run_doc(conclusion="failure", updated_at="2026-12-30T10:00:00Z")]}})
        self.assertEqual([], snapshot["failures"])

    def test_a_failure_with_no_time_is_not_counted(self):
        snapshot = self.collect({"alpha": {"workflow_runs": [
            self.run_doc(conclusion="failure", updated_at=None)]}})
        self.assertEqual([], snapshot["failures"])

    # ---- the pool --------------------------------------------------------------------

    def test_the_pool_counts_the_jobs_of_every_running_run_and_names_the_biggest(self):
        runs = [
            self.run_doc(status="in_progress", name="big", id=1, run_number=1,
                         run_started_at="2026-12-31T12:00:00Z"),
            self.run_doc(status="in_progress", name="small", id=2, run_number=2,
                         run_started_at="2026-12-31T12:30:00Z"),
        ]
        jobs = {"1": {"jobs": [{"status": "in_progress"}] * 12},
                "2": {"jobs": [{"status": "in_progress"}] * 2}}
        snapshot = self.collect({"alpha": {"workflow_runs": runs}}, jobs=jobs)
        self.assertEqual(14, snapshot["pool"]["in_use"])
        self.assertEqual(["big", "small"], [r["workflow"] for r in snapshot["pool"]["runs"]])
        self.assertEqual(14, snapshot["summary"]["in_use"])
        self.assertEqual(2, snapshot["summary"]["running"])

    def test_the_summary_counts_what_the_page_leads_with(self):
        snapshot = self.collect({"alpha": {"workflow_runs": [
            self.run_doc(status="in_progress", id=1),
            self.run_doc(status="queued", id=2),
            self.run_doc(conclusion="failure", id=3),
        ]}})
        self.assertEqual({"running": 1, "queued": 1, "failures": 1, "failure_repos": 1,
                          "in_use": 0, "limit": 20}, snapshot["summary"])

    # ---- the words -------------------------------------------------------------------

    def test_how_long_reads_in_the_unit_a_person_would_say(self):
        self.assertEqual("under a minute", self.mod.span(0.4))
        self.assertEqual("1 minute", self.mod.span(1))
        self.assertEqual("43 minutes", self.mod.span(43.4))
        self.assertEqual("85 minutes", self.mod.span(85), "under ninety minutes stays minutes")
        self.assertEqual("1.5 hours", self.mod.span(90))
        self.assertEqual("3.4 days", self.mod.span(60 * 24 * 3.4))
        self.assertEqual("unknown", self.mod.span(None))

    def test_a_length_in_a_cell_is_short_enough_not_to_wrap(self):
        self.assertEqual("now", self.mod.short(0.2))
        self.assertEqual("43 min", self.mod.short(43.4))
        self.assertEqual("2.1 h", self.mod.short(126))
        self.assertEqual("3.4 d", self.mod.short(60 * 24 * 3.4))
        self.assertEqual("unknown", self.mod.short(None))

    def test_a_moment_is_written_the_way_the_coverage_page_writes_it(self):
        when = datetime.datetime(2026, 12, 31, 13, 52, tzinfo=datetime.timezone.utc)
        self.assertEqual("31 Dec 2026 20:52 WIB", self.mod.stamp(when))
        self.assertEqual("2026-12-31T13:52:00Z", self.mod.iso(when))
        self.assertEqual(when, self.mod.parse_iso("2026-12-31T13:52:00Z"))
        self.assertIsNone(self.mod.parse_iso(""))
        self.assertIsNone(self.mod.parse_iso("not a time"))

    # ---- the causes -------------------------------------------------------------------

    def collect_with(self, pages, jobs=None, previous=None, repos=("alpha",)):
        """A fake API that answers per page, so a repository can be given several pages."""
        asked = []

        def get(url):
            asked.append(url)
            if "/jobs?per_page=100" in url:
                run_id = url.split("/runs/")[1].split("/")[0]
                value = (jobs or {}).get(run_id, {"jobs": []})
                if isinstance(value, Exception):
                    raise value
                return value
            repo = url.split("/repos/irvan-putra/")[1].split("/")[0]
            page = int(url.rsplit("page=", 1)[1])
            value = pages.get(repo, [])
            return {"workflow_runs": value[page - 1] if page <= len(value) else []}
        snapshot = self.mod.collect(repos=list(repos), get=get, now=self.NOW, previous=previous)
        snapshot["_asked"] = asked
        return snapshot

    def test_a_cause_is_read_from_the_failing_step(self):
        self.assertEqual("the coverage gate", self.mod.classify(["Coverage gate"])[0])
        # The earliest failing step decides (main, 31 December 2026: "the first failing step
        # wins"). A run that failed at the tests and then at the step that keeps their report is a
        # test failure; the report step only failed because there was nothing to keep.
        self.assertEqual("the tests",
                         self.mod.classify(["Unit tests under coverage", "Keep the unit test report"])[0])
        self.assertEqual("the unit-test report was not kept",
                         self.mod.classify(["Keep the unit test report"])[0])
        self.assertEqual("a combined check step",
                         self.mod.classify(["Lint, format, types, duplication, mutation, coverage"])[0])
        self.assertEqual("no failing step recorded", self.mod.classify([])[0])
        self.assertIn("cancelled by its own concurrency group",
                      self.mod.classify([])[1],
                      "the note says the shape the data shows, not a workflow file that cannot run")
        self.assertNotIn("cannot run", self.mod.classify([])[1])
        self.assertEqual("other: something new", self.mod.classify(["something new"])[0])

    def test_a_run_that_held_no_floor_is_its_own_cause_and_not_a_failure(self):
        """The ratchet exits 3 on purpose when its history has no comparable point. Counting that
        as a real failure is what makes a red stop meaning anything, so it is classified apart,
        from the annotation title the step leaves rather than from its log."""
        cause, note, step = self.mod.classify(
            ["Coverage ratchet"], ["coverage ratchet NOT MEASURED"])
        self.assertEqual("not measured", cause)
        self.assertIn("no floor", note)
        self.assertIn("nothing was being defended", note)
        self.assertEqual("Coverage ratchet", step)
        # Any other title, or none at all, leaves the ordinary reading alone.
        self.assertEqual("the coverage gate",
                         self.mod.classify(["Coverage gate"], ["some other annotation"])[0])
        self.assertEqual("the coverage gate", self.mod.classify(["Coverage gate"], None)[0])

    def test_a_fallen_floor_and_a_report_it_could_not_read_are_two_causes(self):
        """A drop is the code; an unreadable report is the measurement failing. They share a step
        and they do not share a fix, so they do not share a cause (main, 2 January 2027)."""
        cause, note, step = self.mod.classify(
            ["The floor this repository holds"], ["coverage ratchet BELOW FLOOR"])
        self.assertEqual("the ratchet floor", cause)
        self.assertIn("fell below the best this repository has recorded", note)
        self.assertEqual("The floor this repository holds", step)
        cause, note, step = self.mod.classify(
            ["The floor this repository holds"], ["coverage ratchet NO USABLE REPORT"])
        self.assertEqual("the ratchet could not measure", cause)
        self.assertIn("could not read a report", note)
        self.assertIn("not a figure that fell", note)
        # With no title at all - every run recorded before these titles existed - the step is
        # still the ratchet's floor rather than a one-off, because that is what it is.
        self.assertEqual("the ratchet floor",
                         self.mod.classify(["The floor this repository holds"])[0])

    def test_the_annotation_is_read_only_for_the_pairs_that_can_carry_one(self):
        """The titles cost a jobs read and a read per failed job, so they are read where the
        question is: a pair whose failing step is the coverage gate or the ratchet."""
        reads = []

        def get(url):
            reads.append(url)
            if "/jobs" in url:
                return {"jobs": [{"conclusion": "failure", "check_run_url": "https://api/check-runs/1",
                                  "steps": [{"name": "Coverage ratchet", "conclusion": "failure"}]}]}
            return [{"title": "coverage ratchet NOT MEASURED"}]

        titles = self.mod.annotation_titles("irvan-putra", "x", 7, get)
        self.assertEqual(["coverage ratchet NOT MEASURED"], titles)
        self.assertEqual(2, len(reads), "one jobs read and one annotations read")

    def test_the_step_shown_under_a_cause_is_the_step_that_produced_it(self):
        # kokok run 52995300149 failed at a test and then at "Keep the unit test report", and the
        # page showed the test under the report's cause. The two have to be the same step.
        cause, note, step = self.mod.classify(
            ["cold-start public-key regression in a fresh worker", "Keep the unit test report"])
        self.assertEqual("the unit-test report was not kept", cause)
        self.assertEqual("Keep the unit test report", step)
        cause, note, step = self.mod.classify(["Coverage gate"])
        self.assertEqual("Coverage gate", step)

    def test_a_step_nobody_has_named_is_read_by_the_kind_of_work_it_is(self):
        """Eleven one-run causes in the first snapshot were a linter, a build or a test suite
        under names the table had never seen (main, 31 December 2026)."""
        for step, cause in (("Run npm test", "the tests"),
                            ("Build", "the build"),
                            ("Format", "the formatter"),
                            ("Run Dependabot", "dependency updates"),
                            ("Run the analysis", "static analysis"),
                            ("Run the mutants over this shard", "mutation testing"),
                            ("hk run check", "the local checks"),
                            ("every caller pins a canonical that carries HEAD's guard copies",
                             "the pin check"),
                            ("Merge the coverage slices into one report, and run the gate over it",
                             "the coverage gate"),
                            ("Write it into the history, that file alone", "the coverage recorder")):
            self.assertEqual(cause, self.mod.classify([step])[0], step)

    def test_every_cause_says_what_it_is(self):
        for needles, cause, note in self.mod.CAUSES:
            self.assertTrue(needles, cause)
            self.assertTrue(note, "%s has no line saying what it is" % cause)

    def test_failures_are_counted_by_cause_with_their_repositories(self):
        snapshot = self.collect_with(
            {"alpha": [[
                self.run_doc(id=1, run_number=1, conclusion="failure", name="Coverage",
                             updated_at="2026-12-31T12:10:00Z"),
                self.run_doc(id=2, run_number=2, conclusion="failure", name="Coverage",
                             updated_at="2026-12-31T12:20:00Z"),
            ]],
             "beta": [[
                self.run_doc(id=3, run_number=3, conclusion="failure", name="Pages",
                             updated_at="2026-12-31T12:30:00Z"),
            ]]},
            jobs={"1": {"jobs": [{"conclusion": "failure", "status": "completed",
                                  "steps": [{"conclusion": "failure", "name": "Coverage gate"}]}]},
                  "2": {"jobs": [{"conclusion": "failure", "status": "completed",
                                  "steps": [{"conclusion": "failure", "name": "Coverage gate"}]}]},
                  "3": {"jobs": [{"conclusion": "failure", "status": "completed",
                                  "steps": [{"conclusion": "failure",
                                             "name": "Run actions/deploy-pages@v4"}]}]}},
            repos=("alpha", "beta"))
        causes = {c["cause"]: c for c in snapshot["causes"]}
        self.assertEqual(2, causes["the coverage gate"]["runs"])
        self.assertEqual(["alpha"], causes["the coverage gate"]["repos"])
        self.assertEqual("https://github.com/irvan-putra/alpha/actions/runs/1",
                         causes["the coverage gate"]["newest"]["url"],
                         "the newest run of the pair is the example")
        self.assertEqual(1, causes["the Pages deploy"]["runs"])
        self.assertEqual(3, sum(c["runs"] for c in snapshot["causes"]),
                         "every failed run is in exactly one cause")

    def test_a_pair_whose_newest_failure_has_not_changed_is_not_read_again(self):
        run = self.run_doc(id=1, run_number=1, conclusion="failure",
                           updated_at="2026-12-31T12:10:00Z")
        jobs = {"1": {"jobs": [{"conclusion": "failure", "status": "completed",
                                "steps": [{"conclusion": "failure", "name": "Coverage gate"}]}]}}
        first = self.collect_with({"alpha": [[run]]}, jobs=jobs)
        second = self.collect_with({"alpha": [[run]]}, jobs={}, previous=first)
        self.assertEqual("the coverage gate", second["causes"][0]["cause"])
        self.assertEqual([], [u for u in second["_asked"] if "/jobs" in u],
                         "no jobs request: the pair kept the steps the last snapshot recorded")

    def test_a_pair_keeps_the_steps_so_a_renamed_cause_relabels_it(self):
        run = self.run_doc(id=1, run_number=1, conclusion="failure",
                           updated_at="2026-12-31T12:10:00Z")
        jobs = {"1": {"jobs": [{"conclusion": "failure", "status": "completed",
                                "steps": [{"conclusion": "failure", "name": "Coverage gate"}]}]}}
        first = self.collect_with({"alpha": [[run]]}, jobs=jobs)
        first["classified"]["alpha|CI"]["cause"] = "a name from an older snapshot"
        again = self.mod.summarise_causes(first["failures"], first["classified"])
        self.assertEqual("the coverage gate", again[0]["cause"],
                         "the cause is derived from the step, not carried as a label")

    def test_the_newest_run_under_a_cause_says_which_step_failed(self):
        snapshot = self.collect_with(
            {"alpha": [[self.run_doc(id=1, run_number=1, conclusion="failure",
                                     name="Android build")]]},
            jobs={"1": {"jobs": [{"conclusion": "failure", "status": "completed",
                                  "steps": [{"conclusion": "failure",
                                             "name": "Keep the unit test report"}]}]}})
        self.assertEqual("Keep the unit test report",
                         snapshot["causes"][0]["newest"]["step"],
                         "a workflow named Android build can fail at the report step, and the "
                         "page has to show the step rather than leave the reader to guess")

    def test_a_jobs_read_that_fails_says_unread_rather_than_guessing(self):
        snapshot = self.collect_with(
            {"alpha": [[self.run_doc(id=1, conclusion="failure")]]},
            jobs={"1": urllib.error.URLError("no")})
        self.assertEqual("unread", snapshot["causes"][0]["cause"])

    def test_the_page_draws_the_cause_table_from_the_same_snapshot(self):
        page = self.mod.render(self.snapshot(causes=[
            {"cause": "the coverage gate", "note": "the gate itself", "runs": 34,
             "repos": ["cacah", "onda"],
             "newest": {"repo": "cacah", "workflow": "Coverage", "run": 18,
                        "url": "https://github.com/irvan-putra/cacah/actions/runs/1",
                        "finished_at": "2026-12-31T12:00:00Z"}}]))
        self.assertIn("What the failures are", page)
        self.assertIn("Failed runs", page)

    # ---- the page --------------------------------------------------------------------

    def snapshot(self, **fields):
        doc = {
            "collected_at": "2026-12-31T12:17:00Z",
            "owner": "irvan-putra",
            "pool": {"limit": 20, "in_use": 14, "runs": [
                {"repo": "kemas", "workflow": "Android CI", "run": 410, "jobs_running": 12,
                 "jobs_total": 29, "elapsed_minutes": 41.0}]},
            "running": [{"repo": "kemas", "workflow": "Android CI", "run": 410,
                         "url": "https://github.com/irvan-putra/kemas/actions/runs/410",
                         "branch": "main", "event": "push",
                         "started_at": "2026-12-31T11:36:00Z", "elapsed_minutes": 41.0,
                         "jobs_running": 12, "jobs_total": 29}],
            "queued": [{"repo": "bidik", "workflow": "Android CI", "run": 411,
                        "url": "https://github.com/irvan-putra/bidik/actions/runs/411",
                        "branch": "main", "event": "push", "status": "queued",
                        "created_at": "2026-12-31T11:26:00Z", "waiting_minutes": 51.0,
                        "reason": "same workflow",
                        "behind": "run 410 of the same workflow, running 41 minutes"}],
            "failures": [{"repo": "nada", "workflow": "CI", "run": 9,
                          "url": "https://github.com/irvan-putra/nada/actions/runs/9",
                          "branch": "main", "event": "push", "conclusion": "failure",
                          "finished_at": "2026-12-31T09:00:00Z"}],
            "repos": {"read": 95, "failed": [], "not_public": 1},
            "summary": {"running": 1, "queued": 1, "failures": 1, "in_use": 14, "limit": 20},
            "notes": [],
        }
        doc.update(fields)
        return doc

    def test_the_page_links_the_site_one_stylesheet(self):
        page = self.mod.render(self.snapshot())
        self.assertIn('<link rel="stylesheet" href="patuh.css">', page)
        self.assertNotIn("<style>", page, "one stylesheet for the site, not a copy per page")

    def test_the_page_states_when_the_snapshot_was_collected(self):
        page = self.mod.render(self.snapshot())
        self.assertIn("31 Dec 2026 19:17 WIB", page)
        self.assertIn('data-point="2026-12-31T12:17:00Z"', page,
                      "the age is read against the reader's clock, not baked in")

    def test_the_page_says_it_is_not_a_live_view(self):
        page = self.mod.render(self.snapshot())
        self.assertIn("not a live view", page)
        self.assertIn("on a schedule and on request", page)

    def test_the_page_contacts_github_and_nothing_else(self):
        page = self.mod.render(self.snapshot())
        hosts = set(re.findall(r"https?://([^/\"'\s]+)", page))
        self.assertEqual({"raw.githubusercontent.com", "github.com"}, hosts,
                         "a snapshot read from the repository, and no other site")

    def test_the_snapshot_is_embedded_so_the_page_is_never_blank(self):
        page = self.mod.render(self.snapshot())
        self.assertIn('id="snapshot"', page)
        self.assertIn('"collected_at"', page)

    def test_a_snapshot_cannot_break_out_of_the_script_tag(self):
        page = self.mod.render(self.snapshot(owner="</script><script>alert(1)</script>"))
        self.assertNotIn("</script><script>alert(1)", page)
        self.assertIn("<\\/script>", page)

    def test_a_page_with_no_snapshot_says_so_rather_than_showing_zeros(self):
        page = self.mod.render(self.snapshot(collected_at=None))
        self.assertIn("no snapshot collected yet", page)

    # ---- the entry point -------------------------------------------------------------

    def run_main(self, argv):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.mod.main(argv)
        return code, out.getvalue()

    def test_collecting_writes_the_snapshot_and_says_what_it_saw(self):
        import tempfile
        self.mod.registry_repos = lambda path: (["alpha"], 3)
        self.mod.api_budget.await_budget = lambda *a, **k: "read"
        self.mod.collect = lambda **kwargs: self.snapshot()
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue.json")
            code, out = self.run_main(["--out", path])
            with open(path, encoding="utf-8") as f:
                written = json.load(f)
        self.assertEqual(0, code)
        self.assertEqual("2026-12-31T12:17:00Z", written["collected_at"])
        self.assertIn("1 running, 1 waiting, 14 of 20 job slots in use", out)

    def test_drawing_writes_the_page_from_the_committed_snapshot(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.snapshot(), f)
            page = os.path.join(folder, "site", "queue.html")
            code, out = self.run_main(["--render", page, "--snapshot", path])
            with open(page, encoding="utf-8") as f:
                written = f.read()
        self.assertEqual(0, code)
        self.assertIn("<title>Queue</title>", written)
        self.assertIn("drew", out)

    def test_how_old_a_snapshot_is(self):
        now = datetime.datetime(2026, 12, 31, 13, 0, tzinfo=datetime.timezone.utc)
        self.assertIsNone(self.mod.stale_hours({"collected_at": None}, now=now))
        self.assertEqual(2.0, self.mod.stale_hours({"collected_at": "2026-12-31T11:00:00Z"}, now=now))
        self.assertEqual(0.5, self.mod.stale_hours({"collected_at": "2026-12-31T12:30:00Z"}, now=now))

    def test_an_activity_trigger_collects_nothing_when_the_snapshot_is_fresh(self):
        """The trigger is activity; --only-if-stale is what stops every push costing 400 requests."""
        import tempfile
        collected = []
        self.mod.collect = lambda **kwargs: collected.append(kwargs) or {}
        fresh = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"collected_at": fresh}, f)
            code, out = self.run_main(["--out", path, "--only-if-stale", "--stale-hours", "1"])
        self.assertEqual(0, code)
        self.assertEqual([], collected, "a fresh snapshot is not collected again")
        self.assertIn("collects nothing", out)

    def test_an_activity_trigger_collects_when_the_snapshot_is_old(self):
        import tempfile
        collected = []

        def fake_collect(**kwargs):
            collected.append(kwargs)
            return {"collected_at": "2026-12-31T20:00:00Z", "classified": {},
                    "summary": {"running": 0, "queued": 0, "in_use": 0, "limit": 20,
                                "failures": 0},
                    "repos": {"read": 1, "failed": [], "carried": []}}

        self.mod.collect = fake_collect
        self.mod.registry_repos = lambda path: (["alpha"], [])
        self.mod.api_budget.await_budget = lambda token, floor=None: "read"
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"collected_at": "2020-01-01T00:00:00Z"}, f)
            code, out = self.run_main(["--out", path, "--only-if-stale", "--stale-hours", "1"])
        self.assertEqual(0, code)
        self.assertEqual(1, len(collected), "an old snapshot is collected once")
        self.assertIn("repositories read", out)

    def test_a_stale_snapshot_asks_for_one_collection(self):
        """The collector's cron never fired, so the page build asks when the snapshot is old."""
        import tempfile
        dispatched = []
        self.mod.dispatch_collector = lambda token: dispatched.append(token) or 204
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"collected_at": "2020-01-01T00:00:00Z"}, f)
            code, out = self.run_main(["--refresh-if-stale", "--snapshot", path])
        self.assertEqual(0, code)
        self.assertEqual(1, len(dispatched), "one dispatch, not a loop")
        self.assertIn("dispatched", out)

    def test_a_fresh_snapshot_asks_for_nothing(self):
        import tempfile
        dispatched = []
        self.mod.dispatch_collector = lambda token: dispatched.append(token) or 204
        fresh = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"collected_at": fresh}, f)
            code, out = self.run_main(["--refresh-if-stale", "--snapshot", path])
        self.assertEqual(0, code)
        self.assertEqual([], dispatched)
        self.assertIn("inside the", out)

    def test_a_snapshot_with_no_moment_is_not_called_stale(self):
        import tempfile
        dispatched = []
        self.mod.dispatch_collector = lambda token: dispatched.append(token) or 204
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queue.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"collected_at": None}, f)
            code, out = self.run_main(["--refresh-if-stale", "--snapshot", path])
        self.assertEqual(0, code)
        self.assertEqual([], dispatched)
        self.assertIn("no age to judge", out)

    def test_the_dispatch_is_one_post_to_the_workflow(self):
        seen = {}

        class Response:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        def urlopen(req, timeout=None):
            seen["url"] = req.full_url
            seen["method"] = req.get_method()
            seen["body"] = req.data
            seen["auth"] = req.get_header("Authorization")
            return Response()
        original = self.mod.urllib.request.urlopen
        self.mod.urllib.request.urlopen = urlopen
        try:
            status = self.mod.dispatch_collector("tok")
        finally:
            self.mod.urllib.request.urlopen = original
        self.assertEqual(204, status)
        self.assertEqual("https://api.github.com/repos/irvan-putra/patuh/actions/workflows/"
                         "queue.yml/dispatches", seen["url"])
        self.assertEqual("POST", seen["method"])
        self.assertEqual({"ref": "main"}, json.loads(seen["body"].decode()))
        self.assertEqual("Bearer tok", seen["auth"])

    def test_neither_out_nor_render_is_an_error(self):
        with self.assertRaises(SystemExit):
            self.mod.main([])



class QueueClockTests(unittest.TestCase):
    """The collector keeps its own clock: it waits until the snapshot is due, then hands the next
    run on.

    On 1 January 2027 the page sat hours old on a busy afternoon and neither of its triggers could
    do anything about it. No hourly cron in this account fires hourly (measured 30 December 2026),
    and workflow_run fires for this repository and no other, so the four workflows it listened for
    stopped waking it the moment patuh's own push traffic stopped while kaji and bidik kept pushing
    in their own repositories. The chain is the fix - a run waits until the snapshot is due, then
    dispatches the next one - and these are the parts of it that can be wrong.
    """

    def load(self):
        import importlib.util
        import pathlib
        path = pathlib.Path(patuh.REPO_DIR) / "tools" / "queue_snapshot.py"
        spec = importlib.util.spec_from_file_location("patuh_queue_clock", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def setUp(self):
        self.mod = self.load()
        self.slept = []
        self.mod.sleep = lambda seconds: self.slept.append(seconds)
        self.said = []

    def run_main(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.mod.main(argv)
        return code, out.getvalue()

    def snapshot_at(self, when):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "queue.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"collected_at": when}, f)
        return path

    def fresh(self, minutes=0):
        moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=minutes)
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_a_fresh_snapshot_is_waited_for_until_it_is_due(self):
        """45 minutes and the settle, because the collector declines at the limit itself: a wait
        that ended exactly on it could wake a second early and collect nothing."""
        path = self.snapshot_at(self.fresh())
        code = self.mod.wait_until_due(path, 0.75, 50, report=self.said.append)
        self.assertEqual(0, code)
        self.assertAlmostEqual(45 * 60 + self.mod.SETTLE_SECONDS, sum(self.slept), delta=5)
        self.assertTrue(all(step <= 60 for step in self.slept),
                        "the wait sleeps in a minute at a time so the log moves")
        self.assertIn("waits", self.said[0])
        self.assertIn("collects now", self.said[-1])

    def test_a_snapshot_past_the_limit_is_not_waited_for(self):
        """A push, a cron fire or a hand dispatch that arrives when the snapshot is due collects
        at once rather than holding a slot first."""
        path = self.snapshot_at("2020-01-01T00:00:00Z")
        code = self.mod.wait_until_due(path, 0.75, 50, report=self.said.append)
        self.assertEqual(0, code)
        self.assertEqual([], self.slept)
        self.assertIn("past the", self.said[0])
        self.assertIn("collects now", self.said[0])

    def test_the_wait_is_capped(self):
        """However old the snapshot, the wait has a ceiling: a run cannot hold a slot forever, and
        a snapshot old enough to be past the ceiling is one a collection should take now."""
        path = self.snapshot_at(self.fresh())
        self.mod.wait_until_due(path, 3.0, 10, report=self.said.append)
        self.assertAlmostEqual(600, sum(self.slept), delta=5)

    def test_a_snapshot_with_no_moment_is_not_waited_for(self):
        path = self.snapshot_at(None)
        code = self.mod.wait_until_due(path, 0.75, 50, report=self.said.append)
        self.assertEqual(0, code)
        self.assertEqual([], self.slept)
        self.assertIn("nothing to wait for", self.said[0])

    def test_a_missing_snapshot_is_not_waited_for(self):
        """The first run of the chain has no file to read at all."""
        code = self.mod.wait_until_due(os.path.join(tempfile.mkdtemp(), "queue.json"), 0.75, 50,
                                       report=self.said.append)
        self.assertEqual(0, code)
        self.assertEqual([], self.slept)

    def test_the_cli_waits_and_says_how_long(self):
        path = self.snapshot_at(self.fresh())
        code, out = self.run_main(["--wait-until-due", "--snapshot", path,
                                   "--stale-hours", "0.75", "--max-wait-minutes", "10"])
        self.assertEqual(0, code)
        self.assertAlmostEqual(600, sum(self.slept), delta=5)
        self.assertIn("waits", out)

    def test_the_next_collection_is_dispatched_paced(self):
        """The chain's one link: paced, so a burst of triggers cannot become a burst of
        collections, and dispatched by the run's own token, so no new secret."""
        seen = {}

        def dispatch(token, **kwargs):
            seen["token"] = token
            seen["inputs"] = kwargs.get("inputs")
            return 204

        self.mod.dispatch_collector = dispatch
        saved = os.environ.get("GITHUB_TOKEN")
        os.environ["GITHUB_TOKEN"] = "tok"
        try:
            code, out = self.run_main(["--dispatch-next"])
        finally:
            if saved is None:
                del os.environ["GITHUB_TOKEN"]
            else:
                os.environ["GITHUB_TOKEN"] = saved
        self.assertEqual(0, code)
        self.assertEqual({"pace": "true"}, seen["inputs"])
        self.assertEqual("tok", seen["token"])
        self.assertIn("dispatched", out)

    def test_the_dispatch_body_carries_the_inputs(self):
        seen = {}

        class Response:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(req, timeout=None):
            seen["body"] = req.data
            return Response()

        original = self.mod.urllib.request.urlopen
        self.mod.urllib.request.urlopen = urlopen
        try:
            status = self.mod.dispatch_collector("tok", inputs={"pace": "true"})
        finally:
            self.mod.urllib.request.urlopen = original
        self.assertEqual(204, status)
        self.assertEqual({"ref": "main", "inputs": {"pace": "true"}},
                         json.loads(seen["body"].decode()))


class ToolModuleNameTests(unittest.TestCase):
    """A tool whose filename is a stdlib module name shadows it for every script in tools/.

    tools/queue.py did exactly that: running python3 tools/cross_repo_refs.py puts tools/ first on
    sys.path, so concurrent.futures' own `import queue` found our file and the estate audit died
    with "module 'queue' has no attribute 'SimpleQueue'". It failed from 31 December 2026 20:50 and
    nothing said so, because the failure was inside a step nobody had made fail before (1 January
    2027).
    """

    def test_no_tool_filename_is_a_stdlib_module_name(self):
        tools = pathlib.Path(patuh.REPO_DIR) / "tools"
        stdlib = set(sys.stdlib_module_names)
        shadows = sorted(p.name for p in tools.glob("*.py") if p.stem in stdlib)
        self.assertEqual(
            [],
            shadows,
            "these tools/ files are named after stdlib modules, so a script in tools/ imports them "
            "instead of the stdlib one: " + ", ".join(shadows),
        )


class CrossRepoRefsTests(unittest.TestCase):
    """A step that could not read the estate must fail, not report a pass over nothing.

    patuh #53, 1 January 2027: the audit's cross-repo step asked /user/repos, and the workflow's
    own installation token is not a user with repositories, so it answered with an empty list.
    The step then printed "0 across 0 repositories" and PASSed while blind. The inventory is now
    the owner's public listing, the one the estate read uses, and both an empty inventory and a
    read that did not complete fail the step and say which read it was.
    """

    def setUp(self):
        import importlib.util
        path = os.path.join(patuh.REPO_DIR, "tools", "cross_repo_refs.py")
        spec = importlib.util.spec_from_file_location("patuh_cross_repo_refs", path)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.mod.TOKEN = "a-token"
        self.mod.TARGET = "patuh"
        self.asked = []

    def run_main(self, answers):
        def api(path):
            self.asked.append(path)
            for prefix, answer in answers:
                if path.startswith(prefix):
                    return answer
            return {"__error": 404}

        self.mod.api = api
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.mod.main()
        return code, out.getvalue()

    def inventory(self, *names):
        return [{"name": n, "owner": {"login": "irvan-putra"}} for n in names]

    def test_the_inventory_is_the_owners_listing_not_user_repos(self):
        """The listing has to be one the workflow's own installation token can answer."""
        self.run_main([("/users/irvan-putra/repos", self.inventory("patuh"))])
        self.assertTrue(self.asked, "nothing was asked")
        self.assertTrue(self.asked[0].startswith("/users/irvan-putra/repos"),
                        "the inventory must come from the owner's listing: " + self.asked[0])
        self.assertNotIn("/user/repos", " ".join(self.asked),
                         "/user/repos answers an installation token with an empty list (#53)")

    def test_an_empty_inventory_fails_instead_of_passing(self):
        code, out = self.run_main([("/users/irvan-putra/repos", [])])
        self.assertEqual(2, code, "an empty inventory is a failed read, not a clean estate")
        self.assertIn("inventory is empty", out)

    def test_a_refused_listing_names_the_code(self):
        code, out = self.run_main([("/users/irvan-putra/repos", {"__error": 403})])
        self.assertEqual(2, code)
        self.assertIn("HTTP 403", out)

    def test_a_workflow_listing_that_fails_is_a_partial_read_not_a_clean_repository(self):
        code, out = self.run_main([
            ("/users/irvan-putra/repos", self.inventory("patuh")),
            ("/repos/irvan-putra/patuh/contents/.github/workflows", {"__error": 403}),
        ])
        self.assertEqual(2, code, "a count that drops an unreadable repository is partial")
        self.assertIn("did not complete", out)

    def test_a_repository_with_no_workflows_directory_is_not_a_failure(self):
        code, out = self.run_main([
            ("/users/irvan-putra/repos", self.inventory("patuh")),
            ("/repos/irvan-putra/patuh/contents/.github/workflows", {"__error": 404}),
        ])
        self.assertEqual(0, code, out)
        self.assertIn("PASS", out)

    def test_a_reference_that_is_not_on_main_still_fails(self):
        sha = "a" * 40
        content = base64.b64encode(
            ("uses: irvan-putra/patuh/.github/workflows/check.yml@" + sha).encode()).decode()
        code, out = self.run_main([
            ("/users/irvan-putra/repos", self.inventory("patuh")),
            ("/repos/irvan-putra/patuh/contents/.github/workflows/check.yml",
             {"content": content}),
            ("/repos/irvan-putra/patuh/contents/.github/workflows",
             [{"name": "check.yml"}]),
            ("/repos/irvan-putra/patuh/compare/main...", {"status": "ahead"}),
        ])
        self.assertEqual(1, code, out)
        self.assertIn("does not hold", out)


if __name__ == "__main__":
    # Last in the file on purpose: a guard in the middle leaves every class below
    # it silently unrun, which is how the coverage tests went unrun on 2026-12-26.
    unittest.main(verbosity=2)


class InstallHooksTests(unittest.TestCase):
    """The installer puts cetakan's hook and this repository's identity guard in one place."""

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def installer(self):
        with open(os.path.join(self.ROOT, "ci", "install-hooks.sh"), encoding="utf-8") as f:
            return f.read()

    def test_the_pre_push_wrapper_runs_the_installed_guard(self):
        """The pre-push slot belongs to the installed guard. cetakan's own pre-push body is the older
        copy of the same check and it sourced ci/git-identity.sh, which no repository carries any
        more, so installing it beside the guard would refuse every push over a missing file."""
        text = self.installer()
        self.assertIn('guard=$(git rev-parse --git-dir)/hooks/pre-push', text)
        self.assertIn('exec sh "$guard" "$@" < "$tmp"', text)
        self.assertNotIn('cetakan-pre-push" "$@" < "$tmp" || exit $?', text)
        self.assertNotIn("ci/pre-push-identity.sh", text)

    def test_the_ref_lines_are_kept_and_handed_to_the_guard(self):
        text = self.installer()
        self.assertIn('cat > "$tmp"', text)
        self.assertIn('< "$tmp"', text)

    def test_a_clone_without_the_guard_refuses_rather_than_pushing_unchecked(self):
        """A hook that looks installed and is not is the defect this shape exists to end, so the
        wrapper refuses the push and says how to install the guard."""
        text = self.installer()
        self.assertIn("no identity guard is installed in this clone", text)
        self.assertIn("ci/install-push-guard.sh", text)


