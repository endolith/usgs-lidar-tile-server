#!/usr/bin/env python3
"""Block a commit that stages an obvious credential.

Scans only the lines being added to the index (the staged diff), so it runs in
milliseconds and never reads files you are not committing. Run it before the
commit exists: once a key is pushed to GitHub it is already public, so a
later scan is too late.

Deliberately pattern-based and dependency-free: no network, no extra tools.
It only catches high-signal shapes (AWS key IDs, private keys, GitHub/Slack/
Google/Stripe tokens) to keep false positives low. Run with --no-verify to skip
if a match is genuinely a placeholder.
"""

import re
import subprocess
import sys

PATTERNS = [
    ("AWS access key ID", re.compile(r"\b(?:AKIA|ASIA|AIDA|AROA|AGPA|ANPA|ANVA|AIPA)[0-9A-Z]{16}\b")),
    # Built from -{5} so this file's own source does not match the pattern.
    ("private key block", re.compile(r"-{5}BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-{5}")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,251}|github_pat_[A-Za-z0-9_]{82})\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Stripe secret key", re.compile(r"\bsk_live_[0-9A-Za-z]{24,}\b")),
]

# Substrings that mark a value as a documented placeholder rather than a real
# credential (e.g. AWS's AKIAIOSFODNN7EXAMPLE).
PLACEHOLDERS = ("example", "redacted", "placeholder", "dummy", "sample", "fake", "xxxx", "<your", "changeme", "****")

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def main():
    diff = subprocess.run(
        ["git", "diff", "--cached", "--unified=0", "--no-color", "--diff-filter=ACM"],
        capture_output=True, text=True, check=True,
    ).stdout

    path = None
    new_line = 0
    hits = []
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line[6:] != "/dev/null" else None
            continue
        m = HUNK.match(line)
        if m:
            new_line = int(m.group(1))
            continue
        if line.startswith("+") and not line.startswith("+++"):
            if path and not any(p in line.lower() for p in PLACEHOLDERS):
                for name, pattern in PATTERNS:
                    if pattern.search(line):
                        hits.append((path, new_line, name))
                        break
            new_line += 1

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
