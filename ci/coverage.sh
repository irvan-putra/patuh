#!/bin/sh
# Run the tests under coverage, and fail under 100%.
#
#     sh ci/coverage.sh
#
# Branch coverage, not just lines: a condition that is only ever taken one way
# is a branch no test reaches, and the four measures Irvan asks for are
# statements, branches, functions and lines - for Python, statements and
# branches with every function body counted.
#
# 100 is the whole rule, with nothing excluded. A line no test reaches is
# rewritten so a test reaches it, mocked, or deleted when it is dead code -
# never named as an exception.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
cd "$root"

python3 -m coverage run --branch --source=patuh tests/test_patuh.py
python3 -m coverage report --fail-under=100 --show-missing

# The three files every repository executes: tools/coverage_point.py computes a run's
# point, tools/record_coverage_point.py writes it into the history, and
# tools/coverage_ratchet.py decides whether the run is held to anything. Twenty-four
# repositories fetch them at RATCHET_REF and run them, and until 2026-01-02 each
# repository carried its own test for a copy of one of them, so the canonical files
# were held at 100 nowhere at all. Their own run, in its own data file, so the
# figure the record job reads above is still patuh's.
COVERAGE_FILE=.coverage.tools python3 -m coverage run --branch \
    --include='tools/coverage_point.py,tools/record_coverage_point.py,tools/coverage_ratchet.py' \
    -m pytest -q tests/test_coverage_point.py tests/test_coverage_point_cli.py \
    tests/test_record_coverage_point.py tests/test_record_coverage_api.py \
    tests/test_coverage_ratchet.py tests/test_coverage_ratchet_readers.py \
    tests/test_ratchet_dry_run.py
COVERAGE_FILE=.coverage.tools python3 -m coverage report --fail-under=100 --show-missing \
    --include='tools/coverage_point.py,tools/record_coverage_point.py,tools/coverage_ratchet.py'

# The guard copies and the gate's inner ref are the same fact in two places, and nothing made them
# agree: on 2026-12-27 a guard copy changed twice after the inner ref was moved once, and 46
# callers' gates went red comparing their new copy against the ref's old one. This fails at the
# moment the copy changes without the ref moving, rather than when someone reads a caller's gate.
python3 tools/check_inner_pin.py
