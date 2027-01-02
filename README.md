# patuh

Patuh checks that all apps and repos in this account follow the same rules.
It only reads and reports. It never changes a project.

**Live report:** https://vanipy.com/patuh/ (every check for every project in one table)

**Queue:** https://vanipy.com/patuh/queue.html (what is running, what is waiting, and what each
waiting run is behind; a snapshot, and the page says when it was collected)

Why these rules live in one place instead of in each repository, and
which of them the tools now do instead (mise, hk, axe-core), is on
[Our five check tools](https://vanipy.com/kaji/check-tools/).

## What it checks

For each Android app:

- **App ID.** It must be the expected `com.vanipy.*` name. Patuh never
  changes an ID, because Android would treat that as a new app.
- **Version.** Three numbers (like 1.2.3). The same version must appear in the
  build file, the release tag, the APK file name, the gallery card and the
  icon badge.
- **Icon.** One 192px picture with the version strip at the bottom. Old
  icon folders and extra icon files fail. The badge text must match the version.
- **Permissions.** Must equal the approved list. Any extra or missing one fails.
- **App name.** Must be the approved lowercase name.
- **Checksum.** Uses GitHub's own file digest. We no longer publish
  `.sha256` or `SHA256SUMS` files, and a latest release that carries one fails
  the `release-sidecar` check. With `--apk`, patuh downloads the APK and compares it.

For every repo:

- **Basics.** Public, has a README, and the latest commit has the right author.
- **Default branch.** Must be `main`, forks included. No exceptions.
- **Branches.** A branch with no open pull request, no commit that is not already
  on the default branch, and no commit for seven days fails: that is a branch
  left behind after its work landed. Everything else is reported and never
  fails - the head of an open pull request (here, or on the upstream repo a
  fork targets), a branch on a fork that tracks the upstream branch of the same
  name, and any branch carrying commits that are not on the default branch.
  "On main" is decided by patch id (`git cherry`), not by ancestry, so a branch
  left behind by a history rewrite does not read as live work: its commits are
  the pre-rewrite objects, but the same patches are on main. The report says
  which branches it treated as live and why.
- **Fork names.** A fork's repo name must differ from its upstream's repo name. If the
  upstream name cannot be read, the check fails; it never skips. A private fork,
  which the public listing does not show, is read live with the audit token, so
  no upstream name is stored here; if the token cannot read it, the check fails.
- **Commit identity.** No commit on any branch may carry an identity this family
  does not know. An allowlist, not a list of the addresses that have gone wrong
  before: his verified addresses pass (`irvan.putra@gmail.com`,
  `irvan-putra@users.noreply.github.com`), so do the people the repository itself
  records in `CONTRIBUTORS`, and bots; everything else fails whatever shape it
  takes. The blacklist this replaced named `agent@instinct.com`, `irvan@vanipy.com`
  and the name `Instinct Agent`, and the next inventions were `agent@instinct.local`,
  `singgah@users.noreply.github.com` and `bendang <dev@vanipy.com>`, each one
  invisible to a rule written for the one before it (sweep of 2026-12-22). Who may
  author a commit is recorded per repository: `MAINTAINERS` names the maintainer,
  `CONTRIBUTORS` names everyone else whose commits are there. Author and committer
  are both read, over every branch and tag, from a clone without file contents;
  pull-request head refs are not fetched by a clone, so a commit that only ever
  lived there is outside this check. Forks are skipped, because their history is
  upstream's. A history that cannot be read fails instead of skipping, and so does
  a `CONTRIBUTORS` that cannot be read, because then nobody can be told apart from
  an address an agent invented. patuh only reports, so the rewrite stays his
  decision. This one reads every repository in the owner listing, and a scoped
  `--only` run reads that app's own repositories, so a push gate catches its own
  history and a release gate never fails on another repository's.
- **Push guard.** The guard exists once, in cetakan's `ci/pre-push-identity.sh`, and a
  repository commits only `ci/install-push-guard.sh`, which fetches it into the clone's
  hooks directory: no copy, no digest, no pin, nothing to drift. `ci/push.sh` sources
  that installed guard and hands it the push, so the route and a plain `git push` refuse
  the same commits by the same rules. The rest of the push guard is copied: `ci/push.sh`,
  `MAINTAINERS`, `ci/record-contributor.py` and
  `.github/workflows/contributors.yml`, byte-identical to patuh's own copies, and
  its own `CONTRIBUTORS`. The guard sets the one checked commit identity from
  `MAINTAINERS` and asks git what it will actually write; the push refuses a commit
  whose author or committer is not an address the repository records (the
  maintainer's, the people in `CONTRIBUTORS`), a bot's, or one named in
  `PUSH_IDENTITY_ALLOW` for that push, then reads the branch back from the remote.
  The same check runs as a hook: cetakan's `pre-push` asks the same questions of the
  commits a push would add, so a clone that has been set up cannot push a bad identity
  whatever command is typed. `ci/push.sh` stays the explicit route and this gate is
  the backstop behind both. The hook itself lives in one place, cetakan: a repository
  carries `ci/install-hooks.sh` and a one-line `ci/hooks.pin` naming the cetakan
  commit and the sha256 of each hook, and the installer fetches at that commit,
  verifies both digests and installs only on a match. When it cannot fetch, or a
  digest differs, it fails and says the clone has no hook, so a hook that looks
  installed and is not cannot happen. A cetakan rewrite breaks every pin at once and
  loudly, which is the cost of one copy.
  `CONTRIBUTORS` is each repository's own list of people, so it is required and
  never compared, and the workflow records a newcomer from the push to the default
  branch that lands their work: recording is part of accepting a contribution, and
  an open pull request has not been accepted. It reads commit authors only, never
  committers, and refuses every address shape the identity check refuses, so the
  list it writes can never widen itself with an invention (2026-12-22, after
  bendang recorded an agent identity from an open pull request, fc72de0). It also
  never records the maintainer himself: his name, his address, or an address one
  or two edits from his on the same domain are refused, and the push guard
  refuses a commit that carries one even when `CONTRIBUTORS` records it
  (2026-12-25, after irvan.puta@gmail.com, one letter short of the `MAINTAINERS`
  address, was recorded and then accepted by the guard). The
  workflow runs on `push` alone: GitHub's default event policy blocks
  `pull_request_target` in public repositories, so a workflow starting with it
  never loads at all. A missing or drifted copy fails, because that is how an
  environment quietly goes back to inventing an address. `tools/sync_push_guard.py` puts
  patuh's copies into a clone and creates an empty `CONTRIBUTORS` where a
  repository has none; the change is made in patuh first. Forks and private
  repositories are outside the public listing this check reads.
- **AI declaration.** Every repository carries `AI-DECLARATION.md`. A repository without
  it fails, and a file that cannot be read fails too, so the check never passes on a
  guess. Eight repositories are out of scope, each for a written reason in
  `conventions.json`: the hand-written and third-party old ones, the two profile
  repositories, `vnproject.id` and the private `satpam` fork. All of them show as INFO,
  so an exemption always shows in the report.
- **Idle workflows.** No workflow is disabled by GitHub for inactivity, and no
  scheduled workflow sits in a repository inactive 45+ days (GitHub disables
  schedules after 60). Registered private repos are read live with the audit
  token. This check moved into this repo on 2026-12-01.
- **Project boards.** An open issue is recorded on its repository's board or in its
  roadmap; a repository with neither, and at least one open issue, fails. Reading a
  board needs a credential that can see a user's project boards, which the run's own
  token cannot: asked for one, it answers "no board" instead of an error, and that
  reads as a repository with no board. So patuh reads boards with one read-only
  token, `PATUH_PROJECT_TOKEN`, a classic token with the single scope `read:project`.
  Irvan chose it on 2026-12-26 16:36, and it narrows his public-only no-token rule
  rather than deleting it: every other check still reads public repositories with no
  credential. When the secret is missing the board half reports a SKIP that names it;
  when the read fails it reports a FAIL with the reason. Neither falls through to the
  roadmap silently.
- **Commit-day.** Its own daily workflow (23:30 WIB), not the weekly audit:
  the WIB day must have at least one commit on a public repository, counted
  via the contributions API with the run's own token. Public repositories
  only: private commits are neither counted nor named, and no personal
  access token is used. Every run grades the last completed day, whatever
  hour it runs, so the 23:30 run grades yesterday - a day GitHub's counts
  have had a full day to settle (17 Dec read 8 commits at 01:31 and 64 at
  09:53). A day with no commit still fails, on the next run. The line names
  the graded day and the run time, so a red always says which day it is
  about. This check moved into this repo on 2026-12-01.
- **Names.** New names have no L or R and do not start with I. Old names are
  allowed, with a warning.
- **Gallery.** Every app has a card in kaji's gallery, and the card version
  matches the latest release.
- **Registry.** Every repo on GitHub must be in `projects.json`. A new repo
  that is missing fails, and so does an entry for a repo that no longer
  exists on GitHub (`registry-gone`): a deleted repo is pruned, not left as
  an open question. Only GitHub's own 404 counts as deleted, so an
  unanswered lookup shows as REVIEW instead of guessing either way.

## What is built

- The per-app checks: version, package ID, launcher label, permissions, icon family geometry, release shape and the gallery catalog, each against the convention and against the project's own approved baseline.
- The cross-repository rules: the identity and push guards, the pins that point at patuh's own copies, and the fork-name rule.
- The estate audit: one run over every registered repository, with the coverage page and the gate list it reads.
- The queue page: every public repository's running and waiting runs, the 20-job pool they share and who is holding it, and the failures of the last day. Collected by its own workflow, drawn by `queue.html`, and never a live view: it states when its snapshot was taken.
- The pin and the gate that callers use, so a caller's own run judges itself by the same rules.

## What is open

- Its own numbers: the coverage gate red at 73 percent (#13), its own gate red on five statements and one branch (#35), a sparkline per gated repository (#12).
- What the audit's red means: a standing backlog making red meaningless (#32), the estate audit sharing a job with the code gate (#34), GitHub not running the scheduled workflows (#22), the weekly check reading the estate twice (#25), the gate running only on schedule and dispatch (#40), the page build's own cron (#33).
- What the gate judges: a failing step hiding the checks behind it (#23), the gate never judging a commit's kind (#24), issue-first counting a synced commit in the wrong repository (#27), the coverage step judging a 56-repository fallback while the estate reads 95 (#37), a repository created mid-audit failing as unregistered (#39), the record's gate list missing eleven repositories (#20), the coverage page showing one figure where gate and point disagree (#31).
- The local run: no coverage subcommand in ci/local-checks.sh (#19), .coverage still a tracked binary (#38).
- The checks themselves: the consistency check red (#16), a registered check for data-file invariants (#17), the gallery check going silent (#21), and #18, whose title is just "x".

## Rules that live in one file

`rules.json` holds one entry per rule this family agreed on: the rule in a
sentence, the check that enforces it, the run that runs that check, the
repositories it covers, and where the rule came from. `python3 patuh.py --rules`
reads it in seconds and fails a rule with no check behind it: an entry that
names no check, a check nothing emits, a workflow that stopped calling its
check or lost its schedule, or a check that produced nothing in the run that
should have produced it. The weekly audit reads the same file with every
check's rows in hand, so a check that stopped emitting turns a rule red.

A rule that cannot be checked is written down as `judgement` with the reason,
and reported on every run, so the gap stays visible instead of being forgotten.
Rules that are agreed but not yet enforceable stay out of the file and are
listed in [issue #11](https://github.com/irvan-putra/patuh/issues/11): a rule
goes in only with its check.

## What it does not check

- Whether the art looks good, the app works, or the wording is right. A human
  looks at those. Such items show as REVIEW.
- Secrets. Use a separate secret scanner.
- Inside the built APK, it does not read the app ID, permissions or name. It
  reads those from source. It does check the APK file, checksum and icon.
- Licences. The ladder below is the rule; no check enforces it yet.

## The licence ladder

The rule for every repo, set by Irvan on 25 Dec 2026:

- Forks keep their upstream's licence. Do not change them.
- Everything else takes the highest rung its own shipped dependencies allow:
  AGPL-3.0, else GPL-3.0, else GPL-2.0, else MIT.
- What it guards against, in his words: free riding and the tragedy of the
  commons, tivoization, and the paradox of intolerance.
- AGPL-3.0 is the only rung with a network clause, which is where free riding
  happens now, and it and GPL-3.0 both carry the anti-tivoization terms, so a
  device that ships the code has to let its owner replace it. GPL-2.0 has
  neither: a GPL-2.0-only repo gives up the network clause and permits
  tivoization, so it is a weaker rung, not an equal one.
- Contributors are the blocker, not dependencies: every author of real code has
  to agree before a repo moves.

The audit of every repo against this rule: https://vanipy.com/kaji/repo-licences/

Reading the result: CLEAN means every check ran and passed. Skipped or REVIEW
items are always listed, so a green run is not proof that everything is fine.

## Run it

```bash
python3 patuh.py                 # all checks, online
python3 patuh.py --apk           # also download and check the APKs
python3 patuh.py --only myapp   # one project
python3 patuh.py --offline       # source checks only
python3 patuh.py --json report.json
python3 patuh.py --cache verified.json   # skip work that provably has not changed
```

Needs Python 3.8+ and git. The icon checks need `pip install pillow==12.3.0`.
Without it they show SKIP, never a silent pass.

Exit code: 0 = no failures, 1 = at least one failure, 2 = wrong usage.

GitHub Actions runs everything every Monday at 09:00 WIB, and on demand. A red
run means something drifted between releases.

## Skipping work that has not changed

`--cache FILE` keeps two things between runs, and both are tied to something
that cannot change under us:

- **The last checked commit per repository.** When a repo's default-branch
  commit, `conventions.json`, that project's registry entry and `patuh.py`
  itself are all unchanged, the recorded source findings are reused and the
  repository is not cloned at all. The report says so with a `source-unchanged`
  line. Any change to one of the four re-runs every check for that repo, so a
  new commit, a new rule or a new check is never judged by an old result.
- **The verified release-asset digests.** GitHub's asset digest is immutable,
  so a digest that matches the one already verified means the same bytes: the
  APK is not downloaded again, and the report says the download was skipped and
  that the packaged icon was not re-read.

The cache is a JSON file the weekly workflow keeps in the Actions cache. Delete
it, or run without `--cache`, and the next run checks everything again. Offline
runs never read or write it. It never holds a pass that was not earned by a run
against the same inputs.

## Settings

- `conventions.json`: the shared rules, each with its source.
- `projects.json`: the list of repos, with app ID, name, permissions and
  notes about exceptions.
- A repo can add its own `patuh.json` (example in `examples/patuh.json`).

A baseline changes only by a deliberate commit, never by running patuh.

## Release gate for an app

An app can call `.github/workflows/release-gate.yml` so a release cannot go out
if a check fails. It runs before the build, on the built APK before publishing,
and after publishing. Pin it by full commit SHA, not a tag.

```yaml
jobs:
  consistency:
    uses: irvan-putra/patuh/.github/workflows/release-gate.yml@5790e934361c918657a50a22633200ca3baeb5e3
    with:
      app: myapp
      published: false   # pre-publish gate on the exact tree being released
  build:
    needs: consistency
    # ... build and sign the APK, upload it as an artifact named candidate-apk ...
  candidate-bytes:
    needs: build
    uses: irvan-putra/patuh/.github/workflows/release-gate.yml@5790e934361c918657a50a22633200ca3baeb5e3
    with:
      app: myapp
      published: false
      candidate_apk_artifact: candidate-apk   # byte-check BEFORE publishing
  publish:
    needs: candidate-bytes
    # ... gh release create ...
  verify:
    needs: publish
    uses: irvan-putra/patuh/.github/workflows/release-gate.yml@5790e934361c918657a50a22633200ca3baeb5e3
    with:
      app: myapp
      published: true    # post-publish: verifies the live release + gallery
```

The gate checks the caller's own code, never patuh's. Before publishing it
checks the APK file itself, so a problem stops the release. After publishing
it can only report a problem, not undo it. To check a release workflow's
shape: `python3 tools/validate_caller_chain.py path/to/release.yml`. It is
for release workflows only.

## Repo list

`projects.json` lists every owner repo. Most are `inventory-only`: patuh knows
they exist but runs no real checks. They show REVIEW, never PASS. Qualified
apps and websites get the full checks above. Moving an app to the full
checks is the owner's decision.

---

## Roadmap

One line per open item, and the line points at the issue that carries it.

- [#9 patuh discovery: 3 unregistered repositories](https://github.com/irvan-putra/patuh/issues/9)
- [#10 Caller pins drift from the guard copies the repositories carry](https://github.com/irvan-putra/patuh/issues/10)
- [#11 Rules registry: one entry per rule, and the check that enforces it](https://github.com/irvan-putra/patuh/issues/11)

Built with AI assistance (Instinct and others). Not everything has been reviewed by Irvan.
