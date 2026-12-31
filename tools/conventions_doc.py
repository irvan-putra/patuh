#!/usr/bin/env python3
"""Render the conventions section every repository carries, from conventions.json.

Irvan, app chat 2026-12-26 16:46: an agent working in one of his repositories
has no in-repo statement of how a commit or an issue is written - the rules
live in patuh's checks, and the only file an agent looks for, CONTRIBUTING.md,
was about contributor identity alone. So the section is generated from
conventions.json, carried into each repository, and marked as generated.

One source, no hand-written copies:

    python3 tools/conventions_doc.py            # print the block
    python3 tools/conventions_doc.py --write PATH  # put it in a CONTRIBUTING.md

patuh's check conventions-doc fails a repository whose copy is stale, so a
repository cannot drift from the file this renders.
"""
import argparse
import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

BEGIN = "<!-- patuh:conventions begin -->"
END = "<!-- patuh:conventions end -->"
BLOCK_RE = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END), re.S)

SOURCE_URL = "https://github.com/irvan-putra/patuh/blob/main/conventions.json"


def render(conv):
    """The section, exactly as every repository carries it."""
    v = conv.get("vocabulary") or {}
    types = v.get("types") or []
    labels = v.get("reasoning") or []
    never_alone = v.get("reasoning_never_alone") or []
    source_required = v.get("reasoning_source_required") or []
    lines = [
        BEGIN,
        "",
        "## Conventions every commit and issue here follows",
        "",
        "Generated from [conventions.json](%s) by `tools/conventions_doc.py`. "
        "Do not edit this section by hand: patuh fails a repository whose copy has drifted." % SOURCE_URL,
        "",
        "### The commit subject",
        "",
        "`<type>: <what changed> (#12)` - the kind of work, then the change in a few words, then the "
        "issue number it belongs to.",
        "",
        "- Types: %s." % ", ".join("`%s`" % t for t in types),
        "- A commit that cannot carry the number in its subject links the issue in its body.",
        "- The issue exists before the work starts, and the work stays on the issue it names.",
        "",
        "### The issue body",
        "",
        "Four lines at the top, then the detail:",
        "",
        "```text",
        "Type: bug",
        "From: where this came from, with the date",
        "Why later: what has to happen first, or Standalone: yes",
        "Follows: #12",
        "```",
        "",
        "- `Type:` one of %s." % ", ".join("`%s`" % t for t in types),
        "- `From:` who asked and when, in his words where they exist.",
        "- `Why later:` what has to happen first, or `Follows: #N` when it continues another issue; "
        "`Standalone: yes` when it waits on nothing.",
        "",
        "### How a claim is supported",
        "",
        "Every issue carries at least one of these, on its own line:",
        "",
        "- `MEASURED: <claim> - <source>` - it was measured, and the source is named%s."
        % (" and required" if "MEASURED" in source_required else ""),
        "- `ARGUED: <claim>` - it rests on an argument, and the argument is in the body.",
        "- `ASSUMED: <claim>` - it rests on an assumption.",
        "",
        ("An assumption is never the only support: an issue carried by `%s` alone is not support."
         % "`, `".join(never_alone)) if never_alone else "",
        "",
        "### The identity a commit carries",
        "",
        "Every commit here is authored and committed by `irvan-putra <irvan.putra@gmail.com>`. "
        "Nothing else: an address nobody here owns is refused by the push guard and by patuh's "
        "identity check, and a commit that carries one is rewritten.",
        "",
        # The sentence a fresh clone needs, carried in conventions.json so every copy says it
        # (31 December 2026: a machine-wide /etc/gitconfig supplied a committer nobody owns, and
        # the repositories that had not set their own identity took it).
        (conv.get("commit_identity") or {}).get("clone_note"),
        "",
        END,
    ]
    return "\n".join(line for line in lines if line is not None)


def put(text, path):
    """The file with the block replaced or appended. Returns (text, action)."""
    block = text if text.lstrip().startswith(BEGIN) else None
    with open(path, encoding="utf-8") as f:
        body = f.read()
    if BLOCK_RE.search(body):
        return BLOCK_RE.sub(lambda _: block or "", body, count=1), "replaced"
    if body and not body.endswith("\n"):
        body += "\n"
    return body + ("\n" if body else "") + block + "\n", "appended"


def main(argv=None):
    ap = argparse.ArgumentParser(description="render the conventions section from conventions.json")
    ap.add_argument("--conventions", default=os.path.join(ROOT, "conventions.json"))
    ap.add_argument("--write", default=None, help="CONTRIBUTING.md to update in place")
    args = ap.parse_args(argv)
    with open(args.conventions, encoding="utf-8") as f:
        conv = json.load(f)
    block = render(conv)
    if args.write:
        new, action = put(block, args.write)
        with open(args.write, "w", encoding="utf-8") as f:
            f.write(new)
        print("%s: %s" % (args.write, action))
    else:
        print(block)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
