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


def _content_variants(block):
    """Decode ordinary content, keeping the historical NUL-stripped fallback."""
    yield block.decode("utf-8", errors="replace")
    if b"\x00" in block:
        yield block.replace(b"\x00", b"").decode("utf-8", errors="replace")


def _text_hits(text, line_for_offset):
    """Yield one hit per pattern and reported source line."""
    for name, pattern in PATTERNS:
        reported_lines = set()
        for match in pattern.finditer(text):
            if _is_placeholder(match.group(0)):
                continue
            line = line_for_offset(match.start())
            if line in reported_lines:
                continue
            reported_lines.add(line)
            yield line, name


def _pseudo_line_offset(content, line_number):
    """Return the raw byte offset where Git's 1-based LF-delimited line starts."""
    if line_number <= 1:
        return 0
    position = -1
    for _ in range(line_number - 1):
        position = content.find(b"\n", position + 1)
        if position < 0:
            return None
    return position + 1


def _utf16_plausibility(text):
    """Rank a UTF-16 decode: real text has ASCII/newlines, not control noise."""
    ascii_text = sum(
        1 for ch in text
        if ch in "\t\n\r" or 32 <= ord(ch) < 127
    )
    bad = sum(
        1 for ch in text
        if ch != "\ufffd" and ord(ch) < 32 and ch not in "\t\n\r"
    )
    return ascii_text * 4 - bad * 4 - text.count("\ufffd") * 4


def _utf16_hits(block, pseudo_start, staged):
    """Decode UTF-16LE/BE additions and map matches back to source lines.

    Git splits patch records on byte 0A. UTF-16 code units can contain that
    byte inside a character or as half of a line ending, so a block can start
    at either byte offset and its reconstructed bytes need full decoding.
    """
    raw_start = None
    if staged is not None:
        raw_start = _pseudo_line_offset(staged, pseudo_start)

    # A UTF-16 file has one real byte order and code-unit alignment. Trying all
    # four combinations lets a shifted wrong-order decode turn a 0A 00 line
    # ending into U+0A00 while still exposing an ASCII token, creating a false
    # line number. Pick the byte order from the staged blob when possible.
    if staged is not None and staged.startswith(b"\xff\xfe"):
        encodings = ["utf-16-le"]
    elif staged is not None and staged.startswith(b"\xfe\xff"):
        encodings = ["utf-16-be"]
    elif staged is not None:
        encodings = [max(
            ("utf-16-le", "utf-16-be"),
            key=lambda encoding: _utf16_plausibility(
                staged.decode(encoding, errors="replace")
            ),
        )]
    else:
        encodings = ["utf-16-le", "utf-16-be"]

    hits = set()
    for encoding in encodings:
        if raw_start is not None:
            offsets = [raw_start % 2]
        else:
            offsets = [0, 1]
        candidates = []
        for offset in offsets:
            raw = block[offset:]
            if not raw:
                continue
            text = raw.decode(encoding, errors="replace")
            candidates.append((offset, text, _utf16_plausibility(text)))
        if not candidates:
            continue
        best_score = max(score for _, _, score in candidates)
        for offset, text, score in candidates:
            if score != best_score:
                continue

            def line_for_offset(index, encoding=encoding, offset=offset, text=text):
                match_raw = None
                if staged is not None and raw_start is not None:
                    if staged[raw_start:raw_start + len(block)] == block:
                        prefix = text[:index].encode(encoding, errors="ignore")
                        match_raw = raw_start + offset + len(prefix)
                if match_raw is not None:
                    before = staged[:match_raw].decode(encoding, errors="ignore")
                    return before.count("\n") + 1
                # Without the staged blob (e.g. a synthetic diff in a unit
                # test), fall back to counting decoded newlines in the block.
                return pseudo_start + text.count("\n", 0, index)

            for line, name in _text_hits(text, line_for_offset):
                hits.add((line, name))
    return hits

def _scan_block(path, block, pseudo_start, staged_content):
    normal_hits = set()
    for text in _content_variants(block):
        for line, name in _text_hits(
            text, lambda index, start=pseudo_start: start + text.count("\n", 0, index)
        ):
            normal_hits.add((line, name))

    utf16_hits = set()
    if b"\x00" in block:
        staged = staged_content(path) if staged_content is not None else None
        utf16_hits = _utf16_hits(block, pseudo_start, staged)

    # A valid UTF-16 decode gives true source lines; prefer it over the
    # NUL-stripped fallback, which is only there for content that is not
    # decodable as UTF-16.
    chosen = utf16_hits if utf16_hits else normal_hits
    for line, name in sorted(chosen):
        yield path, line, name


def find_secrets(diff, staged_content=None):
    """Yield (path, line number, pattern name) for credentials in a unified diff.

    ``staged_content`` is an optional callback returning the raw staged bytes
    for a path. It lets UTF-16 diagnostics use decoded source lines instead of
    Git's LF-split patch line numbers.
    """
    if isinstance(diff, str):
        diff = diff.encode("utf-8")
    blocks = []
    path = None
    new_line = 0
    in_header = False
    in_hunk = False
    block_start = 0
    added = []

    def flush_block():
        nonlocal block_start, added
        if added and path:
            blocks.append((path, b"\n".join(added), block_start))
        added = []

    for line in diff.split(b"\n"):
        if line.endswith(b"\r"):
            line = line[:-1]
        if line.startswith(b"diff --git "):
            flush_block()
            in_header = True
            in_hunk = False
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
            flush_block()
            in_hunk = True
            new_line = int(m.group(1))
            continue
        if not in_hunk:
            continue
        # Inside a hunk every "+" line is added content, including one whose
        # text itself starts with "++" (the patch line begins "+++").
        if line.startswith(b"+"):
            if not added:
                block_start = new_line
            added.append(line[1:])
            new_line += 1
        elif line.startswith(b"-") or line.startswith(b"\\"):
            flush_block()
        elif line.startswith(b" "):
            flush_block()
            new_line += 1
        else:
            flush_block()
    flush_block()

    for path, block, start in blocks:
        yield from _scan_block(path, block, start, staged_content)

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

    staged_cache = {}

    def staged_content(path):
        if path not in staged_cache:
            result = subprocess.run(
                ["git", "show", f":{path}"], capture_output=True, check=False
            )
            staged_cache[path] = (
                result.stdout if result.returncode == 0 else None
            )
        return staged_cache[path]

    hits = list(find_secrets(diff, staged_content))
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
