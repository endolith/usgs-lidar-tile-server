import os
import subprocess

import pytest

from scripts import check_secrets


REPOSITORY_ENV_VARS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_GRAFT_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
    "GIT_TEMPLATE_DIR",
)


def _clear_git_environment(monkeypatch):
    """Keep host Git config and repository selection out of test repos."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.delenv("CHECK_SECRETS_ALLOW", raising=False)
    for name in REPOSITORY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolate_git_config(monkeypatch):
    _clear_git_environment(monkeypatch)


def test_clears_inherited_scanner_and_repository_environment(monkeypatch):
    """An enclosing commit hook must not redirect test repositories or bypass scans."""
    for name in ("CHECK_SECRETS_ALLOW", *REPOSITORY_ENV_VARS):
        monkeypatch.setenv(name, "inherited")
    _clear_git_environment(monkeypatch)
    for name in ("CHECK_SECRETS_ALLOW", *REPOSITORY_ENV_VARS):
        assert name not in os.environ


def _diff(added_line):
    return (
        "diff --git a/example.txt b/example.txt\n"
        "--- a/example.txt\n"
        "+++ b/example.txt\n"
        "@@ -0,0 +1 @@\n"
        f"+{added_line}\n"
    )


@pytest.mark.parametrize(
    "added_line",
    [
        "MY_AKIAQWERTYUIOPASDFGH",
        "TOKEN_ghp_" + "a" * 36,
        "_xoxb-1234567890",
        '_AIza' + "A" * 34 + '-"',
        "_sk_live_" + "a" * 24,
    ],
)
def test_find_secrets_detects_underscore_adjacent_tokens(added_line):
    """Word-boundary anchors must not miss credentials next to underscores.

    Missing them would allow commits containing live tokens.
    """
    assert list(check_secrets.find_secrets(_diff(added_line)))


def test_placeholder_exemption_requires_an_exact_known_value():
    """Substring exemptions could hide real credentials.

    Only the exact known placeholder is exempt from credential scanning.
    """
    assert not list(
        check_secrets.find_secrets(_diff("AKIAIOSFODNN7EXAMPLE"))
    )
    assert list(check_secrets.find_secrets(_diff("AKIAEXAMPLE123456789")))


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_main_scans_a_tracked_symlink_replaced_by_a_regular_file(
    tmp_path, monkeypatch
):
    """Git reports symlink-to-regular replacements as type changes.

    Skipping those records would let credentials be committed unscanned.
    """
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test User")
    (tmp_path / "target").write_text("not a credential\n")
    staged = tmp_path / "credential"
    staged.symlink_to("target")
    git("add", "credential")
    git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "add symlink")

    staged.unlink()
    staged.write_text("MY_AKIAQWERTYUIOPASDFGH\n")
    git("add", "credential")

    assert check_secrets.main() == 1


def test_main_ignores_replace_refs_hiding_a_staged_commit_change(
    tmp_path, monkeypatch
):
    """A replacement HEAD must not make staged credentials disappear."""
    secret = "MY_AKIAQWERTYUIOPASDFGH"

    def git(*args, input_text=None):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True,
            text=True, input=input_text,
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test User")
    credential = tmp_path / "credential.txt"
    credential.write_text("placeholder\n")
    git("add", "credential.txt")
    git("commit", "-q", "-m", "placeholder")
    original_head = git("rev-parse", "HEAD").stdout.strip()

    credential.write_text(secret + "\n")
    git("add", "credential.txt")
    staged_tree = git("write-tree").stdout.strip()
    replacement = git(
        "commit-tree", staged_tree, "-m", "replacement"
    ).stdout.strip()
    git("replace", original_head, replacement)

    assert check_secrets.main() == 1


def test_main_ignores_replace_refs_hiding_a_staged_blob(
    tmp_path, monkeypatch
):
    """A replacement blob must not change the UTF-16 staged bytes scanned."""
    secret = "MY_AKIAQWERTYUIOPASDFGH"

    def git(*args, input_bytes=None):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True,
            input=input_bytes,
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "Test User")
    credential = tmp_path / "credential.txt"
    credential.write_text("placeholder\n")
    git("add", "credential.txt")
    git("commit", "-q", "-m", "placeholder")

    credential.write_bytes(
        b"\xff\xfe" + (secret + "\n").encode("utf-16-le")
    )
    git("add", "credential.txt")
    listed = git("ls-files", "-s", "credential.txt").stdout
    staged_blob = listed.split()[1]
    replacement_blob = git(
        "hash-object", "-w", "--stdin",
        input_bytes=b"\xfe\xff" + "safe\n".encode("utf-16-be"),
    ).stdout.strip()
    git("replace", staged_blob, replacement_blob)

    assert check_secrets.main() == 1


@pytest.mark.parametrize(
    "header, expected_path",
    [
        (b'+++ "b/unicod\\303\\251"\n', "unicodé".encode()),
        (b"+++ b/two words\t\n", b"two words"),
    ],
)
def test_find_secrets_decodes_git_paths(header, expected_path):
    """Quoted escapes and space-path tab delimiters must not leak into reports."""
    diff = (
        b"diff --git a/example b/example\n"
        b"--- /dev/null\n"
        + header
        + b"@@ -0,0 +1 @@\n"
        b"+MY_AKIAQWERTYUIOPASDFGH\n"
    )

    assert list(check_secrets.find_secrets(diff)) == [
        (expected_path, 1, "AWS access key ID")
    ]


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be"])
def test_main_scans_utf16_encoded_credentials(tmp_path, monkeypatch, encoding):
    """Staged UTF-16 content must still expose and block credential tokens."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    (tmp_path / "encoded.txt").write_bytes(
        "MY_AKIAQWERTYUIOPASDFGH\n".encode(encoding)
    )
    git("add", "encoded.txt")

    assert check_secrets.main() == 1


