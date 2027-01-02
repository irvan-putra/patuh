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
