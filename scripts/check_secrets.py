#!/usr/bin/env python3
"""Block a commit that stages an obvious credential.

Scans only the lines being added to the index (the staged diff), so it runs in
milliseconds and never reads files you are not committing. Run it before the
commit exists: once a key is pushed to GitHub it is already public, so a
later scan is too late.

Deliberately pattern-based and dependency-free: no network, no extra tools.
It only catches high-signal shapes (AWS key IDs, private keys, GitHub/Slack/
Google/Stripe tokens) to keep false positives low. An added value that is
itself an obvious placeholder (e.g. AWS's AKIAIOSFODNN7EXAMPLE) is ignored;
for a placeholder that does not contain such a token, run with --no-verify.

The scan must see the bytes that are actually committed, so it disables
textconv and external diff drivers: those would otherwise let a configured
.gitattributes driver rewrite the staged content before we read it.
"""

import re
import subprocess
import sys

PATTERNS = [
    ("AWS access key ID", re.compile(r"\b(?:AKIA|ASIA|AIDA|AROA|AGPA|ANPA|ANVA|AIPA)[0-9A-Z]{16}\b")),
    # Built from -{5} so this file's own source does not match the pattern.
    ("private key block", re.compile(r"-{5}BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-{5}")),
    ("PGP private key block", re.compile(r"-{5}BEGIN PGP PRIVATE KEY BLOCK-{5}")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,251}|github_pat_[A-Za-z0-9_]{82})\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Stripe secret key", re.compile(r"\bsk_live_[0-9A-Za-z]{24,}\b")),
]

# Substrings that mark a matched value itself as a documented placeholder
# (e.g. AWS's AKIAIOSFODNN7EXAMPLE). Applied to the matched token, not the
# whole line: surrounding prose like "sample upload" must not hide a real key.
PLACEHOLDERS = ("example", "redacted", "placeholder", "dummy", "sample", "fake", "xxxx", "<your", "changeme", "****")

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# New-file header. --src-prefix/--dst-prefix force the b/ prefix regardless of
# diff.noprefix, but accept its absence too.
NEW_FILE = re.compile(r"^\+\+\+ (?:b/)?(.*)$")


def _is_placeholder(value):
    low = value.lower()
    return any(p in low for p in PLACEHOLDERS)


def find_secrets(diff):
    """Yield (path, line number, pattern name) for credentials in a unified diff."""
    if isinstance(diff, bytes):
        lines = (line.decode("utf-8", errors="replace") for line in diff.split(b"\n"))
    else:
        lines = diff.split("\n")
    path = None
    new_line = 0
    in_header = False
    for line in lines:
        if line.endswith("\r"):
            line = line[:-1]
        if line.startswith("diff --git "):
            in_header = True
            path = None
            new_line = 0
            continue
        if in_header:
            m = NEW_FILE.match(line)
            if m:
                path = None if m.group(1) == "/dev/null" else m.group(1)
                continue
            if not line.startswith("@@"):
                # index/---/mode lines before the first hunk
                continue
            in_header = False
            # fall through so the hunk header below sets new_line

        m = HUNK.match(line)
        if m:
            new_line = int(m.group(1))
            continue
        # Inside a hunk every "+" line is added content, including one whose
        # text itself starts with "++" (the patch line begins "+++").
        if line.startswith("+"):
            if path:
                for name, pattern in PATTERNS:
                    if any(
                        not _is_placeholder(match.group(0))
                        for match in pattern.finditer(line)
                    ):
                        yield path, new_line, name
                        break
            new_line += 1
        elif line.startswith(" "):
            new_line += 1


def main():
    # --no-textconv/--no-ext-diff: scan the committed bytes, not a driver's
    # rewrite. --src-prefix/--dst-prefix: stable paths even with diff.noprefix.
    # --text makes binary files visible; --no-renames turns renames into
    # delete/add pairs so new content is scanned. Capture bytes and split on
    # LF only so git's raw content is not altered by universal newlines.
    diff = subprocess.run(
        ["git", "diff", "--cached", "--unified=0", "--inter-hunk-context=0",
         "--no-color", "--diff-filter=ACM", "--no-textconv", "--no-ext-diff",
         "--text", "--no-renames", "--src-prefix=a/", "--dst-prefix=b/"],
        capture_output=True, check=True,
    ).stdout

    hits = list(find_secrets(diff))
    if hits:
        sys.stderr.write("Potential secret(s) in staged changes:\n")
        for path, lineno, name in hits:
            sys.stderr.write(f"  {path}:{lineno}: {name}\n")
        sys.stderr.write(
            "Remove the credential, or commit with --no-verify if it is a placeholder.\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