def test_main_scans_staged_files_outside_subdirectory_with_diff_relative(
    tmp_path, monkeypatch
):
    """diff.relative must not hide staged files above the current directory."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    git("init", "-q")
    git("config", "diff.relative", "true")
    (tmp_path / "secret.txt").write_text("MY_AKIAQWERTYUIOPASDFGH\n")
    git("add", "secret.txt")
    subdirectory = tmp_path / "sub"
    subdirectory.mkdir()
    monkeypatch.chdir(subdirectory)

    assert check_secrets.main() == 1


@pytest.mark.skipif(
    os.name == "nt", reason="Windows paths cannot contain a colon"
)
def test_main_reads_paths_that_look_like_index_stage_prefixes(
    tmp_path, monkeypatch, capsys
):
    """A filename like 0:secret.txt must not select secret.txt's staged blob."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    (tmp_path / "secret.txt").write_bytes(
        b"\xfe\xff" + "harmless\n".encode("utf-16-be")
    )
    (tmp_path / "0:secret.txt").write_bytes(
        b"\xff\xfe" + "中AKIAQWERTYUIOPASDFGH\n".encode("utf-16-le")
    )
    git("add", "secret.txt", "0:secret.txt")

    assert check_secrets.main() == 1
    captured = capsys.readouterr()
    assert "0:secret.txt:1: AWS access key ID" in captured.err


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_main_maps_utf16_diagnostics_to_decoded_source_lines(
    tmp_path, monkeypatch, capsys, encoding
):
    """Embedded LF bytes must not shift a UTF-16 credential's reported line."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    (tmp_path / "encoded.txt").write_bytes(
        "上\n中AKIAQWERTYUIOPASDFGH\n".encode(encoding)
    )
    git("add", "encoded.txt")

    assert check_secrets.main() == 1
    captured = capsys.readouterr()
    assert "encoded.txt:2: AWS access key ID" in captured.err


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_main_scans_both_bomless_utf16_byte_orders(
    tmp_path, monkeypatch, encoding
):
    """Plausibility ranking must not hide a token in the other byte order."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    content = "一" * 30 + "\n中AKIAQWERTYUIOPASDFGH\n"
    (tmp_path / "encoded.txt").write_bytes(content.encode(encoding))
    git("add", "encoded.txt")

    assert check_secrets.main() == 1


