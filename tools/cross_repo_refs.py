#!/usr/bin/env python3
"""Every reference into this repository from every other repository, at any ref.

The records check reads one repository's own records, so it cannot see a
reference from another repository. That gap is how 141 workflows across 18
repositories kept pointing at an orphaned patuh commit for hours after patuh's
own records were fixed (2026-12-29).

Existence is not the test, ancestry is. The API answers for an orphaned commit
until git collects it: a commit that is not on the branch still returns 200, so
a check that asks "does this exist" says yes and the reference stays broken
until the next push to each caller. The only honest question is whether the ref
is on the target's main, which is what compare answers: behind or identical
means yes, ahead or diverged means no.

It prints the dependency inventory every run, green or red, because a check
that only speaks when something is broken leaves the shape of the estate
unknown until it breaks.
"""
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

OWNER = 'irvan-putra'
TARGET = sys.argv[1] if len(sys.argv) > 1 else 'patuh'
TOKEN = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN') or ''
REF = re.compile(r'irvan-putra/([A-Za-z0-9_.-]+)/(?:\.github/workflows/[A-Za-z0-9_.-]+|[A-Za-z0-9_./-]*?)@([0-9a-f]{40}|[A-Za-z0-9_./-]+)')


def api(path):
    req = urllib.request.Request(
        'https://api.github.com' + path,
        headers={'Authorization': 'Bearer ' + TOKEN, 'Accept': 'application/vnd.github+json',
                 'User-Agent': 'patuh'})
    try:
        return json.load(urllib.request.urlopen(req, timeout=25))
    except urllib.error.HTTPError as e:
        return {'__error': e.code}


def repos():
    """The owner's public repositories, from a listing any token can answer.

    The audit runs on the workflow's own installation token. /user/repos answers that token
    with an empty list - an installation is not a user with repositories - so the step printed
    "0 across 0 repositories" and passed while blind (patuh #53, 1 January 2027). The listing
    therefore has to be the owner's, the same one the estate read uses (tools/discover.py,
    /users/<owner>/repos), which also keeps the public-only rule Irvan set on 2026-12-13:
    the audit reads public repositories with the run's own token and no personal one.

    Returns the names and a note saying what the listing answered, so an empty inventory can
    say why it is empty instead of reporting a pass over nothing.
    """
    names, page, note = [], 1, ''
    while page <= 3:
        got = api(f'/users/{OWNER}/repos?type=owner&per_page=100&page={page}')
        if isinstance(got, dict) and '__error' in got:
            note = f'the listing answered HTTP {got["__error"]}'
            break
        if not isinstance(got, list) or not got:
            note = note or 'the listing answered with no repositories'
            break
        names += [r['name'] for r in got if r.get('owner', {}).get('login') == OWNER]
        if len(got) < 100:
            break
        page += 1
    return names, note


def main():
    if not TOKEN:
        print('SKIP cross-repo refs: no GITHUB_TOKEN in the environment')
        return 0
    names, note = repos()
    if not names:
        print('FAIL cross-repo refs: the repository inventory is empty, so no reference was checked')
        print(f'  /users/{OWNER}/repos: {note or "no repositories returned"}')
        print('  an empty inventory is a failed read, not a clean estate')
        return 2
    print(f'repository inventory: {len(names)} repositories from /users/{OWNER}/repos')

    def scan(name):
        found, failed = [], ''
        listing = api(f'/repos/{OWNER}/{name}/contents/.github/workflows')
        if isinstance(listing, dict) and '__error' in listing:
            # A 404 is a repository with no workflows directory, which is not a failed read.
            # Anything else is the read not happening, and a count that silently drops it
            # reports a partial estate as the whole one.
            if listing['__error'] != 404:
                failed = f'{name}: the workflow listing answered HTTP {listing["__error"]}'
            return found, failed
        if not isinstance(listing, list):
            return found, f'{name}: the workflow listing was not a directory listing'
        for f in listing:
            if not f['name'].endswith(('.yml', '.yaml')):
                continue
            got = api(f'/repos/{OWNER}/{name}/contents/.github/workflows/{f["name"]}')
            if isinstance(got, dict) and '__error' in got:
                failed = f'{name}/{f["name"]}: the file answered HTTP {got["__error"]}'
                continue
            if 'content' not in got:
                continue
            text = base64.b64decode(got['content']).decode('utf-8', 'replace')
            for m in REF.finditer(text):
                found.append((name, f['name'], m.group(1), m.group(2)))
        return found, failed

    # Ninety-six repositories is a couple of hundred requests; one at a time is
    # over two minutes and the audit job's step would be the slowest thing in it.
    refs, unread = [], []
    with ThreadPoolExecutor(max_workers=10) as pool:
        for found, failed in pool.map(scan, names):
            refs.extend(found)
            if failed:
                unread.append(failed)
    if unread:
        print(f'FAIL cross-repo refs: {len(unread)} read(s) did not complete, so the count below is partial')
        for line in sorted(unread)[:10]:
            print(f'  {line}')
        if len(unread) > 10:
            print(f'  and {len(unread) - 10} more')
    into = [r for r in refs if r[2] == TARGET]
    counts = Counter(r[2] for r in refs)
    print(f'cross-repo references: {len(refs)} across {len({r[0] for r in refs})} repositories')
    for target, n in counts.most_common():
        print(f'  {target} is referenced {n} times')
    bad = []
    for repo, ref in sorted({(r[2], r[3]) for r in into}):
        if not re.fullmatch(r'[0-9a-f]{40}', ref):
            print(f'  {repo}@{ref} is a named ref, not a commit')
            continue
        got = api(f'/repos/{OWNER}/{repo}/compare/main...{ref}')
        if isinstance(got, dict) and '__error' in got:
            print(f'  {repo}@{ref[:7]}: the compare answered HTTP {got["__error"]}')
            unread.append(f'{repo}@{ref[:7]}: the compare answered HTTP {got["__error"]}')
            continue
        status = got.get('status', 'unknown')
        print(f'  {repo}@{ref[:7]} is {status}')
        if status not in ('behind', 'identical'):
            bad.append((repo, ref, status))
    if unread:
        print(f'FAIL cross-repo refs: {len(unread)} read(s) did not complete, so this run cannot say '
              f'whether every reference into {TARGET} holds')
        return 2
    if bad:
        print(f'FAIL cross-repo refs: {len(bad)} reference(s) into {TARGET} name a commit it does not hold')
        for repo, ref, status in bad:
            print(f'  {repo}@{ref[:7]} is {status}')
        return 1
    print(f'PASS cross-repo refs: every reference into {TARGET} names a commit on its main')
    return 0


if __name__ == '__main__':
    sys.exit(main())
