#!/usr/bin/env python3
"""Block a commit that stages an obvious credential.

Scans only the lines being added to the index (the staged diff), so it runs in
milliseconds and never reads files you are not committing. Run it before the
commit exists: once a key is pushed to GitHub it is already public, so a
later scan is too late.

Deliberately pattern-based and dependency-free: no network, no extra tools.
It only catches high-signal shapes (AWS key IDs, private keys, GitHub/Slack/
Google/Stripe tokens) to keep false positives low. An added value that exactly
matches a documented placeholder (e.g. AWS's AKIAIOSFODNN7EXAMPLE) is ignored;
for any other placeholder, run with --no-verify.

The scan must see the bytes that are actually committed, so it disables
textconv and external diff drivers: those would otherwise let a configured
.gitattributes driver rewrite the staged content before we read it.
"""

import re
import subprocess
import sys

# Boundaries exclude only ASCII letters and digits. Python's \b treats "_" as
# a word character, which would hide MY_AKIA... or TOKEN_ghp_...; a trailing
# "_" is allowed deliberately.
TOKEN_START = r"(?<![A-Za-z0-9])"
TOKEN_END = r"(?![A-Za-z0-9])"

PATTERNS = [
    ("AWS access key ID", re.compile(TOKEN_START + r"(?:AKIA|ASIA|AIDA|AROA|AGPA|ANPA|ANVA|AIPA)[0-9A-Z]{16}" + TOKEN_END)),
    # Built from -{5} so this file's own source does not match the pattern.
    ("private key block", re.compile(r"-{5}BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-{5}")),
    ("PGP private key block", re.compile(r"-{5}BEGIN PGP PRIVATE KEY BLOCK-{5}")),
    ("GitHub token", re.compile(TOKEN_START + r"(?:gh[pousr]_[A-Za-z0-9]{36,251}|github_pat_[A-Za-z0-9_]{82})" + TOKEN_END)),
    ("Slack token", re.compile(TOKEN_START + r"xox[baprs]-[A-Za-z0-9-]{10,}" + TOKEN_END)),
    ("Google API key", re.compile(TOKEN_START + r"AIza[0-9A-Za-z_\-]{35}" + TOKEN_END)),
    ("Stripe secret key", re.compile(TOKEN_START + r"sk_live_[0-9A-Za-z]{24,}" + TOKEN_END)),
]

# Exact values documented as placeholders (e.g. AWS's AKIAIOSFODNN7EXAMPLE).
# Substring matching would let a real token containing "fake" or "xxxx" bypass
# the scan. For other placeholders, use --no-verify.
PLACEHOLDERS = frozenset({
    "AKIAIOSFODNN7EXAMPLE",
})

HUNK = re.compile(rb"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# New-file header. --src-prefix/--dst-prefix force the b/ prefix regardless of
# diff.noprefix, but accept its absence too.
NEW_FILE = re.compile(rb"^\+\+\+ (.*)$")
_GIT_ESCAPES = {
    97: 7, 98: 8, 116: 9, 110: 10, 118: 11, 102: 12, 114: 13,
    34: 34, 92: 92,
}


def _is_placeholder(value):
    return value in PLACEHOLDERS


def _decode_git_path(raw):
    """Decode a Git +++ header path, including C-style quoted escapes."""
    if not raw.startswith(b'"'):
        if raw.endswith(b"\t"):
            raw = raw[:-1]
        return raw.decode("utf-8", errors="replace")
    out = bytearray()
    i = 1
    while i < len(raw):
        byte = raw[i]
        if byte == 34:
            break
        if byte != 92:
            out.append(byte)
            i += 1
            continue
        i += 1
        if i == len(raw):
            break
        escaped = raw[i]
        if 48 <= escaped <= 55:
            start = i
            i += 1
            while i < len(raw) and i - start < 3 and 48 <= raw[i] <= 55:
                i += 1
            out.append(int(raw[start:i], 8))
        else:
            out.append(_GIT_ESCAPES.get(escaped, escaped))
            i += 1
    return out.decode("utf-8", errors="replace")


def _content_variants(line):
    text = line.decode("utf-8", errors="replace")
    yield text
    # UTF-16 content keeps NUL bytes between ASCII characters. Removing NULs
    # exposes token shapes while binary payloads remain unlikely to match.
    if b"\x00" in line:
        yield line.replace(b"\x00", b"").decode("utf-8", errors="replace")


def find_secrets(diff):
    """Yield (path, line number, pattern name) for credentials in a unified diff."""
    if isinstance(diff, str):
        diff = diff.encode("utf-8")
    path = None
    new_line = 0
    in_header = False
    for line in diff.split(b"\n"):
        if line.endswith(b"\r"):
            line = line[:-1]
        if line.startswith(b"diff --git "):
            in_header = True
            path = None
            new_line = 0
            continue
        if in_header:
            m = NEW_FILE.match(line)
            if m:
                decoded = _decode_git_path(m.group(1))
                path = None if decoded == "/dev/null" else decoded.removeprefix("b/")
                continue
            if not line.startswith(b"@@"):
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
        if line.startswith(b"+"):
            if path:
                matched = False
                for text in _content_variants(line):
                    for name, pattern in PATTERNS:
                        if any(
                            not _is_placeholder(match.group(0))
                            for match in pattern.finditer(text)
                        ):
                            yield path, new_line, name
                            matched = True
                            break
                    if matched:
                        break
            new_line += 1
        elif line.startswith(b" "):
            new_line += 1


def main():
    # --no-textconv/--no-ext-diff: scan the committed bytes, not a driver's
    # rewrite. --src-prefix/--dst-prefix: stable paths even with diff.noprefix.
    # --text makes binary files visible; --no-renames turns renames into
    # delete/add pairs so new content is scanned. ACMT includes type changes
    # (e.g. a tracked symlink replaced by a regular file), which ACM would
    # silently omit. Capture bytes and split on LF only so git's raw content is
    # not altered by universal newlines.
    diff = subprocess.run(
        ["git", "diff", "--cached", "--unified=0", "--inter-hunk-context=0",
         "--no-color", "--diff-filter=ACMT", "--no-textconv", "--no-ext-diff",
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
