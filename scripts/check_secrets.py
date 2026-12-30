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
for any other placeholder, set CHECK_SECRETS_ALLOW=1 for that commit so only
this scanner is skipped and the other commit hooks still run.

The scan must see the bytes that are actually committed, so it disables
textconv and external diff drivers: those would otherwise let a configured
.gitattributes driver rewrite the staged content before we read it.
"""

import os
import re
import subprocess
import sys
from bisect import bisect_left

# Boundaries exclude only ASCII letters and digits. Python's \b treats "_" as
# a word character, which would hide MY_AKIA... or TOKEN_ghp_...; a trailing
# "_" is allowed deliberately.
TOKEN_START = r"(?<![A-Za-z0-9])"
TOKEN_END = r"(?![A-Za-z0-9])"
ALLOW_ENV = "CHECK_SECRETS_ALLOW"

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
# the scan. For other placeholders, set CHECK_SECRETS_ALLOW=1 for that commit.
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


def _overlaps_span(intervals, start, end):
    if not intervals:
        return False
    index = bisect_left(intervals, (start, end))
    if index and intervals[index - 1][1] > start:
        return True
    return index < len(intervals) and intervals[index][0] < end


def _record_non_overlapping_span(groups, key, start, end):
    intervals = groups.setdefault(key, [])
    if _overlaps_span(intervals, start, end):
        return False
    intervals.insert(bisect_left(intervals, (start, end)), (start, end))
    return True


def _decode_git_path(raw):
    """Return a Git +++ header path as bytes, decoding C-style quoting."""
    if not raw.startswith(b'"'):
        if raw.endswith(b"\t"):
            raw = raw[:-1]
        return raw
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
    return bytes(out)


def _display_path(path):
    """Format raw path bytes for a diagnostic without losing invalid bytes."""
    return path.decode("utf-8", errors="backslashreplace")


def _content_variants(block):
    """Decode ordinary content, keeping the historical NUL-stripped fallback."""
    # Latin-1 is one-to-one with raw bytes, so match offsets remain raw byte
    # offsets. Patterns are ASCII, so decoding non-ASCII text differently
    # cannot change which credentials match.
    yield block.decode("latin-1"), None
    if b"\x00" in block:
        cached_offsets = None

        def raw_offsets():
            nonlocal cached_offsets
            if cached_offsets is None:
                cached_offsets = [
                    index for index, byte in enumerate(block) if byte
                ]
            return cached_offsets

        # Defer the full offset map until a credential candidate exists.
        yield block.replace(b"\x00", b"").decode("latin-1"), raw_offsets


def _text_hits(text, line_for_offset, with_spans=False):
    """Yield one hit per pattern and reported source line."""
    for name, pattern in PATTERNS:
        reported_lines = set()
        for match in pattern.finditer(text):
            value = match.group(0)
            if _is_placeholder(value):
                continue
            line = line_for_offset(match.start())
            if with_spans:
                yield line, name, value, match.start(), match.end()
                continue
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


class _StagedUTF16:
    """File-level UTF-16 analysis reused across every addition block."""

    def __init__(self, raw):
        self.raw = raw
        self.lf_offsets = []
        position = raw.find(b"\n")
        while position >= 0:
            self.lf_offsets.append(position)
            position = raw.find(b"\n", position + 1)
        if raw.startswith(b"\xff\xfe"):
            encodings = ("utf-16-le",)
        elif raw.startswith(b"\xfe\xff"):
            encodings = ("utf-16-be",)
        else:
            encodings = ("utf-16-le", "utf-16-be")
        self.decoded = {}
        self.scores = {}
        self._newline_offsets = {}
        for encoding in encodings:
            text = raw.decode(encoding, errors="replace")
            self.decoded[encoding] = text
            self.scores[encoding] = _utf16_plausibility(text)
        # Ranking only orders diagnostic work. Every candidate still runs:
        # ASCII-frequency plausibility can prefer the wrong byte order and
        # hide a token that the other decode exposes.
        self.encodings = tuple(
            sorted(encodings, key=lambda encoding: -self.scores[encoding])
        )

    def line_for_raw_offset(self, encoding, offset):
        offsets = self._newline_offsets.get(encoding)
        if offsets is None:
            newline = b"\n\x00" if encoding == "utf-16-le" else b"\x00\n"
            offsets = [
                index
                for index in range(0, len(self.raw) - 1, 2)
                if self.raw[index:index + 2] == newline
            ]
            self._newline_offsets[encoding] = offsets
        return bisect_left(offsets, offset) + 1

    def raw_line_start(self, line_number):
        """Return where Git's 1-based LF-delimited line starts in the raw blob."""
        if line_number <= 1:
            return 0
        index = line_number - 2
        if index >= len(self.lf_offsets):
            return None
        return self.lf_offsets[index] + 1


