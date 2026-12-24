# Adding a contributor

`CONTRIBUTORS` at the root is the list of people whose commits this repository
carries, and two checks read it: the push guard in `ci/push.sh` and patuh's
identity check both allow an address written there, and refuse one nobody wrote.
So a pull request from someone new needs one entry added before it merges.

1. Before merging, the maintainer, or an agent acting for him, adds the entry to
   `CONTRIBUTORS` in the file's shape: `N:` the name their commits carry, `E:`
   the address they carry, `D:` what they contributed and where the record of it
   is, which is the pull request. That commit goes on `main`.
2. Where the repository carries `tools/pii_allow.json`, this is also the moment
   to decide whether the address goes into it. The personal-data check refuses
   every address that file does not allow, and a recorded contributor's address
   is published the moment it lands, so it is his call, not a step to automate.
3. The merge then lands green.

A contributor is never the maintainer. An entry naming his name, his address, or
an address one or two edits from his on the same domain is refused: the recorder
does not write it, the push guard refuses a commit that carries it whatever
`CONTRIBUTORS` says, and patuh's identity check refuses it even when a repository
records it. That rule is from 2026-12-25, when a commit carried
irvan.puta@gmail.com, one letter short of the `MAINTAINERS` address, the recorder
wrote it into `CONTRIBUTORS`, and the guard then accepted the very address it
exists to refuse.

If that step is skipped, the push that carries their work is red on the identity
gate, and `.github/workflows/contributors.yml` records the author from that push
in its own follow-up commit, so the next push is green. That is the backstop, not
the normal path: it works, and it costs a red run and a two-commit trail where one
entry before the merge would have done.
