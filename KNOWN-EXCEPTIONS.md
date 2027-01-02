# Known exceptions

A red gate with its reason written down, so the next person who reads it finds the reason instead
of investigating it again. Nothing reads this file. It is not an allowlist, an entry here does not
make any check pass, and nothing may be added to it that is not a dated, named decision.

## 2027-01-02 — kokok `2569d60` — commit-type

`2569d60 'feat: the gate holds the floor this repository recorded'` fails the commit-type check
because the vocabulary in `conventions.json` carries `feature` and not `feat`.

An amend was prepared with the tree unchanged — `76f7c86e39a09af1291dd12081e9d35dd3d301a0` before
and after, checked — and the subject `feature: the gate holds the floor this repository recorded`.
kokok's main refused the push: `! [remote rejected] main -> main (protected branch hook declined)`,
with force pushes disabled and admins enforced on that branch. The protection was not going to be
opened for a commit subject, so the commit keeps its subject and this check keeps failing on it.

The decision is Irvan's, and it is a rule change he owns rather than one this repository makes for
him: whether `feat` should be accepted beside `feature` in the vocabulary, or the commit stays
flagged. Until he says, this entry is the whole of what anyone needs to know about that red.
## 2027-01-02 — bendang `be4fe71` — committer identity

`be4fe71 'test: the world tiles tests measure 100 themselves (#86)'` has the right author,
`irvan-putra <irvan.putra@gmail.com>`, and the wrong committer, `Instinct Agent
<agent@instinct.com>`.

The commit was rebased onto the bot's `fec25c9` record-coverage commit in the same shell call as
the push, and that call carried no identity, so the rebase re-created the commit with the default
committer. patuh's guard caught it on the way out: `pre-push: refusing the push, these commits do
not carry the checked identity irvan.putra@gmail.com: be4fe71 Instinct Agent`. The guard is right
to keep flagging it.

A corrected commit, `cc4f2f2`, has the same tree — `e4f24e152b46c81cfc56fe7a313adbb991b765cb`
before and after, checked — and both identities correct. bendang's `main` refuses force pushes
(`allow_force_pushes` false, no rulesets), so the corrected commit cannot replace the pushed one
and the protection is not being opened for a committer line. The range `fec25c9..main` holds that
one commit and nothing else, and no pin in bendang names `be4fe71` or any commit after it.

So the commit stays as it is: its tree is the coverage fix, and only its committer is wrong. The
lesson for the next push is in the same place: rebase in a call of its own, read the identity back,
then push.