def _utf16_hits(block, pseudo_start, staged, analysis):
    """Decode UTF-16LE/BE additions and map matches back to source lines.

    Git splits patch records on byte 0A. UTF-16 code units can contain that
    byte inside a character or as half of a line ending, so a block starts at
    the file's known code-unit alignment and its reconstructed bytes need full
    decoding.
    """
    raw_start = None
    if analysis is not None:
        raw_start = analysis.raw_line_start(pseudo_start)
    elif staged is not None:
        raw_start = _pseudo_line_offset(staged, pseudo_start)

    if analysis is not None:
        encodings = analysis.encodings
    else:
        encodings = ("utf-16-le", "utf-16-be")
    if raw_start is not None:
        offsets = [raw_start % 2]
    else:
        offsets = [0, 1]

    matches_staged = (
        staged is not None
        and raw_start is not None
        and staged.startswith(block, raw_start)
    )
    hits = []
    for encoding in encodings:
        for offset in offsets:
            raw = block[offset:]
            if not raw:
                continue
            text = raw.decode(encoding, errors="replace")
            # Offsets stay block-relative so they can be compared with the
            # ordinary byte scan of the same block. Build the prefix map only
            # once a credential candidate needs a diagnostic offset.
            prefix_offsets = [offset]

            def byte_offset(index, text=text, prefix_offsets=prefix_offsets):
                while len(prefix_offsets) <= index:
                    character = text[len(prefix_offsets) - 1]
                    codepoint = ord(character)
                    total = prefix_offsets[-1]
                    if 0xD800 <= codepoint <= 0xDFFF:
                        # UTF-16 encoding with errors="ignore" drops surrogates.
                        pass
                    elif codepoint <= 0xFFFF:
                        total += 2
                    else:
                        total += 4
                    prefix_offsets.append(total)
                return prefix_offsets[index]

            def line_for_offset(index, encoding=encoding, text=text):
                if matches_staged:
                    return analysis.line_for_raw_offset(
                        encoding, raw_start + byte_offset(index)
                    )
                # Without the staged blob (e.g. a synthetic diff in a unit
                # test), fall back to counting decoded newlines in the block.
                return pseudo_start + text.count("\n", 0, index)

            for line, name, value, start, end in _text_hits(
                text, line_for_offset, with_spans=True
            ):
                hits.append((
                    line, name, value, byte_offset(start), byte_offset(end)
                ))

    unique_hits = []
    seen_spans = {}
    for hit in hits:
        line, name, value, start, end = hit
        if not _record_non_overlapping_span(
            seen_spans, (name, value), start, end
        ):
            continue
        unique_hits.append(hit)
    return unique_hits

