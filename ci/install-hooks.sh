#!/bin/sh
# Point this clone's hooks at ci/hooks, so the identity check runs on every push.
#
#     ci/install-hooks.sh
#
# Run once per clone, from the repository root or anywhere inside it. It sets
# core.hooksPath in this clone's config and prints what it set. Nothing is
# written outside the clone, and nothing is copied into .git/hooks: the hook
# lives in ci/hooks, so it is versioned with the rest of ci and reviewed like it.
set -eu

root=$(git rev-parse --show-toplevel)
cd "$root"

if [ ! -f ci/hooks/pre-push ]; then
    echo "ci/install-hooks.sh: ci/hooks/pre-push is missing" >&2
    exit 1
fi
chmod +x ci/hooks/pre-push 2>/dev/null || true

git config core.hooksPath ci/hooks
echo "ci/install-hooks.sh: core.hooksPath is now $(git config core.hooksPath)"
echo "ci/install-hooks.sh: $(ls ci/hooks | tr '\n' ' ')"
