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