def _scan_block(path, block, pseudo_start, staged_content, analysis_cache):
    normal_hits = []
    for text, raw_offsets in _content_variants(block):
        def line_for_offset(index, text=text):
            return pseudo_start + text.count("\n", 0, index)

        for line, name, value, start, end in _text_hits(
            text, line_for_offset, with_spans=True
        ):
            if raw_offsets is None:
                raw_start, raw_end = start, end
                crosses_nul = False
            else:
                offsets = raw_offsets()
                raw_start = offsets[start]
                raw_end = (
                    offsets[end - 1] + 1 if end > start else raw_start
                )
                crosses_nul = raw_end - raw_start != end - start
            normal_hits.append(
                (line, name, value, raw_start, raw_end, crosses_nul)
            )

    utf16_hits = []
    if b"\x00" in block:
        analysis = None
        staged = None
        if staged_content is not None:
            if path not in analysis_cache:
                staged_bytes = staged_content(path)
                analysis_cache[path] = (
                    _StagedUTF16(staged_bytes)
                    if staged_bytes is not None else None
                )
            analysis = analysis_cache[path]
            if analysis is not None:
                staged = analysis.raw
        utf16_hits = _utf16_hits(block, pseudo_start, staged, analysis)

    # Ordinary and NUL-stripped variants can both find the same ASCII token,
    # and multiple UTF-16 decodes can expose the same physical match. Keep
    # distinct occurrences while deduplicating by overlap of their byte spans.
    unique_normal = []
    seen_normal_spans = {}
    for hit in normal_hits:
        line, name, value, raw_start, raw_end, crosses_nul = hit
        if not _record_non_overlapping_span(
            seen_normal_spans, (name, value), raw_start, raw_end
        ):
            continue
        unique_normal.append(hit)

    # The NUL-stripped fallback turns UTF-16 ASCII bytes into apparent ASCII
    # credentials. Drop only the occurrence that overlaps the same UTF-16
    # match; a separate ASCII credential in the same block still gets reported.
    reported = [(line, name) for line, name, _, _, _ in utf16_hits]
    utf16_spans = {}
    for _, _, utf_value, utf_start, utf_end in utf16_hits:
        _record_non_overlapping_span(
            utf16_spans, utf_value, utf_start, utf_end
        )
    for line, name, value, raw_start, raw_end, crosses_nul in unique_normal:
        if crosses_nul and _overlaps_span(
            utf16_spans.get(value), raw_start, raw_end
        ):
            continue
        reported.append((line, name))
    for line, name in sorted(reported):
        yield path, line, name


def find_secrets(diff, staged_content=None):
    """Yield (path bytes, line number, pattern name) for credentials in a diff.

    ``staged_content`` is an optional callback taking a path as bytes and
    returning the raw staged bytes for that path. It lets UTF-16 diagnostics use
    decoded source lines instead of Git's LF-split patch line numbers.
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
                if decoded == b"/dev/null":
                    path = None
                elif decoded.startswith(b"b/"):
                    path = decoded[2:]
                else:
                    path = decoded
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

    analysis_cache = {}
    for path, block, start in blocks:
        yield from _scan_block(
            path, block, start, staged_content, analysis_cache
        )

def main():
    if os.environ.get(ALLOW_ENV) == "1":
        return 0
    # --no-textconv/--no-ext-diff: scan the committed bytes, not a driver's
    # rewrite. --no-relative: diff.relative must not hide staged files outside
    # the current directory. --src-prefix/--dst-prefix: stable paths even with
    # diff.noprefix. --text makes binary files visible; --no-renames turns
    # renames into delete/add pairs so new content is scanned. ACMT includes
    # type changes (e.g. a tracked symlink replaced by a regular file), which
    # ACM would silently omit. Capture bytes and split on LF only so git's raw
    # content is not altered by universal newlines.
    diff = subprocess.run(
        ["git", "--no-replace-objects", "diff", "--cached", "--unified=0",
         "--inter-hunk-context=0",
         "--no-color", "--no-relative", "--diff-filter=ACMT",
         "--no-textconv", "--no-ext-diff", "--text", "--no-renames",
         "--src-prefix=a/", "--dst-prefix=b/"],
        capture_output=True, check=True,
    ).stdout

    staged_cache = {}

    def staged_content(path):
        if path not in staged_cache:
            result = subprocess.run(
                ["git", "--no-replace-objects", "show",
                 os.fsdecode(b":0:" + path)],
                capture_output=True,
                check=False,
            )
            staged_cache[path] = (
                result.stdout if result.returncode == 0 else None
            )
        return staged_cache[path]

    hits = list(find_secrets(diff, staged_content))
    if hits:
        sys.stderr.write("Potential secret(s) in staged changes:\n")
        for path, lineno, name in hits:
            sys.stderr.write(f"  {_display_path(path)}:{lineno}: {name}\n")
        sys.stderr.write(
            f"Remove the credential, or set {ALLOW_ENV}=1 for this commit "
            "if it is a placeholder.\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