def test_main_preserves_cr_byte_from_a_utf16_code_unit(
    tmp_path, monkeypatch
):
    """A CR before Git's LF split can still be part of a UTF-16 character."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    content = "ഊരMY_AKIAQWERTYUIOPASDFGH\n"
    (tmp_path / "encoded.txt").write_bytes(content.encode("utf-16-be"))
    git("add", "encoded.txt")

    assert check_secrets.main() == 1


def test_find_secrets_caches_staged_utf16_analysis(monkeypatch):
    """Multiple NUL-containing blocks must reuse one per-path decode."""
    calls = []
    original = check_secrets._StagedUTF16

    def counting_analysis(raw):
        calls.append(raw)
        return original(raw)

    monkeypatch.setattr(check_secrets, "_StagedUTF16", counting_analysis)
    raw = b"\xff\xfeA\x00B\x00\n\x00"
    path = "encoded.txt"
    diff = (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1 +1 @@\n"
        "+\x00first\n"
        "@@ -10 +10 @@\n"
        "+\x00second\n"
    ).encode("utf-8")
    staged_reads = []

    def staged_content(name):
        staged_reads.append(name)
        return raw

    assert not list(check_secrets.find_secrets(diff, staged_content))
    assert calls == [raw]
    assert staged_reads == [path.encode()]


def test_find_secrets_keeps_non_utf8_path_bytes():
    """A quoted non-UTF-8 path must remain usable for git show diagnostics."""
    diff = (
        b"diff --git a/example b/example\n"
        b"--- /dev/null\n"
        b'+++ "b/bad\\377"\n'
        b"@@ -0,0 +1 @@\n"
        b"+MY_AKIAQWERTYUIOPASDFGH\n"
    )

    assert list(check_secrets.find_secrets(diff)) == [
        (b"bad\xff", 1, "AWS access key ID")
    ]


@pytest.mark.skipif(
    os.name == "nt", reason="non-UTF-8 POSIX paths cannot be created on Windows"
)
def test_main_preserves_non_utf8_path_for_utf16_analysis(
    tmp_path, monkeypatch, capsys
):
    """UTF-16 analysis and diagnostics must keep raw non-UTF-8 path bytes."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    path = os.fsencode(tmp_path) + b"/bad\xff.txt"
    with open(path, "wb") as handle:
        handle.write("AKIAQWERTYUIOPASDFGH\n".encode("utf-16-le"))
    git("add", ".")

    assert check_secrets.main() == 1
    captured = capsys.readouterr()
    assert "bad\\xff.txt:1: AWS access key ID" in captured.err


def test_staged_utf16_raw_line_start_uses_cached_lf_offsets():
    """Raw LF offsets must map each Git patch line number back into the blob."""
    raw = b"\xff\xfeA\x00\n\x00B\x00\r\n\x00C\x00"
    analysis = check_secrets._StagedUTF16(raw)

    assert analysis.lf_offsets == [4, 9]
    assert [analysis.raw_line_start(line) for line in range(1, 5)] == [
        0, 5, 10, None
    ]


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_main_maps_utf16_lines_after_non_bmp_characters(
    tmp_path, monkeypatch, capsys, encoding
):
    """Non-BMP characters occupy four UTF-16 bytes when mapping to source lines."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    (tmp_path / "encoded.txt").write_bytes(
        "😀\n中AKIAQWERTYUIOPASDFGH\n".encode(encoding)
    )
    git("add", "encoded.txt")

    assert check_secrets.main() == 1
    captured = capsys.readouterr()
    assert "encoded.txt:2: AWS access key ID" in captured.err


def test_find_secrets_maps_multiline_block_to_source_lines():
    """Added lines must retain their source line numbers within a hunk."""
    diff = (
        "diff --git a/example.txt b/example.txt\n"
        "--- a/example.txt\n"
        "+++ b/example.txt\n"
        "@@ -6,0 +7,3 @@\n"
        "+first\n"
        "+second\n"
        "+AKIAQWERTYUIOPASDFGH\n"
    )

    assert list(check_secrets.find_secrets(diff)) == [
        (b"example.txt", 9, "AWS access key ID")
    ]


def test_find_secrets_reports_ascii_and_utf16_occurrences_on_one_line():
    """Distinct credentials must survive deduplication even on a shared line."""
    utf16 = "AKIAZXCVBNMLKJHGFDSA".encode("utf-16-le")
    block = utf16 + b" AKIAQWERTYUIOPASDFGH"
    staged = b"\xff\xfe" + block
    diff = (
        b"diff --git a/mixed.txt b/mixed.txt\n"
        b"--- /dev/null\n"
        b"+++ b/mixed.txt\n"
        b"@@ -0,0 +1 @@\n"
        b"+" + block + b"\n"
    )

    assert list(check_secrets.find_secrets(diff, lambda path: staged)) == [
        (b"mixed.txt", 1, "AWS access key ID"),
        (b"mixed.txt", 1, "AWS access key ID"),
    ]


def test_find_secrets_reports_mixed_credentials_on_source_lines(tmp_path, monkeypatch):
    """A raw ASCII credential after UTF-16 content keeps its own diagnostic."""
    def git(*args):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, capture_output=True
        )

    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    content = (
        "UTF16 AKIAZXCVBNMLKJHGFDSA\r\n".encode("utf-16-le")
        + b"ASCII AKIAQWERTYUIOPASDFGH\r\n"
    )
    (tmp_path / "mixed.txt").write_bytes(content)
    git("add", "mixed.txt")
    diff = subprocess.run(
        ["git", "diff", "--cached", "--no-ext-diff", "--text", "--unified=0"],
        cwd=tmp_path, check=True, capture_output=True,
    ).stdout

    assert list(check_secrets.find_secrets(diff)) == [
        (b"mixed.txt", 1, "AWS access key ID"),
        (b"mixed.txt", 2, "AWS access key ID"),
    ]
