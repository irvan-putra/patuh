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
    # /user/repos with affiliation=owner, not /users/<owner>/repos: the latter lists
    # public repositories only, and satpam is private and a real caller of patuh, so a
    # public-only inventory undercounts the dependency this exists to protect.
    names, page = [], 1
    while page <= 3:
        got = api(f'/user/repos?per_page=100&page={page}&affiliation=owner&sort=pushed')
        if not isinstance(got, list) or not got:
            break
        names += [r['name'] for r in got]
        page += 1
    return names


def main():
    if not TOKEN:
        print('SKIP cross-repo refs: no GITHUB_TOKEN in the environment')
        return 0
    names = repos()

    def scan(name):
        found = []
        listing = api(f'/repos/{OWNER}/{name}/contents/.github/workflows')
        if not isinstance(listing, list):
            return found
        for f in listing:
            if not f['name'].endswith(('.yml', '.yaml')):
                continue
            got = api(f'/repos/{OWNER}/{name}/contents/.github/workflows/{f["name"]}')
            if 'content' not in got:
                continue
            text = base64.b64decode(got['content']).decode('utf-8', 'replace')
            for m in REF.finditer(text):
                found.append((name, f['name'], m.group(1), m.group(2)))
        return found

    # Ninety-six repositories is a couple of hundred requests; one at a time is
    # over two minutes and the audit job's step would be the slowest thing in it.
    refs = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        for found in pool.map(scan, names):
            refs.extend(found)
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
        status = api(f'/repos/{OWNER}/{repo}/compare/main...{ref}').get('status', 'unknown')
        print(f'  {repo}@{ref[:7]} is {status}')
        if status not in ('behind', 'identical'):
            bad.append((repo, ref, status))
    if bad:
        print(f'FAIL cross-repo refs: {len(bad)} reference(s) into {TARGET} name a commit it does not hold')
        for repo, ref, status in bad:
            print(f'  {repo}@{ref[:7]} is {status}')
        return 1
    print(f'PASS cross-repo refs: every reference into {TARGET} names a commit on its main')
    return 0


if __name__ == '__main__':
    sys.exit(main())
